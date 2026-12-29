"""The renderer consumes this plan without inspecting source tasks or emitter state."""

from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass
class QueryModule:
    module: str
    function: str
    engine: str
    template: dict


@dataclass
class ProjectPlan:
    workflow: str = ""
    queries: list[QueryModule] = field(default_factory=list)
    imports: set[str] = field(default_factory=set)
    operations: dict[str, Callable] = field(default_factory=dict)
    assets: dict[str, str] = field(default_factory=dict)
    stubs: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    defaults: list[str] = field(default_factory=list)
    history: bool = False
    mail: bool = False
    files: bool = False
    candidates: str | None = None
    csr: dict | None = None
    mms: dict | None = None
    report: dict | None = None
