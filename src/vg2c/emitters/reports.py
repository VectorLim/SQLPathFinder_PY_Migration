from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ..context import WorkflowContext, text
from ..source import Task
from .files import Archive
from .translator import Translator

if TYPE_CHECKING:
    import pandas as pd


class Email(Translator[Task]):
    """Translate legacy email utilities into generated mail calls."""

    kinds = ("SQLPATHFINDER_EMAIL", "SPFEMAIL", "EMAIL", "OUTLOOK")

    @staticmethod
    def mail(
        title: str, content: str, recipients: list[str], attachment: Path | None = None
    ) -> None:
        """Send an HTML message with an optional attachment through DataSyncX."""
        from datasyncx.utils.send_mail import send_msg

        extra = {"file": str(attachment)} if attachment else {}
        send_msg(
            mail_title=title, mail_content=content, receiver=recipients, format_="html", **extra
        )

    @classmethod
    def send(cls, ctx: WorkflowContext, title: str, content: str, files: str) -> None:
        """Materialize attachment files, bundle multiple files, and emit the mail call."""
        paths = []
        for file in filter(None, files.split(",")):
            ctx.materialize(file)
            paths.append(ctx.path(file))
        if len(paths) > 1:
            paths = [ctx.call(Archive.zip_files, "work / 'attachments.zip'", *paths, exact=True)]
        ctx.add(ctx.call(cls.mail, text(title), content, "recipients", *paths))

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        """Read a file-backed message or expand inline text before emitting mail."""
        files, _, title, body = (task.args + [""] * 4)[:4]
        content = text(body)
        if body.lower().endswith((".htm", ".html", ".txt")):
            content = f"({ctx.path(body)}).read_text(encoding='utf-8')"
        self.send(ctx, title, content, files)


class Plot(Translator[Task]):
    """Record the follow-up needed for a legacy R plot."""

    kinds = ("HTML-RPLOT",)

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        """Add a project note to review legacy R plots separately."""
        ctx.plan.notes.append(
            "Review legacy R plots separately. HTML tables and attachments are retained."
        )


class Report(Translator[Task]):
    """Translate an HTML report to file output or email."""

    kinds = ("HTML-REPORT",)

    @staticmethod
    def html_report(title: str, intro: str, *frames: pd.DataFrame) -> str:
        """Build an HTML report with an escaped heading, introduction, and frame tables."""
        from jinja2 import Template

        template = Template("<h2>{{ title | e }}</h2><p>{{ intro | e }}</p>{{ tables }}")
        tables = "".join(frame.to_html(index=False) for frame in frames)
        return str(template.render(title=title, intro=intro, tables=tables))

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        """Render the selected results as HTML and emit the configured delivery."""
        files = task.args or list(ctx.frames)[-1:]
        if task.output.upper().startswith("EMAIL:"):
            ctx.plan.notes.append(
                "Verify CONFIG/email_list.txt against the approved report distribution."
            )
        frames = []
        for index, file in enumerate(files):
            frame = ctx.frame(file)
            if columns := task.options.get(f"COLUMNS_{index}"):
                labels = columns.lower().split(",")
                frame += f".rename(columns=str.lower).reindex(columns={labels!r}, fill_value='')"
            frames.append(frame)
        html = ctx.call(self.html_report, text(task.name), text(task.body), *frames)
        if task.output.upper().startswith("EMAIL:") or task.options.get("OUTLOOK") == "Y":
            Email.send(ctx, task.name, html, task.options["EM-A"])
        else:
            path = ctx.path(task.output or "report.html")
            ctx.add(f"({path}).write_text({html}, encoding='utf-8')")


class CsrReport(Translator[Task]):
    """Translate the report associated with a normalized CSR action."""

    kinds = ("CSR-REPORT",)

    def emit(self, task: Task, ctx: WorkflowContext) -> None:
        """Record the report layout and emit the generated CSR mail call."""
        [file] = task.args
        columns = task.options.get("COLUMNS", "")
        ctx.plan.report = dict(
            title=task.name, intro=task.body, columns=columns.lower().split(",") if columns else []
        )
        # templates/partials/report.py.j2 provides send_csr_report.
        ctx.add(f"ops.send_csr_report({ctx.frame(file)}, recipients, cfg)")
