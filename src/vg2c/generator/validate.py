import ast
import subprocess
import sys
from pathlib import Path


def check_declarations(tree: ast.Module) -> None:
    names = set()
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        if node.name in names:
            raise ValueError(f"Repeated function in ops.py: {node.name}")
        names.add(node.name)


def validate(root: Path) -> None:
    for file in root.rglob("*.py"):
        tree = ast.parse(file.read_text(encoding="utf-8"), filename=file.name)
        if file == root / "ops.py":
            check_declarations(tree)
    ruff = [sys.executable, "-m", "ruff"]
    flags = ["--isolated", "--no-cache", "--quiet", "--line-length", "100", "--config", "src=[]"]
    # Keep external Python assets and static templates out of import rewriting.
    targets = ["main.py", "ops.py", "query"]
    subprocess.run(
        [*ruff, "check", *flags, "--select", "I,UP034", "--fix", *targets], cwd=root, check=True
    )
    subprocess.run([*ruff, "format", *flags, "."], cwd=root, check=True)
