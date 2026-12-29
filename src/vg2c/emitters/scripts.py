import ast
import re
from pathlib import PureWindowsPath

from ..source.spfsql import Task, arguments
from ..workflow.model import identifier, key
from .base import Translator
from .context import WorkflowContext
from .expressions import MACRO, text


def legacy(ctx: WorkflowContext, task: Task) -> None:
    name = identifier(task.kind)
    ctx.plan.imports.add("import legacy_win")
    raw = task.options.get("UTILITIES", task.kind)
    raw = re.sub(r"(?i)(password|api_key|api_config|pwd)\s*=\s*\S+", r"\1=<redacted>", raw)
    ctx.plan.stubs[name] = raw if "\\\\" not in raw else PureWindowsPath(arguments(raw)[0]).name
    ctx.plan.notes.append(f"Port legacy_win.{name} before deployment.")
    ctx.add(f"legacy_win.{name}()")


class Write(Translator[Task]):
    kinds = ("WRITE-FILE", "WRITE-FILE2")

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        file = task.output or task.args[0]
        body = task.body.partition("<EOF>")[0] or (task.args[1] if len(task.args) > 1 else "")
        chunks = re.split(r"""(\\\\[\w.-]+\\[^,\r\n'"]+)""", body)
        if file.lower().endswith(".py"):
            ast.parse(body, filename=file)
            ctx.scripts[key(file)] = body
            if len(chunks) == 1 and not MACRO.search(body):
                asset = f"{len(ctx.plan.assets) + 1}_{identifier(PureWindowsPath(file).stem)}.py"
                ctx.plan.assets[asset] = body
                ctx.plan.imports.add("import shutil")
                ctx.add(
                    f"shutil.copy2(Path(__file__).parent / 'templates/{asset}', {ctx.path(file)})"
                )
                return
        parts = [f"str({ctx.path(v)})" if i % 2 else text(v) for i, v in enumerate(chunks) if v]
        content = " + ".join(parts) or "''"
        ctx.add(f"({ctx.path(file)}).write_text({content}, encoding='utf-8', newline='\\n')")


class Python(Translator[Task]):
    kinds = ("PYTHON", "RUN_PYTHON_SCRIPT", "PYSCRIPT")

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        if task.kind == "PYSCRIPT" and task.body.strip():
            ast.parse(task.body)
            for line in task.body.splitlines():
                ctx.add(line)
            return
        if not task.args:
            return legacy(ctx, task)
        script = task.args[0]
        ctx.plan.imports.update({"import subprocess", "import sys"})
        for file in ctx.frames:
            if file in ctx.scripts.get(key(script), "").lower():
                ctx.materialize(file)
        args = [f"str({ctx.path(script)})"]
        for arg in arguments(task.args[1] if len(task.args) > 1 else ""):
            args.append(f"str({ctx.path(arg)})" if PureWindowsPath(arg).drive else text(arg))
        filename = PureWindowsPath(script).name
        ctx.plan.notes.append(f"Review external Python script {filename} and its dependencies.")
        ctx.add(f"subprocess.run([sys.executable, {', '.join(args)}], cwd=work, check=True)")
