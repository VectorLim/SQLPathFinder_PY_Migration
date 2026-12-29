from .. import ops_catalog as ops
from ..expressions import text


def mail(c, title, content, files):
    paths = []
    for file in filter(None, files.split(",")):
        c.materialize(file)
        paths.append(c.path(file))
    if len(paths) > 1:
        paths = [c.call(ops.zip_files, "work / 'attachments.zip'", *paths, "exact=True")]
    c.add(c.call(ops.mail, text(title), content, "recipients", *paths))


def email(c, task):
    files, _, title, body = (task.args + [""] * 4)[:4]
    content = text(body)
    if body.lower().endswith((".htm", ".html", ".txt")):
        content = f"{c.path(body)}.read_text(encoding='utf-8')"
    mail(c, title, content, files)


def plot(c, task):
    c.notes.append("Review legacy R plots separately. HTML tables and attachments are retained.")


def report(c, task):
    files = task.args or list(c.frames)[-1:]
    html = c.call(ops.html_report, text(task.name), text(task.body), *map(c.frame, files))
    if task.output.upper().startswith("EMAIL:") or task.options.get("OUTLOOK") == "Y":
        mail(c, task.name, html, task.options["EM-A"])
    else:
        path = c.path(task.output or "report.html")
        c.add(f"{path}.write_text({html}, encoding='utf-8')")
