"""Render a fully planned project to its staging directory."""

import ast
import inspect
from textwrap import dedent

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from ..plan import ProjectPlan
from .scaffold import TEMPLATES, copy_scaffold


def declaration(function):
    """Emit the original signature and body without the class-only decorator."""
    source = dedent(inspect.getsource(function))
    [node] = ast.parse(source).body
    if not isinstance(node, ast.FunctionDef) or [ast.unparse(d) for d in node.decorator_list] != [
        "staticmethod"
    ]:
        raise ValueError(f"Expected a standalone static method: {function.__qualname__}")
    return ast.get_source_segment(source, node)


def render_project(root, name, plan: ProjectPlan):
    env = Environment(
        loader=FileSystemLoader(TEMPLATES), undefined=StrictUndefined, keep_trailing_newline=True
    )
    env.filters["repr"] = repr

    def render(file, template=None, **context):
        content = env.get_template((template or file) + ".j2").render(**context)
        (root / file).write_text(content.rstrip() + "\n", encoding="utf-8", newline="\n")

    copy_scaffold(root)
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
        imports=sorted(plan.imports),
        mail=plan.mail,
        files=plan.files,
        history=plan.history,
        defaults=plan.defaults,
        candidates=plan.candidates,
    )
    render("requirements.txt", html="html_report" in plan.operations)
    render("dockerfile", legacy=plan.stubs, assets=plan.assets)
    stages = [(q.module, q.function, q.engine) for q in plan.queries]
    render("README.md", name=name, stages=stages, notes=list(dict.fromkeys(plan.notes)))
