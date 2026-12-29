"""Recognize the legacy history transaction replaced by one atomic update."""

from ..source.spfsql import Task
from .model import key


def history_update(block):
    test = block.test
    if block.otherwise is not None or key(test.name) != "histerror.txt":
        return None
    if test.args[1:3] != ["LE", "0"] or any(test.args[3:]):
        return None
    match block.body:
        case [
            Task(kind="SMARTAPPEND", args=[old, _, *_]) as append,
            Task(kind="SPFRENAME", args=[source, target, *_]),
            Task(kind="ROBOCOPY", args=[file, _, dest, *_]),
        ] if (
            key(old) == key(source) == "hist.csv"
            and key(target) == key(file) == "hist.txt"
            and "IREPOP" in dest.upper()
        ):
            return append
    return None
