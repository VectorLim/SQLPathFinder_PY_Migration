from ..workflow.model import key
from .base import Emitter


class ArchiveEmitter(Emitter):
    kinds = ("SPFZIP", "ZIP")

    @staticmethod
    def zip_files(destination, *sources, exact=False):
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

    function = zip_files

    def emit(self, task, ctx):
        files, dest = task.args[:2]
        sources = [
            f"({file!r}, {ctx.frame(file)})" if key(file) in ctx.frames else ctx.path(file)
            for file in filter(None, files.split(","))
        ]
        ctx.add(ctx.call(self.function, ctx.path(dest), *sources))


class UnzipEmitter(Emitter):
    kinds = ("SPFUNZIP", "UNZIP")

    @staticmethod
    def unzip(source, destination):
        from zipfile import ZipFile

        with ZipFile(source) as archive:
            archive.extractall(destination)

    function = unzip

    def emit(self, task, ctx):
        ctx.add(ctx.call(self.function, ctx.path(task.args[0]), ctx.path(task.args[1])))
