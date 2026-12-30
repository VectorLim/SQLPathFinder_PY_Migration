from __future__ import annotations

import argparse
import subprocess
import sys

from . import convert_file


def choose_file() -> str:
    """Prompt for a workflow file and return an empty string if the picker is canceled."""
    import tkinter as tk
    from tkinter.filedialog import askopenfilename

    root = tk.Tk()
    root.withdraw()
    try:
        return (
            askopenfilename(title="Choose a workflow", filetypes=[("SQLPathFinder", "*.vg2 *.txt")])
            or ""
        )
    finally:
        root.destroy()


def main(argv: list[str] | None = None) -> int:
    """Convert the selected workflow, print its destination, and return a CLI exit code."""
    cli = argparse.ArgumentParser(description="Generate a standalone NG-ICMPCS SOIMS project.")
    cli.add_argument("input", nargs="?", help=".vg2 or exported .txt (opens picker if omitted)")
    cli.add_argument("-o", "--output-dir", help="Exact destination directory")
    cli.add_argument("--name", help="SOIMS script name")
    args = cli.parse_args(argv)
    try:
        source = args.input or choose_file()
        if source:
            print(convert_file(source, args.output_dir, args.name))
    except (OSError, ValueError, SyntaxError, subprocess.SubprocessError) as error:
        print(f"vg2c: {error}", file=sys.stderr)
        return 1
    return 0
