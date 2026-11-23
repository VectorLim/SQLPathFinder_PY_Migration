"""Discover open SQLPathFinder3.exe files on Windows via stdlib ctypes & MRU."""

from __future__ import annotations

import configparser
import contextlib
import os
import re
import struct
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any

DEFAULT_SPF_EXTENSIONS = (".vg2", ".txt", ".vgq", ".vge", ".vgec", ".spf")

_Q_RE = re.compile(
    r"(?:^|\[)([^\[\]\r\n]+?\.(?:vg2|vgq|vge|vgec|txt))\s*\(L0\)", re.IGNORECASE
)
_MQ_RE = re.compile(r"^Process Multiple Queries - \[(.+?\.spf)\]$", re.IGNORECASE)
_ED_RE = re.compile(r"^Editor - \[(.+?\.(?:spfsql|va|txt))\]$", re.IGNORECASE)
_SKIP_RE = re.compile(
    r"^(?:sqlbuild\d*\.vg[2q]|(?:tmp_)?\d+\.vg2|untitled)$", re.IGNORECASE
)


@dataclass(frozen=True)
class SpfWindowSnapshot:
    pid: int
    exe: str
    args: Sequence[str]
    title: str
    children: Sequence[str] = ()


def _win_basename(path_str: str) -> str:
    return PureWindowsPath(path_str).name if "\\" in path_str else Path(path_str).name


def _win_dirname(path_str: str) -> str:
    return str(PureWindowsPath(path_str).parent) if "\\" in path_str else os.path.dirname(path_str)


def _comdlg_mru(ext: str) -> list[str]:
    if sys.platform != "win32":
        return []
    import ctypes
    import ctypes.wintypes as wt
    import winreg

    sh32 = ctypes.WinDLL("shell32")
    sh32.SHGetPathFromIDListW.argtypes = [wt.LPCVOID, wt.LPWSTR]
    sh32.SHGetPathFromIDListW.restype = wt.BOOL

    out: list[str] = []
    clean_ext = ext.lstrip(".")
    sub = (
        r"Software\Microsoft\Windows\CurrentVersion\Explorer"
        rf"\ComDlg32\OpenSavePidlMRU\{clean_ext}"
    )
    with contextlib.suppress(OSError), winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as key:
        order_raw, _ = winreg.QueryValueEx(key, "MRUListEx")
        for (idx,) in struct.iter_unpack("<I", order_raw):
            if idx == 0xFFFFFFFF:
                break
            blob, _ = winreg.QueryValueEx(key, str(idx))
            pbuf = ctypes.create_unicode_buffer(1024)
            cbuf = ctypes.create_string_buffer(blob, len(blob))
            if sh32.SHGetPathFromIDListW(cbuf, pbuf) and pbuf.value:
                out.append(pbuf.value)
    return out


def _read_ini(path: str) -> configparser.ConfigParser:
    cfg = configparser.ConfigParser(interpolation=None, strict=False)
    if path:
        with contextlib.suppress(OSError), open(path, encoding="latin-1") as fh:
            cfg.read_file(fh)
    return cfg


def _spf_ini_candidates(exe_path: str, basename: str) -> list[str]:
    exe_dir = _win_dirname(exe_path)
    user = os.environ.get("USERNAME", "")
    ini_path = ""
    cfg = _read_ini(os.path.join(exe_dir, "sqlpathfinder.ini"))

    if (
        sys.platform == "win32"
        and cfg.get("SQLPATHFINDER", "USE-REGISTRY", fallback="N").strip().upper() == "Y"
    ):
        import winreg

        with contextlib.suppress(OSError), winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"software\SQLPathFinder\WorkFolder"
        ) as key:
            wf, _ = winreg.QueryValueEx(key, "Path")
            ini_path = os.path.join(wf, f"SQLPathFinder_{user}.ini")

    if not ini_path:
        all_ini = os.path.join(exe_dir, "SQLPathFinder_All.ini")
        user_ini = os.path.join(exe_dir, f"SQLPathFinder_{user}.ini")
        ini_path = all_ini if os.path.isfile(all_ini) else user_ini

    ucfg = _read_ini(ini_path)
    cands = [ucfg.get("MRU List", f"MRUII_{i}", fallback="").strip() for i in range(1, 5)]
    for opt, fallback_dir in (
        ("SPF Working Directory II", r"%USERPROFILE%\SQLPathFinder_Data"),
        ("SPF Temp Directory", r"%LOCALAPPDATA%\Temp\SQLPathFinder_Temp"),
    ):
        raw = ucfg.get("Query Defaults", opt, fallback="NONE").strip()
        base_dir = os.path.expandvars(fallback_dir if raw.upper() in ("", "NONE") else raw)
        cands.append(os.path.join(base_dir, basename))
    return cands


def resolve_spf_path(
    exe_path: str,
    args: Sequence[str],
    basename: str,
    *,
    mru_provider: Callable[[str], Sequence[str]] | None = None,
    ini_provider: Callable[[str, str], Sequence[str]] | None = None,
    cwd: Path | None = None,
) -> list[str]:
    b_low = _win_basename(basename).lower()
    ext = os.path.splitext(b_low)[1].lstrip(".").lower()
    start_dir = next(
        (
            os.path.expandvars(a.split("=", 1)[1].strip('"'))
            for a in args
            if a.upper().startswith("/STARTDIR=")
        ),
        "",
    )
    seen_low: set[str] = set()

    def _match_candidates(raw_items: Iterable[str], *, allow_dir: bool) -> list[str]:
        hits: list[str] = []
        for raw in raw_items:
            if not raw:
                continue
            cand = os.path.expandvars(raw.strip('"'))
            if allow_dir and os.path.isdir(cand):
                cand = os.path.join(cand, basename)
            elif not allow_dir and "\\" not in cand and "/" not in cand and start_dir:
                cand = os.path.join(start_dir, cand)
            if _win_basename(cand).lower() == b_low and os.path.isfile(cand):
                norm = os.path.normpath(cand)
                key = norm.lower()
                if key not in seen_low:
                    seen_low.add(key)
                    hits.append(norm)
        return hits

    cli_hits = _match_candidates((a for a in args if not a.startswith("/")), allow_dir=False)
    if cli_hits:
        return cli_hits

    mru_fn = _comdlg_mru if mru_provider is None else mru_provider
    ini_fn = _spf_ini_candidates if ini_provider is None else ini_provider
    active_cwd = cwd if cwd is not None else Path.cwd()
    extra = ([os.path.join(start_dir, basename)] if start_dir else []) + [
        str(active_cwd / basename)
    ]
    return _match_candidates(
        [*mru_fn(ext), *mru_fn("*"), *ini_fn(exe_path, basename), *extra],
        allow_dir=True,
    )


def _win32_window_provider() -> list[SpfWindowSnapshot]:
    if sys.platform != "win32":
        return []
    import ctypes
    import ctypes.wintypes as wt

    u32 = ctypes.WinDLL("user32")
    k32 = ctypes.WinDLL("kernel32")
    sh32 = ctypes.WinDLL("shell32")
    ntdll = ctypes.WinDLL("ntdll")
    wndenumproc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    u32.EnumWindows.argtypes = [wndenumproc, wt.LPARAM]
    u32.EnumChildWindows.argtypes = [wt.HWND, wndenumproc, wt.LPARAM]
    u32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k32.OpenProcess.restype = wt.HANDLE
    k32.QueryFullProcessImageNameW.argtypes = [
        wt.HANDLE,
        wt.DWORD,
        wt.LPWSTR,
        ctypes.POINTER(wt.DWORD),
    ]
    k32.CloseHandle.argtypes = [wt.HANDLE]
    k32.LocalFree.argtypes = [wt.HLOCAL]
    ntdll.NtQueryInformationProcess.argtypes = [
        wt.HANDLE,
        wt.ULONG,
        wt.LPVOID,
        wt.ULONG,
        ctypes.POINTER(wt.ULONG),
    ]
    sh32.CommandLineToArgvW.argtypes = [wt.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    sh32.CommandLineToArgvW.restype = ctypes.POINTER(wt.LPWSTR)

    def _pid_info(pid: int) -> tuple[str, list[str]]:
        handle = k32.OpenProcess(0x1000, False, pid)
        if not handle:
            return "", []
        try:
            ebuf = ctypes.create_unicode_buffer(1024)
            esz = wt.DWORD(1024)
            ok = k32.QueryFullProcessImageNameW(handle, 0, ebuf, ctypes.byref(esz))
            exe = ebuf.value if ok else ""
            needed = wt.ULONG()
            ntdll.NtQueryInformationProcess(handle, 60, None, 0, ctypes.byref(needed))
            if needed.value:
                cbuf = ctypes.create_string_buffer(needed.value)
                if (
                    ntdll.NtQueryInformationProcess(
                        handle, 60, cbuf, needed.value, ctypes.byref(needed)
                    )
                    == 0
                ):
                    ulen = wt.USHORT.from_buffer(cbuf, 0).value
                    ptr = ctypes.c_void_p.from_buffer(cbuf, ctypes.sizeof(ctypes.c_void_p)).value
                    argc = ctypes.c_int()
                    argv_ptr = sh32.CommandLineToArgvW(
                        ctypes.wstring_at(ptr, ulen // 2), ctypes.byref(argc)
                    )
                    if argv_ptr:
                        try:
                            return exe, [argv_ptr[i] for i in range(1, argc.value)]
                        finally:
                            k32.LocalFree(argv_ptr)
            return exe, []
        finally:
            k32.CloseHandle(handle)

    def _wtext(hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(512)
        u32.GetWindowTextW(hwnd, buf, 512)
        return buf.value

    procs: dict[int, tuple[str, list[str]]] = {}
    snapshots: list[SpfWindowSnapshot] = []

    @wndenumproc
    def _top_cb(hwnd: int, _: int) -> bool:
        title = _wtext(hwnd)
        if not title:
            return True
        pid_dw = wt.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_dw))
        pid = int(pid_dw.value)
        exe, args = procs.setdefault(pid, _pid_info(pid))
        if _win_basename(exe).lower() != "sqlpathfinder3.exe":
            return True
        children: list[str] = []
        if title.startswith("SQLPathFinder"):

            @wndenumproc
            def _child_cb(chwnd: int, __: int) -> bool:
                ct = _wtext(chwnd)
                if ct:
                    children.append(ct)
                return True

            u32.EnumChildWindows(hwnd, _child_cb, 0)
        snapshots.append(
            SpfWindowSnapshot(
                pid=pid, exe=exe, args=args, title=title, children=children
            )
        )
        return True

    u32.EnumWindows(_top_cb, 0)
    return snapshots


def list_open_spf_files(
    *,
    window_provider: Callable[[], Iterable[SpfWindowSnapshot | Mapping[str, Any]]] | None = None,
    mru_provider: Callable[[str], Sequence[str]] | None = None,
    ini_provider: Callable[[str, str], Sequence[str]] | None = None,
    cwd: Path | None = None,
    allowed_extensions: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    provider = _win32_window_provider if window_provider is None else window_provider

    ext_filter: set[str] | None = None
    if allowed_extensions is not None:
        ext_filter = {
            f".{e.lstrip('.').lower()}" for e in allowed_extensions if e and e.strip(".")
        }

    found: list[dict[str, Any]] = []
    seen_pid_base: set[tuple[int, str]] = set()

    for item in provider():
        if isinstance(item, SpfWindowSnapshot):
            pid, exe, args, title, children = (
                item.pid,
                item.exe,
                item.args,
                item.title,
                item.children,
            )
        else:
            pid = int(item.get("pid", 0))
            exe = str(item.get("exe", ""))
            args = list(item.get("args", ()))
            title = str(item.get("title", ""))
            children = list(item.get("children", ()))

        if _win_basename(exe).lower() != "sqlpathfinder3.exe":
            continue

        names: list[str] = []
        for rx in (_Q_RE, _MQ_RE, _ED_RE):
            match = rx.search(title)
            if match:
                names.append(match.group(1).strip())
        if title.startswith("SQLPathFinder"):
            for child_title in children:
                cm = _Q_RE.search(child_title)
                if cm:
                    names.append(cm.group(1).strip())

        for base in names:
            b_only = _win_basename(base)
            b_low = b_only.lower()
            if _SKIP_RE.match(b_only):
                continue
            if ext_filter is not None and os.path.splitext(b_low)[1] not in ext_filter:
                continue
            if (pid, b_low) in seen_pid_base:
                continue
            seen_pid_base.add((pid, b_low))
            paths = resolve_spf_path(
                exe,
                args,
                b_only,
                mru_provider=mru_provider,
                ini_provider=ini_provider,
                cwd=cwd,
            )
            found.append({"pid": pid, "title": title, "basename": b_only, "paths": paths})

    return found
