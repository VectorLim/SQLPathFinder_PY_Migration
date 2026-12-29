"""Map structured nodes and SQLPathFinder command aliases to stateless emitters."""

from typing import Any

from ..source.spfsql import Task
from ..workflow.model import Action
from . import actions, archive, control, files, query, reports, scripts
from .base import Translator
from .context import WorkflowContext


class Registry:
    def __init__(self, *emitters: Translator[Any]) -> None:
        self.handlers: dict[str | type, Translator[Any]] = {}
        for emitter in emitters:
            for kind in emitter.kinds:
                if kind in self.handlers:
                    raise ValueError(f"Duplicate emitter for {kind}")
                self.handlers[kind] = emitter

    def emit(self, step: control.Step, ctx: WorkflowContext) -> None:
        if isinstance(step, control.Block):
            return step.emit(ctx)
        kind = step.kind if isinstance(step, (Task, Action)) else type(step)
        if kind in self.handlers:
            self.handlers[kind].emit(step, ctx)
        elif isinstance(step, Task):
            scripts.legacy(ctx, step)
        else:
            raise ValueError(f"No emitter for {kind}")


DEFAULT = Registry(
    query.Query(),
    actions.Csr(),
    actions.CsrReport(),
    actions.Mms(),
    files.Copy(),
    files.Deliver(),
    files.Delete(),
    files.Rename(),
    files.Wait(),
    files.Append(),
    archive.Archive(),
    archive.Unzip(),
    reports.Email(),
    reports.Plot(),
    reports.Report(),
    scripts.Write(),
    scripts.Python(),
)
