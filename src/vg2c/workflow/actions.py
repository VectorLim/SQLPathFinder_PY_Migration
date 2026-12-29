import re

from ..source.spfsql import Task
from .model import Action, Stage, key, share, tables


def _fields(query):
    """Only translate simple utility mappings. Never discard a row filter."""
    match = re.fullmatch(
        r"SELECT\s+(?:DISTINCT\s+)?(.*?)\s+FROM\s+\[?\w+\]?(?:\s+WHERE\s+1\s*=\s*1)?\s*;?",
        query.body.strip(),
        re.I | re.S,
    )
    if not match:
        raise ValueError(f"Unsupported workflow projection or filter: {query.output}")
    fields = {}
    for part in re.split(r"(?i)(?<=\])\s*,\s*", match[1]):
        item = re.fullmatch(r"(.+?)\s+AS\s+\[(\w+)\]", part.strip(), re.I)
        if not item:
            raise ValueError(f"Unsupported mapping for {query.output}: {part}")
        fields[item[2].upper()] = item[1]
    return fields


def actions(steps):
    i = 0
    while i < len(steps):
        guarded = isinstance(steps[i], Task) and steps[i].kind == "IF-THEN"
        start = i + int(guarded)
        stage = steps[start] if start < len(steps) else None
        if isinstance(stage, Stage):
            query = stage.query
            dest = query.output.lower()
            csr = dest.startswith("result_") and re.search(
                r"\[(HOLD_LOT|AUTO_CONTAIN)\]", query.body, re.I
            )
            mms = dest == "spfmmstmp.csv"
            switch = "DCSR" if csr else "DMWF"
            if guarded and not (
                [v.upper() for v in steps[i].args[:3]] == [f"VAR(<<<{switch}>>>)", "EQS", "Y"]
                and not any(steps[i].args[3:])
            ):
                guarded = False
                stage = None
            if stage and (csr or mms):
                [(source, _)] = tables(query)
                fields = _fields(query)
                i = start + 1
                if i < len(steps) and isinstance(move := steps[i], Task):
                    if (
                        csr
                        and move.kind == "ROBOCOPY"
                        and move.args[0].lower().startswith("result_")
                        and share(move.args[2])[0] == "CSRPATH"
                    ):
                        i += 1
                    elif mms and move.kind == "DELIVER" and key(move.args[0]) == dest:
                        fields = {
                            name: fields.get(name.upper(), "''") for name in move.body.split(",")
                        }
                        i += 1
                if guarded:
                    if not (
                        i < len(steps) and isinstance(steps[i], Task) and steps[i].kind == "END-IF"
                    ):
                        raise ValueError(f"Unexpected operations in {switch} block")
                    i += 1
                report = None
                if (
                    csr
                    and i < len(steps)
                    and isinstance(r := steps[i], Task)
                    and r.kind == "HTML-REPORT"
                    and r.output.upper().startswith("EMAIL:")
                ):
                    report = r
                    i += 1
                yield Action("CSR" if csr else "MMS", source, fields, report)
                continue
        yield steps[i]
        i += 1


def early_exits(steps):
    """Only flatten terminal raw/screen/candidate guards with the same dependencies."""

    def guard(test, stage):
        return (
            key(test.name) == key(stage.output)
            and test.args[1:3] == ["GT", "0"]
            and not any(test.args[3:])
        )

    match steps:
        case [
            Task(kind="START-MACRO", args=[config, *_]),
            *extracts,
            Stage() as raw,
            Task(kind="IF-THEN") as check,
            Stage() as screen,
            Stage() as lots,
            Task(kind="END-IF"),
            Task(kind="IF-THEN") as signal,
            Action(kind="CSR") as csr,
            Task(kind="ALWAYS"),
            Task(kind="SMARTAPPEND") as append,
            Task(kind="SPFRENAME", args=[old, new, *_]),
            Task(kind="ROBOCOPY", args=[file, _, dest, *_]),
            Task(kind="END-IF"),
            Task(kind="END-IF"),
            Task(kind="IF-THEN") as again,
            Action(kind="MMS") as mms,
            Task(kind="END-IF"),
            Task(kind="END-MACRO"),
        ] if (
            key(config) == "configsets.csv"
            and all(isinstance(s, Stage) for s in extracts)
            and guard(check, raw)
            and guard(signal, lots)
            and guard(again, lots)
            and key(csr.source) == key(lots.output)
            and key(mms.source) == key(screen.output)
            and list(map(key, append.args[:2])) == ["hist.csv", key(lots.output)]
            and key(old) == "hist.csv"
            and key(new) == key(file) == "hist.txt"
            and "IREPOP" in dest
        ):
            return [
                *extracts,
                raw,
                Task({}, "", "EMPTY-RAW", [raw.output]),
                screen,
                lots,
                Task({}, "", "EMPTY-LOTS", [lots.output]),
                csr,
                append,
                mms,
            ]
    return steps
