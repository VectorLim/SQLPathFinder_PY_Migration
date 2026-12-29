import ast
import subprocess
import sys


def validate(root):
    for file in root.rglob("*.py"):
        ast.parse(file.read_text(encoding="utf-8"), filename=file.name)
    ruff = [sys.executable, "-m", "ruff"]
    flags = ["--isolated", "--no-cache", "--quiet", "--line-length", "100", "--config", "src=[]"]
    # Keep external Python assets and static templates out of import rewriting.
    targets = ["main.py", "ops.py", "query"]
    subprocess.run(
        [*ruff, "check", *flags, "--select", "I,UP034", "--fix", *targets], cwd=root, check=True
    )
    subprocess.run([*ruff, "format", *flags, "."], cwd=root, check=True)
