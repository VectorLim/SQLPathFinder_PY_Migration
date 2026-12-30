"""Collect Python statements and only keep assignments whose result is read."""

from __future__ import annotations

import ast

from .context import WorkflowContext
from .emitters.translator import DEFAULT, Registry
from .plan import ProjectPlan
from .workflow.model import Step


def plan_workflow(steps: list[Step], registry: Registry = DEFAULT) -> ProjectPlan:
    """Plan the workflow and drop unused assignments while retaining their calls."""
    ctx = WorkflowContext(registry.snapshot())
    ctx.emit_all(steps)
    plan = ctx.plan
    if ctx.candidate_file and ctx.candidate_file in ctx.frames:
        plan.candidates = ctx.frame(ctx.candidate_file)

    tree = ast.parse("\n".join(ctx.lines))
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    for index, name in ctx.assignments.items():
        if name not in used:
            ctx.lines[index] = ctx.lines[index].replace(f"{name} = ", "", 1)
    plan.mail = "recipients" in used
    plan.files = "work" in used
    plan.workflow = "\n".join(ctx.lines)
    return plan
