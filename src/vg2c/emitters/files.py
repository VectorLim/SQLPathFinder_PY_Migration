from pathlib import PureWindowsPath

from .base import Emitter
from .expressions import text


def copy_files(destination, *patterns, move=False):
    import shutil

    destination.mkdir(parents=True, exist_ok=True)
    for pattern in patterns:
        for item in pattern.parent.glob(pattern.name):
            target = destination / item.name
            if move:
                shutil.move(item, target)
            elif item.is_dir():
                shutil.copytree(item, target, dirs_exist_ok=True)
            else:
                shutil.copy2(item, target)


def deliver(destination, filename, frame, columns=None):
    destination.mkdir(parents=True, exist_ok=True)
    if columns is not None:
        frame = frame.reindex(columns=columns.split(",")).drop_duplicates()
    frame.to_csv(destination / filename, index=False)


def delete_files(*patterns):
    for pattern in patterns:
        for item in pattern.parent.glob(pattern.name):
            item.unlink(missing_ok=True)


def wait_file(path, seconds):
    import time

    for _ in range(seconds):
        if path.exists():
            return
        time.sleep(1)
    raise TimeoutError("Input file did not arrive")


def smart_append(path, old, new):
    import pandas as pd

    combined = pd.concat([old, new]).drop_duplicates()
    combined.to_csv(path, index=False)
    return combined


class CopyEmitter(Emitter):
    kinds = ("SPFCOPY", "COPY", "ROBOCOPY")

    def emit(self, task, ctx):
        args = task.args
        robo = task.kind == "ROBOCOPY"
        pattern, folder, dest = args[:3] if robo else (args[0], ".", args[1])
        target = ctx.path(dest)
        if folder == "." and "/MOV" in args and (matches := ctx.matching(pattern)):
            for result in matches:
                ctx.add(ctx.call(deliver, target, text(result.file), ctx.frame(result.file)))
            return
        if not robo and PureWindowsPath(dest).suffix and not any(ch in pattern for ch in "*?,"):
            ctx.plan.imports.add("import shutil")
            ctx.materialize(pattern)
            ctx.add(f"shutil.copy2({ctx.path(pattern)}, {target})")
            return
        sources = []
        for file in filter(None, pattern.split(",")):
            if folder == ".":
                ctx.materialize(file)
            sources.append(ctx.path(str(PureWindowsPath(folder) / file)))
        if "/MOV" in args:
            sources.append("move=True")
        ctx.add(ctx.call(copy_files, target, *sources))


class DeliverEmitter(Emitter):
    kinds = ("DELIVER",)

    def emit(self, task, ctx):
        file, name, dest = task.args[:3]
        ctx.add(ctx.call(deliver, ctx.path(dest), text(name), ctx.frame(file), repr(task.body)))


class DeleteEmitter(Emitter):
    kinds = ("SPFDELETE", "DELETE")

    def emit(self, task, ctx):
        ctx.add(ctx.call(delete_files, *(ctx.path(f) for f in task.args[0].split(",") if f)))


class RenameEmitter(Emitter):
    kinds = ("SPFRENAME", "RENAME")

    def emit(self, task, ctx):
        old, new = task.args[:2]
        ctx.materialize(old)
        ctx.add(f"{ctx.path(old)}.rename({ctx.path(new)})")


class WaitEmitter(Emitter):
    kinds = ("WAITFILE", "WAIT-FILE")

    def emit(self, task, ctx):
        ctx.add(ctx.call(wait_file, ctx.path(task.args[0]), str(int(task.args[1]))))


class AppendEmitter(Emitter):
    kinds = ("SMARTAPPEND", "SMART-APPEND")

    def emit(self, task, ctx):
        old, new = map(ctx.frame, task.args[:2])
        if old == "history_df":
            ctx.add(f"history_df = ops.update_history(hist_path, history_df, {new})")
        else:
            ctx.add(ctx.call(smart_append, ctx.path(task.args[0]), old, new))
