"""SQL Server through whichever ODBC driver this PC has, Windows' own included.

Microsoft's ODBC Driver 18 (or 17) needs administrator rights to install; Windows' own "SQL Server" driver is on every
PC. It reads the same rows but hands SQL date, time and datetime2 columns back as text ("2019-07-02"), so a connection
through it is wrapped: a text column becomes dates or times when its declared size is a date's, time's or datetime2's
and every value in it reads as one, the Python types Driver 18 gives. a colleague's PC, 12 November 2026: no Driver 18,
and installing it needs IT (the product owner: "can we do this without SQL?").

Identical copies sit beside each Field System connection: the ROI tools (extract_field_system.py), the Streamlit app
(sql_source.py), the XGS Distribution Scorecard (xgs_source.py) and the BRANDD off-licence refresh (build_rm_snapshot.py).
"""
from __future__ import annotations

import datetime as dt
import re

DRIVERS = ("ODBC Driver 18 for SQL Server", "ODBC Driver 17 for SQL Server", "SQL Server")   # newest first
BUILT_IN = "SQL Server"   # Windows' own: on every PC, nothing to install
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TIME = re.compile(r"\d{2}:\d{2}:\d{2}(\.\d{1,7})?")
_STAMP = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(\.\d{1,7})?")


def pick_driver(installed) -> str | None:
    """The first of DRIVERS this PC has: Microsoft's, else Windows' own."""
    installed = set(installed)
    return next((d for d in DRIVERS if d in installed), None)


def wrap(connection, driver: str):
    """The connection as it is for Microsoft's drivers; for Windows' own, wrapped so dates and times come back as such."""
    return _Connection(connection) if driver == BUILT_IN else connection


def _microseconds(text: str) -> str:
    head, dot, fraction = text.partition(".")
    return f"{head}.{fraction[:6]}" if dot else head   # Driver 18 drops the 7th digit too


def _parser(size, values):
    present = [v for v in values if v is not None]
    if not present or not all(isinstance(v, str) for v in present):
        return None
    size = size or 0
    if size == 10 and all(_DATE.fullmatch(v) for v in present):
        return dt.date, dt.date.fromisoformat
    if 8 <= size <= 16 and all(_TIME.fullmatch(v) for v in present):
        return dt.time, lambda v: dt.time.fromisoformat(_microseconds(v))
    if 19 <= size <= 27 and all(_STAMP.fullmatch(v) for v in present):
        return dt.datetime, lambda v: dt.datetime.fromisoformat(_microseconds(v))
    return None


class _Cursor:
    """A cursor of Windows' own driver whose results carry Driver 18's dates and times. A result set is read whole when
    its description is first asked for, as every caller here reads all of it."""

    def __init__(self, cursor):
        self._cursor, self._description, self._rows = cursor, None, None

    def execute(self, *args, **kwargs):
        self._cursor.execute(*args, **kwargs)
        self._description = self._rows = None
        return self

    def nextset(self):
        self._description = self._rows = None
        return self._cursor.nextset()

    def _read(self) -> None:
        description = list(self._cursor.description)
        rows = self._cursor.fetchall()
        parsers = {}
        for i, column in enumerate(description):
            if column[1] is str:
                found = _parser(column[3], [row[i] for row in rows])
                if found:
                    parsers[i] = found[1]
                    description[i] = (column[0], found[0], *column[2:])
        if parsers:
            rows = [tuple(parsers[i](v) if i in parsers and v is not None else v for i, v in enumerate(row)) for row in rows]
        self._description, self._rows = [tuple(c) for c in description], list(rows)

    @property
    def description(self):
        if self._cursor.description is None:
            return None
        if self._description is None:
            self._read()
        return self._description

    def fetchall(self):
        if self.description is None:
            return self._cursor.fetchall()
        rows, self._rows = self._rows, []
        return rows

    def fetchone(self):
        if self.description is None:
            return self._cursor.fetchone()
        return self._rows.pop(0) if self._rows else None

    def fetchmany(self, size: int = 1):
        if self.description is None:
            return self._cursor.fetchmany(size)
        rows, self._rows = self._rows[:size], self._rows[size:]
        return rows

    def __iter__(self):
        return iter(self.fetchall())

    def __getattr__(self, name):
        return getattr(self._cursor, name)


class _Connection:
    """A connection of Windows' own driver handing out those cursors; everything else is the connection's own."""

    def __init__(self, connection):
        object.__setattr__(self, "_connection", connection)

    def cursor(self):
        return _Cursor(self._connection.cursor())

    def execute(self, *args, **kwargs):
        return self.cursor().execute(*args, **kwargs)

    def __enter__(self):
        self._connection.__enter__()
        return self

    def __exit__(self, *details):
        return self._connection.__exit__(*details)

    def __getattr__(self, name):
        return getattr(self._connection, name)

    def __setattr__(self, name, value):
        setattr(self._connection, name, value)
