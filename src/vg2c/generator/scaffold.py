import shutil
from pathlib import Path

TEMPLATES = Path(__file__).parents[1] / "templates"
STATIC = {
    "query_init.py": "query/__init__.py",
    "pylog.py": "pylog.py",
    "function.py": "function.py",
    "datasyncx.yaml": "datasyncx.yaml",
    "gitignore": ".gitignore",
    "dockerignore": ".dockerignore",
    "env.example": ".env",
}


def copy_scaffold(root: Path) -> None:
    root.mkdir()
    (root / "query").mkdir()
    for folder in ("config", ".github"):
        shutil.copytree(TEMPLATES / folder, root / folder)
    for source, target in STATIC.items():
        shutil.copyfile(TEMPLATES / source, root / target)
