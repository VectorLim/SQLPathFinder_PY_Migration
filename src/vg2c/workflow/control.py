"""Pair control markers before translating any workflow statements."""

from dataclasses import dataclass

from ..source.spfsql import Task
from .model import Action, Stage


@dataclass
class Conditional:
    test: Task
    body: list["Step"]
    otherwise: list["Step"] | None = None


@dataclass
class Loop:
    source: str
    body: list["Step"]


Step = Task | Stage | Action | Conditional | Loop


def blocks(steps):
    stream = iter(steps)

    def read(*expected):
        body = []
        for step in stream:
            match step:
                case Task(kind="IF-THEN"):
                    yes, end = read("ELSE", "END-IF")
                    no = read("END-IF")[0] if end == "ELSE" else None
                    body.append(Conditional(step, yes, no))
                case Task(kind="START-MACRO"):
                    children, _ = read("END-MACRO")
                    body.append(Loop(step.args[0], children))
                case Task(kind="END-IF" | "ELSE" | "END-MACRO" as marker):
                    if marker not in expected:
                        raise ValueError(f"Unmatched {marker}")
                    return body, marker
                case _:
                    body.append(step)
        if expected:
            raise ValueError(f"Missing {expected[-1]}")
        return body, None

    return read()[0]


def walk(steps):
    for step in steps:
        yield step
        if isinstance(step, (Conditional, Loop)):
            yield from walk(step.body)
        if isinstance(step, Conditional) and step.otherwise:
            yield from walk(step.otherwise)
