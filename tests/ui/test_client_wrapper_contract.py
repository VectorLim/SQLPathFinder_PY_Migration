from __future__ import annotations

import hashlib
import io
import json
import os
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import vg2c.cli as cli_mod
from vg2c.compilation import CompilationDiagnostic
from vg2c_ui.api.client_api import (
    CliPlanRequest,
    claim_workspace,
    create_workspace_handoff,
    download_cli_artifact,
    download_client_exe,
    get_client_manifest,
    invoke_cli,
    plan_cli,
    preview_workspace_claim,
)
from vg2c_ui.api.models import SCHEMA_VERSION
from vg2c_ui.api.workspace import download_workspace_archive
from vg2c_ui.app import _is_session_exempt, create_app
from vg2c_ui.services.workspaces import (
    SPF_EXTRA_SUFFIXES,
    WorkspaceManager,
    WorkspacePathError,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures"


def _step_coro(coro):
    """Drive an in-memory coroutine without asyncio.run / socket.socketpair()."""
    try:
        while True:
            coro.send(None)
    except StopIteration as exc:
        return exc.value


def _drain_async_iter(aiter) -> list[str]:
    items: list[str] = []
    while True:
        nxt = aiter.__anext__()
        try:
            while True:
                nxt.send(None)
        except StopIteration as exc:
            items.append(exc.value)
        except StopAsyncIteration:
            break
    return items


class _FakeUpload:
    def __init__(self, data: bytes) -> None:
        self._buf = io.BytesIO(data)

    async def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)


class _FakeRequest:
    def __init__(
        self,
        app,
        *,
        method: str = "GET",
        body: bytes = b"",
        headers: dict[str, str] | None = None,
        workspace=None,
    ) -> None:
        self.app = app
        self.method = method
        self._body = body
        self.headers = headers or {}
        self.state = SimpleNamespace(workspace=workspace)

    async def stream(self):
        if not self._body:
            return
        mid = max(1, len(self._body) // 2)
        yield self._body[:mid]
        if mid < len(self._body):
            yield self._body[mid:]

    async def body(self) -> bytes:
        return self._body


def _make_zip_bundle(
    argv: list[str],
    files: dict[tuple[str, str], bytes],
    *,
    include_meta: bool = True,
    extra_raw_members: dict[str, bytes] | None = None,
) -> bytes:
    buf = io.BytesIO()
    items = [{"slot": slot, "rel_path": rel} for (slot, rel) in files]
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if include_meta:
            zf.writestr(
                "_vg2c_request.json",
                json.dumps({"argv": argv, "items": items}),
            )
        for (slot, rel), content in files.items():
            zf.writestr(f"inputs/{slot}/{rel}", content)
        for raw_name, content in (extra_raw_members or {}).items():
            zf.writestr(raw_name, content)
    return buf.getvalue()


def test_session_exemption_and_data_subdirs(tmp_path: Path):
    app = create_app(tmp_path)
    assert (tmp_path / "tmp").is_dir()
    assert (tmp_path / "client").is_dir()
    assert (tmp_path / "workspaces").is_dir()

    for exempt in (
        "/",
        "/index.html",
        "/api/health",
        "/api/client/manifest",
        "/api/client/vg2c.exe",
        "/api/cli/plan",
        "/api/cli/invoke",
        "/api/cli/artifacts/" + ("a" * 32),
        "/api/workspace/handoff",
        "/api/workspace/claim/" + ("b" * 32),
    ):
        assert _is_session_exempt(exempt), exempt

    for non_exempt in (
        "/api/workspace/files",
        "/api/workspace/policy",
        "/api/documents/open",
        "/api/translations/batch",
    ):
        assert not _is_session_exempt(non_exempt), non_exempt

    assert hasattr(app.state, "handoff_tokens")


def test_manifest_exe_resolution_caching_and_meta(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("VG2C_WRAPPER_VERSION", raising=False)
    monkeypatch.delenv("VG2C_MIN_WRAPPER_VERSION", raising=False)

    app = create_app(tmp_path)
    fallback_dir = tmp_path / "fallback_client"
    fallback_dir.mkdir()
    app.state.fallback_client_dir = fallback_dir
    req = _FakeRequest(app)

    manifest = get_client_manifest(req)
    assert manifest == {
        "schema_version": SCHEMA_VERSION,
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
    with pytest.raises(HTTPException) as exc_info:
        download_client_exe(req)
    assert exc_info.value.status_code == 404

    # Fallback /app/client/vg2c.exe resolution
    fallback_payload = b"MZ-fallback-exe"
    (fallback_dir / "vg2c.exe").write_bytes(fallback_payload)
    manifest_fb = get_client_manifest(req)
    assert manifest_fb["exe_available"] is True
    assert manifest_fb["exe_sha256"] == hashlib.sha256(fallback_payload).hexdigest()

    # Primary <data_dir>/client/vg2c.exe overrides fallback + reads .meta.json
    primary_exe = tmp_path / "client" / "vg2c.exe"
    primary_payload_v1 = b"MZ-primary-v1"
    primary_exe.write_bytes(primary_payload_v1)
    (tmp_path / "client" / "vg2c.exe.meta.json").write_text(
        json.dumps({"wrapper_version": "1.2.0", "min_wrapper_version": "1.1.0"}),
        encoding="utf-8",
    )

    manifest_v1 = get_client_manifest(req)
    assert manifest_v1["exe_available"] is True
    assert manifest_v1["wrapper_version"] == "1.2.0"
    assert manifest_v1["min_wrapper_version"] == "1.1.0"
    assert manifest_v1["exe_sha256"] == hashlib.sha256(primary_payload_v1).hexdigest()

    exe_resp = download_client_exe(req)
    assert Path(exe_resp.path) == primary_exe
    assert exe_resp.media_type == "application/octet-stream"

    # Update exe size/mtime -> cached sha256 refreshes
    primary_payload_v2 = b"MZ-primary-v2-longer-payload"
    primary_exe.write_bytes(primary_payload_v2)
    manifest_v2 = get_client_manifest(req)
    assert manifest_v2["exe_sha256"] == hashlib.sha256(primary_payload_v2).hexdigest()


def test_cli_plan_contract_and_custom_planner_extensibility(tmp_path: Path):
    app = create_app(tmp_path)
    req = _FakeRequest(app, method="POST")

    for help_flag in ("--help", "-h", "-help"):
        res = plan_cli(CliPlanRequest(argv=[help_flag], interactive=True), req)
        assert res["action"] == "exit"
        assert res["exit_code"] == 0
        assert "vg2c [input_dir] [output_dir]" in res["stdout"]

    ver = plan_cli(CliPlanRequest(argv=["--version"], interactive=False), req)
    assert ver["action"] == "exit"
    assert ver["exit_code"] == 0
    assert "vg2c" in ver["stdout"]

    bld = plan_cli(CliPlanRequest(argv=["--build"], interactive=True), req)
    assert bld["action"] == "exit"
    assert bld["exit_code"] == 2
    assert "--build" in bld["stderr"]

    bad = plan_cli(CliPlanRequest(argv=["--unknown-flag"], interactive=True), req)
    assert bad["action"] == "exit"
    assert bad["exit_code"] == 2
    assert bad["stderr"]

    inv = plan_cli(CliPlanRequest(argv=["D:/queries", "E:/out"], interactive=True), req)
    assert inv == {
        "action": "invoke",
        "input_arg": "D:/queries",
        "output_arg": "E:/out",
        "include_globs": ["*.txt", "*.vg2"],
        "spf_extensions": [*cli_mod.SOURCE_SUFFIXES, *SPF_EXTRA_SUFFIXES],
        "recursive": False,
        "prompt_select": True,
        "allow_zero_inputs": False,
    }

    inv_yes = plan_cli(CliPlanRequest(argv=["-y", "D:/queries"], interactive=True), req)
    assert inv_yes["action"] == "invoke"
    assert inv_yes["prompt_select"] is False

    # Extensibility via custom ArgumentParser with brand-new server flag
    future_parser = cli_mod.build_cli_parser()
    future_parser.add_argument("--future-mode", action="store_true")
    app.state.cli_planner = future_parser

    fut_plan = plan_cli(
        CliPlanRequest(argv=["--future-mode", "C:/in"], interactive=False), req
    )
    assert fut_plan["action"] == "invoke"
    assert fut_plan["input_arg"] == "C:/in"

    app.state.cli_planner = lambda argv, interactive, wrapper_version: {
        "action": "exit",
        "stdout": f"{argv}:{interactive}:{wrapper_version}",
        "stderr": "",
        "exit_code": 0,
    }
    fn_plan = plan_cli(CliPlanRequest(argv=["--x"], interactive=True, wrapper_version="2.0"), req)
    assert fn_plan["stdout"] == "['--x']:True:2.0"


def test_cli_invoke_streaming_artifacts_and_cleanup(tmp_path: Path):
    app = create_app(tmp_path)
    tmp_dir = tmp_path / "tmp"

    # Plant a stale artifact (>15m old) to verify sweep
    stale_art = tmp_dir / f"art-{'0' * 32}.zip"
    stale_art.write_bytes(b"stale")
    old_time = time.time() - 20 * 60
    os.utime(stale_art, (old_time, old_time))

    script_bytes = (FIXTURES / "script_short.txt").read_bytes()
    bundle = _make_zip_bundle(
        argv=["-y"],
        files={
            ("0", "script_short.txt"): script_bytes,
            ("1", "sub/second.vg2"): script_bytes,
        },
    )
    req = _FakeRequest(app, method="POST", body=bundle)
    stream_resp = _step_coro(invoke_cli(req))
    assert stream_resp.media_type == "application/x-ndjson"

    lines = _drain_async_iter(stream_resp.body_iterator)
    events = [json.loads(line) for line in lines]
    done = events[-1]
    assert done["type"] == "done"
    assert done["exit_code"] == 0
    assert done["succeeded"] == 2
    assert done["failed"] == 0
    token = done["artifact_token"]
    assert isinstance(token, str) and len(token) == 32

    assert not stale_art.exists()
    assert not list(tmp_dir.glob("req-*.zip"))
    assert not list(tmp_dir.glob("job-*"))

    art_resp = download_cli_artifact(token, _FakeRequest(app))
    art_zip_path = Path(art_resp.path)
    assert art_zip_path.is_file()
    with zipfile.ZipFile(art_zip_path, "r") as zf:
        names = set(zf.namelist())
        assert names == {"outputs/0/script_short.py", "outputs/1/sub/second.py"}
        assert "def run() -> None:" in zf.read("outputs/0/script_short.py").decode("utf-8")

    # BackgroundTask unlinks artifact after serving
    assert art_resp.background is not None
    _step_coro(art_resp.background())
    assert not art_zip_path.exists()

    with pytest.raises(HTTPException) as missing_exc:
        download_cli_artifact(token, _FakeRequest(app))
    assert missing_exc.value.status_code == 404

    with pytest.raises(HTTPException) as invalid_exc:
        download_cli_artifact("../evil", _FakeRequest(app))
    assert invalid_exc.value.status_code == 400


def test_cli_invoke_custom_hook_diagnostics_zip_slip_and_quota(tmp_path: Path):
    app = create_app(tmp_path)

    def custom_invoker(in_path: Path, slot_out_dir: Path, rel_path: str, argv: list[str]):
        assert "--future-mode" in argv
        stem = Path(rel_path).stem
        (slot_out_dir / stem).mkdir(parents=True, exist_ok=True)
        (slot_out_dir / stem / "main.py").write_text("# multi-file main\n", encoding="utf-8")
        (slot_out_dir / "assets").mkdir(parents=True, exist_ok=True)
        (slot_out_dir / "assets" / "meta.json").write_text('{"v": 2}\n', encoding="utf-8")
        return [
            CompilationDiagnostic(
                level="warning",
                code="future-note",
                message="emitted bundle",
            )
        ]

    app.state.cli_invoker = custom_invoker
    bundle = _make_zip_bundle(
        argv=["--future-mode"],
        files={("0", "pipeline.vg2"): b"SELECT 1\n"},
    )
    resp = _step_coro(invoke_cli(_FakeRequest(app, method="POST", body=bundle)))
    events = [json.loads(line) for line in _drain_async_iter(resp.body_iterator)]
    diag_events = [e for e in events if e["type"] == "diagnostic"]
    assert len(diag_events) == 1
    assert diag_events[0] == {
        "type": "diagnostic",
        "level": "warning",
        "code": "future-note",
        "message": "pipeline.vg2: emitted bundle",
    }
    token = events[-1]["artifact_token"]
    art_resp = download_cli_artifact(token, _FakeRequest(app))
    with zipfile.ZipFile(art_resp.path, "r") as zf:
        assert set(zf.namelist()) == {
            "outputs/0/pipeline/main.py",
            "outputs/0/assets/meta.json",
        }
    _step_coro(art_resp.background())

    # Zip-Slip archive member rejected with 400
    evil_bundle = _make_zip_bundle(
        argv=[],
        files={("0", "ok.txt"): b"SELECT 1\n"},
        extra_raw_members={"inputs/0/../../escape.txt": b"pwn"},
    )
    with pytest.raises(HTTPException) as slip_exc:
        _step_coro(invoke_cli(_FakeRequest(app, method="POST", body=evil_bundle)))
    assert slip_exc.value.status_code == 400

    # Quota limit rejected with 413
    app.state.workspace_manager.max_workspace_bytes = 32
    with pytest.raises(HTTPException) as quota_exc:
        _step_coro(invoke_cli(_FakeRequest(app, method="POST", body=bundle)))
    assert quota_exc.value.status_code == 413


def test_workspace_handoff_collision_dedup_and_claim_flow(tmp_path: Path):
    app = create_app(tmp_path)
    manager: WorkspaceManager = app.state.workspace_manager

    # 1. Empty body handoff works for zero-file `--ui` launch
    empty_res = _step_coro(create_workspace_handoff(_FakeRequest(app, method="POST", body=b"")))
    assert empty_res["claim_url"] == f"/api/workspace/claim/{empty_res['token']}"

    # 2. Multi-slot bundle deduplicates ONLY colliding relative paths
    bundle = _make_zip_bundle(
        argv=[],
        files={
            ("0", "same.vg2"): b"-- from C drive\n",
            ("1", "same.vg2"): b"-- from D drive\n",
            ("0", "unique.txt"): b"-- unique\n",
        },
    )
    handoff = _step_coro(create_workspace_handoff(_FakeRequest(app, method="POST", body=bundle)))
    token = handoff["token"]

    # HEAD and GET are non-destructive and include Referrer-Policy: no-referrer
    head_resp = preview_workspace_claim(token, _FakeRequest(app, method="HEAD"))
    assert head_resp.status_code == 200
    assert head_resp.headers["referrer-policy"] == "no-referrer"

    get_resp = preview_workspace_claim(token, _FakeRequest(app, method="GET"))
    assert get_resp.status_code == 200
    assert get_resp.headers["referrer-policy"] == "no-referrer"
    body_html = get_resp.body.decode("utf-8")
    assert '<form id="claim" method="post"' in body_html
    assert f'/api/workspace/claim/{token}' in body_html

    # POST consumes the one-time token, sets HttpOnly cookie, and redirects 303 to /
    post_resp = claim_workspace(token, _FakeRequest(app, method="POST"))
    assert post_resp.status_code == 303
    assert post_resp.headers["location"] == "/"
    set_cookie = post_resp.headers["set-cookie"]
    assert "vg2c_workspace=" in set_cookie
    assert "HttpOnly" in set_cookie

    ws_id = set_cookie.split("vg2c_workspace=", 1)[1].split(";", 1)[0]
    ws, created = manager.resolve_or_create(ws_id)
    assert not created
    files = {f.path: f for f in manager.list_files(ws)}
    assert set(files) == {
        "inputs/slot0_same.vg2",
        "inputs/slot1_same.vg2",
        "inputs/unique.txt",
    }
    assert all(f.role == "source" and f.translatable for f in files.values())
    assert (ws.root / "inputs" / "slot0_same.vg2").read_bytes() == b"-- from C drive\n"
    assert (ws.root / "inputs" / "slot1_same.vg2").read_bytes() == b"-- from D drive\n"

    # Replaying consumed token fails with 404
    with pytest.raises(HTTPException) as replay_exc:
        claim_workspace(token, _FakeRequest(app, method="POST"))
    assert replay_exc.value.status_code == 404

    # Expired token fails with 404
    expired_token = empty_res["token"]
    app.state.handoff_tokens[expired_token]["expires_at"] = time.time() - 1.0
    with pytest.raises(HTTPException) as exp_exc:
        preview_workspace_claim(expired_token, _FakeRequest(app, method="GET"))
    assert exp_exc.value.status_code == 404


def test_workspace_spf_suffixes_overwrite_and_archive_uses_data_tmp(tmp_path: Path):
    app = create_app(tmp_path)
    manager: WorkspaceManager = app.state.workspace_manager

    for ext in (".vg2", ".vgq", ".vge", ".vgec", ".spf"):
        assert ext in manager.allowed_upload_suffixes
    assert ".vg2" in manager.translation_source_suffixes

    ws, _ = manager.resolve_or_create(None)
    saved1 = _step_coro(manager.save_upload(ws, _FakeUpload(b"v1"), "query.vg2"))
    assert saved1.path == "inputs/query.vg2"
    assert saved1.role == "source"
    assert saved1.translatable is True

    with pytest.raises(WorkspacePathError, match="already exists"):
        _step_coro(manager.save_upload(ws, _FakeUpload(b"v2"), "query.vg2", overwrite=False))

    saved2 = _step_coro(
        manager.save_upload(ws, _FakeUpload(b"v2-updated"), "query.vg2", overwrite=True)
    )
    assert saved2.size_bytes == len(b"v2-updated")
    assert (ws.root / "inputs" / "query.vg2").read_bytes() == b"v2-updated"

    with pytest.raises(WorkspacePathError, match="already exists"):
        manager.save_stream(ws, io.BytesIO(b"v3"), "query.vg2", overwrite=False)
    saved3 = manager.save_stream(ws, io.BytesIO(b"v3-stream"), "query.vg2", overwrite=True)
    assert saved3.size_bytes == len(b"v3-stream")
    assert (ws.root / "inputs" / "query.vg2").read_bytes() == b"v3-stream"

    # Archive uses <data_dir>/tmp instead of system /tmp
    arch_resp = download_workspace_archive(_FakeRequest(app, workspace=ws))
    arch_path = Path(arch_resp.path)
    assert arch_path.parent == (tmp_path / "tmp").resolve()
    with zipfile.ZipFile(arch_path, "r") as zf:
        assert zf.namelist() == ["inputs/query.vg2"]
    _step_coro(arch_resp.background())
    assert not arch_path.exists()


def test_cli_vg2_single_file_yes_and_build_spec_purity(tmp_path: Path, monkeypatch):
    # Verify no pypi.org auto-install in src/vg2c/cli.py
    cli_source = (ROOT / "src" / "vg2c" / "cli.py").read_text(encoding="utf-8")
    assert "pypi.org" not in cli_source

    # Verify _write_spec produces upx=False, empty hiddenimports, and excludes vg2c compiler
    spec_path = tmp_path / "vg2c.spec"
    cli_mod._write_spec(spec_path, tmp_path / "__main__.py", tmp_path / "src")
    spec_text = spec_path.read_text(encoding="utf-8")
    assert "upx=False" in spec_text
    assert "hiddenimports=[]" in spec_text
    assert "'vg2c'" in spec_text

    # Verify cmd_build writes dist/vg2c.exe, dist/vg2c.exe.sha256, and dist/vg2c.json.example
    fake_proj = tmp_path / "proj"
    (fake_proj / "src" / "vg2c_client").mkdir(parents=True)
    (fake_proj / "pyproject.toml").write_text("[project]\nname='vg2c'\n", encoding="utf-8")
    (fake_proj / "src" / "vg2c_client" / "__main__.py").write_text(
        "print('ok')\n", encoding="utf-8"
    )

    monkeypatch.setattr(cli_mod.importlib.util, "find_spec", lambda name: object())

    def fake_pyinstaller(cmd: list[str]) -> int:
        dist_idx = cmd.index("--distpath") + 1
        dist_dir = Path(cmd[dist_idx])
        dist_dir.mkdir(parents=True, exist_ok=True)
        (dist_dir / "vg2c.exe").write_bytes(b"MZ-thin-wrapper")
        return 0

    monkeypatch.setattr(cli_mod.subprocess, "check_call", fake_pyinstaller)
    exe_out = cli_mod.cmd_build(fake_proj)
    assert exe_out == fake_proj / "dist" / "vg2c.exe"
    expected_sha = hashlib.sha256(b"MZ-thin-wrapper").hexdigest()
    assert expected_sha in (fake_proj / "dist" / "vg2c.exe.sha256").read_text(encoding="utf-8")
    cfg_example = json.loads((fake_proj / "dist" / "vg2c.json.example").read_text(encoding="utf-8"))
    assert cfg_example["server_url"] == "http://127.0.0.1:8765"

    # Verify vg2c.cli.main supports single .vg2 file and -y batch .vg2 directory
    vg2_dir = tmp_path / "vg2_in"
    vg2_out = tmp_path / "vg2_out"
    vg2_dir.mkdir()
    vg2_file = vg2_dir / "sample.vg2"
    vg2_file.write_bytes((FIXTURES / "script_short.txt").read_bytes())

    old_cwd = Path.cwd()
    try:
        with pytest.raises(SystemExit) as exit_dir:
            cli_mod.main(["-y", str(vg2_dir), str(vg2_out)])
        assert exit_dir.value.code == 0
        assert (vg2_out / "sample.py").is_file()

        single_out = tmp_path / "single_out"
        with pytest.raises(SystemExit) as exit_single:
            cli_mod.main([str(vg2_file), str(single_out)])
        assert exit_single.value.code == 0
        assert (single_out / "sample.py").is_file()
    finally:
        os.chdir(old_cwd)


def test_committed_openapi_json_matches_live_app(tmp_path: Path):
    live_schema = create_app(tmp_path).openapi()
    committed = json.loads((ROOT / "_openapi.json").read_text(encoding="utf-8"))
    assert committed == live_schema


def test_e2e_vg2c_client_against_backend_routes_and_future_pipeline(tmp_path: Path):
    """End-to-end wire integration between real vg2c_client and create_app() routes."""
    from urllib.parse import urlparse

    from vg2c_client.cli import main as client_main
    from vg2c_client.spf_scanner import SpfWindowSnapshot
    from vg2c_client.transport import HttpResponse

    app = create_app(tmp_path / "server_data")
    exe_bytes = b"MZ" + b"\x00" * 64 + b"thin-wrapper-v1"
    (tmp_path / "server_data" / "client" / "vg2c.exe").write_bytes(exe_bytes)

    def in_process_http_send(method: str, url: str, headers, body: bytes | None, timeout: float):
        path = urlparse(url).path
        raw_body = body or b""
        req = _FakeRequest(app, method=method, body=raw_body, headers=dict(headers))
        try:
            if method == "GET" and path == "/api/client/manifest":
                return HttpResponse(200, {}, json.dumps(get_client_manifest(req)).encode("utf-8"))
            if method == "GET" and path == "/api/client/vg2c.exe":
                resp = download_client_exe(req)
                return HttpResponse(200, {}, Path(resp.path).read_bytes())
            if method == "POST" and path == "/api/cli/plan":
                payload = CliPlanRequest.model_validate_json(raw_body)
                return HttpResponse(200, {}, json.dumps(plan_cli(payload, req)).encode("utf-8"))
            if method == "POST" and path == "/api/cli/invoke":
                sresp = _step_coro(invoke_cli(req))
                ndjson_bytes = "".join(_drain_async_iter(sresp.body_iterator)).encode("utf-8")
                return HttpResponse(200, {"Content-Type": "application/x-ndjson"}, ndjson_bytes)
            if method == "GET" and path.startswith("/api/cli/artifacts/"):
                tok = path.rsplit("/", 1)[-1]
                fresp = download_cli_artifact(tok, req)
                art_bytes = Path(fresp.path).read_bytes()
                if fresp.background is not None:
                    _step_coro(fresp.background())
                return HttpResponse(200, {"Content-Type": "application/zip"}, art_bytes)
            if method == "POST" and path == "/api/workspace/handoff":
                res = _step_coro(create_workspace_handoff(req))
                return HttpResponse(200, {}, json.dumps(res).encode("utf-8"))
        except HTTPException as exc:
            return HttpResponse(
                exc.status_code, {}, json.dumps({"detail": exc.detail}).encode("utf-8")
            )
        raise AssertionError(f"Unhandled route: {method} {path}")

    # Configure server-side future pipeline evolution (--future-mode + nested multi-file bundle)
    future_parser = cli_mod.build_cli_parser()
    future_parser.add_argument("--future-mode", action="store_true")
    app.state.cli_planner = future_parser

    def future_invoker(in_path: Path, slot_out_dir: Path, rel_path: str, argv: list[str]):
        stem = Path(rel_path).stem
        if "--future-mode" in argv:
            (slot_out_dir / stem).mkdir(parents=True, exist_ok=True)
            (slot_out_dir / stem / "main.py").write_text(
                f"# future {stem}\n", encoding="utf-8"
            )
            (slot_out_dir / "assets").mkdir(parents=True, exist_ok=True)
            (slot_out_dir / "assets" / "meta.json").write_text(
                json.dumps({"stem": stem}), encoding="utf-8"
            )
            return None
        return cli_mod.translate  # unused without --future-mode

    app.state.cli_invoker = future_invoker

    # Simulate multi-directory inputs: SPF-open .vg2 in dir_a + cwd .txt in dir_b
    dir_a = tmp_path / "drive_c_spf"
    dir_b = tmp_path / "drive_d_cwd"
    dir_a.mkdir()
    dir_b.mkdir()
    spf_file = dir_a / "open_query.vg2"
    cwd_file = dir_b / "local_batch.txt"
    fixture_bytes = (FIXTURES / "script_short.txt").read_bytes()
    spf_file.write_bytes(fixture_bytes)
    cwd_file.write_bytes(fixture_bytes)

    def fake_spf_windows():
        return [
            SpfWindowSnapshot(
                pid=4242,
                exe="C:/SPF/SQLPathFinder3.exe",
                args=[str(spf_file)],
                title="SQLPathFinder 3 (Main - cache) - [open_query.vg2 (L0)]",
                children=(),
            )
        ]

    out_buf = io.StringIO()
    err_buf = io.StringIO()
    rc = client_main(
        ["--server", "http://vg2c.test:8765", "--no-update", "--future-mode"],
        cwd=dir_b,
        appdata_dir=tmp_path / "appdata",
        cache_dir=tmp_path / "localappdata",
        env={},
        interactive=True,
        http_send=in_process_http_send,
        input_fn=lambda _prompt: "*",
        spf_window_provider=fake_spf_windows,
        stdout=out_buf,
        stderr=err_buf,
    )
    assert rc == 0, err_buf.getvalue()
    assert (dir_a / "open_query" / "main.py").is_file()
    assert (dir_a / "assets" / "meta.json").is_file()
    assert (dir_b / "local_batch" / "main.py").is_file()
    assert (dir_b / "assets" / "meta.json").is_file()

    # Also verify interactive 'o' Web Workbench handoff + claim flow
    opened_urls: list[str] = []
    rc_ui = client_main(
        ["--server", "http://vg2c.test:8765", "--no-update", "--future-mode"],
        cwd=dir_b,
        appdata_dir=tmp_path / "appdata",
        cache_dir=tmp_path / "localappdata",
        env={},
        interactive=True,
        http_send=in_process_http_send,
        input_fn=lambda _prompt: "o",
        browser_open=opened_urls.append,
        spf_window_provider=fake_spf_windows,
        stdout=out_buf,
        stderr=err_buf,
    )
    assert rc_ui == 0
    assert len(opened_urls) == 1
    claim_tok = opened_urls[0].rsplit("/", 1)[-1]
    claim_resp = claim_workspace(claim_tok, _FakeRequest(app, method="POST"))
    assert claim_resp.status_code == 303

