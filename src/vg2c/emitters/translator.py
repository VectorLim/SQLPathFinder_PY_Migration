"""Register concrete translators when their modules are imported."""

from __future__ import annotations

import inspect
from abc import ABC, abstractmethod
from typing import Any, ClassVar, Generic, TypeVar, Union

from ..context import WorkflowContext
from ..source import Task
from ..workflow.model import Action, Step

Node = TypeVar("Node", contravariant=True)
Kind = Union[str, type]


class Registry:
    """Map workflow node kinds to their concrete emitter classes."""

    def __init__(self) -> None:
        """Create an empty emitter registry."""
        self.handlers: dict[Kind, type[Translator[Any]]] = {}

    def register(self, translator: type[Translator[Any]]) -> None:
        """Register all of an emitter's aliases, rejecting duplicates before updating."""
        pending = {}
        for kind in translator.kinds:
            if kind in self.handlers or kind in pending:
                raise ValueError(f"Duplicate emitter for {kind}")
            pending[kind] = translator
        self.handlers.update(pending)

    def snapshot(self) -> Registry:
        """Copy the registrations for an independent workflow translation."""
        registry = Registry()
        registry.handlers = self.handlers.copy()
        return registry

    def emit(self, step: Step, ctx: WorkflowContext) -> None:
        """Dispatch a step or emit a legacy placeholder for an unsupported raw task."""
        kind = step.kind if isinstance(step, (Task, Action)) else type(step)
        if handler := self.handlers.get(kind):
            handler().emit(step, ctx)
        elif isinstance(step, Task):
            from .scripts import legacy

            legacy(ctx, step)
        else:
            raise ValueError(f"No emitter for {kind}")


DEFAULT = Registry()


class Translator(ABC, Generic[Node]):
    """Define the interface and import-time registration for workflow emitters."""

    kinds: ClassVar[tuple[Kind, ...]] = ()

    def __init_subclass__(cls, *, registry: Registry = DEFAULT, **kwargs: Any) -> None:
        """Register concrete subclasses that declare their own handled kinds."""
        super().__init_subclass__(**kwargs)
        # Helpers may inherit an implementation without claiming its aliases.
        if "kinds" in vars(cls) and not inspect.isabstract(cls):
            registry.register(cls)

    @abstractmethod
    def emit(self, task: Node, ctx: WorkflowContext) -> None:
        """Append Python statements for one node, preserving source order."""
