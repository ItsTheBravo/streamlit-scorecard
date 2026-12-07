import os
from typing import Any

import pandas as pd
import plotly.express as px
import requests
import streamlit as st
from requests.exceptions import RequestException

from auth import CACHE_FILE_PATH, PBI_SCOPE, get_token

PBI_API_BASE = "https://api.powerbi.com/v1.0/myorg"


def _require_token() -> str:
    token = st.session_state.get("pbi_access_token")
    if not token:
        raise RuntimeError("No access token found. Sign in first.")
    return token


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    rename_map: dict[str, str] = {}
    for col in df.columns:
        if "[" in col and "]" in col:
            rename_map[col] = col.split("[", 1)[1].rstrip("]")
        else:
            rename_map[col] = col
    return df.rename(columns=rename_map)


def _metric_number(row: pd.Series, column_name: str) -> float | None:
    if column_name not in row.index:
        raise RuntimeError(f"Expected column '{column_name}' was not returned by the KPI query.")
    value = row[column_name]
    if pd.isna(value):
        return None
    return float(value)


def _format_line_value(value: Any, tick_format: str | None) -> str:
    if value is None or pd.isna(value):
        return ""
    numeric_value = float(value)
    if tick_format:
        try:
            return format(numeric_value, tick_format)
        except ValueError:
            return f"{numeric_value:,.0f}"
    return f"{numeric_value:,.0f}"


def _apply_line_chart_style(fig: Any, *, tick_format: str | None = None) -> None:
    for trace in fig.data:
        y_values = getattr(trace, "y", None)
        if y_values is None:
            continue
        labels = [_format_line_value(value, tick_format) for value in y_values]
        trace.update(
            mode="lines+markers+text",
            text=labels,
            textposition="top center",
            cliponaxis=False,
        )
    fig.update_yaxes(
        visible=False,
        showticklabels=False,
        showgrid=False,
        zeroline=False,
        ticks="",
        title_text=None,
    )
    fig.update_layout(yaxis_title=None)


def execute_dax_query(
    access_token: str,
    workspace_id: str,
    dataset_id: str,
    dax_query: str,
    verify_ssl: bool,
) -> pd.DataFrame:
    url = f"{PBI_API_BASE}/groups/{workspace_id}/datasets/{dataset_id}/executeQueries"
    payload = {
        "queries": [{"query": dax_query}],
        "serializerSettings": {"includeNulls": True},
    }
    response = requests.post(
        url,
        headers=_headers(access_token),
        json=payload,
        timeout=60,
        verify=verify_ssl,
    )
    response.raise_for_status()
    body = response.json()

    if body.get("error"):
        raise RuntimeError(str(body["error"]))

    results = body.get("results") or []
    if not results:
        return pd.DataFrame()

    tables = results[0].get("tables") or []
    if not tables:
        return pd.DataFrame()

    rows = tables[0].get("rows") or []
    if not rows:
        return pd.DataFrame()

    return _normalize_columns(pd.DataFrame(rows))


@st.cache_data(ttl=300)
def list_semantic_models(
    access_token: str,
    workspace_id: str,
    verify_ssl: bool,
) -> list[dict[str, Any]]:
    url = f"{PBI_API_BASE}/groups/{workspace_id}/datasets"
    response = requests.get(url, headers=_headers(access_token), timeout=30, verify=verify_ssl)
    response.raise_for_status()
    body = response.json()
    return body.get("value") or []


def main() -> None:
    st.set_page_config(page_title="Client Semantic Dashboard", layout="wide")
    st.title("Client Semantic Model Dashboard")
    st.caption("Streamlit dashboard powered by Power BI semantic model DAX queries.")

    default_workspace = os.getenv("PBI_WORKSPACE_ID", "")
    default_dataset = os.getenv("PBI_DATASET_ID", "")
    default_cooler_dataset = os.getenv("PBI_COOLER_DATASET_ID", "")
    default_activations_dataset = os.getenv("PBI_ACTIVATIONS_DATASET_ID", "")
    default_epos_dataset = os.getenv("PBI_EPOS_DATASET_ID", "")
    default_client_id = os.getenv("PBI_CLIENT_ID", "1950a258-227b-4e31-a9cf-717495945fc2")
    default_tenant_id = os.getenv("PBI_TENANT_ID", "organizations")
    verify_ssl_default = os.getenv("PBI_VERIFY_SSL", "true").lower() == "true"

    with st.sidebar:
        st.header("Connection")
        tenant_id = st.text_input("Tenant ID", value=default_tenant_id)
        client_id = st.text_input("Client ID", value=default_client_id)
        st.caption(f"Token cache: `{CACHE_FILE_PATH}`")
        workspace_id = st.text_input("Workspace ID", value=default_workspace)
        cooler_dataset_id = st.text_input("Cooler dataset fallback ID", value=default_cooler_dataset)
        activations_dataset_id = st.text_input("Activations dataset fallback ID", value=default_activations_dataset)
        epos_dataset_id = st.text_input("EPOS dataset fallback ID", value=default_epos_dataset)
        verify_ssl = st.checkbox("Verify SSL certificates", value=verify_ssl_default)
        if not verify_ssl:
            st.warning("SSL verification is disabled for API calls in this session.")

        if st.button("Sign in (Device Code)", type="primary"):
            try:
                token_result = get_token(
                    scopes=[PBI_SCOPE],
                    client_id=client_id,
                    tenant_id=tenant_id,
                    allow_interactive=True,
                    message_handler=st.info,
                )
                st.session_state["pbi_access_token"] = token_result["access_token"]
                auth_source = token_result.get("auth_source", "")
                if auth_source == "silent":
                    st.success("Signed in from shared cache (silent).")
                else:
                    st.success("Authentication complete (device code).")
            except RuntimeError as error:
                st.error(str(error))

    token = st.session_state.get("pbi_access_token")
    if not token:
        try:
            token_result = get_token(
                scopes=[PBI_SCOPE],
                client_id=client_id,
                tenant_id=tenant_id,
                allow_interactive=False,
            )
            token = token_result["access_token"]
            st.session_state["pbi_access_token"] = token
            st.caption("Using shared cached auth token (silent).")
        except RuntimeError:
            st.info("Sign in from the sidebar to load semantic model data.")
            return

    try:
        datasets = list_semantic_models(access_token=token, workspace_id=workspace_id, verify_ssl=verify_ssl)
    except RequestException as error:
        st.error(f"Failed to list semantic models: {error}")
        return

    if not datasets:
        st.error("No semantic models found in this workspace, or access is missing.")
        return

    options = {f"{d.get('name', 'Unnamed')} ({d.get('id', '')})": d.get("id", "") for d in datasets}
    labels = list(options.keys())
    default_index = 0
    if default_dataset:
        for idx, label in enumerate(labels):
            if options[label] == default_dataset:
                default_index = idx
                break

    selected_label = st.selectbox("Semantic model", options=labels, index=default_index)
    dataset_id = options[selected_label] or default_dataset
    if not dataset_id:
        st.error("No semantic model id selected.")
        return

    col_a, col_b = st.columns([1, 1])
    with col_a:
        load_btn = st.button("Load dashboard data", type="primary")
    with col_b:
        st.caption(f"Workspace: `{workspace_id}`")
        st.caption(f"Semantic model ID: `{dataset_id}`")

    if not load_btn:
        return

    kpi_query = """
EVALUATE
ROW(
    "Visit Count", [Visit Count],
    "Answer Count", [Answer Count],
    "Photo Count", [Photo Count],
    "Store Count", [Store Count],
    "Product Count", [Product Count],
    "Coverage %", [Coverage %],
    "Distribution %", [Distribution %],
    "Cases Transferred", [Cases Transferred],
    "Share of Shelf %", [Share of Shelf %]
)
"""
    trend_query = """
EVALUATE
TOPN(
    24,
    SUMMARIZECOLUMNS(
        'Calendar'[MonthnYear],
        'Calendar'[Month Year],
        "Visit Count", [Visit Count],
        "Answer Count", [Answer Count]
    ),
    'Calendar'[MonthnYear], DESC
)
"""
    commercial_trend_query = """
EVALUATE
TOPN(
    24,
    SUMMARIZECOLUMNS(
        'Calendar'[MonthnYear],
        'Calendar'[Month Year],
        "Coverage %", [Coverage %],
        "Distribution %", [Distribution %],
        "Share of Shelf %", [Share of Shelf %],
        "Cases Transferred", [Cases Transferred]
    ),
    'Calendar'[MonthnYear], DESC
)
"""
    region_query = """
EVALUATE
TOPN(
    20,
    SUMMARIZECOLUMNS(
        'Stores'[REGION],
        "Coverage %", [Coverage %]
    ),
    [Coverage %], DESC
)
"""
    cooler_query = """
EVALUATE
ROW(
    "Secondary Cooler Placements", [Secondary Cooler Placements],
    "FSDU Placements", [FSDU Placements],
    "Bollard Cover Placements", [Bollard Cover Placements],
    "LAMA Placements", [LAMA Placements],
    "WOW Placements", [WOW Placements],
    "Total Cooler Facings", [Total Cooler Facings Total]
)
"""
    epos_trend_query = """
EVALUATE
TOPN(
    28,
    SUMMARIZECOLUMNS(
        'WHS_Raw'[YearWeek],
        "EPOS Sales", [EPOS Sales],
        "EPOS Volume", [EPOS Volume]
    ),
    'WHS_Raw'[YearWeek], DESC
)
"""
    cooler_fallback_query = """
EVALUATE
ROW(
    "Secondary Cooler Placements",
        CALCULATE(
            SUM('Compliance section'[Number Placed]),
            KEEPFILTERS(
                FILTER(
                    'Compliance section',
                    VAR sectionName = LOWER(COALESCE('Compliance section'[Compliance Section], ""))
                    RETURN
                        CONTAINSSTRING(sectionName, "fsdu")
                            || CONTAINSSTRING(sectionName, "bollard")
                            || CONTAINSSTRING(sectionName, "lama")
                            || CONTAINSSTRING(sectionName, "wow")
                )
            )
        ),
    "FSDU Placements",
        CALCULATE(
            SUM('Compliance section'[Number Placed]),
            KEEPFILTERS(FILTER('Compliance section', CONTAINSSTRING(LOWER(COALESCE('Compliance section'[Compliance Section], "")), "fsdu")))
        ),
    "Bollard Cover Placements",
        CALCULATE(
            SUM('Compliance section'[Number Placed]),
            KEEPFILTERS(FILTER('Compliance section', CONTAINSSTRING(LOWER(COALESCE('Compliance section'[Compliance Section], "")), "bollard")))
        ),
    "LAMA Placements",
        CALCULATE(
            SUM('Compliance section'[Number Placed]),
            KEEPFILTERS(FILTER('Compliance section', CONTAINSSTRING(LOWER(COALESCE('Compliance section'[Compliance Section], "")), "lama")))
        ),
    "WOW Placements",
        CALCULATE(
            SUM('Compliance section'[Number Placed]),
            KEEPFILTERS(FILTER('Compliance section', CONTAINSSTRING(LOWER(COALESCE('Compliance section'[Compliance Section], "")), "wow")))
        ),
    "Total Cooler Facings", SUM('Total Cooler Facings'[Total Cooler Facings])
)
"""
    epos_fallback_query = """
EVALUATE
TOPN(
    28,
    SUMMARIZECOLUMNS(
        'WHS_Raw'[YearWeek],
        "EPOS Sales", SUM('WHS_Raw'[Sales]),
        "EPOS Volume", SUM('WHS_Raw'[Volume])
    ),
    'WHS_Raw'[YearWeek], DESC
)
"""

    try:
        kpi_df = execute_dax_query(token, workspace_id, dataset_id, kpi_query, verify_ssl)
        trend_df = execute_dax_query(token, workspace_id, dataset_id, trend_query, verify_ssl)
        commercial_trend_df = execute_dax_query(token, workspace_id, dataset_id, commercial_trend_query, verify_ssl)
        region_df = execute_dax_query(token, workspace_id, dataset_id, region_query, verify_ssl)
    except (RuntimeError, RequestException) as error:
        st.error(f"Query failed: {error}")
        return

    cooler_df = pd.DataFrame()
    epos_df = pd.DataFrame()
    cooler_source_dataset = ""
    epos_source_dataset = ""
    optional_query_errors: list[str] = []

    cooler_attempts: list[tuple[str, str, str]] = [(dataset_id, cooler_query, "current dataset measures")]
    if cooler_dataset_id and cooler_dataset_id != dataset_id:
        cooler_attempts.append((cooler_dataset_id, cooler_fallback_query, "cooler fallback dataset"))
    if activations_dataset_id and activations_dataset_id not in {dataset_id, cooler_dataset_id}:
        cooler_attempts.append((activations_dataset_id, cooler_fallback_query, "activations fallback dataset"))

    for ds_id, ds_query, ds_label in cooler_attempts:
        try:
            candidate = execute_dax_query(token, workspace_id, ds_id, ds_query, verify_ssl)
            if not candidate.empty:
                cooler_df = candidate
                cooler_source_dataset = ds_id
                break
        except (RuntimeError, RequestException) as error:
            optional_query_errors.append(f"Cooler/activation query failed on {ds_label} ({ds_id}): {error}")

    epos_attempts: list[tuple[str, str, str]] = [(dataset_id, epos_trend_query, "current dataset measures")]
    if epos_dataset_id and epos_dataset_id != dataset_id:
        epos_attempts.append((epos_dataset_id, epos_fallback_query, "EPOS fallback dataset"))

    for ds_id, ds_query, ds_label in epos_attempts:
        try:
            candidate = execute_dax_query(token, workspace_id, ds_id, ds_query, verify_ssl)
            if not candidate.empty:
                epos_df = candidate
                epos_source_dataset = ds_id
                break
        except (RuntimeError, RequestException) as error:
            optional_query_errors.append(f"EPOS query failed on {ds_label} ({ds_id}): {error}")

    if kpi_df.empty:
        st.warning("KPI query returned no rows.")
    else:
        try:
            row = kpi_df.iloc[0]
            c1, c2, c3, c4, c5 = st.columns(5)
            c1.metric("Visits", f"{(_metric_number(row, 'Visit Count') or 0):,.0f}")
            c2.metric("Answers", f"{(_metric_number(row, 'Answer Count') or 0):,.0f}")
            c3.metric("Photos", f"{(_metric_number(row, 'Photo Count') or 0):,.0f}")
            c4.metric("Stores", f"{(_metric_number(row, 'Store Count') or 0):,.0f}")
            c5.metric("Products", f"{(_metric_number(row, 'Product Count') or 0):,.0f}")

            b1, b2, b3, b4 = st.columns(4)
            coverage_value = _metric_number(row, "Coverage %")
            distribution_value = _metric_number(row, "Distribution %")
            cases_transferred_value = _metric_number(row, "Cases Transferred")
            share_of_shelf_value = _metric_number(row, "Share of Shelf %")

            b1.metric("Coverage", "n/a" if coverage_value is None else f"{coverage_value:.1%}")
            b2.metric("Distribution", "n/a" if distribution_value is None else f"{distribution_value:.1%}")
            b3.metric("Cases Transferred", "n/a" if cases_transferred_value is None else f"{cases_transferred_value:,.0f}")
            b4.metric("Share of Shelf", "n/a" if share_of_shelf_value is None else f"{share_of_shelf_value:.1%}")
        except RuntimeError as error:
            st.error(str(error))
            return

    chart_col_1, chart_col_2 = st.columns([2, 1])

    with chart_col_1:
        st.subheader("Visits and Answers Trend")
        if trend_df.empty:
            st.warning("Trend query returned no rows.")
        else:
            missing_trend = {"MonthnYear", "Month Year", "Visit Count", "Answer Count"} - set(trend_df.columns)
            if missing_trend:
                st.error(f"Trend query is missing expected fields: {sorted(missing_trend)}")
                return
            trend_df = trend_df.sort_values("MonthnYear")
            fig = px.line(
                trend_df,
                x="Month Year",
                y=["Visit Count", "Answer Count"],
                markers=True,
            )
            fig.update_layout(legend_title_text="Metric", xaxis_title="Month")
            _apply_line_chart_style(fig, tick_format=",.0f")
            st.plotly_chart(fig, use_container_width=True)

    with chart_col_2:
        st.subheader("Coverage by Region")
        if region_df.empty:
            st.warning("Region query returned no rows.")
        else:
            missing_region = {"REGION", "Coverage %"} - set(region_df.columns)
            if missing_region:
                st.error(f"Region query is missing expected fields: {sorted(missing_region)}")
                return
            region_df = region_df.dropna(subset=["Coverage %"])
            if region_df.empty:
                st.warning("No region coverage rows were returned.")
            else:
                region_df = region_df.sort_values("Coverage %", ascending=True)
                fig = px.bar(region_df, x="Coverage %", y="REGION", orientation="h")
                fig.update_layout(xaxis_title="Coverage %", yaxis_title="Region")
                fig.update_xaxes(tickformat=".0%")
                st.plotly_chart(fig, use_container_width=True)

    commercial_col_1, commercial_col_2 = st.columns([2, 1])

    with commercial_col_1:
        st.subheader("Coverage, Distribution, and Share of Shelf Trend")
        if commercial_trend_df.empty:
            st.warning("Commercial trend query returned no rows.")
        else:
            missing_commercial = {
                "MonthnYear",
                "Month Year",
                "Coverage %",
                "Distribution %",
                "Share of Shelf %",
                "Cases Transferred",
            } - set(commercial_trend_df.columns)
            if missing_commercial:
                st.error(f"Commercial trend query is missing expected fields: {sorted(missing_commercial)}")
                return
            commercial_trend_df = commercial_trend_df.sort_values("MonthnYear")
            fig = px.line(
                commercial_trend_df,
                x="Month Year",
                y=["Coverage %", "Distribution %", "Share of Shelf %"],
                markers=True,
            )
            fig.update_layout(legend_title_text="Metric", xaxis_title="Month")
            _apply_line_chart_style(fig, tick_format=".1%")
            st.plotly_chart(fig, use_container_width=True)

    with commercial_col_2:
        st.subheader("Cases Transferred Trend")
        if commercial_trend_df.empty:
            st.warning("Commercial trend query returned no rows.")
        else:
            commercial_trend_df = commercial_trend_df.dropna(subset=["Cases Transferred"])
            if commercial_trend_df.empty:
                st.warning("No cases-transferred rows were returned.")
            else:
                fig = px.bar(commercial_trend_df, x="Month Year", y="Cases Transferred")
                fig.update_layout(xaxis_title="Month", yaxis_title="Cases")
                st.plotly_chart(fig, use_container_width=True)

    st.subheader("Secondary Coolers and Activations")
    if cooler_df.empty:
        st.warning("Cooler/activation query returned no rows.")
    else:
        st.caption(f"Source dataset: `{cooler_source_dataset}`")
        cooler_row = cooler_df.iloc[0]
        k1, k2, k3 = st.columns(3)
        k4, k5, k6 = st.columns(3)
        k1.metric("Secondary Cooler Placements", f"{(_metric_number(cooler_row, 'Secondary Cooler Placements') or 0):,.0f}")
        k2.metric("FSDUs", f"{(_metric_number(cooler_row, 'FSDU Placements') or 0):,.0f}")
        k3.metric("Bollard Covers", f"{(_metric_number(cooler_row, 'Bollard Cover Placements') or 0):,.0f}")
        k4.metric("LAMAs", f"{(_metric_number(cooler_row, 'LAMA Placements') or 0):,.0f}")
        k5.metric("WOWs", f"{(_metric_number(cooler_row, 'WOW Placements') or 0):,.0f}")
        k6.metric("Total Cooler Facings", f"{(_metric_number(cooler_row, 'Total Cooler Facings') or 0):,.0f}")

    st.subheader("EPOS Trend (Eposfeed proxy)")
    if epos_df.empty:
        st.warning("EPOS query returned no rows.")
    else:
        st.caption(f"Source dataset: `{epos_source_dataset}`")
        missing_epos = {"YearWeek", "EPOS Sales", "EPOS Volume"} - set(epos_df.columns)
        if missing_epos:
            st.error(f"EPOS query is missing expected fields: {sorted(missing_epos)}")
            return
        epos_df = epos_df.sort_values("YearWeek")
        fig = px.line(epos_df, x="YearWeek", y=["EPOS Sales", "EPOS Volume"], markers=True)
        fig.update_layout(legend_title_text="Metric", xaxis_title="YearWeek")
        _apply_line_chart_style(fig, tick_format=",.0f")
        st.plotly_chart(fig, use_container_width=True)

    if optional_query_errors:
        with st.expander("Optional section query errors"):
            for message in optional_query_errors:
                st.write(f"- {message}")

    with st.expander("Raw query outputs"):
        st.write("KPI query", kpi_df)
        st.write("Trend query", trend_df)
        st.write("Commercial trend query", commercial_trend_df)
        st.write("Region query", region_df)
        st.write("Cooler query", cooler_df)
        st.write("EPOS query", epos_df)


if __name__ == "__main__":
    main()
