"""Build ordered statements and keep query results in memory between stages."""

import ast
import re
from pathlib import PureWindowsPath

from ..normalizer import Stage, identifier, key, tables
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
    number = len(c.stages) + 1
    module = f"q{number:02}_{task.name}"
    context = query_context(task, c.notes, f"Step {number:02} [{task.name}]")
    c.stages.append((module, task, context))
    c.imports.add(f"from query import {module}")
    args = [c.frame(file) if file else param for param, file in context["params"].items()]
    df = task.name + "_df"
    c.add(f"{df} = {module}.run({', '.join(args)})")
    final = task.queries[-1]
    headers = None if final.sqlite or final.options.get("CTROW") else final.options.get("HEADERS")
    c.frames[key(task.output)] = Result(task.output, df, headers, c.depth)
    if PureWindowsPath(task.output).drive:
        c.add(f"{df}.to_csv({c.path(task.output)}, index=False)")
    return df


@register("EMPTY-RAW", "EMPTY-LOTS")
def empty(c, task):
    frame = c.frame(task.args[0])
    if task.kind == "EMPTY-LOTS":
        c.candidates = frame
        reason = "No new candidate lots"
        message = reason + " after history deduplication"
    else:
        reason = "No raw records"
        message = reason + " returned; finishing early"
    c.add(f"if {frame}.empty:")
    c.add(f"    logger.info({message!r})")
    c.add(f"    return True, {reason!r}, ''")


def _mapped(value):
    if col := re.fullmatch(r"\[([^\]]+)\]", value):
        return f"source[{col[1].lower()!r}]"
    if re.fullmatch(r"'(?:''|[^'])*'", value):
        return text(value[1:-1].replace("''", "'"))
    if value.upper() == "CAST(DATETIME('NOW','LOCALTIME') AS TEXT)||'.000000'":
        return "now.strftime('%Y-%m-%d %H:%M:%S.000000')"
    raise ValueError(f"Unsupported workflow expression: {value}")


@register("CSR")
def csr(c, task):
    if c.csr:
        raise ValueError("Multiple CSR specifications require separate action mappings")
    fields, report = task.fields, task.report
    auto = fields.get("AUTO_CONTAIN", "'N'")
    hold = fields.get("HOLD_LOT", "")
    lot = hold if hold.startswith("[") else fields.get("LOT", "")
    if not re.fullmatch(r"\[[^\]]+\]", lot) or auto not in ("'Y'", "'N'"):
        raise ValueError("CSR requires a lot column and a constant AUTO_CONTAIN switch")
    if auto == "'Y'":
        method = "lot_contain"
        params = [fields.get("CCB_NUMBER", "'<<<dCCB>>>'")]
    elif hold and hold != "'N'":
        method = "lot_hold"
        params = [
            fields.get("HOLDCATEGORY", "'<<<dHCat>>>'"),
            fields.get("HOLD_NOTE", "'<<<dHNote>>>'"),
        ]
    else:
        raise ValueError("No supported CSR action specified")
    if any(not p.startswith("'") for p in params):
        raise ValueError("CSR action parameters must be constants or configuration values")
    lots = c.frame(task.source)
    source = lots
    if report and report.args:
        [file] = report.args
        source = c.frame(file)
    elif c.stages and key(c.stages[-1][1].output) == key(task.source):
        inputs = list(tables(c.stages[-1][1].queries[-1]))
        if len(inputs) == 1:
            source = c.frame(inputs[0][0])
    columns = (
        report.options["COLUMNS"].lower().split(",") if report and report.options["COLUMNS"] else []
    )
    c.csr = dict(
        lot=lot[1:-1],
        method=method,
        params=list(map(_mapped, params)),
        report=report,
        columns=columns,
    )
    c.notes.append(
        f"Verify {method} at the candidate IPM operation and supply "
        f"{', '.join(params)} before enabling AED."
    )
    c.add(f"ops.process_csr(site, {lots}, {source}, recipients, cfg)")


@register("MMS")
def mms(c, task):
    if c.mms:
        raise ValueError("Multiple MMS specifications require separate action mappings")
    c.mms = {name: _mapped(value) for name, value in task.fields.items()}
    c.add(f"ops.process_mms(site, {c.frame(task.source)}, recipients, cfg)")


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
