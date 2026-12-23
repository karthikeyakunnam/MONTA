const { contextBridge, ipcRenderer } = require('electron');

function sanitizeSelectOptions(options) {
  if (options === undefined || options === null) {
    return {};
  }
  if (typeof options !== 'object' || Array.isArray(options)) {
    throw new TypeError('selectVideos expects an options object.');
  }
  const clean = {};
  if (typeof options.multiple === 'boolean') {
    clean.multiple = options.multiple;
  }
  if (typeof options.title === 'string') {
    clean.title = options.title.slice(0, 80);
  }
  if (typeof options.buttonLabel === 'string') {
    clean.buttonLabel = options.buttonLabel.slice(0, 40);
  }
  return clean;
}

function sanitizeServiceOptions(options) {
  if (options === undefined || options === null) {
    return {};
  }
  if (typeof options !== 'object' || Array.isArray(options)) {
    throw new TypeError('startLocalServices expects an options object.');
  }
  const clean = {};
  if (typeof options.startWorker === 'boolean') {
    clean.startWorker = options.startWorker;
  }
  return clean;
}

contextBridge.exposeInMainWorld('montaDesktop', Object.freeze({
  selectVideos: (options) => ipcRenderer.invoke('monta:select-videos', sanitizeSelectOptions(options)),
  getPlatform: () => process.platform,
  checkBackendHealth: () => ipcRenderer.invoke('monta:check-backend-health'),
  runPreflight: () => ipcRenderer.invoke('monta:run-preflight'),
  startLocalServices: (options) => ipcRenderer.invoke('monta:start-local-services', sanitizeServiceOptions(options)),
  stopLocalServices: () => ipcRenderer.invoke('monta:stop-local-services'),
  checkForUpdates: () => ipcRenderer.invoke('monta:check-for-updates'),
}));
