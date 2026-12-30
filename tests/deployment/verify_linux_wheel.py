"""Exercise the installed wheel outside the checkout, without importing a generated app."""

import argparse
import ast
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZipFile


def verify(python, wheel):
    with ZipFile(wheel) as archive:
        assert "vg2c/templates/.github/agents/convert-to-ngicmpcs-reviewer.md" in archive.namelist()
        for member in (
            "emitters/translator.py",
            "emitters/files.py",
            "emitters/control.py",
            "generator.py",
            "source.py",
            "sql.py",
            "workflow/patterns.py",
            "templates/partials/report.py.j2",
        ):
            assert f"vg2c/{member}" in archive.namelist()
        for folder in ("generator", "source", "queries"):
            assert not any(name.startswith(f"vg2c/{folder}/") for name in archive.namelist())
        assert "vg2c/templates/ops.py.j2" in archive.namelist()
        assert "vg2c/templates/query_init.py" in archive.namelist()
        assert "vg2c/templates/aed.py" not in archive.namelist()
        assert not any(name.startswith("vg2c/runtime/") for name in archive.namelist())
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "sample.txt"
        source.write_text(
            "<OPTIONS>\n/ENGINE=SQLite\n/CSV=answer.csv\n</OPTIONS>\nSELECT 42\n"
            "<---- New Query ---->\n<OPTIONS>\n/UTILITIES=ZIP answer.csv answer.zip\n</OPTIONS>"
        )
        subprocess.run([python, "-I", "-m", "vg2c", str(source)], check=True, cwd=root)
        project = root / "NGICMPCS_SAMPLE"
        assert (project / "query/q01_answer.py").exists()
        assert "def zip_files(" in (project / "ops.py").read_text()
        assert " ops.py " in (project / "dockerfile").read_text()
        assert (project / "config/func.json").exists()
        assert len(list((project / ".github").rglob("*.md"))) == 4
        for path in project.rglob("*.py"):
            ast.parse(path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--python", required=True)
    cli.add_argument("--wheel", required=True)
    args = cli.parse_args()
    verify(args.python, args.wheel)
