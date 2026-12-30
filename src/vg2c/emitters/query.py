"""Render one named DataFrame function per source query."""

from __future__ import annotations

import keyword
import re
from pathlib import PureWindowsPath

from ..context import WorkflowContext
from ..plan import QueryModule
from ..source import Task
from ..sql import (
    CSV_LIST,
    JoinKeys,
    compact,
    expand_pivots,
    merge_keys,
    remote,
    simplify_layers,
    split_sql,
)
from ..workflow.model import SWITCHES, Stage, identifier, key, tables
from .translator import Translator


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
        self.pivots = context.frames.pivots

    def source(self, file: str) -> str:
        filename = key(file)
        if filename not in self.frames:
            result = self.available.get(filename)
            if result:
                name = result.variable
                if name.endswith("_df"):
                    name = name[:-3]
            else:
                name = identifier(PureWindowsPath(file).stem)
            if name in {"site", "cfg", "sql", "pd", "history", "recipients", "conn", "df"}:
                name += "_input"
            while name in self.params:
                name += "_2"
            self.params[name] = file
            self.frames[filename] = name
        return self.frames[filename]

    def build(self) -> QueryBuilder:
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

    def expand_lists(self, sql: str, lists: list[re.Match[str]], changes: list[str]) -> str:
        original = sql
        guarded = set()
        for i, item in enumerate(lists):
            file, col, predicate = item.groups()
            file = re.sub(r"->\d+$", "", file)
            frame = self.source(file)
            if not self.task.sqlite and file in self.available and frame not in guarded:
                self.lines.extend([f"if {frame}.empty:", "    return pd.DataFrame()"])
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
            self.imports.add("from query import sql_in_list")
            changes.append(f"sql = sql.replace({token!r}, sql_in_list({series}, {predicate!r}))")
        return sql

    def bind_variables(self, sql: str, changes: list[str]) -> tuple[str, dict[str, str]]:
        bindings = {}
        for var in dict.fromkeys(re.findall(r"<<<(\w+)>>>", sql)):
            token = f"<<<{var}>>>"
            if var.lower() == "demail":
                self.params["recipients"] = None
                expr = "';'.join(recipients)"
            elif var.upper() == "CL_SITE":
                self.params["site"] = None
                expr = "site"
            else:
                self.params["cfg"] = None
                switch = SWITCHES.get(var.upper())
                expr = f"cfg[{switch or var!r}]"
                if not switch:
                    self.notes.append(f"Supply {var} in CONFIG/config.txt for {self.name}.")
            if self.task.sqlite and f"'{token}'" in sql and ";" not in sql.rstrip(";"):
                sql = sql.replace(f"'{token}'", ":" + var)
                bindings[var] = expr
            else:
                changes.append(f"""sql = sql.replace({token!r}, {expr}.replace("'", "''"))""")
        return sql, bindings

    def emit_sql(
        self, task: Task, inputs: dict[str, str], sql: str, lists: list[re.Match[str]]
    ) -> None:
        changes: list[str] = []
        sql = self.expand_lists(sql, lists, changes)
        if not task.sqlite:
            self.params["site"] = None
            sql, read = remote(task, sql, self.imports, self.notes, changes)
        else:
            self.imports.add("from query import run_sqlite")
            sql = simplify_layers(sql)
            sql = expand_pivots(sql, self.pivots, self.source, changes, inputs)
        sql, bindings = self.bind_variables(sql, changes)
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


class Query(Translator[Stage]):
    kinds = (Stage,)

    def emit(self, task: Stage, ctx: WorkflowContext) -> None:
        query = QueryBuilder(task, ctx, len(ctx.plan.queries) + 1).build()
        ctx.plan.queries.append(
            QueryModule(query.module, query.entrypoint, task.query.engine, query.template_context())
        )
        ctx.plan.imports.add(f"from query.{query.module} import {query.entrypoint}")
        args = [ctx.frame(file) if file else param for param, file in query.params.items()]
        final = task.query
        if final.options.get("CTROW"):
            ctx.frames.pivots[final.options.get("CTARRAY", "").split(",")[0].lower()] = task.output
        headers = (
            None if final.sqlite or final.options.get("CTROW") else final.options.get("HEADERS")
        )
        inputs = list(tables(final))
        source = inputs[0][0] if len(inputs) == 1 else None
        df = ctx.frames.register(task.output, task.name + "_df", headers, ctx.scope, source)
        ctx.assignments[len(ctx.lines)] = df
        ctx.add(f"{df} = {query.entrypoint}({', '.join(args)})")
        if PureWindowsPath(task.output).drive:
            ctx.add(f"{df}.to_csv({ctx.path(task.output)}, index=False)")
