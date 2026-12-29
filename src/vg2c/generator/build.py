"""Build ordered statements and keep query results in memory between stages."""

import ast
from pathlib import PureWindowsPath

from ..queries import QueryBuilder
from ..workflow.model import Stage, key
from .context import Result, WorkflowContext
from .handlers import HANDLERS
from .handlers.scripts import legacy


def stage(c, task):
    query = QueryBuilder(task, c, len(c.stages) + 1).build()
    c.stages.append(query)
    c.imports.add(f"from query.{query.module} import {query.function}")
    args = [c.frame(file) if file else param for param, file in query.params.items()]
    df = task.name + "_df"
    c.add(f"{df} = {query.function}({', '.join(args)})")
    final = task.query
    if final.options.get("CTROW"):
        c.pivots[final.options.get("CTARRAY", "").split(",")[0].lower()] = task.output
    headers = None if final.sqlite or final.options.get("CTROW") else final.options.get("HEADERS")
    c.frames[key(task.output)] = Result(task.output, df, headers, c.depth)
    if PureWindowsPath(task.output).drive:
        c.add(f"{df}.to_csv({c.path(task.output)}, index=False)")
    return df


def build_steps(tasks):
    c = WorkflowContext()
    assignments = {}
    for task in tasks:
        if isinstance(task, Stage):
            index = len(c.lines)
            assignments[index] = stage(c, task)
        else:
            HANDLERS.get(task.kind, legacy)(c, task)
    if c.depth:
        raise ValueError("Unclosed IF or macro")

    tree = ast.parse("\n".join(c.lines))
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    # A terminal query must still run even if no later step consumes its result.
    for index, name in assignments.items():
        if name not in used:
            c.lines[index] = c.lines[index].replace(f"{name} = ", "", 1)
    return c, "\n".join(c.lines), used
