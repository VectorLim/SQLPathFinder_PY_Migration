"""Use the installed schemas for transcription only. Never request /RUN."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path


def step_names(text: str) -> dict[str, str]:
    """Match enabled calls to their embedded output, independent of definition order."""
    root, *parts = re.split(r"(?im)^/EMBED=VG2;([^\r\n]+)", text)
    bodies = dict(zip(parts[::2], parts[1::2]))
    names = {}
    pending = [root]
    visited = set()
    while pending:
        for name in re.findall(r"(?i)U->Pre/Post Query:Y\{([^}]+)\}", pending.pop()):
            if name in visited:
                continue
            visited.add(name)
            body = bodies.get(name, "")
            pending.append(body)
            output = re.search(r'(?im)^"EXCEL:","([^"]+)"', body)
            if output and output[1] != "No":
                names[output[1].lower()] = name
            for match in re.finditer(r"(?i)U->(CSR|MMSWF)-Input:Y", body):
                names["result_" if match[1].upper() == "CSR" else "spfmmstmp.csv"] = name
    return names


def executable() -> Path:
    """Locate the installed SQLPathFinder executable or raise if it is unavailable."""
    home = Path(os.getenv("SQLPATHFINDER_HOME") or Path.home() / "My Programs/SQLPathFinder3")
    exe = (home / "sqlpathfinder3.exe").resolve()
    if not exe.is_file():
        raise FileNotFoundError(
            "sqlpathfinder3.exe missing. Set SQLPATHFINDER_HOME or use a .txt export."
        )
    return exe


def transcribe(source: Path) -> bytes:
    """Export a native workflow through /SPFSQL and return the nonempty export bytes."""
    exe = executable()
    with tempfile.TemporaryDirectory() as folder:
        output = Path(folder) / "workflow.txt"
        subprocess.run(
            [str(exe), str(source.resolve()), f"/SPFSQL={output}"],
            cwd=exe.parent,
            check=True,
            timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if not output.is_file() or not output.stat().st_size:
            raise ValueError("SQLPathFinder did not produce a nonempty /SPFSQL export")
        return output.read_bytes()
