import { useEffect, useRef, useState } from "react";
import { getAuthHeaders, withWsAuthToken } from "../api";

export interface ControlCommand {
  commandId: string;
  action: string;
  payload: Record<string, any>;
  source?: string;
}

export interface RecoveryReport {
  at: number;
  auto: boolean;
  snapshotId: string | null;
  title?: string;
  rolledBack: boolean;
  restoredFiles?: string[];
  removedFiles?: string[];
  reason: string;
}

export interface ControlPlaneUiSnapshot {
  projectId: string | null;
  activeView: string;
  theme: string;
  openPanels: string[];
}

interface UseControlPlaneOptions {
  uiState: ControlPlaneUiSnapshot;
  onCommand: (cmd: ControlCommand) => Promise<Record<string, any> | void> | Record<string, any> | void;
  onRecoveryNotice?: (report: RecoveryReport) => void;
}

async function syncEvolutionOverlayCss() {
  try {
    const res = await fetch(`/api/evolution/overlays/combined.css?t=${Date.now()}`, {
      cache: "no-store",
      headers: getAuthHeaders(),
    });
    if (!res.ok) return;
    const css = await res.text();
    let el = document.getElementById("gamecraft-evolution-overlay") as HTMLStyleElement | null;
    if (!el) {
      el = document.createElement("style");
      el.id = "gamecraft-evolution-overlay";
      document.head.appendChild(el);
    }
    el.textContent = css;
  } catch {}
}

export function useControlPlane({ uiState, onCommand, onRecoveryNotice }: UseControlPlaneOptions) {
  const [connected, setConnected] = useState(false);
  const [recoveryReport, setRecoveryReport] = useState<RecoveryReport | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const onCommandRef = useRef(onCommand);
  onCommandRef.current = onCommand;
  const onRecoveryRef = useRef(onRecoveryNotice);
  onRecoveryRef.current = onRecoveryNotice;
  const uiStateRef = useRef(uiState);
  uiStateRef.current = uiState;

  useEffect(() => {
    syncEvolutionOverlayCss();
    const timer = window.setTimeout(() => {
      fetch("/api/control/heartbeat", {
        method: "POST",
        headers: getAuthHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          snapshotId: document.querySelector<HTMLMetaElement>('meta[name="gamecraft-snapshot"]')?.content,
          clientInfo: { userAgent: navigator.userAgent.slice(0, 120), href: window.location.pathname },
        }),
      }).catch(() => {});
    }, 1200);
    return () => window.clearTimeout(timer);
  }, []);

  useEffect(() => {
    let closed = false;
    let retryMs = 1500;
    let timer: number | null = null;
    const connect = () => {
      if (closed) return;
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      const ws = new WebSocket(withWsAuthToken(`${proto}//${window.location.host}/ws/control`));
      wsRef.current = ws;
      ws.onopen = () => {
        retryMs = 1500;
        setConnected(true);
        try { ws.send(JSON.stringify({ type: "ui_state", state: uiStateRef.current })); } catch {}
      };
      ws.onmessage = async (ev) => {
        let msg: any;
        try { msg = JSON.parse(String(ev.data || "{}")); } catch { return; }
        if (msg.type === "control_ready") {
          const rep = msg.watchdog?.lastRecoveryReport as RecoveryReport | null;
          if (rep && (rep.rolledBack || rep.snapshotId)) {
            setRecoveryReport(rep);
            onRecoveryRef.current?.(rep);
          }
        } else if (msg.type === "control_cmd" && msg.action === "ui.reload_overlays") {
          await syncEvolutionOverlayCss();
          if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "cmd_ack", commandId: msg.commandId, result: { ok: true } }));
        } else if (msg.type === "control_cmd" && msg.action) {
          let result: Record<string, any> = { ok: false, error: "no_command_ack" };
          try {
            const out = await onCommandRef.current({
              commandId: String(msg.commandId || ""),
              action: String(msg.action),
              payload: msg.payload && typeof msg.payload === "object" ? msg.payload : {},
              source: msg.source,
            });
            if (out && typeof out === "object") result = out;
          } catch (err: any) {
            result = { ok: false, error: err?.message || String(err) };
          }
          if (ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ type: "cmd_ack", commandId: msg.commandId, result }));
          }
        }
      };
      ws.onclose = () => {
        setConnected(false);
        if (wsRef.current === ws) wsRef.current = null;
        if (!closed) {
          timer = window.setTimeout(connect, retryMs);
          retryMs = Math.min(retryMs * 1.6, 12000);
        }
      };
      ws.onerror = () => { try { ws.close(); } catch {} };
    };
    connect();
    return () => {
      closed = true;
      if (timer !== null) window.clearTimeout(timer);
      try { wsRef.current?.close(); } catch {}
    };
  }, []);

  useEffect(() => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      try { ws.send(JSON.stringify({ type: "ui_state", state: uiState })); } catch {}
    }
  }, [uiState.projectId, uiState.activeView, uiState.theme, uiState.openPanels.join(",")]);

  useEffect(() => {
    const onErr = (ev: ErrorEvent) => {
      const ws = wsRef.current;
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "ui_error", message: ev.message || "Uncaught UI error" }));
      }
    };
    window.addEventListener("error", onErr);
    return () => window.removeEventListener("error", onErr);
  }, []);

  const dismissRecoveryReport = async () => {
    setRecoveryReport(null);
    await fetch("/api/evolution/recovery/ack", { method: "POST", headers: getAuthHeaders() }).catch(() => {});
  };

  return { connected, recoveryReport, dismissRecoveryReport };
}
