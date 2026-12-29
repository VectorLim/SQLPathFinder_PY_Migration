"""Recognize workflow idioms before rendering the business steps."""

import fnmatch
import keyword
import re
from dataclasses import dataclass
from pathlib import PureWindowsPath

from .parser import Task

CSV_LIST = re.compile(
    r'SQL_Get_CSV_List\(\s*"([^"]+)"\s*,\s*"?([^",]+?)"?\s*,\s*"([^"]+)"\s*\)', re.I
)
CROSS = re.compile(r"CrossTab->\[\[(\w+),\d+;:[YN]\]\]", re.I)
SHARES = {
    "sh_shares/icatch/csr": "CSRPATH",
    "mms/signaltracer/icmpcs": "MIPPATH",
    "toollog/logs": "TOOLLOG",
}


def identifier(value):
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value)
    name = re.sub("[^A-Za-z0-9]+", "_", value).strip("_").lower() or "workflow"
    return "step_" + name if name[0].isdigit() or keyword.iskeyword(name) else name


def key(path):
    return str(PureWindowsPath(path)).lower()


def share(path):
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


def tables(task):
    for source in task.options.get("TABLE", "").split(","):
        if source.strip():
            file, _, alias = source.strip().rpartition(":")
            if not file or len(file) == 1:
                file, alias = source.strip(), PureWindowsPath(source.strip()).stem
            yield file, alias


@dataclass
class Stage:
    queries: list[Task]
    name: str

    @property
    def output(self):
        return self.queries[-1].output


@dataclass
class Action:
    kind: str
    source: str
    fields: dict[str, str]
    report: Task | None = None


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


def _actions(steps):
    i = 0
    while i < len(steps):
        guarded = isinstance(steps[i], Task) and steps[i].kind == "IF-THEN"
        start = i + int(guarded)
        stage = steps[start] if start < len(steps) else None
        if isinstance(stage, Stage) and len(stage.queries) == 1:
            query = stage.queries[0]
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


def _early_exits(steps):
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


def _site_branches(tasks):
    """Fold equivalent site copies only. Preserve conditions for different operations."""
    i = 0
    while i < len(tasks):
        branches = []
        end = i
        while end + 2 < len(tasks):
            test, copy, close = tasks[end : end + 3]
            if not (
                test.kind == "IF-THEN"
                and len(test.args) >= 3
                and "CL_SITE" in test.args[0].upper()
                and test.args[1].upper() in ("EQS", "EQ", "==")
                and not any(test.args[3:])
                and close.kind == "END-IF"
                and copy.kind in ("SPFCOPY", "ROBOCOPY", "COPY")
            ):
                break
            signature = copy.kind, [share(arg) for arg in copy.args]
            if branches and signature != branches[0][0]:
                break
            branches.append((signature, copy))
            end += 3
        if len(branches) > 1:
            yield branches[0][1]
            i = end
        else:
            yield tasks[i]
            i += 1


def _deliveries(tasks):
    """Replace the MMS header, append, rename and move sequence with one CSV write."""
    i = 0
    while i < len(tasks):
        group = tasks[i : i + 6]
        if [t.kind for t in group] == [
            "WRITE-FILE",
            "QUERY",
            "SMARTAPPEND",
            "SPFRENAME",
            "SPFDELETE",
            "ROBOCOPY",
        ]:
            header, query, append, rename, delete, copy = group
            if (
                key(header.output) == "spfheaderfile.csv"
                and list(map(key, append.args[:2])) == [key(header.output), key(query.output)]
                and key(rename.args[0]) == key(header.output)
                and key(delete.args[0]) == key(query.output)
                and fnmatch.fnmatchcase(rename.args[1], copy.args[0])
                and "/MOV" in copy.args
            ):
                yield query
                yield Task(
                    {}, header.body.strip(), "DELIVER", [query.output, rename.args[1], copy.args[2]]
                )
                i += 6
                continue
        yield tasks[i]
        i += 1


def _report(task, reports):
    """Collect HTML input blocks until the layout or run that consumes them."""
    fields = {}
    for name, value in re.findall(r"(?m)^:([\w-]+):(.*)", task.body):
        fields.setdefault(name.upper(), value.strip())
    src = re.search(r"(?im)^INPUT-FILE<\\+>([^<\r\n]+)", task.body)
    if src:
        columns = re.search(r"(?im)^COLUMN-DATA(.+)$", task.body)
        selected = re.split(r"<\\+>", columns[1])[2:] if columns else []
        reports.append((src[1], ",".join(filter(None, selected))))
    if task.kind == "HTML-RPLOT":
        return task
    run = task.kind == "HTML-RUN" and src and task.options.get("CSV")
    if not (task.kind == "HTML-LAYOUT" or fields.get("FILE") or run):
        return None
    dest = fields.get("FILE") or task.output
    files = [file for file, _ in reports]
    columns = reports[0][1] if len(reports) == 1 else ""
    reports.clear()
    if dest.lower() == "revision.htm":
        return None
    title = fields.get("TITLE") or "Report"
    paragraph = re.search(r"(?im)^<p\b[^>]*>([^\r\n]+)", task.body)
    intro = re.sub(r"<[^>]+>", "", paragraph[1]) if paragraph else ""
    options = {
        "CSV": dest,
        "OUTLOOK": task.options.get("OUTLOOK", ""),
        "EM-A": fields.get("EM-A", ""),
        "COLUMNS": columns,
    }
    return Task(options, intro, "HTML-REPORT", files, name=title)


def normalize(tasks, names):
    # The old site bootstrap generates configsets and validates transient HIST copies.
    # Replace only this recognizable preamble and its VF_CE batch-file trailer.
    starts = [
        i
        for i, t in enumerate(tasks)
        if t.kind == "START-MACRO" and t.args and key(t.args[0]) == "configsets.csv"
    ]
    if len(starts) >= 2 and any(t.output.lower() == "macrotmp.csv" for t in tasks):
        tasks = tasks[starts[-1] :]
    rows, result, pending, used = {}, [], [], set()
    reports = []
    trailer = False
    for task in _site_branches(list(_deliveries(tasks))):
        kind, args = task.kind, task.args
        if kind in ("JMP", "CHART-IN-JMP", "HTML-DELETE") or "JMP" in kind:
            continue
        if (
            kind == "WRITE-FILE"
            and task.output.lower() == "update.bat"
            and "VF_CE.txt" in task.body
        ):
            trailer = True
            continue
        if trailer and (
            task.options.get("UTILITIES", "").lower() == "update.bat"
            or (kind == "SPFDELETE" and args and args[0].lower() == "update.bat")
        ):
            continue
        if kind == "ROWS-IN-FILE":
            rows[args[1].lower()] = args[0]
            continue
        if kind == "IF-THEN" and args[0].lower() in rows:
            task.name = rows[args[0].lower()]
            if key(task.name) == "histerror.txt" and args[1:3] == ["LE", "0"]:
                task.kind = "ALWAYS"
        if kind == "QUERY":
            pending.append(task)
            if task.output.lower().endswith(".tab") and task.output.lower() not in names:
                continue
        elif pending:
            result.append(Stage(pending, ""))
            pending = []
        if kind.startswith("HTML-"):
            task = _report(task, reports)
            if task is None:
                continue
        if kind == "QUERY":
            result.append(Stage(pending, ""))
            pending = []
        else:
            result.append(task)
    if pending:
        result.append(Stage(pending, ""))
    result = _early_exits(list(_actions(result)))
    for n, stage in enumerate(result, 1):
        if not isinstance(stage, Stage):
            continue
        filename = stage.output.lower()
        label = names.get(filename)
        stem = identifier(PureWindowsPath(filename).stem)
        # Prefer descriptive raw/screen outputs over their shortened or redundant embed labels.
        if label and (
            identifier(label) == stem + "data"
            or (stem.endswith("_data") and identifier(label).endswith(stem[:-5]))
        ):
            label = None
        if (
            not label
            and filename == "data.csv"
            and any(
                isinstance(s, Action) and s.kind == "CSR" and key(s.source) == filename
                for s in result
            )
        ):
            label = "LotForCSR"
        if not label:
            label = next(
                (
                    v
                    for k, v in names.items()
                    if "<<<" in k and fnmatch.fnmatchcase(filename, re.sub(r"<<<.*?>>>", "*", k))
                ),
                None,
            )
        label = (
            label
            or PureWindowsPath(filename).stem
            or stage.queries[-1].options.get("PROMPT-TEXT", f"query_{n}")
        )
        base = identifier(re.sub(r"<<<.*?>>>|\{TS\}", "", label, flags=re.I))
        stage.name = base
        suffix = 1
        while stage.name in used or stage.name in {
            "site",
            "cfg",
            "work",
            "ops",
            "pd",
            "os",
            "query",
            "history",
            "creds",
            "sql_in_list",
        }:
            suffix += 1
            stage.name = f"{base}_{suffix}"
        used.add(stage.name)
    return result


def merge_keys(task):
    """Only replace a projection over a single equijoin, never filtered business SQL."""
    sql = task.body
    if (
        not task.sqlite
        or not CROSS.search(sql)
        or re.search(r"\b(WHERE|GROUP BY|UNION|CASE|HAVING|ORDER BY|LIMIT)\b", sql, re.I)
    ):
        return None
    match = re.search(
        r"FROM\s+\[([^\]]+)\]\s+(\w+)\s+LEFT(?: OUTER)? JOIN\s+\[([^\]]+)\]\s+(\w+)\s+ON\s+(.+)",
        sql,
        re.I | re.S,
    )
    if not match or len(re.findall(r"\bJOIN\b", sql, re.I)) != 1:
        return None
    a, b = match[2], match[4]
    pairs = []
    for condition in re.split(r"\s+AND\s+", match[5].strip().rstrip(";"), flags=re.I):
        pair = re.fullmatch(rf"{a}\.\[(\w+)\]\s*=\s*{b}\.\[(\w+)\]", condition.strip(), re.I)
        if not pair:
            return None
        pairs.append((pair[1].lower(), pair[2].lower()))
    return match[1].lower(), match[3].lower(), list(zip(*pairs, strict=True))
