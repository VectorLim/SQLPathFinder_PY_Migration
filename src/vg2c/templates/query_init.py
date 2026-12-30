"""Database access and shared DataFrame transformations."""

from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing
from functools import wraps
from typing import TYPE_CHECKING, Any, Callable, Literal

import pandas as pd

if TYPE_CHECKING:
    from typing_extensions import ParamSpec

    P = ParamSpec("P")


def log_query(step: str) -> Callable[[Callable[P, pd.DataFrame]], Callable[P, pd.DataFrame]]:
    """Log the returned frame even when a query skips an empty input."""
    import pylog

    logger = pylog.icmpcslog()

    def decorate(query: Callable[P, pd.DataFrame]) -> Callable[P, pd.DataFrame]:
        """Wrap a query while preserving its signature and metadata."""

        @wraps(query)
        def run(*args: P.args, **kwargs: P.kwargs) -> pd.DataFrame:
            """Record the stage start and the number of rows returned."""
            logger.info(f"{step}: starting...")
            result = query(*args, **kwargs)
            logger.info(f"{step}: completed ({len(result)} rows)")
            return result

        return run

    return decorate


def creds() -> dict[str, str | None]:
    """Prepare environment credentials for the DataSyncX readers."""
    username, password = os.getenv("username"), os.getenv("password")
    if username and password:
        os.environ[username.split("\\")[-1]] = password
    return {"username": username, "password": password}


def sql_in_list(values: pd.Series[Any], predicate: str) -> str:
    """Quote distinct values and split long IN lists into groups of at most 1,000."""
    items = ["'" + str(v).replace("'", "''") + "'" for v in values.dropna().unique()]
    chunks = ("(" + ", ".join(items[i : i + 1000]) + ")" for i in range(0, len(items), 1000))
    return f" OR {predicate} ".join(chunks) or "(NULL)"


def pivot(
    df: pd.DataFrame, header: str, value: str, agg: Literal["first", "min", "max", "sum"] = "first"
) -> pd.DataFrame:
    """Reshape measurements into columns and retain the index width for later queries."""
    if df.empty:
        return df
    df = df.copy()
    df.columns = df.columns.str.lower()
    header, value = header.lower(), value.lower()
    index = [c for c in df.columns if c not in (header, value)]
    df[index] = df[index].astype("string").fillna("")
    df[header] = df[header].fillna("_unknown_").astype(str).str.lower()
    # Empty strings turn sparse numeric columns into SQLite TEXT (e.g. '900' >= '2000').
    fill = None if pd.api.types.is_numeric_dtype(df[value]) else ""
    result = df.pivot_table(
        index=index, columns=header, values=value, aggfunc=agg, fill_value=fill
    ).reset_index()
    result.attrs["index_size"] = len(index)
    return result


Initializer = Callable[[sqlite3.Connection], None]


def run_sqlite(
    sql: str,
    *,
    setup: str = "",
    params: dict[str, str] | None = None,
    configure: Initializer | tuple[Initializer, ...] = (),
    **tables: pd.DataFrame,
) -> pd.DataFrame:
    """Load frames into a private database, run setup SQL and return the final query."""
    script = re.sub(r"'(?:''|[^'])*'|--[^\n]*|/\*.*?\*/", " ", setup + "\n" + sql, flags=re.S)
    sources = re.findall(r"(?i)\b(?:FROM|JOIN)\s+\[?(\w+)\]?(?:\s+(?:AS\s+)?(\w+))?", script)
    names = {name.lower() for name in tables}
    aliases = {a.lower(): t.lower() for t, a in sources if a and t.lower() in names}
    script = re.sub(r"(?i)(\[[^\]]+\])\s+AS\s+\1", r"\1", script)
    outputs = {c.lower() for c in re.findall(r"(?i)\bAS\s+\[([^\]]+)\]", script)}
    # Output aliases and table names are not missing input measurements.
    script = re.sub(r"(?i)\b(?:AS|FROM|JOIN|ON|INTO|TABLE)\s+\[[^\]]+\]", " ", script)
    refs = re.findall(r"(?:(\w+)\.)?\[([^\]]+)\]", script)
    with closing(sqlite3.connect(":memory:")) as conn:
        for initialize in (configure,) if callable(configure) else configure:
            initialize(conn)
        for name, frame in tables.items():
            columns = {c.lower() for c in frame.columns}
            missing = {
                col.lower(): None
                for alias, col in refs
                if col.lower() not in columns
                and (
                    aliases.get(alias.lower(), alias.lower()) == name.lower()
                    or (not alias and len(tables) == 1 and col.lower() not in outputs)
                )
            }
            frame.assign(**missing).to_sql(name, conn, index=False)
        if setup:
            conn.executescript(setup)
        return pd.read_sql_query(sql, conn, params=params)
