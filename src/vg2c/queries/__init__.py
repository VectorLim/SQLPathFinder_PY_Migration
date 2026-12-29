"""Render one named DataFrame function per source query."""

import keyword
import re
from pathlib import PureWindowsPath
from typing import Self

from ..emitters.context import WorkflowContext
from ..source.spfsql import Task
from ..workflow.model import CSV_LIST, JoinKeys, Stage, identifier, key, merge_keys, tables
from .bindings import bind_variables, expand_lists, expand_pivots
from .sql import compact, remote, simplify_layers, split_sql


def _pivot(task: Task) -> str:
    opts = task.options
    header, value = opts["CTHEADER"].lower(), opts["CTVALUE"].lower()
    agg = re.search(
        rf"(?i)\b(max|min|sum|avg|count)\s*\([^)]*\)\s+AS\s+\[?{re.escape(value)}\b", task.body
    )
    func = agg[1].lower() if agg else "first"
    # SQL already computes COUNT and AVG. Do not count the aggregated rows again.
    if func in ("avg", "count"):
        func = "first"
    return f"pivot(df, {header!r}, {value!r}, agg={func!r})"


class QueryBuilder:
    """Track inputs and emitted statements for one numbered query module."""

    def __init__(self, stage: Stage, context: WorkflowContext, number: int) -> None:
        self.task, self.name = stage.query, stage.name
        self.notes = context.plan.notes
        self.module = f"q{number:02}_{stage.name}"
        self.step = f"Step {number:02} [{stage.name}]"
        self.imports: set[str] = set()
        self.constants: dict[str, str] = {}
        self.params: dict[str, str | None] = {}
        self.lines: list[str] = []
        self.entrypoint = f"query_{stage.name}"
        self.result = "df"
        self.frames: dict[str, str] = {}
        self.available = context.frames
        self.pivots = context.pivots

    def source(self, file: str) -> str:
        filename = key(file)
        if filename not in self.frames:
            result = self.available.get(filename)
            name = (
                result.variable.removesuffix("_df")
                if result
                else identifier(PureWindowsPath(file).stem)
            )
            if name in {"site", "cfg", "sql", "pd", "history", "recipients", "conn", "df"}:
                name += "_input"
            while name in self.params:
                name += "_2"
            self.params[name] = file
            self.frames[filename] = name
        return self.frames[filename]

    def build(self) -> Self:
        task = self.task
        sql = task.body.strip()
        inputs = {alias.lower(): self.source(file) for file, alias in tables(task)}
        lists = list(CSV_LIST.finditer(sql))
        if not self.try_dataframe(sql, inputs, merge_keys(task), lists):
            self.emit_sql(task, inputs, sql, lists)
        return self

    def template_context(self) -> dict[str, object]:
        types = {"site": "str", "cfg": "dict[str, str]", "recipients": "list[str]"}
        return dict(
            step=self.step,
            entrypoint=self.entrypoint,
            result=self.result,
            imports=sorted(self.imports),
            constants=self.constants,
            params=[f"{name}: {types.get(name, 'pd.DataFrame')}" for name in self.params],
            body="\n".join(self.lines),
            mongo=self.task.mongo,
        )

    def try_dataframe(
        self, sql: str, inputs: dict[str, str], joined: JoinKeys | None, lists: list[re.Match[str]]
    ) -> bool:
        if joined and joined[0] in inputs and joined[1] in inputs:
            left, right, (lk, rk) = joined
            self.lines.extend(
                [
                    f"if {inputs[left]}.empty or {inputs[right]}.empty:",
                    f"    return {inputs[left]}.drop_duplicates()",
                ]
            )
            self.lines.append(
                f"df = pd.merge({inputs[left]}, {inputs[right]}, left_on={list(lk)!r}, "
                f"right_on={list(rk)!r}, how='left')"
            )
            if re.search(r"\bDISTINCT\b", sql, re.I):
                self.result = "df.drop_duplicates()"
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
                    "hist_lots = history.iloc[:, 0] if not history.empty else pd.Series(dtype=str)",
                    f"df = {frame}.loc[~{frame}[{col!r}].isin(hist_lots), "
                    f"[{col!r}]].rename(columns={{{col!r}: {alias!r}}})",
                ]
            )
            if m[1]:
                self.result = "df.drop_duplicates()"
        else:
            return False
        return True

    def emit_sql(
        self, task: Task, inputs: dict[str, str], sql: str, lists: list[re.Match[str]]
    ) -> None:
        changes: list[str] = []
        sql = expand_lists(sql, lists, self, changes)
        if not task.sqlite:
            self.params["site"] = None
            sql, read = remote(task, sql, self.imports, self.notes, changes)
        else:
            self.imports.add("from query import run_sqlite")
            sql = simplify_layers(sql)
            sql = expand_pivots(sql, self.pivots, self.source, changes, inputs)
        sql, bindings = bind_variables(sql, self, changes)
        setup, final = split_sql(sql) if task.sqlite else ("", sql)
        dynamic_setup = bool(setup and changes)
        if dynamic_setup:
            final = setup + "\n-- final query --\n" + final
            setup = ""
            changes.append("setup, sql = sql.split('-- final query --', 1)")
        if setup:
            self.constants["SETUP"] = compact(setup)
        self.constants["SQL"] = compact(final)
        statement = "sql" if changes else "SQL"
        if changes:
            self.lines.extend(["sql = SQL", *changes])
        if task.sqlite:
            args = [statement]
            if setup:
                args.append("setup=SETUP")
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
            self.lines.append(f"df = run_sqlite({', '.join(args)})")
        else:
            self.remote_result(task, read.format(sql=statement))
        if task.options.get("CTROW"):
            self.imports.add("from query import pivot")
            self.result = _pivot(task)

    def remote_result(self, task: Task, read: str) -> None:
        self.lines.append(f"df: pd.DataFrame = {read}")
        self.imports.add("import pylog")
        self.lines.append(
            f'pylog.icmpcslog().info(f"{self.step}: {task.engine} returned ({{len(df)}} rows)")'
        )
        if not task.options.get("CTROW"):
            self.lines.extend(["if not df.empty:", "    df.columns = df.columns.str.lower()"])
