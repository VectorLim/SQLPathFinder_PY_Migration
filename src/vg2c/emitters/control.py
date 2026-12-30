"""Translate structured control flow without reading source delimiters."""

from contextlib import nullcontext
from pathlib import PureWindowsPath

from ..context import WorkflowContext, text
from ..workflow.model import Batch, Comparison, Conditional, ForLoop, Loop, identifier, key
from .translator import Translator


class ConditionalEmitter(Translator[Conditional]):
    """Translate normalized comparisons and branches into Python control flow."""

    kinds = (Conditional,)

    @staticmethod
    def comparison(ctx: WorkflowContext, test: Comparison) -> str:
        """Build a Python comparison for a row count or configuration value."""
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
        if test.numeric:
            return f"float({value}) {op} float({text(right)})"
        return f"{value} {op} {text(right)}"

    def emit(self, task: Conditional, ctx: WorkflowContext) -> None:
        """Emit an if block and its optional second condition and else block."""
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
    """Translate a normalized file-backed macro loop into a Python loop."""

    kinds = (Loop,)

    def emit(self, task: Loop, ctx: WorkflowContext) -> None:
        """Iterate over input rows and merge each row into the workflow configuration."""
        with ctx.block(f"for row in {ctx.frame(task.source)}.to_dict('records'):"):
            ctx.add("cfg = {**cfg, **row}")
            ctx.emit_all(task.body)


class BatchEmitter(Translator[Batch]):
    """Slice a frame in source order and combine independent batch results once."""

    kinds = (Batch,)

    def emit(self, task: Batch, ctx: WorkflowContext) -> None:
        """Bind the loop file to each slice without a temporary CSV exchange."""
        ctx.plan.imports.add("import pandas as pd")
        source = ctx.frame(task.source)
        stem = identifier(PureWindowsPath(task.target).stem)
        if not source.isidentifier():
            ctx.add(f"{stem}_source = {source}")
            source = f"{stem}_source"
        parts = f"{stem}_parts"
        offset = f"{stem}_start"
        append = task.append
        if append:
            dest = append.args[0]
            initial = ctx.frame(dest) if dest in ctx.frames and not task.intermediate else ""
            ctx.add(f"{parts} = [{initial}]")
        with ctx.block(f"for {offset} in range(0, len({source}), {task.size}):"):
            batch = ctx.frames.register(task.target, stem + "_batch", None, ctx.scope, task.source)
            ctx.frames.pivot_columns[key(task.target)] = ctx.frames.pivot_columns.get(
                key(task.source), []
            )
            ctx.add(f"{batch} = {source}.iloc[{offset}:{offset} + {task.size}]")
            with ctx.block("try:") if task.continue_on_error else nullcontext():
                ctx.emit_all(task.body)
                if append:
                    frame = ctx.frame(append.args[1])
                    ctx.add(f"{parts}.append({frame})")
            if task.continue_on_error:
                with ctx.block("except Exception:"):
                    ctx.add(f'logger.exception("Skipping failed batch at row %s", {offset} + 1)')
        if append:
            name = identifier(PureWindowsPath(dest).stem) + "_df"
            output = ctx.frames.register(dest, name, None, ctx.scope, None)
            # A surrounding loop can revisit this append before leaving its scope.
            if ctx.scope and not task.intermediate and not initial:
                ctx.frames.resolve(dest, (), ctx.plan)
                with ctx.block(f"if {parts}:"):
                    ctx.add(f"{output} = pd.concat([{output}, *{parts}], ignore_index=True)")
                    ctx.materialize(dest)
                return
            ctx.add(
                f"{output} = pd.concat({parts}, ignore_index=True) if {parts} else pd.DataFrame()"
            )
            if not task.intermediate:
                with ctx.block(f"if {parts}:"):
                    ctx.materialize(dest)


class ForLoopEmitter(Translator[ForLoop]):
    """Generate a numeric Python loop with the export's local counter substitutions."""

    kinds = (ForLoop,)

    def emit(self, task: ForLoop, ctx: WorkflowContext) -> None:
        """Visit inclusive bounds and restore the enclosing configuration after the loop."""
        start, end, stride = task.start, task.end, task.step
        suffix = task.suffix
        tag = identifier("loop_" + suffix)
        counter, step = f"{tag}_counter", f"{tag}_step"
        if task.legacy:
            iterator = f"({start},)"
        elif not stride:
            iterator = "range(0)"
        elif stride.is_integer():
            stop = end + (1 if stride > 0 else -1)
            iterator = f"range({start}, {stop}, {int(stride)})"
        else:
            count = int(abs((end - start) / stride)) + 1
            iterator = f"({start} + i * {stride} for i in range({count}))"
        ctx.add(f"{tag}_cfg = cfg")
        with ctx.block(f"for {counter} in {iterator}:"):
            if task.legacy:
                ctx.add(f"{step} = {int(stride)}")
            elif min(start, end) == 0:
                ctx.add(f"{step} = {-stride}")
            else:
                bound = "min" if stride > 0 else "max"
                ctx.add(f"{step} = -{bound}({stride}, {end} - {counter})")
            values = {
                f"spf-start-{suffix}": repr(str(start)),
                f"spf-end-{suffix}": repr(str(end)),
                f"spf-step-{suffix}": f"str({step})",
                f"spf-step-{suffix}-int": f"str(int({step}))",
                f"spf-loop-ctr-{suffix}": f"str({counter})"
                if task.legacy
                else f"str(float({counter}))",
                f"spf-loop-ctr-{suffix}-int": f"str(int({counter}))",
            }
            with ctx.block("cfg = {"):
                ctx.add(f"**{tag}_cfg,")
                for name, value in values.items():
                    ctx.add(f"{name!r}: {value},")
            ctx.add("}")
            ctx.emit_all(task.body)
        ctx.add(f"cfg = {tag}_cfg")
