"""Assign unique Python names while retaining descriptive workflow labels."""

import fnmatch
import re
from pathlib import PureWindowsPath

from ..emitters.control import Step
from .model import Action, Stage, identifier, key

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
            base = identifier(base.removeprefix("query_"))
        stage.name = base
        suffix = 1
        while stage.name in used:
            suffix += 1
            stage.name = f"{base}_{suffix}"
        used.add(stage.name)
