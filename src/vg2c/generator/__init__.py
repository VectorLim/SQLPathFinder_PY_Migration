"""Publish a standalone SOIMS project from an ordered workflow."""

import ast
import inspect
import shutil
import subprocess
import sys
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .build import build_steps

TEMPLATES = Path(__file__).parents[1] / "templates"
STATIC = {
    "query_init.py": "query/__init__.py",
    "pylog.py": "pylog.py",
    "function.py": "function.py",
    "datasyncx.yaml": "datasyncx.yaml",
    "gitignore": ".gitignore",
    "dockerignore": ".dockerignore",
    "env.example": ".env",
}


def generate(root, name, tasks):
    env = Environment(
        loader=FileSystemLoader(TEMPLATES), undefined=StrictUndefined, keep_trailing_newline=True
    )
    env.filters["repr"] = repr

    def render(file, template=None, **context):
        content = env.get_template((template or file) + ".j2").render(**context)
        (root / file).write_text(content, encoding="utf-8", newline="\n")

    copy_scaffold(root)
    flow, workflow, used = build_steps(tasks)
    for query in flow.stages:
        render(f"query/{query.module}.py", "query_step.py", **query.template_context())
    render(
        "ops.py",
        sources=[inspect.getsource(fn) for fn in flow.operations.values()],
        mail="recipients" in used,
        history=flow.history,
        csr=flow.csr,
        mms=flow.mms,
    )
    if flow.stubs:
        render("legacy_win.py", stubs=flow.stubs)
    if flow.assets:
        (root / "templates").mkdir()
        for filename, body in flow.assets.items():
            (root / "templates" / filename).write_text(body, encoding="utf-8")
    render(
        "main.py",
        name=name,
        workflow=workflow,
        imports=sorted(flow.imports),
        mail="recipients" in used,
        files="work" in used,
        history=flow.history,
        defaults=flow.defaults,
        candidates=flow.candidates,
    )
    render("requirements.txt", html="html_report" in flow.operations)
    render("dockerfile", legacy=flow.stubs, assets=flow.assets)
    stages = [(q.module, _label(q.stage)) for q in flow.stages]
    render("README.md", name=name, stages=stages, notes=list(dict.fromkeys(flow.notes)))
    validate(root)


def validate(root):
    for file in root.rglob("*.py"):
        ast.parse(file.read_text(encoding="utf-8"), filename=file.name)
    ruff = [sys.executable, "-m", "ruff"]
    flags = ["--isolated", "--no-cache", "--quiet", "--line-length", "100", "--config", "src=[]"]
    # Keep external Python assets and static templates out of import rewriting.
    targets = ["main.py", "ops.py", "query"]
    subprocess.run(
        [*ruff, "check", *flags, "--select", "I,UP034", "--fix", *targets], cwd=root, check=True
    )
    subprocess.run([*ruff, "format", *flags, "."], cwd=root, check=True)


def _label(stage):
    return " → ".join(
        "SQLite" if q.sqlite else q.options.get("NODE", "Oracle").split(".")[-1].strip("<>")
        for q in stage.queries
    )


def copy_scaffold(root):
    root.mkdir()
    (root / "query").mkdir()
    for folder in ("config", ".github"):
        shutil.copytree(TEMPLATES / folder, root / folder)
    for source, target in STATIC.items():
        shutil.copyfile(TEMPLATES / source, root / target)
