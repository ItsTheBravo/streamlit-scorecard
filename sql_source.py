"""Read-only Field System SQL source for Share of Shelf and Cases.

The legacy Share/Cases Power BI models stopped receiving data at the September 2026
system cutover. Until these entities exist in DF_Availability, the dashboard reads
them straight from the Field System snapshot database (company VPN required).

The SQL uses the same visit scope as DF_Availability so it can be lifted into the
dataflow unchanged (see ``dataflow_sql``). Share of Space and Cases count the
visits taken in the week; the other week snapshots use the dashboard's "latest
as of" rule: each store's most recent qualifying visit on or before the week's
Sunday, carried forward until the store's next visit.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from cases_spec import IMPULSE_TOP_CASES_SUPPLIERS, normalize_supplier_key
from file_persistence import atomic_write_text
from legacy_sql import DRIVERS as PREFERRED_ODBC_DRIVERS, wrap as wrap_driver   # Windows' own driver too, dates restored

DEFAULT_SQL_SERVER = "sql-server.example.com"
DEFAULT_SQL_DATABASE = "dbRetailReport_Snapshot"
SQL_SERVER_ENV = "CLIENT_SQL_SERVER"
SQL_DATABASE_ENV = "CLIENT_SQL_DATABASE"
SQL_DRIVER_ENV = "CLIENT_SQL_DRIVER"
# PREFERRED_ODBC_DRIVERS: legacy_sql.DRIVERS, Microsoft's ODBC Driver 18 or 17, else Windows' own "SQL Server" driver.

# Same project scope and visit filter as DF_Availability (f_Visits / f_Availability).
CLIENT_PROJECT_IDS = (
    "a0OPz00000u5v73MAA",  # ROI Project (Orders Only)
    "a0OTu00000Som1LMAR",  # ROI Audit Project (Agency)
    "a0OTu00000SpE5dMAF",  # ROI Sales Project (Agency)
    "a0OTu00000SuSzBMAV",  # ROI BrandX Project (Agency)
)
# Agreed 8 October 2026 (the dashboard's Record Channel): the BrandX rep's ROI BrandX Project records are the BrandX
# channel, whatever the store, so they never count in Impulse or Grocery.
BRAND_X_PROJECT_ID = "a0OTu00000SuSzBMAV"
VISITS_SINCE = date(2025, 1, 1)

TOTAL_FACINGS_QUESTION = "Q0000000118"    # How many total facings are in the main cooler?
CLIENT_FACINGS_QUESTION = "Q0000000119"  # How many Client facings are in the main cooler?
CASES_ORDERED_FLAG_QUESTION = "Q0000000109"  # Cases ordered? (Yes/No)
CASES_ORDERED_QUESTION = "Q0000000110"       # No. of cases ordered
CASES_SUPPLIER_QUESTION = "Q0000000112"      # Where were the cases ordered from?
BRANDD_CAPTURING_QUESTION = "Q0000000132"  # Are you capturing BRANDD distribution? (No = none in store)
BRANDD_FLAVOURS_QUESTION = "Q0000000133"   # BRANDD flavours present (multi-select)
COOLER_SIZE_QUESTION = "Q0000000117"         # Main cooler size in store? (4ft, 6ft, 8ft, 12ft, 16ft, 20ft, 24ft+)
SECONDARY_COOLER_QUESTION = "Q0000000121"    # Is there a secondary cooler? (Yes/No)
SECONDARY_COOLER_TYPES_QUESTION = "Q0000000122"  # "Please select which brands": secondary cooler types (multi-select)
# "Additional feature N achieved in Store today?" (None, Floor Display, Full Ladder Rack, ...), five slots per visit.
ADDITIONAL_FEATURE_QUESTIONS = ("Q0000000183", "Q0000000185", "Q0000000187", "Q0000000189", "Q0000000191")
# Campaign activations (LAMA, FSDU, stacker, bollard cover, header board ...) are POS Placement compliance records
# whose item names carry the campaign activation code, e.g. "CEL022 BRAND_X FSDU" (found 6 October 2026).
POS_PLACEMENT_RECORD_TYPE = "POS Placement (ROI)"
POS_PLACEMENTS_SINCE = date(2026, 8, 1)
POS_ITEM_CODE_RE = re.compile(r"\b([A-Z]{3}\d{3})\b")

GROCERY_CHANNEL = "Grocery"
GROCERY_BADGES = frozenset({"RETAILER_A", "RETAILER_E"})
IMPULSE_CHANNEL = "Convenience"
BRAND_X_CHANNEL = "BrandX"
TDR_CHANNEL = "TDR"
# Go-live training data (e.g. "WholesalerB Training Store") must not reach client figures.
_EXCLUDED_STORES_WHERE = (
    "WHERE UPPER(ISNULL(s.[Name], '')) NOT LIKE '%TRAINING STORE%'\n"
    "  AND UPPER(ISNULL(s.[Name], '')) NOT LIKE '%TEST STORE%'"
)
CACHE_TTL_SECONDS = 300
# Share of Space captures confirmed as keying errors and left out of every Space figure, by Field System visit Id. There is
# still no general upper limit on total facings (agreed 8 October 2026); these are single captures the product owner ruled out.
INVALID_SHARE_CAPTURES = {
    # Bannerl Clonroche (LR2058), 21 Oct 2026, VIS0000210934: 25,098 total facings in the main cooler (typically ~285).
    # Excluded 27 Oct 2026 (the product owner): with it W43 Impulse Space reads 20.9%, without it 23.0%.
    "a0dTu00000e1KkOIAU": "25,098 total facings keyed at Bannerl Clonroche, 21 Oct 2026",
}
STALE_EXTRACT_MAX_AGE_SECONDS = 7 * 24 * 3600
EXTRACT_CACHE_DIR = Path(__file__).resolve().parent / "sql-extract-cache"

_CANONICAL_TOP_SUPPLIERS = {normalize_supplier_key(name): name for name in IMPULSE_TOP_CASES_SUPPLIERS}
_CACHE: dict[tuple[Any, ...], tuple[float, pd.DataFrame]] = {}
_CACHE_LOCK = threading.Lock()


class SqlSourceError(RuntimeError):
    """Raised when the Field System SQL source cannot be reached or read."""


@dataclass(frozen=True)
class SqlSourceConfig:
    server: str = DEFAULT_SQL_SERVER
    database: str = DEFAULT_SQL_DATABASE
    driver: str | None = None
    login_timeout_seconds: int = 20
    query_timeout_seconds: int = 90

    @classmethod
    def from_env(cls) -> "SqlSourceConfig":
        return cls(
            server=os.getenv(SQL_SERVER_ENV, DEFAULT_SQL_SERVER).strip() or DEFAULT_SQL_SERVER,
            database=os.getenv(SQL_DATABASE_ENV, DEFAULT_SQL_DATABASE).strip() or DEFAULT_SQL_DATABASE,
            driver=(os.getenv(SQL_DRIVER_ENV) or "").strip() or None,
        )


def _sql_list(values: Iterable[str]) -> str:
    return ", ".join("'" + value.replace("'", "''") + "'" for value in values)


def _visit_scope_cte(since: date) -> str:
    return f"""
Filtered_Visits AS (
    SELECT
         v.[Id]                                         AS [Visit_ID]
        ,v.[OMNIISG1__Store__c]                         AS [Store_ID]
        ,v.[OMNIISG1__Project__c]                       AS [Project_ID]
        ,v.[OMNIISG1__Start_Date_Time__c]               AS [Start_DateTime]
        ,CAST(v.[OMNIISG1__Start_Date_Time__c] AS DATE) AS [Visit_Date]
    FROM [dbo].[OMNIISG1__Visit__c] v
    WHERE v.[IsDeleted] = 0
      AND v.[OMNIISG1__Start_Date_Time__c] >= '{since:%Y%m%d}'
      AND v.[OMNIISG1__Visit_Status__c] = 'Complete'
      AND v.[OMNIISG1__Project__c] IN ({_sql_list(CLIENT_PROJECT_IDS)})
      AND EXISTS (
            SELECT 1
            FROM [dbo].[User] u
            WHERE u.[Id] = v.[OwnerId]
              AND u.[IsActive] = 1
              AND u.[Email] LIKE '%@example.com'
        )
)"""


def _visit_answers_cte(questions: Iterable[str]) -> str:
    # Answers reference questions through Question_Allocation using full 18-character ids;
    # exact-id joins keep the plan stable (LEFT(Id, 15) joins produced intermittent stalls).
    return f"""
Target_Allocations AS (
    SELECT
         qa.[Id]   AS [Allocation_ID]
        ,q.[Name]  AS [Question]
    FROM [dbo].[OMNIISG1__Question_Allocation__c] qa
    INNER JOIN [dbo].[OMNIISG1__Question__c] q
        ON q.[Id] = qa.[OMNIISG1__Question__c]
    WHERE q.[Name] IN ({_sql_list(questions)})
),
Visit_Answers AS (
    SELECT
         a.[OMNIISG1__Visit__c]             AS [Visit_ID]
        ,LEFT(a.[OMNIISG1__Survey__c], 15)  AS [Survey_ID]
        ,ta.[Question]                      AS [Question]
        ,a.[OMNIISG1__Question_Type__c]     AS [Question_Type]
        ,a.[OMNIISG1__Numeric_Answer__c]    AS [Numeric_Answer]
        ,a.[OMNIISG1__Answer__c]            AS [Answer_Text]
    FROM [dbo].[OMNIISG1__Answer__c] a
    INNER JOIN Target_Allocations ta
        ON ta.[Allocation_ID] = a.[OMNIISG1__Question_Allocation__c]
    INNER JOIN Filtered_Visits fv
        ON fv.[Visit_ID] = a.[OMNIISG1__Visit__c]
    WHERE a.[IsDeleted] = 0
)"""


def share_of_space_sql(since: date = VISITS_SINCE) -> str:
    return f"""
-- f_ShareOfSpace: one row per qualifying visit with main-cooler facings (Share of Space survey)
WITH {_visit_scope_cte(since)},
{_visit_answers_cte((TOTAL_FACINGS_QUESTION, CLIENT_FACINGS_QUESTION))}
SELECT
     fv.[Visit_ID]
    ,fv.[Store_ID]
    ,fv.[Project_ID]
    ,ISNULL(UPPER(TRIM(s.[Name])), 'NA')        AS [Store]
    ,ISNULL(UPPER(TRIM(s.[Badge__c])), 'NA')    AS [Badge]
    ,ISNULL(UPPER(TRIM(s.[LR_Code__c])), 'NA')  AS [LR_Code]
    ,UPPER(TRIM(CAST(s.[PFS_Reference_No__c] AS nvarchar(50)))) AS [PFS_Ref]
    ,fv.[Start_DateTime]
    ,fv.[Visit_Date]
    ,SUM(CASE WHEN va.[Question] = '{TOTAL_FACINGS_QUESTION}' AND va.[Question_Type] = 'Number Question'
              THEN va.[Numeric_Answer] END)   AS [Total_Facings]
    ,SUM(CASE WHEN va.[Question] = '{CLIENT_FACINGS_QUESTION}' AND va.[Question_Type] = 'Number Question'
              THEN va.[Numeric_Answer] END)   AS [Client_Facings]
FROM Visit_Answers va
INNER JOIN Filtered_Visits fv
    ON fv.[Visit_ID] = va.[Visit_ID]
LEFT JOIN [dbo].[OMNIISG1__Store__c] s
    ON s.[Id] = fv.[Store_ID]
{_EXCLUDED_STORES_WHERE}
GROUP BY fv.[Visit_ID], fv.[Store_ID], fv.[Project_ID], s.[Name], s.[Badge__c], s.[LR_Code__c], s.[PFS_Reference_No__c],
         fv.[Start_DateTime], fv.[Visit_Date]
HAVING COUNT(CASE WHEN va.[Question] = '{TOTAL_FACINGS_QUESTION}' AND va.[Question_Type] = 'Number Question'
                  THEN 1 END) > 0
"""


def orders_sql(since: date = VISITS_SINCE) -> str:
    return f"""
-- f_Orders: one row per qualifying visit and Orders survey (Orders / Orders (WholesalerB))
WITH {_visit_scope_cte(since)},
{_visit_answers_cte((CASES_ORDERED_FLAG_QUESTION, CASES_ORDERED_QUESTION, CASES_SUPPLIER_QUESTION))}
SELECT
     fv.[Visit_ID]
    ,va.[Survey_ID]
    ,fv.[Store_ID]
    ,fv.[Project_ID]
    ,ISNULL(UPPER(TRIM(s.[Name])), 'NA')        AS [Store]
    ,ISNULL(UPPER(TRIM(s.[Badge__c])), 'NA')    AS [Badge]
    ,ISNULL(UPPER(TRIM(s.[LR_Code__c])), 'NA')  AS [LR_Code]
    ,UPPER(TRIM(CAST(s.[PFS_Reference_No__c] AS nvarchar(50)))) AS [PFS_Ref]
    ,fv.[Start_DateTime]
    ,fv.[Visit_Date]
    ,MAX(CASE WHEN va.[Question] = '{CASES_ORDERED_FLAG_QUESTION}' THEN va.[Answer_Text] END) AS [Cases_Ordered_Flag]
    ,SUM(CASE WHEN va.[Question] = '{CASES_ORDERED_QUESTION}' AND va.[Question_Type] = 'Number Question'
              THEN va.[Numeric_Answer] END)   AS [Cases_Ordered]
    ,MAX(CASE WHEN va.[Question] = '{CASES_SUPPLIER_QUESTION}' THEN va.[Answer_Text] END)     AS [Supplier]
FROM Visit_Answers va
INNER JOIN Filtered_Visits fv
    ON fv.[Visit_ID] = va.[Visit_ID]
LEFT JOIN [dbo].[OMNIISG1__Store__c] s
    ON s.[Id] = fv.[Store_ID]
{_EXCLUDED_STORES_WHERE}
GROUP BY fv.[Visit_ID], va.[Survey_ID], fv.[Store_ID], fv.[Project_ID], s.[Name], s.[Badge__c], s.[LR_Code__c],
         s.[PFS_Reference_No__c], fv.[Start_DateTime], fv.[Visit_Date]
HAVING COUNT(CASE WHEN va.[Question] = '{CASES_ORDERED_FLAG_QUESTION}'
                    OR (va.[Question] = '{CASES_ORDERED_QUESTION}' AND va.[Question_Type] = 'Number Question')
                  THEN 1 END) > 0
"""


def dataflow_sql(entity: str, *, since: date = VISITS_SINCE) -> str:
    """Return the entity SQL with fully qualified tables, ready to paste into DF_Availability."""
    builders = {
        "f_ShareOfSpace": share_of_space_sql, "f_Orders": orders_sql, "f_ScheduledVisits": scheduled_visits_sql,
        "f_BranddChecks": brandd_checks_sql, "f_CoolerSize": cooler_size_sql,
        "f_SecondaryCoolers": secondary_coolers_sql, "f_AdditionalFeatures": additional_features_sql,
        "f_POSPlacements": pos_placements_sql,
    }
    if entity not in builders:
        raise KeyError(f"Unknown entity {entity!r}; expected one of {sorted(builders)}.")
    return builders[entity](since).replace("[dbo].", "[dbRetailReport_Snapshot].[dbo].")


def _visit_choice_answers_cte(questions: Iterable[str]) -> str:
    """Drop-down and multi-select answers per visit for the given questions (exact 18-character id joins)."""
    return f"""
Target_Allocations AS (
    SELECT qa.[Id] AS [Allocation_ID], q.[Name] AS [Question]
    FROM [dbo].[OMNIISG1__Question_Allocation__c] qa
    INNER JOIN [dbo].[OMNIISG1__Question__c] q
        ON q.[Id] = qa.[OMNIISG1__Question__c]
    WHERE q.[Name] IN ({_sql_list(questions)})
),
Visit_Answers AS (
    SELECT
         a.[OMNIISG1__Visit__c]                AS [Visit_ID]
        ,ta.[Question]                         AS [Question]
        ,a.[OMNIISG1__Answer__c]               AS [Answer_Text]
        ,a.[OMNIISG1__Multi_Select_Answers__c] AS [Multi_Select]
    FROM [dbo].[OMNIISG1__Answer__c] a
    INNER JOIN Target_Allocations ta
        ON ta.[Allocation_ID] = a.[OMNIISG1__Question_Allocation__c]
    INNER JOIN Filtered_Visits fv
        ON fv.[Visit_ID] = a.[OMNIISG1__Visit__c]
    WHERE a.[IsDeleted] = 0
)"""


def _visit_store_columns() -> str:
    return """
     fv.[Visit_ID]
    ,fv.[Store_ID]
    ,fv.[Project_ID]
    ,ISNULL(UPPER(TRIM(s.[Name])), 'NA')       AS [Store]
    ,ISNULL(UPPER(TRIM(s.[Badge__c])), 'NA')   AS [Badge]
    ,ISNULL(UPPER(TRIM(s.[LR_Code__c])), 'NA') AS [LR_Code]
    ,fv.[Start_DateTime]
    ,fv.[Visit_Date]"""


_VISIT_STORE_GROUP_BY = (
    "fv.[Visit_ID], fv.[Store_ID], fv.[Project_ID], s.[Name], s.[Badge__c], s.[LR_Code__c], fv.[Start_DateTime], "
    "fv.[Visit_Date]"
)


def cooler_size_sql(since: date = VISITS_SINCE) -> str:
    return f"""
-- f_CoolerSize: one row per visit that answered the main cooler size question (store tier source)
WITH {_visit_scope_cte(since)},
{_visit_choice_answers_cte((COOLER_SIZE_QUESTION,))}
SELECT{_visit_store_columns()}
    ,UPPER(TRIM(CAST(s.[PFS_Reference_No__c] AS nvarchar(50)))) AS [PFS_Ref]
    ,MAX(va.[Answer_Text])                                       AS [Cooler_Size]
FROM Visit_Answers va
INNER JOIN Filtered_Visits fv
    ON fv.[Visit_ID] = va.[Visit_ID]
LEFT JOIN [dbo].[OMNIISG1__Store__c] s
    ON s.[Id] = fv.[Store_ID]
{_EXCLUDED_STORES_WHERE}
GROUP BY {_VISIT_STORE_GROUP_BY}, s.[PFS_Reference_No__c]
HAVING MAX(va.[Answer_Text]) IS NOT NULL
"""


def secondary_coolers_sql(since: date = VISITS_SINCE) -> str:
    return f"""
-- f_SecondaryCoolers: one row per visit answering "Is there a secondary cooler?" with the cooler types selected
WITH {_visit_scope_cte(since)},
{_visit_choice_answers_cte((SECONDARY_COOLER_QUESTION, SECONDARY_COOLER_TYPES_QUESTION))}
SELECT{_visit_store_columns()}
    ,MAX(CASE WHEN va.[Question] = '{SECONDARY_COOLER_QUESTION}' THEN va.[Answer_Text] END)        AS [Has_Secondary]
    ,MAX(CASE WHEN va.[Question] = '{SECONDARY_COOLER_TYPES_QUESTION}' THEN va.[Multi_Select] END) AS [Cooler_Types]
FROM Visit_Answers va
INNER JOIN Filtered_Visits fv
    ON fv.[Visit_ID] = va.[Visit_ID]
LEFT JOIN [dbo].[OMNIISG1__Store__c] s
    ON s.[Id] = fv.[Store_ID]
{_EXCLUDED_STORES_WHERE}
GROUP BY {_VISIT_STORE_GROUP_BY}
HAVING MAX(CASE WHEN va.[Question] = '{SECONDARY_COOLER_QUESTION}' THEN va.[Answer_Text] END) IS NOT NULL
"""


def additional_features_sql(since: date = VISITS_SINCE) -> str:
    slots = "\n".join(
        f"    ,MAX(CASE WHEN va.[Question] = '{question}' THEN va.[Answer_Text] END) AS [Feature_{number}]"
        for number, question in enumerate(ADDITIONAL_FEATURE_QUESTIONS, start=1)
    )
    return f"""
-- f_AdditionalFeatures: one row per visit with the "Additional feature N achieved in Store today?" answers
WITH {_visit_scope_cte(since)},
{_visit_choice_answers_cte(ADDITIONAL_FEATURE_QUESTIONS)}
SELECT{_visit_store_columns()}
{slots}
FROM Visit_Answers va
INNER JOIN Filtered_Visits fv
    ON fv.[Visit_ID] = va.[Visit_ID]
LEFT JOIN [dbo].[OMNIISG1__Store__c] s
    ON s.[Id] = fv.[Store_ID]
{_EXCLUDED_STORES_WHERE}
GROUP BY {_VISIT_STORE_GROUP_BY}
"""


SCHEDULED_STATUSES = ("Complete", "Not Made", "Incomplete")


def pos_placements_sql(since: date = POS_PLACEMENTS_SINCE) -> str:
    return f"""
-- f_POSPlacements: one row per POS item recorded as installed at a visit (Field System "{POS_PLACEMENT_RECORD_TYPE}"),
-- with "New" or "Maintained" and the latest photo of it
WITH {_visit_scope_cte(since)},
POS_Allocations AS (
    SELECT ca.[Id] AS [Allocation_ID], ca.[OMNIISG2__Item_Name__c] AS [Item]
    FROM [dbo].[OMNIISG2__ComplianceAllocation__c] ca
    WHERE ca.[IsDeleted] = 0
      AND ca.[OMNIISG2__RecordTypeName__c] = '{POS_PLACEMENT_RECORD_TYPE}'
),
POS_Rows AS (
    SELECT
         c.[Id]                                     AS [Compliance_ID]
        ,c.[OMNIISG2__Visit__c]                     AS [Visit_ID]
        ,pa.[Item]                                  AS [Item]
        ,c.[POS_New_Maintained__c]                  AS [New_Maintained]
        ,TRY_CAST(c.[POS_No_Installed__c] AS float) AS [Installed]
    FROM [dbo].[OMNIISG2__Compliance__c] c
    INNER JOIN POS_Allocations pa
        ON pa.[Allocation_ID] = c.[OMNIISG2__ComplianceAllocation__c]
    WHERE c.[IsDeleted] = 0
      AND c.[CreatedDate] >= '{since:%Y%m%d}'
      AND TRY_CAST(c.[POS_No_Installed__c] AS float) > 0
),
POS_Photos AS (
    SELECT p.[OMNIISG2__Compliance_Record__c] AS [Compliance_ID], MAX(p.[OMNIISG1__Large_Thumbnail_Link__c]) AS [Photo_Link]
    FROM [dbo].[OMNIISG1__Photo_Attachment__c] p
    INNER JOIN POS_Rows pr
        ON pr.[Compliance_ID] = p.[OMNIISG2__Compliance_Record__c]
    WHERE p.[IsDeleted] = 0
    GROUP BY p.[OMNIISG2__Compliance_Record__c]
)
SELECT{_visit_store_columns()}
    ,pr.[Compliance_ID]
    ,pr.[Item]
    ,pr.[New_Maintained]
    ,pr.[Installed]
    ,ph.[Photo_Link]
FROM POS_Rows pr
INNER JOIN Filtered_Visits fv
    ON fv.[Visit_ID] = pr.[Visit_ID]
LEFT JOIN POS_Photos ph
    ON ph.[Compliance_ID] = pr.[Compliance_ID]
LEFT JOIN [dbo].[OMNIISG1__Store__c] s
    ON s.[Id] = fv.[Store_ID]
{_EXCLUDED_STORES_WHERE}
"""


def pos_item_code(item: Any) -> str | None:
    """Campaign activation code from a POS item name ("CEL022 BRAND_X FSDU" -> "CEL022")."""
    match = POS_ITEM_CODE_RE.search(str(item or "").upper())
    return match.group(1) if match else None


def scheduled_visits_sql(since: date = VISITS_SINCE) -> str:
    return f"""
-- f_ScheduledVisits: every Agency call scheduled in the Client projects with its outcome (Coverage = Complete / scheduled)
SELECT
     v.[Id]                                         AS [Visit_ID]
    ,v.[OMNIISG1__Store__c]                         AS [Store_ID]
    ,v.[OMNIISG1__Project__c]                       AS [Project_ID]
    ,ISNULL(UPPER(TRIM(s.[Name])), 'NA')            AS [Store]
    ,ISNULL(UPPER(TRIM(s.[Badge__c])), 'NA')        AS [Badge]
    ,ISNULL(UPPER(TRIM(s.[LR_Code__c])), 'NA')      AS [LR_Code]
    ,UPPER(TRIM(CAST(s.[PFS_Reference_No__c] AS nvarchar(50)))) AS [PFS_Ref]
    ,v.[OMNIISG1__Start_Date_Time__c]               AS [Start_DateTime]
    ,CAST(v.[OMNIISG1__Start_Date_Time__c] AS DATE) AS [Visit_Date]
    ,v.[OMNIISG1__Visit_Status__c]                  AS [Status]
FROM [dbo].[OMNIISG1__Visit__c] v
LEFT JOIN [dbo].[OMNIISG1__Store__c] s
    ON s.[Id] = v.[OMNIISG1__Store__c]
WHERE v.[IsDeleted] = 0
  AND v.[OMNIISG1__Start_Date_Time__c] >= '{since:%Y%m%d}'
  AND v.[OMNIISG1__Visit_Status__c] IN ({_sql_list(SCHEDULED_STATUSES)})
  AND v.[OMNIISG1__Project__c] IN ({_sql_list(CLIENT_PROJECT_IDS)})
  AND EXISTS (
        SELECT 1
        FROM [dbo].[User] u
        WHERE u.[Id] = v.[OwnerId]
          AND u.[IsActive] = 1
          AND u.[Email] LIKE '%@example.com'
    )
  AND UPPER(ISNULL(s.[Name], '')) NOT LIKE '%TRAINING STORE%'
  AND UPPER(ISNULL(s.[Name], '')) NOT LIKE '%TEST STORE%'
"""


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _select_driver(config: SqlSourceConfig, installed: Iterable[str]) -> str:
    installed = list(installed)
    if config.driver:
        if config.driver not in installed:
            raise SqlSourceError(f"ODBC driver '{config.driver}' is not installed.")
        return config.driver
    for driver in PREFERRED_ODBC_DRIVERS:
        if driver in installed:
            return driver
    raise SqlSourceError("No SQL Server ODBC driver found; install 'ODBC Driver 18 for SQL Server'.")


def connection_string(config: SqlSourceConfig, driver: str) -> str:
    return (
        f"DRIVER={{{driver}}};SERVER={config.server};DATABASE={config.database};"
        "Trusted_Connection=yes;Encrypt=yes;TrustServerCertificate=yes;ApplicationIntent=ReadOnly;"
    )


def _execute_query(sql: str, config: SqlSourceConfig, holder: dict[str, Any]) -> pd.DataFrame:
    try:
        import pyodbc
    except ImportError as error:
        raise SqlSourceError("pyodbc is not installed; run 'pip install -r requirements.txt'.") from error
    driver = _select_driver(config, pyodbc.drivers())
    try:
        connection = wrap_driver(pyodbc.connect(
            connection_string(config, driver), timeout=config.login_timeout_seconds, autocommit=True,
        ), driver)
    except pyodbc.Error as error:
        raise SqlSourceError(
            f"Cannot reach Field System SQL ({config.server}). Connect to the company VPN and retry. {error}"
        ) from error
    try:
        connection.timeout = config.query_timeout_seconds
        cursor = connection.cursor()
        holder["cursor"] = cursor
        cursor.execute(sql)
        columns = [column[0] for column in cursor.description]
        return pd.DataFrame.from_records(cursor.fetchall(), columns=columns)
    except pyodbc.Error as error:
        raise SqlSourceError(f"Field System SQL query failed: {error}") from error
    finally:
        connection.close()


def _query_frame(sql: str, config: SqlSourceConfig) -> pd.DataFrame:
    """Run ``sql`` with a hard deadline so a stalled VPN/server never hangs the dashboard."""
    outcome: dict[str, Any] = {}
    holder: dict[str, Any] = {}

    def work() -> None:
        try:
            outcome["frame"] = _execute_query(sql, config, holder)
        except BaseException as error:  # noqa: BLE001 - re-raised on the caller thread
            outcome["error"] = error

    worker = threading.Thread(target=work, name="field-system-sql", daemon=True)
    worker.start()
    worker.join(config.query_timeout_seconds + config.login_timeout_seconds)
    if worker.is_alive():
        cursor = holder.get("cursor")
        if cursor is not None:
            try:
                cursor.cancel()
            except Exception:  # noqa: BLE001 - best effort; the daemon thread is abandoned
                pass
        raise SqlSourceError(
            f"Field System SQL did not respond within {config.query_timeout_seconds}s "
            "(check the company VPN); new-source weeks were omitted."
        )
    if "error" in outcome:
        raise outcome["error"]
    return outcome["frame"]


def _extract_path(name: str, config: SqlSourceConfig, sql: str) -> Path:
    identity = f"{config.server}|{config.database}|{sql}"
    return EXTRACT_CACHE_DIR / f"{name}-{hashlib.sha1(identity.encode('utf-8')).hexdigest()[:12]}.json"


def _json_safe(value: Any) -> Any:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def _write_extract(path: Path, frame: pd.DataFrame, extracted_at: float) -> None:
    payload = {
        "extracted_at": extracted_at,
        "columns": [str(column) for column in frame.columns],
        "rows": [[_json_safe(value) for value in row] for row in frame.itertuples(index=False, name=None)],
    }
    atomic_write_text(path, json.dumps(payload))


def _read_extract(path: Path) -> tuple[float, pd.DataFrame] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return float(payload["extracted_at"]), pd.DataFrame(payload["rows"], columns=payload["columns"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _with_extract_info(frame: pd.DataFrame, mode: str, extracted_at: float, error: str | None = None) -> pd.DataFrame:
    out = frame.copy()
    out.attrs["extract"] = {
        "mode": mode,
        "extracted_at": datetime.fromtimestamp(extracted_at).isoformat(timespec="seconds"),
        **({"error": error} if error else {}),
    }
    return out


def extract_info(frame: pd.DataFrame) -> dict[str, Any]:
    return dict(frame.attrs.get("extract", {}))


def _cached_frame(name: str, sql: str, config: SqlSourceConfig) -> pd.DataFrame:
    """Live extract with a short reuse window, falling back to the last good extract on failure."""
    path = _extract_path(name, config, sql)
    key = (name, str(path))
    now = time.time()
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached and now - cached[0] < CACHE_TTL_SECONDS:
            return cached[1].copy()
    stored = _read_extract(path)
    if stored and now - stored[0] < CACHE_TTL_SECONDS:
        frame = _with_extract_info(stored[1], "recent-extract", stored[0])
    else:
        try:
            frame = _with_extract_info(_query_frame(sql, config), "live", now)
            _write_extract(path, frame, now)
        except SqlSourceError as error:
            if not stored or now - stored[0] > STALE_EXTRACT_MAX_AGE_SECONDS:
                raise
            frame = _with_extract_info(stored[1], "stale-extract", stored[0], str(error))
    with _CACHE_LOCK:
        _CACHE[key] = (now, frame)
    return frame.copy()


def _standardize_visit_frame(raw: pd.DataFrame, numeric_columns: Iterable[str]) -> pd.DataFrame:
    frame = raw.rename(columns={
        "Visit_ID": "visit_id", "Survey_ID": "survey_id", "Store_ID": "store_id", "Store": "store",
        "Badge": "badge", "LR_Code": "lr_code", "Start_DateTime": "start_datetime", "Visit_Date": "visit_date",
        "Total_Facings": "total_facings", "Client_Facings": "client_facings",
        "Cases_Ordered_Flag": "cases_ordered_flag", "Cases_Ordered": "cases_ordered", "Supplier": "supplier",
        "PFS_Ref": "pfs_ref", "Project_ID": "project_id",
    }).copy()
    frame["visit_date"] = pd.to_datetime(frame["visit_date"]).dt.date
    frame["start_datetime"] = pd.to_datetime(frame["start_datetime"])
    for column in numeric_columns:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    for column in ("badge", "store", "lr_code"):
        frame[column] = frame[column].astype("string").str.strip().str.upper()
    if "pfs_ref" in frame:
        frame["pfs_ref"] = frame["pfs_ref"].astype("string").str.strip().str.upper().fillna("")
    if "project_id" in frame:
        frame["project_id"] = frame["project_id"].astype("string").str.strip().fillna("")
    frame.attrs["extract"] = extract_info(raw)
    return frame


def load_share_visits(config: SqlSourceConfig | None = None, *, since: date = VISITS_SINCE) -> pd.DataFrame:
    config = config or SqlSourceConfig.from_env()
    raw = _cached_frame("share-of-space", share_of_space_sql(since), config)
    return _standardize_visit_frame(raw, ("total_facings", "client_facings"))


def load_order_visits(config: SqlSourceConfig | None = None, *, since: date = VISITS_SINCE) -> pd.DataFrame:
    config = config or SqlSourceConfig.from_env()
    raw = _cached_frame("orders", orders_sql(since), config)
    frame = _standardize_visit_frame(raw, ("cases_ordered",))
    frame["supplier"] = frame["supplier"].astype("string").str.strip()
    return frame


def load_scheduled_visits(config: SqlSourceConfig | None = None, *, since: date = VISITS_SINCE) -> pd.DataFrame:
    config = config or SqlSourceConfig.from_env()
    raw = _cached_frame("scheduled-visits", scheduled_visits_sql(since), config)
    frame = _standardize_visit_frame(raw.rename(columns={"Status": "status"}), ())
    frame["status"] = frame["status"].astype("string").str.strip()
    frame["iso_week"] = frame["visit_date"].map(iso_week_label)
    return frame


@dataclass(frozen=True)
class CoverageSnapshot:
    completed_visits: int
    scheduled_visits: int
    stores_visited: int
    stores_scheduled: int

    @property
    def value(self) -> float | None:
        return self.completed_visits / self.scheduled_visits if self.scheduled_visits else None


def coverage_snapshot(frame: pd.DataFrame, weeks: Iterable[str]) -> CoverageSnapshot:
    """Completed vs scheduled store-days in the given ISO weeks; a store-day counts once however many calls it had."""
    labels = {str(week).strip() for week in weeks}
    if frame.empty or not labels:
        return CoverageSnapshot(0, 0, 0, 0)
    week_of = frame["iso_week"] if "iso_week" in frame else frame["visit_date"].map(iso_week_label)
    window = frame[week_of.isin(labels)]
    scheduled = window[["store_id", "visit_date"]].drop_duplicates()
    completed = window.loc[window["status"] == "Complete", ["store_id", "visit_date"]].drop_duplicates()
    return CoverageSnapshot(
        completed_visits=int(len(completed)), scheduled_visits=int(len(scheduled)),
        stores_visited=int(completed["store_id"].nunique()), stores_scheduled=int(scheduled["store_id"].nunique()),
    )


@dataclass(frozen=True)
class RollingCoverage:
    stores_visited: int
    total_stores: int
    visits: int

    @property
    def value(self) -> float | None:
        return self.stores_visited / self.total_stores if self.total_stores else None


def rolling_coverage(visit_days: pd.DataFrame, stores: Iterable[str], as_of: date, *, weeks: int = 4) -> RollingCoverage:
    """Coverage as the deck defines it (agreed 7 October 2026): the share of journey-plan stores (PFS refs) with a
    completed call in the ``weeks`` ISO weeks to ``as_of``, never period to date. ``visit_days`` holds one row per
    completed call ("pfs", "visit_date") from either system; a store-day counts once."""
    refs = {" ".join(str(store).upper().split()) for store in stores if str(store).strip()}
    if visit_days.empty or not refs:
        return RollingCoverage(0, len(refs), 0)
    start = as_of - timedelta(days=7 * weeks - 1)
    days = visit_days[(visit_days["visit_date"] >= start) & (visit_days["visit_date"] <= as_of)
                      & visit_days["pfs"].isin(refs)][["pfs", "visit_date"]].drop_duplicates()
    return RollingCoverage(stores_visited=int(days["pfs"].nunique()), total_stores=len(refs), visits=int(len(days)))


def brandd_checks_sql(since: date = VISITS_SINCE) -> str:
    return f"""
-- f_BranddChecks: one row per qualifying visit that answered "Are you capturing BRANDD distribution?"
WITH {_visit_scope_cte(since)},
Target_Allocations AS (
    SELECT qa.[Id] AS [Allocation_ID], q.[Name] AS [Question]
    FROM [dbo].[OMNIISG1__Question_Allocation__c] qa
    INNER JOIN [dbo].[OMNIISG1__Question__c] q
        ON q.[Id] = qa.[OMNIISG1__Question__c]
    WHERE q.[Name] IN ({_sql_list((BRANDD_CAPTURING_QUESTION, BRANDD_FLAVOURS_QUESTION))})
),
Visit_Answers AS (
    SELECT
         a.[OMNIISG1__Visit__c]                AS [Visit_ID]
        ,ta.[Question]                         AS [Question]
        ,a.[OMNIISG1__Answer__c]               AS [Answer_Text]
        ,a.[OMNIISG1__Multi_Select_Answers__c] AS [Multi_Select]
    FROM [dbo].[OMNIISG1__Answer__c] a
    INNER JOIN Target_Allocations ta
        ON ta.[Allocation_ID] = a.[OMNIISG1__Question_Allocation__c]
    INNER JOIN Filtered_Visits fv
        ON fv.[Visit_ID] = a.[OMNIISG1__Visit__c]
    WHERE a.[IsDeleted] = 0
)
SELECT
     fv.[Visit_ID]
    ,fv.[Store_ID]
    ,fv.[Project_ID]
    ,ISNULL(UPPER(TRIM(s.[Name])), 'NA')       AS [Store]
    ,ISNULL(UPPER(TRIM(s.[Badge__c])), 'NA')   AS [Badge]
    ,ISNULL(UPPER(TRIM(s.[LR_Code__c])), 'NA') AS [LR_Code]
    ,fv.[Start_DateTime]
    ,fv.[Visit_Date]
    ,MAX(CASE WHEN va.[Question] = '{BRANDD_CAPTURING_QUESTION}' THEN va.[Answer_Text] END) AS [Capturing]
    ,MAX(CASE WHEN va.[Question] = '{BRANDD_FLAVOURS_QUESTION}' THEN va.[Multi_Select] END) AS [Flavours]
FROM Filtered_Visits fv
INNER JOIN Visit_Answers va
    ON va.[Visit_ID] = fv.[Visit_ID]
LEFT JOIN [dbo].[OMNIISG1__Store__c] s
    ON s.[Id] = fv.[Store_ID]
{_EXCLUDED_STORES_WHERE}
GROUP BY {_VISIT_STORE_GROUP_BY}
"""


def store_off_licence_sql() -> str:
    return """
-- d_StoreOffLicence: store master LR codes (for the BRANDD report store mapping) and the off-licence store field
SELECT
     s.[Id]                                                AS [Store_ID]
    ,ISNULL(UPPER(TRIM(s.[Badge__c])), 'NA')               AS [Badge]
    ,UPPER(TRIM(s.[LR_Code__c]))                           AS [LR_Code]
    ,s.[Is_there_an_Off_Licence_in_this_store__c]          AS [Off_Licence]
FROM [dbo].[OMNIISG1__Store__c] s
WHERE s.[IsDeleted] = 0
"""


def load_brandd_checks(config: SqlSourceConfig | None = None, *, since: date = VISITS_SINCE) -> pd.DataFrame:
    config = config or SqlSourceConfig.from_env()
    raw = _cached_frame("brandd-checks", brandd_checks_sql(since), config)
    frame = _standardize_visit_frame(raw, ())
    frame["capturing"] = raw["Capturing"].astype("string").str.strip().str.upper()
    frame["flavours"] = raw["Flavours"].astype("string").fillna("").str.upper()
    return frame.drop(columns=["Capturing", "Flavours"], errors="ignore")


def load_store_off_licence(config: SqlSourceConfig | None = None) -> pd.DataFrame:
    config = config or SqlSourceConfig.from_env()
    raw = _cached_frame("store-off-licence", store_off_licence_sql(), config)
    frame = raw.rename(columns={"Store_ID": "store_id", "Badge": "badge", "LR_Code": "lr_code",
                                "Off_Licence": "off_licence"}).copy()
    frame["off_licence"] = frame["off_licence"].astype("string").str.strip().str.upper()
    frame["lr_code"] = frame["lr_code"].astype("string").str.strip().str.upper()
    frame["badge"] = frame["badge"].astype("string").str.strip().str.upper()
    frame.attrs["extract"] = extract_info(raw)
    return frame


def load_cooler_sizes(config: SqlSourceConfig | None = None, *, since: date = VISITS_SINCE) -> pd.DataFrame:
    config = config or SqlSourceConfig.from_env()
    raw = _cached_frame("cooler-size", cooler_size_sql(since), config)
    frame = _standardize_visit_frame(raw.rename(columns={"Cooler_Size": "cooler_size", "PFS_Ref": "pfs_ref"}), ())
    frame["cooler_size"] = frame["cooler_size"].astype("string").str.strip()
    frame["pfs_ref"] = frame["pfs_ref"].astype("string").str.strip().str.upper()
    return frame


def load_secondary_coolers(config: SqlSourceConfig | None = None, *, since: date = VISITS_SINCE) -> pd.DataFrame:
    config = config or SqlSourceConfig.from_env()
    raw = _cached_frame("secondary-coolers", secondary_coolers_sql(since), config)
    frame = _standardize_visit_frame(raw.rename(columns={"Has_Secondary": "has_secondary", "Cooler_Types": "cooler_types"}), ())
    frame["has_secondary"] = frame["has_secondary"].astype("string").str.strip().str.upper()
    frame["cooler_types"] = frame["cooler_types"].astype("string").fillna("")
    return frame


def load_additional_features(config: SqlSourceConfig | None = None, *, since: date = VISITS_SINCE) -> pd.DataFrame:
    """One row per feature achieved (blank and "None" slots dropped)."""
    config = config or SqlSourceConfig.from_env()
    raw = _cached_frame("additional-features", additional_features_sql(since), config)
    frame = _standardize_visit_frame(raw, ())
    slots = [f"Feature_{number}" for number in range(1, len(ADDITIONAL_FEATURE_QUESTIONS) + 1)]
    keys = [column for column in frame.columns if column not in slots]
    long = frame.melt(id_vars=keys, value_vars=slots, var_name="slot", value_name="feature")
    long["feature"] = long["feature"].astype("string").str.strip()
    long = long[long["feature"].notna() & (long["feature"] != "") & (long["feature"].str.upper() != "NONE")]
    long = long.reset_index(drop=True)
    long.attrs["extract"] = frame.attrs.get("extract", {})
    return long


STORE_OWNED_COOLER = "Store owned cooler"


def load_pos_placements(config: SqlSourceConfig | None = None, *, since: date = POS_PLACEMENTS_SINCE) -> pd.DataFrame:
    """One row per POS item installed at a visit, with its activation code, New / Maintained and photo link."""
    config = config or SqlSourceConfig.from_env()
    raw = _cached_frame("pos-placements", pos_placements_sql(since), config)
    frame = _standardize_visit_frame(raw.rename(columns={
        "Compliance_ID": "compliance_id", "Item": "item", "New_Maintained": "new_maintained",
        "Installed": "installed", "Photo_Link": "photo_link",
    }), ("installed",))
    frame["item"] = frame["item"].astype("string").str.strip()
    frame["code"] = frame["item"].map(pos_item_code).astype("string")
    frame["new_maintained"] = frame["new_maintained"].astype("string").str.strip().str.title()
    frame["photo_link"] = frame["photo_link"].astype("string").str.strip()
    return frame


def secondary_cooler_types(value: Any) -> list[str]:
    """Split a Q0000000122 multi-select answer into tidy cooler types ("Mandarin  - Slim 105" -> "Mandarin - Slim 105")."""
    types = []
    for part in str(value or "").split(";"):
        name = " ".join(part.split())
        if name and name not in types:
            types.append(name)
    return types


@dataclass(frozen=True)
class SecondaryCoolerSnapshot:
    as_of: date
    counts: dict[str, int]
    stores_audited: int
    stores_with_secondary: int
    store_owned: int


def secondary_coolers_snapshot(frame: pd.DataFrame, as_of: date) -> SecondaryCoolerSnapshot:
    """Client secondary coolers in the estate: each store's latest audit answer on or before ``as_of``, by type."""
    latest = latest_store_visits(frame, as_of)
    if latest.empty:
        return SecondaryCoolerSnapshot(as_of, {}, 0, 0, 0)
    latest = latest.drop_duplicates("store_id")
    with_secondary = latest[latest["has_secondary"] == "YES"]
    counts: dict[str, int] = {}
    store_owned = 0
    for value in with_secondary["cooler_types"]:
        for name in secondary_cooler_types(value):
            if name.upper() == STORE_OWNED_COOLER.upper():
                store_owned += 1
            else:
                counts[name] = counts.get(name, 0) + 1
    return SecondaryCoolerSnapshot(
        as_of=as_of, counts=dict(sorted(counts.items(), key=lambda item: (-item[1], item[0]))),
        stores_audited=int(latest["store_id"].nunique()), stores_with_secondary=int(with_secondary["store_id"].nunique()),
        store_owned=store_owned,
    )


def iso_week_label(value: date) -> str:
    iso = value.isocalendar()
    return f"W{iso.week} {iso.year}"


def iso_week_start(week_label: str) -> date:
    return iso_week_end(week_label) - timedelta(days=6)


def iso_week_end(week_label: str) -> date:
    week_text, year_text = str(week_label).strip().lstrip("Ww").split()
    return date.fromisocalendar(int(year_text), int(week_text), 7)


def _store_keys(values: pd.Series) -> pd.Series:
    return values.astype("string").fillna("").map(lambda text: " ".join(str(text).upper().split()))


def record_channels(frame: pd.DataFrame, tdr_stores: Any = None, *, by_store: bool = False) -> pd.Series:
    """Each record's channel (agreed 8 October 2026, as the dashboard's Record Channel): BrandX for the BrandX rep's
    ROI BrandX Project records whatever the store; else TDR at a TDR-team store (``tdr_stores``: the journey plan's
    TDR team, with ``lr_codes`` and ``pfs_refs``); else Grocery at RetailerA and RetailerE; else Convenience (Impulse).
    ``by_store`` channels a record by its store alone: store facts (main cooler size, secondary coolers, BRANDD range)
    belong to the store whoever recorded them, as the dashboard's store tiers take every rep's answer."""
    badge = frame["badge"].astype("string").str.strip().str.upper()
    channels = pd.Series(IMPULSE_CHANNEL, index=frame.index, dtype="object")
    channels[badge.isin(GROCERY_BADGES).fillna(False).astype(bool)] = GROCERY_CHANNEL
    if tdr_stores is not None:
        at_tdr = pd.Series(False, index=frame.index)
        if "lr_code" in frame:
            at_tdr |= _store_keys(frame["lr_code"]).isin(tdr_stores.lr_codes)
        if "pfs_ref" in frame:
            at_tdr |= _store_keys(frame["pfs_ref"]).isin(tdr_stores.pfs_refs)
        channels[at_tdr] = TDR_CHANNEL
    if "project_id" in frame and not by_store:
        brand_x = frame["project_id"].astype("string").str.strip().eq(BRAND_X_PROJECT_ID).fillna(False).astype(bool)
        channels[brand_x] = BRAND_X_CHANNEL
    return channels


def scope_visits(
    frame: pd.DataFrame, *, channel_name: str, badges: Iterable[str] = (), tdr_stores: Any = None,
    by_store: bool = False,
) -> pd.DataFrame:
    """The channel's own records (`record_channels`: Grocery = RetailerA/RetailerE, Impulse = every other store, and neither
    holds the BrandX rep's or TDR-team records; ``by_store`` for store facts) and any badge filter."""
    if frame.empty:
        return frame.copy()
    wanted = channel_name if channel_name in (GROCERY_CHANNEL, BRAND_X_CHANNEL, TDR_CHANNEL) else IMPULSE_CHANNEL
    scoped = frame[record_channels(frame, tdr_stores, by_store=by_store) == wanted]
    selected = {str(value).strip().upper() for value in badges if str(value).strip()}
    if selected:
        scoped = scoped[scoped["badge"].astype("string").str.upper().isin(selected)]
    return scoped.copy()


def latest_store_visits(frame: pd.DataFrame, as_of: date) -> pd.DataFrame:
    """Rows for each store's most recent visit on or before ``as_of`` (all rows of that visit)."""
    if frame.empty:
        return frame.copy()
    eligible = frame[frame["visit_date"] <= as_of]
    if eligible.empty:
        return eligible.copy()
    visits = eligible[["store_id", "visit_id", "start_datetime"]].drop_duplicates("visit_id")
    latest = (
        visits.sort_values(["store_id", "start_datetime", "visit_id"], ascending=[True, False, False], kind="stable")
        .drop_duplicates("store_id", keep="first")["visit_id"]
    )
    return eligible[eligible["visit_id"].isin(set(latest))].copy()


@dataclass(frozen=True)
class ShareSnapshot:
    as_of: date
    numerator: float
    denominator: float
    stores: int
    captures: int
    faulty_captures: int

    @property
    def value(self) -> float | None:
        return self.numerator / self.denominator if self.denominator > 0 else None


def correct_share_captures(frame: pd.DataFrame) -> pd.DataFrame:
    """Captures that pass the ROI Share of Shelf dashboard's Capture Check = "Correct" (agreed 6 October 2026):
    Client facings below total facings and a total above zero. Client at or above total, or no total, is faulty.
    No upper limit on the total, as the dashboard (agreed 8 October 2026, withdrawing the 1,500-facing rule); captures
    listed in INVALID_SHARE_CAPTURES (confirmed keying errors) are faulty too."""
    if frame.empty:
        return frame.copy()
    client = pd.to_numeric(frame["client_facings"], errors="coerce").fillna(0)
    total = pd.to_numeric(frame["total_facings"], errors="coerce").fillna(0)
    listed = frame["visit_id"].isin(INVALID_SHARE_CAPTURES) if "visit_id" in frame else False
    return frame[(client < total) & (total > 0) & ~listed].copy()


def captures_taken(frame: pd.DataFrame, as_of: date, start: date | None = None) -> pd.DataFrame:
    """Captures taken from ``start`` (default: the Monday of the ISO week ending ``as_of``) to ``as_of``."""
    if frame.empty:
        return frame.copy()
    start = start or as_of - timedelta(days=6)
    return frame[(frame["visit_date"] >= start) & (frame["visit_date"] <= as_of)].copy()


def share_captures(frame: pd.DataFrame, as_of: date, start: date | None = None) -> pd.DataFrame:
    """The Correct captures taken in the week ending ``as_of`` (or from ``start``): the captures the dashboard's
    [% Share of Space] counts for that week (agreed 8 October 2026). A store captured twice counts twice; captures
    from earlier weeks never count."""
    return correct_share_captures(captures_taken(frame, as_of, start))


def share_snapshot(frame: pd.DataFrame, as_of: date, start: date | None = None) -> ShareSnapshot:
    """Summed Client / summed total facings over the Correct captures taken in the week ending ``as_of`` (or from
    ``start``, e.g. a period's first day), as the dashboard's [% Share of Space] for the week."""
    taken = captures_taken(frame, as_of, start)
    correct = correct_share_captures(taken)
    return ShareSnapshot(
        as_of=as_of,
        numerator=float(correct["client_facings"].fillna(0).sum()) if not correct.empty else 0.0,
        denominator=float(correct["total_facings"].fillna(0).sum()) if not correct.empty else 0.0,
        stores=int(correct["store_id"].nunique()) if not correct.empty else 0,
        captures=len(correct),
        faulty_captures=len(taken) - len(correct),
    )


def canonical_supplier(name: Any) -> str | None:
    if name is None or pd.isna(name) or not str(name).strip():
        return None
    key = normalize_supplier_key(str(name))
    return _CANONICAL_TOP_SUPPLIERS.get(key, key)


@dataclass(frozen=True)
class CasesSnapshot:
    as_of: date
    total: float
    stores: int
    by_supplier: dict[str, float]


def cases_snapshot(frame: pd.DataFrame, as_of: date) -> CasesSnapshot:
    """Orders taken on visits in the ISO week ending ``as_of`` (each store's latest visit that week), as the PFS cases
    model counted them (agreed 7 October 2026): a store's earlier orders are never counted again in a later week."""
    if not frame.empty:
        frame = frame[(frame["visit_date"] >= as_of - timedelta(days=6)) & (frame["visit_date"] <= as_of)]
    latest = latest_store_visits(frame, as_of)
    if latest.empty:
        return CasesSnapshot(as_of=as_of, total=0.0, stores=0, by_supplier={})
    cases = latest["cases_ordered"].fillna(0)
    suppliers = latest["supplier"].map(canonical_supplier)
    by_supplier = (
        pd.DataFrame({"supplier": suppliers, "cases": cases})
        .dropna(subset=["supplier"])
        .groupby("supplier")["cases"].sum()
    )
    return CasesSnapshot(
        as_of=as_of,
        total=float(cases.sum()),
        stores=int(latest["store_id"].nunique()),
        by_supplier={str(name): float(value) for name, value in by_supplier.items() if value > 0},
    )
