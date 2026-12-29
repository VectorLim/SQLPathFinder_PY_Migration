"""Structured control nodes own their source boundaries and Python statements."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol

from ..source.spfsql import Task
from ..workflow.model import Action, Stage, key
from .context import WorkflowContext
from .expressions import text


class Block(ABC):
    @abstractmethod
    def emit(self, ctx: WorkflowContext) -> None:
        """Write this block and its nested steps."""

    @abstractmethod
    def children(self) -> Iterator[Step]:
        """Yield nested steps in source order."""


Step = Task | Stage | Action | Block


class ReadBlock(Protocol):
    def __call__(
        self, inherited: dict[str, str], *expected: str
    ) -> tuple[list[Step], str | None]: ...


@dataclass(frozen=True)
class Comparison:
    left: str
    operator: str
    right: str
    row_file: str | None


@dataclass
class Conditional(Block):
    test: Comparison
    body: list[Step]
    otherwise: list[Step] | None = None
    connector: str | None = None
    second: Comparison | None = None

    operators = {
        "GT": ">",
        "GE": ">=",
        "LT": "<",
        "LE": "<=",
        "EQ": "==",
        "EQS": "==",
        "==": "==",
        "NES": "!=",
        "NE": "!=",
    }

    @classmethod
    def parse_test(cls, args: list[str], rows: dict[str, str]) -> Comparison:
        left, operator, right = args
        op = cls.operators.get(operator.upper())
        if not op:
            raise ValueError(f"Unsupported IF comparison {operator}")
        return Comparison(left, op, right, rows.get(left.lower()))

    @classmethod
    def read(cls, task: Task, rows: dict[str, str], read_block: ReadBlock) -> Conditional:
        args = task.args
        first = cls.parse_test(args[:3], rows)
        connector = second = None
        if len(args) > 3 and args[3].upper() in ("AND", "OR"):
            if len(args) < 7:
                raise ValueError("Missing second IF comparison")
            connector = args[3].lower()
            second = cls.parse_test(args[4:7], rows)
        body, end = read_block(rows, "ELSE", "END-IF")
        otherwise = read_block(rows, "END-IF")[0] if end == "ELSE" else None
        return cls(first, body, otherwise, connector, second)

    def children(self) -> Iterator[Step]:
        yield from self.body
        yield from self.otherwise or ()

    @staticmethod
    def comparison(ctx: WorkflowContext, test: Comparison) -> str:
        left, op, right = test.left, test.operator, test.right
        if test.row_file:
            frame = ctx.frame(test.row_file)
            if op == ">" and right == "0":
                return f"not {frame}.empty"
            return f"len({frame}) {op} {int(right)}"
        name = left.removeprefix("VAR(").removesuffix(")")
        value = text(name if "<<<" in name else f"<<<{name}>>>")
        return f"{value} {op} {text(right)}"

    def emit(self, ctx: WorkflowContext) -> None:
        expression = self.comparison(ctx, self.test)
        if self.second:
            right = self.comparison(ctx, self.second)
            expression = f"{expression} {self.connector} {right}"
        with ctx.block(f"if {expression}:"):
            ctx.emit_all(self.body)
        if self.otherwise is not None:
            with ctx.block("else:"):
                ctx.emit_all(self.otherwise)


@dataclass
class Loop(Block):
    source: str
    body: list[Step]

    site_inputs = {"configsets.csv", "configset.csv", "sites.csv", "site.csv", "macrotmp.csv"}

    @classmethod
    def read(cls, task: Task, rows: dict[str, str], read_block: ReadBlock) -> list[Step]:
        source = task.args[0]
        body, _ = read_block(rows, "END-MACRO")
        # SOIMS already invokes the workflow once per site.
        return body if key(source) in cls.site_inputs else [cls(source, body)]

    def children(self) -> Iterator[Step]:
        yield from self.body

    def emit(self, ctx: WorkflowContext) -> None:
        with ctx.block(f"for row in {ctx.frame(self.source)}.to_dict('records'):"):
            ctx.add("cfg = {**cfg, **row}")
            ctx.emit_all(self.body)
