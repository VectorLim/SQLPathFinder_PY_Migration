"""Configuration and wrapper flag resolution for vg2c_client."""

from __future__ import annotations

import contextlib
import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

WRAPPER_VERSION = "1.0.0"
DEFAULT_SERVER_URL = "http://127.0.0.1:8765"


@dataclass(frozen=True)
class ClientConfig:
    server_url: str
    headers: dict[str, str]
    pipeline_argv: list[str]
    ui_mode: bool = False
    force_update: bool = False
    no_update: bool = False
    show_wrapper_version: bool = False
    configure: bool = False
    cli_server_override: str | None = None


def default_exe_dir(env: Mapping[str, str] | None = None) -> Path:
    env_map = os.environ if env is None else env
    origin = env_map.get("VG2C_ORIGIN_DIR", "").strip()
    if origin:
        return Path(origin).resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    if sys.argv and sys.argv[0]:
        return Path(sys.argv[0]).resolve().parent
    return Path(__file__).resolve().parent


def user_config_path(
    *, appdata_dir: Path | None = None, env: Mapping[str, str] | None = None
) -> Path:
    if appdata_dir is not None:
        base = appdata_dir
    else:
        env_map = os.environ if env is None else env
        appdata = env_map.get("APPDATA", "").strip()
        base = Path(appdata) if appdata else (Path.home() / ".config")
    return base / "vg2c" / "config.json"


def _read_json_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Warning: ignoring invalid config file '{path}': {exc}", file=sys.stderr)
        return {}


def _clean_headers(raw: Any) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    return {str(k): str(v) for k, v in raw.items() if k and v is not None}


def load_config(
    argv: Sequence[str],
    *,
    exe_dir: Path | None = None,
    appdata_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> ClientConfig:
    env_map = os.environ if env is None else env
    cli_server: str | None = None
    ui_mode = False
    force_update = False
    no_update = False
    show_wrapper_version = False
    configure = False
    pipeline_argv: list[str] = []

    i = 0
    n = len(argv)
    while i < n:
        arg = argv[i]
        if arg == "--":
            pipeline_argv.extend(argv[i:])
            break
        i += 1
        if arg == "--server":
            if i >= n:
                raise ValueError("--server requires a URL argument.")
            cli_server = argv[i].strip()
            i += 1
        elif arg.startswith("--server="):
            cli_server = arg.split("=", 1)[1].strip()
            if not cli_server:
                raise ValueError("--server requires a non-empty URL.")
        elif arg == "--ui":
            ui_mode = True
        elif arg.startswith("--ui="):
            ui_mode = True
            if target := arg.split("=", 1)[1].strip():
                pipeline_argv.append(target)
        elif arg == "--update":
            force_update = True
        elif arg == "--no-update":
            no_update = True
        elif arg == "--wrapper-version":
            show_wrapper_version = True
        elif arg == "--configure":
            configure = True
        else:
            pipeline_argv.append(arg)

    sidecar_dir = exe_dir if exe_dir is not None else default_exe_dir(env_map)
    sidecar_cfg = _read_json_file(sidecar_dir / "vg2c.json")
    user_cfg = _read_json_file(user_config_path(appdata_dir=appdata_dir, env=env_map))

    raw_url = (
        cli_server
        or env_map.get("VG2C_SERVER_URL", "").strip()
        or str(sidecar_cfg.get("server_url") or "").strip()
        or str(user_cfg.get("server_url") or "").strip()
        or DEFAULT_SERVER_URL
    )
    server_url = raw_url.rstrip("/") or DEFAULT_SERVER_URL

    headers = {
        **_clean_headers(sidecar_cfg.get("headers")),
        **_clean_headers(user_cfg.get("headers")),
    }
    auth_token = env_map.get("VG2C_AUTH_TOKEN", "").strip()
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"

    return ClientConfig(
        server_url=server_url,
        headers=headers,
        pipeline_argv=pipeline_argv,
        ui_mode=ui_mode,
        force_update=force_update,
        no_update=no_update,
        show_wrapper_version=show_wrapper_version,
        configure=configure,
        cli_server_override=cli_server,
    )


def save_user_config(
    server_url: str,
    headers: Mapping[str, str] | None = None,
    *,
    appdata_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    cfg_path = user_config_path(appdata_dir=appdata_dir, env=env)
    existing = _read_json_file(cfg_path)
    merged_headers = _clean_headers(existing.get("headers"))
    if headers is not None:
        for k, v in headers.items():
            if v:
                merged_headers[str(k)] = str(v)
            else:
                merged_headers.pop(str(k), None)

    payload: dict[str, Any] = {"server_url": server_url.strip().rstrip("/")}
    if merged_headers:
        payload["headers"] = merged_headers

    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_name(f".{cfg_path.name}.tmp.{os.getpid()}")
    try:
        tmp_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp_path, cfg_path)
    finally:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
    return cfg_path
