"""The renderer consumes this plan without inspecting source tasks or emitter state."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, TypedDict

Operation = Callable[..., object]


class CsrSpec(TypedDict):
    lot: str
    method: str
    params: list[str]


class ReportSpec(TypedDict):
    title: str
    intro: str
    columns: list[str]


@dataclass
class QueryModule:
    module: str
    entrypoint: str
    engine: str
    template: dict[str, object]


@dataclass
class ProjectPlan:
    workflow: str = ""
    queries: list[QueryModule] = field(default_factory=list)
    imports: set[str] = field(default_factory=set)
    operations: dict[str, Operation] = field(default_factory=dict)
    assets: dict[str, str] = field(default_factory=dict)
    stubs: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    defaults: list[str] = field(default_factory=list)
    history: bool = False
    mail: bool = False
    files: bool = False
    candidates: str | None = None
    csr: CsrSpec | None = None
    mms: dict[str, str] | None = None
    report: ReportSpec | None = None
