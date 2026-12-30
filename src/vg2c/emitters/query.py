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
    computed_functions,
    expand_pivots,
    list_closings,
    merge_keys,
    remote,
    simplify_layers,
    split_sql,
)
from ..workflow.model import SWITCHES, Stage, identifier, key, tables
from .translator import Translator


def _pivot(task: Task) -> str:
    """Choose a pivot aggregation without re-aggregating SQL counts or averages."""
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
        """Reserve names and collect dependencies for this stage in workflow order."""
        self.task, self.name = stage.query, stage.name
        self.notes = context.plan.notes
        self.helpers = context.plan.query_helpers
        self.module = f"q{number:02}_{stage.name}"
        self.step = f"Step {number:02} [{stage.name}]"
        self.imports: set[str] = set()
        self.constants: dict[str, str] = {}
        self.params: dict[str, str | None] = {}
        self.lines: list[str] = []
        self.entrypoint = f"query_{stage.name}"
        self.result = "df"
        self.purpose = f"Run the {self.task.engine} query for {stage.name}."
        self.frames: dict[str, str] = {}
        self.available = context.frames
        self.pivots = context.frames.pivots
        self.increment: tuple[str, int, str] | None = None

    def source(self, file: str) -> str:
        """Assign one collision-free parameter to each input file."""
        filename = key(file)
        if filename not in self.frames:
            result = self.available.get(filename)
            if result:
                name = result.variable
                if name.endswith("_df"):
                    name = name[:-3]
            else:
                name = identifier(PureWindowsPath(file).stem)
            if name in {"site", "cfg", "sql", "pd", "history", "recipients", "conn", "df", "work"}:
                name += "_input"
            while name in self.params:
                name += "_2"
            self.params[name] = file
            self.frames[filename] = name
        return self.frames[filename]

    def build(self) -> QueryBuilder:
        """Select a DataFrame transformation or emit the original query with bound inputs."""
        task = self.task
        sql = task.body.strip()
        inputs = {alias.lower(): self.source(file) for file, alias in tables(task)}
        lists = list(CSV_LIST.finditer(sql))
        if not self.try_dataframe(sql, inputs, lists):
            self.emit_sql(task, inputs, sql, lists)
        return self

    def template_context(self) -> dict[str, object]:
        """Provide the signature, imports and body rendered by templates/query_step.py.j2."""
        types = {"work": "Path", "site": "str", "cfg": "dict[str, str]", "recipients": "list[str]"}
        return dict(
            step=self.step,
            purpose=self.purpose,
            entrypoint=self.entrypoint,
            result=self.result,
            imports=sorted(self.imports),
            constants=self.constants,
            params=[f"{name}: {types.get(name, 'pd.DataFrame')}" for name in self.params],
            body="\n".join(self.lines),
            mongo=self.task.mongo,
        )

    def try_dataframe(self, sql: str, inputs: dict[str, str], lists: list[re.Match[str]]) -> bool:
        """Use pandas for recognized operations and leave other queries to their SQL engine."""
        joined = merge_keys(self.task)
        if joined and joined[0] in inputs and joined[1] in inputs:
            self.emit_merge(sql, inputs, joined)
            return True
        if len(inputs) != 1 or len(lists) != 1:
            return False
        return self.try_history_filter(sql, next(iter(inputs.values())), lists[0])

    def emit_merge(self, sql: str, inputs: dict[str, str], joined: JoinKeys) -> None:
        """Left-join a pivot to its source, retaining source rows when the pivot is empty."""
        self.purpose = "Attach pivoted measurements while retaining unmatched source rows."
        left, right, (lk, rk) = joined
        self.lines.extend(
            [
                f"if {inputs[left]}.empty or {inputs[right]}.empty:",
                f"    return {inputs[left]}"
                + (".drop_duplicates()" if re.search(r"\bDISTINCT\b", sql, re.I) else ""),
                f"df = pd.merge({inputs[left]}, {inputs[right]}.dropna(subset={list(rk)!r}), "
                f"left_on={list(lk)!r}, "
                f"right_on={list(rk)!r}, how='left')",
            ]
        )
        if re.search(r"\bDISTINCT\b", sql, re.I):
            self.result = "df.drop_duplicates()"

    def try_history_filter(self, sql: str, frame: str, item: re.Match[str]) -> bool:
        """Translate a single projected column excluded by the first history column."""
        if key(item[1]) not in ("hist.csv", "hist.txt") or item[2] != "1":
            return False
        if sql[item.end() :].strip(" \r\n\t);"):
            return False
        projection = re.fullmatch(
            r"SELECT\s+(?:/\*.*?\*/\s*)?(?P<distinct>DISTINCT\s+)?"
            r"(?:\w+\.)?\[?(?P<column>\w+)\]?\s+(?:AS\s+\[?(?P<alias>\w+)\]?\s+)?"
            r"FROM\s+\[?\w+\]?(?:\s+\w+)?\s+WHERE\s+NOT\s*\(\s*"
            r"(?:\w+\.)?\[?(?P=column)\]?\s+IN\s*",
            sql[: item.start()],
            re.I,
        )
        if not projection:
            return False
        self.purpose = "Return candidates whose identifiers are absent from site history."
        self.params["history"] = "hist.csv"
        col = projection["column"].lower()
        alias = projection["alias"] or projection["column"]
        self.lines.extend(
            [
                "hist_lots = history.iloc[:, 0] if not history.empty else pd.Series(dtype=str)",
                f"df = {frame}.loc[~{frame}[{col!r}].isin(hist_lots), "
                f"[{col!r}]].rename(columns={{{col!r}: {alias!r}}})",
            ]
        )
        if projection["distinct"]:
            self.result = "df.drop_duplicates()"
        return True

    def expand_lists(self, sql: str, lists: list[re.Match[str]], changes: list[str]) -> str:
        """Replace CSV list macros with runtime values and guard empty upstream results."""
        original = sql
        closings = list_closings(sql, lists)
        guarded = set()
        for i, item in enumerate(lists):
            file, col, predicate = item.groups()
            file, _, increment = file.partition("->")
            frame = self.source(file)
            if (
                not self.task.sqlite
                and file in self.available
                and frame not in guarded
                and not re.search(
                    r"\bNOT\s*\(?\s*$", original[: item.start()].rstrip()[: -len(predicate)], re.I
                )
            ):
                self.lines.extend([f"if {frame}.empty:", "    return pd.DataFrame()"])
                guarded.add(frame)
            columns = self.available.pivot_columns.get(key(file), [])
            if col.isdigit() and 0 < int(col) <= len(columns):
                col = columns[int(col) - 1]
            series = (
                f"{frame}.iloc[:, {int(col) - 1}]" if col.isdigit() else f"{frame}[{col.lower()!r}]"
            )
            token = f"{{values_{i}}}"
            if increment:
                spec = (series, int(increment), predicate)
                if self.task.sqlite or spec[1] <= 0 or self.increment not in (None, spec):
                    raise ValueError("Expected one positive remote CSV list increment per query")
                self.increment = spec
                token = "{batch_values}"
            sql = sql.replace(item[0], token + (")" if i in closings else ""), 1)
            self.imports.add("from query import sql_in_list")
            if increment:
                continue
            if key(file) in ("hist.csv", "hist.txt") or frame not in guarded:
                # A new HIST.txt has no columns. NOT IN (NULL) would reject every candidate.
                empty = (
                    "(SELECT NULL WHERE 1=0)"
                    if self.task.sqlite
                    else "(SELECT NULL FROM dual WHERE 1=0)"
                )
                values = f"sql_in_list({series}, {predicate!r}) if not {frame}.empty else {empty!r}"
            else:
                values = f"sql_in_list({series}, {predicate!r})"
            changes.append(f"sql = sql.replace({token!r}, {values})")
        return sql

    def bind_variables(self, sql: str, changes: list[str]) -> tuple[str, dict[str, str]]:
        """Map workflow variables to parameters, binding SQLite literals when possible."""
        bindings = {}
        for var in dict.fromkeys(re.findall(r"<<<([\w-]+)>>>", sql)):
            token = f"<<<{var}>>>"
            if var.lower() == "demail":
                self.params["recipients"] = None
                expr = "';'.join(recipients)"
            elif var.upper() == "CL_SITE":
                self.params["site"] = None
                expr = "site"
            else:
                self.params["cfg"] = None
                switch = (
                    var.lower() if var.lower().startswith("spf-") else SWITCHES.get(var.upper())
                )
                expr = f"cfg[{switch or var!r}]"
                if not switch:
                    self.notes.append(f"Supply {var} in CONFIG/config.txt for {self.name}.")
            if (
                self.task.sqlite
                and var.isidentifier()
                and f"'{token}'" in sql
                and ";" not in sql.rstrip(";")
            ):
                sql = sql.replace(f"'{token}'", ":" + var)
                bindings[var] = expr
            else:
                changes.append(f"""sql = sql.replace({token!r}, {expr}.replace("'", "''"))""")
        return sql, bindings

    def sqlite_initializers(self, sql: str) -> list[str]:
        """Include only the SQLite extensions used by a computed expression."""
        calls = computed_functions(sql)
        initializers = []
        if calls & {"STDEV", "VAR"} or any(re.fullmatch(r"P\d\d", name) for name in calls):
            self.helpers.add("statistics")
            self.imports.add("from query.statistics import register_statistics")
            initializers.append("register_statistics")
            self.notes.append(
                "Verify linear percentiles and sample deviation against native SQLite."
            )
        if calls & {
            "JSONVALUE",
            "JSONKEYVALPAIR",
            "SPFREGEXSEARCH",
            "SPFREGEXREPLACE",
            "SPFPREPLIKEVALUE",
        }:
            self.helpers.add("expressions")
            self.imports.add("from query.expressions import register_expressions")
            initializers.append("register_expressions")
        if "SPFWRITELOBTOFILE" in calls:
            self.helpers.add("expressions")
            self.imports.update(
                {
                    "from functools import partial",
                    "from pathlib import Path",
                    "from query.expressions import register_lob",
                }
            )
            self.params["work"] = None
            initializers.append("partial(register_lob, work=work)")
            self.notes.append(
                "SPFWriteLOBToFile destinations must resolve within the run directory."
            )
        return initializers

    def emit_sql(
        self, task: Task, inputs: dict[str, str], sql: str, lists: list[re.Match[str]]
    ) -> None:
        """Prepare SQL constants, substitutions and the local or remote reader call."""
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
            initializers = self.sqlite_initializers(task.body)
            if initializers:
                args.append(f"configure=({', '.join(initializers)},)")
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
            call = f"run_sqlite({', '.join(args)})"
            if not task.options.get("CTROW"):
                self.result = call
            else:
                self.lines.append(f"df = {call}")
        else:
            if self.increment:
                series, size, predicate = self.increment
                self.lines.extend(
                    [
                        f"values = {series}.dropna().drop_duplicates()",
                        "if values.empty:",
                        "    return pd.DataFrame()",
                        "parts = []",
                        f"for start in range(0, len(values), {size}):",
                        f"    chunk = sql_in_list(values.iloc[start:start + {size}], "
                        f"{predicate!r})",
                        f"    statement = {statement}.replace('{{batch_values}}', chunk)",
                        f"    parts.append({read.format(sql='statement')})",
                    ]
                )
                self.remote_result(task, "pd.concat(parts, ignore_index=True)")
            else:
                self.remote_result(task, read.format(sql=statement))
        if task.options.get("CTROW"):
            self.imports.add("from query import pivot")
            self.purpose = "Pivot the query results into one column per measurement."
            self.result = _pivot(task)

    def remote_result(self, task: Task, read: str) -> None:
        """Log reader row counts and normalize columns for downstream queries."""
        self.lines.append(f"df: pd.DataFrame = {read}")
        self.imports.add("import pylog")
        self.lines.append(
            f'pylog.icmpcslog().info(f"{self.step}: {task.engine} returned ({{len(df)}} rows)")'
        )
        if not task.options.get("CTROW"):
            self.lines.append("df.columns = [col.lower() for col in df.columns]")


class Query(Translator[Stage]):
    """Connect the query_step.py.j2 module to its call in main.py.j2."""

    kinds = (Stage,)

    def emit(self, task: Stage, ctx: WorkflowContext) -> None:
        """Register the query, its output frame and any explicit file export."""
        if "<<<spf-job-start-gmt-time>>>" in task.query.body.lower():
            ctx.plan.job_start_gmt = True
        query = QueryBuilder(task, ctx, len(ctx.plan.queries) + 1).build()
        ctx.plan.queries.append(
            QueryModule(query.module, query.entrypoint, task.query.engine, query.template_context())
        )
        ctx.plan.imports.add(f"from query.{query.module} import {query.entrypoint}")
        args = [ctx.frame(file) if file else param for param, file in query.params.items()]
        final = task.query
        ctx.frames.pivot_columns.pop(key(task.output), None)
        if final.options.get("CTROW"):
            ctx.frames.pivot_columns[key(task.output)] = final.options["CTROW"].lower().split(",")
            ctx.frames.pivots[final.options.get("CTARRAY", "").split(",")[0].lower()] = task.output
        headers = (
            None if final.sqlite or final.options.get("CTROW") else final.options.get("HEADERS")
        )
        inputs = list(tables(final))
        source = inputs[0][0] if len(inputs) == 1 else None
        df = ctx.frames.register(task.output, task.name + "_df", headers, ctx.scope, source)
        ctx.assignments[len(ctx.lines)] = df
        ctx.add(f"{df} = {query.entrypoint}({', '.join(args)})")
        if task.export or PureWindowsPath(task.output).drive:
            ctx.materialize(task.output)
