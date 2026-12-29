"""State shared by emitters during one translation."""

import fnmatch
import re
from dataclasses import dataclass
from pathlib import PureWindowsPath

from ..workflow.model import identifier, key, share
from .expressions import text


@dataclass
class Result:
    file: str
    variable: str
    headers: str | None
    depth: int
    written: bool = False


class WorkflowContext:
    def __init__(self):
        self.lines = []
        self.stages = []
        self.pivots = {}
        self.blocks = []
        self.imports = set()
        self.operations = {}
        self.frames: dict[str, Result] = {}
        self.defaults = []
        self.notes = []
        self.stubs = {}
        self.scripts = {}
        self.assets = {}
        self.history = False
        self.candidates = None
        self.csr = None
        self.mms = None

    @property
    def depth(self):
        return sum(block != "skip" for block in self.blocks)

    def add(self, statement):
        self.lines.append("    " * self.depth + statement)

    def call(self, fn, *args):
        self.operations[fn.__name__] = fn
        return f"ops.{fn.__name__}({', '.join(args)})"

    def path(self, raw):
        var, suffix = share(raw)
        if var:
            base = "site_dir" if var == "site_dir" else f"Path(ops.load_site_var({var!r})[site])"
        elif suffix.startswith("//") or re.match("^[A-Za-z]:", suffix):
            drive = PureWindowsPath(raw).drive
            env = "MOUNT_" + identifier(drive).upper()
            self.notes.append(f"Map the Windows location to a Linux directory with {env}.")
            base, suffix = f"Path(os.environ[{env!r}])", suffix[len(drive) :].lstrip("/")
        else:
            base = "work"
        if ".." in PureWindowsPath(suffix).parts or suffix.startswith("/"):
            raise ValueError(f"Expected a relative workflow path: {suffix}")
        suffix = suffix.removeprefix("./").rstrip("/")
        return base if suffix in (".", "") else f"({base} / ({text(suffix)}))"

    def frame(self, file):
        if key(file) in ("hist.csv", "hist.txt"):
            self.history = True
            return "history_df"
        if result := self.frames.get(key(file)):
            if self.depth < result.depth:
                self.imports.add("import pandas as pd")
                self.defaults.append(result.variable)
                result.depth = 0
            return result.variable
        self.imports.add("import pandas as pd")
        sep = "\t" if file.lower().endswith(".tab") else ","
        return f"pd.read_csv({self.path(file)}, sep={sep!r}, dtype=str, keep_default_na=False)"

    def matching(self, pattern):
        return [r for name, r in self.frames.items() if fnmatch.fnmatchcase(name, key(pattern))]

    def materialize(self, pattern):
        for result in self.matching(pattern):
            if result.written:
                continue
            frame = self.frame(result.file)
            if result.headers:
                frame += f".set_axis({result.headers!r}.split(','), axis=1)"
            self.add(f"{frame}.to_csv({self.path(result.file)}, index=False)")
            result.written = True
