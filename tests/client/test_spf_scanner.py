"""Unit tests for SQLPathFinder3.exe open-file discovery in vg2c_client.spf_scanner."""

from __future__ import annotations

import sys
from pathlib import Path

from vg2c_client.spf_scanner import (
    DEFAULT_SPF_EXTENSIONS,
    SpfWindowSnapshot,
    list_open_spf_files,
    resolve_spf_path,
)


def test_non_windows_returns_empty_without_win32_calls(monkeypatch) -> None:
    assert DEFAULT_SPF_EXTENSIONS == (".vg2", ".txt", ".vgq", ".vge", ".vgec", ".spf")
    monkeypatch.setattr(sys, "platform", "linux")
    assert list_open_spf_files() == []


def test_parses_mdi_parent_children_modals_and_skips_scratch(tmp_path: Path) -> None:
    spf_dir = tmp_path / "spf_queries"
    spf_dir.mkdir()
    f_vg2 = spf_dir / "yield_report.vg2"
    f_txt = spf_dir / "legacy_lot.txt"
    f_child = spf_dir / "hidden_child.vgq"
    f_spf = spf_dir / "nightly_batch.spf"
    f_ed = spf_dir / "helper.spfsql"
    for f in (f_vg2, f_txt, f_child, f_spf, f_ed):
        f.write_text("-- sample", encoding="utf-8")

    windows = [
        # Non-SPF process should be ignored even if title looks similar
        SpfWindowSnapshot(
            pid=11,
            exe=r"C:\Windows\System32\notepad.exe",
            args=[],
            title="SQLPathFinder 3 (Main - 1) - [yield_report.vg2 (L0)]",
        ),
        # Maximized MDI child reflected in FrmMain title + unmaximized MDI children + scratch
        SpfWindowSnapshot(
            pid=100,
            exe=r"C:\SPF\SQLPathFinder3.exe",
            args=[],
            title="SQLPathFinder 3 (Main - 42) - [yield_report.vg2 (L0)]",
            children=[
                "yield_report.vg2 (L0)",  # duplicate of parent title -> deduplicated
                "legacy_lot.txt (L0)",
                "hidden_child.vgq (L0)",
                "sub_query.vg2 (L1)",  # L1 sub-query ignored
                "SQLBUILD1.VG2 (L0)",  # scratch ignored
                "tmp_42.vg2 (L0)",  # temp ignored
                "42.vg2 (L0)",  # numeric cache ignored
                "untitled (L0)",  # untitled ignored
            ],
        ),
        # Modal MultiQuery window
        SpfWindowSnapshot(
            pid=100,
            exe=r"C:\SPF\SQLPathFinder3.exe",
            args=[],
            title="Process Multiple Queries - [nightly_batch.spf]",
        ),
        # Modal Editor window
        SpfWindowSnapshot(
            pid=100,
            exe=r"C:\SPF\SQLPathFinder3.exe",
            args=[],
            title="Editor - [helper.spfsql]",
        ),
    ]

    mru_map = {
        "vg2": [str(f_vg2)],
        "txt": [str(f_txt)],
        "vgq": [str(f_child)],
        "spf": [str(f_spf)],
        "spfsql": [str(f_ed)],
        "*": [],
    }

    found = list_open_spf_files(
        window_provider=lambda: windows,
        mru_provider=lambda ext: mru_map.get(ext, []),
        ini_provider=lambda _exe, _base: [],
        cwd=tmp_path,
    )

    by_name = {entry["basename"]: entry["paths"] for entry in found}
    assert list(by_name.keys()) == [
        "yield_report.vg2",
        "legacy_lot.txt",
        "hidden_child.vgq",
        "nightly_batch.spf",
        "helper.spfsql",
    ]
    assert Path(by_name["yield_report.vg2"][0]) == f_vg2
    assert Path(by_name["legacy_lot.txt"][0]) == f_txt
    assert Path(by_name["hidden_child.vgq"][0]) == f_child
    assert Path(by_name["nightly_batch.spf"][0]) == f_spf
    assert Path(by_name["helper.spfsql"][0]) == f_ed


def test_resolve_spf_path_cli_startdir_ini_and_cwd_fallbacks(tmp_path: Path) -> None:
    start_dir = tmp_path / "start"
    ini_dir = tmp_path / "ini_work"
    cwd_dir = tmp_path / "cwd_work"
    for d in (start_dir, ini_dir, cwd_dir):
        d.mkdir()

    cli_file = start_dir / "from_cli.vg2"
    cli_file.write_text("cli", encoding="utf-8")

    ini_file = ini_dir / "from_ini.vg2"
    ini_file.write_text("ini", encoding="utf-8")

    cwd_file = cwd_dir / "from_cwd.txt"
    cwd_file.write_text("cwd", encoding="utf-8")

    def _resolve(
        args: list[str], basename: str, ini_fn=lambda _exe, _base: []
    ) -> list[Path]:
        return [
            Path(p)
            for p in resolve_spf_path(
                r"C:\SPF\SQLPathFinder3.exe",
                args,
                basename,
                mru_provider=lambda _ext: [],
                ini_provider=ini_fn,
                cwd=cwd_dir,
            )
        ]

    # 1. CLI bare arg combined with /STARTDIR= wins immediately
    assert _resolve([f"/STARTDIR={start_dir}", "from_cli.vg2"], "from_cli.vg2") == [cli_file]

    # 2. INI fallback when CLI and ComDlg32 MRU have no match
    assert _resolve([], "from_ini.vg2", lambda _exe, base: [str(ini_dir / base)]) == [ini_file]

    # 3. Path.cwd() candidate fallback
    assert _resolve([], "from_cwd.txt") == [cwd_file]


def test_multi_pid_same_basename_and_extension_filter(tmp_path: Path) -> None:
    dir_a = tmp_path / "drive_a"
    dir_b = tmp_path / "drive_b"
    dir_a.mkdir()
    dir_b.mkdir()
    file_a = dir_a / "shared.vg2"
    file_b = dir_b / "shared.vg2"
    ed_file = dir_a / "notes.spfsql"
    file_a.write_text("A", encoding="utf-8")
    file_b.write_text("B", encoding="utf-8")
    ed_file.write_text("SQL", encoding="utf-8")

    windows = [
        {
            "pid": 201,
            "exe": r"C:\SPF\SQLPathFinder3.exe",
            "args": [str(file_a)],
            "title": "SQLPathFinder 3 (Main - 1) - [shared.vg2 (L0)]",
            "children": [],
        },
        {
            "pid": 202,
            "exe": r"C:\SPF\SQLPathFinder3.exe",
            "args": [str(file_b)],
            "title": "SQLPathFinder 3 (Main - 2) - [shared.vg2 (L0)]",
            "children": [],
        },
        {
            "pid": 202,
            "exe": r"C:\SPF\SQLPathFinder3.exe",
            "args": [str(ed_file)],
            "title": "Editor - [notes.spfsql]",
            "children": [],
        },
    ]

    found = list_open_spf_files(
        window_provider=lambda: windows,
        mru_provider=lambda _ext: [],
        ini_provider=lambda _exe, _base: [],
        cwd=tmp_path,
        allowed_extensions=[".vg2", ".txt"],
    )

    assert len(found) == 2
    assert Path(found[0]["paths"][0]) == file_a
    assert Path(found[1]["paths"][0]) == file_b


def test_live_win32_scanner_smoke() -> None:
    if sys.platform != "win32":
        return
    result = list_open_spf_files()
    assert isinstance(result, list)
    for item in result:
        assert "pid" in item and "basename" in item and "paths" in item
