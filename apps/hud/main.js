const { app, BrowserWindow, ipcMain, screen } = require("electron");
const path = require("node:path");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");

const ROOT = path.resolve(__dirname, "..", "..");
const ASSETS = path.join(ROOT, "ui", "overlay", "assets");
const RUN = path.join(ROOT, "run");
const PID_FILE = path.join(RUN, "hud.pid");
const PORT = 17889;

let win = null;

function listFrames(dir) {
  try {
    return fs
      .readdirSync(dir)
      .filter((f) => /\.png$/i.test(f))
      .sort()
      .map((f) => path.join(dir, f));
  } catch {
    return [];
  }
}

// CPU usage snapshot for the status panel
let prevCpu = os.cpus();
function cpuPercent() {
  const now = os.cpus();
  let idle = 0;
  let total = 0;
  for (let i = 0; i < now.length && i < prevCpu.length; i++) {
    const a = prevCpu[i].times;
    const b = now[i].times;
    const t = b.user + b.nice + b.sys + b.idle + b.irq;
    const p = a.user + a.nice + a.sys + a.idle + a.irq;
    idle += b.idle - a.idle;
    total += t - p;
  }
  prevCpu = now;
  return total > 0 ? Math.max(0, Math.min(100, (1 - idle / total) * 100)) : 0;
}

function createWindow() {
  const display = screen.getPrimaryDisplay();
  const { x, y, width, height } = display.bounds;
  win = new BrowserWindow({
    x,
    y,
    width,
    height,
    frame: false,
    transparent: true,
    resizable: false,
    movable: false,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    skipTaskbar: true,
    focusable: false,
    hasShadow: false,
    show: false,
    backgroundColor: "#00000000",
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      backgroundThrottling: false,
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  win.setIgnoreMouseEvents(true);
  win.setAlwaysOnTop(true, "screen-saver");
  try {
    // Exclude HUD from screen captures/screenshots (WDA_EXCLUDEFROMCAPTURE on Windows)
    // so screen-reading tools never capture our own overlay. Set env to 0 to disable.
    if (process.env.JARVIS_HUD_CAPTURE_PROTECTION !== "0") {
      win.setContentProtection(true);
    }
  } catch {}
  win.setBounds({ x, y, width, height });
  win.loadFile(path.join(__dirname, "index.html"));
  win.once("ready-to-show", () => {
    if (!win || win.isDestroyed()) return;
    win.setBounds({ x, y, width, height });
    win.showInactive();
    win.setAlwaysOnTop(true, "screen-saver");
    win.setIgnoreMouseEvents(true);
  });
}

const server = net.createServer((sock) => {
  sock.on("data", (buf) => {
    const text = buf.toString("utf8");
    for (const line of text.split(/\r?\n/)) {
      const cmd = line.trim();
      if (cmd && win && !win.isDestroyed()) {
        win.webContents.send("hud-cmd", cmd);
      }
    }
  });
  sock.on("error", () => {});
});

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.commandLine.appendSwitch("disable-renderer-backgrounding");
  app.commandLine.appendSwitch("disable-background-timer-throttling");
  app.whenReady().then(() => {
    try {
      fs.mkdirSync(RUN, { recursive: true });
      fs.writeFileSync(PID_FILE, String(process.pid));
    } catch {}
    ipcMain.handle("hud-config", () => {
      const b = screen.getPrimaryDisplay().bounds;
      return {
        width: b.width,
        height: b.height,
        jarvis: listFrames(path.join(ASSETS, "jarvis")),
        ironman: listFrames(path.join(ASSETS, "ironman")),
      };
    });
    ipcMain.handle("read-asset", (_e, p) => {
      try {
        return fs.readFileSync(p);
      } catch {
        return null;
      }
    });
    const memTotal = os.totalmem();
    ipcMain.handle("stats", () => ({
      memPct: (1 - os.freemem() / memTotal) * 100,
      memUsedGB: (memTotal - os.freemem()) / 1073741824,
      memTotalGB: memTotal / 1073741824,
      cpuPct: cpuPercent(),
    }));
    server.on("error", () => {
      // port already held by another HUD instance: exit quietly
      app.quit();
    });
    server.listen(PORT, "127.0.0.1", () => {
      createWindow();
    });
  });
  app.on("window-all-closed", () => app.quit());
  app.on("will-quit", () => {
    try {
      if (fs.existsSync(PID_FILE) && fs.readFileSync(PID_FILE, "utf8").trim() === String(process.pid)) {
        fs.unlinkSync(PID_FILE);
      }
    } catch {}
  });
}
