"""Simplify SQL layers and select the remote reader."""

from __future__ import annotations

import re
import sqlite3
import textwrap
from collections.abc import Callable
from typing import List, Tuple

from .source import Task

CSV_LIST = re.compile(
    r'SQL_Get_CSV_List\(\s*"([^"]+)"\s*,\s*"?([^",]+?)"?\s*,\s*"([^"]+)"\s*\)', re.I
)
CROSS = re.compile(r"CrossTab->\[\[(\w+),\d+;:[YN]\]\]", re.I)
JoinKeys = Tuple[str, str, List[Tuple[str, ...]]]


def list_closings(sql: str, lists: list[re.Match[str]]) -> set[int]:
    """Restore omitted predicate delimiters without consuming an enclosing subquery's close."""
    if not lists:
        return set()
    code = re.sub(r"""'(?:''|[^'])*'|"[^"]*"|--[^\n]*|/\*.*?\*/""", "", sql, flags=re.S)
    missing = code.count("(") - code.count(")")
    pending = [
        i
        for i, item in enumerate(lists)
        if sql[: item.start()].rstrip().lower().endswith("(" + item[3].lower())
    ]
    # Explicit closing parentheses are ambiguous only at a subquery boundary.
    pending.sort(key=lambda i: sql[lists[i].end() :].lstrip().startswith(")"))
    return set(pending[: max(0, missing)])


def computed_functions(sql: str) -> set[str]:
    """Find SQLite function calls outside literals, comments and quoted identifiers."""
    code = re.sub(
        r"""'(?:''|[^'])*'|"(?:""|[^"])*"|\[[^\]]*\]|--[^\n]*|/\*.*?\*/""", " ", sql, flags=re.S
    )
    return {name.upper() for name in re.findall(r"\b(\w+)\s*\(", code)}


def merge_keys(task: Task) -> JoinKeys | None:
    """Only replace a projection over a single equijoin, never filtered business SQL."""
    sql = task.body
    if (
        not task.sqlite
        or not CROSS.search(sql)
        or re.search(r"\b(WHERE|GROUP BY|UNION|CASE|HAVING|ORDER BY|LIMIT)\b", sql, re.I)
    ):
        return None
    match = re.search(
        r"FROM\s+\[([^\]]+)\]\s+(\w+)\s+LEFT(?: OUTER)? JOIN\s+\[([^\]]+)\]\s+(\w+)\s+ON\s+(.+)",
        sql,
        re.I | re.S,
    )
    if not match or len(re.findall(r"\bJOIN\b", sql, re.I)) != 1:
        return None
    projection = re.split(r"(?i)\bSELECT\b", sql[: match.start()])[-1]
    projection = re.sub(r"(?i)^\s*(?:/\*L\d+\*/\s*)?(?:DISTINCT\s+)?", "", projection)
    for item in re.split(r"\n\s*,", projection):
        field = item.strip()
        if CROSS.fullmatch(field):
            continue
        # The exporter wraps text columns solely to escape its delimited file transport.
        if not re.fullmatch(
            r"(?i)(?:\w+\.\[(\w+)\](?: AS \[\1\])?|"
            r"(?:Replace\(){6}\w+\.\[(\w+)\],.*\) AS \[\2\])",
            field,
        ):
            return None
    a, b = match[2], match[4]
    pairs = []
    for condition in re.split(r"\s+AND\s+", match[5].strip().rstrip(";"), flags=re.I):
        pair = re.fullmatch(rf"{a}\.\[(\w+)\]\s*=\s*{b}\.\[(\w+)\]", condition.strip(), re.I)
        if not pair:
            return None
        pairs.append((pair[1].lower(), pair[2].lower()))
    return match[1].lower(), match[3].lower(), list(zip(*pairs))


def split_sql(sql: str) -> tuple[str, str]:
    """Leave semicolons inside strings, comments and trigger bodies alone."""
    start = 0
    statements = []
    for delimiter in re.finditer(";", sql):
        part = sql[start : delimiter.end()]
        if sqlite3.complete_statement(part):
            statements.append(part.strip())
            start = delimiter.end()
    if sql[start:].strip():
        statements.append(sql[start:].strip())
    return "\n".join(statements[:-1]), statements[-1]


def compact(sql: str) -> str:
    """Wrap long runs of simple exported column projections without touching expressions."""
    lines, columns = [], []
    for line in sql.strip().splitlines() + [""]:
        match = re.fullmatch(r"\s*,?\s*((?:\w+\.)?\[?(\w+)\]?)(?: AS \[?\2\]?)?\s*", line, re.I)
        if (
            match
            and (line.strip().startswith(",") or "[" in line or " AS " in line.upper())
            and not (" AS " in line.upper() and line.split()[-1].strip("[]") != match[2])
        ):
            columns.append((", " if line.strip().startswith(",") else "") + match[1])
            continue
        if columns:
            lines.extend(
                textwrap.wrap(
                    "".join(columns),
                    96,
                    initial_indent="    ",
                    subsequent_indent="    ",
                    break_long_words=False,
                )
            )
            columns.clear()
        if len(line) > 100:
            # Break only at SQL clause boundaries, never inside literals or comments.
            line = re.sub(
                r"""'(?:''|[^'])*'|"(?:""|[^"])*"|--.*|/\*.*?\*/"""
                r"|(\s+)(?=AND |OR |WHERE |WHEN |-- )",
                lambda m: "\n        " if m[1] else m[0],
                line,
                flags=re.I,
            )
        lines.append(line.rstrip())
    return "\n".join(lines).strip().replace("\\", "\\\\").replace('"""', r"\"\"\"")


def _oracle(sql: str) -> str:
    """Fold SPF's line-oriented file wrapper only when both projections match."""
    escape = (
        r"(?:Replace\(){6}(\w+),',',';'\),chr\(9\),' '\),chr\(10\),' '\),"
        r"chr\(13\),' '\),chr\(34\),''''\),chr\(7\),' '\) AS \1\b"
    )
    sql = re.sub(escape, r"\1 AS \1", sql, flags=re.I)
    wrapper = re.fullmatch(
        r"(?:/\*BEGIN SQL\*/\s*)?SELECT\s+(.*?)\nFROM\s*\(\s*SELECT\s+(.*?)\nFROM\s+"
        r"(.*)\n\)\s*(.*?)\s*/\*END SQL\*/",
        sql,
        re.I | re.S,
    )
    if not wrapper:
        return sql
    outer, inner, source, tail = wrapper.groups()
    fields = re.split(r"\n\s*,", inner)
    formatted = re.split(r"\n\s*,", outer)
    if len(fields) != len(formatted):
        return sql
    projection, groups = [], {}
    aggregate = False
    for field, fmt in zip(fields, formatted):
        expr, sep, alias = field.strip().rpartition(" AS ")
        if not sep or not re.fullmatch(r"\w+", alias):
            return sql
        name = re.escape(alias)
        if date := re.fullmatch(rf"To_Char\({name},('[^']+')\) AS {name}", fmt.strip(), re.I):
            result = f"To_Char({expr},{date[1]})"
        elif agg := re.fullmatch(
            rf"(Max|Min|Sum|Avg|Count)\({name}\) AS {name}", fmt.strip(), re.I
        ):
            result = f"{agg[1]}({expr})"
            aggregate = True
        elif re.fullmatch(rf"{name} AS {name}", fmt.strip(), re.I):
            result = expr
        else:
            return sql
        groups[alias.lower()] = expr
        projection.append(f"{result} AS {alias}")
    query = "SELECT\n    " + "\n    ,".join(projection) + "\nFROM\n" + source
    if aggregate:
        group = re.fullmatch(r"GROUP BY\s+([\w,\s]+)", tail, re.I)
        if not group or not all(re.fullmatch(r"\w+\.\w+", v) for v in groups.values()):
            return sql
        keys = [s.strip().lower() for s in group[1].split(",")]
        if not all(k in groups for k in keys):
            return sql
        return query + "\nGROUP BY\n    " + "\n    ,".join(groups[k] for k in keys)
    if tail:
        if not tail.upper().startswith("WHERE") or any(
            re.search(rf"\b{col}\b", tail, re.I)
            for col in re.findall(r"To_Char\((\w+)", outer, re.I)
        ):
            return sql
        return f"SELECT * FROM (\n{query}\n)\n{tail}"
    return query


def simplify_layers(sql: str) -> str:
    """Keep the initial subset, then fold exact, ordered pass-through prefixes."""
    init = re.search(r"(?is)CREATE TABLE T_L0_Init AS\s+SELECT /\*L0\*/(.*?)\nFROM\b", sql)
    if not init:
        return sql
    columns = re.findall(r"(?im)\bAS \[(\w+)\]\s*$", init[1])
    if not columns or len(columns) != len(init[1].strip().splitlines()):
        return sql
    blocks = list(
        re.finditer(
            r"(?im)^(CREATE TABLE T_L0_Result AS\s+SELECT|SELECT /\*L(\d+)\*/)[ \t]*\n"
            r"((?:[ \t]*,?\s*\[\w+\](?: AS \[\w+\])?[ \t]*\n)+)",
            sql,
        )
    )
    replacements = []
    for block in sorted(blocks, key=lambda b: int(b[2] or 0)):
        items = re.findall(r"\[(\w+)\](?: AS \[(\w+)\])?", block[3])
        if any(b and a != b for a, b in items) or [a for a, _ in items[: len(columns)]] != columns:
            break
        extra = [a for a, _ in items[len(columns) :]]
        if not block[2]:
            if not sql[block.end() :].startswith("FROM T_L0_Init a0"):
                break
            select = "a0.*" + "".join(f", [{name}]" for name in extra)
        else:
            if extra:
                break
            select = "*"
        end = sql.find("\nFROM", block.end() - 1)
        if end < 0:
            break
        columns.extend(extra)
        columns.extend(re.findall(r"(?im)\bAS \[(\w+)\]\s*$", sql[block.end() : end]))
        replacements.append((block.start(3), block.end(), "    " + select + "\n"))
    for start, end, value in sorted(replacements, reverse=True):
        sql = sql[:start] + value + sql[end:]
    sql = re.sub(r"(?m)^FROM[ \t]*\n\([ \t]*\n(T_L\d+_Result)\n\)$", r"FROM \1", sql)
    sql = re.sub(r"(?m)^(SELECT /\*L\d+\*/)[ \t]*\n +\*$", r"\1 *", sql)
    return re.sub(r"(?m)^FROM[ \t]*\n\($", "FROM (", sql)


def remote(
    task: Task, sql: str, imports: set[str], notes: list[str], changes: list[str]
) -> tuple[str, str]:
    """Select a remote reader and add its imports and runtime schema substitutions."""
    node = task.node.upper()
    if task.mongo:
        notes.append("Mongo extraction needs a reviewed reader and site mapping before use.")
        # templates/query_step.py.j2 provides the Mongo placeholder.
        return sql, "_read_mongo({sql})"
    if node in ("MARS", "EIMS", "RIMS"):
        reader = "MarsReader"
    elif node == "ARIES":
        reader = "AriesReader"
    else:
        reader = "OracleReader"
    imports.update({f"from datasyncx import {reader}", "from query import creds"})
    schema = r"@\[\]@|@(?:MARS|EIMS|RIMS|OASYS)SCHEMA@\.?"
    if re.search(schema, sql, re.I):
        if node == "MARS":
            sql = re.sub(schema, ":schema.", sql, flags=re.I)
        else:
            # templates/ops.py.j2 provides load_site_var.
            imports.add("from ops import load_site_var")
            sql = re.sub(schema, "{schema}.", sql, flags=re.I)
            changes.append(f"sql = sql.replace('{{schema}}', load_site_var({node!r})[site])")
    arg = f"database={node!r}, " if reader == "OracleReader" else ""
    return _oracle(sql), f"{reader}({arg}**creds()).read(site=site, query={{sql}})"


def expand_pivots(
    sql: str,
    pivots: dict[str, str],
    source: Callable[[str], str],
    changes: list[str],
    inputs: dict[str, str],
) -> str:
    """Expand crosstab markers into runtime column projections and normalize input aliases."""
    original = sql
    for marker in CROSS.finditer(original):
        alias = marker[1].lower()
        if alias not in pivots:
            raise ValueError(f"Missing crosstab definition for {alias}")
        frame = source(pivots[alias])
        token = "{columns_" + alias + "}"
        # Omit an absent measurement group instead of projecting a column named NULL.
        has_comma = original[: marker.start()].rstrip().endswith(",")
        if has_comma:
            sql = re.sub(r",\s*" + re.escape(marker[0]), token, sql, count=1)
        else:
            sql = sql.replace(marker[0], token)
        changes.extend(
            [
                f"columns = {frame}.columns["
                f"{frame}.attrs.get('index_size', len({frame}.columns)):]",
                f"""projection = ', '.join('{alias}."' + """
                """col.replace('"', '""') + '"' for col in columns)""",
                (
                    f"sql = sql.replace({token!r}, ', ' + projection if projection else '')"
                    if has_comma
                    else f"sql = sql.replace({token!r}, projection or 'NULL')"
                ),
            ]
        )
    for alias, frame in list(inputs.items()):
        if re.search(r"_(a\d+|sql)_\d+$", alias):
            sql = re.sub(re.escape("[" + alias + "]"), f"[{frame}]", sql, flags=re.I)
            inputs[frame] = inputs.pop(alias)
    return sql
