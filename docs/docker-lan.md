# LAN Docker deployment

This deployment is an internal testing service. It serves the web editor and remote CLI translation API over plain HTTP and does not authenticate users by default. Keep the published port restricted to the intended Intel network.

## Prerequisites

- Docker Desktop is running in Linux-container mode.
- The PC can reach `mfg-github.mfg.intel.com` and `tmg-repo.mfg.intel.com` while building the image.
- Docker can trust the applicable Intel corporate certificate and use any required proxy settings.
- Create `secrets/git-credentials` outside source control with the Git credential-store entry that permits the DataSyncX repository download. The file is mounted only while building and is not included in the image.

For example, copy `.env.docker.example` to `.env`, set `VG2C_GIT_CREDENTIALS_FILE` to that local secret file, then run:

```powershell
docker compose up -d --build
docker compose ps
docker compose logs -f vg2c-ui
```

The application stores persistent runtime state in `./data` (mounted at `/data`), which is intentionally excluded from Git:
- `./data/workspaces` — cookie-scoped user workspaces (`inputs/` and `generated/`).
- `./data/tmp` — transient CLI translation bundles, artifact archives, and workspace downloads (avoiding the small `/tmp` tmpfs).
- `./data/client` — optional Windows thin wrapper executable (`vg2c.exe`) and version metadata (`vg2c.exe.meta.json`) served to LAN clients.

Use `docker compose down` to stop the container; do not delete `data` unless it is acceptable to remove every active workspace.

## Access and firewall

Find the PC's Intel-LAN IPv4 address:

```powershell
Get-NetIPAddress -AddressFamily IPv4 | Where-Object {$_.IPAddress -notlike '127.*'}
```

Users on the same allowed network open `http://<PC-IP>:8765`. Change the host port through `APP_PORT` in `.env`.

If Windows Defender Firewall blocks the connection, create a narrow inbound TCP rule for the selected port and the approved Intel network scope, for example:

```powershell
New-NetFirewallRule -DisplayName 'PYTHONPathFinder LAN test' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8765 -Profile Domain
```

Coordinate with the Intel network/firewall owner if the PC is reachable locally but not from another device. Do not expose this plain-HTTP test deployment beyond the intended network.

## Thin Windows CLI wrapper (`vg2c.exe`)

End users can translate local `.txt`/`.vg2` scripts or open active SQLPathFinder files against the hosted container using the stdlib-only thin wrapper `vg2c.exe` (no local Python, `pandas`, or `datasyncx` install required for translation):

1. **Build `vg2c.exe` on a Windows machine** (with `pyinstaller` installed):
   ```powershell
   python -m vg2c.cli --build
   ```
   This produces `dist/vg2c.exe`, `dist/vg2c.exe.sha256`, and `dist/vg2c.json.example` (`upx=False`, stdlib-only).
2. **Host `vg2c.exe` from the Docker service for download and self-update**:
   Copy `dist/vg2c.exe` into `./data/client/vg2c.exe` on the Docker host (optionally alongside `./data/client/vg2c.exe.meta.json` containing `{"wrapper_version": "1.0.0", "min_wrapper_version": "1.0.0"}`).
   - `GET /api/client/manifest` publishes `wrapper_version`, `min_wrapper_version`, `exe_available`, `exe_sha256`, and endpoint URLs.
   - `GET /api/client/vg2c.exe` streams the binary so users can download it once or update automatically (`vg2c --update`).
3. **Configure client server URL**:
   Place `vg2c.json` next to `vg2c.exe` (for example on a shared drive) with `{"server_url": "http://<PC-IP>:8765", "headers": {}}`, or run `vg2c --configure`, set `VG2C_SERVER_URL`, or pass `--server http://<PC-IP>:8765`.
4. **Zero-touch pipeline updates**:
   CLI argument planning (`POST /api/cli/plan`), compilation (`POST /api/cli/invoke` + `GET /api/cli/artifacts/{token}`), and browser session handoff (`vg2c --ui` via `POST /api/workspace/handoff` and `/api/workspace/claim/{token}`) execute inside the container. Updating the Docker image (`docker compose up -d --build`) delivers new compiler features, flags, and Web Workbench updates without rebuilding `vg2c.exe`.

## Workspace behavior

Each browser receives a random, HTTP-only session cookie (`vg2c_workspace`) and a separate workspace. Users upload `.txt`, `.vg2`, `.vgq`, `.vge`, `.vgec`, `.spf`, `.csv`, `.tab`, `.dat`, `.xlsx`, `.xls`, or image attachment files, translate selected VG2 `.txt`/`.vg2` files, and download generated files or a workspace archive. Paths are resolved only below that browser's workspace.

Workspaces expire after 24 hours of inactivity by default. Configure retention, cleanup frequency, per-file upload size, total workspace size, and upload count in `.env`. The application does not execute generated Python; it only translates and edits it. The internal execution-service boundary is intentionally disabled until a separate resource, credential, and audit design is approved.

## Verification and updates

After startup, verify `http://127.0.0.1:8765/api/health` and `http://127.0.0.1:8765/api/client/manifest`, upload a known VG2 fixture from a browser (or run `vg2c.exe --server http://127.0.0.1:8765`), translate it, and inspect the resulting Python. Repeat from a second browser profile or LAN device and verify that neither browser can see the other's files.

For an update, rebuild with `docker compose up -d --build`. Docker must be able to reach the Intel dependency services for every uncached build. Inspect `docker compose logs vg2c-ui` if the health check does not become healthy.
