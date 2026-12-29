"""Assign unique Python names while retaining descriptive workflow labels."""

import fnmatch
import re
from pathlib import PureWindowsPath

from .model import Action, Stage, identifier, key

RESERVED = set("site cfg work ops pd os query history creds sql_in_list".split())


def name_stages(steps, names):
    used = RESERVED.copy()
    csr_sources = {key(s.source) for s in steps if isinstance(s, Action) and s.kind == "CSR"}
    patterns = [(re.sub(r"<<<.*?>>>", "*", k), v) for k, v in names.items() if "<<<" in k]
    for n, stage in enumerate(steps, 1):
        if not isinstance(stage, Stage):
            continue
        filename = stage.output.lower()
        stem = PureWindowsPath(filename).stem
        label = names.get(filename)
        if label and redundant(label, identifier(stem)):
            label = None
        if not label and filename == "data.csv" and filename in csr_sources:
            label = "LotForCSR"
        if not label:
            label = next(
                (v for pattern, v in patterns if fnmatch.fnmatchcase(filename, pattern)), None
            )
        label = label or stem or stage.queries[-1].options.get("PROMPT-TEXT", f"query_{n}")
        base = identifier(re.sub(r"<<<.*?>>>|\{TS\}", "", label, flags=re.I))
        stage.name = base
        suffix = 1
        while stage.name in used:
            suffix += 1
            stage.name = f"{base}_{suffix}"
        used.add(stage.name)


def redundant(label, stem):
    name = identifier(label)
    return name == stem + "data" or (stem.endswith("_data") and name.endswith(stem[:-5]))
