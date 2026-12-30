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
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value)
    name = re.sub("[^A-Za-z0-9]+", "_", value).strip("_").lower() or "workflow"
    return "step_" + name if name[0].isdigit() or keyword.iskeyword(name) else name


def key(path: str) -> str:
    return str(PureWindowsPath(path)).lower()


def share(path: str) -> tuple[str, str]:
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
    for source in task.options.get("TABLE", "").split(","):
        if source.strip():
            file, _, alias = source.strip().rpartition(":")
            if not file or len(file) == 1:
                file, alias = source.strip(), PureWindowsPath(source.strip()).stem
            yield file, alias


@dataclass
class Stage:
    query: Task
    name: str = ""

    @property
    def output(self) -> str:
        return self.query.output


@dataclass
class Action:
    kind: str
    source: str
    fields: dict[str, str]


@dataclass(frozen=True)
class Comparison:
    left: str
    operator: str
    right: str
    row_file: str | None


@dataclass
class Conditional:
    test: Comparison
    body: list[Step]
    otherwise: list[Step] | None = None
    connector: str | None = None
    second: Comparison | None = None

    def children(self) -> Iterator[Step]:
        yield from self.body
        yield from self.otherwise or ()


@dataclass
class Loop:
    source: str
    body: list[Step]

    def children(self) -> Iterator[Step]:
        yield from self.body


Step = Union[Task, Stage, Action, Conditional, Loop]
