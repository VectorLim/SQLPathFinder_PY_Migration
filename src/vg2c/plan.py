"""The renderer consumes this plan without inspecting source tasks or emitter state."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, TypedDict

Operation = Callable[..., object]


class CsrSpec(TypedDict):
    """Supply the lot field, action method, and arguments for generated CSR processing."""

    lot: str
    method: str
    params: list[str]


class ReportSpec(TypedDict):
    """Supply the heading, introduction, and selected columns for the CSR report."""

    title: str
    intro: str
    columns: list[str]


@dataclass
class QueryModule:
    """Describe a generated query module and the values needed to render it."""

    module: str
    entrypoint: str
    engine: str
    template: dict[str, object]


@dataclass
class ProjectPlan:
    """Collect the workflow and dependencies needed to render a standalone project."""

    workflow: str = ""
    queries: list[QueryModule] = field(default_factory=list)
    imports: set[str] = field(default_factory=set)
    operations: dict[str, Operation] = field(default_factory=dict)
    assets: dict[str, str] = field(default_factory=dict)
    stubs: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    defaults: list[str] = field(default_factory=list)
    query_helpers: set[str] = field(default_factory=set)
    job_start_gmt: bool = False
    history: bool = False
    mail: bool = False
    files: bool = False
    candidates: str | None = None
    csr: CsrSpec | None = None
    mms: dict[str, str] | None = None
    report: ReportSpec | None = None
