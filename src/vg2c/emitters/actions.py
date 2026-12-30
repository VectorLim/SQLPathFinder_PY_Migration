import re

from ..context import WorkflowContext, text
from ..workflow.model import Action
from .translator import Translator


def _mapped(value: str) -> str:
    """Translate a supported projection value into a Python expression."""
    if col := re.fullmatch(r"\[([^\]]+)\]", value):
        return f"source[{col[1].lower()!r}]"
    if re.fullmatch(r"'(?:''|[^'])*'", value):
        return text(value[1:-1].replace("''", "'"))
    if value.upper() == "CAST(DATETIME('NOW','LOCALTIME') AS TEXT)||'.000000'":
        return "now.strftime('%Y-%m-%d %H:%M:%S.000000')"
    raise ValueError(f"Unsupported workflow expression: {value}")


class Csr(Translator[Action]):
    """Translate a normalized CSR action into a generated runtime call."""

    kinds = ("CSR",)

    def emit(self, task: Action, ctx: WorkflowContext) -> None:
        """Validate the lot mapping and emit the configured hold or containment action."""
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
        result = ctx.frames.get(task.source)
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
        # templates/partials/csr.py.j2 provides process_csr.
        ctx.add(f"ops.process_csr(site, {lots}, {source}, cfg)")


class Mms(Translator[Action]):
    """Translate a normalized MMS action into a generated runtime call."""

    kinds = ("MMS",)

    def emit(self, task: Action, ctx: WorkflowContext) -> None:
        """Record the MMS field expressions and emit a call with the source result."""
        if ctx.plan.mms:
            raise ValueError("Multiple MMS specifications require separate action mappings")
        ctx.plan.mms = {name: _mapped(value) for name, value in task.fields.items()}
        # templates/partials/mms.py.j2 provides process_mms.
        ctx.add(f"ops.process_mms(site, {ctx.frame(task.source)}, recipients, cfg)")
