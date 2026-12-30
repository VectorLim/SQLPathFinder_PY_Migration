"""Map structured nodes and SQLPathFinder command aliases to stateless emitters."""

from typing import Any

from ..context import WorkflowContext
from ..source import Task
from ..workflow.model import Action, Step
from . import Translator, actions, control, files, query, reports, scripts


class Registry:
    def __init__(self, *emitters: Translator[Any]) -> None:
        self.handlers: dict[str | type, Translator[Any]] = {}
        for emitter in emitters:
            for kind in emitter.kinds:
                if kind in self.handlers:
                    raise ValueError(f"Duplicate emitter for {kind}")
                self.handlers[kind] = emitter

    def emit(self, step: Step, ctx: WorkflowContext) -> None:
        kind = step.kind if isinstance(step, (Task, Action)) else type(step)
        if kind in self.handlers:
            self.handlers[kind].emit(step, ctx)
        elif isinstance(step, Task):
            scripts.legacy(ctx, step)
        else:
            raise ValueError(f"No emitter for {kind}")


DEFAULT = Registry(
    control.ConditionalEmitter(),
    control.LoopEmitter(),
    query.Query(),
    actions.Csr(),
    reports.CsrReport(),
    actions.Mms(),
    files.Copy(),
    files.Deliver(),
    files.Delete(),
    files.Rename(),
    files.Wait(),
    files.Append(),
    files.Archive(),
    files.Unzip(),
    reports.Email(),
    reports.Plot(),
    reports.Report(),
    scripts.Write(),
    scripts.Python(),
)
