import fnmatch
from pathlib import PureWindowsPath

from ..source.spfsql import Task
from ..workflow.model import key
from .base import Emitter
from .expressions import text


class CopyEmitter(Emitter):
    kinds = ("SPFCOPY", "COPY", "ROBOCOPY")

    @staticmethod
    def copy_files(destination, *patterns, move=False, exact=False):
        import shutil

        folder = destination.parent if exact else destination
        folder.mkdir(parents=True, exist_ok=True)
        for pattern in patterns:
            matches = [pattern] if exact else pattern.parent.glob(pattern.name)
            for item in matches:
                target = destination if exact else folder / item.name
                if move:
                    shutil.move(item, target)
                elif item.is_dir():
                    shutil.copytree(item, target, dirs_exist_ok=True)
                else:
                    shutil.copy2(item, target)

    function = copy_files

    def emit(self, task, ctx):
        args = task.args
        robo = task.kind == "ROBOCOPY"
        pattern, folder, dest = args[:3] if robo else (args[0], ".", args[1])
        target = ctx.path(dest)
        exact = (
            not robo
            and bool(PureWindowsPath(dest).suffix)
            and not any(ch in pattern for ch in "*?,")
        )
        if not exact and folder == "." and "/MOV" in args and (matches := ctx.matching(pattern)):
            for result in matches:
                ctx.add(
                    ctx.call(
                        DeliverEmitter.function, target, text(result.file), ctx.frame(result.file)
                    )
                )
            return
        sources = []
        for file in filter(None, pattern.split(",")):
            if folder == ".":
                ctx.materialize(file)
            sources.append(ctx.path(str(PureWindowsPath(folder) / file)))
        options = {}
        if exact:
            options["exact"] = True
        if "/MOV" in args:
            options["move"] = True
        ctx.add(ctx.call(self.function, target, *sources, **options))


class DeliverEmitter(Emitter):
    kinds = ("DELIVER",)

    @staticmethod
    def deliver(destination, filename, frame, columns=None):
        destination.mkdir(parents=True, exist_ok=True)
        if columns is not None:
            frame = frame.reindex(columns=columns.split(",")).drop_duplicates()
        frame.to_csv(destination / filename, index=False)

    function = deliver

    @staticmethod
    def deliveries(tasks):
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

    def emit(self, task, ctx):
        file, name, dest = task.args[:3]
        ctx.add(
            ctx.call(self.function, ctx.path(dest), text(name), ctx.frame(file), repr(task.body))
        )


class DeleteEmitter(Emitter):
    kinds = ("SPFDELETE", "DELETE")

    @staticmethod
    def delete_files(*patterns):
        for pattern in patterns:
            for item in pattern.parent.glob(pattern.name):
                item.unlink(missing_ok=True)

    function = delete_files

    def emit(self, task, ctx):
        ctx.add(ctx.call(self.function, *(ctx.path(f) for f in task.args[0].split(",") if f)))


class RenameEmitter(Emitter):
    kinds = ("SPFRENAME", "RENAME")

    def emit(self, task, ctx):
        old, new = task.args[:2]
        ctx.materialize(old)
        ctx.add(f"({ctx.path(old)}).rename({ctx.path(new)})")


class WaitEmitter(Emitter):
    kinds = ("WAITFILE", "WAIT-FILE")

    @staticmethod
    def wait_file(path, seconds):
        import time

        for _ in range(seconds):
            if path.exists():
                return
            time.sleep(1)
        raise TimeoutError("Input file did not arrive")

    function = wait_file

    def emit(self, task, ctx):
        ctx.add(ctx.call(self.function, ctx.path(task.args[0]), str(int(task.args[1]))))


class AppendEmitter(Emitter):
    kinds = ("SMARTAPPEND", "SMART-APPEND")

    @staticmethod
    def smart_append(path, old, new):
        import pandas as pd

        combined = pd.concat([old, new]).drop_duplicates()
        combined.to_csv(path, index=False)
        return combined

    function = smart_append

    @staticmethod
    def history_update(block):
        test = block.test
        if block.otherwise is not None or key(test.row_file or "") != "histerror.txt":
            return None
        if block.second or (test.operator, test.right) != ("<=", "0"):
            return None
        match block.body:
            case [
                Task(kind="SMARTAPPEND", args=[old, _, *_]) as append,
                Task(kind="SPFRENAME", args=[source, target, *_]),
                Task(kind="ROBOCOPY", args=[file, _, dest, *_]),
            ] if (
                key(old) == key(source) == "hist.csv"
                and key(target) == key(file) == "hist.txt"
                and "IREPOP" in dest.upper()
            ):
                return append
        return None

    def emit(self, task, ctx):
        old, new = map(ctx.frame, task.args[:2])
        if old == "history_df":
            ctx.add(f"history_df = ops.update_history(hist_path, history_df, {new})")
        else:
            ctx.add(ctx.call(self.function, ctx.path(task.args[0]), old, new))
