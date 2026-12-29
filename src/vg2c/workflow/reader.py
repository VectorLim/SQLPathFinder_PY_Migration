"""Read nested blocks in order. Each branch inherits its own row bindings."""

from collections.abc import Iterable, Iterator

from ..emitters.actions import attach, projection, report_for
from ..emitters.control import Block, Conditional, Loop, Step
from ..emitters.files import Append, Deliver
from ..emitters.reports import Report
from ..source.spfsql import Task
from .bootstrap import business_tasks
from .model import Action, Stage
from .naming import name_stages


def normalize(tasks: list[Task], names: dict[str, str]) -> list[Step]:
    stream = iter(Deliver.deliveries(list(business_tasks(tasks))))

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
                block = Conditional.read(task, rows, read_block)
                steps.append(Append.history_update(block) or block)
            elif kind == "START-MACRO":
                steps.extend(Loop.read(task, rows, read_block))
            elif kind == "ROWS-IN-FILE":
                rows[task.args[1].lower()] = task.args[0]
            elif kind == "QUERY":
                steps.append(projection(Stage(task)))
            elif kind != "HTML-DELETE" and "JMP" not in kind:
                if kind.startswith("HTML-"):
                    report = Report.report(task, reports)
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
        if isinstance(step, Block):
            yield from walk(step.children())
