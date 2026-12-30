"""Translate structured control flow without reading source delimiters."""

from ..context import WorkflowContext, text
from ..workflow.model import Comparison, Conditional, Loop
from .translator import Translator


class ConditionalEmitter(Translator[Conditional]):
    kinds = (Conditional,)

    @staticmethod
    def comparison(ctx: WorkflowContext, test: Comparison) -> str:
        left, op, right = test.left, test.operator, test.right
        if test.row_file:
            frame = ctx.frame(test.row_file)
            if op == ">" and right == "0":
                return f"not {frame}.empty"
            return f"len({frame}) {op} {int(right)}"
        name = left[4:] if left.startswith("VAR(") else left
        if name.endswith(")"):
            name = name[:-1]
        value = text(name if "<<<" in name else f"<<<{name}>>>")
        return f"{value} {op} {text(right)}"

    def emit(self, task: Conditional, ctx: WorkflowContext) -> None:
        expression = self.comparison(ctx, task.test)
        if task.second:
            right = self.comparison(ctx, task.second)
            expression = f"{expression} {task.connector} {right}"
        with ctx.block(f"if {expression}:"):
            ctx.emit_all(task.body)
        if task.otherwise is not None:
            with ctx.block("else:"):
                ctx.emit_all(task.otherwise)


class LoopEmitter(Translator[Loop]):
    kinds = (Loop,)

    def emit(self, task: Loop, ctx: WorkflowContext) -> None:
        with ctx.block(f"for row in {ctx.frame(task.source)}.to_dict('records'):"):
            ctx.add("cfg = {**cfg, **row}")
            ctx.emit_all(task.body)
