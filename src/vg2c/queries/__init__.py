"""Render a logical query and its private extracts as one DataFrame function."""

import keyword
import re
from pathlib import PureWindowsPath

from ..workflow.model import CROSS, CSV_LIST, identifier, key, merge_keys, tables
from .bindings import bind_variables, expand_lists, expand_pivots
from .sql import compact, remote, simplify_layers, split_sql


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


class QueryBuilder:
    """Track inputs and emitted statements for one numbered query module."""

    def __init__(self, stage, notes, number):
        self.stage, self.notes = stage, notes
        self.module = f"q{number:02}_{stage.name}"
        self.step = f"Step {number:02} [{stage.name}]"
        self.imports, self.constants, self.params, self.lines = set(), {}, {}, []
        self.frames, self.pivots = {}, {}
        last = self.stage.queries[-1]
        join = merge_keys(last)
        files = {alias.lower(): key(file) for file, alias in tables(last)}
        self.left_file, self.right_file = (
            (files.get(join[0]), files.get(join[1])) if join else (None, None)
        )

    def source(self, file):
        filename = key(file)
        if filename not in self.frames:
            name = identifier(PureWindowsPath(file).stem)
            if name in {"site", "cfg", "sql", "pd", "history", "recipients", "conn", "df"}:
                name += "_input"
            while name in self.params:
                name += "_2"
            self.params[name] = file
            self.frames[filename] = name
        return self.frames[filename]

    def build(self):
        for number, task in enumerate(self.stage.queries, 1):
            self.emit(number, task)
        return self

    def template_context(self):
        return dict(
            step=self.step,
            imports=sorted(self.imports),
            constants=self.constants,
            params=self.params,
            body="\n".join(self.lines),
            mongo=any(q.options.get("OLEDB", "").upper() == "MONGO" for q in self.stage.queries),
        )

    def emit(self, number, task):
        sql = task.body.strip()
        df = "df" if number == len(self.stage.queries) else f"raw_{number}"
        suffix = f"_{number}" if number > 1 else ""
        inputs = {alias.lower(): self.source(file) for file, alias in tables(task)}
        joined = merge_keys(task)
        lists = list(CSV_LIST.finditer(sql))
        if not self.try_dataframe(sql, df, inputs, joined, lists):
            self.emit_sql(task, number, df, inputs, sql, suffix, lists)
        self.frames[key(task.output)] = df

    def try_dataframe(self, sql, df, inputs, joined, lists):
        if joined and joined[0] in inputs and joined[1] in inputs:
            left, right, (lk, rk) = joined
            self.lines.append(
                f"{df} = pd.merge({inputs[left]}, {inputs[right]}, left_on={list(lk)!r}, "
                f"right_on={list(rk)!r}, how='left')"
            )
            if re.search(r"\bDISTINCT\b", sql, re.I):
                self.lines.append(f"{df} = {df}.drop_duplicates()")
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
            self.params["history"] = "hist.csv"
            frame = next(iter(inputs.values()))
            col, alias = m[2].lower(), m[3] or m[2]
            self.lines.extend(
                [
                    "hist_lots = history.iloc[:, 0] if not history.empty else []",
                    f"{df} = {frame}.loc[~{frame}[{col!r}].isin(hist_lots), "
                    f"[{col!r}]].rename(columns={{{col!r}: {alias!r}}})",
                ]
            )
            if m[1]:
                self.lines.append(f"{df} = {df}.drop_duplicates()")
        else:
            return False
        return True

    def emit_sql(self, task, number, df, inputs, sql, suffix, lists):
        changes = []
        sql = expand_lists(task, sql, lists, self.source, self.imports, changes)
        if not task.sqlite:
            self.params["site"] = None
            sql, read = remote(task, sql, self.imports, self.notes)
            if "{schema}" in sql:
                node = task.options["NODE"].strip("<>").split(".")[-1].upper()
                changes.append(f"sql = sql.replace('{{schema}}', load_site_var({node!r})[site])")
        else:
            self.imports.add("from query import run_sqlite")
            sql = simplify_layers(sql)
            sql = expand_pivots(sql, self.pivots, changes, inputs)
        sql, bindings = bind_variables(task, sql, self.params, changes, self.notes, self.stage)
        setup, final = split_sql(sql) if task.sqlite else ("", sql)
        dynamic_setup = bool(setup and changes)
        if dynamic_setup:
            final = setup + "\n-- final query --\n" + final
            setup = ""
            changes.append("setup, sql = sql.split('-- final query --', 1)")
        if setup:
            self.constants["SETUP" + suffix] = compact(setup)
        self.constants["SQL" + suffix] = compact(final)
        if changes or not task.sqlite:
            self.lines.extend([f"sql = SQL{suffix}", *changes])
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
            self.lines.append(f"{df} = run_sqlite({', '.join(args)})")
        else:
            self.remote_result(task, number, df, read)
        if task.options.get("CTROW"):
            self.imports.add("from query import pivot")
            if any(CROSS.search(q.body) and not merge_keys(q) for q in self.stage.queries[number:]):
                self.lines.append(f"{df}_index_size = len({df}.columns) - 2")
            _pivot(task, df, self.lines)
            self.pivots[task.options.get("CTARRAY", "").split(",")[0].lower()] = df

    def remote_result(self, task, number, df, read):
        self.lines.append(f"{df} = {read}")
        node = task.options.get("NODE", "Oracle").strip("<>").split(".")[-1]
        self.lines.append(f'logger.info(f"{self.step}: {node} returned ({{len({df})}} rows)")')
        if (
            number == len(self.stage.queries) - 1
            and self.right_file == key(task.output)
            and self.left_file in self.frames
        ):
            self.lines.extend(
                [
                    f"if {df}.empty:",
                    f"    df = {self.frames[self.left_file]}.drop_duplicates()",
                    f'    logger.info(f"{self.step}: empty right pull; '
                    'completed ({len(df)} rows)")',
                    "    return df",
                ]
            )
        elif (
            number == len(self.stage.queries)
            or any(
                key(re.sub(r"->\d+$", "", m[1])) == key(task.output)
                for later in self.stage.queries[number:]
                for m in CSV_LIST.finditer(later.body)
            )
            or self.left_file == key(task.output)
        ):
            self.lines.extend(
                [
                    f"if {df}.empty:",
                    f'    logger.info("{self.step}: completed (0 rows)")',
                    "    return pd.DataFrame()",
                ]
            )
        if not task.options.get("CTROW"):
            self.lines.append(f"{df}.columns = {df}.columns.str.lower()")
