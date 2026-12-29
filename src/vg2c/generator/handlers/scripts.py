import ast
import re
from pathlib import PureWindowsPath

from ...source.spfsql import arguments
from ...workflow.model import identifier, key
from ..expressions import MACRO, text


def write(c, task):
    file = task.output or task.args[0]
    body = task.body.partition("<EOF>")[0] or (task.args[1] if len(task.args) > 1 else "")
    chunks = re.split(r"""(\\\\[\w.-]+\\[^,\r\n'"]+)""", body)
    if file.lower().endswith(".py"):
        ast.parse(body, filename=file)
        c.scripts[key(file)] = body
        if len(chunks) == 1 and not MACRO.search(body):
            asset = f"{len(c.assets) + 1}_{identifier(PureWindowsPath(file).stem)}.py"
            c.assets[asset] = body
            c.imports.add("import shutil")
            c.add(f"shutil.copy2(Path(__file__).parent / 'templates/{asset}', {c.path(file)})")
            return
    parts = [f"str({c.path(v)})" if i % 2 else text(v) for i, v in enumerate(chunks) if v]
    content = " + ".join(parts) or "''"
    c.add(f"{c.path(file)}.write_text({content}, encoding='utf-8', newline='\\n')")


def python(c, task):
    if task.kind == "PYSCRIPT" and task.body.strip():
        ast.parse(task.body)
        for line in task.body.splitlines():
            c.add(line)
        return
    if not task.args:
        return legacy(c, task)
    script = task.args[0]
    c.imports.update({"import subprocess", "import sys"})
    for file in c.frames:
        if file in c.scripts.get(key(script), "").lower():
            c.materialize(file)
    args = [f"str({c.path(script)})"]
    for arg in arguments(task.args[1] if len(task.args) > 1 else ""):
        args.append(f"str({c.path(arg)})" if PureWindowsPath(arg).drive else text(arg))
    filename = PureWindowsPath(script).name
    c.notes.append(f"Review external Python script {filename} and its dependencies.")
    c.add(f"subprocess.run([sys.executable, {', '.join(args)}], cwd=work, check=True)")


def legacy(c, task):
    name = identifier(task.kind)
    c.imports.add("import legacy_win")
    raw = task.options.get("UTILITIES", task.kind)
    raw = re.sub(r"(?i)(password|api_key|api_config|pwd)\s*=\s*\S+", r"\1=<redacted>", raw)
    c.stubs[name] = raw if "\\\\" not in raw else PureWindowsPath(arguments(raw)[0]).name
    c.notes.append(f"Port legacy_win.{name} before deployment.")
    c.add(f"legacy_win.{name}()")
