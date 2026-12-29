from .archive import zip_files
from .base import Emitter
from .expressions import text


def send_report(ctx, title, content, files):
    paths = []
    for file in filter(None, files.split(",")):
        ctx.materialize(file)
        paths.append(ctx.path(file))
    if len(paths) > 1:
        paths = [ctx.call(zip_files, "work / 'attachments.zip'", *paths, "exact=True")]
    ctx.add(ctx.call(mail, text(title), content, "recipients", *paths))


def html_report(title, intro, *frames):
    from jinja2 import Template

    template = Template("<h2>{{ title | e }}</h2><p>{{ intro | e }}</p>{{ tables }}")
    tables = "".join(frame.to_html(index=False) for frame in frames)
    return template.render(title=title, intro=intro, tables=tables)


def mail(title, content, recipients, attachment=None):
    from datasyncx.utils.send_mail import send_msg

    extra = {"file": str(attachment)} if attachment else {}
    send_msg(mail_title=title, mail_content=content, receiver=recipients, format_="html", **extra)


class EmailEmitter(Emitter):
    kinds = ("SQLPATHFINDER_EMAIL", "SPFEMAIL", "EMAIL", "OUTLOOK")

    def emit(self, task, ctx):
        files, _, title, body = (task.args + [""] * 4)[:4]
        content = text(body)
        if body.lower().endswith((".htm", ".html", ".txt")):
            content = f"{ctx.path(body)}.read_text(encoding='utf-8')"
        send_report(ctx, title, content, files)


class PlotEmitter(Emitter):
    kinds = ("HTML-RPLOT",)

    def emit(self, task, ctx):
        ctx.plan.notes.append(
            "Review legacy R plots separately. HTML tables and attachments are retained."
        )


class ReportEmitter(Emitter):
    kinds = ("HTML-REPORT",)

    def emit(self, task, ctx):
        files = task.args or list(ctx.frames)[-1:]
        html = ctx.call(html_report, text(task.name), text(task.body), *map(ctx.frame, files))
        if task.output.upper().startswith("EMAIL:") or task.options.get("OUTLOOK") == "Y":
            send_report(ctx, task.name, html, task.options["EM-A"])
        else:
            path = ctx.path(task.output or "report.html")
            ctx.add(f"{path}.write_text({html}, encoding='utf-8')")
