import re

from ..expressions import condition


def branch(c, task):
    args = task.args
    test = condition(c, task, *args[:3])
    if len(args) >= 7 and args[3].upper() in ("AND", "OR"):
        test += f" {args[3].lower()} " + condition(c, task, *args[4:7])
    c.add(f"if {test}:")
    c.blocks.append("if")


def loop(c, task):
    if task.kind == "ALWAYS" or re.search(r"(?i)(configsets?|sites?|macrotmp)\.", task.args[0]):
        c.blocks.append("skip")
        return
    c.add(f"for row in {c.frame(task.args[0])}.to_dict('records'):")
    c.blocks.append("for")
    c.add("cfg = {**cfg, **row}")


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
