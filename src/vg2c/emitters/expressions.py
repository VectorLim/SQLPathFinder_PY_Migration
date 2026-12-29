"""Resolve workflow values to Python expressions within one conversion."""

import re

from ..workflow.model import SWITCHES

MACRO = re.compile(r"<<<([^>]+)>>>|<TS>|\{TS\}", re.I)
SPECIAL = {
    "CL_SITE": "site",
    "%USERNAME%": "os.environ['username'].split(chr(92))[-1]",
    "TS": "datetime.now(pylog.site_tz).strftime('%Y%m%d%H%M%S')",
    "DEMAIL": "';'.join(recipients)",
}


def text(value):
    parts = []
    for index, part in enumerate(MACRO.split(value)):
        if index % 2:
            name = part or "TS"
            switch = SWITCHES.get(name.upper(), name)
            parts.append(SPECIAL.get(name.upper(), f"cfg[{switch!r}]"))
        elif part:
            parts.append(repr(part))
    return " + ".join(parts) or "''"


COMPARISONS = dict(GT=">", GE=">=", LT="<", LE="<=", EQ="==", EQS="==", NES="!=", NE="!=")


def condition(ctx, task, left, op, right):
    if op != "==":
        if op.upper() not in COMPARISONS:
            raise ValueError(f"Unsupported IF comparison {op}")
        op = COMPARISONS[op.upper()]
    if task.name and left == task.args[0]:
        df = ctx.frame(task.name)
        return f"not {df}.empty" if (op, right) == (">", "0") else f"len({df}) {op} {int(right)}"
    name = left.removeprefix("VAR(").removesuffix(")")
    expr = text(name if "<<<" in name else f"<<<{name}>>>")
    return f"{expr} {op} {text(right)}"
