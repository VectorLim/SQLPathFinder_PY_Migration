"""Translate each utility into a statement or an expression from the operations catalog."""

from pathlib import PureWindowsPath

from ..normalizer import key
from . import ops_catalog as ops
from .expressions import text

HANDLERS = {}


def register(*kinds):
    def bind(handler):
        for kind in kinds:
            HANDLERS[kind] = handler
        return handler

    return bind


@register("SPFCOPY", "COPY", "ROBOCOPY")
def copy(c, task):
    args = task.args
    robo = task.kind == "ROBOCOPY"
    pattern, folder, dest = args[:3] if robo else (args[0], ".", args[1])
    if key(pattern) == "hist.txt" and "IREPOP" in dest.upper():
        return
    target = c.path(dest)
    if folder == "." and "/MOV" in args and (matches := c.matching(pattern)):
        for result in matches:
            c.add(c.call(ops.deliver, target, text(result.file), c.frame(result.file)))
        return
    if not robo and PureWindowsPath(dest).suffix and not any(ch in pattern for ch in "*?,"):
        c.imports.add("import shutil")
        c.materialize(pattern)
        c.add(f"shutil.copy2({c.path(pattern)}, {target})")
        return
    sources = []
    for file in filter(None, pattern.split(",")):
        if folder == ".":
            c.materialize(file)
        sources.append(c.path(str(PureWindowsPath(folder) / file)))
    if "/MOV" in args:
        sources.append("move=True")
    c.add(c.call(ops.copy_files, target, *sources))


@register("DELIVER")
def deliver(c, task):
    file, name, dest = task.args[:3]
    c.add(c.call(ops.deliver, c.path(dest), text(name), c.frame(file), repr(task.body)))


@register("SPFDELETE", "DELETE")
def delete(c, task):
    c.add(c.call(ops.delete_files, *(c.path(f) for f in task.args[0].split(",") if f)))


@register("SPFRENAME", "RENAME")
def rename(c, task):
    old, new = task.args[:2]
    if (key(old), key(new)) != ("hist.csv", "hist.txt"):
        c.materialize(old)
        c.add(f"{c.path(old)}.rename({c.path(new)})")


@register("SPFZIP", "ZIP")
def archive(c, task):
    files, dest = task.args[:2]
    sources = [
        f"({file!r}, {c.frame(file)})" if key(file) in c.frames else c.path(file)
        for file in filter(None, files.split(","))
    ]
    c.add(c.call(ops.zip_files, c.path(dest), *sources))


@register("SPFUNZIP", "UNZIP")
def unzip(c, task):
    c.add(c.call(ops.unzip, c.path(task.args[0]), c.path(task.args[1])))


@register("WAITFILE", "WAIT-FILE")
def wait(c, task):
    c.add(c.call(ops.wait_file, c.path(task.args[0]), str(int(task.args[1]))))


@register("SMARTAPPEND", "SMART-APPEND")
def append(c, task):
    old, new = map(c.frame, task.args[:2])
    if old == "history_df":
        assign = "" if c.candidates else "history_df = "
        c.add(f"{assign}ops.update_history(hist_path, history_df, {new})")
    else:
        c.add(c.call(ops.smart_append, c.path(task.args[0]), old, new))


def mail(c, title, content, files):
    paths = []
    for file in filter(None, files.split(",")):
        c.materialize(file)
        paths.append(c.path(file))
    if len(paths) > 1:
        paths = [c.call(ops.zip_files, "work / 'attachments.zip'", *paths, "exact=True")]
    c.add(c.call(ops.mail, text(title), content, "recipients", *paths))


@register("SQLPATHFINDER_EMAIL", "SPFEMAIL", "EMAIL", "OUTLOOK")
def email(c, task):
    files, _, title, body = (task.args + [""] * 4)[:4]
    content = text(body)
    if body.lower().endswith((".htm", ".html", ".txt")):
        content = f"{c.path(body)}.read_text(encoding='utf-8')"
    mail(c, title, content, files)


@register("HTML-RPLOT")
def plot(c, task):
    c.notes.append("Review legacy R plots separately. HTML tables and attachments are retained.")


@register("HTML-REPORT")
def report(c, task):
    files = task.args or list(c.frames)[-1:]
    html = c.call(ops.html_report, text(task.name), text(task.body), *map(c.frame, files))
    if task.output.upper().startswith("EMAIL:") or task.options.get("OUTLOOK") == "Y":
        mail(c, task.name, html, task.options["EM-A"])
    else:
        path = c.path(task.output or "report.html")
        c.add(f"{path}.write_text({html}, encoding='utf-8')")
