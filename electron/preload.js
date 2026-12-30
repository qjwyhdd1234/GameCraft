"use strict";

const { contextBridge, ipcRenderer } = require("electron");

window.addEventListener("DOMContentLoaded", () => {
  document.documentElement.classList.add("electron-shell");
});

// Expose native GameCraft Electron Dual-WebView Shell bridge
contextBridge.exposeInMainWorld("gamecraftShell", {
  isElectron: true,
  platform: process.platform,
  setGeminiBounds: (bounds) => ipcRenderer.send("shell:set-gemini-bounds", bounds),
  navigateGemini: (url) => ipcRenderer.send("shell:navigate-gemini", url),
  geminiGoBack: () => ipcRenderer.send("shell:gemini-back"),
  geminiGoForward: () => ipcRenderer.send("shell:gemini-forward"),
  geminiReload: () => ipcRenderer.send("shell:gemini-reload"),
  sendToGeminiWeb: (payload) => ipcRenderer.invoke("shell:send-to-gemini", payload || {}),
  onGeminiUrlChanged: (cb) => {
    const handler = (_e, url) => {
      try {
        cb(String(url || ""));
      } catch {}
    };
    ipcRenderer.on("gemini:url-changed", handler);
    return () => ipcRenderer.removeListener("gemini:url-changed", handler);
  },
  onGeminiImageIngested: (cb) => {
    const handler = (_e, info) => {
      try {
        cb(info || {});
      } catch {}
    };
    ipcRenderer.on("gemini:image-ingested", handler);
    return () => ipcRenderer.removeListener("gemini:image-ingested", handler);
  },
});

// Drop-in compatible window control shim for App.tsx's existing dark/light frameless titlebar
contextBridge.exposeInMainWorld("pywebview", {
  api: {
    is_desktop: () => Promise.resolve(true),
    get_platform: () => Promise.resolve(process.platform),
    is_frameless: () => ipcRenderer.invoke("win:is-frameless"),
    is_maximized: () => ipcRenderer.invoke("win:is-maximized"),
    signal_ready: () => ipcRenderer.invoke("win:signal-ready"),
    set_theme: (isDark) => ipcRenderer.invoke("win:set-theme", Boolean(isDark)),
    minimize: () => ipcRenderer.invoke("win:minimize"),
    hide_to_tray: () => ipcRenderer.invoke("win:hide-to-tray"),
    toggle_maximize: () => ipcRenderer.invoke("win:toggle-maximize"),
    close: () => ipcRenderer.invoke("win:close"),
    animate_window_width: (deltaCss, clientCssW, dpr, durationMs) =>
      ipcRenderer.invoke("win:animate-width", {
        deltaCss,
        clientCssW,
        dpr,
        durationMs,
      }),
    start_drag: () => Promise.resolve(false), // handled natively by -webkit-app-region: drag
    start_resize: () => Promise.resolve(false), // handled natively by BaseWindow resizable borders
  },
});
