from __future__ import annotations

import fnmatch
from collections.abc import Iterator
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING

from ..source.spfsql import Task
from ..workflow.model import key
from .base import Translator
from .context import WorkflowContext
from .control import Conditional
from .expressions import text

if TYPE_CHECKING:
    import pandas as pd


class Copy(Translator[Task]):
    kinds = ("SPFCOPY", "COPY", "ROBOCOPY")

    @staticmethod
    def copy_files(
        destination: Path, *patterns: Path, move: bool = False, exact: bool = False
    ) -> None:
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

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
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
                    ctx.call(Deliver.deliver, target, text(result.file), ctx.frame(result.file))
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
        ctx.add(ctx.call(self.copy_files, target, *sources, **options))


class Deliver(Translator[Task]):
    kinds = ("DELIVER",)

    @staticmethod
    def deliver(
        destination: Path, filename: str, frame: pd.DataFrame, columns: str | None = None
    ) -> None:
        destination.mkdir(parents=True, exist_ok=True)
        if columns is not None:
            frame = frame.reindex(columns=columns.split(",")).drop_duplicates()
        frame.to_csv(destination / filename, index=False)

    @staticmethod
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

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        file, name, dest = task.args[:3]
        ctx.add(
            ctx.call(self.deliver, ctx.path(dest), text(name), ctx.frame(file), repr(task.body))
        )


class Delete(Translator[Task]):
    kinds = ("SPFDELETE", "DELETE")

    @staticmethod
    def delete_files(*patterns: Path) -> None:
        for pattern in patterns:
            for item in pattern.parent.glob(pattern.name):
                item.unlink(missing_ok=True)

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        ctx.add(ctx.call(self.delete_files, *(ctx.path(f) for f in task.args[0].split(",") if f)))


class Rename(Translator[Task]):
    kinds = ("SPFRENAME", "RENAME")

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        old, new = task.args[:2]
        ctx.materialize(old)
        ctx.add(f"({ctx.path(old)}).rename({ctx.path(new)})")


class Wait(Translator[Task]):
    kinds = ("WAITFILE", "WAIT-FILE")

    @staticmethod
    def wait_file(path: Path, seconds: int) -> None:
        import time

        for _ in range(seconds):
            if path.exists():
                return
            time.sleep(1)
        raise TimeoutError("Input file did not arrive")

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        ctx.add(ctx.call(self.wait_file, ctx.path(task.args[0]), str(int(task.args[1]))))


class Append(Translator[Task]):
    kinds = ("SMARTAPPEND", "SMART-APPEND")

    @staticmethod
    def smart_append(path: Path, old: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
        import pandas as pd

        combined = pd.concat([old, new]).drop_duplicates()
        combined.to_csv(path, index=False)
        return combined

    @staticmethod
    def history_update(block: Conditional) -> Task | None:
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

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        old, new = map(ctx.frame, task.args[:2])
        if old == "history_df":
            ctx.add(f"history_df = ops.update_history(hist_path, history_df, {new})")
        else:
            ctx.add(ctx.call(self.smart_append, ctx.path(task.args[0]), old, new))
