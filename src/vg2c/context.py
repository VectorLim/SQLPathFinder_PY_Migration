"""State shared by emitters during one translation."""

from __future__ import annotations

import fnmatch
import inspect
import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import PureWindowsPath
from typing import TYPE_CHECKING, Mapping

from .plan import Operation, ProjectPlan
from .workflow.model import SWITCHES, identifier, key, share

if TYPE_CHECKING:
    from .emitters.translator import Registry
    from .workflow.model import Step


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


@dataclass
class Result:
    file: str
    variable: str
    headers: str | None
    scope: tuple[int, ...]
    source: str | None = None
    written_in: tuple[int, ...] | None = None


def in_scope(scope: tuple[int, ...], origin: tuple[int, ...]) -> bool:
    """A value is guaranteed in its original branch and its descendants."""
    return scope[: len(origin)] == origin


class FrameStore(Mapping[str, Result]):
    """Track the current result for each Windows filename across nested branches."""

    def __init__(self) -> None:
        self._results: dict[str, Result] = {}
        self.pivots: dict[str, str] = {}

    def __getitem__(self, file: str) -> Result:
        return self._results[key(file)]

    def __iter__(self) -> Iterator[str]:
        return iter(self._results)

    def __len__(self) -> int:
        return len(self._results)

    def register(
        self,
        file: str,
        variable: str,
        headers: str | None,
        scope: tuple[int, ...],
        source: str | None,
    ) -> str:
        # Both branches writing the same output must use the same Python name.
        name = key(file)
        if previous := self._results.get(name):
            variable = previous.variable
        self._results[name] = Result(file, variable, headers, scope, source)
        return variable

    def resolve(self, file: str, scope: tuple[int, ...], plan: ProjectPlan) -> str | None:
        result = self._results.get(key(file))
        if result is None:
            return None
        if not in_scope(scope, result.scope):
            # The producing branch may have been skipped. Initialize at the root.
            plan.imports.add("import pandas as pd")
            if result.variable not in plan.defaults:
                plan.defaults.append(result.variable)
            result.scope = ()
        return result.variable

    def matching(self, pattern: str) -> list[Result]:
        pattern = key(pattern)
        return [r for name, r in self._results.items() if fnmatch.fnmatchcase(name, pattern)]


class WorkflowContext:
    def __init__(self, registry: Registry) -> None:
        self.registry = registry
        self.plan = ProjectPlan()
        self.lines: list[str] = []
        self.assignments: dict[int, str] = {}
        self.scope: tuple[int, ...] = ()
        self.frames = FrameStore()
        self.scripts: dict[str, str] = {}
        self.candidate_file: str | None = None

    def emit_all(self, steps: Iterable[Step]) -> None:
        for step in steps:
            self.registry.emit(step, self)

    @contextmanager
    def block(self, header: str) -> Iterator[None]:
        self.add(header)
        parent = self.scope
        start = len(self.lines)
        self.scope = (*parent, start)
        try:
            yield
            if len(self.lines) == start:
                self.add("pass")
        finally:
            self.scope = parent

    def add(self, statement: str) -> None:
        self.lines.append("    " * len(self.scope) + statement)

    def call(self, fn: Operation, *args: str, **kwargs: bool) -> str:
        """Register one declaration and check each call against its real signature."""
        inspect.signature(fn).bind(*args, **kwargs)
        name = fn.__name__
        if self.plan.operations.setdefault(name, fn) is not fn:
            raise ValueError(f"Conflicting runtime functions named {name}")
        arguments = [*args, *(f"{key}={value}" for key, value in kwargs.items())]
        return f"ops.{name}({', '.join(arguments)})"

    def path(self, raw: str) -> str:
        var, suffix = share(raw)
        if var:
            base = "site_dir" if var == "site_dir" else f"Path(ops.load_site_var({var!r})[site])"
        elif suffix.startswith("//") or re.match("^[A-Za-z]:", suffix):
            drive = PureWindowsPath(raw).drive
            env = "MOUNT_" + identifier(drive).upper()
            self.plan.notes.append(f"Map the Windows location to a Linux directory with {env}.")
            base, suffix = f"Path(os.environ[{env!r}])", suffix[len(drive) :].lstrip("/")
        else:
            base = "work"
        if ".." in PureWindowsPath(suffix).parts or suffix.startswith("/"):
            raise ValueError(f"Expected a relative workflow path: {suffix}")
        suffix = (suffix[2:] if suffix.startswith("./") else suffix).rstrip("/")
        if suffix in (".", ""):
            return base
        part = text(suffix)
        if " + " in part:
            part = f"({part})"
        return f"{base} / {part}"

    def frame(self, file: str) -> str:
        """Use an available query result, or read an external input at runtime."""
        if key(file) in ("hist.csv", "hist.txt"):
            self.plan.history = True
            return "history_df"
        if variable := self.frames.resolve(file, self.scope, self.plan):
            return variable
        self.plan.imports.add("import pandas as pd")
        sep = "\t" if file.lower().endswith(".tab") else ","
        return f"pd.read_csv({self.path(file)}, sep={sep!r}, dtype=str, keep_default_na=False)"

    def materialize(self, pattern: str) -> None:
        for result in self.frames.matching(pattern):
            if result.written_in is not None and in_scope(self.scope, result.written_in):
                continue
            frame = self.frame(result.file)
            if result.headers:
                frame += f".set_axis({result.headers!r}.split(','), axis=1)"
            self.add(f"{frame}.to_csv({self.path(result.file)}, index=False)")
            result.written_in = self.scope
