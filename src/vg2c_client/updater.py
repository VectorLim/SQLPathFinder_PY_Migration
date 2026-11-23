"""Windows-safe atomic .exe self-updater and %LOCALAPPDATA% trampoline."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

from vg2c_client.config import WRAPPER_VERSION
from vg2c_client.transport import HttpSend, TransportError, download_exe, endpoint_path


class UpdateError(RuntimeError):
    """Raised when downloading, verifying, or applying a wrapper update fails."""


def _parse_version(version_str: str) -> tuple[int, ...]:
    nums = [int(m) for m in re.findall(r"\d+", version_str)]
    return tuple(nums) if nums else (0,)


def is_version_older(current: str, target: str) -> bool:
    return _parse_version(current) < _parse_version(target)


def default_cache_dir(env: Mapping[str, str] | None = None) -> Path:
    env_map = os.environ if env is None else env
    local_app = env_map.get("LOCALAPPDATA", "").strip()
    base = Path(local_app) if local_app else (Path.home() / ".cache")
    return base / "vg2c" / "bin"


def _file_sha256_and_magic(path: Path) -> tuple[bytes, str]:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        first = fh.read(65536)
        digest.update(first)
        while chunk := fh.read(65536):
            digest.update(chunk)
    return first[:2], digest.hexdigest().lower()


def verify_pe_and_sha256(data: bytes, expected_sha256: str) -> str:
    if len(data) < 2 or data[:2] != b"MZ":
        raise UpdateError("Invalid executable payload: missing PE 'MZ' header.")
    actual = hashlib.sha256(data).hexdigest().lower()
    expected = expected_sha256.strip().lower()
    if actual != expected:
        raise UpdateError(f"Executable SHA-256 mismatch (expected {expected}, got {actual}).")
    return actual


def is_local_writable_dir(
    directory: Path,
    *,
    drive_type_fn: Callable[[str], int] | None = None,
) -> bool:
    raw = str(directory)
    if raw.startswith(("\\\\", "//")) or directory.drive.startswith("\\\\"):
        return False

    if drive_type_fn is not None:
        root = f"{directory.drive}\\" if directory.drive else raw
        if drive_type_fn(root) == 4:
            return False
    elif sys.platform == "win32" and directory.drive:
        import ctypes

        k32 = ctypes.WinDLL("kernel32")
        if int(k32.GetDriveTypeW(f"{directory.drive}\\")) == 4:
            return False

    if not directory.is_dir():
        return False

    try:
        with tempfile.NamedTemporaryFile(
            dir=directory, prefix=".vg2c-probe-", delete=True
        ) as probe:
            probe.write(b"1")
            probe.flush()
        return True
    except OSError:
        return False


def replace_with_retry(
    src: Path,
    dst: Path,
    *,
    retries: int = 5,
    delay_s: float = 0.15,
    replace_fn: Callable[[Path, Path], None] = os.replace,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    for attempt in range(retries + 1):
        try:
            replace_fn(src, dst)
            return
        except PermissionError:
            if attempt >= retries:
                raise
            sleep_fn(delay_s)


def reexec_exe(
    target_exe: Path,
    argv: Sequence[str],
    *,
    origin_exe: Path | None = None,
    env: Mapping[str, str] | None = None,
    spawner: Callable[..., int] = subprocess.call,
) -> int:
    child_env = dict(os.environ if env is None else env)
    child_env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    child_env.pop("_MEIPASS2", None)
    child_env["VG2C_SKIP_UPDATE"] = "1"
    if origin_exe is not None:
        child_env.setdefault("VG2C_ORIGIN_DIR", str(origin_exe.resolve().parent))

    prev_handler: Any = None
    sigint_masked = False
    with contextlib.suppress(ValueError):
        prev_handler = signal.getsignal(signal.SIGINT)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        sigint_masked = True

    try:
        return int(spawner([str(target_exe), *argv], env=child_env))
    finally:
        if sigint_masked:
            signal.signal(signal.SIGINT, prev_handler)


def maybe_run_cached_trampoline(
    argv: Sequence[str],
    *,
    frozen: bool | None = None,
    exe_path: Path | None = None,
    cache_dir: Path | None = None,
    current_version: str = WRAPPER_VERSION,
    env: Mapping[str, str] | None = None,
    spawner: Callable[..., int] = subprocess.call,
) -> int | None:
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if not is_frozen:
        return None

    env_map = os.environ if env is None else env
    if env_map.get("VG2C_SKIP_UPDATE") == "1":
        return None
    if "--no-update" in argv or "--update" in argv:
        return None

    cdir = cache_dir if cache_dir is not None else default_cache_dir(env_map)
    current_meta = cdir / "current.json"
    if not current_meta.is_file():
        return None

    try:
        meta = json.loads(current_meta.read_text(encoding="utf-8"))
        cached_exe = Path(str(meta["path"]))
        cached_ver = str(meta["version"])
        cached_sha = str(meta["sha256"]).strip().lower()
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None

    if not is_version_older(current_version, cached_ver) or not cached_exe.is_file():
        return None

    active_exe = (exe_path if exe_path is not None else Path(sys.executable)).resolve()
    if active_exe == cached_exe.resolve():
        return None

    try:
        magic, actual_sha = _file_sha256_and_magic(cached_exe)
    except OSError:
        return None
    if magic != b"MZ" or actual_sha != cached_sha:
        return None

    return reexec_exe(cached_exe, argv, origin_exe=active_exe, env=env_map, spawner=spawner)


def cleanup_stale_updates(
    exe_path: Path | None = None,
    *,
    cache_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> None:
    active_exe = exe_path
    if active_exe is None and getattr(sys, "frozen", False):
        active_exe = Path(sys.executable)

    if active_exe is not None:
        prefix = f"{active_exe.name}.old."
        with contextlib.suppress(OSError):
            for entry in active_exe.parent.iterdir():
                if entry.name.startswith(prefix):
                    with contextlib.suppress(OSError):
                        entry.unlink(missing_ok=True)

    cdir = cache_dir if cache_dir is not None else default_cache_dir(env)
    if not cdir.is_dir():
        return

    keep_paths: set[Path] = set()
    if active_exe is not None:
        with contextlib.suppress(OSError):
            keep_paths.add(active_exe.resolve())

    current_meta = cdir / "current.json"
    if current_meta.is_file():
        with contextlib.suppress(OSError, json.JSONDecodeError):
            meta = json.loads(current_meta.read_text(encoding="utf-8"))
            if isinstance(meta, dict) and meta.get("path"):
                keep_paths.add(Path(str(meta["path"])).resolve())

    with contextlib.suppress(OSError):
        for entry in cdir.iterdir():
            if entry.name.startswith("vg2c-") and entry.suffix.lower() == ".exe":
                with contextlib.suppress(OSError):
                    if entry.resolve() not in keep_paths:
                        entry.unlink(missing_ok=True)


def _atomic_write_and_swap(
    target: Path,
    payload: bytes,
    *,
    pid: int,
    backup_old: bool = False,
    replace_fn: Callable[[Path, Path], None] = os.replace,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f"{target.name}.tmp.{pid}")
    old_path = target.with_name(f"{target.name}.old.{pid}")
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        moved_existing = False
        if backup_old and target.exists():
            replace_with_retry(target, old_path, replace_fn=replace_fn, sleep_fn=sleep_fn)
            moved_existing = True
        try:
            replace_with_retry(tmp_path, target, replace_fn=replace_fn, sleep_fn=sleep_fn)
        except Exception as exc:
            if moved_existing and old_path.exists():
                with contextlib.suppress(OSError):
                    replace_with_retry(
                        old_path, target, replace_fn=replace_fn, sleep_fn=sleep_fn
                    )
            if backup_old:
                raise UpdateError(f"Failed to swap updated executable: {exc}") from exc
            raise
    finally:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)


def install_exe_bytes(
    data: bytes,
    expected_sha256: str,
    target_version: str,
    *,
    exe_path: Path,
    cache_dir: Path,
    pid: int | None = None,
    drive_type_fn: Callable[[str], int] | None = None,
    replace_fn: Callable[[Path, Path], None] = os.replace,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Path:
    sha = verify_pe_and_sha256(data, expected_sha256)
    cur_pid = os.getpid() if pid is None else pid
    if is_local_writable_dir(exe_path.parent, drive_type_fn=drive_type_fn):
        _atomic_write_and_swap(
            exe_path,
            data,
            pid=cur_pid,
            backup_old=True,
            replace_fn=replace_fn,
            sleep_fn=sleep_fn,
        )
        return exe_path

    cached_exe = cache_dir / f"vg2c-{sha[:12]}.exe"
    _atomic_write_and_swap(
        cached_exe, data, pid=cur_pid, replace_fn=replace_fn, sleep_fn=sleep_fn
    )
    meta_bytes = (
        json.dumps(
            {"path": str(cached_exe), "version": target_version, "sha256": sha},
            indent=2,
        )
        + "\n"
    ).encode("utf-8")
    _atomic_write_and_swap(
        cache_dir / "current.json",
        meta_bytes,
        pid=cur_pid,
        replace_fn=replace_fn,
        sleep_fn=sleep_fn,
    )
    return cached_exe


def apply_update_if_needed(
    manifest: Mapping[str, Any],
    *,
    server_url: str,
    headers: Mapping[str, str],
    argv: Sequence[str],
    force_update: bool = False,
    no_update: bool = False,
    reexec_after_update: bool = True,
    frozen: bool | None = None,
    exe_path: Path | None = None,
    cache_dir: Path | None = None,
    current_version: str = WRAPPER_VERSION,
    env: Mapping[str, str] | None = None,
    http_send: HttpSend | None = None,
    spawner: Callable[..., int] = subprocess.call,
    drive_type_fn: Callable[[str], int] | None = None,
    replace_fn: Callable[[Path, Path], None] = os.replace,
    sleep_fn: Callable[[float], None] = time.sleep,
    stdout: TextIO = sys.stdout,
    stderr: TextIO = sys.stderr,
) -> int | None:
    env_map = os.environ if env is None else env
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    server_ver = str(manifest.get("wrapper_version") or current_version)
    min_ver = str(manifest.get("min_wrapper_version") or "0.0.0")
    exe_available = bool(manifest.get("exe_available"))
    exe_sha = str(manifest.get("exe_sha256") or "").strip().lower()
    mandatory = is_version_older(current_version, min_ver)
    newer_available = is_version_older(current_version, server_ver)

    skip_env = env_map.get("VG2C_SKIP_UPDATE") == "1"
    can_update = is_frozen and not no_update and (force_update or not skip_env)

    if not force_update and not mandatory and not (can_update and newer_available):
        return None

    active_exe = exe_path if exe_path is not None else Path(sys.executable)
    cdir = cache_dir if cache_dir is not None else default_cache_dir(env_map)

    if force_update and not is_frozen and exe_path is None:
        print(
            "Self-update applies only to frozen vg2c.exe builds.",
            file=stdout,
        )
        return 0 if not reexec_after_update else None

    if not can_update:
        if mandatory:
            print(
                f"ERROR: vg2c wrapper {current_version} is older than required "
                f"minimum {min_ver}. Please update vg2c.exe from {server_url}.",
                file=stderr,
            )
            return 2
        return None

    if not exe_available or not exe_sha:
        if mandatory:
            print(
                f"ERROR: vg2c wrapper {current_version} is below minimum {min_ver}, "
                "and no updated vg2c.exe is published on the server.",
                file=stderr,
            )
            return 2
        if force_update and not reexec_after_update:
            print("No vg2c.exe update package is published on the server.", file=stdout)
            return 0
        return None

    if active_exe.is_file():
        with contextlib.suppress(OSError):
            _, cur_sha = _file_sha256_and_magic(active_exe)
            if cur_sha == exe_sha and not mandatory:
                if force_update and not reexec_after_update:
                    print(f"vg2c wrapper is already up to date ({server_ver}).", file=stdout)
                    return 0
                return None

    exe_ep = endpoint_path(manifest, "exe", "/api/client/vg2c.exe")
    try:
        payload = download_exe(server_url, headers, exe_ep, http_send=http_send)
        target_exe = install_exe_bytes(
            payload,
            exe_sha,
            server_ver,
            exe_path=active_exe,
            cache_dir=cdir,
            drive_type_fn=drive_type_fn,
            replace_fn=replace_fn,
            sleep_fn=sleep_fn,
        )
    except (TransportError, UpdateError, OSError) as exc:
        if mandatory or (force_update and not reexec_after_update):
            print(f"ERROR: wrapper update failed: {exc}", file=stderr)
            return 2 if mandatory else 1
        print(f"Warning: wrapper auto-update skipped ({exc}).", file=stderr)
        return None

    if not reexec_after_update:
        print(f"Updated vg2c wrapper to {server_ver} ({target_exe}).", file=stdout)
        return 0

    forward_argv = [a for a in argv if a != "--update"]
    return reexec_exe(
        target_exe, forward_argv, origin_exe=active_exe, env=env_map, spawner=spawner
    )
