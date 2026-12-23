const { execFile, spawn } = require('node:child_process');
const os = require('node:os');
const path = require('node:path');
const { promisify } = require('node:util');

const execFileAsync = promisify(execFile);

const DEFAULT_OLLAMA_URL = 'http://localhost:11434';
const DEFAULT_API_URL = 'http://localhost:8000';
const DEFAULT_REPO_ROOT = path.resolve(__dirname, '..', '..');

function detectHardware() {
  const cpus = os.cpus() || [];
  const arch = os.arch();
  const platform = os.platform();
  const cpuModel = cpus[0]?.model || 'unknown';
  const totalMemoryBytes = os.totalmem();
  const freeMemoryBytes = os.freemem();
  const totalMemoryGB = Number((totalMemoryBytes / (1024 ** 3)).toFixed(2));
  const freeMemoryGB = Number((freeMemoryBytes / (1024 ** 3)).toFixed(2));
  const isAppleSilicon = platform === 'darwin' && arch === 'arm64';

  return {
    platform,
    arch,
    release: os.release(),
    cpuModel,
    cpuCores: cpus.length,
    totalMemoryBytes,
    freeMemoryBytes,
    totalMemoryGB,
    freeMemoryGB,
    isAppleSilicon,
    meetsMinimumSpec: cpus.length >= 4 && totalMemoryGB >= 8,
  };
}

async function checkFfmpeg(ffmpegBin = process.env.FFMPEG_PATH || 'ffmpeg', timeoutMs = 5000) {
  try {
    const { stdout, stderr } = await execFileAsync(ffmpegBin, ['-version'], {
      timeout: timeoutMs,
      windowsHide: true,
    });
    const output = (stdout || stderr || '').trim();
    const firstLine = output.split(/\r?\n/)[0] || '';
    const versionMatch = firstLine.match(/ffmpeg version\s+([^\s]+)/i);
    return {
      available: true,
      binary: ffmpegBin,
      version: versionMatch ? versionMatch[1] : firstLine || 'unknown',
      rawHeader: firstLine,
      error: null,
    };
  } catch (err) {
    return {
      available: false,
      binary: ffmpegBin,
      version: null,
      rawHeader: null,
      error: err instanceof Error ? err.message : String(err),
    };
  }
}

async function checkOllama(ollamaUrl = process.env.OLLAMA_BASE_URL || DEFAULT_OLLAMA_URL, timeoutMs = 4000) {
  const baseUrl = String(ollamaUrl || DEFAULT_OLLAMA_URL).replace(/\/+$/, '');
  const tagsUrl = `${baseUrl}/api/tags`;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);

  try {
    const response = await fetch(tagsUrl, {
      method: 'GET',
      headers: { Accept: 'application/json' },
      signal: controller.signal,
    });

    if (!response.ok) {
      return {
        available: false,
        url: baseUrl,
        models: [],
        error: `HTTP ${response.status}`,
      };
    }

    const payload = await response.json();
    const models = Array.isArray(payload?.models)
      ? payload.models.map((entry) => ({
          name: String(entry.name || entry.model || ''),
          size: typeof entry.size === 'number' ? entry.size : null,
          modifiedAt: entry.modified_at || null,
        }))
      : [];

    return {
      available: true,
      url: baseUrl,
      models,
      modelNames: models.map((m) => m.name).filter(Boolean),
      error: null,
    };
  } catch (err) {
    return {
      available: false,
      url: baseUrl,
      models: [],
      modelNames: [],
      error: err instanceof Error ? err.message : String(err),
    };
  } finally {
    clearTimeout(timer);
  }
}

async function runPreflight(options = {}) {
  const hardware = detectHardware();
  const [ffmpeg, ollama] = await Promise.all([
    checkFfmpeg(options.ffmpegBin),
    checkOllama(options.ollamaUrl),
  ]);

  const warnings = [];
  if (!hardware.meetsMinimumSpec) {
    warnings.push('System has fewer than 4 CPU cores or less than 8 GB RAM; rendering and local AI may be slow.');
  }
  if (!ffmpeg.available) {
    warnings.push('FFmpeg was not found on PATH. Install FFmpeg to enable media probing and video rendering.');
  }
  if (!ollama.available) {
    warnings.push('Ollama is not reachable at localhost:11434. Start Ollama to enable local AI analysis and story generation.');
  } else if (ollama.models.length === 0) {
    warnings.push('Ollama is running but no models are installed. Pull a vision and text model before running the pipeline.');
  }

  return {
    checkedAt: new Date().toISOString(),
    ready: ffmpeg.available && ollama.available,
    hardware,
    ffmpeg,
    ollama,
    warnings,
  };
}

class LocalServiceManager {
  constructor(options = {}) {
    this.repoRoot = options.repoRoot || process.env.MONTA_REPO_ROOT || DEFAULT_REPO_ROOT;
    this.pythonBin = options.pythonBin || process.env.MONTA_PYTHON_BIN || (process.platform === 'win32' ? 'python' : 'python3');
    this.apiUrl = (options.apiUrl || process.env.MONTA_API_URL || DEFAULT_API_URL).replace(/\/+$/, '');
    this.processes = {
      backend: null,
      worker: null,
    };
    this.shuttingDown = false;
  }

  async _isBackendReachable(timeoutMs = 2000) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const res = await fetch(`${this.apiUrl}/api/v1/health`, { signal: controller.signal });
      return res.ok;
    } catch {
      return false;
    } finally {
      clearTimeout(timer);
    }
  }

  _spawnService(name, args, cwd) {
    if (this.processes[name] && !this.processes[name].killed && this.processes[name].exitCode === null) {
      return { started: false, alreadyRunning: true, pid: this.processes[name].pid };
    }

    const child = spawn(this.pythonBin, args, {
      cwd,
      env: { ...process.env },
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
    });

    child.stdout?.on('data', (chunk) => {
      const text = chunk.toString().trim();
      if (text) {
        console.log(`[MONTA ${name}] ${text}`);
      }
    });

    child.stderr?.on('data', (chunk) => {
      const text = chunk.toString().trim();
      if (text) {
        console.warn(`[MONTA ${name}] ${text}`);
      }
    });

    child.on('exit', (code, signal) => {
      console.log(`[MONTA ${name}] exited (code=${code}, signal=${signal})`);
      if (this.processes[name] === child) {
        this.processes[name] = null;
      }
    });

    child.on('error', (err) => {
      console.error(`[MONTA ${name}] spawn error: ${err.message}`);
      if (this.processes[name] === child) {
        this.processes[name] = null;
      }
    });

    this.processes[name] = child;
    return { started: true, alreadyRunning: false, pid: child.pid || null };
  }

  async start(options = {}) {
    this.shuttingDown = false;
    const startWorker = options.startWorker !== false;
    const backendDir = path.join(this.repoRoot, 'backend');

    const alreadyHealthy = await this._isBackendReachable();
    let backendResult;
    if (alreadyHealthy) {
      backendResult = { started: false, alreadyRunning: true, external: true, pid: null };
    } else {
      backendResult = this._spawnService(
        'backend',
        ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000'],
        backendDir
      );
    }

    let workerResult = { started: false, skipped: !startWorker, pid: null };
    if (startWorker) {
      workerResult = this._spawnService(
        'worker',
        ['-m', 'celery', '-A', 'workers.celery_app', 'worker', '--pool=solo', '--loglevel=info'],
        this.repoRoot
      );
    }

    return {
      ok: true,
      backend: backendResult,
      worker: workerResult,
    };
  }

  async _stopProcess(name, graceMs = 4000) {
    const child = this.processes[name];
    if (!child || child.exitCode !== null) {
      this.processes[name] = null;
      return { stopped: true, wasRunning: false };
    }

    return new Promise((resolve) => {
      let settled = false;
      const finish = (forced) => {
        if (settled) return;
        settled = true;
        clearTimeout(killTimer);
        if (this.processes[name] === child) {
          this.processes[name] = null;
        }
        resolve({ stopped: true, wasRunning: true, forced });
      };

      child.once('exit', () => finish(false));

      const killTimer = setTimeout(() => {
        try {
          child.kill('SIGKILL');
        } catch {
          // ignore if already exited
        }
        finish(true);
      }, graceMs);

      try {
        child.kill('SIGTERM');
      } catch {
        finish(false);
      }
    });
  }

  async stop() {
    if (this.shuttingDown) {
      return { ok: true, alreadyStopping: true };
    }
    this.shuttingDown = true;
    const [worker, backend] = await Promise.all([
      this._stopProcess('worker'),
      this._stopProcess('backend'),
    ]);
    this.shuttingDown = false;
    return {
      ok: true,
      backend,
      worker,
    };
  }

  getStatus() {
    return {
      backendRunning: Boolean(this.processes.backend && this.processes.backend.exitCode === null),
      backendPid: this.processes.backend?.pid || null,
      workerRunning: Boolean(this.processes.worker && this.processes.worker.exitCode === null),
      workerPid: this.processes.worker?.pid || null,
    };
  }
}

module.exports = {
  detectHardware,
  checkFfmpeg,
  checkOllama,
  runPreflight,
  LocalServiceManager,
};
