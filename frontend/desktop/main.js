const fs = require('node:fs/promises');
const path = require('node:path');
const { app, BrowserWindow, dialog, ipcMain, shell } = require('electron');
const { LocalServiceManager, runPreflight } = require('./preflight');

const DEFAULT_WEB_URL = 'http://localhost:3000';
const DEFAULT_API_URL = 'http://localhost:8000';
const BACKGROUND_COLOR = '#06070b';
const ALLOWED_VIDEO_EXTENSIONS = Object.freeze(['mp4', 'mov', 'mkv']);
const ALLOWED_VIDEO_EXTENSION_SET = new Set(ALLOWED_VIDEO_EXTENSIONS);

const webUrl = (process.env.MONTA_WEB_URL || DEFAULT_WEB_URL).replace(/\/+$/, '');
const apiUrl = (process.env.MONTA_API_URL || DEFAULT_API_URL).replace(/\/+$/, '');
const allowedWebOrigin = (() => {
  try {
    return new URL(webUrl).origin;
  } catch {
    return DEFAULT_WEB_URL;
  }
})();

let mainWindow = null;
let isQuitting = false;
const serviceManager = new LocalServiceManager({ apiUrl });

function loadAutoUpdater() {
  if (!app.isPackaged) {
    return null;
  }
  try {
    const { autoUpdater } = require('electron-updater');
    return autoUpdater;
  } catch (err) {
    console.warn(`[MONTA Desktop] electron-updater unavailable: ${err.message}`);
    return null;
  }
}

async function checkForUpdates() {
  if (!app.isPackaged) {
    return {
      supported: false,
      packaged: false,
      status: 'dev-mode',
      currentVersion: app.getVersion(),
      message: 'Auto-updates are disabled in unpackaged development builds.',
    };
  }

  const autoUpdater = loadAutoUpdater();
  if (!autoUpdater) {
    return {
      supported: false,
      packaged: true,
      status: 'unavailable',
      currentVersion: app.getVersion(),
      message: 'electron-updater module is not installed.',
    };
  }

  try {
    autoUpdater.autoDownload = false;
    const result = await autoUpdater.checkForUpdates();
    const latestVersion = result?.updateInfo?.version || app.getVersion();
    const updateAvailable = Boolean(result?.updateInfo && latestVersion !== app.getVersion());

    return {
      supported: true,
      packaged: true,
      status: updateAvailable ? 'update-available' : 'up-to-date',
      currentVersion: app.getVersion(),
      latestVersion,
      updateAvailable,
      releaseNotes: result?.updateInfo?.releaseNotes || null,
    };
  } catch (err) {
    return {
      supported: true,
      packaged: true,
      status: 'error',
      currentVersion: app.getVersion(),
      error: err instanceof Error ? err.message : String(err),
    };
  }
}

function isPlainObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function sanitizeDialogText(value, fallback, maxLen = 80) {
  if (typeof value !== 'string') {
    return fallback;
  }
  const trimmed = value.trim().slice(0, maxLen);
  return trimmed || fallback;
}

function validateSelectVideosOptions(rawOptions) {
  if (rawOptions === undefined || rawOptions === null) {
    return {
      multiple: true,
      title: 'Select Video Clips',
      buttonLabel: 'Import Clips',
    };
  }
  if (!isPlainObject(rawOptions)) {
    throw new TypeError('selectVideos options must be an object.');
  }
  return {
    multiple: rawOptions.multiple !== false,
    title: sanitizeDialogText(rawOptions.title, 'Select Video Clips', 80),
    buttonLabel: sanitizeDialogText(rawOptions.buttonLabel, 'Import Clips', 40),
  };
}

function validateServiceStartOptions(rawOptions) {
  if (rawOptions === undefined || rawOptions === null) {
    return { startWorker: true };
  }
  if (!isPlainObject(rawOptions)) {
    throw new TypeError('startLocalServices options must be an object.');
  }
  return {
    startWorker: rawOptions.startWorker !== false,
  };
}

function assertAuthorizedSender(event) {
  const senderUrl = event?.senderFrame?.url || event?.sender?.getURL?.() || '';
  if (!senderUrl) {
    throw new Error('Unauthorized IPC sender.');
  }
  if (senderUrl.startsWith('data:text/html')) {
    return;
  }
  let origin;
  try {
    origin = new URL(senderUrl).origin;
  } catch {
    throw new Error('Invalid IPC sender URL.');
  }
  if (origin !== allowedWebOrigin) {
    throw new Error(`Unauthorized IPC origin: ${origin}`);
  }
}

async function checkBackendHealth(timeoutMs = 3000) {
  const healthUrl = `${apiUrl}/api/v1/health`;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);

  try {
    const response = await fetch(healthUrl, {
      method: 'GET',
      headers: { Accept: 'application/json' },
      signal: controller.signal,
    });

    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }

    return {
      ok: response.ok,
      status: response.status,
      url: healthUrl,
      data,
      error: response.ok ? null : `HTTP ${response.status}`,
    };
  } catch (err) {
    return {
      ok: false,
      status: 0,
      url: healthUrl,
      data: null,
      error: err instanceof Error ? err.message : String(err),
    };
  } finally {
    clearTimeout(timer);
  }
}

function buildOfflineFallbackHtml(targetUrl, errorDescription) {
  const safeUrl = String(targetUrl).replace(/[&<>"']/g, '');
  const safeErr = String(errorDescription || 'Unable to connect').replace(/[&<>"']/g, '');

  return `<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <title>MONTA Desktop — Waiting for Studio</title>
    <style>
      html, body {
        margin: 0;
        height: 100%;
        background: ${BACKGROUND_COLOR};
        color: #f3f4f6;
        font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", sans-serif;
        display: grid;
        place-items: center;
      }
      .card {
        max-width: 480px;
        padding: 32px;
        border-radius: 16px;
        background: #0d1018;
        border: 1px solid rgba(255, 255, 255, 0.08);
        box-shadow: 0 24px 60px rgba(0, 0, 0, 0.45);
      }
      h1 { margin: 0 0 10px; font-size: 20px; font-weight: 600; }
      p { margin: 0 0 14px; font-size: 14px; line-height: 1.5; color: #9ca3af; }
      code {
        display: inline-block;
        padding: 2px 6px;
        border-radius: 6px;
        background: rgba(255, 255, 255, 0.06);
        color: #e5e7eb;
        font-size: 12px;
      }
      button {
        margin-top: 8px;
        padding: 10px 16px;
        border-radius: 10px;
        border: none;
        background: #2563eb;
        color: #ffffff;
        font-size: 14px;
        font-weight: 500;
        cursor: pointer;
      }
      button:hover { background: #1d4ed8; }
    </style>
  </head>
  <body>
    <main class="card">
      <h1>MONTA Studio is not reachable</h1>
      <p>Could not load <code>${safeUrl}</code> (${safeErr}). Start the Next.js web app and retry.</p>
      <p>Run <code>npm run dev</code> in <code>frontend/web</code>, or set <code>MONTA_WEB_URL</code>.</p>
      <button onclick="window.location.href='${safeUrl}'">Retry Connection</button>
    </main>
  </body>
</html>`;
}

function createMainWindow() {
  const isMac = process.platform === 'darwin';

  const windowOptions = {
    width: 1440,
    height: 920,
    minWidth: 1024,
    minHeight: 680,
    show: false,
    backgroundColor: BACKGROUND_COLOR,
    title: 'MONTA',
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
      allowRunningInsecureContent: false,
    },
  };

  if (isMac) {
    windowOptions.titleBarStyle = 'hiddenInset';
    windowOptions.trafficLightPosition = { x: 16, y: 16 };
  }

  mainWindow = new BrowserWindow(windowOptions);

  mainWindow.once('ready-to-show', () => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.show();
    }
  });

  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//i.test(url)) {
      shell.openExternal(url);
    }
    return { action: 'deny' };
  });

  mainWindow.webContents.on('will-navigate', (event, targetUrl) => {
    if (targetUrl.startsWith('data:text/html')) {
      return;
    }
    try {
      const targetOrigin = new URL(targetUrl).origin;
      if (targetOrigin !== allowedWebOrigin) {
        event.preventDefault();
        if (/^https?:\/\//i.test(targetUrl)) {
          shell.openExternal(targetUrl);
        }
      }
    } catch {
      event.preventDefault();
    }
  });

  mainWindow.webContents.on('did-fail-load', (_event, errorCode, errorDescription, validatedURL, isMainFrame) => {
    if (!isMainFrame || errorCode === -3) {
      return;
    }
    const target = validatedURL || webUrl;
    const html = buildOfflineFallbackHtml(target, errorDescription);
    mainWindow?.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(html)}`);
  });

  mainWindow.on('closed', () => {
    mainWindow = null;
  });

  mainWindow.loadURL(webUrl);
  return mainWindow;
}

function registerIpcHandlers() {
  ipcMain.handle('monta:select-videos', async (event, rawOptions) => {
    assertAuthorizedSender(event);
    const options = validateSelectVideosOptions(rawOptions);
    const owner = mainWindow && !mainWindow.isDestroyed() ? mainWindow : undefined;

    const properties = ['openFile'];
    if (options.multiple) {
      properties.push('multiSelections');
    }

    const result = await dialog.showOpenDialog(owner, {
      title: options.title,
      buttonLabel: options.buttonLabel,
      properties,
      filters: [
        { name: 'Supported Video Clips (.mp4, .mov, .mkv)', extensions: [...ALLOWED_VIDEO_EXTENSIONS] },
      ],
    });

    if (result.canceled || result.filePaths.length === 0) {
      return { canceled: true, filePaths: [], files: [], rejectedPaths: [] };
    }

    const acceptedPaths = [];
    const rejectedPaths = [];
    for (const filePath of result.filePaths) {
      const ext = path.extname(filePath).replace(/^\./, '').toLowerCase();
      if (ALLOWED_VIDEO_EXTENSION_SET.has(ext)) {
        acceptedPaths.push(filePath);
      } else {
        rejectedPaths.push(filePath);
      }
    }

    const files = await Promise.all(
      acceptedPaths.map(async (filePath) => {
        const ext = path.extname(filePath).replace(/^\./, '').toLowerCase();
        try {
          const stats = await fs.stat(filePath);
          return {
            path: filePath,
            name: path.basename(filePath),
            size: stats.size,
            extension: ext,
          };
        } catch {
          return {
            path: filePath,
            name: path.basename(filePath),
            size: null,
            extension: ext,
          };
        }
      })
    );

    return {
      canceled: acceptedPaths.length === 0,
      filePaths: acceptedPaths,
      files,
      rejectedPaths,
    };
  });

  ipcMain.handle('monta:check-backend-health', async (event) => {
    assertAuthorizedSender(event);
    return checkBackendHealth();
  });

  ipcMain.handle('monta:get-platform', (event) => {
    assertAuthorizedSender(event);
    return process.platform;
  });

  ipcMain.handle('monta:run-preflight', async (event) => {
    assertAuthorizedSender(event);
    return runPreflight();
  });

  ipcMain.handle('monta:start-local-services', async (event, rawOptions) => {
    assertAuthorizedSender(event);
    const options = validateServiceStartOptions(rawOptions);
    return serviceManager.start(options);
  });

  ipcMain.handle('monta:stop-local-services', async (event) => {
    assertAuthorizedSender(event);
    return serviceManager.stop();
  });

  ipcMain.handle('monta:check-for-updates', async (event) => {
    assertAuthorizedSender(event);
    return checkForUpdates();
  });
}

const hasSingleInstanceLock = app.requestSingleInstanceLock();

if (!hasSingleInstanceLock) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) {
        mainWindow.restore();
      }
      mainWindow.focus();
    }
  });

  app.on('before-quit', (event) => {
    const status = serviceManager.getStatus();
    if (!isQuitting && (status.backendRunning || status.workerRunning)) {
      event.preventDefault();
      isQuitting = true;
      serviceManager.stop().finally(() => {
        app.quit();
      });
    }
  });

  app.whenReady().then(async () => {
    registerIpcHandlers();
    createMainWindow();

    const [health, preflight] = await Promise.all([
      checkBackendHealth(),
      runPreflight(),
    ]);

    if (!health.ok) {
      console.warn(`[MONTA Desktop] Backend health check failed (${health.url}): ${health.error}`);
    } else {
      console.log(`[MONTA Desktop] Backend healthy (${health.url})`);
    }

    console.log(
      `[MONTA Desktop] Preflight: ready=${preflight.ready}, arch=${preflight.hardware.arch}, ` +
        `ffmpeg=${preflight.ffmpeg.available ? preflight.ffmpeg.version : 'missing'}, ` +
        `ollama=${preflight.ollama.available ? `${preflight.ollama.models.length} models` : 'unavailable'}`
    );

    if (app.isPackaged) {
      const updateStatus = await checkForUpdates();
      console.log(`[MONTA Desktop] Update check: ${updateStatus.status}`);
    }

    app.on('activate', () => {
      if (BrowserWindow.getAllWindows().length === 0) {
        createMainWindow();
      }
    });
  });

  app.on('window-all-closed', () => {
    if (process.platform !== 'darwin') {
      app.quit();
    }
  });
}
