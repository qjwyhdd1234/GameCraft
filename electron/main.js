"use strict";

const {
  app,
  BaseWindow,
  WebContentsView,
  ipcMain,
  clipboard,
  nativeImage,
  shell,
  session,
  Menu,
  Tray,
} = require("electron");
const { spawn, execFileSync } = require("child_process");
const fs = require("fs");
const http = require("http");
const os = require("os");
const path = require("path");

const DEFAULT_BACKEND_PORT = Number(process.env.GAMECRAFT_PORT || process.env.DREAMCRAFT_PORT || 47890);
let backendPort = DEFAULT_BACKEND_PORT;
let backendToken = "";
function getBackendUrl() {
  return `http://127.0.0.1:${backendPort}`;
}
const DEFAULT_GEMINI_URL = "https://gemini.google.com/app";
const IMAGE_EXTS = new Set([".png", ".jpg", ".jpeg", ".webp"]);

// Windows Administrator / Win10 mitigation compatibility: prevent Chromium GPU child-process error_code=18 crash while keeping hardware WebGL!
if (process.platform === "win32") {
  app.commandLine.appendSwitch("disable-gpu-sandbox");
}

const dataBase = process.platform === "win32"
  ? process.env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local")
  : process.platform === "darwin"
  ? path.join(os.homedir(), "Library", "Application Support")
  : process.env.XDG_DATA_HOME || path.join(os.homedir(), ".local", "share");
const primary = path.join(dataBase, "GameCraft");
const legacy = path.join(dataBase, "GameAgentStudio");
const dataRoot = fs.existsSync(path.join(primary, "config.json")) || !fs.existsSync(legacy) ? primary : legacy;
const LOG_DIR = process.env.GAMECRAFT_DATA_DIR || process.env.DREAMCRAFT_DATA_DIR || process.env.GAME_AGENT_STUDIO_DATA_DIR || dataRoot;
const SHELL_LOG = path.join(LOG_DIR, "electron_shell.log");
try {
  fs.mkdirSync(LOG_DIR, { recursive: true });
  fs.writeFileSync(
    SHELL_LOG,
    `[${new Date().toISOString()}] Electron shell starting (pid=${process.pid}, electron=${process.versions.electron}, chrome=${process.versions.chrome}, LOG_DIR=${LOG_DIR})\n`,
    "utf8"
  );
} catch (err) {
  console.error("[DC] Failed to write electron_shell.log:", err && err.message ? err.message : err);
}

function logShell(msg) {
  console.error("[DC]", msg);
  try {
    fs.appendFileSync(SHELL_LOG, `[${new Date().toISOString()}] ${msg}\n`, "utf8");
  } catch (err) {
    console.error("[DC] Failed to append electron_shell.log:", err && err.message ? err.message : err);
  }
}

let mainWin = null;
let mainView = null;
let geminiView = null;
let geminiLoaded = false;
let geminiAttached = false;
let lastGeminiBounds = { visible: false, x: 0, y: 0, width: 0, height: 0 };
let spawnedBackend = null;
let shutdownPromise = null;
let shutdownDone = false;

function readServerInfo() {
  const candidates = [path.join(LOG_DIR, "server.json"), path.join(dataRoot, "server.json")];
  for (const fp of candidates) {
    try {
      if (!fs.existsSync(fp)) continue;
      const parsed = JSON.parse(fs.readFileSync(fp, "utf8"));
      if (parsed && typeof parsed === "object") {
        return parsed;
      }
    } catch {}
  }
  return null;
}

function syncBackendInfoFromDisk(expectedPid = null) {
  const info = readServerInfo();
  if (!info) return null;
  if (expectedPid !== null && Number(info.pid) !== Number(expectedPid)) {
    return null;
  }
  const p = Number(info.port);
  if (Number.isInteger(p) && p > 0 && p < 65536) {
    backendPort = p;
  }
  if (typeof info.token === "string" && info.token.trim()) {
    backendToken = info.token.trim();
  }
  return info;
}

function getBackendAuthToken() {
  if (!backendToken) {
    const info = readServerInfo();
    if (info && typeof info.token === "string" && info.token.trim()) {
      backendToken = info.token.trim();
    }
  }
  return backendToken;
}

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
  process.exit(0);
}

app.on("second-instance", () => {
  if (mainWin) {
    if (mainWin.isMinimized()) mainWin.restore();
    mainWin.focus();
  }
});

function httpJson(method, urlPath, bodyObj, timeoutMs = 4000, portOverride = null) {
  return new Promise((resolve, reject) => {
    const payload = bodyObj !== undefined ? JSON.stringify(bodyObj) : null;
    const headers = {};
    const tok = getBackendAuthToken();
    if (tok) {
      headers["X-GameCraft-Token"] = tok;
    }
    if (payload) {
      headers["Content-Type"] = "application/json";
      headers["Content-Length"] = Buffer.byteLength(payload);
    }
    const req = http.request(
      {
        hostname: "127.0.0.1",
        port: portOverride || backendPort,
        path: urlPath,
        method,
        timeout: timeoutMs,
        headers,
      },
      (res) => {
        let raw = "";
        res.on("data", (chunk) => {
          raw += chunk.toString("utf8");
        });
        res.on("end", () => {
          try {
            resolve({ status: res.statusCode || 0, data: raw ? JSON.parse(raw) : {} });
          } catch {
            resolve({ status: res.statusCode || 0, data: raw });
          }
        });
      }
    );
    req.on("error", reject);
    req.on("timeout", () => {
      req.destroy(new Error("Request timed out"));
    });
    if (payload) req.write(payload);
    req.end();
  });
}

async function isBackendHealthy(portOverride = null) {
  try {
    const r = await httpJson("GET", "/api/health", undefined, 1200, portOverride);
    return r.status === 200 && Boolean(r.data && r.data.ok);
  } catch {
    return false;
  }
}

function findBackendCommand() {
  const configuredRoot = (process.env.GAMECRAFT_REPO_ROOT || process.env.DREAMCRAFT_REPO_ROOT || "").trim();
  const hasExplicitRepoRoot = Boolean(configuredRoot);
  const repoRoot = hasExplicitRepoRoot
    ? path.resolve(configuredRoot)
    : path.resolve(__dirname, "..");
  if (process.platform === "win32") {
    const localApp = dataRoot;
    const venvPy = localApp ? path.join(localApp, "venv", "Scripts", "python.exe") : "";
    const entry = path.join(repoRoot, "gamecraft_entry.py");
    if (hasExplicitRepoRoot && fs.existsSync(entry)) {
      if (venvPy && fs.existsSync(venvPy)) {
        return { cmd: venvPy, args: [entry, "--server-only", "--port", String(DEFAULT_BACKEND_PORT)], cwd: repoRoot };
      }
      return { cmd: "python", args: [entry, "--server-only", "--port", String(DEFAULT_BACKEND_PORT)], cwd: repoRoot };
    }
    const installedGcExe = localApp ? path.join(localApp, "app", "GameCraft.exe") : "";
    if (installedGcExe && fs.existsSync(installedGcExe)) {
      return { cmd: installedGcExe, args: ["--server-only", "--port", String(DEFAULT_BACKEND_PORT)], cwd: path.dirname(installedGcExe) };
    }
    const installedExe = localApp ? path.join(localApp, "app", "造梦工坊.exe") : "";
    if (installedExe && fs.existsSync(installedExe)) {
      return { cmd: installedExe, args: ["--server-only", "--port", String(DEFAULT_BACKEND_PORT)], cwd: path.dirname(installedExe) };
    }
    if (venvPy && fs.existsSync(venvPy) && fs.existsSync(entry)) {
      return { cmd: venvPy, args: [entry, "--server-only", "--port", String(DEFAULT_BACKEND_PORT)], cwd: repoRoot };
    }
    const gcExe = path.join(repoRoot, "dist_local", "GameCraft", "GameCraft.exe");
    if (fs.existsSync(gcExe)) {
      return { cmd: gcExe, args: ["--server-only", "--port", String(DEFAULT_BACKEND_PORT)], cwd: path.dirname(gcExe) };
    }
    const distExe = path.join(repoRoot, "dist_local", "造梦工坊", "造梦工坊.exe");
    if (fs.existsSync(distExe)) {
      return { cmd: distExe, args: ["--server-only", "--port", String(DEFAULT_BACKEND_PORT)], cwd: path.dirname(distExe) };
    }
    return { cmd: "python", args: [entry, "--server-only", "--port", String(DEFAULT_BACKEND_PORT)], cwd: repoRoot };
  }

  // macOS / Linux
  const entry = path.join(repoRoot, "gamecraft_entry.py");
  const macVenv = path.join(repoRoot, ".venv-mac", "bin", "python");
  const localVenv = path.join(dataRoot, "venv", "bin", "python");
  const pyCmd = fs.existsSync(macVenv) ? macVenv : fs.existsSync(localVenv) ? localVenv : "python3";
  return { cmd: pyCmd, args: [entry, "--server-only", "--port", String(DEFAULT_BACKEND_PORT)], cwd: repoRoot };
}

async function ensureBackendRunning() {
  logShell("Checking existing backend health...");
  const diskInfo = readServerInfo();
  const diskPort = diskInfo && Number.isInteger(Number(diskInfo.port)) ? Number(diskInfo.port) : null;
  if (await isBackendHealthy(backendPort)) {
    if (diskInfo && diskPort === backendPort && typeof diskInfo.token === "string") {
      backendToken = diskInfo.token.trim();
    }
    logShell("Reusing already-running backend on " + getBackendUrl());
    return;
  }
  if (diskPort && diskPort !== backendPort && (await isBackendHealthy(diskPort))) {
    backendPort = diskPort;
    if (typeof diskInfo.token === "string") {
      backendToken = diskInfo.token.trim();
    }
    logShell("Reusing already-running backend from server.json on " + getBackendUrl());
    return;
  }
  backendPort = DEFAULT_BACKEND_PORT;
  backendToken = "";
  const spec = findBackendCommand();
  logShell(`Spawning backend: cmd=${spec.cmd} args=${JSON.stringify(spec.args)} cwd=${spec.cwd}`);
  const envCopy = { ...process.env };
  let backendExitedEarly = false;
  spawnedBackend = spawn(spec.cmd, spec.args, {
    cwd: spec.cwd,
    env: envCopy,
    windowsHide: true,
    stdio: ["ignore", "pipe", "pipe"],
  });
  const spawnedPid = spawnedBackend.pid || null;
  if (spawnedBackend.stdout) {
    spawnedBackend.stdout.on("data", (d) => {
      const text = d.toString("utf8").trim();
      logShell("BACKEND_OUT: " + text.slice(0, 300));
      const m = text.match(/running at http:\/\/127\.0\.0\.1:(\d+)/i);
      if (m) {
        const parsedPort = Number(m[1]);
        if (Number.isInteger(parsedPort) && parsedPort > 0 && parsedPort < 65536) {
          backendPort = parsedPort;
        }
        syncBackendInfoFromDisk(spawnedPid);
      }
    });
  }
  if (spawnedBackend.stderr) {
    spawnedBackend.stderr.on("data", (d) => logShell("BACKEND_ERR: " + d.toString("utf8").trim().slice(0, 1600)));
  }
  spawnedBackend.on("error", (err) => {
    logShell(`Backend spawn error: ${err && err.message ? err.message : err}`);
  });
  spawnedBackend.on("exit", (code, sig) => {
    logShell(`Backend exited: code=${code} sig=${sig}`);
    backendExitedEarly = true;
    spawnedBackend = null;
  });

  const deadline = Date.now() + 28000;
  while (Date.now() < deadline) {
    if (backendExitedEarly) {
      throw new Error("GameCraft backend exited unexpectedly during startup");
    }
    if (spawnedPid) {
      syncBackendInfoFromDisk(spawnedPid);
    }
    if (await isBackendHealthy(backendPort)) {
      syncBackendInfoFromDisk(spawnedPid);
      logShell("Backend became healthy on " + getBackendUrl());
      return;
    }
    await new Promise((r) => setTimeout(r, 300));
  }
  throw new Error("Timed out waiting for GameCraft backend on port " + backendPort);
}

function buildCleanChromeUA(rawUa) {
  return String(rawUa || "")
    .replace(/\s*Electron\/[\d.]+/gi, "")
    .replace(/\s*gamecraft-electron\/[\d.]+/gi, "")
    .trim();
}

function isGoogleHost(urlStr) {
  try {
    const h = new URL(urlStr).hostname.toLowerCase();
    return (
      h === "gemini.google.com" ||
      h === "accounts.google.com" ||
      h === "myaccount.google.com" ||
      h.endsWith(".google.com") ||
      h.endsWith(".googleusercontent.com")
    );
  } catch {
    return false;
  }
}

function isAllowedInAppPopup(urlStr) {
  const s = String(urlStr || "").trim();
  if (!s || s === "about:blank") return true;
  if (isGoogleHost(s)) return true;
  try {
    const u = new URL(s);
    const h = u.hostname.toLowerCase();
    if (h === "127.0.0.1" || h === "localhost" || h.endsWith(".trycloudflare.com")) return true;
    if (u.protocol === "https:" && u.pathname.startsWith("/oauth/")) return true;
  } catch {}
  return false;
}

function buildCleanSecChUa() {
  const chromeVer = String(process.versions.chrome || "134.0.0.0");
  const major = chromeVer.split(".")[0] || "134";
  return {
    chUa: `"Chromium";v="${major}", "Google Chrome";v="${major}", "Not:A-Brand";v="24"`,
    chUaFull: `"Chromium";v="${chromeVer}", "Google Chrome";v="${chromeVer}", "Not:A-Brand";v="24.0.0.0"`,
  };
}

function setupGeminiSessionHandlers() {
  const gSess = session.fromPartition("persist:gemini-web");
  const dlDir = path.join(os.tmpdir(), "gamecraft-gemini-dl");
  fs.mkdirSync(dlDir, { recursive: true });

  // Strip Electron branding from Client Hints (Sec-CH-UA) & User-Agent so Google/Gemini Web behaves identically to Chrome
  const cleanUa = buildCleanChromeUA(gSess.getUserAgent());
  if (cleanUa) {
    gSess.setUserAgent(cleanUa);
  }
  const ch = buildCleanSecChUa();
  gSess.webRequest.onBeforeSendHeaders((details, callback) => {
    const headers = { ...(details.requestHeaders || {}) };
    for (const key of Object.keys(headers)) {
      const lk = key.toLowerCase();
      if (lk === "user-agent" && cleanUa) {
        headers[key] = cleanUa;
      } else if (lk === "sec-ch-ua") {
        headers[key] = ch.chUa;
      } else if (lk === "sec-ch-ua-full-version-list") {
        headers[key] = ch.chUaFull;
      }
    }
    callback({ requestHeaders: headers });
  });

  // Read-only diagnostic logging of mainFrame CSP headers from gemini.google.com for quick troubleshooting
  gSess.webRequest.onHeadersReceived({ urls: ["https://gemini.google.com/*"] }, (details, callback) => {
    if (details.resourceType === "mainFrame") {
      try {
        const csp = [];
        for (const [k, v] of Object.entries(details.responseHeaders || {})) {
          if (k.toLowerCase() === "content-security-policy") {
            const arr = Array.isArray(v) ? v : [String(v)];
            for (const item of arr) csp.push(String(item).slice(0, 180));
          }
        }
        logShell(`Gemini mainFrame status=${details.statusCode} cspCount=${csp.length} csp=${JSON.stringify(csp).slice(0, 600)}`);
      } catch {}
    }
    callback({ cancel: false });
  });

  // Grant clipboard/media/notification permissions cleanly for Google/Gemini origins so composer paste/send never silently blocks
  const allowedPerms = new Set([
    "clipboard-read",
    "clipboard-sanitized-write",
    "notifications",
    "media",
    "mediaKeySystem",
  ]);
  gSess.setPermissionRequestHandler((webContents, permission, callback) => {
    const url = webContents ? webContents.getURL() : "";
    if (allowedPerms.has(permission) && (isGoogleHost(url) || !url)) {
      callback(true);
      return;
    }
    callback(false);
  });

  gSess.on("will-download", (_event, item) => {
    const origName = item.getFilename() || `gemini_image_${Date.now()}.png`;
    const ext = path.extname(origName).toLowerCase();
    const mime = String(item.getMimeType() || "").toLowerCase();
    const isImage = IMAGE_EXTS.has(ext) || mime.startsWith("image/");
    if (!isImage) return;

    const finalExt = IMAGE_EXTS.has(ext) ? ext : mime.includes("webp") ? ".webp" : mime.includes("jpeg") ? ".jpg" : ".png";
    const safeBase = path.basename(origName, ext).replace(/[^0-9A-Za-z_\-\u4e00-\u9fff]+/g, "_").slice(0, 48) || "gemini_art";
    const savePath = path.join(dlDir, `${safeBase}_${Date.now()}${finalExt}`);
    item.setSavePath(savePath);

    item.once("done", async (_ev, state) => {
      if (state !== "completed" || !fs.existsSync(savePath)) return;
      try {
        const res = await httpJson(
          "POST",
          "/api/gemini-web/ingest-image",
          {
            srcPath: savePath,
            filename: `${safeBase}${finalExt}`,
            note: "来自 Gemini 网页端自动同步",
          },
          15000
        );
        if (mainView && !mainView.webContents.isDestroyed()) {
          mainView.webContents.send("gemini:image-ingested", {
            ok: res.status === 200 && Boolean(res.data && res.data.ok),
            relPath: res.data && res.data.relPath ? res.data.relPath : "",
            error: res.status !== 200 ? String(res.data && res.data.detail ? res.data.detail : "Ingest failed") : "",
          });
        }
      } catch (err) {
        if (mainView && !mainView.webContents.isDestroyed()) {
          mainView.webContents.send("gemini:image-ingested", {
            ok: false,
            error: String(err && err.message ? err.message : err),
          });
        }
      }
    });
  });
}

function ensureGeminiView() {
  if (geminiView && !geminiView.webContents.isDestroyed()) {
    return geminiView;
  }
  geminiView = new WebContentsView({
    webPreferences: {
      partition: "persist:gemini-web",
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
    },
  });

  const cleanUa = buildCleanChromeUA(geminiView.webContents.getUserAgent());
  if (cleanUa) {
    geminiView.webContents.setUserAgent(cleanUa);
  }

  geminiView.webContents.setWindowOpenHandler(({ url }) => {
    if (isAllowedInAppPopup(url)) {
      logShell("Gemini popup allowed in-app: " + String(url || "about:blank").slice(0, 140));
      return {
        action: "allow",
        overrideBrowserWindowOptions: {
          width: 620,
          height: 760,
          autoHideMenuBar: true,
          webPreferences: {
            partition: "persist:gemini-web",
            contextIsolation: true,
            sandbox: true,
            nodeIntegration: false,
          },
        },
      };
    }
    logShell("Gemini external link opened in OS browser: " + String(url || "").slice(0, 140));
    shell.openExternal(url).catch(() => {});
    return { action: "deny" };
  });

  geminiView.webContents.on("did-create-window", (childWin) => {
    try {
      if (cleanUa) childWin.webContents.setUserAgent(cleanUa);
    } catch {}
  });

  const emitUrl = (url) => {
    logShell("Gemini navigated: " + String(url || "").slice(0, 140));
    if (mainView && !mainView.webContents.isDestroyed()) {
      mainView.webContents.send("gemini:url-changed", url);
    }
  };
  geminiView.webContents.on("did-navigate", (_e, url) => emitUrl(url));
  geminiView.webContents.on("did-navigate-in-page", (_e, url) => emitUrl(url));
  geminiView.webContents.on("did-fail-load", (_e, code, desc, url, isMain) => {
    if (isMain) logShell(`Gemini load failed: code=${code} desc=${desc} url=${String(url || "").slice(0, 140)}`);
  });
  geminiView.webContents.on("console-message", (event, legacyLevel, legacyMessage, legacyLine, legacySource) => {
    const isObj = event && typeof event.message === "string";
    const lvl = isObj ? event.level : legacyLevel;
    const msg = isObj ? event.message : legacyMessage;
    const line = isObj ? event.lineNumber : legacyLine;
    const src = isObj ? event.sourceId : legacySource;
    const isWarnOrErr =
      lvl === "error" || lvl === "warning" || (typeof lvl === "number" && lvl >= 2);
    if (isWarnOrErr) {
      logShell(`Gemini console[${lvl}]: ${String(msg || "").slice(0, 260)} (${String(src || "").slice(0, 80)}:${line || 0})`);
    }
  });
  geminiView.webContents.on("render-process-gone", (_e, details) => {
    logShell(`Gemini renderer gone: ${JSON.stringify(details || {})}`);
  });

  // Native right-click menu on Gemini Web: 1-click ingest generated image directly onto GameCraft Canvas!
  geminiView.webContents.on("context-menu", (_event, params) => {
    const items = [];
    if (params.mediaType === "image" && params.srcURL) {
      items.push({
        label: "✨ 收入 GameCraft 画布 / 设为参考图",
        click: () => {
          try {
            geminiView.webContents.downloadURL(params.srcURL);
          } catch {}
        },
      });
      items.push({ type: "separator" });
    }
    if (params.selectionText) {
      items.push({ role: "copy", label: "复制" });
    }
    if (params.isEditable) {
      items.push({ role: "paste", label: "粘贴" });
      items.push({ role: "selectAll", label: "全选" });
    }
    items.push({ type: "separator" });
    items.push({
      label: "刷新 Gemini 网页",
      click: () => geminiView.webContents.reload(),
    });
    items.push({
      label: "打开网页调试台 (DevTools)",
      click: () => geminiView.webContents.openDevTools({ mode: "detach" }),
    });
    const menu = Menu.buildFromTemplate(items);
    menu.popup({ window: mainWin });
  });

  return geminiView;
}

function applyGeminiBounds(bounds) {
  if (!mainWin || mainWin.isDestroyed()) return;
  lastGeminiBounds = bounds || { visible: false, x: 0, y: 0, width: 0, height: 0 };
  const wantVisible =
    Boolean(lastGeminiBounds.visible) &&
    Number(lastGeminiBounds.width) >= 40 &&
    Number(lastGeminiBounds.height) >= 40;

  if (!wantVisible) {
    if (geminiView && geminiAttached) {
      try {
        mainWin.contentView.removeChildView(geminiView);
      } catch {}
      geminiAttached = false;
    }
    return;
  }

  const gv = ensureGeminiView();
  if (!geminiAttached) {
    mainWin.contentView.addChildView(gv);
    geminiAttached = true;
  }
  gv.setBounds({
    x: Math.round(lastGeminiBounds.x),
    y: Math.round(lastGeminiBounds.y),
    width: Math.round(lastGeminiBounds.width),
    height: Math.round(lastGeminiBounds.height),
  });
  if (!geminiLoaded) {
    geminiLoaded = true;
    gv.webContents.loadURL(DEFAULT_GEMINI_URL).catch(() => {});
  }
}

function layoutMainView() {
  if (!mainWin || mainWin.isDestroyed() || !mainView) return;
  const [w, h] = mainWin.getContentSize();
  mainView.setBounds({ x: 0, y: 0, width: w, height: h });
}

let appTray = null;

function resolveAssetFile(names) {
  const configuredRoot = process.env.GAMECRAFT_REPO_ROOT || process.env.DREAMCRAFT_REPO_ROOT;
  const repoRoot = configuredRoot
    ? path.resolve(configuredRoot)
    : path.resolve(__dirname, "..");
  for (const name of names) {
    const p1 = path.join(__dirname, name);
    if (fs.existsSync(p1)) return p1;
    const p2 = path.join(repoRoot, "assets", name);
    if (fs.existsSync(p2)) return p2;
  }
  return undefined;
}

function resolveWindowIcon() {
  return resolveAssetFile([
    "gamecraft_app.ico",
    "gamecraft_app.png",
    "app.ico",
  ]);
}

function setupSystemTray() {
  if (appTray) return;
  const trayPath = resolveAssetFile(["gamecraft_tray.png", "gamecraft_tray.ico", "gamecraft_app.png"]);
  if (!trayPath) return;
  try {
    let img = nativeImage.createFromPath(trayPath);
    if (!img.isEmpty()) {
      const sz = process.platform === "darwin" ? 18 : 16;
      img = img.resize({ width: sz, height: sz, quality: "best" });
    }
    appTray = new Tray(img);
    appTray.setToolTip("GameCraft · 后台运行中");
    const restoreMain = () => {
      if (!mainWin || mainWin.isDestroyed()) return;
      if (mainWin.isMinimized()) mainWin.restore();
      mainWin.show();
      mainWin.focus();
    };
    appTray.on("click", restoreMain);
    appTray.setContextMenu(
      Menu.buildFromTemplate([
        { label: "显示 GameCraft 主窗口", click: restoreMain },
        {
          label: "隐藏到后台托盘",
          click: () => {
            if (mainWin && !mainWin.isDestroyed()) mainWin.hide();
          },
        },
        { type: "separator" },
        {
          label: "退出 GameCraft",
          click: () => {
            if (appTray) {
              try {
                appTray.destroy();
              } catch {}
              appTray = null;
            }
            if (mainWin && !mainWin.isDestroyed()) mainWin.close();
            app.quit();
          },
        },
      ])
    );
  } catch (err) {
    logShell("Tray setup skipped: " + String(err));
  }
}

async function createMainWindow() {
  setupGeminiSessionHandlers();

  const isMac = process.platform === "darwin";
  mainWin = new BaseWindow({
    width: 1520,
    height: 940,
    minWidth: 480,
    minHeight: 560,
    show: false,
    frame: isMac,
    titleBarStyle: isMac ? "hiddenInset" : undefined,
    backgroundColor: "#090a0d",
    title: "GameCraft",
    icon: resolveWindowIcon(),
  });
  setupSystemTray();

  mainView = new WebContentsView({
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
    },
  });

  mainWin.contentView.addChildView(mainView);
  layoutMainView();

  mainWin.on("resize", () => {
    layoutMainView();
  });

  mainView.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url).catch(() => {});
    return { action: "deny" };
  });

  mainView.webContents.once("did-finish-load", () => {
    if (mainWin && !mainWin.isDestroyed() && !mainWin.isVisible()) {
      mainWin.show();
    }
  });

  // Fallback reveal timer so window never remains hidden on slow first paint
  setTimeout(() => {
    if (mainWin && !mainWin.isDestroyed() && !mainWin.isVisible()) {
      mainWin.show();
    }
  }, 3500);

  await mainView.webContents.loadURL(getBackendUrl());
}

// --- IPC Handlers ---
ipcMain.handle("win:is-frameless", () => process.platform !== "darwin");
ipcMain.handle("win:is-maximized", () => Boolean(mainWin && !mainWin.isDestroyed() && mainWin.isMaximized()));
ipcMain.handle("win:signal-ready", () => {
  if (mainWin && !mainWin.isDestroyed() && !mainWin.isVisible()) {
    mainWin.show();
  }
  return true;
});
ipcMain.handle("win:set-theme", (_e, isDark) => {
  if (mainWin && !mainWin.isDestroyed()) {
    mainWin.setBackgroundColor(isDark ? "#14161a" : "#f4f3f0");
  }
  return Boolean(isDark);
});
ipcMain.handle("win:minimize", () => {
  if (mainWin && !mainWin.isDestroyed()) mainWin.minimize();
  return true;
});
ipcMain.handle("win:hide-to-tray", () => {
  if (mainWin && !mainWin.isDestroyed()) mainWin.hide();
  return true;
});
ipcMain.handle("win:toggle-maximize", () => {
  if (!mainWin || mainWin.isDestroyed()) return false;
  if (mainWin.isMaximized()) mainWin.unmaximize();
  else mainWin.maximize();
  return mainWin.isMaximized();
});
ipcMain.handle("win:close", () => {
  if (mainWin && !mainWin.isDestroyed()) mainWin.close();
  return true;
});

let popShiftX = 0;
let popExpandedX = 0;
let popAnimTimer = null;

ipcMain.handle("win:animate-width", (_e, opts) => {
  if (!mainWin || mainWin.isDestroyed()) return { ok: false, reason: "no_win" };
  if (mainWin.isMaximized() || mainWin.isFullScreen()) return { ok: false, reason: "maximized" };
  const deltaCss = Number((opts && opts.deltaCss) || 0);
  const durationMs = Math.max(80, Math.min(450, Number((opts && opts.durationMs) || 230)));
  const b = mainWin.getBounds();
  const { screen } = require("electron");
  const wa = screen.getDisplayMatching(b).workArea;
  const minW = 480;
  const targetW = Math.max(minW, Math.min(wa.width, Math.round(b.width + deltaCss)));
  let targetX = b.x;
  if (deltaCss > 0) {
    if (targetX + targetW > wa.x + wa.width) {
      targetX = Math.max(wa.x, wa.x + wa.width - targetW);
      popShiftX = targetX - b.x;
      popExpandedX = targetX;
    } else {
      popShiftX = 0;
      popExpandedX = b.x;
    }
  } else if (deltaCss < 0) {
    if (popShiftX < 0 && Math.abs(b.x - popExpandedX) <= 16) {
      targetX = Math.min(wa.x + wa.width - targetW, b.x - popShiftX);
    }
    popShiftX = 0;
    popExpandedX = targetX;
  }

  if (popAnimTimer) {
    clearInterval(popAnimTimer);
    popAnimTimer = null;
  }
  if (process.platform === "darwin") {
    mainWin.setBounds({ x: targetX, y: b.y, width: targetW, height: b.height }, true);
  } else {
    const t0 = Date.now();
    popAnimTimer = setInterval(() => {
      if (!mainWin || mainWin.isDestroyed()) {
        clearInterval(popAnimTimer);
        popAnimTimer = null;
        return;
      }
      const u = Math.min(1, (Date.now() - t0) / durationMs);
      const ease = 1 - Math.pow(1 - u, 3);
      const nx = Math.round(b.x + (targetX - b.x) * ease);
      const nw = Math.round(b.width + (targetW - b.width) * ease);
      mainWin.setBounds({ x: nx, y: b.y, width: nw, height: b.height }, false);
      if (u >= 1) {
        clearInterval(popAnimTimer);
        popAnimTimer = null;
      }
    }, 12);
  }
  return {
    ok: true,
    actualDeltaCss: targetW - b.width,
    targetWinCssW: targetW,
    durationMs,
  };
});

ipcMain.on("shell:set-gemini-bounds", (_e, bounds) => applyGeminiBounds(bounds));
ipcMain.on("shell:navigate-gemini", (_e, url) => {
  const target = String(url || DEFAULT_GEMINI_URL).trim();
  if (!target.startsWith("https://gemini.google.com/")) return;
  const gv = ensureGeminiView();
  if (gv.webContents.getURL() === target) return;
  geminiLoaded = true;
  gv.webContents.loadURL(target).catch(() => {});
});
ipcMain.on("shell:gemini-back", () => {
  if (geminiView && geminiView.webContents.navigationHistory.canGoBack()) {
    geminiView.webContents.navigationHistory.goBack();
  }
});
ipcMain.on("shell:gemini-forward", () => {
  if (geminiView && geminiView.webContents.navigationHistory.canGoForward()) {
    geminiView.webContents.navigationHistory.goForward();
  }
});
ipcMain.on("shell:gemini-reload", () => {
  if (geminiView && !geminiView.webContents.isDestroyed()) {
    geminiView.webContents.reload();
  }
});

// Deliver real image attachment + spatial anchor prompt cleanly into Gemini Web composer
ipcMain.handle("shell:send-to-gemini", async (_e, payload) => {
  const imagePath = String((payload && payload.imagePath) || "").trim();
  const text = String((payload && payload.text) || "").trim();
  if (!geminiView || geminiView.webContents.isDestroyed()) {
    if (text) clipboard.writeText(text);
    return { ok: false, note: "左侧 Gemini 网页视图尚未就绪，已复制文本到剪贴板" };
  }

  let focusedInput = false;
  try {
    focusedInput = Boolean(
      await geminiView.webContents.executeJavaScript(`(() => {
        const el = document.querySelector('rich-textarea [contenteditable="true"], div.ql-editor[contenteditable="true"], [contenteditable="true"][role="textbox"], textarea');
        if (el) { el.focus(); return true; }
        return false;
      })()`)
    );
  } catch {}

  let pastedImage = false;
  let insertedText = false;

  if (imagePath && fs.existsSync(imagePath)) {
    try {
      const img = nativeImage.createFromPath(imagePath);
      if (!img.isEmpty()) {
        clipboard.writeImage(img);
        if (focusedInput) {
          geminiView.webContents.focus();
          geminiView.webContents.paste();
          pastedImage = true;
          await new Promise((r) => setTimeout(r, 180));
        }
      }
    } catch {}
  }

  if (text) {
    if (focusedInput) {
      try {
        geminiView.webContents.focus();
        await geminiView.webContents.insertText((pastedImage ? "\n" : "") + text);
        await geminiView.webContents.executeJavaScript(`(() => {
          const el = document.querySelector('rich-textarea [contenteditable="true"], div.ql-editor[contenteditable="true"], [contenteditable="true"][role="textbox"], textarea');
          if (el) {
            el.dispatchEvent(new Event('input', { bubbles: true }));
            el.dispatchEvent(new Event('change', { bubbles: true }));
          }
        })()`).catch(() => {});
        insertedText = true;
      } catch {
        clipboard.writeText(text);
      }
    } else {
      clipboard.writeText(text);
    }
  }

  return {
    ok: focusedInput && (pastedImage || insertedText),
    pastedImage,
    insertedText,
    note: focusedInput
      ? ""
      : "未检测到已登录的 Gemini 输入框，请先登录并点击左侧输入框后按 Ctrl+V 粘贴",
  };
});

function terminateSpawnedBackend(proc) {
  if (!proc || proc.killed) return;
  const pid = proc.pid;
  if (process.platform === "win32" && pid) {
    try {
      execFileSync("taskkill", ["/PID", String(pid), "/T", "/F"], {
        windowsHide: true,
        stdio: "ignore",
        timeout: 3000,
      });
      return;
    } catch {}
  }
  try {
    proc.kill("SIGTERM");
  } catch {
    try {
      proc.kill();
    } catch {}
  }
}

function shutdownCleanly() {
  if (shutdownPromise) return shutdownPromise;
  shutdownPromise = (async () => {
    try {
      await httpJson("POST", "/api/mcp-gateway/stop", { keepTunnel: true }, 1500);
    } catch {}
    if (spawnedBackend) {
      const proc = spawnedBackend;
      spawnedBackend = null;
      terminateSpawnedBackend(proc);
    }
  })();
  return shutdownPromise;
}

app.on("before-quit", (event) => {
  if (shutdownDone) return;
  event.preventDefault();
  void shutdownCleanly().finally(() => {
    shutdownDone = true;
    app.quit();
  });
});

app.on("window-all-closed", () => {
  app.quit();
});

app.whenReady().then(async () => {
  logShell("app.whenReady fired");
  try {
    await ensureBackendRunning();
    logShell("Creating main single-window BaseWindow...");
    await createMainWindow();
    logShell("Main window created and URL loaded");
  } catch (err) {
    logShell("Startup failed: " + (err && err.stack ? err.stack : String(err)));
    console.error("[GameCraft Electron] Startup failed:", err);
    app.quit();
  }
});
