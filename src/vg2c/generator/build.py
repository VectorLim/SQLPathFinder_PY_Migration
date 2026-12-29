"""Build ordered statements and keep query results in memory between stages."""

import ast
import re
from pathlib import PureWindowsPath

from ..normalizer import Stage, identifier, key
from ..parser import arguments
from ..queries import query_context
from .expressions import MACRO, Context, Result, condition, text
from .handlers import HANDLERS, register


@register("IF-THEN")
def branch(c, task):
    args = task.args
    test = condition(c, task, *args[:3])
    if len(args) >= 7 and args[3].upper() in ("AND", "OR"):
        test += f" {args[3].lower()} " + condition(c, task, *args[4:7])
    c.add(f"if {test}:")
    c.blocks.append("if")


@register("START-MACRO", "ALWAYS")
def loop(c, task):
    if task.kind == "ALWAYS" or re.search(r"(?i)(configsets?|sites?|macrotmp)\.", task.args[0]):
        c.blocks.append("skip")
        return
    c.add(f"for row in {c.frame(task.args[0])}.to_dict('records'):")
    c.blocks.append("for")
    c.add("cfg = {**cfg, **row}")


@register("END-IF", "END-MACRO", "ELSE")
def close(c, task):
    if not c.blocks:
        raise ValueError(f"Unmatched {task.kind}")
    if c.blocks[-1] != "skip" and c.lines[-1].rstrip().endswith(":"):
        c.add("pass")
    block = c.blocks.pop()
    if task.kind == "ELSE":
        if block == "skip":
            raise ValueError("Unexpected ELSE in bootstrap")
        c.add("else:")
        c.blocks.append("else")


@register("WRITE-FILE", "WRITE-FILE2")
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


@register("PYTHON", "RUN_PYTHON_SCRIPT", "PYSCRIPT")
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


def stage(c, task):
    context = query_context(task, c.notes)
    c.stages.append((task, context))
    c.imports.add(f"from query import {task.name}")
    args = [c.frame(file) if file else param for param, file in context["params"].items()]
    df = task.name + "_df"
    c.add(f"{df} = {task.name}.run({', '.join(args)})")
    final = task.queries[-1]
    headers = None if final.sqlite or final.options.get("CTROW") else final.options.get("HEADERS")
    c.frames[key(task.output)] = Result(task.output, df, headers, c.depth)
    if PureWindowsPath(task.output).drive:
        c.add(f"{df}.to_csv({c.path(task.output)}, index=False)")
    return df


def build_steps(tasks):
    c = Context()
    assignments = {}
    for task in tasks:
        if isinstance(task, Stage):
            index = len(c.lines)
            assignments[index] = stage(c, task)
        else:
            HANDLERS.get(task.kind, legacy)(c, task)
    if c.depth:
        raise ValueError("Unclosed IF or macro")
    return c, assignments
