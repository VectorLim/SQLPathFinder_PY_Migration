"""Publish standalone Python projects from a translation plan."""

from .renderer import render_project
from .validate import validate


def generate(root, name, plan):
    render_project(root, name, plan)
    validate(root)
