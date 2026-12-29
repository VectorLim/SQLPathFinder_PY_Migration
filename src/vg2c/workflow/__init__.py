from .actions import actions, early_exits
from .model import Stage, key
from .naming import name_stages
from .utilities import deliveries, report, site_branches


def normalize(tasks, names):
    stages = list(group_queries(tasks, names))
    steps = early_exits(list(actions(stages)))
    name_stages(steps, names)
    return steps


def group_queries(tasks, names):
    # The old site bootstrap generates configsets and validates transient HIST copies.
    # Replace only this recognizable preamble and its VF_CE batch-file trailer.
    starts = [
        i
        for i, t in enumerate(tasks)
        if t.kind == "START-MACRO" and t.args and key(t.args[0]) == "configsets.csv"
    ]
    if len(starts) >= 2 and any(t.output.lower() == "macrotmp.csv" for t in tasks):
        tasks = tasks[starts[-1] :]
    rows, pending = {}, []
    reports = []
    trailer = False
    for task in site_branches(list(deliveries(tasks))):
        kind, args = task.kind, task.args
        if kind == "HTML-DELETE" or "JMP" in kind:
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
        if pending:
            yield Stage(pending)
            pending = []
        if kind.startswith("HTML-"):
            task = report(task, reports)
            if task is None:
                continue
        if kind != "QUERY":
            yield task
    if pending:
        yield Stage(pending)
