from __future__ import annotations

from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING

from ..context import WorkflowContext, text
from ..source import Task
from .translator import Translator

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
                    shutil.move(str(item), str(target))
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
        if (
            not exact
            and folder == "."
            and "/MOV" in args
            and (matches := ctx.frames.matching(pattern))
        ):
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

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        old, new = map(ctx.frame, task.args[:2])
        if old == "history_df":
            ctx.add(f"history_df = ops.update_history(hist_path, history_df, {new})")
        else:
            ctx.add(ctx.call(self.smart_append, ctx.path(task.args[0]), old, new))


class Archive(Translator[Task]):
    kinds = ("SPFZIP", "ZIP")

    @staticmethod
    def zip_files(
        destination: Path, *sources: Path | tuple[str, pd.DataFrame], exact: bool = False
    ) -> Path:
        """Accept path patterns or (archive name, DataFrame) pairs held in memory."""
        from zipfile import ZIP_DEFLATED, ZipFile

        with ZipFile(destination, "w", ZIP_DEFLATED) as archive:
            for source in sources:
                if isinstance(source, tuple):
                    name, frame = source
                    archive.writestr(name, frame.to_csv(index=False))
                elif exact:
                    archive.write(source, source.name)
                else:
                    for item in source.parent.glob(source.name):
                        archive.write(item, item.name)
        return destination

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        files, dest = task.args[:2]
        sources = [
            f"({file!r}, {ctx.frame(file)})" if file in ctx.frames else ctx.path(file)
            for file in filter(None, files.split(","))
        ]
        ctx.add(ctx.call(self.zip_files, ctx.path(dest), *sources))


class Unzip(Translator[Task]):
    kinds = ("SPFUNZIP", "UNZIP")

    @staticmethod
    def unzip(source: Path, destination: Path) -> None:
        from zipfile import ZipFile

        with ZipFile(source) as archive:
            archive.extractall(destination)

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        ctx.add(ctx.call(self.unzip, ctx.path(task.args[0]), ctx.path(task.args[1])))
