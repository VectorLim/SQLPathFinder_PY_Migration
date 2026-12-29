from pathlib import PureWindowsPath

from ..plan import QueryModule
from ..queries import QueryBuilder
from ..workflow.model import Stage, key, tables
from .base import Translator
from .context import Result, WorkflowContext


class Query(Translator[Stage]):
    kinds = (Stage,)

    def emit(self, task: Stage, ctx: WorkflowContext) -> None:
        query = QueryBuilder(task, ctx, len(ctx.plan.queries) + 1).build()
        ctx.plan.queries.append(
            QueryModule(query.module, query.entrypoint, task.query.engine, query.template_context())
        )
        ctx.plan.imports.add(f"from query.{query.module} import {query.entrypoint}")
        args = [ctx.frame(file) if file else param for param, file in query.params.items()]
        # Both branches writing the same output must bind the same Python variable.
        previous = ctx.frames.get(key(task.output))
        df = previous.variable if previous else task.name + "_df"
        ctx.assignments[len(ctx.lines)] = df
        ctx.add(f"{df} = {query.entrypoint}({', '.join(args)})")
        final = task.query
        if final.options.get("CTROW"):
            ctx.pivots[final.options.get("CTARRAY", "").split(",")[0].lower()] = task.output
        headers = (
            None if final.sqlite or final.options.get("CTROW") else final.options.get("HEADERS")
        )
        inputs = list(tables(final))
        source = inputs[0][0] if len(inputs) == 1 else None
        ctx.frames[key(task.output)] = Result(task.output, df, headers, ctx.scope, source)
        if PureWindowsPath(task.output).drive:
            ctx.add(f"{df}.to_csv({ctx.path(task.output)}, index=False)")
