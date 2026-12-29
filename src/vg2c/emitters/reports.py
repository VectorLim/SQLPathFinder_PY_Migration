from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from ..source.spfsql import Task
from .archive import Archive
from .base import Translator
from .context import WorkflowContext
from .expressions import text

if TYPE_CHECKING:
    import pandas as pd


class Email(Translator[Task]):
    kinds = ("SQLPATHFINDER_EMAIL", "SPFEMAIL", "EMAIL", "OUTLOOK")

    @staticmethod
    def mail(
        title: str, content: str, recipients: list[str], attachment: Path | None = None
    ) -> None:
        from datasyncx.utils.send_mail import send_msg

        extra = {"file": str(attachment)} if attachment else {}
        send_msg(
            mail_title=title, mail_content=content, receiver=recipients, format_="html", **extra
        )

    @classmethod
    def send(cls, ctx: WorkflowContext, title: str, content: str, files: str) -> None:
        paths = []
        for file in filter(None, files.split(",")):
            ctx.materialize(file)
            paths.append(ctx.path(file))
        if len(paths) > 1:
            paths = [ctx.call(Archive.zip_files, "work / 'attachments.zip'", *paths, exact=True)]
        ctx.add(ctx.call(cls.mail, text(title), content, "recipients", *paths))

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        files, _, title, body = (task.args + [""] * 4)[:4]
        content = text(body)
        if body.lower().endswith((".htm", ".html", ".txt")):
            content = f"({ctx.path(body)}).read_text(encoding='utf-8')"
        self.send(ctx, title, content, files)


class Plot(Translator[Task]):
    kinds = ("HTML-RPLOT",)

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        ctx.plan.notes.append(
            "Review legacy R plots separately. HTML tables and attachments are retained."
        )


class Report(Translator[Task]):
    kinds = ("HTML-REPORT",)

    @staticmethod
    def html_report(title: str, intro: str, *frames: pd.DataFrame) -> str:
        from jinja2 import Template

        template = Template("<h2>{{ title | e }}</h2><p>{{ intro | e }}</p>{{ tables }}")
        tables = "".join(frame.to_html(index=False) for frame in frames)
        return str(template.render(title=title, intro=intro, tables=tables))

    @staticmethod
    def report(task: Task, reports: list[tuple[str, str]]) -> Task | None:
        """Collect HTML input blocks until the layout or run that consumes them."""
        fields: dict[str, str] = {}
        for name, value in re.findall(r"(?m)^:([\w-]+):(.*)", task.body):
            fields.setdefault(name.upper(), value.strip())
        src = re.search(r"(?im)^INPUT-FILE<\\+>([^<\r\n]+)", task.body)
        if src:
            match = re.search(r"(?im)^COLUMN-DATA(.+)$", task.body)
            selected = re.split(r"<\\+>", match[1])[2:] if match else []
            reports.append((src[1], ",".join(filter(None, selected))))
        if task.kind == "HTML-RPLOT":
            return task
        run = task.kind == "HTML-RUN" and src and task.options.get("CSV")
        if not (task.kind == "HTML-LAYOUT" or fields.get("FILE") or run):
            return None
        dest = fields.get("FILE") or task.output
        files = [file for file, _ in reports]
        columns = reports[0][1] if len(reports) == 1 else ""
        reports.clear()
        if dest.lower() == "revision.htm":
            return None
        title = fields.get("TITLE") or "Report"
        paragraph = re.search(r"(?im)^<p\b[^>]*>([^\r\n]+)", task.body)
        intro = re.sub(r"<[^>]+>", "", paragraph[1]) if paragraph else ""
        options = {
            "CSV": dest,
            "OUTLOOK": task.options.get("OUTLOOK", ""),
            "EM-A": fields.get("EM-A", ""),
            "COLUMNS": columns,
        }
        return Task(options, intro, "HTML-REPORT", files, name=title)

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        files = task.args or list(ctx.frames)[-1:]
        html = ctx.call(self.html_report, text(task.name), text(task.body), *map(ctx.frame, files))
        if task.output.upper().startswith("EMAIL:") or task.options.get("OUTLOOK") == "Y":
            Email.send(ctx, task.name, html, task.options["EM-A"])
        else:
            path = ctx.path(task.output or "report.html")
            ctx.add(f"({path}).write_text({html}, encoding='utf-8')")
