"""Convert a native workflow or an exported SPFSQL file into a SOIMS project."""

import tempfile
from pathlib import Path

from .generator import generate
from .normalizer import identifier, normalize
from .parser import parse
from .vg2_bridge import read_text, transcribe


def convert_file(input_path, output_dir=None, script_name=None) -> Path:
    source = Path(input_path).resolve(strict=True)
    name = identifier(script_name or source.stem).upper()
    if not name.startswith("NGICMPCS_"):
        name = "NGICMPCS_" + name.removeprefix("ICMPCS_")
    target = Path(output_dir).absolute() if output_dir else source.with_name(name)
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise FileExistsError(f"Output is not an empty directory: {target}")
    match source.suffix.lower():
        case ".vg2":
            text, names = transcribe(source)
        case ".txt":
            text, names = read_text(source), {}
        case _:
            raise ValueError("Choose a .vg2 or exported .txt file")
    tasks = normalize(parse(text), names)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        project = Path(folder) / "project"
        generate(project, name, tasks)
        if target.exists():
            target.rmdir()  # Only an empty destination may be replaced.
        project.rename(target)
    return target
