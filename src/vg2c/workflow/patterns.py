"""Recognize SQLPathFinder command sequences before Python emission."""

from __future__ import annotations

import fnmatch
import math
import re
from collections.abc import Iterator
from dataclasses import replace

from ..source import Task
from .model import Action, Batch, Conditional, ForLoop, Loop, Stage, Step, key, share, tables


def business_tasks(tasks: list[Task]) -> Iterator[Task]:
    """Keep business workflow steps after filtering recognized legacy setup and logging."""
    config_loops = [
        index
        for index, task in enumerate(tasks)
        if task.kind == "START-MACRO" and key(task.args[0]) == "configsets.csv"
    ]
    if len(config_loops) >= 2 and any(key(task.output) == "macrotmp.csv" for task in tasks):
        tasks = tasks[config_loops[-1] :]

    has_log_script = False
    for task in tasks:
        if (
            task.kind == "WRITE-FILE"
            and key(task.output) == "update.bat"
            and "VF_CE.txt" in task.body
        ):
            has_log_script = True
            continue
        if has_log_script and (
            task.options.get("UTILITIES", "").lower() == "update.bat"
            or (task.kind == "SPFDELETE" and task.args and key(task.args[0]) == "update.bat")
        ):
            continue
        yield task


def numeric_loop(task: Task, body: list[Step]) -> ForLoop:
    """Normalize the inclusive bounds and old-to-new direction of a FOR-LOOP."""
    low, high, step, suffix, *options = task.args
    if not low.isdigit() or not high.isdigit() or int(low) > int(high) or not suffix:
        raise ValueError("FOR-LOOP requires ordered nonnegative bounds and a suffix")
    start, end, stride = int(low), int(high), float(step)
    if not math.isfinite(stride) or stride < 0:
        raise ValueError("FOR-LOOP requires a finite nonnegative step")
    legacy = len(options) > 1 and options[1].upper() == "VERSION 1"
    if not legacy and (not options or options[0].upper() == "Y"):
        start, end, stride = end, start, -stride
    return ForLoop(start, end, stride, suffix.lower(), body, legacy)


def batch_loop(task: Task, body: list[Step]) -> Batch:
    """Recognize a query pipeline ending in an unfiltered local SmartAppend."""
    source, target, count = task.args[:3]
    size = int(count)
    if size <= 0 or key(source) == key(target):
        raise ValueError("RUN-LOOP requires a positive size and a separate batch target")
    if (
        len(body) == 1
        and type(body[0]) is Loop
        and size == 1
        and key(body[0].source) == key(target)
    ):
        # A single-row macro with no substitutions only reopens the batch.
        nested = body[0].body
        if (
            all(isinstance(s, Stage) and "<<<" not in s.query.body for s in nested[:-1])
            and nested
            and isinstance(nested[-1], Task)
            and nested[-1].kind == "SMARTAPPEND"
            and "<<<" not in str(nested[-1].args)
        ):
            body = nested
    loop = Batch(
        source,
        body,
        target,
        size,
        continue_on_error=len(task.args) > 3 and task.args[3].upper() == "Y",
    )
    if len(body) < 2 or not all(isinstance(s, Stage) for s in body[:-1]):
        return loop
    last, append = body[-2:]
    if (
        isinstance(last, Stage)
        and isinstance(append, Task)
        and append.kind in ("SMARTAPPEND", "SMART-APPEND")
        and key(append.args[1]) == key(last.output)
        and not any(append.args[2:5])
        and re.fullmatch(r"[\w.-]+\.csv", append.args[0], re.I)
        and key(append.args[0]) != "hist.csv"
        and all(
            isinstance(s, Stage)
            and key(append.args[0]) != key(s.output)
            and append.args[0].lower()
            not in (s.query.body + s.query.options.get("TABLE", "")).lower()
            for s in body[:-1]
        )
    ):
        loop.append = append
        loop.body = body[:-1]
    return loop


def simplify_batches(steps: list[Step]) -> None:
    """Elide a fresh local accumulator's reset and redundant nonempty guard."""
    for i, step in enumerate(steps):
        if not (
            isinstance(step, Conditional)
            and not step.second
            and step.otherwise is None
            and len(step.body) == 1
            and isinstance(step.body[0], Batch)
        ):
            continue
        loop = step.body[0]
        if not loop.append or (
            key(step.test.row_file or ""),
            step.test.operator,
            step.test.right,
        ) != (key(loop.source), ">", "0"):
            continue
        dest = key(loop.append.args[0])
        if i + 1 >= len(steps):
            continue
        check = steps[i + 1]
        if not isinstance(check, Conditional) or key(check.test.row_file or "") != dest:
            continue
        j = i - 1
        while j >= 0 and isinstance(steps[j], Stage):
            stage = steps[j]
            assert isinstance(stage, Stage)
            if (
                dest
                in (stage.output + stage.query.body + stage.query.options.get("TABLE", "")).lower()
            ):
                break
            j -= 1
        reset = steps[j] if j >= 0 else None
        if (
            isinstance(reset, Task)
            and reset.kind in ("DELETE", "SPFDELETE")
            and key(reset.args[0]) == dest
        ):
            loop.intermediate = True
            steps[i] = loop
            del steps[j]
            simplify_batches(steps)
            return


def _fields(query: Task) -> dict[str, str]:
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


def projection(stage: Stage) -> Stage | Action:
    """Convert a recognized CSR or MMS query projection into an action."""
    query = stage.query
    dest = query.output.lower()
    if dest == "spfmmstmp.csv":
        kind = "MMS"
    elif dest.startswith("result_") and re.search(r"\[(HOLD_LOT|AUTO_CONTAIN)\]", query.body, re.I):
        kind = "CSR"
    else:
        return stage
    [(source, _)] = tables(query)
    return Action(kind, source, _fields(query))


def attach(action: Action, task: Task) -> bool:
    """Bind a matching file delivery to its action."""
    if action.kind == "MMS":
        if task.kind != "DELIVER" or key(task.args[0]) != "spfmmstmp.csv":
            return False
        action.fields = {
            name: action.fields.get(name.upper(), "''") for name in task.body.split(",")
        }
        return True
    return (
        task.kind == "ROBOCOPY"
        and task.args[0].lower().startswith("result_")
        and share(task.args[2])[0] == "CSRPATH"
    )


def report_for(previous: Step | None, task: Task) -> Task | None:
    """Keep the email at its own source position, outside the AED switch."""
    if (
        task.kind != "HTML-REPORT"
        or not task.output.upper().startswith("EMAIL:")
        or len(task.args) != 1
    ):
        return None
    if isinstance(previous, Conditional) and len(previous.body) == 1 and previous.otherwise is None:
        previous = previous.body[0]
    if isinstance(previous, Action) and previous.kind == "CSR":
        return replace(task, kind="CSR-REPORT")
    return None


def deliveries(tasks: list[Task]) -> Iterator[Task]:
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
                    {},
                    header.body.strip(),
                    "DELIVER",
                    [query.output, rename.args[1], copy.args[2]],
                )
                i += 6
                continue
        yield tasks[i]
        i += 1


def history_update(block: Conditional) -> Task | None:
    """Recognize the guarded history append sequence and return its append task."""
    test = block.test
    if block.otherwise is not None or key(test.row_file or "") != "histerror.txt":
        return None
    if block.second or (test.operator, test.right) != ("<=", "0"):
        return None
    if len(block.body) != 3:
        return None
    append, rename, copy = block.body
    if (
        isinstance(append, Task)
        and append.kind == "SMARTAPPEND"
        and len(append.args) >= 2
        and isinstance(rename, Task)
        and rename.kind == "SPFRENAME"
        and len(rename.args) >= 2
        and isinstance(copy, Task)
        and copy.kind == "ROBOCOPY"
        and len(copy.args) >= 3
        and key(append.args[0]) == key(rename.args[0]) == "hist.csv"
        and key(rename.args[1]) == key(copy.args[0]) == "hist.txt"
        and "IREPOP" in copy.args[2].upper()
    ):
        return append
    return None


def collect_report(task: Task, reports: list[tuple[str, str]]) -> Task | None:
    """Collect HTML input blocks until the layout or run that consumes them."""
    fields: dict[str, str] = {}
    for name, value in re.findall(r"(?m)^:([\w-]+):(.*)", task.body):
        fields.setdefault(name.upper(), value.strip())
    src = re.search(r"(?im)^INPUT-FILE<\\+>([^<\r\n]+)", task.body)
    if src:
        match = re.search(r"(?im)^COLUMN-DATA(.+)$", task.body)
        selected = re.split(r"<\\+>", match[1])[2:] if match else []
        reports.append((src[1], ",".join(filter(None, selected))))
    if task.kind == "HTML-RPLOT":
        return task
    run = task.kind == "HTML-RUN" and src and task.options.get("CSV")
    if not (task.kind == "HTML-LAYOUT" or fields.get("FILE") or run):
        return None
    dest = fields.get("FILE") or task.output
    files = [file for file, _ in reports]
    columns = reports[0][1] if len(reports) == 1 else ""
    selections = {f"COLUMNS_{i}": cols for i, (_, cols) in enumerate(reports) if cols}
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
        **selections,
    }
    return Task(options, intro, "HTML-REPORT", files, name=title)
