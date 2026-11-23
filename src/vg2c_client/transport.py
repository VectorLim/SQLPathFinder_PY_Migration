"""HTTP/ZIP/NDJSON wire transport for vg2c_client (100% Python stdlib)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, TextIO

from vg2c_client.config import WRAPPER_VERSION


class TransportError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class HttpResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes | bytearray | BinaryIO | Iterable[bytes]

    def __post_init__(self) -> None:
        if isinstance(self.body, (bytes, bytearray)):
            self.body = io.BytesIO(bytes(self.body))

    def close(self) -> None:
        close_fn = getattr(self.body, "close", None)
        if callable(close_fn):
            close_fn()

    def __enter__(self) -> HttpResponse:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def read_bytes(self) -> bytes:
        try:
            read_fn = getattr(self.body, "read", None)
            if callable(read_fn):
                data = read_fn()
                return bytes(data) if isinstance(data, (bytes, bytearray)) else str(data).encode()
            return b"".join(self.body)
        finally:
            self.close()

    def iter_lines(self) -> Iterator[str]:
        try:
            readline_fn = getattr(self.body, "readline", None)
            if callable(readline_fn):
                while raw := readline_fn():
                    text = (
                        raw.decode("utf-8", errors="replace")
                        if isinstance(raw, (bytes, bytearray))
                        else str(raw)
                    ).strip()
                    if text:
                        yield text
                return
            buf = b""
            for chunk in self.body:
                buf += chunk
                while b"\n" in buf:
                    raw_line, buf = buf.split(b"\n", 1)
                    if text := raw_line.decode("utf-8", errors="replace").strip():
                        yield text
            if tail := buf.decode("utf-8", errors="replace").strip():
                yield tail
        finally:
            self.close()


HttpSend = Callable[[str, str, Mapping[str, str], bytes | None, float], Any]


@dataclass(frozen=True)
class StagedInput:
    slot: str
    source_path: Path
    rel_path: str
    default_out_dir: Path


def _extract_error_detail(raw: bytes) -> str:
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return "empty error response"
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and "detail" in parsed:
            return str(parsed["detail"])
    except json.JSONDecodeError:
        pass
    return text[:300]


def default_http_send(
    method: str,
    url: str,
    headers: Mapping[str, str],
    body: bytes | None = None,
    timeout: float = 30.0,
) -> HttpResponse:
    req = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
        return HttpResponse(
            status=int(resp.status),
            headers=dict(resp.headers.items()),
            body=resp,
        )
    except urllib.error.HTTPError as exc:
        err_bytes = exc.read() if exc.fp is not None else b""
        detail = _extract_error_detail(err_bytes)
        raise TransportError(
            f"HTTP {exc.code} from {url}: {detail}", status_code=exc.code
        ) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise TransportError(f"Cannot reach server at {url}: {exc}") from exc


def _join_url(server_url: str, endpoint: str) -> str:
    return f"{server_url.rstrip('/')}/{endpoint.lstrip('/')}"


def _coerce_response(raw: Any) -> HttpResponse:
    if isinstance(raw, HttpResponse):
        return raw
    if isinstance(raw, tuple) and len(raw) == 3:
        status, hdrs, body = raw
        return HttpResponse(status=int(status), headers=dict(hdrs), body=body)
    raise TypeError(f"Unsupported HTTP response object: {type(raw).__name__}")


def _send(
    http_send: HttpSend | None,
    method: str,
    url: str,
    headers: Mapping[str, str],
    body: bytes | None = None,
    timeout: float = 30.0,
) -> HttpResponse:
    sender = default_http_send if http_send is None else http_send
    resp = _coerce_response(sender(method, url, dict(headers), body, timeout))
    if resp.status >= 400:
        detail = _extract_error_detail(resp.read_bytes())
        raise TransportError(f"HTTP {resp.status} from {url}: {detail}", status_code=resp.status)
    return resp


def endpoint_path(manifest: Mapping[str, Any], key: str, default: str) -> str:
    endpoints = manifest.get("endpoints")
    if isinstance(endpoints, Mapping):
        val = endpoints.get(key)
        if isinstance(val, str) and val.startswith("/"):
            return val
    return default


def fetch_manifest(
    server_url: str,
    headers: Mapping[str, str],
    *,
    timeout: float = 3.0,
    http_send: HttpSend | None = None,
) -> dict[str, Any]:
    url = _join_url(server_url, "/api/client/manifest")
    req_headers = {**headers, "Accept": "application/json"}
    with _send(http_send, "GET", url, req_headers, None, timeout) as resp:
        data = json.loads(resp.read_bytes())
    if not isinstance(data, dict):
        raise TransportError("Invalid manifest payload from server.")
    return data


def download_exe(
    server_url: str,
    headers: Mapping[str, str],
    exe_endpoint: str = "/api/client/vg2c.exe",
    *,
    timeout: float = 60.0,
    http_send: HttpSend | None = None,
) -> bytes:
    url = _join_url(server_url, exe_endpoint)
    with _send(http_send, "GET", url, headers, None, timeout) as resp:
        return resp.read_bytes()


def plan_cli(
    server_url: str,
    headers: Mapping[str, str],
    pipeline_argv: Sequence[str],
    *,
    interactive: bool,
    wrapper_version: str = WRAPPER_VERSION,
    plan_endpoint: str = "/api/cli/plan",
    timeout: float = 15.0,
    http_send: HttpSend | None = None,
) -> dict[str, Any]:
    url = _join_url(server_url, plan_endpoint)
    payload = json.dumps(
        {
            "argv": list(pipeline_argv),
            "interactive": bool(interactive),
            "wrapper_version": wrapper_version,
        }
    ).encode("utf-8")
    req_headers = {
        **headers,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    with _send(http_send, "POST", url, req_headers, payload, timeout) as resp:
        data = json.loads(resp.read_bytes())
    if not isinstance(data, dict) or "action" not in data:
        raise TransportError("Invalid CLI plan response from server.")
    return data


def _sanitize_rel_posix(rel_path: str) -> str:
    norm = rel_path.replace("\\", "/").lstrip("/")
    parts = PurePosixPath(norm).parts
    if not parts or ".." in parts or any(":" in p for p in parts):
        raise ValueError(f"Unsafe relative input path: {rel_path!r}")
    return "/".join(parts)


def build_input_zip(pipeline_argv: Sequence[str], items: Sequence[StagedInput]) -> bytes:
    buf = io.BytesIO()
    req_items: list[dict[str, str]] = []
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for item in items:
            safe_rel = _sanitize_rel_posix(item.rel_path)
            req_items.append({"slot": str(item.slot), "rel_path": safe_rel})
            zf.write(item.source_path, arcname=f"inputs/{item.slot}/{safe_rel}")
        meta = {"argv": list(pipeline_argv), "items": req_items}
        zf.writestr("_vg2c_request.json", json.dumps(meta).encode("utf-8"))
    return buf.getvalue()


def invoke_cli(
    server_url: str,
    headers: Mapping[str, str],
    pipeline_argv: Sequence[str],
    items: Sequence[StagedInput],
    *,
    invoke_endpoint: str = "/api/cli/invoke",
    timeout: float = 300.0,
    http_send: HttpSend | None = None,
    stdout: TextIO = sys.stdout,
    stderr: TextIO = sys.stderr,
) -> dict[str, Any]:
    url = _join_url(server_url, invoke_endpoint)
    zip_body = build_input_zip(pipeline_argv, items)
    req_headers = {
        **headers,
        "Content-Type": "application/zip",
        "Accept": "application/x-ndjson",
    }
    done_event: dict[str, Any] | None = None
    with _send(http_send, "POST", url, req_headers, zip_body, timeout) as resp:
        for line in resp.iter_lines():
            event = json.loads(line)
            if not isinstance(event, dict):
                continue
            etype = event.get("type")
            if etype == "heartbeat":
                continue
            if etype == "log":
                msg = str(event.get("message", ""))
                stream = stderr if event.get("level") == "error" else stdout
                print(msg, file=stream, flush=True)
            elif etype == "diagnostic":
                lvl = str(event.get("level", "warning")).upper()
                code = str(event.get("code", "")).strip()
                msg = str(event.get("message", ""))
                tag = f"[{lvl} {code}]" if code else f"[{lvl}]"
                print(f"{tag} {msg}", file=stderr, flush=True)
            elif etype == "done":
                done_event = event
    if done_event is None:
        raise TransportError("Invoke stream ended without a 'done' completion event.")
    return done_event


def _atomic_extract_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_name(f".{dest.name}.vg2c-tmp.{os.getpid()}")
    try:
        with zf.open(info) as src, open(tmp_path, "wb") as out:
            while chunk := src.read(65536):
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp_path, dest)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


def download_and_extract_artifacts(
    server_url: str,
    headers: Mapping[str, str],
    artifact_token: str,
    *,
    slot_dirs: Mapping[str, Path],
    explicit_out_dir: Path | None,
    cwd: Path,
    artifacts_endpoint: str = "/api/cli/artifacts",
    timeout: float = 120.0,
    http_send: HttpSend | None = None,
) -> list[Path]:
    safe_token = urllib.parse.quote(artifact_token, safe="")
    url = _join_url(server_url, f"{artifacts_endpoint.rstrip('/')}/{safe_token}")
    with _send(http_send, "GET", url, headers, None, timeout) as resp:
        zip_bytes = resp.read_bytes()

    extracted: list[Path] = []
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for info in zf.infolist():
            raw_name = info.filename
            if info.is_dir() or raw_name.endswith("/"):
                continue
            if (
                not raw_name
                or raw_name.startswith(("/", "\\"))
                or ":" in raw_name
                or "\x00" in raw_name
            ):
                raise TransportError(f"Blocked unsafe artifact path: {raw_name!r}")

            parts = PurePosixPath(raw_name.replace("\\", "/")).parts
            if ".." in parts or "." in parts:
                raise TransportError(f"Blocked Zip-Slip traversal in artifact: {raw_name!r}")

            if len(parts) >= 3 and parts[0] == "outputs":
                slot = parts[1]
                rel_parts = parts[2:]
                if explicit_out_dir is not None:
                    base_dir = explicit_out_dir.resolve()
                elif slot in slot_dirs:
                    base_dir = slot_dirs[slot].resolve()
                else:
                    raise TransportError(f"Unknown artifact slot {slot!r} for {raw_name!r}")
            elif len(parts) >= 2 and parts[0] == "root":
                rel_parts = parts[1:]
                base_dir = (explicit_out_dir if explicit_out_dir is not None else cwd).resolve()
            else:
                raise TransportError(f"Unexpected artifact archive layout: {raw_name!r}")

            dest = (base_dir / Path(*rel_parts)).resolve()
            if dest == base_dir or not dest.is_relative_to(base_dir):
                raise TransportError(f"Blocked Zip-Slip escape in artifact: {raw_name!r}")

            _atomic_extract_member(zf, info, dest)
            extracted.append(dest)

    return extracted


def handoff_to_workbench(
    server_url: str,
    headers: Mapping[str, str],
    pipeline_argv: Sequence[str],
    items: Sequence[StagedInput],
    *,
    handoff_endpoint: str = "/api/workspace/handoff",
    timeout: float = 60.0,
    http_send: HttpSend | None = None,
    browser_open: Callable[[str], Any] = webbrowser.open,
) -> str:
    url = _join_url(server_url, handoff_endpoint)
    zip_body = build_input_zip(pipeline_argv, items)
    req_headers = {
        **headers,
        "Content-Type": "application/zip",
        "Accept": "application/json",
    }
    with _send(http_send, "POST", url, req_headers, zip_body, timeout) as resp:
        data = json.loads(resp.read_bytes())
    claim_url = str(data.get("claim_url") or "")
    if not claim_url:
        raise TransportError("Server handoff response missing 'claim_url'.")
    full_url = _join_url(server_url, claim_url) if claim_url.startswith("/") else claim_url
    browser_open(full_url)
    return full_url
