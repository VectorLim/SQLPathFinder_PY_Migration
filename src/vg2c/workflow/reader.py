"""Read nested blocks in order. Each branch inherits its own row bindings."""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Iterable, Iterator
from pathlib import PureWindowsPath

from ..source import Task
from .model import Action, Comparison, Conditional, Loop, Stage, Step, identifier, key
from .patterns import (
    attach,
    business_tasks,
    collect_report,
    deliveries,
    history_update,
    projection,
    report_for,
)

OPERATORS = {
    "GT": ">",
    "GE": ">=",
    "LT": "<",
    "LE": "<=",
    "EQ": "==",
    "EQS": "==",
    "==": "==",
    "NES": "!=",
    "NE": "!=",
}
SITE_INPUTS = {"configsets.csv", "configset.csv", "sites.csv", "site.csv", "macrotmp.csv"}


def parse_test(args: list[str], rows: dict[str, str]) -> Comparison:
    left, operator, right = args
    op = OPERATORS.get(operator.upper())
    if not op:
        raise ValueError(f"Unsupported IF comparison {operator}")
    return Comparison(left, op, right, rows.get(left.lower()))


def normalize(tasks: list[Task], names: dict[str, str]) -> list[Step]:
    stream = iter(deliveries(list(business_tasks(tasks))))

    def read_block(inherited: dict[str, str], *expected: str) -> tuple[list[Step], str | None]:
        rows = inherited.copy()
        reports: list[tuple[str, str]] = []
        steps: list[Step] = []
        for task in stream:
            kind = task.kind
            if kind in ("ELSE", "END-IF", "END-MACRO"):
                if kind not in expected:
                    raise ValueError(f"Unmatched {kind}")
                return steps, kind
            if kind == "IF-THEN":
                args = task.args
                first = parse_test(args[:3], rows)
                connector = second = None
                if len(args) > 3 and args[3].upper() in ("AND", "OR"):
                    if len(args) < 7:
                        raise ValueError("Missing second IF comparison")
                    connector = args[3].lower()
                    second = parse_test(args[4:7], rows)
                body, end = read_block(rows, "ELSE", "END-IF")
                otherwise = read_block(rows, "END-IF")[0] if end == "ELSE" else None
                block = Conditional(first, body, otherwise, connector, second)
                steps.append(history_update(block) or block)
            elif kind == "START-MACRO":
                source = task.args[0]
                body, _ = read_block(rows, "END-MACRO")
                # SOIMS invokes the workflow once per site.
                steps.extend(body if key(source) in SITE_INPUTS else [Loop(source, body)])
            elif kind == "ROWS-IN-FILE":
                rows[task.args[1].lower()] = task.args[0]
            elif kind == "QUERY":
                steps.append(projection(Stage(task)))
            elif kind != "HTML-DELETE" and "JMP" not in kind:
                if kind.startswith("HTML-"):
                    report = collect_report(task, reports)
                    if report is None:
                        continue
                    task = report
                previous = steps[-1] if steps else None
                if isinstance(previous, Action) and attach(previous, task):
                    continue
                steps.append(report_for(previous, task) or task)
        if expected:
            raise ValueError(f"Missing {expected[-1]}")
        return steps, None

    steps, _ = read_block({})
    name_stages(list(walk(steps)), names)
    return steps


def walk(steps: Iterable[Step]) -> Iterator[Step]:
    for step in steps:
        yield step
        if isinstance(step, (Conditional, Loop)):
            yield from walk(step.children())


RESERVED = set("site cfg work ops pd os query history creds sql_in_list".split())


def name_stages(steps: list[Step], names: dict[str, str]) -> None:
    used = RESERVED.copy()
    csr_sources = {key(s.source) for s in steps if isinstance(s, Action) and s.kind == "CSR"}
    patterns = [(re.sub(r"<<<.*?>>>", "*", k), v) for k, v in names.items() if "<<<" in k]
    for n, stage in enumerate(steps, 1):
        if not isinstance(stage, Stage):
            continue
        filename = stage.output.lower()
        stem = PureWindowsPath(filename).stem
        label = names.get(filename)
        if not label and filename.endswith(".tab") and re.search(r"_(a\d+|sql)_\d+$", stem):
            node = stage.query.node
            if node and not stage.query.sqlite:
                label = f"{node}_data"
            else:
                label = f"intermediate_{n}"
        if not label and filename == "data.csv" and filename in csr_sources:
            label = "LotForCSR"
        if not label:
            label = next(
                (v for pattern, v in patterns if fnmatch.fnmatchcase(filename, pattern)), None
            )
        label = label or stem or stage.query.options.get("PROMPT-TEXT", f"query_{n}")
        base = identifier(re.sub(r"<<<.*?>>>|\{TS\}", "", label, flags=re.I))
        if base.startswith("query_"):
            base = identifier(base[len("query_") :])
        stage.name = base
        suffix = 1
        while stage.name in used:
            suffix += 1
            stage.name = f"{base}_{suffix}"
        used.add(stage.name)
