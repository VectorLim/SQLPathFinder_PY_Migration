"""Convert a native workflow or an exported SPFSQL file into a SOIMS project."""

from __future__ import annotations

import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .generator import generate
from .planner import plan_workflow
from .source import load
from .workflow.model import identifier
from .workflow.reader import normalize


def convert_file(
    input_path: str | Path, output_dir: str | Path | None = None, script_name: str | None = None
) -> Path:
    """Compile a workflow, publish the validated project, and return its destination."""
    source = Path(input_path).resolve(strict=True)
    name = identifier(script_name or source.stem).upper()
    if not name.startswith("NGICMPCS_"):
        name = "NGICMPCS_" + (name[7:] if name.startswith("ICMPCS_") else name)
    target = Path(output_dir).absolute() if output_dir else source.with_name(name)
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise FileExistsError(f"Output is not an empty directory: {target}")
    tasks, names = load(source)
    workflow = normalize(tasks, names)
    plan = plan_workflow(workflow)
    with destination(target) as project:
        generate(project, name, plan)
    return target


@contextmanager
def destination(target: Path) -> Iterator[Path]:
    """Publish only after generation and validation succeed."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        project = Path(folder) / "project"
        yield project
        if target.exists():
            target.rmdir()  # Only an empty destination may be replaced.
        project.rename(target)
