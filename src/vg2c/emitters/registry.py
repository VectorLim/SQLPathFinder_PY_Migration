"""Map structured nodes and SQLPathFinder command aliases to stateless emitters."""

from ..source.spfsql import Task
from ..workflow.model import Action
from . import actions, archive, control, files, query, reports, scripts
from .base import Emitter


class Registry:
    def __init__(self, *emitters: Emitter):
        self.handlers = {}
        for emitter in emitters:
            for kind in emitter.kinds:
                if kind in self.handlers:
                    raise ValueError(f"Duplicate emitter for {kind}")
                self.handlers[kind] = emitter

    def emit(self, step, ctx):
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
    query.QueryEmitter(),
    actions.CsrEmitter(),
    actions.CsrReportEmitter(),
    actions.MmsEmitter(),
    files.CopyEmitter(),
    files.DeliverEmitter(),
    files.DeleteEmitter(),
    files.RenameEmitter(),
    files.WaitEmitter(),
    files.AppendEmitter(),
    archive.ArchiveEmitter(),
    archive.UnzipEmitter(),
    reports.EmailEmitter(),
    reports.PlotEmitter(),
    reports.ReportEmitter(),
    scripts.WriteEmitter(),
    scripts.PythonEmitter(),
)
