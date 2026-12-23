# MONTA Electron Desktop App

Native Electron wrapper for the MONTA Next.js studio (`frontend/web`), providing:
- Hardened Electron renderer isolation (`contextIsolation: true`, `nodeIntegration: false`, `sandbox: true`, origin-validated IPC, strict `.mp4`/`.mov`/`.mkv` video allowlist)
- First-run hardware, FFmpeg, and Ollama preflight checks (`preflight.js`)
- Local backend/worker startup and clean shutdown manager (`LocalServiceManager`)
- Auto-update integration via `electron-updater` (gracefully disabled in unpackaged dev mode)
- macOS `hiddenInset` titlebar and `#06070b` dark-first window chrome

## Exposed Preload API (`window.montaDesktop`)

- `selectVideos(options)` — native file dialog restricted to `.mp4`, `.mov`, `.mkv`
- `getPlatform()` — current OS platform string
- `checkBackendHealth()` — checks `MONTA_API_URL/api/v1/health`
- `runPreflight()` — detects CPU/RAM/Apple Silicon, FFmpeg binary & version, and Ollama models
- `startLocalServices(options)` — launches local FastAPI backend and Celery worker if not already running
- `stopLocalServices()` — cleanly terminates managed local backend and worker processes
- `checkForUpdates()` — checks for packaged releases via `electron-updater`

## Prerequisites

1. Start the local MONTA backend (default `http://localhost:8000`) and Celery worker, or allow `startLocalServices()` to manage them.
2. Start the Next.js studio in `frontend/web`:
   ```bash
   cd frontend/web
   npm run dev
   ```

## Install & Run (Development)

```bash
cd frontend/desktop
npm install
npm start
```

Custom web/API origins:

```bash
MONTA_WEB_URL=http://localhost:3000 MONTA_API_URL=http://localhost:8000 npm start
```

## Syntax & Preflight Verification

```bash
cd frontend/desktop
npm run check
npm run preflight
```

## Building Release Installers

### macOS (Apple Silicon `arm64` — `.dmg` + `.zip`)

```bash
cd frontend/desktop
npm install
npm run build:mac
```

Artifacts are written to `frontend/desktop/dist/`:
- `MONTA-<version>-arm64.dmg` (drag-and-drop installer)
- `MONTA-<version>-arm64-mac.zip` (used by `electron-updater` for macOS in-place upgrades)

For signed/notarized production builds, export `CSC_LINK`, `CSC_KEY_PASSWORD`, `APPLE_ID`, `APPLE_APP_SPECIFIC_PASSWORD`, and `APPLE_TEAM_ID` before running `npm run build:mac`.

### Windows (`x64` — NSIS installer)

```bash
cd frontend/desktop
npm install
npm run build:win
```

Artifacts are written to `frontend/desktop/dist/`:
- `MONTA-Setup-<version>-x64.exe` (interactive NSIS installer with `oneClick: false`, custom install directory, Start Menu & Desktop shortcuts, and clean app-data removal on uninstall)

## Auto-Update Configuration

`package.json` configures `build.publish` for GitHub Releases (`provider: "github"`, `owner: "monta-ai"`, `repo: "monta"`).
- In unpackaged dev runs (`app.isPackaged === false`), `checkForUpdates()` returns `{ supported: false, status: "dev-mode" }` without making network calls.
- In packaged builds, `checkForUpdates()` queries the configured publish provider via `electron-updater` with `autoDownload = false`.

## Clean Install, Upgrade, and Uninstall Verification

1. **Clean Install**
   - **macOS (`arm64`)**: Mount `MONTA-<version>-arm64.dmg`, drag `MONTA.app` to `/Applications`, launch, and verify `window.montaDesktop.runPreflight()` reports Apple Silicon hardware, FFmpeg version, and Ollama models.
   - **Windows (`x64`)**: Run `MONTA-Setup-<version>-x64.exe`, confirm custom install path prompt (`oneClick: false`), launch from Start Menu, and verify preflight passes.
2. **Upgrade**
   - Bump `version` in `package.json`, rebuild the installer/zip, publish or serve the update feed, and verify `window.montaDesktop.checkForUpdates()` detects the newer version and upgrades in place without losing project data.
3. **Clean Uninstall**
   - **macOS**: Quit MONTA (confirming managed local processes terminate cleanly), move `/Applications/MONTA.app` to Trash, and remove `~/Library/Application Support/monta-desktop`.
   - **Windows**: Run Uninstall from *Settings → Apps → MONTA*, confirm shortcuts, install directory, and app data (`deleteAppDataOnUninstall: true`) are removed cleanly.
