"""Unit tests for Windows atomic .exe self-updater and %LOCALAPPDATA% trampoline."""

from __future__ import annotations

import hashlib
import io
import json
import os
import signal
from pathlib import Path
from typing import Any

import pytest

from vg2c_client.transport import HttpResponse
from vg2c_client.updater import (
    UpdateError,
    apply_update_if_needed,
    cleanup_stale_updates,
    install_exe_bytes,
    is_local_writable_dir,
    maybe_run_cached_trampoline,
)


def _fake_pe(tag: bytes) -> tuple[bytes, str]:
    payload = b"MZ\x90\x00" + tag
    return payload, hashlib.sha256(payload).hexdigest()


def test_trampoline_delegates_when_cached_exe_is_newer(tmp_path: Path) -> None:
    origin_dir = tmp_path / "share"
    origin_dir.mkdir()
    origin_exe = origin_dir / "vg2c.exe"
    origin_exe.write_bytes(b"MZ-old")

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    new_bytes, new_sha = _fake_pe(b"v2.0.0-binary")
    cached_exe = cache_dir / f"vg2c-{new_sha[:12]}.exe"
    cached_exe.write_bytes(new_bytes)
    (cache_dir / "current.json").write_text(
        json.dumps({"path": str(cached_exe), "version": "2.0.0", "sha256": new_sha}),
        encoding="utf-8",
    )

    spawned: list[tuple[list[str], dict[str, str]]] = []
    orig_sigint = signal.getsignal(signal.SIGINT)

    def fake_spawner(cmd: list[str], *, env: dict[str, str]) -> int:
        # Parent SIGINT should be ignored while child runs
        assert signal.getsignal(signal.SIGINT) == signal.SIG_IGN
        spawned.append((cmd, env))
        return 0

    rc = maybe_run_cached_trampoline(
        ["input.vg2", "--future-flag"],
        frozen=True,
        exe_path=origin_exe,
        cache_dir=cache_dir,
        current_version="1.0.0",
        env={"_MEIPASS2": r"C:\Temp\_MEI1234", "EXISTING": "keep"},
        spawner=fake_spawner,
    )

    assert rc == 0
    assert signal.getsignal(signal.SIGINT) == orig_sigint
    assert len(spawned) == 1
    cmd, child_env = spawned[0]
    assert cmd == [str(cached_exe), "input.vg2", "--future-flag"]
    assert child_env["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    assert "_MEIPASS2" not in child_env
    assert child_env["VG2C_SKIP_UPDATE"] == "1"
    assert Path(child_env["VG2C_ORIGIN_DIR"]) == origin_dir.resolve()

    # Loop guard prevents infinite recursion in child
    assert (
        maybe_run_cached_trampoline(
            ["input.vg2"],
            frozen=True,
            exe_path=origin_exe,
            cache_dir=cache_dir,
            current_version="1.0.0",
            env=child_env,
            spawner=fake_spawner,
        )
        is None
    )


def test_inplace_atomic_swap_with_permission_retry(tmp_path: Path) -> None:
    old_bytes, _ = _fake_pe(b"v1.0.0")
    new_bytes, new_sha = _fake_pe(b"v1.1.0")
    exe_path = tmp_path / "vg2c.exe"
    exe_path.write_bytes(old_bytes)
    cache_dir = tmp_path / "cache"

    sleeps: list[float] = []
    attempts = {"count": 0}
    real_replace = os.replace

    def flaky_replace(src: Path, dst: Path) -> None:
        attempts["count"] += 1
        if attempts["count"] <= 3:
            raise PermissionError("Simulated Windows Defender scan lock")
        real_replace(src, dst)

    manifest = {
        "wrapper_version": "1.1.0",
        "min_wrapper_version": "1.0.0",
        "exe_available": True,
        "exe_sha256": new_sha,
        "endpoints": {"exe": "/api/client/vg2c.exe"},
    }

    def fake_http(
        method: str, url: str, _headers: Any, _body: bytes | None, _timeout: float
    ) -> HttpResponse:
        assert method == "GET"
        assert url == "http://vg2c.local/api/client/vg2c.exe"
        return HttpResponse(status=200, headers={}, body=new_bytes)

    spawned_cmds: list[list[str]] = []

    rc = apply_update_if_needed(
        manifest,
        server_url="http://vg2c.local",
        headers={},
        argv=["--yes"],
        frozen=True,
        exe_path=exe_path,
        cache_dir=cache_dir,
        current_version="1.0.0",
        env={},
        http_send=fake_http,
        spawner=lambda cmd, env: (spawned_cmds.append(cmd) or 7),
        drive_type_fn=lambda _root: 3,  # DRIVE_FIXED
        replace_fn=flaky_replace,
        sleep_fn=sleeps.append,
    )

    assert rc == 7
    assert sleeps == [0.15, 0.15, 0.15]
    assert exe_path.read_bytes() == new_bytes
    assert (tmp_path / f"vg2c.exe.old.{os.getpid()}").read_bytes() == old_bytes
    assert spawned_cmds == [[str(exe_path), "--yes"]]


def test_rollback_restores_original_exe_when_second_swap_fails(tmp_path: Path) -> None:
    old_bytes, _ = _fake_pe(b"stable-v1")
    new_bytes, new_sha = _fake_pe(b"broken-swap-v2")
    exe_path = tmp_path / "vg2c.exe"
    exe_path.write_bytes(old_bytes)

    real_replace = os.replace

    def fail_on_tmp_to_exe(src: Path, dst: Path) -> None:
        if ".tmp." in src.name and dst == exe_path:
            raise OSError("Simulated disk/AV error during tmp->exe move")
        real_replace(src, dst)

    with pytest.raises(UpdateError):
        install_exe_bytes(
            new_bytes,
            new_sha,
            "2.0.0",
            exe_path=exe_path,
            cache_dir=tmp_path / "cache",
            pid=999,
            drive_type_fn=lambda _root: 3,
            replace_fn=fail_on_tmp_to_exe,
            sleep_fn=lambda _s: None,
        )

    assert exe_path.read_bytes() == old_bytes
    assert not (tmp_path / "vg2c.exe.tmp.999").exists()


def test_rejects_non_mz_or_bad_sha256_and_mandatory_min_version(tmp_path: Path) -> None:
    old_bytes, _ = _fake_pe(b"v1.0")
    exe_path = tmp_path / "vg2c.exe"
    exe_path.write_bytes(old_bytes)

    html_login = b"<html><body>SSO Login Proxy</body></html>"
    html_sha = hashlib.sha256(html_login).hexdigest()

    stderr = io.StringIO()
    rc = apply_update_if_needed(
        {
            "wrapper_version": "2.0.0",
            "min_wrapper_version": "2.0.0",
            "exe_available": True,
            "exe_sha256": html_sha,
        },
        server_url="http://vg2c.local",
        headers={},
        argv=[],
        frozen=True,
        exe_path=exe_path,
        cache_dir=tmp_path / "cache",
        current_version="1.0.0",
        env={},
        http_send=lambda *_: HttpResponse(status=200, headers={}, body=html_login),
        stderr=stderr,
    )

    assert rc == 2
    assert "MZ" in stderr.getvalue()
    assert exe_path.read_bytes() == old_bytes


def test_network_drive_and_unc_fallback_to_localappdata_cache(tmp_path: Path) -> None:
    assert not is_local_writable_dir(Path(r"\\fileserver\tools\vg2c"))

    share_dir = tmp_path / "mapped_z"
    share_dir.mkdir()
    share_exe = share_dir / "vg2c.exe"
    old_bytes, _ = _fake_pe(b"v1.0")
    share_exe.write_bytes(old_bytes)

    new_bytes, new_sha = _fake_pe(b"v2.1")
    cache_dir = tmp_path / "localappdata" / "vg2c" / "bin"

    # DRIVE_REMOTE == 4 forces cache fallback without touching share_exe
    target = install_exe_bytes(
        new_bytes,
        new_sha,
        "2.1.0",
        exe_path=share_exe,
        cache_dir=cache_dir,
        pid=1234,
        drive_type_fn=lambda _root: 4,
    )

    assert share_exe.read_bytes() == old_bytes
    assert target == cache_dir / f"vg2c-{new_sha[:12]}.exe"
    assert target.read_bytes() == new_bytes

    meta = json.loads((cache_dir / "current.json").read_text(encoding="utf-8"))
    assert meta == {
        "path": str(target),
        "version": "2.1.0",
        "sha256": new_sha,
    }

    # Add stale files and verify cleanup_stale_updates preserves active cached exe
    stale_old = share_dir / "vg2c.exe.old.555"
    stale_old.write_bytes(b"old")
    stale_cached = cache_dir / "vg2c-000000000000.exe"
    stale_cached.write_bytes(b"MZ-stale")

    cleanup_stale_updates(share_exe, cache_dir=cache_dir)
    assert not stale_old.exists()
    assert not stale_cached.exists()
    assert target.exists()
