"""Render a logical query and its private extracts as one DataFrame function."""

import re
import sqlite3
import textwrap
from pathlib import PureWindowsPath

from .normalizer import CROSS, CSV_LIST, identifier, key, merge_keys, tables


def split_sql(sql):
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


def compact(sql):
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
        lines.append(line.rstrip())
    return "\n".join(lines).strip().replace("\\", "\\\\").replace('"""', r"\"\"\"")


def _remote(task, sql, imports, notes):
    node = task.options.get("NODE", "").strip("<>").split(".")[-1].upper()
    if task.options.get("OLEDB", "").upper() == "MONGO":
        notes.append("Mongo extraction needs a reviewed reader and site mapping before use.")
        return sql, "_read_mongo(sql)"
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
            imports.add("from aed import load_site_var")
            sql = re.sub(schema, "{schema}.", sql, flags=re.I)
    arg = f"database={node!r}, " if reader == "OracleReader" else ""
    return sql, f"{reader}({arg}**creds()).read(site=site, query=sql)"


def _pivot(task, df, lines):
    opts = task.options
    rows = [s.strip().lower() for s in opts["CTROW"].split(",")]
    header, value = opts["CTHEADER"].lower(), opts["CTVALUE"].lower()
    agg = re.search(
        rf"(?i)\b(max|min|sum|avg|count)\s*\([^)]*\)\s+AS\s+\[?{re.escape(value)}\b", task.body
    )
    func = agg[1].lower() if agg else "first"
    # SQL already computes COUNT and AVG. Do not count the aggregated rows again.
    if func in ("avg", "count"):
        func = "first"
    lines.extend(
        [
            f"row_columns = {','.join(rows)!r}.split(',')",
            f"{df}[row_columns] = {df}[row_columns].astype('string').fillna('')",
            f"{df}[{header!r}] = {df}[{header!r}].fillna('_unknown_').astype(str).str.lower()",
            f"{df} = {df}.pivot_table(index=row_columns, columns={header!r}, "
            f"values={value!r}, aggfunc={func!r}).reset_index()",
        ]
    )
    return rows


def query_context(stage, notes):
    imports, constants, params, lines = set(), {}, {}, []
    frames, pivots = {}, {}
    multi = len(stage.queries) > 1

    def source(file):
        filename = key(file)
        if filename not in frames:
            name = identifier(PureWindowsPath(file).stem)
            if name in {"site", "cfg", "sql", "pd", "history", "recipients", "conn", "df"}:
                name += "_input"
            while name in params:
                name += "_2"
            params[name] = file
            frames[filename] = name
        return frames[filename]

    for number, task in enumerate(stage.queries, 1):
        sql = task.body.strip()
        if "LOT_ALIAS" in task.options:
            notes.append(
                "CSR references a missing lot field. "
                "Verify that LOT and HOLD_LOT both use Lot_NCORisk."
            )
        df = "df" if number == len(stage.queries) else f"raw_{number}"
        suffix = f"_{number}" if multi and number > 1 else ""
        inputs = {alias.lower(): source(file) for file, alias in tables(task)}
        joined = merge_keys(task)
        lists = list(CSV_LIST.finditer(sql))
        if joined and joined[0] in inputs and joined[1] in inputs:
            left, right, (lk, rk) = joined
            lines.append(
                f"{df} = pd.merge({inputs[left]}, {inputs[right]}, left_on={list(lk)!r}, "
                f"right_on={list(rk)!r}, how='left')"
            )
            if re.search(r"\bDISTINCT\b", sql, re.I):
                lines.append(f"{df} = {df}.drop_duplicates()")
        elif (
            len(lists) == 1
            and key(lists[0][1]) in ("hist.csv", "hist.txt")
            and len(inputs) == 1
            and re.search(r"\bWHERE\s+NOT\s*\(", sql, re.I)
            and not sql[lists[0].end() :].strip(" \r\n\t);")
            and (
                m := re.search(
                    r"(?i)SELECT\s+(?:/\*.*?\*/\s*)?(DISTINCT\s+)?"
                    r"(?:\w+\.)?\[?(\w+)\]?\s+(?:AS\s+\[?(\w+)\]?\s+)?FROM\b",
                    sql,
                )
            )
        ):
            params["history"] = "hist.csv"
            frame = next(iter(inputs.values()))
            col, alias = m[2].lower(), m[3] or m[2]
            lines.extend(
                [
                    "hist_lots = history.iloc[:, 0] if not history.empty else []",
                    f"{df} = {frame}.loc[~{frame}[{col!r}].isin(hist_lots), "
                    f"[{col!r}]].rename(columns={{{col!r}: {alias!r}}})",
                ]
            )
            if m[1]:
                lines.append(f"{df} = {df}.drop_duplicates()")
        else:
            changes = []
            for i, item in enumerate(lists):
                file, col, predicate = item.groups()
                frame = source(re.sub(r"->\d+$", "", file))
                series = (
                    f"{frame}.iloc[:, {int(col) - 1}]"
                    if col.isdigit()
                    else f"{frame}[{col.lower()!r}]"
                )
                token = f"{{values_{i}}}"
                # SPF supplies the outer closing parenthesis for '(alias.col IN SQL_Get...)'.
                prefix = task.body[: item.start()].rstrip()
                closing = (
                    ")"
                    if prefix.lower().endswith("(" + predicate.lower())
                    and not task.body[item.end() :].lstrip().startswith(")")
                    else ""
                )
                sql = sql.replace(item[0], token + closing, 1)
                imports.add("from query import sql_in_list")
                changes.append(
                    f"sql = sql.replace({token!r}, sql_in_list({series}, {predicate!r}))"
                )
            if not task.sqlite:
                params["site"] = None
                sql, read = _remote(task, sql, imports, notes)
                if "{schema}" in sql:
                    node = task.options["NODE"].strip("<>").split(".")[-1].upper()
                    changes.append(
                        f"sql = sql.replace('{{schema}}', load_site_var({node!r})[site])"
                    )
            else:
                imports.update({"import sqlite3", "from contextlib import closing"})
                for marker in CROSS.finditer(sql):
                    alias = marker[1].lower()
                    if alias not in pivots:
                        raise ValueError(f"Missing crosstab definition for {alias}")
                    frame, rows = pivots[alias]
                    token = "{columns_" + alias + "}"
                    sql = sql.replace(marker[0], token)
                    changes.extend(
                        [
                            f"columns = {frame}.columns.difference("
                            f"{','.join(rows)!r}.split(','), sort=False)",
                            f"""projection = ', '.join('{alias}."' + """
                            """col.replace('"', '""') + '"' for col in columns)""",
                            f"sql = sql.replace({token!r}, projection or 'NULL')",
                        ]
                    )
                for alias, frame in list(inputs.items()):
                    if re.search(r"_(a\d+|sql)_\d+$", alias):
                        sql = re.sub(re.escape("[" + alias + "]"), f"[{frame}]", sql, flags=re.I)
                        inputs[frame] = inputs.pop(alias)
            bindings = {}
            for var in dict.fromkeys(re.findall(r"<<<(\w+)>>>", sql)):
                token = f"<<<{var}>>>"
                if var.lower() == "demail":
                    params["recipients"] = None
                    expr = "';'.join(recipients)"
                elif var.upper() == "CL_SITE":
                    params["site"] = None
                    expr = "site"
                else:
                    params["cfg"] = None
                    switch = {"DCSR": "dCSR", "DMWF": "dMWF", "DATTB": "dATTB"}.get(var.upper())
                    expr = f"cfg[{switch or var!r}]"
                    if not switch:
                        notes.append(f"Supply {var} in CONFIG/config.txt for {stage.name}.")
                if task.sqlite and f"'{token}'" in sql and ";" not in sql.rstrip(";"):
                    sql = sql.replace(f"'{token}'", ":" + var)
                    bindings[var] = expr
                else:
                    changes.append(f"""sql = sql.replace({token!r}, {expr}.replace("'", "''"))""")
            setup, final = split_sql(sql) if task.sqlite else ("", sql)
            dynamic_setup = bool(setup and changes)
            if dynamic_setup:
                final = setup + "\n-- final query --\n" + final
                setup = ""
                changes.append("setup, sql = sql.split('-- final query --', 1)")
            if setup:
                constants["SETUP" + suffix] = compact(setup)
            constants["SQL" + suffix] = compact(final)
            lines.extend([f"sql = SQL{suffix}", *changes])
            if task.sqlite:
                lines.append("with closing(sqlite3.connect(':memory:')) as conn:")
                for alias, frame in inputs.items():
                    lines.append(f"    {frame}.to_sql({alias!r}, conn, index=False)")
                if setup:
                    lines.append(f"    conn.executescript(SETUP{suffix})")
                elif dynamic_setup:
                    lines.append("    conn.executescript(setup)")
                args = (
                    ", params={" + ", ".join(f"{k!r}: {v}" for k, v in bindings.items()) + "}"
                    if bindings
                    else ""
                )
                lines.append(f"    {df} = pd.read_sql_query(sql, conn{args})")
            else:
                lines.append(f"{df} = {read}")
                headers = task.options.get("HEADERS", "").lower().split(",")
                if headers != [""]:
                    lines.append(
                        f"if not len({df}.columns): {df} = pd.DataFrame(columns="
                        f"{','.join(headers)!r}.split(','))"
                    )
            if not task.sqlite or task.options.get("CTROW"):
                lines.append(f"{df}.columns = {df}.columns.str.lower()")
            if task.options.get("CTROW"):
                rows = _pivot(task, df, lines)
                pivots[task.options.get("CTARRAY", "").split(",")[0].lower()] = df, rows
        if required := task.options.get("MISSING"):
            lines.append(f"required = {required!r}.split(',')")
            lines.append(f"{df} = {df}.reindex(columns={df}.columns.union(required, sort=False))")
        frames[key(task.output)] = df
    lines.append("return df")
    return dict(
        imports=sorted(imports),
        constants=constants,
        params=params,
        body="\n".join(lines),
        mongo=any(q.options.get("OLEDB", "").upper() == "MONGO" for q in stage.queries),
    )
