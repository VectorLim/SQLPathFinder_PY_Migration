"""Resolve each branch independently. No rewrite may move work across an IF or loop."""

from dataclasses import replace

from ..source.spfsql import Task
from .actions import attach, projection, report_for
from .control import Conditional, Loop
from .history import history_update
from .model import Action, Stage, key
from .utilities import deliveries, report

SITE_INPUTS = {"configsets.csv", "configset.csv", "sites.csv", "site.csv", "macrotmp.csv"}


def translate_block(nodes, inherited_rows=None):
    rows = dict(inherited_rows or {})
    reports = []
    result = []
    for node in deliveries(nodes):
        match node:
            case Loop(source, body):
                children = translate_block(body, rows)
                if key(source) in SITE_INPUTS:
                    result.extend(children)
                else:
                    result.append(Loop(source, children))
            case Conditional(test, yes, no):
                check = replace(test, name=rows.get(test.args[0].lower(), ""))
                block = Conditional(
                    check,
                    translate_block(yes, rows),
                    translate_block(no, rows) if no is not None else None,
                )
                result.append(history_update(block) or block)
            case Task(kind="ROWS-IN-FILE", args=[file, variable, *_]):
                rows[variable.lower()] = file
            case Task(kind="QUERY"):
                result.append(projection(Stage(node)))
            case Task(kind=kind):
                if kind == "HTML-DELETE" or "JMP" in kind:
                    continue
                if kind.startswith("HTML-"):
                    node = report(node, reports)
                    if node is None:
                        continue
                previous = result[-1] if result else None
                if isinstance(previous, Action) and attach(previous, node):
                    continue
                result.append(report_for(previous, node) or node)
    return result
