"""Simplify SQL layers and select the remote reader."""

import re
import sqlite3
import textwrap

from ..source.spfsql import Task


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
    for field, fmt in zip(fields, formatted, strict=True):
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
    return sql


def remote(
    task: Task, sql: str, imports: set[str], notes: list[str], changes: list[str]
) -> tuple[str, str]:
    node = task.node.upper()
    if task.mongo:
        notes.append("Mongo extraction needs a reviewed reader and site mapping before use.")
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
            imports.add("from ops import load_site_var")
            sql = re.sub(schema, "{schema}.", sql, flags=re.I)
            changes.append(f"sql = sql.replace('{{schema}}', load_site_var({node!r})[site])")
    arg = f"database={node!r}, " if reader == "OracleReader" else ""
    return _oracle(sql), f"{reader}({arg}**creds()).read(site=site, query={{sql}})"
