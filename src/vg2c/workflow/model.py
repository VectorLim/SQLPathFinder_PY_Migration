"""Workflow data and names shared by the reader and translators."""

from __future__ import annotations

import keyword
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import PureWindowsPath
from typing import Union

from ..source import Task

SWITCHES = {"DCSR": "dCSR", "DMWF": "dMWF", "DATTB": "dATTB"}
SHARES = {
    "sh_shares/icatch/csr": "CSRPATH",
    "mms/signaltracer/icmpcs": "MIPPATH",
    "toollog/logs": "TOOLLOG",
}


def identifier(value: str) -> str:
    """Turn a workflow name into a lowercase Python identifier."""
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value)
    name = re.sub("[^A-Za-z0-9]+", "_", value).strip("_").lower() or "workflow"
    return "step_" + name if name[0].isdigit() or keyword.iskeyword(name) else name


def key(path: str) -> str:
    """Normalize a Windows path for case-insensitive matching."""
    return str(PureWindowsPath(path)).lower()


def share(path: str) -> tuple[str, str]:
    """Split a recognized share or site path into a base variable and relative suffix."""
    path = path.replace("\\", "/")
    for marker, variable in SHARES.items():
        match = re.search(rf"(?:/{marker}|<<<{variable}>>>)(?:/|$)", path, re.I)
        if match:
            return variable, path[match.end() :]
    match = re.search(
        r"(?:/ICM_PCS|<<<IREPOP>>>)/[^/]+/(?:[A-Z]{2}|<<<CL_SITE>>>)(?:/|$)", path, re.I
    )
    if match:
        return "site_dir", path[match.end() :]
    return "", path


def tables(task: Task) -> Iterator[tuple[str, str]]:
    """Yield the source filename and alias for each entry in the TABLE option."""
    for source in task.options.get("TABLE", "").split(","):
        if source.strip():
            file, _, alias = source.strip().rpartition(":")
            if not file or len(file) == 1:
                file, alias = source.strip(), PureWindowsPath(source.strip()).stem
            yield file, alias


@dataclass
class Stage:
    """Pair a query task with its generated stage name."""

    query: Task
    name: str = ""
    export: bool = False

    @property
    def output(self) -> str:
        """Return the output filename of the wrapped query."""
        return self.query.output


@dataclass
class Action:
    """Represent a normalized business action with its source and field mappings."""

    kind: str
    source: str
    fields: dict[str, str]


@dataclass(frozen=True)
class Comparison:
    """Represent a parsed comparison with an optional row-count input."""

    left: str
    operator: str
    right: str
    row_file: str | None
    numeric: bool = False


@dataclass
class Conditional:
    """Store one or two comparisons and the steps for each branch."""

    test: Comparison
    body: list[Step]
    otherwise: list[Step] | None = None
    connector: str | None = None
    second: Comparison | None = None

    def children(self) -> Iterator[Step]:
        """Yield the if steps followed by any else steps."""
        yield from self.body
        yield from self.otherwise or ()


@dataclass
class Loop:
    """Store a macro loop's input file and body steps."""

    source: str
    body: list[Step]

    def children(self) -> Iterator[Step]:
        """Yield the steps inside the loop body."""
        yield from self.body


@dataclass
class Batch(Loop):
    """Bind a chunk of the source to the loop input and optionally collect its output."""

    target: str
    size: int
    append: Task | None = None
    intermediate: bool = False
    continue_on_error: bool = False


@dataclass
class ForLoop:
    """Describe a numeric loop, its substitution suffix and its nested steps."""

    start: int
    end: int
    step: float
    suffix: str
    body: list[Step]
    legacy: bool = False

    def children(self) -> Iterator[Step]:
        """Visit the numeric loop body in source order."""
        yield from self.body


Step = Union[Task, Stage, Action, Conditional, Loop, ForLoop]
