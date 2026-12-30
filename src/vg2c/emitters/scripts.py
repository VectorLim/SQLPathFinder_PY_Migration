import ast
import re
from pathlib import PureWindowsPath

from ..context import MACRO, WorkflowContext, text
from ..source import Task, arguments
from ..workflow.model import identifier, key
from .translator import Translator


def legacy(ctx: WorkflowContext, task: Task) -> None:
    """Record a placeholder for a Windows utility that needs a manual port."""
    name = identifier(task.kind)
    ctx.plan.imports.add("import legacy_win")
    raw = task.options.get("UTILITIES", task.kind)
    raw = re.sub(r"(?i)(password|api_key|api_config|pwd)\s*=\s*\S+", r"\1=<redacted>", raw)
    ctx.plan.stubs[name] = raw if "\\\\" not in raw else PureWindowsPath(arguments(raw)[0]).name
    ctx.plan.notes.append(f"Port legacy_win.{name} before deployment.")
    # templates/legacy_win.py.j2 renders the recorded placeholder.
    ctx.add(f"legacy_win.{name}()")


class Write(Translator[Task]):
    """Translate write-file commands into runtime writes or packaged Python assets."""

    kinds = ("WRITE-FILE", "WRITE-FILE2")

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        """Package static Python scripts and emit runtime writes for other file content."""
        file = task.output or task.args[0]
        ctx.local_files.add(key(file))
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
        ctx.add(f"({ctx.path(file)}).write_bytes(({content}).encode('utf-8'))")


class Python(Translator[Task]):
    """Translate inline Python and external script commands."""

    kinds = ("PYTHON", "RUN_PYTHON_SCRIPT", "PYSCRIPT")

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        """Emit validated inline Python or execute a script with resolved arguments."""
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
                result = ctx.frames[file]
                if result.headers:
                    labels = result.headers.split(",")
                    # Oracle metadata may be lowercase while the embedded reader expects uppercase.
                    literals = {
                        n.value
                        for n in ast.walk(ast.parse(ctx.scripts[key(script)]))
                        if isinstance(n, ast.Constant) and isinstance(n.value, str)
                    }
                    result.headers = ",".join(
                        label.upper()
                        if label.upper() in literals and label not in literals
                        else label
                        for label in labels
                    )
                ctx.materialize(file)
        args = [f"str({ctx.path(script)})"]
        for arg in arguments(task.args[1] if len(task.args) > 1 else ""):
            args.append(f"str({ctx.path(arg)})" if PureWindowsPath(arg).drive else text(arg))
        filename = PureWindowsPath(script).name
        ctx.plan.notes.append(f"Review external Python script {filename} and its dependencies.")
        ctx.add(f"subprocess.run([sys.executable, {', '.join(args)}], cwd=work, check=True)")
