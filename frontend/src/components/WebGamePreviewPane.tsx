import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Play,
  Square,
  RefreshCw,
  Gamepad2,
  ExternalLink,
  Download,
  FolderOpen,
  MessageSquare,
  AlertTriangle,
  Hand,
} from "lucide-react";
import { api } from "../api";
import type { WebPreviewState } from "../types";

export interface WebGamePreviewPaneProps {
  projectId: string;
  projectName?: string;
  webState: WebPreviewState | null;
  onStateChange: (next: WebPreviewState) => void;
  onReturnToChat: () => void;
  onToast: (msg: string) => void;
  modalOpen?: boolean;
}

type RuntimeReadiness = "idle" | "loading" | "loaded" | "input_received" | "app_changed" | "error";

interface BoundAppChangeEvidence {
  projectId: string;
  artifactId: string;
  lifecycleGen: number;
  inputSeq: number;
  inputKind?: string;
  kind: "dom" | "svg" | "state_hook" | "canvas";
  target: string;
  before: string | number | boolean;
  after: string | number | boolean;
}

const VALID_EVIDENCE_KINDS = new Set(["dom", "svg", "state_hook", "canvas"]);

function isValidBoundAppChangeEvidence(
  evd: unknown,
  expected: {
    projectId: string;
    artifactId: string;
    lifecycleGen: number;
    hasReceivedInput: boolean;
    maxAcceptedInputSeq: number;
    minAppliedChangeSeq: number;
  }
): evd is BoundAppChangeEvidence {
  if (!expected.hasReceivedInput) return false;
  if (!evd || typeof evd !== "object" || Array.isArray(evd)) return false;
  const obj = evd as Record<string, unknown>;
  if (!expected.projectId || String(obj.projectId || "") !== expected.projectId) return false;
  if (!expected.artifactId || String(obj.artifactId || "") !== expected.artifactId) return false;
  const expGen = Number(expected.lifecycleGen || 0);
  if (expGen <= 0 || Number(obj.lifecycleGen) !== expGen) return false;
  if (typeof obj.inputSeq !== "number" || !Number.isFinite(obj.inputSeq) || obj.inputSeq <= 0) return false;
  if (expected.maxAcceptedInputSeq > 0 && obj.inputSeq > expected.maxAcceptedInputSeq) return false;
  if (obj.inputSeq < expected.minAppliedChangeSeq) return false;
  if (typeof obj.kind !== "string" || !VALID_EVIDENCE_KINDS.has(obj.kind)) return false;
  if (typeof obj.target !== "string" || obj.target.trim().length === 0) return false;
  if (obj.before === undefined || obj.after === undefined) return false;
  if (obj.before === obj.after) return false;
  return true;
}

function isEditableElement(el: Element | null): boolean {
  if (!el) return false;
  const tag = el.tagName?.toLowerCase();
  if (tag === "textarea" || tag === "input" || tag === "select") return true;
  if ((el as HTMLElement).isContentEditable) return true;
  return false;
}

export const WebGamePreviewPane: React.FC<WebGamePreviewPaneProps> = ({
  projectId,
  projectName,
  webState,
  onStateChange,
  onReturnToChat,
  onToast,
  modalOpen = false,
}) => {
  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  const hasReceivedInputRef = useRef<boolean>(false);
  const lastAcceptedInputSeqRef = useRef<number>(0);
  const lastAppliedChangeSeqRef = useRef<number>(0);
  const latestWebStateRef = useRef<WebPreviewState | null>(webState);
  latestWebStateRef.current = webState;
  const [busyAction, setBusyAction] = useState<string>("");
  const [reloadNonce, setReloadNonce] = useState<number>(0);
  const [runtimeState, setRuntimeState] = useState<RuntimeReadiness>("idle");
  const [runtimeError, setRuntimeError] = useState<string>("");
  const [appChangeNote, setAppChangeNote] = useState<string>("");
  const [exportChoiceOpen, setExportChoiceOpen] = useState<boolean>(false);
  const [pinnedPreview, setPinnedPreview] = useState<{
    url: string;
    lifecycleGen: number;
    artifactId?: string;
    sourceRevision?: string;
    token: string;
  } | null>(null);
  const [bridgeStatus, setBridgeStatus] = useState<{
    pageConnected?: boolean;
    frameVisible?: boolean;
    focusOwner?: string;
    userTakenOver?: boolean;
    lastClientAckSeq?: number;
  } | null>(null);

  const running = Boolean(webState?.running && webState?.url);
  const inputOwner = (webState?.inputOwner || "none") as "user" | "ai" | "none" | string;
  const inputEpoch = Number(webState?.inputEpoch || 0);
  const effectivePageConnected =
    typeof bridgeStatus?.pageConnected === "boolean"
      ? bridgeStatus.pageConnected
      : typeof webState?.pageConnected === "boolean"
        ? webState.pageConnected
        : undefined;
  const effectiveFocusOwner =
    bridgeStatus?.focusOwner || webState?.focusOwner || inputOwner;
  const effectiveUserTakenOver = Boolean(
    bridgeStatus?.userTakenOver || webState?.userTakenOver || inputOwner === "user"
  );
  const effectiveLastClientAckSeq =
    typeof bridgeStatus?.lastClientAckSeq === "number"
      ? bridgeStatus.lastClientAckSeq
      : typeof webState?.lastClientAckSeq === "number"
        ? webState.lastClientAckSeq
        : undefined;
  const noConnectedClient = Boolean(running && effectivePageConnected === false);
  const revisionMismatch = Boolean(
    running &&
      webState?.currentSourceRevision &&
      webState?.sourceRevision &&
      webState.currentSourceRevision !== webState.sourceRevision
  );
  const stale = Boolean(webState?.stale || revisionMismatch);
  const isUserControl = inputOwner === "user";
  const liveIframeToken = `${projectId}_${webState?.lifecycleGen || 0}_${reloadNonce}`;

  // Freeze active iframe while user is playing/taking over so background builds never interrupt play (D07).
  useEffect(() => {
    if (!running || !webState?.url) {
      setPinnedPreview(null);
      return;
    }
    if (!isUserControl) {
      setPinnedPreview({
        url: webState.url,
        lifecycleGen: Number(webState.lifecycleGen || 0),
        artifactId: webState.artifactId,
        sourceRevision: webState.sourceRevision,
        token: liveIframeToken,
      });
      return;
    }
    setPinnedPreview((prev) =>
      prev ?? {
        url: webState.url!,
        lifecycleGen: Number(webState.lifecycleGen || 0),
        artifactId: webState.artifactId,
        sourceRevision: webState.sourceRevision,
        token: liveIframeToken,
      }
    );
  }, [running, webState?.url, webState?.lifecycleGen, webState?.artifactId, webState?.sourceRevision, liveIframeToken, isUserControl]);

  const effectiveIframeUrl = isUserControl && pinnedPreview ? pinnedPreview.url : webState?.url || "";
  const iframeToken = isUserControl && pinnedPreview ? pinnedPreview.token : liveIframeToken;
  const hasNewBuildDuringTakeover = Boolean(
    running &&
      isUserControl &&
      (Boolean((webState as any)?.newBuildAvailable) ||
        (pinnedPreview &&
          ((webState?.lifecycleGen && Number(webState.lifecycleGen) !== pinnedPreview.lifecycleGen) ||
            (webState?.artifactId && pinnedPreview.artifactId && webState.artifactId !== pinnedPreview.artifactId) ||
            (webState?.sourceRevision && pinnedPreview.sourceRevision && webState.sourceRevision !== pinnedPreview.sourceRevision))))
  );

  const sendIframeCmd = useCallback(
    (cmd: "release_keys" | "focus") => {
      try {
        iframeRef.current?.contentWindow?.postMessage(
          { type: "gc_preview_cmd", token: iframeToken, cmd },
          "*"
        );
      } catch {
        // ignore cross-origin postMessage errors
      }
    },
    [iframeToken]
  );

  const notifyIframeTakeover = useCallback((takenOver: boolean, reason: string) => {
    try {
      iframeRef.current?.contentWindow?.postMessage(
        { type: "gamecraft:takeover", takenOver, reason },
        "*"
      );
    } catch {
      // ignore cross-origin postMessage errors
    }
  }, []);

  // Reset runtime readiness when preview stops, reloads, or switches projects
  useEffect(() => {
    hasReceivedInputRef.current = false;
    lastAcceptedInputSeqRef.current = 0;
    lastAppliedChangeSeqRef.current = 0;
    setAppChangeNote("");
    setExportChoiceOpen(false);
    setBridgeStatus(null);
    if (!running) {
      setRuntimeState("idle");
      setRuntimeError("");
    } else {
      setRuntimeState("loading");
      setRuntimeError("");
    }
  }, [running, iframeToken]);

  const releaseUserControl = useCallback(
    async (focusChat = false) => {
      sendIframeCmd("release_keys");
      notifyIframeTakeover(false, focusChat ? "escape_or_return_to_chat" : "release_control");
      try {
        iframeRef.current?.blur();
      } catch {
        // ignore
      }
      try {
        if (typeof document !== "undefined" && document.pointerLockElement && typeof document.exitPointerLock === "function") {
          document.exitPointerLock();
        }
      } catch {
        // ignore
      }
      if (effectiveUserTakenOver && projectId) {
        try {
          const reason = focusChat ? "escape_or_return_to_chat" : "release_control";
          const res =
            typeof api.setWebPreviewTakeover === "function"
              ? await api.setWebPreviewTakeover(projectId, false, reason, inputEpoch)
              : await api.takeoverWebPreview(projectId, "none", inputEpoch);
          if (res?.state) onStateChange(res.state);
        } catch {
          // ignore
        }
      }
      if (focusChat) {
        onReturnToChat();
      }
    },
    [sendIframeCmd, notifyIframeTakeover, effectiveUserTakenOver, inputEpoch, projectId, onStateChange, onReturnToChat]
  );

  // Listen to real runtime events & Escape key from inside the isolated preview iframe (strict source & token contract)
  useEffect(() => {
    const onMessage = (ev: MessageEvent) => {
      const data = ev.data;
      if (!data || typeof data !== "object") return;
      const activeWin = iframeRef.current?.contentWindow;
      if (data.type === "gamecraft:preview_bridge_status") {
        if (activeWin && ev.source && ev.source !== activeWin) return;
        setBridgeStatus((prev) => ({
          pageConnected: typeof data.pageConnected === "boolean" ? data.pageConnected : prev?.pageConnected,
          frameVisible: typeof data.frameVisible === "boolean" ? data.frameVisible : prev?.frameVisible,
          focusOwner: typeof data.focusOwner === "string" ? data.focusOwner : prev?.focusOwner,
          userTakenOver: typeof data.userTakenOver === "boolean" ? data.userTakenOver : prev?.userTakenOver,
          lastClientAckSeq: typeof data.lastClientAckSeq === "number" ? data.lastClientAckSeq : prev?.lastClientAckSeq,
        }));
        if (data.pageConnected === true && running) {
          setRuntimeState((prev) => (prev === "idle" || prev === "loading" ? "loaded" : prev));
        }
        return;
      }
      if (data.type !== "gc_preview_event") return;
      if (!activeWin || !ev.source || ev.source !== activeWin) return;
      if (!data.token || data.token !== iframeToken) return;
      if (data.event === "escape_pressed") {
        void releaseUserControl(true);
      } else if (data.event === "runtime_error" || data.event === "resource_error") {
        if (!running) return;
        setRuntimeState("error");
        setRuntimeError(String(data.message || "游戏脚本加载或运行失败"));
      } else if (data.event === "loaded" || data.event === "raf_ready") {
        if (!running) return;
        const errCnt = Number(data.errorCount || 0);
        if (errCnt > 0) {
          setRuntimeState("error");
        } else {
          setRuntimeState((prev) =>
            prev === "error" || prev === "input_received" || prev === "app_changed" ? prev : "loaded"
          );
        }
      } else if (data.event === "pointer_down" || data.event === "key_down" || data.event === "key_up") {
        if (!running) return;
        hasReceivedInputRef.current = true;
        const seq = Number(data.inputSeq || 0);
        if (Number.isFinite(seq) && seq > lastAcceptedInputSeqRef.current) {
          lastAcceptedInputSeqRef.current = seq;
        }
        // Receiving pointer/keyboard input only proves input arrived, never that app logic responded.
        setRuntimeState((prev) => (prev === "error" || prev === "app_changed" ? prev : "input_received"));
        if (data.event === "pointer_down" && !effectiveUserTakenOver && projectId) {
          notifyIframeTakeover(true, "pointer_down");
          const p =
            typeof api.setWebPreviewTakeover === "function"
              ? api.setWebPreviewTakeover(projectId, true, "pointer_down")
              : api.takeoverWebPreview(projectId, "user");
          p.then((res) => {
            if (res?.state) onStateChange(res.state);
          }).catch(() => {});
        }
      } else if (data.event === "app_changed") {
        if (!running) return;
        const curState = latestWebStateRef.current;
        if (
          isValidBoundAppChangeEvidence(data.evidence, {
            projectId,
            artifactId: String(curState?.artifactId || ""),
            lifecycleGen: Number(curState?.lifecycleGen || 0),
            hasReceivedInput: hasReceivedInputRef.current,
            maxAcceptedInputSeq: lastAcceptedInputSeqRef.current,
            minAppliedChangeSeq: lastAppliedChangeSeqRef.current,
          })
        ) {
          lastAppliedChangeSeqRef.current = data.evidence.inputSeq;
          setAppChangeNote(`${data.evidence.kind}:${data.evidence.target} (${String(data.evidence.before)} -> ${String(data.evidence.after)})`);
          setRuntimeState((prev) => (prev === "error" ? "error" : "app_changed"));
        }
      }
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [iframeToken, releaseUserControl, running, inputOwner, projectId, onStateChange]);

  // Refresh Web state on window focus, visibilitychange, and lightweight periodic check while running
  // so external disk edits surface the stale banner promptly even without switching window focus.
  useEffect(() => {
    if (!projectId || typeof api.getWebState !== "function") return;
    let cancelled = false;
    let inFlight = false;
    const targetPid = projectId;
    const refreshState = (forceEmit: boolean) => {
      if (cancelled || inFlight || document.visibilityState === "hidden") return;
      inFlight = true;
      api.getWebState(targetPid)
        .then((st) => {
          if (cancelled || !st) return;
          if (st.projectId && st.projectId !== targetPid) return;
          const prev = latestWebStateRef.current;
          const changed =
            forceEmit ||
            !prev ||
            Boolean(prev.stale) !== Boolean(st.stale) ||
            prev.currentSourceRevision !== st.currentSourceRevision ||
            prev.sourceRevision !== st.sourceRevision ||
            prev.artifactId !== st.artifactId ||
            Boolean(prev.running) !== Boolean(st.running) ||
            Number(prev.lifecycleGen || 0) !== Number(st.lifecycleGen || 0) ||
            (prev.lastBuildError || "") !== (st.lastBuildError || "") ||
            (prev.lastExportZipPath || "") !== (st.lastExportZipPath || "");
          if (changed) {
            onStateChange(st);
          }
        })
        .catch(() => {})
        .finally(() => {
          inFlight = false;
        });
    };
    const onFocusOrVis = () => refreshState(true);
    window.addEventListener("focus", onFocusOrVis);
    document.addEventListener("visibilitychange", onFocusOrVis);
    const pollTimer = running ? window.setInterval(() => refreshState(false), 1500) : null;
    return () => {
      cancelled = true;
      window.removeEventListener("focus", onFocusOrVis);
      document.removeEventListener("visibilitychange", onFocusOrVis);
      if (pollTimer !== null) window.clearInterval(pollTimer);
    };
  }, [projectId, running, onStateChange]);

  // Auto-release takeover when modal opens or preview stops
  useEffect(() => {
    if ((modalOpen || !running) && inputOwner === "user") {
      void releaseUserControl(false);
    }
  }, [modalOpen, running, inputOwner, releaseUserControl]);

  // Escape key on parent window also returns focus to chat cleanly without eating chat/IME input
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && inputOwner === "user" && !isEditableElement(document.activeElement)) {
        e.preventDefault();
        void releaseUserControl(true);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [inputOwner, releaseUserControl]);

  // If user clicks into any editable input (chat box, search, etc.), release game control & keys immediately
  useEffect(() => {
    const onFocusIn = (e: FocusEvent) => {
      if (isEditableElement(e.target as Element | null)) {
        sendIframeCmd("release_keys");
        if (inputOwner === "user") {
          void releaseUserControl(false);
        }
      }
    };
    document.addEventListener("focusin", onFocusIn, true);
    return () => document.removeEventListener("focusin", onFocusIn, true);
  }, [inputOwner, releaseUserControl, sendIframeCmd]);

  const handleStart = async () => {
    if (!projectId || busyAction) return;
    setBusyAction("start");
    try {
      const res = await api.startWebPreview(projectId, { autoBuild: true });
      if (res?.state) onStateChange(res.state);
      if (res?.ok) {
        setReloadNonce((n) => n + 1);
        onToast("Web 预览服务已启动，正在加载游戏...");
      } else {
        onToast(res?.error || "Web 游戏构建或启动失败");
      }
    } catch (e: any) {
      onToast(`启动预览失败：${e?.message || e}`);
    } finally {
      setBusyAction("");
    }
  };

  const handleStop = async () => {
    if (!projectId || busyAction) return;
    setBusyAction("stop");
    sendIframeCmd("release_keys");
    try {
      const res = await api.stopWebPreview(projectId);
      if (res?.state) onStateChange(res.state);
      onToast("已停止 Web 游戏预览");
    } catch (e: any) {
      onToast(`停止预览失败：${e?.message || e}`);
    } finally {
      setBusyAction("");
    }
  };

  const handleReload = async () => {
    if (!projectId || busyAction) return;
    setBusyAction("reload");
    sendIframeCmd("release_keys");
    try {
      const res = await api.reloadWebPreview(projectId);
      if (res?.state) onStateChange(res.state);
      if (res?.ok) {
        setReloadNonce((n) => n + 1);
        onToast("已重新构建并刷新最新快照");
      } else {
        onToast(res?.error || "重新构建失败，保留上一次可运行版本");
      }
    } catch (e: any) {
      onToast(`重建刷新失败：${e?.message || e}`);
    } finally {
      setBusyAction("");
    }
  };

  const handleToggleTakeover = async () => {
    if (!projectId || busyAction) return;
    if (!running) {
      onToast("请先启动 Web 预览后再接管操作");
      return;
    }
    setBusyAction("takeover");
    try {
      const nextOwner = isUserControl ? "none" : "user";
      const nextTakenOver = nextOwner === "user";
      notifyIframeTakeover(nextTakenOver, nextTakenOver ? "user_takeover_button" : "user_release_button");
      if (nextOwner === "none") {
        sendIframeCmd("release_keys");
      }
      const reason = nextTakenOver ? "user_takeover_button" : "user_release_button";
      const res =
        typeof api.setWebPreviewTakeover === "function"
          ? await api.setWebPreviewTakeover(projectId, nextTakenOver, reason)
          : await api.takeoverWebPreview(projectId, nextOwner);
      if (res?.state) onStateChange(res.state);
      if (nextOwner === "user") {
        window.setTimeout(() => {
          try {
            iframeRef.current?.focus();
            sendIframeCmd("focus");
          } catch {
            // ignore
          }
        }, 30);
        onToast("已接管游戏键鼠操作（按 Esc 返回对话）");
      } else {
        try {
          iframeRef.current?.blur();
        } catch {
          // ignore
        }
        onToast("已退出键鼠接管");
      }
    } catch (e: any) {
      onToast(`切换操作权失败：${e?.message || e}`);
    } finally {
      setBusyAction("");
    }
  };

  const handleOpenWindow = async () => {
    if (!projectId || busyAction) return;
    setBusyAction("window");
    try {
      const res = await api.openWebPreviewWindow(projectId);
      if (res?.state) onStateChange(res.state);
      if (res?.ok) {
        onToast("已在独立隔离窗口中打开试玩");
      } else {
        onToast(res?.error || "无法打开独立试玩窗口");
      }
    } catch (e: any) {
      onToast(`打开独立窗口失败：${e?.message || e}`);
    } finally {
      setBusyAction("");
    }
  };

  const doExport = async (artifactId?: string) => {
    if (!projectId || busyAction) return;
    setExportChoiceOpen(false);
    setBusyAction("export");
    try {
      const res = await api.exportWebProject(projectId, artifactId);
      if (res?.state) onStateChange(res.state);
      if (res?.ok) {
        onToast(`已导出可独立运行游戏包：${res?.export?.exportZipPath || ""}`);
      } else {
        onToast(res?.export?.error || "导出 Web 游戏包失败");
      }
    } catch (e: any) {
      onToast(`导出失败：${e?.message || e}`);
    } finally {
      setBusyAction("");
    }
  };

  const handleExportClick = async () => {
    if (!projectId || busyAction) return;
    let effectiveState = webState;
    if (running && typeof api.getWebState === "function") {
      try {
        const fresh = await api.getWebState(projectId);
        if (fresh) {
          effectiveState = fresh;
          onStateChange(fresh);
        }
      } catch {
        // fall back to current state if live refresh fails
      }
    }
    const effRunning = Boolean(effectiveState?.running);
    const effArtifactId = effectiveState?.artifactId || "";
    const effStale = Boolean(
      effectiveState?.stale ||
        (effectiveState?.currentSourceRevision &&
          effectiveState?.sourceRevision &&
          effectiveState.currentSourceRevision !== effectiveState.sourceRevision)
    );
    if (effRunning && effArtifactId && effStale) {
      setExportChoiceOpen((v) => !v);
      return;
    }
    const boundArtifact = effRunning && effArtifactId ? effArtifactId : undefined;
    void doExport(boundArtifact);
  };

  const handleOpenExportDir = async () => {
    if (!projectId || busyAction) return;
    try {
      await api.openWebExportDir(projectId);
    } catch (e: any) {
      onToast(`打开导出目录失败：${e?.message || e}`);
    }
  };

  const shortRev = (rev?: string) => (rev ? rev.slice(0, 8) : "—");
  const ownerLabel =
    inputOwner === "user"
      ? `用户试玩 (#${inputEpoch})`
      : inputOwner === "ai"
      ? `AI 控制 (#${inputEpoch})`
      : "未接管";

  const statusText = !running
    ? "预览未运行"
    : noConnectedClient
    ? "服务已启动 · 未连接页面"
    : runtimeState === "error"
    ? "加载/运行失败"
    : runtimeState === "app_changed"
    ? "观察到应用变化"
    : runtimeState === "input_received"
    ? "已接收输入"
    : runtimeState === "loaded"
    ? "页面已加载 · 可尝试操作"
    : "服务已启动 · 加载中";

  const statusClass = !running
    ? "is-stopped"
    : runtimeState === "error"
    ? "is-error"
    : runtimeState === "app_changed"
    ? "is-running"
    : runtimeState === "input_received"
    ? "is-input"
    : runtimeState === "loaded"
    ? "is-loaded"
    : "is-loading";

  const iframeSrc = running && effectiveIframeUrl
    ? `${effectiveIframeUrl}${effectiveIframeUrl.includes("?") ? "&" : "?"}_g=${encodeURIComponent(iframeToken)}`
    : "";

  return (
    <div className="web-preview-pane" data-testid="web-game-preview-pane">
      {/* Top Status & Control Bar */}
      <div className="web-preview-header">
        <div className="web-preview-status-group">
          <span
            className={`web-status-pill ${statusClass}`}
            data-testid="web-runtime-status"
            title={appChangeNote || statusText}
          >
            <span className="web-status-dot" />
            {statusText}
          </span>
          {webState?.artifactId && (
            <span className="web-meta-chip" title={`Artifact: ${webState.artifactId}`}>
              {webState.artifactId}
            </span>
          )}
          <span
            className="web-meta-chip"
            data-testid="web-instance-kind"
            title="当前为用户交互预览实例，与独立验证实例隔离"
          >
            user_preview · gen {webState?.lifecycleGen || 0}
          </span>
          <span
            className="web-meta-chip"
            title={`运行修订: ${webState?.sourceRevision || "无"} / 当前源码: ${webState?.currentSourceRevision || "无"}`}
          >
            rev {shortRev(running ? webState?.sourceRevision : webState?.currentSourceRevision)}
          </span>
          <span className={`web-owner-chip owner-${effectiveFocusOwner}`} data-testid="web-focus-owner">
            <Hand size={11} /> {effectiveUserTakenOver ? `用户接管 (#${inputEpoch})` : ownerLabel}
          </span>
          {running && (
            <span
              className="web-meta-chip"
              data-testid="web-page-conn-status"
              title="来自预览桥接的真实页面连接状态"
            >
              {effectivePageConnected === true
                ? "页面已连接"
                : effectivePageConnected === false
                  ? "未连接页面"
                  : "等待页面连接"}
            </span>
          )}
          {effectiveLastClientAckSeq !== undefined && (
            <span
              className="web-meta-chip"
              data-testid="web-client-ack-badge"
              title="最近一次真实客户端确认派发的输入序号"
            >
              ACK #{effectiveLastClientAckSeq}
            </span>
          )}
          {hasNewBuildDuringTakeover ? (
            <button
              type="button"
              className="web-stale-badge web-new-version-badge"
              data-testid="web-new-version-badge"
              onClick={() => {
                if (webState?.url) {
                  setPinnedPreview({
                    url: webState.url,
                    lifecycleGen: Number(webState.lifecycleGen || 0),
                    artifactId: webState.artifactId,
                    sourceRevision: webState.sourceRevision,
                    token: liveIframeToken,
                  });
                }
                setReloadNonce((n) => n + 1);
                onToast("已切换到新版本试玩");
              }}
              disabled={Boolean(busyAction)}
              title="后台已完成新构建，当前已为你保持试玩不中断；点击切换到新版本"
            >
              <RefreshCw size={11} /> 新版本可用（点击刷新）
            </button>
          ) : stale && (
            <button
              type="button"
              className="web-stale-badge"
              data-testid="web-stale-badge"
              onClick={handleReload}
              disabled={Boolean(busyAction)}
              title="本地修订与当前预览不一致，点击重新构建并刷新到最新快照"
            >
              <AlertTriangle size={12} /> 当前预览落后一次修改（有新改动 · 点击刷新）
            </button>
          )}
        </div>

        <div className="web-preview-actions">
          {!running ? (
            <button
              type="button"
              className="btn btn-primary sm"
              onClick={handleStart}
              disabled={Boolean(busyAction) || !projectId}
            >
              <Play size={12} /> {busyAction === "start" ? "启动中..." : "运行试玩"}
            </button>
          ) : (
            <button
              type="button"
              className="btn btn-ghost sm"
              onClick={handleStop}
              disabled={Boolean(busyAction)}
              title="停止隔离预览服务并释放端口"
            >
              <Square size={12} /> 停止
            </button>
          )}

          <button
            type="button"
            className="btn btn-ghost sm"
            onClick={handleReload}
            disabled={Boolean(busyAction) || !projectId}
            title="从最新源码重新构建不可变快照并刷新预览"
          >
            <RefreshCw size={12} className={busyAction === "reload" ? "spin" : ""} /> 重建刷新
          </button>

          <button
            type="button"
            className={`btn sm ${isUserControl ? "btn-primary" : "btn-ghost"}`}
            data-testid="web-takeover-btn"
            onClick={handleToggleTakeover}
            disabled={Boolean(busyAction) || !running}
            title="接管游戏键鼠操作；按 Esc 或切回对话自动释放"
          >
            <Gamepad2 size={12} /> {isUserControl ? "退出接管 / 释放控制" : "接管操作"}
          </button>

          <button
            type="button"
            className="btn btn-ghost sm"
            onClick={handleOpenWindow}
            disabled={Boolean(busyAction) || !projectId}
            title="在独立隔离浏览器窗口中试玩（不使用宿主 Cookie/Token）"
          >
            <ExternalLink size={12} /> 独立窗口
          </button>

          <button
            type="button"
            className="btn btn-ghost sm"
            onClick={handleExportClick}
            disabled={Boolean(busyAction) || !projectId}
            title="导出可独立运行的静态 Web 游戏 ZIP 包"
          >
            <Download size={12} /> 导出 ZIP
          </button>

          <button
            type="button"
            className="btn btn-ghost sm"
            onClick={handleOpenExportDir}
            disabled={!projectId}
            title="在文件管理器中打开导出目录"
          >
            <FolderOpen size={12} /> 目录
          </button>

          <button
            type="button"
            className="btn btn-ghost sm"
            onClick={() => void releaseUserControl(true)}
            title="释放游戏焦点并返回左侧对话输入框"
          >
            <MessageSquare size={12} /> 返回对话
          </button>
        </div>
      </div>

      {/* Explicit Export Version Choice when Source is Newer than Running Preview (P0-04) */}
      {exportChoiceOpen && running && webState?.artifactId && (
        <div className="web-export-choice-bar" role="region" aria-label="选择导出版本" data-testid="web-export-choice-bar">
          <span>当前源码已有新修改，尚未刷新到试玩画面。请选择要导出的版本：</span>
          <div className="web-export-choice-actions">
            <button
              type="button"
              className="btn btn-primary sm"
              onClick={() => void doExport(webState.artifactId)}
              disabled={Boolean(busyAction)}
            >
              导出正在试玩的版本 ({webState.artifactId})
            </button>
            <button
              type="button"
              className="btn btn-ghost sm"
              onClick={() => void doExport(undefined)}
              disabled={Boolean(busyAction)}
            >
              重新构建并导出最新源码
            </button>
            <button
              type="button"
              className="btn btn-ghost sm"
              onClick={() => setExportChoiceOpen(false)}
            >
              取消
            </button>
          </div>
        </div>
      )}

      {/* Runtime / Script Load Error Banner (P0-01) */}
      {runtimeState === "error" && (
        <div className="web-error-banner" role="alert" data-testid="web-runtime-error">
          <AlertTriangle size={14} />
          <div className="web-error-text">
            <strong>游戏加载或运行异常</strong>：{runtimeError || "检测到脚本或资源加载失败"}
          </div>
        </div>
      )}

      {/* Non-destructive Build Error Banner */}
      {noConnectedClient && (
        <div className="web-error-banner" role="status" data-testid="web-no-client-banner">
          <AlertTriangle size={14} />
          <div className="web-error-text">
            <strong>预览服务已启动但未连接页面</strong>：当前未检测到可见客户端，输入无法送达或确认。
          </div>
        </div>
      )}

      {webState?.lastBuildError && (
        <div className="web-error-banner" role="alert" data-testid="web-build-error-banner">
          <AlertTriangle size={14} />
          <div className="web-error-text">
            <strong>最近构建失败</strong>
            {running ? "（当前仍显示旧画面，已保留上一版可运行预览）" : ""}：{webState.lastBuildError}
          </div>
        </div>
      )}

      {/* Main Isolated Game Stage */}
      <div
        className={`web-preview-stage ${isUserControl ? "is-focused" : ""}`}
        onMouseDown={() => {
          if (running && !effectiveUserTakenOver && projectId) {
            notifyIframeTakeover(true, "user_stage_click");
            if (typeof api.setWebPreviewTakeover === "function") {
              void api.setWebPreviewTakeover(projectId, true, "user_stage_click").catch(() => {});
            }
          }
        }}
      >
        {running ? (
          <>
            <iframe
              ref={iframeRef}
              key={iframeToken}
              title={`Web Game Preview - ${projectName || projectId}`}
              src={iframeSrc}
              sandbox="allow-scripts allow-pointer-lock"
              referrerPolicy="no-referrer"
              className="web-preview-iframe"
              data-testid="web-preview-iframe"
            />
            {!isUserControl && (
              <button
                type="button"
                className="web-takeover-pill"
                onClick={handleToggleTakeover}
                title="点击接管游戏键鼠输入"
              >
                <Gamepad2 size={13} /> 点击接管键鼠试玩（Esc 返回对话）
              </button>
            )}
          </>
        ) : (
          <div className="web-preview-empty">
            <Gamepad2 size={36} className="web-empty-icon" />
            <h3>{projectName || "Web 游戏项目"}</h3>
            <p>
              {webState?.hasIndexHtml
                ? `已检测到 ${webState.fileCount || 0} 个工程文件，点击下方按钮立即构建并在隔离沙盒中试玩。`
                : "当前项目尚未生成 index.html，可先在左侧对话让 AI 创建或修改游戏，再一键试玩。"}
            </p>
            <div className="web-empty-actions">
              <button
                type="button"
                className="btn btn-primary"
                onClick={handleStart}
                disabled={Boolean(busyAction) || !projectId}
              >
                <Play size={14} /> {busyAction === "start" ? "正在构建启动..." : "构建并开始试玩"}
              </button>
              <button
                type="button"
                className="btn btn-ghost"
                onClick={() => void releaseUserControl(true)}
              >
                <MessageSquare size={14} /> 返回对话继续开发
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Footer Info Bar */}
      <div className="web-preview-footer">
        <span>
          隔离沙盒预览 · {running ? webState?.url : "未占用本地端口"}
        </span>
        {webState?.lastExportZipPath && (
          <button
            type="button"
            className="web-export-link"
            onClick={handleOpenExportDir}
            title={webState.lastExportZipPath}
          >
            最近导出：{webState.lastExportZipPath.split(/[\\/]/).pop()}
          </button>
        )}
      </div>
    </div>
  );
};
