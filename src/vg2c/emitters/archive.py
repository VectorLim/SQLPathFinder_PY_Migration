from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ..source.spfsql import Task
from ..workflow.model import key
from .base import Translator
from .context import WorkflowContext

if TYPE_CHECKING:
    import pandas as pd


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
            f"({file!r}, {ctx.frame(file)})" if key(file) in ctx.frames else ctx.path(file)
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
