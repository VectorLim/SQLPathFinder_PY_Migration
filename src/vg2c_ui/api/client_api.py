from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import threading
import time
import uuid
import zipfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path, PurePosixPath
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from vg2c.cli import SOURCE_SUFFIXES, build_cli_parser
from vg2c.compilation import CompilationDiagnostic, CompilationResult, compile_document
from vg2c_ui.api.models import SCHEMA_VERSION
from vg2c_ui.services.workspaces import (
    SPF_EXTRA_SUFFIXES,
    WorkspaceManager,
    WorkspacePathError,
    _safe_relative_path,
    get_workspace_manager,
    unlink_path_async,
)

router = APIRouter(tags=["client"])

APP_VERSION = "0.1.0"
DEFAULT_WRAPPER_VERSION = "1.0.0"
ARTIFACT_TTL_SECONDS = 15 * 60
HANDOFF_TTL_SECONDS = 60.0

_SLOT_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_HEX32_RE = re.compile(r"^[0-9a-f]{32}$")
_CLAIM_HEADERS = {
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
_HANDOFF_LOCK = threading.Lock()
_EXE_HASH_LOCK = threading.Lock()
_EXE_HASH_CACHE: dict[str, tuple[int, int, str]] = {}


class CliPlanRequest(BaseModel):
    argv: list[str] = Field(default_factory=list)
    interactive: bool = False
    wrapper_version: str = DEFAULT_WRAPPER_VERSION


# ── Helpers ───────────────────────────────────────────────────────────────────


def _get_data_dir(request: Request) -> Path:
    data_dir = getattr(request.app.state, "data_dir", None)
    if isinstance(data_dir, Path):
        return data_dir
    return get_workspace_manager(request).root.parent


def _get_tmp_dir(request: Request) -> Path:
    tmp_dir = _get_data_dir(request) / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    return tmp_dir


def _get_fallback_client_dir(request: Request) -> Path:
    return Path(getattr(request.app.state, "fallback_client_dir", "/app/client"))


def _resolve_client_exe(request: Request) -> Path | None:
    data_dir = _get_data_dir(request)
    fallback_dir = _get_fallback_client_dir(request)
    for candidate in (data_dir / "client" / "vg2c.exe", fallback_dir / "vg2c.exe"):
        try:
            if candidate.is_file() and not candidate.is_symlink():
                return candidate
        except OSError:
            continue
    return None


def _cached_sha256(exe_path: Path) -> str:
    stat = exe_path.stat()
    key = str(exe_path.resolve())
    with _EXE_HASH_LOCK:
        cached = _EXE_HASH_CACHE.get(key)
        if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
            return cached[2]
    hasher = hashlib.sha256()
    with exe_path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            hasher.update(chunk)
    digest = hasher.hexdigest()
    with _EXE_HASH_LOCK:
        _EXE_HASH_CACHE[key] = (stat.st_mtime_ns, stat.st_size, digest)
    return digest


def _read_wrapper_versions(
    exe_path: Path | None, data_dir: Path, fallback_dir: Path
) -> tuple[str, str]:
    meta: dict[str, Any] = {}
    meta_candidates: list[Path] = []
    if exe_path is not None:
        meta_candidates.append(exe_path.with_name(f"{exe_path.name}.meta.json"))
    meta_candidates.extend(
        [
            data_dir / "client" / "vg2c.exe.meta.json",
            fallback_dir / "vg2c.exe.meta.json",
        ]
    )
    for meta_path in meta_candidates:
        try:
            if meta_path.is_file() and not meta_path.is_symlink():
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    meta = loaded
                    break
        except (OSError, ValueError):
            continue

    wrapper_version = str(
        meta.get("wrapper_version")
        or os.getenv("VG2C_WRAPPER_VERSION")
        or DEFAULT_WRAPPER_VERSION
    )
    min_wrapper_version = str(
        meta.get("min_wrapper_version")
        or os.getenv("VG2C_MIN_WRAPPER_VERSION")
        or DEFAULT_WRAPPER_VERSION
    )
    return wrapper_version, min_wrapper_version


def _sweep_stale_tmp(tmp_dir: Path, now: float | None = None) -> None:
    if not tmp_dir.is_dir():
        return
    cutoff = (time.time() if now is None else now) - ARTIFACT_TTL_SECONDS
    for entry in tmp_dir.iterdir():
        try:
            if entry.is_symlink():
                continue
            if entry.name.startswith(("art-", "req-", "handoff-")) and entry.suffix == ".zip":
                if entry.stat().st_mtime < cutoff:
                    entry.unlink(missing_ok=True)
            elif entry.is_dir() and entry.name.startswith("job-"):
                if entry.stat().st_mtime < cutoff:
                    shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            continue


async def _iter_request_chunks(request: Request) -> AsyncIterator[bytes]:
    if hasattr(request, "stream"):
        async for chunk in request.stream():
            if chunk:
                yield chunk
    else:
        body = await request.body()
        if body:
            yield body


async def _write_request_body_to_file(
    request: Request, dest_path: Path, max_bytes: int
) -> int:
    total = 0
    try:
        with dest_path.open("wb") as out:
            async for chunk in _iter_request_chunks(request):
                total += len(chunk)
                if total > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail="Request bundle exceeds maximum workspace size.",
                    )
                out.write(chunk)
    except BaseException:
        dest_path.unlink(missing_ok=True)
        raise
    return total


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    return ((info.external_attr >> 16) & 0o170000) == 0o120000


def _validate_slot_rel(slot: str, raw_rel: str) -> tuple[str, PurePosixPath]:
    if not _SLOT_RE.fullmatch(slot):
        raise HTTPException(status_code=400, detail=f"Invalid input slot: {slot}")
    try:
        return slot, _safe_relative_path(raw_rel)
    except WorkspacePathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _parse_input_member(member_name: str) -> tuple[str, PurePosixPath] | None:
    normalized = member_name.replace("\\", "/")
    if not normalized or normalized.endswith("/"):
        return None
    parts = PurePosixPath(normalized).parts
    if any(p in ("", ".", "..") for p in parts) or normalized.startswith("/"):
        raise HTTPException(status_code=400, detail=f"Unsafe archive entry path: {member_name}")
    if parts == ("_vg2c_request.json",):
        return None
    if len(parts) < 3 or parts[0] != "inputs":
        raise HTTPException(status_code=400, detail=f"Unexpected archive entry: {member_name}")
    return _validate_slot_rel(parts[1], "/".join(parts[2:]))


@contextlib.contextmanager
def _open_validated_bundle(
    zip_path: Path, max_bytes: int
) -> Iterator[tuple[zipfile.ZipFile, list[tuple[str, PurePosixPath, zipfile.ZipInfo]]]]:
    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except zipfile.BadZipFile as exc:
        raise HTTPException(status_code=400, detail="Invalid ZIP archive.") from exc

    with zf:
        infos = zf.infolist()
        if sum(info.file_size for info in infos) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail="Uncompressed bundle exceeds maximum workspace size.",
            )
        entries: list[tuple[str, PurePosixPath, zipfile.ZipInfo]] = []
        for info in infos:
            if _is_zip_symlink(info):
                raise HTTPException(
                    status_code=400, detail="Symbolic links are not allowed in bundle."
                )
            parsed = _parse_input_member(info.filename)
            if parsed is not None:
                entries.append((parsed[0], parsed[1], info))
        yield zf, entries


def _ndjson(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False) + "\n"


def _diagnostic_ndjson(rel_posix: str, diag: CompilationDiagnostic) -> str:
    lvl = "error" if diag.level == "critical" else diag.level
    return _ndjson(
        {
            "type": "diagnostic",
            "level": lvl,
            "code": diag.code,
            "message": f"{rel_posix}: {diag.message}",
        }
    )


def default_cli_planner(
    argv: list[str],
    interactive: bool = False,
    wrapper_version: str = DEFAULT_WRAPPER_VERSION,
    *,
    parser: argparse.ArgumentParser | None = None,
) -> dict[str, Any]:
    active_parser = parser if parser is not None else build_cli_parser()
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            args = active_parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 2)
        return {
            "action": "exit",
            "stdout": stdout_buf.getvalue(),
            "stderr": stderr_buf.getvalue(),
            "exit_code": code,
        }

    if getattr(args, "build", False):
        return {
            "action": "exit",
            "stdout": "",
            "stderr": (
                "ERROR: '--build' builds the local Windows client executable and cannot run "
                "on the remote server. Run 'python -m vg2c.cli --build' locally instead.\n"
            ),
            "exit_code": 2,
        }

    return {
        "action": "invoke",
        "input_arg": getattr(args, "input_dir", None),
        "output_arg": getattr(args, "output_dir", None),
        "include_globs": [f"*{ext}" for ext in SOURCE_SUFFIXES],
        "spf_extensions": [*SOURCE_SUFFIXES, *SPF_EXTRA_SUFFIXES],
        "recursive": False,
        "prompt_select": bool(interactive and not getattr(args, "yes", False)),
        "allow_zero_inputs": getattr(args, "allow_zero_inputs", False),
    }


# ── 1 & 2: Client Manifest & Executable Download ─────────────────────────────


@router.get("/api/client/manifest")
def get_client_manifest(request: Request) -> dict[str, Any]:
    data_dir = _get_data_dir(request)
    fallback_dir = _get_fallback_client_dir(request)
    exe_path = _resolve_client_exe(request)
    exe_sha256: str | None = None
    if exe_path is not None:
        try:
            exe_sha256 = _cached_sha256(exe_path)
        except OSError:
            exe_path = None
            exe_sha256 = None

    wrapper_version, min_wrapper_version = _read_wrapper_versions(exe_path, data_dir, fallback_dir)
    return {
        "schema_version": SCHEMA_VERSION,
        "app_version": APP_VERSION,
        "wrapper_version": wrapper_version,
        "min_wrapper_version": min_wrapper_version,
        "exe_available": exe_path is not None,
        "exe_sha256": exe_sha256,
        "endpoints": {
            "exe": "/api/client/vg2c.exe",
            "plan": "/api/cli/plan",
            "invoke": "/api/cli/invoke",
            "artifacts": "/api/cli/artifacts",
            "handoff": "/api/workspace/handoff",
            "claim": "/api/workspace/claim",
        },
    }


@router.get("/api/client/vg2c.exe")
def download_client_exe(request: Request) -> FileResponse:
    exe_path = _resolve_client_exe(request)
    if exe_path is None:
        raise HTTPException(
            status_code=404, detail="Client executable is not available on this server."
        )
    return FileResponse(
        exe_path,
        filename="vg2c.exe",
        media_type="application/octet-stream",
    )


# ── 3, 4 & 5: Two-Phase CLI Plan, Invoke & Artifact Retrieval ────────────────


@router.post("/api/cli/plan")
def plan_cli(payload: CliPlanRequest, request: Request) -> dict[str, Any]:
    custom_planner = getattr(request.app.state, "cli_planner", None)
    if custom_planner is None or isinstance(custom_planner, argparse.ArgumentParser):
        return default_cli_planner(
            payload.argv,
            payload.interactive,
            payload.wrapper_version,
            parser=custom_planner,
        )
    return custom_planner(payload.argv, payload.interactive, payload.wrapper_version)


@router.post("/api/cli/invoke")
async def invoke_cli(request: Request) -> StreamingResponse:
    manager: WorkspaceManager = get_workspace_manager(request)
    tmp_dir = _get_tmp_dir(request)
    _sweep_stale_tmp(tmp_dir)

    job_id = uuid.uuid4().hex
    req_zip_path = tmp_dir / f"req-{job_id}.zip"
    job_dir = tmp_dir / f"job-{job_id}"
    job_in_dir = job_dir / "in"
    job_out_dir = job_dir / "out"

    size = await _write_request_body_to_file(request, req_zip_path, manager.max_workspace_bytes)
    if size == 0:
        req_zip_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Empty request bundle.")

    validated_items: list[tuple[str, str]] = []
    argv: list[str] = []

    try:
        with _open_validated_bundle(req_zip_path, manager.max_workspace_bytes) as (zf, entries):
            try:
                meta = json.loads(zf.read("_vg2c_request.json").decode("utf-8"))
            except (KeyError, UnicodeDecodeError, ValueError) as exc:
                raise HTTPException(
                    status_code=400,
                    detail="Missing or invalid _vg2c_request.json in bundle.",
                ) from exc

            if (
                not isinstance(meta, dict)
                or not isinstance(meta.get("argv"), list)
                or not isinstance(meta.get("items"), list)
            ):
                raise HTTPException(
                    status_code=400,
                    detail="_vg2c_request.json must contain 'argv' and 'items' lists.",
                )

            argv = [str(arg) for arg in meta["argv"]]
            for raw_item in meta["items"]:
                if (
                    not isinstance(raw_item, dict)
                    or "slot" not in raw_item
                    or "rel_path" not in raw_item
                ):
                    raise HTTPException(
                        status_code=400,
                        detail="Invalid item entry in _vg2c_request.json.",
                    )
                slot, safe_rel = _validate_slot_rel(
                    str(raw_item["slot"]), str(raw_item["rel_path"])
                )
                validated_items.append((slot, safe_rel.as_posix()))

            job_in_dir.mkdir(parents=True, exist_ok=True)
            job_out_dir.mkdir(parents=True, exist_ok=True)
            resolved_in_root = job_in_dir.resolve()

            extracted_total = 0
            for slot, safe_rel, info in entries:
                dest = (job_in_dir / slot / safe_rel.as_posix()).resolve()
                if resolved_in_root not in dest.parents:
                    raise HTTPException(
                        status_code=400,
                        detail="Archive path escapes job input directory.",
                    )
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, dest.open("wb") as dst:
                    while chunk := src.read(1024 * 1024):
                        extracted_total += len(chunk)
                        if extracted_total > manager.max_workspace_bytes:
                            raise HTTPException(
                                status_code=413,
                                detail="Decompressed bundle exceeds maximum workspace size.",
                            )
                        dst.write(chunk)
    except BaseException:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise
    finally:
        req_zip_path.unlink(missing_ok=True)

    custom_invoker = getattr(request.app.state, "cli_invoker", None)

    async def _iter_events() -> AsyncIterator[str]:
        succeeded: list[str] = []
        failed: list[str] = []
        try:
            if not validated_items and custom_invoker is not None:
                root_out_dir = job_out_dir / "root"
                root_out_dir.mkdir(parents=True, exist_ok=True)
                try:
                    custom_invoker(job_in_dir, root_out_dir, "", argv)
                except Exception as exc:
                    failed.append("<root>")
                    yield _ndjson({"type": "log", "level": "error", "message": f"FAIL: {exc}"})

            for slot, rel_posix in validated_items:
                in_file = job_in_dir / slot / rel_posix
                slot_out_dir = job_out_dir / "outputs" / slot
                if not in_file.is_file():
                    failed.append(rel_posix)
                    yield _ndjson(
                        {
                            "type": "log",
                            "level": "error",
                            "message": f"FAIL {rel_posix}: input file missing from bundle",
                        }
                    )
                    continue

                slot_out_dir.mkdir(parents=True, exist_ok=True)
                resolved_slot_out = slot_out_dir.resolve()
                try:
                    res = (
                        compile_document(in_file)
                        if custom_invoker is None
                        else custom_invoker(in_file, slot_out_dir, rel_posix, argv)
                    )
                    emitted_log = False
                    log_msg = f"OK  {rel_posix}"
                    if isinstance(res, CompilationResult):
                        for diag in res.diagnostics:
                            yield _diagnostic_ndjson(rel_posix, diag)
                        if not any(p.is_file() for p in slot_out_dir.rglob("*")):
                            out_rel = PurePosixPath(rel_posix).with_suffix(".py")
                            out_file = (slot_out_dir / out_rel.as_posix()).resolve()
                            if resolved_slot_out not in out_file.parents:
                                raise ValueError("Output path escapes slot output directory.")
                            out_file.parent.mkdir(parents=True, exist_ok=True)
                            out_file.write_text(res.emitted.source, encoding="utf-8")
                            log_msg = f"OK  {rel_posix} -> {out_rel.as_posix()}"
                    elif isinstance(res, (list, tuple)):
                        for item in res:
                            if isinstance(item, CompilationDiagnostic):
                                yield _diagnostic_ndjson(rel_posix, item)
                            elif isinstance(item, dict):
                                if item.get("type") == "log":
                                    emitted_log = True
                                yield _ndjson(item)
                    succeeded.append(rel_posix)
                    if not emitted_log:
                        yield _ndjson({"type": "log", "level": "info", "message": log_msg})
                except Exception as exc:
                    failed.append(rel_posix)
                    yield _ndjson(
                        {
                            "type": "log",
                            "level": "error",
                            "message": f"FAIL {rel_posix}: {exc}",
                        }
                    )

            out_files = sorted(
                p for p in job_out_dir.rglob("*") if p.is_file() and not p.is_symlink()
            )
            artifact_token: str | None = None
            if out_files:
                artifact_token = uuid.uuid4().hex
                art_zip_path = tmp_dir / f"art-{artifact_token}.zip"
                try:
                    with zipfile.ZipFile(
                        art_zip_path, "w", compression=zipfile.ZIP_DEFLATED
                    ) as art_zf:
                        for out_file in out_files:
                            arcname = out_file.relative_to(job_out_dir).as_posix()
                            art_zf.write(out_file, arcname=arcname)
                except BaseException:
                    art_zip_path.unlink(missing_ok=True)
                    raise

            yield _ndjson(
                {
                    "type": "done",
                    "exit_code": 1 if failed else 0,
                    "succeeded": len(succeeded),
                    "failed": len(failed),
                    "artifact_token": artifact_token,
                }
            )
        finally:
            shutil.rmtree(job_dir, ignore_errors=True)

    return StreamingResponse(_iter_events(), media_type="application/x-ndjson")


@router.get("/api/cli/artifacts/{token}")
def download_cli_artifact(token: str, request: Request) -> FileResponse:
    if not _HEX32_RE.fullmatch(token):
        raise HTTPException(status_code=400, detail="Invalid artifact token.")
    tmp_dir = _get_tmp_dir(request).resolve()
    art_path = (tmp_dir / f"art-{token}.zip").resolve()
    if art_path.parent != tmp_dir or not art_path.is_file() or art_path.is_symlink():
        raise HTTPException(status_code=404, detail="Artifact bundle not found.")
    return FileResponse(
        art_path,
        filename=f"art-{token}.zip",
        media_type="application/zip",
        background=BackgroundTask(unlink_path_async, art_path),
    )


# ── 6: Browser Workspace Handoff & One-Time Claim ────────────────────────────


def _get_handoff_store(request: Request) -> dict[str, dict[str, Any]]:
    store = getattr(request.app.state, "handoff_tokens", None)
    if store is None:
        store = {}
        request.app.state.handoff_tokens = store
    return store


def _sweep_expired_handoffs(store: dict[str, dict[str, Any]], now: float) -> None:
    expired = [tok for tok, entry in store.items() if now > entry.get("expires_at", 0.0)]
    for tok in expired:
        store.pop(tok, None)


def _resolve_handoff_token(
    request: Request, token: str, *, consume: bool
) -> dict[str, Any]:
    if not _HEX32_RE.fullmatch(token):
        raise HTTPException(status_code=404, detail="Handoff token not found.")
    now = time.time()
    store = _get_handoff_store(request)
    with _HANDOFF_LOCK:
        _sweep_expired_handoffs(store, now)
        entry = store.pop(token, None) if consume else store.get(token)
    if entry is None:
        raise HTTPException(
            status_code=404,
            detail="Handoff token is invalid, expired, or already claimed.",
        )
    return entry


@router.post("/api/workspace/handoff")
async def create_workspace_handoff(request: Request) -> dict[str, str]:
    manager: WorkspaceManager = get_workspace_manager(request)
    tmp_dir = _get_tmp_dir(request)
    _sweep_stale_tmp(tmp_dir)

    handoff_zip = tmp_dir / f"handoff-{uuid.uuid4().hex}.zip"
    size = await _write_request_body_to_file(request, handoff_zip, manager.max_workspace_bytes)
    workspace, _ = manager.resolve_or_create(None)

    try:
        if size > 0:
            with _open_validated_bundle(handoff_zip, manager.max_workspace_bytes) as (zf, entries):
                # Detect cross-slot path collisions (case-insensitive) so unique paths stay clean
                # and colliding paths become e.g. slot0_foo.vg2, slot1_foo.vg2.
                slots_by_rel: dict[str, set[str]] = {}
                for slot, safe_rel, _ in entries:
                    slots_by_rel.setdefault(safe_rel.as_posix().lower(), set()).add(slot)

                used_dest_lower: set[str] = set()
                for slot, safe_rel, info in entries:
                    key = safe_rel.as_posix().lower()
                    dest_rel = (
                        safe_rel.with_name(f"slot{slot}_{safe_rel.name}")
                        if len(slots_by_rel[key]) > 1
                        else safe_rel
                    )
                    candidate = dest_rel
                    suffix_idx = 1
                    while candidate.as_posix().lower() in used_dest_lower:
                        candidate = dest_rel.with_name(
                            f"{dest_rel.stem}_{suffix_idx}{dest_rel.suffix}"
                        )
                        suffix_idx += 1
                    used_dest_lower.add(candidate.as_posix().lower())

                    with zf.open(info, "r") as src:
                        manager.save_stream(
                            workspace,
                            src,
                            candidate.as_posix(),
                            overwrite=True,
                        )
    except BaseException as exc:
        shutil.rmtree(workspace.root, ignore_errors=True)
        if isinstance(exc, WorkspacePathError):
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        raise
    finally:
        handoff_zip.unlink(missing_ok=True)

    token = secrets.token_hex(16)
    now = time.time()
    store = _get_handoff_store(request)
    with _HANDOFF_LOCK:
        _sweep_expired_handoffs(store, now)
        store[token] = {
            "workspace_id": workspace.id,
            "expires_at": now + HANDOFF_TTL_SECONDS,
        }

    return {
        "token": token,
        "claim_url": f"/api/workspace/claim/{token}",
    }


@router.head("/api/workspace/claim/{token}", include_in_schema=False)
def head_workspace_claim(token: str, request: Request) -> Response:
    return preview_workspace_claim(token, request)


@router.get("/api/workspace/claim/{token}")
def preview_workspace_claim(token: str, request: Request) -> Response:
    _resolve_handoff_token(request, token, consume=False)
    if request.method == "HEAD":
        return Response(status_code=200, media_type="text/html", headers=_CLAIM_HEADERS)

    html = (
        "<!doctype html>\n"
        '<html><head><meta charset="utf-8">'
        '<meta name="referrer" content="no-referrer">'
        "<title>Opening Workbench…</title></head>\n"
        "<body>"
        f'<form id="claim" method="post" action="/api/workspace/claim/{token}">'
        '<noscript><button type="submit">Continue to Workbench</button></noscript>'
        "</form>"
        "<script>document.getElementById('claim').submit();</script>"
        "</body></html>\n"
    )
    return HTMLResponse(content=html, status_code=200, headers=_CLAIM_HEADERS)


@router.post("/api/workspace/claim/{token}")
def claim_workspace(token: str, request: Request) -> RedirectResponse:
    entry = _resolve_handoff_token(request, token, consume=True)
    manager: WorkspaceManager = get_workspace_manager(request)
    workspace_id = entry["workspace_id"]
    ws_root = manager.root / workspace_id
    if not ws_root.is_dir() or ws_root.is_symlink():
        raise HTTPException(status_code=404, detail="Target workspace no longer exists.")

    workspace, _ = manager.resolve_or_create(workspace_id)
    response = RedirectResponse(url="/", status_code=303, headers=_CLAIM_HEADERS)
    manager.set_session_cookie(response, workspace.id)
    return response


__all__ = ["CliPlanRequest", "default_cli_planner", "router"]
