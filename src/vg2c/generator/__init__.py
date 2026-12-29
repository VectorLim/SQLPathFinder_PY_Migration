"""Publish standalone Python projects from a translation plan."""

from pathlib import Path

from ..plan import ProjectPlan
from .renderer import render_project
from .validate import validate


def generate(root: Path, name: str, plan: ProjectPlan) -> None:
    render_project(root, name, plan)
    validate(root)
