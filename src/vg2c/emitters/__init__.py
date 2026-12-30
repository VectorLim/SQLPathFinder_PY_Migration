"""Stateless emitters share only the context of the current conversion."""

from abc import ABC, abstractmethod
from typing import Generic, TypeVar

from ..context import WorkflowContext

Node = TypeVar("Node", contravariant=True)


class Translator(ABC, Generic[Node]):
    kinds: tuple[str | type, ...]

    @abstractmethod
    def emit(self, task: Node, ctx: WorkflowContext) -> None:
        """Append Python statements for one node, preserving source order."""
