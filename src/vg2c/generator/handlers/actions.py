import re

from ...workflow.model import key, tables
from ..expressions import text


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
    elif c.stages and key(c.stages[-1].stage.output) == key(task.source):
        inputs = list(tables(c.stages[-1].stage.queries[-1]))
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


def mms(c, task):
    if c.mms:
        raise ValueError("Multiple MMS specifications require separate action mappings")
    c.mms = {name: _mapped(value) for name, value in task.fields.items()}
    c.add(f"ops.process_mms(site, {c.frame(task.source)}, recipients, cfg)")
