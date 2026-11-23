"""Stdlib import purity, config precedence, Zip-Slip safety, and CLI pass-through tests."""

from __future__ import annotations

import ast
import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from vg2c_client.cli import main as client_main
from vg2c_client.config import WRAPPER_VERSION, load_config
from vg2c_client.spf_scanner import SpfWindowSnapshot
from vg2c_client.transport import (
    HttpResponse,
    TransportError,
    download_and_extract_artifacts,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CLIENT_SRC = REPO_ROOT / "src" / "vg2c_client"


def _json_resp(payload: Any, status: int = 200) -> HttpResponse:
    return HttpResponse(status, {}, json.dumps(payload).encode("utf-8"))


def _make_zip(members: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_vg2c_client_uses_100_percent_python_stdlib_only() -> None:
    py_files = sorted(CLIENT_SRC.rglob("*.py"))
    assert py_files, "Expected vg2c_client source files"

    allowed = set(sys.stdlib_module_names) | {"vg2c_client", "__future__"}
    forbidden_seen: list[str] = []

    for path in py_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    if top not in allowed:
                        forbidden_seen.append(f"{path.name}:{alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".", 1)[0]
                if top not in allowed:
                    forbidden_seen.append(f"{path.name}:{node.module}")

    assert forbidden_seen == []


def test_isolated_subprocess_runs_without_vg2c_or_site_packages() -> None:
    guard_code = (
        "import importlib.abc, sys\n"
        "class BlockNonClient(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, fullname, path, target=None):\n"
        "        top = fullname.split('.', 1)[0]\n"
        "        if top in ('vg2c', 'vg2c_ui', 'fastapi', 'pydantic', 'pandas', 'datasyncx'):\n"
        "            raise ImportError(f'Forbidden import: {fullname}')\n"
        "        return None\n"
        "sys.meta_path.insert(0, BlockNonClient())\n"
        "from vg2c_client.cli import main\n"
        "raise SystemExit(main(['--wrapper-version']))\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [sys.executable, "-B", "-S", "-c", guard_code],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert f"vg2c-wrapper {WRAPPER_VERSION}" in proc.stdout


def test_config_resolution_priority_and_flag_passthrough(tmp_path: Path) -> None:
    exe_dir = tmp_path / "exe"
    appdata = tmp_path / "appdata"
    exe_dir.mkdir()
    (appdata / "vg2c").mkdir(parents=True)

    (exe_dir / "vg2c.json").write_text(
        json.dumps({"server_url": "http://sidecar:8765/", "headers": {"X-Org": "fab", "X-A": "1"}}),
        encoding="utf-8",
    )
    (appdata / "vg2c" / "config.json").write_text(
        json.dumps({"server_url": "http://usercfg:8765/", "headers": {"X-A": "2"}}),
        encoding="utf-8",
    )

    # 1. Sidecar beats user config; user header overrides sidecar header; token sets Bearer
    cfg1 = load_config(
        ["--future-opt", "val", "in_dir"],
        exe_dir=exe_dir,
        appdata_dir=appdata,
        env={"VG2C_AUTH_TOKEN": "tok-123"},
    )
    assert cfg1.server_url == "http://sidecar:8765"
    assert cfg1.headers == {
        "X-Org": "fab",
        "X-A": "2",
        "Authorization": "Bearer tok-123",
    }
    assert cfg1.pipeline_argv == ["--future-opt", "val", "in_dir"]

    # 2. Env beats sidecar; --server beats env
    cfg2 = load_config(
        ["--server=https://cli-host:9000/", "--no-update", "--", "--server", "kept"],
        exe_dir=exe_dir,
        appdata_dir=appdata,
        env={"VG2C_SERVER_URL": "http://env-host:8765"},
    )
    assert cfg2.server_url == "https://cli-host:9000"
    assert cfg2.no_update is True
    assert cfg2.pipeline_argv == ["--", "--server", "kept"]


def test_zip_slip_traversal_blocked_on_artifact_extract(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    for bad_name in (
        "outputs/0/../../escape.py",
        r"outputs\0\..\..\escape.py",
        "/etc/passwd",
        "C:/Windows/evil.dll",
        "unexpected/file.py",
    ):
        payload = _make_zip({bad_name: b"malicious"})
        with pytest.raises(TransportError):
            download_and_extract_artifacts(
                "http://vg2c.local",
                {},
                "tok123",
                slot_dirs={"0": out_dir},
                explicit_out_dir=None,
                cwd=tmp_path,
                http_send=lambda *_, body=payload: HttpResponse(200, {}, body),
            )
    assert list(out_dir.iterdir()) == []


def test_cli_merged_picker_passthrough_and_workbench_handoff(tmp_path: Path) -> None:
    spf_dir = tmp_path / "spf_drive"
    cwd_dir = tmp_path / "work"
    spf_dir.mkdir()
    cwd_dir.mkdir()
    spf_file = spf_dir / "open_query.vg2"
    cwd_file = cwd_dir / "local_batch.txt"
    spf_file.write_text("SPF_CONTENT", encoding="utf-8")
    cwd_file.write_text("CWD_CONTENT", encoding="utf-8")

    art_bytes = _make_zip(
        {
            "outputs/0/open_query/main.py": "print('spf')\n",
            "outputs/1/local_batch.py": "print('cwd')\n",
        }
    )

    seen_requests: list[tuple[str, str, bytes | None]] = []

    def fake_http(
        method: str, url: str, _headers: Any, body: bytes | None, _timeout: float
    ) -> HttpResponse:
        seen_requests.append((method, url, body))
        if url.endswith("/api/client/manifest"):
            return _json_resp(
                {
                    "schema_version": 6,
                    "app_version": "0.1.0",
                    "wrapper_version": "1.0.0",
                    "min_wrapper_version": "1.0.0",
                    "exe_available": False,
                    "exe_sha256": None,
                    "endpoints": {
                        "exe": "/api/client/vg2c.exe",
                        "plan": "/api/cli/plan",
                        "invoke": "/api/cli/invoke",
                        "artifacts": "/api/cli/artifacts",
                        "handoff": "/api/workspace/handoff",
                        "claim": "/api/workspace/claim",
                    },
                }
            )
        if url.endswith("/api/cli/plan"):
            req = json.loads((body or b"{}").decode())
            assert req["argv"] == ["--future-mode=strict"]
            return _json_resp(
                {
                    "action": "invoke",
                    "input_arg": None,
                    "output_arg": None,
                    "include_globs": ["*.txt", "*.vg2"],
                    "spf_extensions": [".vg2", ".txt"],
                    "recursive": False,
                    "prompt_select": True,
                    "allow_zero_inputs": False,
                }
            )
        if url.endswith("/api/cli/invoke"):
            assert body is not None
            with zipfile.ZipFile(io.BytesIO(body)) as zf:
                meta = json.loads(zf.read("_vg2c_request.json").decode())
                assert meta["argv"] == ["--future-mode=strict"]
                assert meta["items"] == [
                    {"slot": "0", "rel_path": "open_query.vg2"},
                    {"slot": "1", "rel_path": "local_batch.txt"},
                ]
                assert zf.read("inputs/0/open_query.vg2") == b"SPF_CONTENT"
                assert zf.read("inputs/1/local_batch.txt") == b"CWD_CONTENT"
            ndjson = "\n".join(
                [
                    json.dumps({"type": "heartbeat"}),
                    json.dumps({"type": "log", "level": "info", "message": "Compiling 2 files"}),
                    json.dumps(
                        {
                            "type": "diagnostic",
                            "level": "warning",
                            "code": "W001",
                            "message": "open_query.vg2: legacy alias",
                        }
                    ),
                    json.dumps(
                        {
                            "type": "done",
                            "exit_code": 0,
                            "succeeded": 2,
                            "failed": 0,
                            "artifact_token": "art999",
                        }
                    ),
                ]
            ).encode()
            return HttpResponse(200, {}, ndjson)
        if url.endswith("/api/cli/artifacts/art999"):
            return HttpResponse(200, {}, art_bytes)
        if url.endswith("/api/workspace/handoff"):
            return _json_resp({"token": "t1", "claim_url": "/api/workspace/claim/t1"})
        raise AssertionError(f"Unexpected URL: {url}")

    spf_windows = [
        SpfWindowSnapshot(
            pid=500,
            exe=r"C:\SPF\SQLPathFinder3.exe",
            args=[str(spf_file)],
            title="SQLPathFinder 3 (Main - 1) - [open_query.vg2 (L0)]",
        )
    ]

    def run_picker(
        answer: Any,
        *,
        cwd: Path = cwd_dir,
        windows: list[SpfWindowSnapshot] = spf_windows,
        browser_open: Any = lambda _u: None,
        stdout: io.StringIO | None = None,
        stderr: io.StringIO | None = None,
    ) -> int:
        in_fn = answer if callable(answer) else (lambda _prompt: answer)
        return client_main(
            ["--server", "http://vg2c.local", "--future-mode=strict"],
            cwd=cwd,
            exe_dir=tmp_path,
            appdata_dir=tmp_path / "appdata",
            cache_dir=tmp_path / "cache",
            env={},
            interactive=True,
            http_send=fake_http,
            input_fn=in_fn,
            browser_open=browser_open,
            spf_window_provider=lambda: windows,
            stdout=stdout if stdout is not None else io.StringIO(),
            stderr=stderr if stderr is not None else io.StringIO(),
        )

    stdout = io.StringIO()
    stderr = io.StringIO()
    rc = run_picker("*", stdout=stdout, stderr=stderr)

    assert rc == 0
    assert "[Open in SQLPathFinder] open_query.vg2" in stdout.getvalue()
    assert "W001" in stderr.getvalue()
    # Multi-file nested output lands next to each source file's own drive/folder!
    assert (spf_dir / "open_query" / "main.py").read_text(encoding="utf-8") == "print('spf')\n"
    assert (cwd_dir / "local_batch.py").read_text(encoding="utf-8") == "print('cwd')\n"

    # Now verify selecting 'o' in interactive picker opens Web Workbench via handoff
    opened_urls: list[str] = []
    assert run_picker("o 1", browser_open=opened_urls.append) == 0
    assert opened_urls == ["http://vg2c.local/api/workspace/claim/t1"]

    # Verify 'q' / 'quit' in _pick_candidates exits 0 cleanly without invoking compilation
    before_count = len(seen_requests)
    assert run_picker("quit", browser_open=opened_urls.append) == 0
    assert len(opened_urls) == 1
    assert [u for _, u, _ in seen_requests[before_count:]] == [
        "http://vg2c.local/api/client/manifest",
        "http://vg2c.local/api/cli/plan",
    ]

    # Verify empty-candidates interactive prompt ('o' opens Web Workbench, 'q'/EOF quits 0)
    empty_cwd = tmp_path / "empty_work"
    empty_cwd.mkdir()
    empty_opened: list[str] = []
    assert (
        run_picker("o", cwd=empty_cwd, windows=[], browser_open=empty_opened.append) == 0
    )
    assert empty_opened == ["http://vg2c.local/api/workspace/claim/t1"]

    def _eof(_prompt: str) -> str:
        raise EOFError

    assert (
        run_picker(_eof, cwd=empty_cwd, windows=[], browser_open=empty_opened.append) == 0
    )
    assert len(empty_opened) == 1


def test_configure_plan_exit_ui_flag_and_zero_input_root_artifacts(tmp_path: Path) -> None:
    appdata = tmp_path / "appdata"
    out_buf = io.StringIO()
    rc_cfg = client_main(
        ["--configure"],
        cwd=tmp_path,
        exe_dir=tmp_path,
        appdata_dir=appdata,
        env={},
        input_fn=lambda prompt: "https://remote-vg2c:8443/" if "URL" in prompt else "sec-tok",
        stdout=out_buf,
        stderr=io.StringIO(),
    )
    assert rc_cfg == 0
    saved_cfg = json.loads((appdata / "vg2c" / "config.json").read_text(encoding="utf-8"))
    assert saved_cfg == {
        "server_url": "https://remote-vg2c:8443",
        "headers": {"Authorization": "Bearer sec-tok"},
    }

    root_art_bytes = _make_zip({"root/scaffold/vg2c_project.json": '{"ready": true}\n'})

    def fake_http(
        _method: str, url: str, headers: Any, body: bytes | None, _timeout: float
    ) -> HttpResponse:
        assert headers.get("Authorization") == "Bearer sec-tok"
        if url.endswith("/api/client/manifest"):
            return _json_resp(
                {
                    "schema_version": 6,
                    "wrapper_version": "1.0.0",
                    "min_wrapper_version": "1.0.0",
                    "exe_available": False,
                    "exe_sha256": None,
                    "endpoints": {},
                }
            )
        if url.endswith("/api/cli/plan"):
            req = json.loads((body or b"{}").decode())
            if "--help" in req["argv"]:
                return _json_resp(
                    {
                        "action": "exit",
                        "stdout": "Server Help Text\n",
                        "stderr": "",
                        "exit_code": 0,
                    }
                )
            return _json_resp(
                {
                    "action": "invoke",
                    "input_arg": None,
                    "output_arg": None,
                    "include_globs": [],
                    "spf_extensions": [],
                    "recursive": False,
                    "prompt_select": False,
                    "allow_zero_inputs": True,
                }
            )
        if url.endswith("/api/cli/invoke"):
            return _json_resp(
                {
                    "type": "done",
                    "exit_code": 0,
                    "succeeded": 0,
                    "failed": 0,
                    "artifact_token": "r1",
                }
            )
        if url.endswith("/api/cli/artifacts/r1"):
            return HttpResponse(200, {}, root_art_bytes)
        if url.endswith("/api/workspace/handoff"):
            assert body is not None
            with zipfile.ZipFile(io.BytesIO(body)) as zf:
                meta = json.loads(zf.read("_vg2c_request.json").decode())
                assert len(meta["items"]) == 1
            return _json_resp({"token": "u2", "claim_url": "/api/workspace/claim/u2"})
        raise AssertionError(url)

    def run_cmd(argv: list[str], **kwargs: Any) -> int:
        kwargs.setdefault("stdout", io.StringIO())
        return client_main(
            argv,
            cwd=tmp_path,
            exe_dir=tmp_path,
            appdata_dir=appdata,
            env={},
            http_send=fake_http,
            **kwargs,
        )

    # 1. Server-driven --help exit
    help_out = io.StringIO()
    assert run_cmd(["--help"], stdout=help_out) == 0
    assert help_out.getvalue() == "Server Help Text\n"

    # 2. Zero-input subcommand (e.g. `vg2c init`) extracting `root/<gen_rel>` into cwd
    assert run_cmd(["init"]) == 0
    assert (tmp_path / "scaffold" / "vg2c_project.json").is_file()

    # 3. `vg2c --ui <file>` uploads target file and launches browser
    ui_file = tmp_path / "demo.vg2"
    ui_file.write_text("SELECT 1", encoding="utf-8")
    launched: list[str] = []
    assert run_cmd(["--ui", str(ui_file)], browser_open=launched.append) == 0
    assert launched == ["https://remote-vg2c:8443/api/workspace/claim/u2"]
