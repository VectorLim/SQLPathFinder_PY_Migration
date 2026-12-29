"""Stateless emitters share only the context of the current conversion."""

from abc import ABC, abstractmethod

from .context import WorkflowContext


class Emitter(ABC):
    kinds: tuple[str | type, ...]

    @abstractmethod
    def emit(self, task, ctx: WorkflowContext) -> None:
        """Append Python statements for one node, preserving source order."""
