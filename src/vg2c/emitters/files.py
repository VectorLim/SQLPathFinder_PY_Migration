from __future__ import annotations

from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING

from ..context import WorkflowContext, text
from ..source import Task
from ..workflow.model import identifier, key
from .translator import Translator

if TYPE_CHECKING:
    import pandas as pd


class Copy(Translator[Task]):
    """Translate legacy copy and move commands."""

    kinds = ("SPFCOPY", "COPY", "ROBOCOPY")

    @staticmethod
    def copy_files(
        destination: Path, *patterns: Path, move: bool = False, exact: bool = False
    ) -> None:
        """Transfer matching files or directories to a folder or an exact destination."""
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
        """Resolve source patterns and emit a file transfer or direct CSV delivery."""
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
        if exact:
            ctx.local_files.add(key(dest))
        elif dest in (".", ".\\", "./"):
            ctx.local_files.add(key(PureWindowsPath(pattern).name))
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
    """Translate a normalized CSV delivery."""

    kinds = ("DELIVER",)

    @staticmethod
    def deliver(
        destination: Path, filename: str, frame: pd.DataFrame, columns: str | None = None
    ) -> None:
        """Write a CSV and apply column ordering and deduplication when columns are supplied."""
        destination.mkdir(parents=True, exist_ok=True)
        if columns is not None:
            frame = frame.reindex(columns=columns.split(",")).drop_duplicates()
        frame.to_csv(destination / filename, index=False)

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        """Resolve a source frame and emit delivery under the requested filename."""
        file, name, dest = task.args[:3]
        ctx.add(
            ctx.call(self.deliver, ctx.path(dest), text(name), ctx.frame(file), repr(task.body))
        )


class Delete(Translator[Task]):
    """Translate legacy file deletion commands."""

    kinds = ("SPFDELETE", "DELETE")

    @staticmethod
    def delete_files(*patterns: Path) -> None:
        """Unlink files matching the supplied path patterns."""
        for pattern in patterns:
            for item in pattern.parent.glob(pattern.name):
                item.unlink(missing_ok=True)

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        """Resolve comma-separated file patterns and emit their deletion."""
        ctx.add(ctx.call(self.delete_files, *(ctx.path(f) for f in task.args[0].split(",") if f)))


class Rename(Translator[Task]):
    """Translate legacy file rename commands."""

    kinds = ("SPFRENAME", "RENAME")

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        """Materialize any pending source result and emit its rename."""
        old, new = task.args[:2]
        ctx.materialize(old)
        ctx.local_files.add(key(new))
        ctx.add(f"({ctx.path(old)}).rename({ctx.path(new)})")


class Wait(Translator[Task]):
    """Translate legacy commands that wait for a file to arrive."""

    kinds = ("WAITFILE", "WAIT-FILE")

    @staticmethod
    def wait_file(path: Path, seconds: int) -> None:
        """Poll once per second and raise a timeout if the file is still missing."""
        import time

        for _ in range(seconds):
            if path.exists():
                return
            time.sleep(1)
        raise TimeoutError("Input file did not arrive")

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        """Emit a file arrival wait with the configured timeout."""
        ctx.add(ctx.call(self.wait_file, ctx.path(task.args[0]), str(int(task.args[1]))))


class Append(Translator[Task]):
    """Translate local CSV appends and site history updates."""

    kinds = ("SMARTAPPEND", "SMART-APPEND")

    @staticmethod
    def smart_append(
        path: Path, old: pd.DataFrame | None, new: pd.DataFrame, *, distinct: bool = True
    ) -> pd.DataFrame:
        """Append rows in order, optionally deduplicate, and create a missing destination."""
        import pandas as pd

        if old is None:
            try:
                old = pd.read_csv(path, dtype=str, keep_default_na=False)
            except (FileNotFoundError, pd.errors.EmptyDataError):
                old = pd.DataFrame()
        combined = pd.concat([old, new], ignore_index=True)
        if distinct:
            combined = combined.drop_duplicates()
        combined.to_csv(path, index=False)
        return combined

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        """Emit a history update or write the combined rows to the requested destination."""
        dest, source = task.args[:2]
        old = (
            ctx.frame(dest)
            if dest in ctx.frames or key(dest) in ("hist.csv", "hist.txt")
            else "None"
        )
        new = ctx.frame(source)
        if old == "history_df":
            # templates/partials/history.py.j2 provides update_history.
            ctx.add(f"history_df = ops.update_history(hist_path, history_df, {new})")
        else:
            if any(task.args[2:5]):
                raise ValueError("SMARTAPPEND with delete or update rules requires review")
            name = ctx.frames.register(
                dest, "appended_" + identifier(PureWindowsPath(dest).stem), None, ctx.scope, None
            )
            call = ctx.call(self.smart_append, ctx.path(dest), old, new, distinct=False)
            ctx.add(f"{name} = {call}")


class Archive(Translator[Task]):
    """Translate legacy ZIP creation commands."""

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
        """Emit a ZIP write from available frames and filesystem paths."""
        files, dest = task.args[:2]
        sources = [
            f"({file!r}, {ctx.frame(file)})" if file in ctx.frames else ctx.path(file)
            for file in filter(None, files.split(","))
        ]
        ctx.add(ctx.call(self.zip_files, ctx.path(dest), *sources))


class Unzip(Translator[Task]):
    """Translate legacy ZIP extraction commands."""

    kinds = ("SPFUNZIP", "UNZIP")

    @staticmethod
    def unzip(source: Path, destination: Path) -> None:
        """Extract the archive contents into the destination directory."""
        from zipfile import ZipFile

        with ZipFile(source) as archive:
            archive.extractall(destination)

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        """Resolve archive and destination paths and emit extraction."""
        ctx.add(ctx.call(self.unzip, ctx.path(task.args[0]), ctx.path(task.args[1])))
