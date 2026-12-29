"""SOIMS supplies site configuration and the VF_CE invocation log."""

from collections.abc import Iterator

from ..source.spfsql import Task
from .model import key


def business_tasks(tasks: list[Task]) -> Iterator[Task]:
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
