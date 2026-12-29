"""Load both supported inputs through the same SPFSQL parser."""

from pathlib import Path

from .native import step_names, transcribe
from .spfsql import Task, parse
from .text import read_text


def load(source: Path) -> tuple[list[Task], dict[str, str]]:
    match source.suffix.lower():
        case ".vg2":
            return parse(transcribe(source)), step_names(read_text(source))
        case ".txt":
            return parse(read_text(source)), {}
        case _:
            raise ValueError("Choose a .vg2 or exported .txt file")
