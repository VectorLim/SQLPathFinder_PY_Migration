"""Decode native exports and text files into a single SPFSQL task stream."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from .native import step_names, transcribe


@dataclass
class Task:
    """Represent a parsed SPFSQL block with its options, body, and command arguments."""

    options: dict[str, str]
    body: str
    kind: str
    args: list[str]
    name: str = ""

    @property
    def output(self) -> str:
        """Return the configured CSV output name, or an empty string when absent."""
        return self.options.get("CSV", "")

    @property
    def node(self) -> str:
        """Extract the unqualified database node name from the NODE option."""
        return self.options.get("NODE", "").split(".")[-1].strip("<>")

    @property
    def mongo(self) -> bool:
        """Check whether the OLEDB provider identifies a Mongo query."""
        return self.options.get("OLEDB", "").upper() == "MONGO"

    @property
    def engine(self) -> str:
        """Label SQLite queries explicitly and otherwise use the database node or Oracle."""
        return "SQLite" if self.sqlite else self.node or "Oracle"

    @property
    def sqlite(self) -> bool:
        """Check whether either engine option identifies a SQLite query."""
        return "sqlite" in (self.options.get("ENGINE", "") + self.options.get("OLEDB", "")).lower()


def arguments(command: str) -> list[str]:
    """Split a legacy utility command and decode doubled quotes in its arguments."""
    return [
        token.strip('"').replace('""', '"') for token in re.findall(r'"(?:[^"]|"")*"|\S+', command)
    ]


def parse(text: str) -> list[Task]:
    """Split an SPFSQL export into ordered, nonempty task blocks."""
    text = text.replace("\r\n", "\n").strip()
    if text.startswith("`<----"):
        text = text[1:-1] if text.endswith("`") else text[1:]
    tasks: list[Task] = []
    for block in re.split(r"(?im)^[ \t]*<---- New Query ---->[ \t]*\r?$", text):
        if not block.strip():
            continue
        match = re.fullmatch(r"\s*<OPTIONS>(.*?)</OPTIONS>(.*)", block, re.I | re.S)
        if not match:
            raise ValueError(f"Expected <OPTIONS> block at query {len(tasks) + 1}")
        task = parse_block(match[1], match[2], len(tasks) + 1)
        if task:
            tasks.append(task)
    if not tasks:
        raise ValueError("No workflow steps found")
    return [task for task in tasks if not excluded(task)]


def excluded(task: Task) -> bool:
    """Discard excluded programs and script assets at the export boundary."""
    if "JMP" in task.kind or task.kind == "JSL":
        return True
    return task.kind in ("WRITE-FILE", "WRITE-FILE2") and (
        task.output.lower().endswith(".jsl")
        or bool(re.search(r"(?i)\bJSL\b", task.options.get("PROMPT-TEXT", "")))
    )


REQUIRED = {
    "ROWS-IN-FILE": 2,
    "IF-THEN": 3,
    "START-MACRO": 1,
    "RUN-LOOP": 3,
    "FOR-LOOP": 4,
    "SMARTAPPEND": 2,
    "SMART-APPEND": 2,
}


def parse_block(options: str, body: str, number: int) -> Task | None:
    """Classify one block, validate required options, and drop credential fields."""
    opts = {
        k.upper(): v.strip()
        for k, v in re.findall(r"(?m)^\s*/([\w-]+)=(.*)", options)
        if k.upper() not in {"UN", "PW"}
    }
    body = body.strip("\r\n")
    args = []
    if opts.get("UTILITIES"):
        command, *args = arguments(opts["UTILITIES"])
        kind = PureWindowsPath(command).stem.strip("{}").upper()
        if len(args) < REQUIRED.get(kind, 0):
            raise ValueError(f"Missing {kind} arguments in block {number}")
    elif "REPORT" in opts:
        kind = opts["REPORT"].upper()
    elif opts.get("JSL", "").upper() == "Y":
        kind = "JSL"
    elif opts.get("WRITE-FILE", "N") != "N" or "WRITE-FILE2" in opts:
        kind = "WRITE-FILE"
    elif body.strip():
        if "CTROW" in opts and not (opts.get("CTHEADER") and opts.get("CTVALUE")):
            raise ValueError(f"Incomplete crosstab in block {number}")
        kind = "QUERY"
    else:
        return None
    return Task(opts, body, kind, args)


def decode(data: bytes) -> str:
    """Decode an export as BOM-marked UTF-16, UTF-8, or Windows-1252."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252")


def load(source: Path) -> tuple[list[Task], dict[str, str]]:
    """Load workflow tasks and, for a native file, recover the original step names."""
    suffix = source.suffix.lower()
    if suffix == ".vg2":
        return parse(decode(transcribe(source))), step_names(decode(source.read_bytes()))
    if suffix == ".txt":
        return parse(decode(source.read_bytes())), {}
    raise ValueError("Choose a .vg2 or exported .txt file")
