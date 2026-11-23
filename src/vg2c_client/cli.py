"""Thin CLI entrypoint & interactive SQLPathFinder/cwd file selector."""

from __future__ import annotations

import os
import sys
import webbrowser
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from vg2c_client.config import (
    WRAPPER_VERSION,
    ClientConfig,
    load_config,
    save_user_config,
)
from vg2c_client.spf_scanner import (
    DEFAULT_SPF_EXTENSIONS,
    SpfWindowSnapshot,
    list_open_spf_files,
)
from vg2c_client.transport import (
    HttpSend,
    StagedInput,
    TransportError,
    download_and_extract_artifacts,
    endpoint_path,
    fetch_manifest,
    handoff_to_workbench,
    invoke_cli,
    plan_cli,
)
from vg2c_client.updater import (
    apply_update_if_needed,
    cleanup_stale_updates,
    maybe_run_cached_trampoline,
)

_UI_GLOBS = tuple(f"*{ext}" for ext in DEFAULT_SPF_EXTENSIONS)


@dataclass(frozen=True)
class CandidateFile:
    source_path: Path
    rel_path: str
    default_out_dir: Path
    from_spf: bool = False


def _norm_key(path: Path) -> str:
    resolved = str(path.resolve())
    return resolved.lower() if os.name == "nt" else resolved


def _resolve_path(raw: str | Path, cwd: Path) -> Path:
    p = Path(raw)
    return p.resolve() if p.is_absolute() else (cwd / p).resolve()


def _scan_dir_globs(
    directory: Path, globs: Sequence[str], *, recursive: bool
) -> list[Path]:
    seen: set[str] = set()
    matched: list[Path] = []
    for pattern in globs:
        it = directory.rglob(pattern) if recursive else directory.glob(pattern)
        for path in sorted(it):
            if path.is_file():
                key = _norm_key(path)
                if key not in seen:
                    seen.add(key)
                    matched.append(path.resolve())
    matched.sort(key=lambda p: p.relative_to(directory.resolve()).as_posix().lower())
    return matched


def _stage_candidates(candidates: Sequence[CandidateFile]) -> list[StagedInput]:
    return [
        StagedInput(
            slot=str(idx),
            source_path=cand.source_path,
            rel_path=cand.rel_path,
            default_out_dir=cand.default_out_dir,
        )
        for idx, cand in enumerate(candidates)
    ]


def _pick_candidates(
    candidates: Sequence[CandidateFile],
    *,
    cwd: Path,
    input_fn: Callable[[str], str],
    stdout: TextIO,
) -> tuple[str, list[CandidateFile]]:
    print("\nDetected source files:", file=stdout)
    multi_dir = len({_norm_key(c.source_path.parent) for c in candidates}) > 1
    for idx, cand in enumerate(candidates, 1):
        tag = "[Open in SQLPathFinder] " if cand.from_spf else ""
        show_parent = (
            cand.from_spf
            or multi_dir
            or cand.source_path.parent.resolve() != cwd.resolve()
        )
        loc = f"  ({cand.source_path})" if show_parent else ""
        print(f"  [{idx}] {tag}{cand.rel_path}{loc}", file=stdout)
    print("  [O] Open in Web Workbench", file=stdout)
    print("  [Q] Quit", file=stdout)
    print(file=stdout)

    prompt = (
        "Select files (* for all, space-separated indexes, 'o' for Web Workbench, "
        "or 'q' to quit): "
    )
    while True:
        try:
            raw = input_fn(prompt).strip()
        except EOFError:
            return "cli", list(candidates)

        if not raw:
            print("  No selection entered. Please try again.", file=stdout)
            continue

        if raw.lower() in ("q", "quit"):
            return "quit", []

        if raw == "*":
            return "cli", list(candidates)

        tokens = raw.split()
        open_ui = any(t.lower() == "o" for t in tokens)
        idx_tokens = [t for t in tokens if t.lower() != "o"]

        if open_ui and idx_tokens in ([], ["*"]):
            return "ui", list(candidates)

        selected: list[CandidateFile] = []
        seen: set[int] = set()
        valid = True
        for token in idx_tokens:
            if not token.isdigit():
                print(
                    f"  Invalid input '{token}'. Use integers, '*', 'o', or 'q'.",
                    file=stdout,
                )
                valid = False
                break
            idx = int(token)
            if idx < 1 or idx > len(candidates):
                print(
                    f"  Index {idx} is out of range (1-{len(candidates)}).",
                    file=stdout,
                )
                valid = False
                break
            if idx in seen:
                print(f"  Duplicate index {idx}.", file=stdout)
                valid = False
                break
            seen.add(idx)
            selected.append(candidates[idx - 1])

        if valid and selected:
            return ("ui" if open_ui else "cli"), selected


def _run_configure(
    cfg: ClientConfig,
    *,
    appdata_dir: Path | None,
    env: Mapping[str, str] | None,
    input_fn: Callable[[str], str],
    stdout: TextIO,
) -> int:
    if cfg.cli_server_override:
        new_url = cfg.cli_server_override
        hdr_patch: dict[str, str] | None = None
    else:
        entered = input_fn(f"VG2C Server URL [{cfg.server_url}]: ").strip()
        new_url = entered or cfg.server_url
        token = input_fn("Bearer token (optional, press Enter to keep/skip): ").strip()
        hdr_patch = {"Authorization": f"Bearer {token}"} if token else None

    saved = save_user_config(new_url, hdr_patch, appdata_dir=appdata_dir, env=env)
    print(f"Saved VG2C configuration to {saved} (server_url={new_url.rstrip('/')})", file=stdout)
    return 0


def _collect_path_candidates(
    raw_path: str | Path,
    *,
    cwd: Path,
    globs: Sequence[str] = (),
    recursive: bool = False,
    seen: set[str] | None = None,
    from_spf: bool = False,
) -> list[CandidateFile]:
    resolved = _resolve_path(raw_path, cwd)
    seen_keys = seen if seen is not None else set()
    if resolved.is_file():
        key = _norm_key(resolved)
        if key in seen_keys:
            return []
        seen_keys.add(key)
        return [CandidateFile(resolved, resolved.name, resolved.parent, from_spf=from_spf)]
    if resolved.is_dir():
        out: list[CandidateFile] = []
        for f in _scan_dir_globs(resolved, globs, recursive=recursive):
            key = _norm_key(f)
            if key not in seen_keys:
                seen_keys.add(key)
                out.append(
                    CandidateFile(
                        f, f.relative_to(resolved).as_posix(), resolved, from_spf=from_spf
                    )
                )
        return out
    raise FileNotFoundError(f"Input path '{resolved}' not found.")


def _launch_workbench(
    cfg: ClientConfig,
    candidates: Sequence[CandidateFile],
    *,
    handoff_endpoint: str,
    http_send: HttpSend | None,
    browser_open: Callable[[str], Any],
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    try:
        url = handoff_to_workbench(
            cfg.server_url,
            cfg.headers,
            cfg.pipeline_argv,
            _stage_candidates(candidates),
            handoff_endpoint=handoff_endpoint,
            http_send=http_send,
            browser_open=browser_open,
        )
        print(f"Opened VG2C Web Workbench: {url}", file=stdout)
        return 0
    except (TransportError, ValueError) as exc:
        print(f"ERROR: {exc}", file=stderr)
        return 1


def main(
    argv: Sequence[str] | None = None,
    *,
    cwd: Path | None = None,
    exe_dir: Path | None = None,
    appdata_dir: Path | None = None,
    cache_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    interactive: bool | None = None,
    http_send: HttpSend | None = None,
    input_fn: Callable[[str], str] = input,
    browser_open: Callable[[str], Any] = webbrowser.open,
    spf_window_provider: Callable[[], Iterable[SpfWindowSnapshot | Mapping[str, Any]]]
    | None = None,
    stdout: TextIO = sys.stdout,
    stderr: TextIO = sys.stderr,
) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    trampoline_rc = maybe_run_cached_trampoline(
        raw_argv, cache_dir=cache_dir, env=env
    )
    if trampoline_rc is not None:
        return trampoline_rc

    cleanup_stale_updates(cache_dir=cache_dir, env=env)

    try:
        cfg = load_config(raw_argv, exe_dir=exe_dir, appdata_dir=appdata_dir, env=env)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=stderr)
        return 2

    if cfg.show_wrapper_version:
        print(f"vg2c-wrapper {WRAPPER_VERSION}", file=stdout)
        return 0

    if cfg.configure:
        return _run_configure(
            cfg, appdata_dir=appdata_dir, env=env, input_fn=input_fn, stdout=stdout
        )

    active_cwd = (cwd if cwd is not None else Path.cwd()).resolve()
    standalone_update = cfg.force_update and not cfg.ui_mode and not cfg.pipeline_argv

    try:
        manifest = fetch_manifest(cfg.server_url, cfg.headers, http_send=http_send)
    except TransportError as exc:
        print(
            f"ERROR: {exc}\nHint: check server status or set URL with "
            "'vg2c --server <url>' / 'vg2c --configure'.",
            file=stderr,
        )
        return 1

    update_rc = apply_update_if_needed(
        manifest,
        server_url=cfg.server_url,
        headers=cfg.headers,
        argv=raw_argv,
        force_update=cfg.force_update,
        no_update=cfg.no_update,
        reexec_after_update=not standalone_update,
        cache_dir=cache_dir,
        env=env,
        http_send=http_send,
        stdout=stdout,
        stderr=stderr,
    )
    if update_rc is not None:
        return update_rc

    handoff_ep = endpoint_path(manifest, "handoff", "/api/workspace/handoff")

    def _open_ui(items: Sequence[CandidateFile]) -> int:
        return _launch_workbench(
            cfg,
            items,
            handoff_endpoint=handoff_ep,
            http_send=http_send,
            browser_open=browser_open,
            stdout=stdout,
            stderr=stderr,
        )

    if cfg.ui_mode:
        try:
            seen_ui: set[str] = set()
            ui_candidates = [
                cand
                for raw in cfg.pipeline_argv
                if not raw.startswith("-")
                for cand in _collect_path_candidates(
                    raw, cwd=active_cwd, globs=_UI_GLOBS, seen=seen_ui
                )
            ]
        except FileNotFoundError as exc:
            print(f"ERROR: {exc}", file=stderr)
            return 1
        return _open_ui(ui_candidates)

    is_tty = bool(sys.stdin.isatty()) if interactive is None else interactive
    plan_ep = endpoint_path(manifest, "plan", "/api/cli/plan")
    try:
        plan = plan_cli(
            cfg.server_url,
            cfg.headers,
            cfg.pipeline_argv,
            interactive=is_tty,
            plan_endpoint=plan_ep,
            http_send=http_send,
        )
    except TransportError as exc:
        print(f"ERROR: {exc}", file=stderr)
        return 1

    if plan.get("action") == "exit":
        for key, stream in (("stdout", stdout), ("stderr", stderr)):
            if text := str(plan.get(key) or ""):
                stream.write(text if text.endswith("\n") else f"{text}\n")
                stream.flush()
        return int(plan.get("exit_code", 0))

    input_arg = plan.get("input_arg")
    output_arg = plan.get("output_arg")
    include_globs = list(plan.get("include_globs") or ["*.txt", "*.vg2"])
    spf_exts = [str(e).lower() for e in (plan.get("spf_extensions") or [])]
    recursive = bool(plan.get("recursive", False))
    prompt_select = bool(plan.get("prompt_select", False))
    allow_zero = bool(plan.get("allow_zero_inputs", False))

    explicit_out_dir = (
        _resolve_path(output_arg, active_cwd)
        if isinstance(output_arg, str) and output_arg
        else None
    )

    candidates: list[CandidateFile] = []
    single_explicit_file = False

    if isinstance(input_arg, str) and input_arg:
        in_path = _resolve_path(input_arg, active_cwd)
        single_explicit_file = in_path.is_file()
        try:
            candidates = _collect_path_candidates(
                in_path, cwd=active_cwd, globs=include_globs, recursive=recursive
            )
        except FileNotFoundError:
            if not allow_zero:
                print(f"ERROR: input directory '{in_path}' not found.", file=stderr)
                return 1
        else:
            if not single_explicit_file and not candidates and not allow_zero:
                print(f"No matching source files found in {in_path}", file=stdout)
                return 0
    else:
        seen_keys: set[str] = set()
        if spf_exts or spf_window_provider is not None:
            for entry in list_open_spf_files(
                window_provider=spf_window_provider,
                cwd=active_cwd,
                allowed_extensions=spf_exts or None,
            ):
                for p_str in entry.get("paths", ()):
                    if Path(p_str).is_file():
                        candidates.extend(
                            _collect_path_candidates(
                                p_str, cwd=active_cwd, seen=seen_keys, from_spf=True
                            )
                        )
        if include_globs:
            candidates.extend(
                _collect_path_candidates(
                    active_cwd,
                    cwd=active_cwd,
                    globs=include_globs,
                    recursive=recursive,
                    seen=seen_keys,
                )
            )
        if not candidates and not allow_zero:
            print(
                f"No source files found in {active_cwd} (and no open SQLPathFinder "
                "files detected).",
                file=stdout,
            )
            if prompt_select:
                try:
                    choice = input_fn(
                        "Enter 'o' to open Web Workbench, or press Enter/'q' to quit: "
                    ).strip()
                except EOFError:
                    return 0
                if choice.lower() == "o":
                    return _open_ui([])
            else:
                print("Use 'vg2c --ui' to open the Web Workbench.", file=stdout)
            return 0

    selected = candidates
    if prompt_select and candidates and not single_explicit_file:
        mode, selected = _pick_candidates(
            candidates, cwd=active_cwd, input_fn=input_fn, stdout=stdout
        )
        if mode == "quit":
            return 0
        if mode == "ui":
            return _open_ui(selected)

    staged = _stage_candidates(selected)
    slot_dirs = {item.slot: item.default_out_dir for item in staged}
    invoke_ep = endpoint_path(manifest, "invoke", "/api/cli/invoke")
    artifacts_ep = endpoint_path(manifest, "artifacts", "/api/cli/artifacts")

    try:
        done = invoke_cli(
            cfg.server_url,
            cfg.headers,
            cfg.pipeline_argv,
            staged,
            invoke_endpoint=invoke_ep,
            http_send=http_send,
            stdout=stdout,
            stderr=stderr,
        )
        token = done.get("artifact_token")
        if isinstance(token, str) and token:
            download_and_extract_artifacts(
                cfg.server_url,
                cfg.headers,
                token,
                slot_dirs=slot_dirs,
                explicit_out_dir=explicit_out_dir,
                cwd=active_cwd,
                artifacts_endpoint=artifacts_ep,
                http_send=http_send,
            )
    except (TransportError, ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=stderr)
        return 1

    succeeded = int(done.get("succeeded", 0))
    failed = int(done.get("failed", 0))
    if staged or succeeded or failed:
        print("\n--- Summary ---", file=stdout)
        print(f"  Succeeded : {succeeded}", file=stdout)
        print(f"  Failed    : {failed}", file=stdout)

    return int(done.get("exit_code", 1 if failed else 0))
