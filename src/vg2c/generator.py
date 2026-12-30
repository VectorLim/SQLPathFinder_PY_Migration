"""Write and validate a planned project in its staging directory."""

from __future__ import annotations

import ast
import inspect
import shutil
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .plan import Operation, ProjectPlan

TEMPLATES = Path(__file__).parent / "templates"
STATIC = {
    "query_init.py": "query/__init__.py",
    "pylog.py": "pylog.py",
    "function.py": "function.py",
    "datasyncx.yaml": "datasyncx.yaml",
    "gitignore": ".gitignore",
    "dockerignore": ".dockerignore",
    "env.example": ".env",
}


def copy_scaffold(root: Path) -> None:
    """Create the staging directory and copy the static project files into it."""
    root.mkdir()
    (root / "query").mkdir()
    for folder in ("config", ".github"):
        shutil.copytree(TEMPLATES / folder, root / folder)
    for source, target in STATIC.items():
        shutil.copyfile(TEMPLATES / source, root / target)


def declaration(operation: Operation) -> str:
    """Emit the original signature and body without the class-only decorator."""
    source = dedent(inspect.getsource(operation))
    [node] = ast.parse(source).body
    if not (
        isinstance(node, ast.FunctionDef)
        and len(node.decorator_list) == 1
        and isinstance(node.decorator_list[0], ast.Name)
        and node.decorator_list[0].id == "staticmethod"
    ):
        raise ValueError(f"Expected a standalone static method: {operation.__qualname__}")
    declaration = ast.get_source_segment(source, node)
    if declaration is None:
        raise ValueError(f"Missing source for {operation.__qualname__}")
    return declaration


def render_project(root: Path, name: str, plan: ProjectPlan) -> None:
    """Render query modules, operations, the entry point, and project files from the plan."""
    env = Environment(
        loader=FileSystemLoader(TEMPLATES), undefined=StrictUndefined, keep_trailing_newline=True
    )
    env.filters["repr"] = repr

    def render(file: str, template: str | None = None, **context: object) -> None:
        """Render one Jinja template to a UTF-8 file with a trailing newline."""
        content = env.get_template((template or file) + ".j2").render(**context)
        (root / file).write_bytes((content.rstrip() + "\n").encode("utf-8"))

    copy_scaffold(root)
    for helper in sorted(plan.query_helpers):
        shutil.copyfile(TEMPLATES / f"query_{helper}.py", root / f"query/{helper}.py")
    for query in plan.queries:
        render(f"query/{query.module}.py", "query_step.py", **query.template)
    render(
        "ops.py",
        sources=[declaration(fn) for fn in plan.operations.values()],
        mail=plan.mail,
        history=plan.history,
        csr=plan.csr,
        report=plan.report,
        mms=plan.mms,
    )
    if plan.stubs:
        render("legacy_win.py", stubs=plan.stubs)
    if plan.assets:
        (root / "templates").mkdir()
        for filename, body in plan.assets.items():
            (root / "templates" / filename).write_text(body, encoding="utf-8")
    render(
        "main.py",
        name=name,
        workflow=plan.workflow,
        job_start_gmt=plan.job_start_gmt,
        imports=sorted(plan.imports),
        mail=plan.mail,
        files=plan.files,
        history=plan.history,
        defaults=plan.defaults,
        candidates=plan.candidates,
    )
    render(
        "requirements.txt",
        html="html_report" in plan.operations,
        excel=any(
            "read_excel(" in script or "to_excel(" in script for script in plan.assets.values()
        ),
    )
    render("dockerfile", legacy=plan.stubs, assets=plan.assets)
    stages = [(q.module, q.entrypoint, q.engine) for q in plan.queries]
    render(
        "README.md",
        name=name,
        stages=stages,
        notes=list(dict.fromkeys(plan.notes)),
        csr=plan.csr,
        mms=plan.mms,
    )


def check_declarations(tree: ast.Module) -> None:
    """Reject duplicate top-level function names in the generated operations module."""
    names = set()
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        if node.name in names:
            raise ValueError(f"Repeated function in ops.py: {node.name}")
        names.add(node.name)


def validate(root: Path) -> None:
    """Parse generated Python and run Ruff import fixes and formatting."""
    for file in root.rglob("*.py"):
        tree = ast.parse(file.read_text(encoding="utf-8"), filename=file.name)
        if file == root / "ops.py":
            check_declarations(tree)
    ruff = [sys.executable, "-m", "ruff"]
    flags = [
        "--isolated",
        "--target-version",
        "py38",
        "--no-cache",
        "--quiet",
        "--line-length",
        "100",
        "--config",
        "src=[]",
    ]
    # Keep external Python assets and static templates out of import rewriting.
    targets = ["main.py", "ops.py", "query"]
    subprocess.run(
        [*ruff, "check", *flags, "--select", "I,UP034", "--fix", *targets], cwd=root, check=True
    )
    subprocess.run([*ruff, "format", *flags, "."], cwd=root, check=True)


def generate(root: Path, name: str, plan: ProjectPlan) -> None:
    """Render and validate a project before its staging directory is published."""
    render_project(root, name, plan)
    validate(root)
