from ..workflow.control import Conditional, Loop
from .base import Emitter
from .expressions import condition


class ConditionalEmitter(Emitter):
    kinds = (Conditional,)

    def emit(self, task, ctx):
        test = task.test
        args = test.args
        expression = condition(ctx, test, *args[:3])
        if len(args) >= 7 and args[3].upper() in ("AND", "OR"):
            expression += f" {args[3].lower()} " + condition(ctx, test, *args[4:7])
        with ctx.block(f"if {expression}:"):
            ctx.emit_all(task.body)
        if task.otherwise is not None:
            with ctx.block("else:"):
                ctx.emit_all(task.otherwise)


class LoopEmitter(Emitter):
    kinds = (Loop,)

    def emit(self, task, ctx):
        with ctx.block(f"for row in {ctx.frame(task.source)}.to_dict('records'):"):
            ctx.add("cfg = {**cfg, **row}")
            ctx.emit_all(task.body)
