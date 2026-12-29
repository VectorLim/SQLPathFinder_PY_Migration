"""State shared by emitters during one translation."""

import fnmatch
import inspect
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import PureWindowsPath

from ..plan import ProjectPlan
from ..workflow.model import identifier, key, share
from .expressions import text


@dataclass
class Result:
    file: str
    variable: str
    headers: str | None
    scope: tuple[int, ...]
    source: str | None = None
    written_in: tuple[int, ...] | None = None


class WorkflowContext:
    def __init__(self, registry):
        self.registry = registry
        self.plan = ProjectPlan()
        self.lines = []
        self.assignments = {}
        self.scope = ()
        self.frames: dict[str, Result] = {}
        self.pivots = {}
        self.scripts = {}
        self.candidate_file = None

    def emit_all(self, steps):
        for step in steps:
            self.registry.emit(step, self)

    @contextmanager
    def block(self, header):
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

    def add(self, statement):
        self.lines.append("    " * len(self.scope) + statement)

    def call(self, fn, *args, **kwargs):
        """Register one declaration and check each call against its real signature."""
        inspect.signature(fn).bind(*args, **kwargs)
        name = fn.__name__
        if self.plan.operations.setdefault(name, fn) is not fn:
            raise ValueError(f"Conflicting runtime functions named {name}")
        arguments = [*args, *(f"{key}={value}" for key, value in kwargs.items())]
        return f"ops.{name}({', '.join(arguments)})"

    def path(self, raw):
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
        suffix = suffix.removeprefix("./").rstrip("/")
        if suffix in (".", ""):
            return base
        part = text(suffix)
        if " + " in part:
            part = f"({part})"
        return f"{base} / {part}"

    def in_scope(self, origin):
        """A value is guaranteed only within the same branch or its descendants."""
        return self.scope[: len(origin)] == origin

    def frame(self, file):
        if key(file) in ("hist.csv", "hist.txt"):
            self.plan.history = True
            return "history_df"
        if result := self.frames.get(key(file)):
            if not self.in_scope(result.scope):
                self.plan.imports.add("import pandas as pd")
                if result.variable not in self.plan.defaults:
                    self.plan.defaults.append(result.variable)
                result.scope = ()
            return result.variable
        self.plan.imports.add("import pandas as pd")
        sep = "\t" if file.lower().endswith(".tab") else ","
        return f"pd.read_csv({self.path(file)}, sep={sep!r}, dtype=str, keep_default_na=False)"

    def matching(self, pattern):
        return [r for name, r in self.frames.items() if fnmatch.fnmatchcase(name, key(pattern))]

    def materialize(self, pattern):
        for result in self.matching(pattern):
            if result.written_in is not None and self.in_scope(result.written_in):
                continue
            frame = self.frame(result.file)
            if result.headers:
                frame += f".set_axis({result.headers!r}.split(','), axis=1)"
            self.add(f"{frame}.to_csv({self.path(result.file)}, index=False)")
            result.written_in = self.scope
