"""Read the line-oriented SPFSQL interchange format without evaluating its contents."""

import re
from dataclasses import dataclass
from pathlib import PureWindowsPath


@dataclass
class Task:
    options: dict[str, str]
    body: str
    kind: str
    args: list[str]
    name: str = ""

    @property
    def output(self):
        return self.options.get("CSV", "")

    @property
    def sqlite(self):
        return "sqlite" in (self.options.get("ENGINE", "") + self.options.get("OLEDB", "")).lower()


def arguments(command: str) -> list[str]:
    return [
        token.strip('"').replace('""', '"') for token in re.findall(r'"(?:[^"]|"")*"|\S+', command)
    ]


def parse(text: str) -> list[Task]:
    text = text.replace("\r\n", "\n").strip()
    if text.startswith("`<----"):
        text = text[1:].removesuffix("`")
    tasks = []
    for block in re.split(r"(?im)^[ \t]*<---- New Query ---->[ \t]*\r?$", text):
        if not block.strip():
            continue
        match = re.fullmatch(r"\s*<OPTIONS>(.*?)</OPTIONS>(.*)", block, re.I | re.S)
        if not match:
            raise ValueError(f"Expected <OPTIONS> block at query {len(tasks) + 1}")
        opts = {
            k.upper(): v.strip()
            for k, v in re.findall(r"(?m)^\s*/([\w-]+)=(.*)", match[1])
            if k.upper() not in {"UN", "PW"}
        }
        body = match[2].strip("\r\n")
        args = []
        if "UTILITIES" in opts and opts["UTILITIES"]:
            command, *args = arguments(opts["UTILITIES"])
            kind = PureWindowsPath(command).stem.strip("{}").upper()
            if kind in {"ROWS-IN-FILE", "IF-THEN", "START-MACRO"}:
                required = {"ROWS-IN-FILE": 2, "IF-THEN": 3, "START-MACRO": 1}
                if len(args) < required[kind]:
                    raise ValueError(f"Missing {kind} arguments in block {len(tasks) + 1}")
        elif "REPORT" in opts:
            kind = opts["REPORT"].upper()
        elif opts.get("JSL") == "Y":
            kind = "JMP"
        elif opts.get("WRITE-FILE", "N") != "N" or "WRITE-FILE2" in opts:
            kind = "WRITE-FILE"
        elif body.strip():
            if "CTROW" in opts and not (opts.get("CTHEADER") and opts.get("CTVALUE")):
                raise ValueError(f"Incomplete crosstab in block {len(tasks) + 1}")
            kind = "QUERY"
        else:
            continue
        tasks.append(Task(opts, body, kind, args))
    if not tasks:
        raise ValueError("No workflow steps found")
    return tasks
