import fnmatch
import re

from ..source.spfsql import Task
from .model import key, share


def site_branches(tasks):
    """Fold equivalent site copies only. Preserve conditions for different operations."""
    i = 0
    while i < len(tasks):
        branches = []
        end = i
        while end + 2 < len(tasks):
            test, copy, close = tasks[end : end + 3]
            if not (
                test.kind == "IF-THEN"
                and len(test.args) >= 3
                and "CL_SITE" in test.args[0].upper()
                and test.args[1].upper() in ("EQS", "EQ", "==")
                and not any(test.args[3:])
                and close.kind == "END-IF"
                and copy.kind in ("SPFCOPY", "ROBOCOPY", "COPY")
            ):
                break
            signature = copy.kind, [share(arg) for arg in copy.args]
            if branches and signature != branches[0][0]:
                break
            branches.append((signature, copy))
            end += 3
        if len(branches) > 1:
            yield branches[0][1]
            i = end
        else:
            yield tasks[i]
            i += 1


def deliveries(tasks):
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
                    {}, header.body.strip(), "DELIVER", [query.output, rename.args[1], copy.args[2]]
                )
                i += 6
                continue
        yield tasks[i]
        i += 1


def report(task, reports):
    """Collect HTML input blocks until the layout or run that consumes them."""
    fields = {}
    for name, value in re.findall(r"(?m)^:([\w-]+):(.*)", task.body):
        fields.setdefault(name.upper(), value.strip())
    src = re.search(r"(?im)^INPUT-FILE<\\+>([^<\r\n]+)", task.body)
    if src:
        columns = re.search(r"(?im)^COLUMN-DATA(.+)$", task.body)
        selected = re.split(r"<\\+>", columns[1])[2:] if columns else []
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
