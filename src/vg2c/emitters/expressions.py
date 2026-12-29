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


def text(value: str) -> str:
    parts = []
    for index, part in enumerate(MACRO.split(value)):
        if index % 2:
            name = part or "TS"
            switch = SWITCHES.get(name.upper(), name)
            parts.append(SPECIAL.get(name.upper(), f"cfg[{switch!r}]"))
        elif part:
            parts.append(repr(part))
    return " + ".join(parts) or "''"
