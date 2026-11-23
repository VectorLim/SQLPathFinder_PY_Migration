"""PyInstaller and `python -m vg2c_client` entrypoint."""

from __future__ import annotations

from vg2c_client.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
