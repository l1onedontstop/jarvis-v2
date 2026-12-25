const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("hud", {
  config: () => ipcRenderer.invoke("hud-config"),
  readAsset: (p) => ipcRenderer.invoke("read-asset", p),
  stats: () => ipcRenderer.invoke("stats"),
  onCommand: (cb) => ipcRenderer.on("hud-cmd", (_e, cmd) => cb(cmd)),
});
