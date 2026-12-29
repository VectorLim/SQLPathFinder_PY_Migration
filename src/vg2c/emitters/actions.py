import re
from dataclasses import replace

from ..source.spfsql import Task
from ..workflow.model import Action, Stage, key, share, tables
from .base import Translator
from .context import WorkflowContext
from .control import Conditional, Step
from .expressions import text


def _fields(query: Task) -> dict[str, str]:
    """Only translate simple utility mappings. Never discard a row filter."""
    match = re.fullmatch(
        r"SELECT\s+(?:DISTINCT\s+)?(.*?)\s+FROM\s+\[?\w+\]?(?:\s+WHERE\s+1\s*=\s*1)?\s*;?",
        query.body.strip(),
        re.I | re.S,
    )
    if not match:
        raise ValueError(f"Unsupported workflow projection or filter: {query.output}")
    fields = {}
    for part in re.split(r"(?i)(?<=\])\s*,\s*", match[1]):
        item = re.fullmatch(r"(.+?)\s+AS\s+\[(\w+)\]", part.strip(), re.I)
        if not item:
            raise ValueError(f"Unsupported mapping for {query.output}: {part}")
        fields[item[2].upper()] = item[1]
    return fields


def projection(stage: Stage) -> Stage | Action:
    query = stage.query
    dest = query.output.lower()
    if dest == "spfmmstmp.csv":
        kind = "MMS"
    elif dest.startswith("result_") and re.search(r"\[(HOLD_LOT|AUTO_CONTAIN)\]", query.body, re.I):
        kind = "CSR"
    else:
        return stage
    [(source, _)] = tables(query)
    return Action(kind, source, _fields(query))


def attach(action: Action, task: Task) -> bool:
    """Bind a matching file delivery to its action."""
    if action.kind == "MMS":
        if task.kind != "DELIVER" or key(task.args[0]) != "spfmmstmp.csv":
            return False
        action.fields = {
            name: action.fields.get(name.upper(), "''") for name in task.body.split(",")
        }
        return True
    return (
        task.kind == "ROBOCOPY"
        and task.args[0].lower().startswith("result_")
        and share(task.args[2])[0] == "CSRPATH"
    )


def report_for(previous: Step | None, task: Task) -> Task | None:
    """Keep the email at its own source position, outside the AED switch."""
    if (
        task.kind != "HTML-REPORT"
        or not task.output.upper().startswith("EMAIL:")
        or len(task.args) != 1
    ):
        return None
    if isinstance(previous, Conditional) and len(previous.body) == 1 and previous.otherwise is None:
        previous = previous.body[0]
    if isinstance(previous, Action) and previous.kind == "CSR":
        return replace(task, kind="CSR-REPORT")
    return None


def _mapped(value: str) -> str:
    if col := re.fullmatch(r"\[([^\]]+)\]", value):
        return f"source[{col[1].lower()!r}]"
    if re.fullmatch(r"'(?:''|[^'])*'", value):
        return text(value[1:-1].replace("''", "'"))
    if value.upper() == "CAST(DATETIME('NOW','LOCALTIME') AS TEXT)||'.000000'":
        return "now.strftime('%Y-%m-%d %H:%M:%S.000000')"
    raise ValueError(f"Unsupported workflow expression: {value}")


class Csr(Translator[Action]):
    kinds = ("CSR",)

    def emit(self, task: Action, ctx: WorkflowContext) -> None:
        if ctx.plan.csr:
            raise ValueError("Multiple CSR specifications require separate action mappings")
        fields = task.fields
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
        lots = ctx.frame(task.source)
        ctx.candidate_file = task.source
        result = ctx.frames.get(key(task.source))
        source = ctx.frame(result.source) if result and result.source else lots
        ctx.plan.csr = dict(
            lot=lot[1:-1],
            method=method,
            params=list(map(_mapped, params)),
        )
        ctx.plan.notes.append(
            f"Verify {method} at the candidate IPM operation and supply "
            f"{', '.join(params)} before enabling AED."
        )
        ctx.add(f"ops.process_csr(site, {lots}, {source}, cfg)")


class Mms(Translator[Action]):
    kinds = ("MMS",)

    def emit(self, task: Action, ctx: WorkflowContext) -> None:
        if ctx.plan.mms:
            raise ValueError("Multiple MMS specifications require separate action mappings")
        ctx.plan.mms = {name: _mapped(value) for name, value in task.fields.items()}
        ctx.add(f"ops.process_mms(site, {ctx.frame(task.source)}, recipients, cfg)")


class CsrReport(Translator[Task]):
    kinds = ("CSR-REPORT",)

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        [file] = task.args
        columns = task.options.get("COLUMNS", "")
        ctx.plan.report = dict(
            title=task.name, intro=task.body, columns=columns.lower().split(",") if columns else []
        )
        ctx.add(f"ops.send_csr_report({ctx.frame(file)}, recipients, cfg)")
