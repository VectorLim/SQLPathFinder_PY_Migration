"""Bind configuration, CSV lists and dynamic pivot columns to SQL."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from ..workflow.model import CROSS, SWITCHES, key

if TYPE_CHECKING:
    from . import QueryBuilder


def expand_lists(
    sql: str, lists: list[re.Match[str]], query: QueryBuilder, changes: list[str]
) -> str:
    original = sql
    guarded = set()
    for i, item in enumerate(lists):
        file, col, predicate = item.groups()
        file = re.sub(r"->\d+$", "", file)
        frame = query.source(file)
        if not query.task.sqlite and key(file) in query.available and frame not in guarded:
            query.lines.extend([f"if {frame}.empty:", "    return pd.DataFrame()"])
            guarded.add(frame)
        series = (
            f"{frame}.iloc[:, {int(col) - 1}]" if col.isdigit() else f"{frame}[{col.lower()!r}]"
        )
        token = f"{{values_{i}}}"
        # SPF supplies the outer closing parenthesis for '(alias.col IN SQL_Get...)'.
        prefix = original[: item.start()].rstrip()
        closing = (
            ")"
            if prefix.lower().endswith("(" + predicate.lower())
            and not original[item.end() :].lstrip().startswith(")")
            else ""
        )
        sql = sql.replace(item[0], token + closing, 1)
        query.imports.add("from query import sql_in_list")
        changes.append(f"sql = sql.replace({token!r}, sql_in_list({series}, {predicate!r}))")
    return sql


def bind_variables(sql: str, query: QueryBuilder, changes: list[str]) -> tuple[str, dict[str, str]]:
    bindings = {}
    for var in dict.fromkeys(re.findall(r"<<<(\w+)>>>", sql)):
        token = f"<<<{var}>>>"
        if var.lower() == "demail":
            query.params["recipients"] = None
            expr = "';'.join(recipients)"
        elif var.upper() == "CL_SITE":
            query.params["site"] = None
            expr = "site"
        else:
            query.params["cfg"] = None
            switch = SWITCHES.get(var.upper())
            expr = f"cfg[{switch or var!r}]"
            if not switch:
                query.notes.append(f"Supply {var} in CONFIG/config.txt for {query.name}.")
        if query.task.sqlite and f"'{token}'" in sql and ";" not in sql.rstrip(";"):
            sql = sql.replace(f"'{token}'", ":" + var)
            bindings[var] = expr
        else:
            changes.append(f"""sql = sql.replace({token!r}, {expr}.replace("'", "''"))""")
    return sql, bindings


def expand_pivots(
    sql: str,
    pivots: dict[str, str],
    source: Callable[[str], str],
    changes: list[str],
    inputs: dict[str, str],
) -> str:
    for marker in CROSS.finditer(sql):
        alias = marker[1].lower()
        if alias not in pivots:
            raise ValueError(f"Missing crosstab definition for {alias}")
        frame = source(pivots[alias])
        token = "{columns_" + alias + "}"
        sql = sql.replace(marker[0], token)
        changes.extend(
            [
                f"columns = {frame}.columns["
                f"{frame}.attrs.get('index_size', len({frame}.columns)):]",
                f"""projection = ', '.join('{alias}."' + """
                """col.replace('"', '""') + '"' for col in columns)""",
                f"sql = sql.replace({token!r}, projection or 'NULL')",
            ]
        )
    for alias, frame in list(inputs.items()):
        if re.search(r"_(a\d+|sql)_\d+$", alias):
            sql = re.sub(re.escape("[" + alias + "]"), f"[{frame}]", sql, flags=re.I)
            inputs[frame] = inputs.pop(alias)
    return sql
