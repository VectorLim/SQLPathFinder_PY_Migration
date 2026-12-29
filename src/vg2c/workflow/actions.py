import re
from dataclasses import replace

from .control import Conditional
from .model import Action, key, share, tables


def _fields(query):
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


def projection(stage):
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


def attach(action, task):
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


def report_for(previous, task):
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
