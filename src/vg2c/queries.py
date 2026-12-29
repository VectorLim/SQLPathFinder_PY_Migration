"""Render a logical query and its private extracts as one DataFrame function."""

import keyword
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


def _oracle(sql):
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


def _layers(sql):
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
            imports.add("from ops import load_site_var")
            sql = re.sub(schema, "{schema}.", sql, flags=re.I)
    arg = f"database={node!r}, " if reader == "OracleReader" else ""
    return _oracle(sql), f"{reader}({arg}**creds()).read(site=site, query=sql)"


def _pivot(task, df, lines):
    opts = task.options
    header, value = opts["CTHEADER"].lower(), opts["CTVALUE"].lower()
    agg = re.search(
        rf"(?i)\b(max|min|sum|avg|count)\s*\([^)]*\)\s+AS\s+\[?{re.escape(value)}\b", task.body
    )
    func = agg[1].lower() if agg else "first"
    # SQL already computes COUNT and AVG. Do not count the aggregated rows again.
    if func in ("avg", "count"):
        func = "first"
    lines.append(f"{df} = pivot({df}, {header!r}, {value!r}, agg={func!r})")


def query_context(stage, notes, step):
    imports, constants, params, lines = set(), {}, {}, []
    frames, pivots = {}, {}
    multi = len(stage.queries) > 1
    last = stage.queries[-1]
    join = merge_keys(last)
    files = {alias.lower(): key(file) for file, alias in tables(last)}
    left_file, right_file = (files.get(join[0]), files.get(join[1])) if join else (None, None)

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
                imports.add("from query import run_sqlite")
                sql = _layers(sql)
                for marker in CROSS.finditer(sql):
                    alias = marker[1].lower()
                    if alias not in pivots:
                        raise ValueError(f"Missing crosstab definition for {alias}")
                    frame = pivots[alias]
                    token = "{columns_" + alias + "}"
                    sql = sql.replace(marker[0], token)
                    changes.extend(
                        [
                            f"columns = {frame}.columns[{frame}_index_size:]",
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
            if changes or not task.sqlite:
                lines.extend([f"sql = SQL{suffix}", *changes])
            if task.sqlite:
                args = ["sql" if changes else "SQL" + suffix]
                if setup:
                    args.append("setup=SETUP" + suffix)
                elif dynamic_setup:
                    args.append("setup=setup")
                if bindings:
                    args.append(
                        "params={" + ", ".join(f"{k!r}: {v}" for k, v in bindings.items()) + "}"
                    )
                if all(k.isidentifier() and not keyword.iskeyword(k) for k in inputs):
                    args.extend(f"{k}={v}" for k, v in inputs.items())
                else:
                    args.append("**{" + ", ".join(f"{k!r}: {v}" for k, v in inputs.items()) + "}")
                lines.append(f"{df} = run_sqlite({', '.join(args)})")
            else:
                lines.append(f"{df} = {read}")
                node = task.options.get("NODE", "Oracle").strip("<>").split(".")[-1]
                lines.append(f'logger.info(f"{step}: {node} returned ({{len({df})}} rows)")')
                if (
                    number == len(stage.queries) - 1
                    and right_file == key(task.output)
                    and left_file in frames
                ):
                    lines.extend(
                        [
                            f"if {df}.empty:",
                            f"    df = {frames[left_file]}.drop_duplicates()",
                            f'    logger.info(f"{step}: empty right pull; '
                            'completed ({len(df)} rows)")',
                            "    return df",
                        ]
                    )
                elif (
                    number == len(stage.queries)
                    or any(
                        key(re.sub(r"->\d+$", "", m[1])) == key(task.output)
                        for later in stage.queries[number:]
                        for m in CSV_LIST.finditer(later.body)
                    )
                    or left_file == key(task.output)
                ):
                    lines.extend(
                        [
                            f"if {df}.empty:",
                            f'    logger.info("{step}: completed (0 rows)")',
                            "    return pd.DataFrame()",
                        ]
                    )
                if not task.options.get("CTROW"):
                    lines.append(f"{df}.columns = {df}.columns.str.lower()")
            if task.options.get("CTROW"):
                imports.add("from query import pivot")
                if any(CROSS.search(q.body) and not merge_keys(q) for q in stage.queries[number:]):
                    lines.append(f"{df}_index_size = len({df}.columns) - 2")
                _pivot(task, df, lines)
                pivots[task.options.get("CTARRAY", "").split(",")[0].lower()] = df
        frames[key(task.output)] = df
    return dict(
        step=step,
        imports=sorted(imports),
        constants=constants,
        params=params,
        body="\n".join(lines),
        mongo=any(q.options.get("OLEDB", "").upper() == "MONGO" for q in stage.queries),
    )
