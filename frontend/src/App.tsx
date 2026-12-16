import React, { useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  Copy,
  Crosshair,
  FolderGit2,
  FolderOpen,
  Gauge,
  GitBranch,
  History,
  ListChecks,
  Maximize2,
  Minimize2,
  Minus,
  Monitor,
  Moon,
  Palette,
  PanelLeftClose,
  PanelLeftOpen,
  RefreshCw,
  Search,
  Settings,
  SlidersHorizontal,
  Square,
  Sun,
  X,
} from "lucide-react";
import { api, CancelableOp, isAbortError } from "./api";
import type { DreamcraftDragItem } from "./dragBridge";
import { BoardCanvasPane } from "./components/BoardCanvasPane";
import { BuildsDrawer } from "./components/BuildsDrawer";
import { ChatPane } from "./components/ChatPane";
import { CommandPalette } from "./components/CommandPalette";
import { DiffReviewPane } from "./components/DiffReviewPane";
import { FileExplorerPane } from "./components/FileExplorerPane";
import { GeminiWebPane } from "./components/GeminiWebPane";
import { MapBuilderWizard } from "./components/MapBuilderWizard";
import { McpGatewayPopover } from "./components/McpGatewayPopover";
import { ModelViewer3D } from "./components/ModelViewer3D";
import { PopoverMenu } from "./components/PopoverMenu";
import { ProxyNodePopover } from "./components/ProxyNodePopover";
import { QuickPeekTunerFloat } from "./components/QuickPeekTunerFloat";
import { SettingsModal } from "./components/SettingsModal";
import { Sidebar } from "./components/Sidebar";
import { SpatialViewport } from "./components/SpatialViewport";
import { WorkerFleetPopover } from "./components/WorkerFleetPopover";
import { WorkflowRunDrawer } from "./components/WorkflowRunDrawer";
import type {
  AgentMode,
  AppConfig,
  AttachedPickDraft,
  ChatMessage,
  DestroyFxEvent,
  DestroyFxItem,
  EffortLevel,
  EngineConfig,
  GenexState,
  LiveToolItem,
  MapDirectorState,
  McpGatewayStatus,
  ModelCatalogGroup,
  ModelInfo,
  NetworkConfig,
  NetworkProxyStatus,
  Session,
  Snapshot,
  SpatialPick,
  UpdaterConfig,
  UpdaterState,
  UsageSnapshot,
  VisualEvolutionRecord,
  WorkflowDomainId,
  WorkflowSpeed,
  WorkflowStage,
  WorkerTask,
} from "./types";

type RightTab = "spatial" | "canvas";
type DrawerTab = "diff" | "files" | "builds" | "workflow" | null;
type ThemePref = "system" | "light" | "dark";

export default function App() {
  const [config, setConfig] = useState<AppConfig | null>(null);
  const [studioStatus, setStudioStatus] = useState<{ connected: boolean; label: string }>({
    connected: false,
    label: "检测 Studio…",
  });
  const [sessions, setSessions] = useState<Session[]>([]);
  const [activeSession, setActiveSession] = useState<Session | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [snapshots, setSnapshots] = useState<Snapshot[]>([]);
  const [activeSnapshot, setActiveSnapshot] = useState<Snapshot | null>(null);
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [externalFilePath, setExternalFilePath] = useState<string | null>(null);

  const [attachedPicks, setAttachedPicks] = useState<AttachedPickDraft[]>([]);
  const [externalRestorePick, setExternalRestorePick] = useState<{
    pick: SpatialPick;
    focusedPartPaths?: string[];
    nonce: number;
  } | null>(null);
  const [mentionedFiles, setMentionedFiles] = useState<string[]>([]);
  const [agentMode, setAgentMode] = useState<AgentMode>("agent");
  const [workflowSpeed, setWorkflowSpeed] = useState<WorkflowSpeed>("auto");
  const [workflowDomain, setWorkflowDomain] = useState<WorkflowDomainId>("auto");
  const [lastDetectedDomain, setLastDetectedDomain] = useState<{
    id: WorkflowDomainId;
    label: string;
    shortLabel: string;
    icon: string;
  } | null>(null);
  const [modelCatalog, setModelCatalog] = useState<ModelCatalogGroup[]>([]);
  const [loadingCatalog, setLoadingCatalog] = useState(false);

  const [rightTab, setRightTab] = useState<RightTab>("spatial");
  const [canvasKind, setCanvasKind] = useState<"design" | "asset" | "tuner">("design");
  const [drawerTab, setDrawerTab] = useState<DrawerTab>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [maximizeWorkbench, setMaximizeWorkbench] = useState(false);
  const [active3dModelPath, setActive3dModelPath] = useState<string | null>(null);
  const [modelReloadTick, setModelReloadTick] = useState(0);
  const [liveEvolution, setLiveEvolution] = useState<VisualEvolutionRecord | null>(null);
  const [diffBranch, setDiffBranch] = useState("");
  const [cmdOpen, setCmdOpen] = useState(false);
  const [isFramelessWin, setIsFramelessWin] = useState(false);
  const [winMaximized, setWinMaximized] = useState(false);
  const [showSettings, setShowSettings] = useState(false);
  const [settingsInitTab, setSettingsInitTab] = useState<"models" | "knowledge" | "general" | "workspaces" | "shortcuts">("models");
  const [updaterState, setUpdaterState] = useState<UpdaterState | null>(null);
  const [proxyStatus, setProxyStatus] = useState<NetworkProxyStatus | null>(null);
  const [showProxyPopover, setShowProxyPopover] = useState(false);
  const [leftViewMode, setLeftViewMode] = useState<"unified" | "gemini_web">("unified");
  const [mcpGatewayStatus, setMcpGatewayStatus] = useState<McpGatewayStatus | null>(null);
  const [showMcpPopover, setShowMcpPopover] = useState(false);
  const [showMapWizard, setShowMapWizard] = useState(false);
  const [mapDirector, setMapDirector] = useState<MapDirectorState | null>(null);
  const [captureTrigger, setCaptureTrigger] = useState(0);
  const [decomposeTrigger, setDecomposeTrigger] = useState(0);
  const [destroyFx, setDestroyFx] = useState<DestroyFxEvent | null>(null);
  const [destroyedBySnapshot, setDestroyedBySnapshot] = useState<Record<string, DestroyFxItem[]>>({});
  const destroyFxUntilRef = useRef<number>(0);
  const pendingSnapTimerRef = useRef<number | null>(null);
  const [toastMsg, setToastMsg] = useState("");

  const [chatWidthPct, setChatWidthPct] = useState(34);
  const [draggingSplit, setDraggingSplit] = useState(false);
  const splitBodyRef = useRef<HTMLDivElement | null>(null);

  const [sending, setSending] = useState(false);
  const [liveStatus, setLiveStatus] = useState("");
  const [liveText, setLiveText] = useState("");
  const [liveThinking, setLiveThinking] = useState("");
  const [liveTools, setLiveTools] = useState<LiveToolItem[]>([]);
  const [liveStages, setLiveStages] = useState<WorkflowStage[]>([]);
  const [liveRoute, setLiveRoute] = useState<{
    requested: string;
    resolved: string;
    microFast?: boolean;
    lane?: string;
    autoRouted?: boolean;
    reason?: string;
    domain?: WorkflowDomainId;
    domainLabel?: string;
    domainShortLabel?: string;
    domainIcon?: string;
    domainLocked?: boolean;
  } | null>(null);
  const [liveGate, setLiveGate] = useState<{ status: string; kind: string; detail: string } | null>(null);
  const [liveCritic, setLiveCritic] = useState<{ score?: number; pass?: boolean; summary?: string } | null>(null);
  const [liveSteers, setLiveSteers] = useState<string[]>([]);
  const [workflowRefreshTick, setWorkflowRefreshTick] = useState(0);
  const [queuedPrompts, setQueuedPrompts] = useState<string[]>([]);

  const [workers, setWorkers] = useState<WorkerTask[]>([]);
  const [needsYouCount, setNeedsYouCount] = useState(0);
  const [workingCount, setWorkingCount] = useState(0);
  const [showFleetPopover, setShowFleetPopover] = useState(false);

  const [usageSnap, setUsageSnap] = useState<UsageSnapshot | null>(null);
  const [showUsagePopover, setShowUsagePopover] = useState(false);
  const [lastGeminiStagedText, setLastGeminiStagedText] = useState("");
  const [showAdvancedStatus, setShowAdvancedStatus] = useState(false);
  const [diffCount, setDiffCount] = useState(0);

  const [genexState, setGenexState] = useState<GenexState | null>(null);
  const [builds, setBuilds] = useState<{
    summary?: string;
    updatedAt?: string;
    steps: any[];
    boards?: Array<{ name: string; path: string; url: string }>;
    proofs: Array<{ name: string; path: string }>;
  }>({
    steps: [],
    boards: [],
    proofs: [],
  });

  const wsRef = useRef<WebSocket | null>(null);
  const chatHttpOpRef = useRef<CancelableOp | null>(null);
  const [wsReconnectTick, setWsReconnectTick] = useState(0);
  const toastTimerRef = useRef<number | null>(null);
  const toastExitTimerRef = useRef<number | null>(null);
  const [toastExiting, setToastExiting] = useState(false);
  const tokenBufRef = useRef<string>("");
  const tokenRafRef = useRef<number | null>(null);
  const thinkingBufRef = useRef<string>("");
  const thinkingRafRef = useRef<number | null>(null);
  const wsBackoffRef = useRef<number>(1500);
  const active3dModelPathRef = useRef<string>("");
  active3dModelPathRef.current = active3dModelPath || "";
  const workersInFlightRef = useRef<boolean>(false);
  const usageInFlightRef = useRef<boolean>(false);
  const tabSpatialRef = useRef<HTMLButtonElement | null>(null);
  const tabCanvasRef = useRef<HTMLButtonElement | null>(null);
  const [tabIndicator, setTabIndicator] = useState<{ left: number; width: number; visible: boolean }>({
    left: 0,
    width: 0,
    visible: false,
  });

  const activeProjectId = config?.activeProjectId || "";
  const activeProjectIdRef = useRef(activeProjectId);
  activeProjectIdRef.current = activeProjectId;
  const activeSessionRef = useRef<Session | null>(activeSession);
  activeSessionRef.current = activeSession;

  // Sync active session ID to built-in MCP gateway so Gemini Web edits/captures land in the same session!
  useEffect(() => {
    if (activeSession?.id) {
      api.setMcpActiveSession(activeSession.id).catch(() => {});
    }
  }, [activeSession?.id]);

  // Global /ws/events subscriber for live MCP tool activity, Canvas snapshots, 3D model reloads & timeline reflow
  useEffect(() => {
    api.getMcpGatewayStatus().then(setMcpGatewayStatus).catch(() => {});
    let ws: WebSocket | null = null;
    let closed = false;
    let backoff = 1500;
    let timer: number | null = null;

    const connect = () => {
      if (closed) return;
      const proto = window.location.protocol === "https:" ? "wss" : "ws";
      try {
        ws = new WebSocket(`${proto}://${window.location.host}/ws/events`);
      } catch {
        return;
      }
      ws.onopen = () => {
        backoff = 1500;
      };
      ws.onmessage = (e) => {
        try {
          const ev = JSON.parse(e.data);
          if (!ev || typeof ev !== "object") return;
          if (ev.type === "mcp_gateway_status" && ev.gateway) {
            setMcpGatewayStatus(ev.gateway);
          } else if (ev.type === "mcp_approval_request") {
            if (ev.gateway) setMcpGatewayStatus(ev.gateway);
            setShowMcpPopover(true);
            showToast(`待审批：${ev.approval?.title || "Gemini 网页请求执行本地操作"}`);
          } else if (ev.type === "mcp_tool_end") {
            api.getMcpGatewayStatus().then(setMcpGatewayStatus).catch(() => {});
          } else if (ev.type === "snapshot_created" && ev.snapshot) {
            if (!ev.projectId || ev.projectId === activeProjectIdRef.current) {
              const snap: Snapshot = ev.snapshot;
              setSnapshots((prev) => [snap, ...prev.filter((s) => s.id !== snap.id)]);
              setActiveSnapshot(snap);
            }
          } else if (ev.type === "model_updated") {
            if (!ev.projectId || ev.projectId === activeProjectIdRef.current) {
              setModelReloadTick((n) => n + 1);
            }
          } else if (ev.type === "session_synced" && ev.message) {
            if (ev.sessionId && ev.sessionId === activeSessionRef.current?.id) {
              const m: ChatMessage = ev.message;
              setMessages((prev) => (prev.some((x) => x.id === m.id) ? prev : [...prev, m]));
            }
          }
        } catch {}
      };
      ws.onclose = () => {
        if (closed) return;
        const wait = document.hidden ? Math.max(backoff, 8000) : backoff;
        backoff = Math.min(15000, Math.round(backoff * 1.6));
        timer = window.setTimeout(connect, wait);
      };
    };
    connect();
    return () => {
      closed = true;
      if (timer !== null) window.clearTimeout(timer);
      try {
        ws?.close();
      } catch {}
    };
  }, []);

  // Electron single-window shell hooks: 1:1 Gemini URL binding + image auto-ingest toast
  useEffect(() => {
    const shell = window.dreamcraftShell;
    if (!shell?.isElectron) return;
    const unsubUrl = shell.onGeminiUrlChanged((url) => {
      if (!/^https:\/\/gemini\.google\.com\/app\/[A-Za-z0-9_-]{6,}/.test(url)) return;
      const cur = activeSessionRef.current;
      if (!cur || cur.gemini_web_url === url) return;
      api
        .updateSession(cur.id, { gemini_web_url: url })
        .then((updated) => {
          setActiveSession((prev) => (prev?.id === updated.id ? updated : prev));
          setSessions((prev) => prev.map((s) => (s.id === updated.id ? updated : s)));
        })
        .catch(() => {});
    });
    const unsubImg = shell.onGeminiImageIngested((info) => {
      if (info?.ok) {
        showToast(`已自动收入 Gemini 网页效果图到画布：${info.relPath || ""}`);
      } else if (info?.error) {
        showToast(`收入效果图失败：${info.error}`);
      }
    });
    return () => {
      unsubUrl?.();
      unsubImg?.();
    };
  }, []);

  const handleSwitchToGeminiWeb = () => {
    setLeftViewMode("gemini_web");
  };

  const handleSwitchToUnified = () => {
    setLeftViewMode("unified");
    api.syncGeminiEmbedBounds({ visible: false }).catch(() => {});
  };

  const handleSendToGeminiWeb = async (opts?: {
    snapshotId?: string;
    pickIds?: string[];
    note?: string;
    copyMode?: "auto" | "image" | "text";
  }) => {
    const sid = activeSessionRef.current?.id || "";
    try {
      const needSwitch = leftViewMode !== "gemini_web";
      if (needSwitch) setLeftViewMode("gemini_web");
      const brief = await api.stageGeminiWebHandoff({
        sessionId: sid,
        projectId: activeProjectIdRef.current,
        pickIds: opts?.pickIds,
        snapshotId: opts?.snapshotId,
        note: opts?.note || "",
        copyToClipboard: true,
        copyMode: opts?.copyMode || "auto",
        focusGemini: true,
      });
      if (brief.handoffText) {
        setLastGeminiStagedText(brief.handoffText);
      }
      if (!brief.clipboard?.copiedImage && !brief.clipboard?.copiedText && brief.handoffText) {
        navigator.clipboard?.writeText(brief.handoffText).catch(() => {});
      }
      showToast(
        brief.clipboard?.copiedImage
          ? "已复制实机标注图并聚焦左侧 Gemini，直接按 Ctrl+V 粘贴（可点顶栏复制键补发 3D 坐标文字）"
          : "已复制项目进度与 3D 锚点文字并聚焦左侧 Gemini，直接按 Ctrl+V 粘贴发送"
      );
    } catch (e: any) {
      showToast(`发送给 Gemini 网页失败：${e?.message || String(e)}`);
    }
  };
  const activeSessionIdRef = useRef<string>(activeSession?.id || "");
  activeSessionIdRef.current = activeSession?.id || "";
  const sendingRef = useRef<boolean>(sending);
  sendingRef.current = sending;
  const usagePopoverRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!showUsagePopover) return;
    const onDocDown = (e: MouseEvent) => {
      if (usagePopoverRef.current && !usagePopoverRef.current.contains(e.target as Node)) {
        setShowUsagePopover(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setShowUsagePopover(false);
    };
    window.addEventListener("mousedown", onDocDown);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", onDocDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [showUsagePopover]);

  const showToast = (msg: string) => {
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
    if (toastExitTimerRef.current) window.clearTimeout(toastExitTimerRef.current);
    setToastExiting(false);
    setToastMsg(msg);
    toastTimerRef.current = window.setTimeout(() => {
      setToastExiting(true);
      toastExitTimerRef.current = window.setTimeout(() => {
        setToastMsg("");
        setToastExiting(false);
      }, 240);
    }, 2400);
  };

  useEffect(() => {
    const syncIndicator = () => {
      if (drawerTab) {
        setTabIndicator((prev) => (prev.visible ? { ...prev, visible: false } : prev));
        return;
      }
      const btn = rightTab === "spatial" ? tabSpatialRef.current : tabCanvasRef.current;
      if (btn) {
        setTabIndicator({ left: btn.offsetLeft + 8, width: Math.max(16, btn.offsetWidth - 16), visible: true });
      }
    };
    syncIndicator();
    window.addEventListener("resize", syncIndicator);
    return () => window.removeEventListener("resize", syncIndicator);
  }, [rightTab, drawerTab, sidebarOpen, maximizeWorkbench]);

  const refreshStudio = async () => {
    try {
      const st = await api.getStudioStatus();
      if (st.connected && st.studios.length > 0) {
        const first = st.studios[0];
        setStudioStatus({ connected: true, label: `Studio 在线 · ${first.file || first.name || first.id}` });
      } else {
        setStudioStatus({ connected: false, label: "Studio 未连接" });
      }
    } catch {
      setStudioStatus({ connected: false, label: "Studio 未连接" });
    }
  };

  const refreshModels = async (pid = activeProjectId) => {
    if (!pid) return;
    try {
      const res = await api.listModels(pid);
      if (activeProjectIdRef.current !== pid) return;
      setModels(res.models || []);
    } catch {}
  };

  const refreshGenex = async (pid = activeProjectId) => {
    if (!pid) return;
    try {
      const st = await api.getGenexState(pid);
      if (activeProjectIdRef.current !== pid) return;
      setGenexState(st);
    } catch {}
  };

  const refreshCatalog = async (force = false) => {
    setLoadingCatalog(true);
    try {
      const res = await api.getModelsCatalog(force);
      setModelCatalog(res.groups || []);
    } catch {} finally {
      setLoadingCatalog(false);
    }
  };

  const refreshProxyStatus = async () => {
    try {
      const st = await api.getNetworkProxy();
      setProxyStatus(st);
    } catch {}
  };

  const handleCreateSession = async () => {
    if (!activeProjectId) return;
    const created = await api.createSession(activeProjectId, "新对话", config?.engine.provider);
    setSessions((prev) => [created, ...prev]);
    setActiveSession(created);
    setMaximizeWorkbench(false);
  };

  useEffect(() => {
    api.getConfig().then((c) => {
      setConfig(c);
      const ds = c.engine?.workflow?.defaultSpeed;
      if (ds === "auto" || ds === "fast" || ds === "continuous") {
        setWorkflowSpeed(ds);
      }
    }).catch(() => {});
    refreshCatalog(false);
    refreshStudio();
    refreshProxyStatus();
    const timer = setInterval(refreshStudio, 9000);
    const proxyTimer = setInterval(refreshProxyStatus, 25000);
    const onPyReady = () => {
      const apiBridge = (window as any).pywebview?.api;
      if (typeof apiBridge?.is_frameless === "function") {
        apiBridge.is_frameless().then((v: boolean) => setIsFramelessWin(Boolean(v))).catch(() => setIsFramelessWin(false));
      } else {
        setIsFramelessWin(true);
      }
      apiBridge?.is_maximized?.().then((v: boolean) => setWinMaximized(Boolean(v))).catch(() => {});
      requestAnimationFrame(() => {
        requestAnimationFrame(() => {
          apiBridge?.signal_ready?.();
        });
      });
    };
    if ((window as any).pywebview?.api) onPyReady();
    window.addEventListener("pywebviewready", onPyReady);
    return () => {
      clearInterval(timer);
      clearInterval(proxyTimer);
      window.removeEventListener("pywebviewready", onPyReady);
    };
  }, []);

  // Global IDE Keyboard Shortcuts (Ctrl/Cmd+K, B, \, N) + Global Clipboard Screenshot Paste
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const mod = e.ctrlKey || e.metaKey;
      if (!mod) return;
      const k = e.key.toLowerCase();
      if (k === "k") {
        e.preventDefault();
        setCmdOpen((v) => !v);
      } else if (k === "b") {
        e.preventDefault();
        setSidebarOpen((v) => !v);
      } else if (e.key === "\\") {
        e.preventDefault();
        setMaximizeWorkbench((v) => !v);
      } else if (k === "n" && !e.shiftKey) {
        e.preventDefault();
        handleCreateSession();
      }
    };
    const onGlobalPaste = (e: ClipboardEvent) => {
      const activeEl = document.activeElement as HTMLElement | null;
      if (activeEl && (activeEl.tagName === "TEXTAREA" || activeEl.tagName === "INPUT" || activeEl.isContentEditable)) {
        return;
      }
      const items = e.clipboardData?.items;
      if (!items) return;
      for (let i = 0; i < items.length; i++) {
        if (items[i].type.startsWith("image/")) {
          const f = items[i].getAsFile();
          if (f) {
            e.preventDefault();
            const reader = new FileReader();
            reader.onload = () => {
              if (typeof reader.result === "string") {
                handleUploadImage(reader.result, f.name || "剪贴板截图");
              }
            };
            reader.readAsDataURL(f);
            return;
          }
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("paste", onGlobalPaste);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("paste", onGlobalPaste);
    };
  }, [activeProjectId, config?.engine.provider]);

  // Resizable splitter between Chat & Workbench (rAF-throttled silky drag)
  useEffect(() => {
    if (!draggingSplit) return;
    let rafId: number | null = null;
    let latestX = 0;
    const applySplit = () => {
      rafId = null;
      const box = splitBodyRef.current?.getBoundingClientRect();
      if (!box || box.width <= 1) return;
      const sidebarW = sidebarOpen ? 236 : 0;
      const usableW = Math.max(400, box.width - sidebarW);
      const pct = ((latestX - (box.left + sidebarW)) / usableW) * 100;
      setChatWidthPct(Math.max(26, Math.min(62, pct)));
    };
    const onMove = (ev: MouseEvent) => {
      latestX = ev.clientX;
      if (rafId === null) rafId = requestAnimationFrame(applySplit);
    };
    const onUp = () => setDraggingSplit(false);
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
    return () => {
      if (rafId !== null) cancelAnimationFrame(rafId);
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
  }, [draggingSplit, sidebarOpen]);

  useEffect(() => {
    if (!activeProjectId) return;
    let cancelled = false;
    if (pendingSnapTimerRef.current !== null) {
      window.clearTimeout(pendingSnapTimerRef.current);
      pendingSnapTimerRef.current = null;
    }
    setActiveSession(null);
    setMessages([]);
    setSnapshots([]);
    setActiveSnapshot(null);
    setGenexState(null);
    setDestroyFx(null);
    setDestroyedBySnapshot({});
    setAttachedPicks([]);
    setMentionedFiles([]);
    setQueuedPrompts([]);
    api.listSessions(activeProjectId).then(async (res) => {
      if (cancelled) return;
      let list = res.sessions || [];
      if (list.length === 0) {
        const created = await api.createSession(activeProjectId, "空间地图与建模", config?.engine.provider);
        if (cancelled) return;
        list = [created];
      }
      setSessions(list);
      setActiveSession(list[0]);
    });
    api.listSnapshots(activeProjectId).then((res) => {
      if (cancelled) return;
      setSnapshots(res.snapshots || []);
      setActiveSnapshot(res.snapshots?.[0] || null);
    });
    api.getBuilds(activeProjectId).then((b) => {
      if (!cancelled) setBuilds(b);
    }).catch(() => {});
    api.getMapDirector(activeProjectId).then((r) => {
      if (!cancelled) setMapDirector(r.director || null);
    }).catch(() => {
      if (!cancelled) setMapDirector(null);
    });
    setActive3dModelPath(null);
    refreshModels(activeProjectId);
    refreshGenex(activeProjectId);
    api.getDiff(activeProjectId).then((d) => {
      if (cancelled) return;
      setDiffCount(d.files?.length || 0);
      setDiffBranch(d.isGitRepo ? d.branch : "");
    }).catch(() => {
      if (cancelled) return;
      setDiffCount(0);
      setDiffBranch("");
    });
    api.listWorkers(activeProjectId).then((r) => {
      if (cancelled) return;
      setWorkers(r.workers || []);
      setNeedsYouCount(r.needsYouCount || 0);
      setWorkingCount(r.workingCount || 0);
    }).catch(() => {});
    api.listEvolutions(activeProjectId, 4).then((r) => {
      if (cancelled) return;
      setLiveEvolution(r.evolutions?.[0] || null);
    }).catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [activeProjectId]);

  // System / Light / Dark Theme Synchronization + Windows DWM Sync
  useEffect(() => {
    const onShortcut = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "t") {
        e.preventDefault();
        setDrawerTab(null);
        setActive3dModelPath(null);
        setRightTab("canvas");
        setCanvasKind((cur) => (cur === "tuner" ? "design" : "tuner"));
      }
    };
    window.addEventListener("keydown", onShortcut);
    return () => window.removeEventListener("keydown", onShortcut);
  }, []);

  const themePref: ThemePref = ((config?.ui?.theme as ThemePref) || "system");
  useEffect(() => {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const apply = () => {
      const isDark = themePref === "dark" || (themePref === "system" && mq.matches);
      document.documentElement.dataset.theme = isDark ? "dark" : "light";
      (window as any).pywebview?.api?.set_theme?.(isDark);
    };
    apply();
    mq.addEventListener("change", apply);
    return () => mq.removeEventListener("change", apply);
  }, [themePref]);

  const handleSaveTheme = async (next: ThemePref) => {
    const updated = await api.patchConfig({ ui: { ...(config?.ui || {}), theme: next } });
    setConfig(updated);
    showToast(`主题已切换：${next === "system" ? "跟随系统" : next === "light" ? "柔和浅色" : "静谧深色"}`);
  };

  const navigateWorkbench = (tab: "spatial" | "design" | "assets" | "diff" | "files") => {
    if (tab === "spatial") {
      setDrawerTab(null);
      setRightTab("spatial");
    } else if (tab === "design") {
      setDrawerTab(null);
      setCanvasKind("design");
      setActive3dModelPath(null);
      setRightTab("canvas");
    } else if (tab === "assets") {
      setDrawerTab(null);
      setCanvasKind("asset");
      setRightTab("canvas");
    } else if (tab === "diff") {
      setDrawerTab("diff");
    } else if (tab === "files") {
      setDrawerTab("files");
    }
  };

  const refreshWorkers = async (pid = activeProjectId) => {
    if (workersInFlightRef.current || document.hidden) return;
    workersInFlightRef.current = true;
    try {
      const r = await api.listWorkers(pid || undefined);
      if (pid && activeProjectIdRef.current !== pid) return;
      const nextWorkers = r.workers || [];
      const nextNeeds = r.needsYouCount || 0;
      const nextWorking = r.workingCount || 0;
      setWorkers((prev) =>
        prev.length === nextWorkers.length && JSON.stringify(prev) === JSON.stringify(nextWorkers) ? prev : nextWorkers
      );
      setNeedsYouCount((prev) => (prev === nextNeeds ? prev : nextNeeds));
      setWorkingCount((prev) => (prev === nextWorking ? prev : nextWorking));
    } catch {
    } finally {
      workersInFlightRef.current = false;
    }
  };

  const refreshUsage = async (force = false) => {
    if (usageInFlightRef.current || (!force && document.hidden)) return;
    usageInFlightRef.current = true;
    try {
      const u = await api.getUsage(force);
      setUsageSnap(u);
    } catch {
    } finally {
      usageInFlightRef.current = false;
    }
  };

  useEffect(() => {
    refreshUsage(false);
    const t = window.setInterval(() => refreshUsage(false), 90_000);
    return () => window.clearInterval(t);
  }, []);

  useEffect(() => {
    if (!activeProjectId) return;
    const ms = workingCount > 0 || showFleetPopover ? 2500 : 12000;
    const t = window.setInterval(() => refreshWorkers(activeProjectId), ms);
    return () => window.clearInterval(t);
  }, [activeProjectId, workingCount, showFleetPopover]);

  // Clear queued prompts when switching sessions so Session A's queue never fires into Session B
  useEffect(() => {
    setQueuedPrompts([]);
  }, [activeSession?.id]);

  // Auto-drain queued follow-up prompts cleanly without stealing unrelated composer attachments
  useEffect(() => {
    if (!sending && queuedPrompts.length > 0 && activeSession && config) {
      const [nextPrompt, ...rest] = queuedPrompts;
      setQueuedPrompts(rest);
      dispatchTurn(nextPrompt, [], []);
    }
  }, [sending, queuedPrompts.length, activeSession?.id]);

  const resetLiveState = () => {
    tokenBufRef.current = "";
    if (tokenRafRef.current !== null) {
      cancelAnimationFrame(tokenRafRef.current);
      tokenRafRef.current = null;
    }
    thinkingBufRef.current = "";
    if (thinkingRafRef.current !== null) {
      cancelAnimationFrame(thinkingRafRef.current);
      thinkingRafRef.current = null;
    }
    sendingRef.current = false;
    setSending(false);
    setLiveStatus("");
    setLiveText("");
    setLiveThinking("");
    setLiveTools([]);
    setLiveStages([]);
    setLiveRoute(null);
    setLiveGate(null);
    setLiveCritic(null);
    setLiveSteers([]);
  };

  // Load messages & reset live state ONLY when activeSession changes (NOT on every WS reconnect tick!)
  useEffect(() => {
    if (!activeSession) return;
    let cancelled = false;
    const sessId = activeSession.id;
    chatHttpOpRef.current?.cancel();
    chatHttpOpRef.current = null;
    wsBackoffRef.current = 1500;
    resetLiveState();
    api.listMessages(sessId).then((res) => {
      if (!cancelled) setMessages(res.messages || []);
    }).catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [activeSession?.id]);

  useEffect(() => {
    if (!activeSession) return;
    let cancelled = false;
    const sessId = activeSession.id;
    const resetLive = resetLiveState;

    if (wsRef.current) {
      wsRef.current.close();
      wsRef.current = null;
    }
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws/chat/${sessId}`);
    ws.onopen = () => {
      wsBackoffRef.current = 1500;
    };
    ws.onmessage = (ev) => {
      if (cancelled) return;
      try {
        const data = JSON.parse(ev.data);
        const curPid = activeProjectIdRef.current;
        if (data.type === "status") {
          setLiveStatus(data.text || "");
        } else if (data.type === "thinking") {
          if (data.delta) {
            thinkingBufRef.current += String(data.delta);
            if (thinkingRafRef.current === null) {
              thinkingRafRef.current = requestAnimationFrame(() => {
                const chunk = thinkingBufRef.current;
                thinkingBufRef.current = "";
                thinkingRafRef.current = null;
                if (chunk) setLiveThinking((prev) => (prev + chunk).slice(-4000));
              });
            }
          }
        } else if (data.type === "token") {
          tokenBufRef.current += data.delta || "";
          if (tokenRafRef.current === null) {
            tokenRafRef.current = requestAnimationFrame(() => {
              const chunk = tokenBufRef.current;
              tokenBufRef.current = "";
              tokenRafRef.current = null;
              if (chunk) setLiveText((prev) => prev + chunk);
            });
          }
        } else if (data.type === "tool_start") {
          setLiveTools((prev) => [
            ...prev,
            {
              id: data.id || undefined,
              tool: data.tool,
              detail: data.detail || "",
              status: "running",
              startedAt: Date.now(),
            },
          ]);
        } else if (data.type === "tool_end") {
          setLiveTools((prev) => {
            let realIdx = -1;
            if (data.id) {
              realIdx = prev.findIndex((t) => t.id === data.id);
            }
            if (realIdx === -1) {
              const rIdx = [...prev].reverse().findIndex((t) => t.status === "running" && t.tool === data.tool);
              if (rIdx !== -1) realIdx = prev.length - 1 - rIdx;
            }
            if (realIdx === -1) {
              return [
                ...prev,
                {
                  id: data.id,
                  tool: data.tool,
                  detail: data.detail || "",
                  status: data.ok ? "ok" : "err",
                  duration_sec: data.duration_sec ?? null,
                  summary: data.summary || "",
                },
              ];
            }
            return prev.map((t, i) =>
              i === realIdx
                ? {
                    ...t,
                    status: data.ok ? "ok" : "err",
                    detail: data.detail || t.detail || "",
                    duration_sec:
                      data.duration_sec !== undefined && data.duration_sec !== null
                        ? data.duration_sec
                        : t.startedAt
                        ? Number(((Date.now() - t.startedAt) / 1000).toFixed(2))
                        : null,
                    summary: data.summary || t.summary || "",
                  }
                : t
            );
          });
        } else if (data.type === "visual_progress") {
          setLiveEvolution({
            runId: String(data.runId || "live"),
            projectId: String(data.projectId || curPid),
            title: String(data.title || "实时制作演进"),
            kind: String(data.kind || "map"),
            modelPath: String(data.modelPath || ""),
            beforeUrl: String(data.beforeUrl || ""),
            afterUrl: String(data.afterUrl || ""),
            beforeLabel: data.steps?.[0]?.label || "初始状态",
            afterLabel: data.step?.label || (data.phase === "final" ? "最终结果" : "最新进度"),
            steps: Array.isArray(data.steps) ? data.steps : [],
            inProgress: data.phase !== "final",
          });
          if (data.modelPath) {
            if (!active3dModelPathRef.current || active3dModelPathRef.current === data.modelPath) {
              setModelReloadTick((t) => t + 1);
            }
            refreshModels(curPid);
          }
        } else if (data.type === "workflow_route") {
          setLiveRoute({
            requested: data.requested || "auto",
            resolved: data.resolved || "fast",
            microFast: Boolean(data.microFast),
            lane: data.lane || (data.microFast ? "micro_fast" : data.resolved || "fast"),
            autoRouted: Boolean(data.autoRouted),
            reason: data.reason || "",
            domain: data.domain || undefined,
            domainLabel: data.domainLabel || "",
            domainShortLabel: data.domainShortLabel || "",
            domainIcon: data.domainIcon || "",
            domainLocked: Boolean(data.domainLocked),
          });
          if (data.domain && data.domainShortLabel) {
            setLastDetectedDomain({
              id: data.domain as WorkflowDomainId,
              label: data.domainLabel || data.domainShortLabel,
              shortLabel: data.domainShortLabel,
              icon: data.domainIcon || "🧭",
            });
          }
        } else if (data.type === "workflow_stages") {
          setLiveStages(data.stages || []);
        } else if (data.type === "workflow_gate") {
          setLiveGate({ status: data.status || "checking", kind: data.kind || "", detail: data.detail || "" });
        } else if (data.type === "workflow_critic") {
          setLiveCritic(data.critic || null);
        } else if (data.type === "decision_card" && data.decision) {
          setLiveStatus("等待你点击确认接下来的方案…");
        } else if (data.type === "checkpoint") {
          setWorkflowRefreshTick((n) => n + 1);
          showToast(`已创建安全存档点：${data.checkpoint?.label || data.checkpoint?.id || ""}`);
        } else if (data.type === "steer_queued") {
          const txt = data.note?.text || "";
          if (txt) setLiveSteers((prev) => [...prev, txt]);
          showToast("已发送实时插话，将在当前步骤立即注入纠偏");
        } else if (data.type === "steer_applied") {
          showToast("实时插话已注入 Agent 执行流");
        } else if (data.type === "stage_snapshot" && data.snapshot) {
          setSnapshots((prev) => [data.snapshot, ...prev.filter((s) => s.id !== data.snapshot.id)]);
          setActiveSnapshot(data.snapshot);
        } else if (data.type === "spatial_fx" && data.fx === "destroy" && Array.isArray(data.items) && data.items.length > 0) {
          const fxItems: DestroyFxItem[] = data.items;
          const fxId = String(data.id || `fx_${Date.now()}`);
          const targetSnapId = fxItems[0]?.snapshotId || "";
          setRightTab("spatial");
          if (targetSnapId) {
            setSnapshots((curList) => {
              const found = curList.find((s) => s.id === targetSnapId);
              if (found) setActiveSnapshot(found);
              return curList;
            });
          }
          setDestroyFx({ id: fxId, items: fxItems });
          destroyFxUntilRef.current = Date.now() + 1480;
          setDestroyedBySnapshot((prev) => {
            const next = { ...prev };
            for (const it of fxItems) {
              if (!it.snapshotId) continue;
              const arr = next[it.snapshotId] || [];
              if (!arr.some((x) => x.target && x.target === it.target)) {
                next[it.snapshotId] = [...arr, it];
              }
            }
            return next;
          });
        } else if (data.type === "builds_updated" && data.builds) {
          setBuilds((prev) => ({
            ...prev,
            summary: data.builds.summary ?? prev.summary,
            updatedAt: data.builds.updatedAt ?? prev.updatedAt,
            steps: data.builds.steps || prev.steps,
          }));
        } else if (data.type === "done") {
          // Commit finished assistant message synchronously BEFORE resetLive so the reply never blank-flashes!
          if (data.message && data.message.id) {
            const doneMsg: ChatMessage = data.snapshot
              ? { ...data.message, snapshot: data.snapshot }
              : data.message;
            setMessages((prev) => {
              const filtered = prev.filter((m) => m.id !== doneMsg.id);
              return [...filtered, doneMsg];
            });
          }
          resetLive();
          setWorkflowRefreshTick((n) => n + 1);
          api.listMessages(sessId).then((res) => {
            if (!cancelled) setMessages(res.messages || []);
          }).catch(() => {});
          api.listSessions(curPid).then((r) => {
            if (cancelled) return;
            const list = r.sessions || [];
            setSessions(list);
            const cur = list.find((s) => s.id === sessId);
            if (cur) setActiveSession(cur);
          }).catch(() => {});
          api.getDiff(curPid).then((d) => {
            if (!cancelled) setDiffCount(d.files?.length || 0);
          }).catch(() => {});
          if (data.workflow?.memoryCompacted) {
            showToast("已自动压缩早期长对话记忆，保留所有坐标与资产记录");
          }
          if (data.snapshot) {
            const nextSnap = data.snapshot;
            setSnapshots((prev) => [nextSnap, ...prev.filter((s) => s.id !== nextSnap.id)]);
            // Also refresh full snapshot list so multi-angle batches (3-4 views + sheet) all appear in canvas strip immediately
            api.listSnapshots(curPid).then((r) => {
              if (!cancelled && Array.isArray(r.snapshots) && r.snapshots.length > 0) {
                setSnapshots(r.snapshots);
              }
            }).catch(() => {});
            const waitMs = Math.max(0, destroyFxUntilRef.current - Date.now());
            if (pendingSnapTimerRef.current !== null) {
              window.clearTimeout(pendingSnapTimerRef.current);
              pendingSnapTimerRef.current = null;
            }
            if (waitMs > 40) {
              pendingSnapTimerRef.current = window.setTimeout(() => {
                pendingSnapTimerRef.current = null;
                setDestroyFx(null);
                setActiveSnapshot(nextSnap);
              }, waitMs);
            } else {
              setDestroyFx(null);
              setActiveSnapshot(nextSnap);
            }
            if (["isolated_model", "motion_preview", "gameplay_verify"].includes(nextSnap.source)) {
              navigateWorkbench("spatial");
            }
          }
        } else if (data.type === "cancelled") {
          resetLive();
          showToast("已立即终止本轮生成与子进程");
        } else if (data.type === "error") {
          resetLive();
          setMessages((prev) => [
            ...prev,
            {
              id: `err_${Date.now()}`,
              session_id: sessId,
              role: "assistant",
              content: `执行出错：${data.error}`,
              tool_events: [],
              pick_ids: [],
              created_at: new Date().toISOString(),
            },
          ]);
        }
      } catch {}
    };
    ws.onerror = () => {
      // Let ws.onclose handle disconnect cleanly without killing HTTP fallback or hiding toast
    };
    let reconnectTimer: number | null = null;
    ws.onclose = () => {
      if (!cancelled) {
        const httpActive = Boolean(chatHttpOpRef.current);
        const wasSending = sendingRef.current && !httpActive;
        if (!httpActive) {
          sendingRef.current = false;
          setSending(false);
        }
        if (wasSending) showToast("与本地服务连接短暂断开，正在自动重连…");
        const delay = wsBackoffRef.current;
        wsBackoffRef.current = Math.min(15000, Math.round(delay * 1.8));
        const scheduleReconnect = () => {
          reconnectTimer = window.setTimeout(() => {
            if (cancelled) return;
            if (document.hidden) {
              scheduleReconnect();
              return;
            }
            setWsReconnectTick((n) => n + 1);
          }, delay);
        };
        scheduleReconnect();
      }
    };
    wsRef.current = ws;
    return () => {
      cancelled = true;
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      if (pendingSnapTimerRef.current !== null) {
        window.clearTimeout(pendingSnapTimerRef.current);
        pendingSnapTimerRef.current = null;
      }
      if (tokenRafRef.current !== null) {
        cancelAnimationFrame(tokenRafRef.current);
        tokenRafRef.current = null;
      }
      if (thinkingRafRef.current !== null) {
        cancelAnimationFrame(thinkingRafRef.current);
        thinkingRafRef.current = null;
      }
      ws.close();
    };
  }, [activeSession?.id, wsReconnectTick]);

  const dispatchTurn = async (
    text: string,
    picksOverride?: AttachedPickDraft[],
    filesOverride?: string[],
    featureBuild?: { action: "plan_and_run" | "resume" | "run_step"; goal?: string; stepId?: string; mode?: "append" | "replace_pending" }
  ) => {
    if (!activeSession || !config) return;
    if (sendingRef.current) {
      setQueuedPrompts((prev) => [...prev, text]);
      showToast("当前任务执行中，已加入待发送队列");
      return;
    }
    sendingRef.current = true;
    const usePicks = picksOverride ?? attachedPicks;
    const useFiles = filesOverride ?? mentionedFiles;
    const pickIds = usePicks.map((p) => p.pick.id);
    const focusedPartPaths = usePicks.flatMap((p) => p.focusedPartPaths);

    const optimistic: ChatMessage = {
      id: `local_${Date.now()}`,
      session_id: activeSession.id,
      role: "user",
      content: text,
      tool_events: [],
      pick_ids: pickIds,
      picks: usePicks.map((a) => a.pick),
      meta:
        focusedPartPaths.length > 0 || useFiles.length > 0
          ? {
              ...(focusedPartPaths.length > 0 ? { focusedPartPaths } : {}),
              ...(useFiles.length > 0 ? { mentionedFiles: useFiles } : {}),
            }
          : undefined,
      created_at: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, optimistic]);
    if (!picksOverride) setAttachedPicks([]);
    if (!filesOverride) setMentionedFiles([]);
    setSending(true);
    setLiveStatus(
      workflowSpeed === "continuous"
        ? "启动持续多阶段流程…"
        : workflowSpeed === "auto"
        ? "自动评估任务复杂度…"
        : "连接模型引擎…"
    );
    setLiveText("");
    setLiveTools([]);
    setLiveStages([]);
    setLiveRoute(null);
    setLiveGate(null);
    setLiveCritic(null);
    setLiveSteers([]);
    if (maximizeWorkbench) setMaximizeWorkbench(false);

    const payload = {
      message: text,
      pick_ids: pickIds,
      focused_part_paths: focusedPartPaths,
      mentioned_files: useFiles,
      mode: agentMode,
      speed: featureBuild ? "continuous" : workflowSpeed,
      workflow_domain: workflowDomain,
      feature_build: featureBuild || undefined,
      provider: config.engine.provider,
      model: config.engine.model || "",
      effort: config.engine.effort || "high",
    };

    if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify(payload));
    } else {
      const reqSessionId = activeSession.id;
      const reqProjectId = activeProjectId;
      chatHttpOpRef.current?.cancel();
      const op = new CancelableOp("对话执行");
      chatHttpOpRef.current = op;
      try {
        const resp = await fetch("/api/chat/turn", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Dreamcraft-Op-Id": op.id,
          },
          signal: op.signal,
          body: JSON.stringify({ session_id: reqSessionId, ...payload }),
        });
        if (resp.status === 499) return;
        const res = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          throw new Error(res?.detail || `HTTP ${resp.status}`);
        }
        if (op.cancelled) return;
        if (res.snapshot && activeProjectIdRef.current === reqProjectId) {
          setSnapshots((prev) => [res.snapshot, ...prev.filter((s) => s.id !== res.snapshot.id)]);
          setActiveSnapshot(res.snapshot);
        }
        if (activeSessionIdRef.current === reqSessionId) {
          const refreshed = await api.listMessages(reqSessionId);
          if (activeSessionIdRef.current === reqSessionId) {
            setMessages(refreshed.messages || []);
          }
        }
      } catch (e: any) {
        if (op.cancelled || isAbortError(e)) return;
        if (activeSessionIdRef.current === reqSessionId) {
          showToast(`发送失败：${e?.message || String(e)}`);
        }
      } finally {
        if (chatHttpOpRef.current === op) chatHttpOpRef.current = null;
        if (activeSessionIdRef.current === reqSessionId) {
          setSending(false);
          setLiveStatus("");
        }
      }
    }
  };

  const buildDraftsFromMessage = (userMsg: ChatMessage): AttachedPickDraft[] => {
    const picksList = Array.isArray(userMsg.picks) ? userMsg.picks : [];
    const savedFocused = Array.isArray(userMsg.meta?.focusedPartPaths) ? userMsg.meta!.focusedPartPaths! : [];
    return picksList.map((pick, idx) => {
      let focusedForPick: string[] = [];
      if (savedFocused.length > 0) {
        if (picksList.length === 1) {
          focusedForPick = [...savedFocused];
        } else {
          const contained = pick.anchor?.containedParts || [];
          const matched = savedFocused.filter((fp) => contained.some((cp) => cp.fullName === fp || cp.name === fp));
          focusedForPick = matched.length > 0 ? matched : idx === 0 ? [...savedFocused] : [];
        }
      }
      return { pick, focusedPartPaths: focusedForPick };
    });
  };

  const restorePickInViewport = async (
    pick: SpatialPick,
    focusedPartPaths: string[] = [],
    switchToSpatial = false
  ) => {
    if (switchToSpatial) {
      setDrawerTab(null);
      setRightTab("spatial");
    }
    const sid = pick.snapshot_id;
    if (sid) {
      const localSnap = snapshots.find((s) => s.id === sid);
      if (localSnap) {
        setActiveSnapshot(localSnap);
      } else {
        try {
          const res = await api.getSnapshot(sid);
          if (res?.snapshot) {
            setSnapshots((prev) => [res.snapshot, ...prev.filter((s) => s.id !== res.snapshot.id)]);
            setActiveSnapshot(res.snapshot);
          }
        } catch {
          // Snapshot may have been deleted; pick's own annotated/crop visuals still travel to backend!
        }
      }
    }
    setExternalRestorePick({ pick, focusedPartPaths, nonce: Date.now() + Math.floor(Math.random() * 1000) });
  };

  const handleRetryMessage = (userMsg: ChatMessage) => {
    const drafts = buildDraftsFromMessage(userMsg);
    const filesOverride = Array.isArray(userMsg.meta?.mentionedFiles) ? [...userMsg.meta!.mentionedFiles!] : [];
    if (drafts.length > 0) {
      restorePickInViewport(drafts[0].pick, drafts[0].focusedPartPaths, false).catch(() => {});
    }
    dispatchTurn(userMsg.content, drafts, filesOverride);
  };

  const handleRestoreToComposer = (userMsg: ChatMessage) => {
    const drafts = buildDraftsFromMessage(userMsg);
    const files = Array.isArray(userMsg.meta?.mentionedFiles) ? [...userMsg.meta!.mentionedFiles!] : [];
    if (drafts.length > 0) {
      setAttachedPicks(drafts);
      restorePickInViewport(drafts[0].pick, drafts[0].focusedPartPaths, true).catch(() => {});
    }
    if (files.length > 0) {
      setMentionedFiles(files);
    }
  };

  const handleStopTurn = () => {
    if (chatHttpOpRef.current) {
      chatHttpOpRef.current.cancel();
      chatHttpOpRef.current = null;
      setSending(false);
      setLiveStatus("");
      showToast("已手动停止当前对话任务");
      return;
    }
    if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: "cancel" }));
    } else {
      setSending(false);
      setLiveStatus("");
    }
  };

  const handleSteerLive = async (text: string) => {
    if (!activeSession || !text.trim()) return;
    if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      wsRef.current.send(
        JSON.stringify({
          type: "steer",
          message: text.trim(),
          mode: agentMode,
          speed: workflowSpeed,
          provider: config?.engine.provider,
          model: config?.engine.model || "",
          effort: config?.engine.effort || "high",
        })
      );
      return;
    }
    try {
      await api.steerSession(activeSession.id, text.trim());
      setLiveSteers((prev) => [...prev, text.trim()]);
      showToast("已发送实时插话纠偏");
    } catch (e: any) {
      showToast(`插话失败：${e?.message || String(e)}`);
    }
  };

  const handleAttachPick = (draft: AttachedPickDraft) => {
    setAttachedPicks((prev) => [draft, ...prev.filter((p) => p.pick.id !== draft.pick.id)]);
  };

  const handleAddMentionFile = (relPath: string) => {
    setMentionedFiles((prev) => (prev.includes(relPath) ? prev : [...prev, relPath]));
  };

  const handleImportProofToSpatial = async (relPath: string, name: string) => {
    if (!activeProjectId) return;
    try {
      const res = await api.openAssetSnapshot(activeProjectId, relPath, name);
      setSnapshots((prev) => [res.snapshot, ...prev.filter((s) => s.id !== res.snapshot.id)]);
      setActiveSnapshot(res.snapshot);
      setRightTab("spatial");
      showToast(`已打开 ${name}（左键单点识部位 · 拖框贴合物体）`);
    } catch (e: any) {
      showToast(`载入图片失败：${e?.message || String(e)}`);
    }
  };

  const handleSetReference = async (relPath: string, name: string) => {
    if (!activeProjectId) return;
    try {
      const res = await api.setMapReference(activeProjectId, relPath, name);
      setMapDirector(res.director);
      showToast(`已将「${name}」设为目标效果图并提取主色板`);
    } catch (e: any) {
      showToast(`设置目标效果图失败：${e?.message || String(e)}`);
    }
  };

  const handleLockCamera = async (snapshotId = "") => {
    if (!activeProjectId) return;
    try {
      const res = await api.lockReferenceCamera(activeProjectId, snapshotId);
      setMapDirector(res.director);
      showToast("已锁定对比主视角，后续抓拍将自动复原此机位");
    } catch (e: any) {
      showToast(`锁定机位失败：${e?.message || String(e)}`);
    }
  };

  const handleRunMapStage = async (_step: number, prompt: string, withCompareSheet?: boolean) => {
    setShowMapWizard(false);
    let finalPrompt = prompt;
    if (withCompareSheet && activeSnapshot && mapDirector?.referenceImagePath) {
      try {
        const res = await api.createCompareSheet(activeProjectId, activeSnapshot.id);
        if (res.snapshot) {
          setSnapshots((prev) => [res.snapshot, ...prev.filter((s) => s.id !== res.snapshot.id)]);
          setActiveSnapshot(res.snapshot);
          setRightTab("spatial");
          finalPrompt = `${prompt}\n\n（已生成最新「左：目标效果图｜右：当前实机」并排对照图：${res.snapshot.image_path}）`;
        }
      } catch (e: any) {
        showToast(`生成并排对照图失败，直接进入对照精修：${e?.message || String(e)}`);
      }
    }
    dispatchTurn(finalPrompt);
  };

  // Silent GitCode auto-update check after startup (throttled to 6h)
  const autoCheckedRef = useRef(false);
  useEffect(() => {
    if (!config || autoCheckedRef.current) return;
    const upd = config.updater || {};
    if (upd.autoCheck === false) return;
    const lastTs = Number(upd.lastCheckedAt || 0);
    const timer = window.setTimeout(async () => {
      autoCheckedRef.current = true;
      const nowSec = Math.floor(Date.now() / 1000);
      try {
        const st = await api.getUpdaterStatus();
        setUpdaterState(st);
        if (!st.resolvedRepoUrl) return;
        if (nowSec - lastTs >= 6 * 3600 || !st.checkResult) {
          const fresh = await api.checkUpdates();
          setUpdaterState(fresh);
          if (fresh.checkResult?.hasUpdate) {
            showToast(`发现造梦工坊新版本 v${fresh.checkResult.latestVersion}，点右上角更新`);
          }
        }
      } catch {}
    }, 3500);
    return () => window.clearTimeout(timer);
  }, [config]);

  const handleSaveUpdater = async (patch: Partial<UpdaterConfig>) => {
    const updated = await api.patchConfig({ updater: patch });
    setConfig(updated);
  };

  const handleSaveNetwork = async (patch: Partial<NetworkConfig>) => {
    const updated = await api.patchConfig({ network: patch });
    setConfig(updated);
    refreshProxyStatus();
  };

  const handleDropCanvasItem = async (item: DreamcraftDragItem) => {
    if (!item) return;
    if (item.kind === "snapshot" && item.snapshotId) {
      try {
        const res = await api.pickSnapshot(item.snapshotId, { u: 0.5, v: 0.5, box: [0.02, 0.02, 0.98, 0.98], radius: 14 });
        if (res.pick) {
          handleAttachPick({ pick: res.pick, focusedPartPaths: [] });
          showToast(`已将实机快照「${item.name}」拖入对话`);
          return;
        }
      } catch {}
    }
    if (item.path) {
      handleAddMentionFile(item.path);
      showToast(`已拖入对话：@${item.name}`);
    }
  };

  const openSettingsTab = (tab: "models" | "knowledge" | "general" | "workspaces" | "shortcuts" = "models") => {
    setSettingsInitTab(tab);
    setShowSettings(true);
  };

  const handleSaveEngine = async (patch: Partial<EngineConfig>) => {
    const updated = await api.patchConfig({ engine: patch });
    setConfig(updated);
    const ds = updated.engine?.workflow?.defaultSpeed;
    if (ds === "auto" || ds === "fast" || ds === "continuous") {
      setWorkflowSpeed(ds);
    }
    refreshCatalog(false);
  };

  const refreshWorkspaceAfterRestore = () => {
    const pid = activeProjectIdRef.current;
    if (!pid) return;
    setWorkflowRefreshTick((n) => n + 1);
    api.getDiff(pid).then((d) => {
      setDiffCount(d.files?.length || 0);
      setDiffBranch(d.branch || "");
    }).catch(() => {});
    api.getBuilds(pid).then(setBuilds).catch(() => {});
    refreshGenex(pid);
    refreshModels(pid);
  };

  const handlePatchBoard = async (patch: Record<string, any>) => {
    if (!activeProjectId) return;
    const res = await api.patchGenexBoard({ project_id: activeProjectId, ...patch });
    if (res.ok && res.board) {
      setGenexState((prev) => (prev ? { ...prev, board: res.board } : prev));
    }
  };

  const handleToggleBuildStep = async (stepId: string, curStatus: string) => {
    if (!activeProjectId || !stepId) return;
    const next = curStatus === "done" ? "in_progress" : "done";
    try {
      const res = await api.updateGenexBuildStep(activeProjectId, stepId, next);
      if (res.ok && res.builds) {
        setGenexState((prev) => (prev ? { ...prev, builds: res.builds } : prev));
        setBuilds((prev) => ({ ...prev, steps: res.builds.steps, summary: res.builds.summary }));
      }
    } catch {}
  };

  const handleUploadImage = async (dataUrl: string, title = "粘贴参考图") => {
    if (!activeProjectId) return;
    try {
      const res = await api.uploadPastedImage(activeProjectId, dataUrl, title);
      setSnapshots((prev) => [res.snapshot, ...prev]);
      setActiveSnapshot(res.snapshot);
      handleAttachPick({ pick: res.pick, focusedPartPaths: [] });
      showToast(`已附加图片：${title}`);
    } catch (e: any) {
      showToast(`图片附加失败：${e?.message || String(e)}`);
    }
  };

  const projectOptions = (config?.projects || []).map((p) => ({
    value: p.id,
    label: p.name,
    sub: p.root,
    icon: <FolderGit2 size={13} color="var(--accent)" />,
  }));

  const pyApi = () => (window as any).pywebview?.api;

  const handleTopbarMouseDown = (e: React.MouseEvent<HTMLElement>) => {
    if (!isFramelessWin || e.button !== 0 || e.detail >= 2) return;
    if ((e.target as HTMLElement).closest("button, input, select, .popover-wrap, .status-pill")) return;
    if (winMaximized) setWinMaximized(false);
    pyApi()?.start_drag?.();
  };

  const handleTopbarDoubleClick = (e: React.MouseEvent<HTMLElement>) => {
    if (!isFramelessWin) return;
    if ((e.target as HTMLElement).closest("button, input, select, .popover-wrap, .status-pill")) return;
    pyApi()?.toggle_maximize?.().then((v: boolean) => setWinMaximized(Boolean(v))).catch(() => {});
  };

  return (
    <div className="app-shell">
      {/* Minimal Quiet Integrated Title Bar */}
      <header
        className="topbar minimal"
        style={!isFramelessWin ? { paddingRight: 10 } : undefined}
        onMouseDown={handleTopbarMouseDown}
        onDoubleClick={handleTopbarDoubleClick}
      >
        <div className="topbar-left">
          <button
            className="btn btn-ghost btn-icon sm"
            onClick={() => setSidebarOpen((s) => !s)}
            title="收起 / 展开会话侧栏 (Ctrl+B)"
          >
            {sidebarOpen ? <PanelLeftClose size={15} /> : <PanelLeftOpen size={15} />}
          </button>

          <div className="brand-pill" title="造梦工坊 · Dreamcraft Studio">
            <img
              src="/icon.png"
              alt="造梦工坊"
              style={{ width: 18, height: 18, borderRadius: 5, display: "block", flexShrink: 0 }}
            />
            <span>造梦工坊</span>
          </div>

          <span className="slash-sep">/</span>

          {config && projectOptions.length > 0 && (
            <PopoverMenu
              value={config.activeProjectId}
              options={projectOptions}
              onChange={async (pid) => {
                const updated = await api.patchConfig({ activeProjectId: pid });
                setConfig(updated);
                showToast(`已切换工作区：${pid}`);
              }}
              direction="down"
              title="切换当前项目工作区"
            />
          )}
        </div>

        <div className="topbar-spacer" />

        <div className="topbar-right">
          <button
            className="btn btn-ghost btn-icon sm"
            onClick={() => setCmdOpen(true)}
            title="命令面板 · 搜索代码/模型/操作 (Ctrl+K)"
          >
            <Search size={14} />
          </button>

          <button
            className={`btn btn-ghost btn-icon sm ${drawerTab ? "active-subtle" : ""}`}
            style={{ position: "relative" }}
            onClick={() => setDrawerTab((cur) => (cur ? null : diffCount > 0 ? "diff" : "files"))}
            title="打开工作区抽屉（代码 Diff / 代码文件 / 构建进度）"
          >
            <FolderOpen size={14} />
            {diffCount > 0 && <span className="tiny-dot" />}
          </button>

          <button
            className="btn btn-ghost btn-icon sm"
            onClick={() => setMaximizeWorkbench((m) => !m)}
            title={maximizeWorkbench ? "恢复分栏视图 (Ctrl+\\)" : "最大化右侧空间画布 (Ctrl+\\)"}
          >
            {maximizeWorkbench ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
          </button>

          {updaterState?.checkResult?.hasUpdate && (
            <button
              className="update-topbar-pill"
              onClick={() => openSettingsTab("general")}
              title={`发现新版本 v${updaterState.checkResult.latestVersion}，点击查看更新`}
            >
              <span className="update-dot" />
              <span>新版本 v{updaterState.checkResult.latestVersion}</span>
            </button>
          )}

          <button className="btn btn-ghost btn-icon sm" onClick={() => openSettingsTab("models")} title="设置与主题">
            <Settings size={14} />
          </button>

          {isFramelessWin && (
            <div className="win-controls">
              <button
                className="win-btn"
                title="最小化"
                onClick={() => pyApi()?.minimize?.()}
              >
                <Minus size={14} />
              </button>
              <button
                className="win-btn"
                title={winMaximized ? "还原窗口" : "最大化窗口"}
                onClick={() =>
                  pyApi()?.toggle_maximize?.().then((v: boolean) => setWinMaximized(Boolean(v))).catch(() => {})
                }
              >
                {winMaximized ? <Copy size={12} /> : <Square size={12} />}
              </button>
              <button
                className="win-btn close"
                title="关闭"
                onClick={() => pyApi()?.close?.()}
              >
                <X size={15} />
              </button>
            </div>
          )}
        </div>
      </header>

      {/* 3-Column IDE Workspace */}
      <div className={`ide-body ${draggingSplit ? "is-splitting" : ""}`} ref={splitBodyRef}>
        <div className={`sidebar-shell ${sidebarOpen ? "open" : "closed"}`}>
          <Sidebar
            sessions={sessions}
            activeSession={activeSession}
            snapshotCount={snapshots.length}
            modelCount={models.length}
            onSelect={setActiveSession}
            onCreate={handleCreateSession}
            onRename={async (id, title) => {
              const updated = await api.updateSession(id, { title });
              setSessions((prev) => prev.map((s) => (s.id === id ? updated : s)));
              if (activeSession?.id === id) setActiveSession(updated);
            }}
            onDelete={async (id) => {
              await api.deleteSession(id);
              const rest = sessions.filter((s) => s.id !== id);
              setSessions(rest);
              if (activeSession?.id === id) setActiveSession(rest[0] || null);
            }}
            onOpenSettings={() => setShowSettings(true)}
          />
        </div>

        {!maximizeWorkbench && (
          <>
            {leftViewMode === "gemini_web" ? (
              <GeminiWebPane
                widthPercent={chatWidthPct}
                projectId={activeProjectId}
                activeSession={activeSession}
                mcpStatus={mcpGatewayStatus}
                overlayOpen={
                  showSettings ||
                  cmdOpen ||
                  showMapWizard ||
                  showMcpPopover ||
                  showProxyPopover ||
                  showFleetPopover ||
                  showUsagePopover ||
                  sidebarOpen
                }
                lastStagedText={lastGeminiStagedText}
                onSwitchToUnified={handleSwitchToUnified}
                onSyncTextToGemini={() =>
                  handleSendToGeminiWeb({
                    note: "请接续当前项目进度并核对下一步任务",
                    copyMode: "text",
                  })
                }
                onCopyLastText={() => {
                  if (!lastGeminiStagedText) return;
                  (navigator.clipboard?.writeText(lastGeminiStagedText) || Promise.resolve())
                    .catch(() => {})
                    .finally(() => {
                      api.focusGeminiEmbed().catch(() => {});
                    });
                  showToast("已复制刚才的 3D 坐标与改动提示词并聚焦左侧 Gemini，按 Ctrl+V 粘贴");
                }}
                onOpenMcpPopover={() => {
                  setShowMcpPopover(true);
                  setShowProxyPopover(false);
                  setShowFleetPopover(false);
                  setShowUsagePopover(false);
                }}
                onToast={showToast}
              />
            ) : (
            <ChatPane
              projectId={activeProjectId}
              widthPercent={chatWidthPct}
              activeSession={activeSession}
              messages={messages}
              modelCatalog={modelCatalog}
              loadingCatalog={loadingCatalog}
              provider={config?.engine.provider || "cli_agy"}
              model={config?.engine.model || ""}
              effort={(config?.engine.effort as EffortLevel) || "high"}
              mode={agentMode}
              speed={workflowSpeed}
              workflowDomain={workflowDomain}
              lastDetectedDomain={lastDetectedDomain}
              attachedPicks={attachedPicks}
              mentionedFiles={mentionedFiles}
              sending={sending}
              liveStatus={liveStatus}
              liveText={liveText}
              liveThinking={liveThinking}
              liveTools={liveTools}
              liveStages={liveStages}
              liveRoute={liveRoute}
              liveGate={liveGate}
              liveCritic={liveCritic}
              liveSteers={liveSteers}
              queuedPrompts={queuedPrompts}
              onQueuePrompt={(q) => setQueuedPrompts((prev) => [...prev, q])}
              onSteerLive={handleSteerLive}
              onRemoveQueued={(idx) => setQueuedPrompts((prev) => prev.filter((_, i) => i !== idx))}
              onSelectModel={(p, m) => {
                handleSaveEngine({ provider: p, model: m });
                showToast(`已切换模型：${m}`);
              }}
              onRefreshCatalog={() => {
                refreshCatalog(true);
                showToast("正在刷新本机与外部模型目录…");
              }}
              onManageProviders={() => setShowSettings(true)}
              onChangeEffort={(eff) => {
                handleSaveEngine({ effort: eff });
                showToast(`推理强度已调整为：${eff.toUpperCase()}`);
              }}
              onChangeMode={(m) => {
                setAgentMode(m);
                showToast(`模式已切换：${m.toUpperCase()}`);
              }}
              onChangeSpeed={(sp) => {
                setWorkflowSpeed(sp);
                showToast(
                  sp === "auto"
                    ? "已切为「自动」模式：小改动走快速省额度，大任务自动切持续"
                    : sp === "continuous"
                    ? "已切为「持续」模式：分阶段推进 + 自动存档点 + 独立冷眼评审"
                    : "已切为「快速」模式：单轮极速 + 代码硬验收门禁"
                );
              }}
              onChangeWorkflowDomain={(dom) => {
                setWorkflowDomain(dom);
                const labels: Record<WorkflowDomainId, string> = {
                  auto: "🧭 自动工种（按指令自动分流专属工作流）",
                  character_outfit: "🎭 角色与服饰精雕流（分部件母版锁定）",
                  scene_prop_foliage: "🏛️ 场景部件与植被建模流",
                  map_level: "🗺️ 地图与关卡构建流",
                  gameplay_system: "⚙️ 核心玩法与系统流",
                  ui_hud: "📱 UI 与多屏交互流",
                  animation_vfx: "🎞️ 骨骼动作与特效流",
                  debug_qa_opt: "🩺 排查修复与专项质检流",
                  design_orchestration: "📐 方案定调与跨领域总控流",
                };
                showToast(`工作流已切为：${labels[dom]}`);
              }}
              onRemovePick={(id) => setAttachedPicks((prev) => prev.filter((p) => p.pick.id !== id))}
              onAddMentionFile={handleAddMentionFile}
              onRemoveMentionFile={(fp) => setMentionedFiles((prev) => prev.filter((x) => x !== fp))}
              onDropCanvasItem={handleDropCanvasItem}
              onUploadImage={handleUploadImage}
              onOpenSnapshot={(snap) => {
                setActiveSnapshot(snap);
                navigateWorkbench("spatial");
              }}
              onOpenMapWizard={() => setShowMapWizard(true)}
              onQuickAction={(action, prompt) => {
                if (action === "capture") {
                  navigateWorkbench("spatial");
                  setCaptureTrigger((n) => n + 1);
                } else if (action === "decompose") {
                  navigateWorkbench("spatial");
                  setDecomposeTrigger((n) => n + 1);
                } else if (action === "models") {
                  setActive3dModelPath(models[0]?.path || null);
                  navigateWorkbench("assets");
                } else if (action === "files") {
                  setDrawerTab("files");
                } else if (action === "diff") {
                  setDrawerTab("diff");
                } else if (action === "workers") {
                  setShowFleetPopover(true);
                } else if (action === "playtest") {
                  navigateWorkbench("spatial");
                  api.verifyGameplay({ project_id: activeProjectId, test_goal: "斜杠指令实机玩法验收", capture_motion: true, stop_after: true })
                    .then((res) => {
                      setSnapshots((prev) => [res.anim, res.sheet, ...prev.filter((s) => s.id !== res.anim.id && s.id !== res.sheet.id)]);
                      setActiveSnapshot(res.anim);
                      showToast(res.passed ? "Playtest 检验通过（0 报错）" : `检测到 ${res.errors.length} 处报错`);
                    })
                    .catch((e) => showToast(`Playtest 检验失败：${e?.message || String(e)}`));
                } else if (action === "toggle_auto") {
                  const next: WorkflowSpeed = workflowSpeed === "auto" ? "fast" : workflowSpeed === "fast" ? "continuous" : "auto";
                  setWorkflowSpeed(next);
                  showToast(
                    next === "auto"
                      ? "已切为「自动」智能分流模式"
                      : next === "continuous"
                      ? "已切为「持续」多阶段运作模式"
                      : "已切为「快速」极速模式"
                  );
                } else if (action === "compact") {
                  if (activeSession) {
                    api.compactSession(activeSession.id)
                      .then(() => {
                        setWorkflowRefreshTick((n) => n + 1);
                        showToast("已压缩本会话早期记忆，保留坐标与已完成资产");
                      })
                      .catch((e) => showToast(`压缩失败：${e?.message || String(e)}`));
                  }
                } else if (action === "checkpoint") {
                  api.createCheckpoint({
                    project_id: activeProjectId,
                    session_id: activeSession?.id || "",
                    label: `手动存档点 · ${new Date().toLocaleTimeString()}`,
                    save_studio: true,
                  })
                    .then((res) => {
                      setWorkflowRefreshTick((n) => n + 1);
                      showToast(`已创建安全存档点 ${res.checkpoint.id}`);
                    })
                    .catch((e) => showToast(`创建存档点失败：${e?.message || String(e)}`));
                } else if (action === "journal") {
                  setDrawerTab("workflow");
                } else if (action === "builds") {
                  if (prompt && prompt.trim()) {
                    const g = prompt.trim();
                    if (/^(resume|继续|续建)$/i.test(g)) {
                      dispatchTurn("【断点续建】从构建清单中当前未完成项起持续推进并完成实机验收", [], mentionedFiles, { action: "resume" });
                    } else {
                      dispatchTurn(`【功能构建】${g}`, [], mentionedFiles, { action: "plan_and_run", goal: g });
                    }
                  } else {
                    setDrawerTab("builds");
                  }
                } else if (action === "new") {
                  handleCreateSession();
                } else if (action === "status") {
                  refreshStudio();
                  showToast("正在重新探测 Roblox Studio…");
                } else if (action === "prompt" && prompt) {
                  dispatchTurn(prompt);
                }
              }}
              onSend={(text) => dispatchTurn(text)}
              onRetryMessage={handleRetryMessage}
              onRestoreToComposer={handleRestoreToComposer}
              onInspectPick={(pick, focused) => {
                restorePickInViewport(pick, focused || [], true).catch(() => {});
              }}
              onStop={handleStopTurn}
              onUndoCheckpoint={async (cpId) => {
                try {
                  const res = await api.restoreCheckpoint(cpId, { project_id: activeProjectId, restore_place: false });
                  refreshWorkspaceAfterRestore();
                  showToast(res.notes?.[0] || "已一键撤回本轮修改");
                } catch (e: any) {
                  showToast(`撤回失败：${e?.message || String(e)}`);
                }
              }}
              onSwitchToGeminiWeb={handleSwitchToGeminiWeb}
              onToast={showToast}
            />
            )}

            <div
              className={`split-handle ${draggingSplit ? "dragging" : ""}`}
              onMouseDown={() => setDraggingSplit(true)}
              title="左右拖拽调整分栏宽度"
            />
          </>
        )}

        {/* Column 3: Ultra-Minimal Right Workbench — ONLY 2 Main Tabs (实机 | 画布) + Slide-Over Drawer for Code/Diff/Builds */}
        <main className="workbench-pane" style={{ position: "relative" }}>
          <div className="workbench-tabs minimal">
            <div className="tab-strip">
              <button
                ref={tabSpatialRef}
                className={`wb-tab ${!drawerTab && rightTab === "spatial" ? "active" : ""}`}
                onClick={() => navigateWorkbench("spatial")}
              >
                <Crosshair size={13} /> 实机
              </button>
              <button
                ref={tabCanvasRef}
                className={`wb-tab ${!drawerTab && rightTab === "canvas" ? "active" : ""}`}
                onClick={() => {
                  setDrawerTab(null);
                  setRightTab("canvas");
                }}
              >
                <Palette size={13} /> 画布
              </button>
              <span
                className="wb-tab-indicator"
                style={{
                  transform: `translateX(${tabIndicator.left}px)`,
                  width: tabIndicator.width,
                  opacity: tabIndicator.visible ? 1 : 0,
                }}
              />
            </div>

            {drawerTab && (
              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <div className="seg-pill">
                  <button className={drawerTab === "diff" ? "active" : ""} onClick={() => setDrawerTab("diff")}>
                    Diff{diffCount > 0 ? ` (${diffCount})` : ""}
                  </button>
                  <button className={drawerTab === "files" ? "active" : ""} onClick={() => setDrawerTab("files")}>
                    文件
                  </button>
                  <button className={drawerTab === "builds" ? "active" : ""} onClick={() => setDrawerTab("builds")}>
                    构建{builds.steps.length > 0 ? ` ${builds.steps.filter((s) => s.status === "done").length}/${builds.steps.length}` : ""}
                  </button>
                  <button className={drawerTab === "workflow" ? "active" : ""} onClick={() => setDrawerTab("workflow")}>
                    运行
                  </button>
                </div>
                <button className="btn btn-ghost btn-icon sm" onClick={() => setDrawerTab(null)} title="关闭抽屉回到主视图">
                  <X size={13} />
                </button>
              </div>
            )}
          </div>

          {/* Keep SpatialViewport mounted across drawer switches so Playtest/QA/Capture ops & zoom/picks are never aborted! */}
          <div style={{ display: !drawerTab && rightTab === "spatial" ? "contents" : "none" }}>
            <SpatialViewport
              projectId={activeProjectId}
              snapshots={snapshots}
              activeSnapshot={activeSnapshot}
              mapDirector={mapDirector}
              liveEvolution={liveEvolution}
              externalRestorePick={externalRestorePick}
              onExternalRestoreHandled={() => setExternalRestorePick(null)}
              captureTrigger={captureTrigger}
              decomposeTrigger={decomposeTrigger}
              onCaptureHandled={() => setCaptureTrigger(0)}
              onDecomposeHandled={() => setDecomposeTrigger(0)}
              destroyFx={destroyFx}
              destroyedBySnapshot={destroyedBySnapshot}
              onSelectSnapshot={(snap) => {
                if (pendingSnapTimerRef.current !== null) {
                  window.clearTimeout(pendingSnapTimerRef.current);
                  pendingSnapTimerRef.current = null;
                }
                setDestroyFx(null);
                setActiveSnapshot(snap);
              }}
              onSnapshotCreated={(snap) => {
                setSnapshots((prev) => [snap, ...prev.filter((s) => s.id !== snap.id)]);
                setActiveSnapshot(snap);
              }}
              onSnapshotsAdded={(added, focusSnap) => {
                const ids = new Set(added.map((a) => a.id));
                setSnapshots((prev) => [...added, ...prev.filter((s) => !ids.has(s.id))]);
                setActiveSnapshot(focusSnap);
              }}
              onSnapshotUpdated={(snap) => {
                setSnapshots((prev) => prev.map((s) => (s.id === snap.id ? snap : s)));
                setActiveSnapshot((cur) => (cur?.id === snap.id ? snap : cur));
              }}
              onDeleteSnapshot={async (snap) => {
                try {
                  await api.deleteSnapshot(snap.id);
                  setSnapshots((prev) => {
                    const idx = prev.findIndex((item) => item.id === snap.id);
                    const next = prev.filter((item) => item.id !== snap.id);
                    setActiveSnapshot((cur) => {
                      if (cur?.id !== snap.id) return cur;
                      if (next.length === 0) return null;
                      return next[Math.min(Math.max(0, idx), next.length - 1)] || next[0];
                    });
                    return next;
                  });
                  setAttachedPicks((prev) => prev.filter((d) => d.pick.snapshot_id !== snap.id));
                  showToast(`已删除「${snap.title}」`);
                } catch (e: any) {
                  showToast(`删除失败：${e?.message || String(e)}`);
                }
              }}
              onAttachPick={handleAttachPick}
              onQuickSendPick={(draft, prompt) => dispatchTurn(prompt, [draft], mentionedFiles)}
              onSendToGeminiWeb={handleSendToGeminiWeb}
              onSendPrompt={(prompt) => dispatchTurn(prompt)}
              onLockCamera={handleLockCamera}
              onOpenMapWizard={() => setShowMapWizard(true)}
              onToast={showToast}
              studioConnected={studioStatus.connected}
            />
          </div>

          <div key={drawerTab ? `drawer:${drawerTab}` : `tab:${rightTab}:${active3dModelPath ? "3d" : canvasKind}`} className="workbench-view-enter" style={{ display: !drawerTab && rightTab === "spatial" ? "none" : "contents" }}>

          {!drawerTab && rightTab === "canvas" && (
            active3dModelPath ? (
              <ModelViewer3D
                projectId={activeProjectId}
                models={models}
                externalModelPath={active3dModelPath}
                modelReloadTick={modelReloadTick}
                liveEvolution={liveEvolution}
                onBackToLibrary={() => setActive3dModelPath(null)}
                onAttachPick={handleAttachPick}
                onQuickSendPick={(draft, prompt) => dispatchTurn(prompt, [draft], mentionedFiles)}
                onSendPrompt={(prompt) => dispatchTurn(prompt)}
                onSnapshotCreated={(snap) => {
                  setSnapshots((prev) => [snap, ...prev.filter((s) => s.id !== snap.id)]);
                }}
                onToast={showToast}
              />
            ) : canvasKind === "tuner" ? (
              <QuickPeekTunerFloat
                projectId={activeProjectId}
                studioConnected={studioStatus.connected}
                snapshots={snapshots}
                activeSnapshot={activeSnapshot}
                focusedObjectPath={(() => {
                  const last = attachedPicks[attachedPicks.length - 1];
                  const anc: any = last?.pick?.anchor;
                  return anc?.primary?.ownerModel?.fullName || anc?.primary?.hitInstance?.fullName || "";
                })()}
                liveEvolution={liveEvolution}
                onSwitchCanvasKind={(next) => setCanvasKind(next)}
                onSnapshotCreated={(snap) => {
                  setSnapshots((prev) => [snap, ...prev.filter((s) => s.id !== snap.id)]);
                  setActiveSnapshot(snap);
                }}
                onSnapshotsAdded={(added, focusSnap) => {
                  const ids = new Set(added.map((a) => a.id));
                  setSnapshots((prev) => [...added, ...prev.filter((s) => !ids.has(s.id))]);
                  setActiveSnapshot(focusSnap);
                }}
                onSendPrompt={(prompt) => dispatchTurn(prompt)}
                onToast={showToast}
              />
            ) : genexState ? (
              <BoardCanvasPane
                kind={canvasKind}
                projectId={activeProjectId}
                items={canvasKind === "design" ? genexState.designItems : genexState.assetItems}
                board={genexState.board}
                onSwitchKind={(next) => setCanvasKind(next)}
                onPatchBoard={handlePatchBoard}
                onSendBoardFeedback={(prompt) => dispatchTurn(prompt)}
                onRefresh={() => refreshGenex(activeProjectId)}
                onOpenModelPath={(p) => {
                  setActive3dModelPath(p);
                  setCanvasKind("asset");
                }}
                onOpenFilePath={(p) => {
                  setExternalFilePath(p);
                  setDrawerTab("files");
                }}
                onImportImageToSpatial={handleImportProofToSpatial}
                onSetReferenceImage={handleSetReference}
                onMentionFile={handleAddMentionFile}
                onToast={showToast}
              />
            ) : (
              <div style={{ flex: 1, padding: 20, display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(230px, 1fr))", gap: 16, alignContent: "start" }}>
                {[0, 1, 2, 3, 4, 5].map((n) => (
                  <div key={n} className="shimmer-box" style={{ height: 220, borderRadius: 10 }} />
                ))}
              </div>
            )
          )}

          {drawerTab === "diff" && (
            <DiffReviewPane
              projectId={activeProjectId}
              onSendBatchPrompt={(prompt) => dispatchTurn(prompt)}
              onMentionFile={handleAddMentionFile}
              onCountChange={setDiffCount}
              onToast={showToast}
            />
          )}

          {drawerTab === "files" && (
            <FileExplorerPane
              projectId={activeProjectId}
              initialFilePath={externalFilePath}
              onMentionFile={handleAddMentionFile}
              onImportImage={handleImportProofToSpatial}
              onOpenModelPath={(p) => {
                setActive3dModelPath(p);
                setCanvasKind("asset");
                setDrawerTab(null);
                setRightTab("canvas");
              }}
              onToast={showToast}
            />
          )}

          {drawerTab === "builds" && (
            <BuildsDrawer
              projectId={activeProjectId}
              sending={sending}
              builds={builds}
              onRefresh={() => api.getBuilds(activeProjectId).then(setBuilds)}
              onToggleStep={handleToggleBuildStep}
              onStartFeatureBuild={async (goal, planOnly, ctrl) => {
                if (planOnly) {
                  try {
                    const res = await api.planFeatureBuild({ project_id: activeProjectId, goal }, ctrl);
                    setBuilds((prev) => ({
                      ...prev,
                      summary: res.builds?.summary ?? prev.summary,
                      updatedAt: res.builds?.updatedAt ?? prev.updatedAt,
                      steps: res.builds?.steps || prev.steps,
                    }));
                    showToast(`已拆解 ${res.addedSteps.length} 项功能步骤加入构建清单`);
                  } catch (e: any) {
                    if (isAbortError(e)) {
                      showToast("已手动停止功能拆解");
                      return;
                    }
                    showToast(`拆解功能失败：${e?.message || String(e)}`);
                    throw e;
                  }
                  return;
                }
                dispatchTurn(`【功能构建】${goal}`, [], mentionedFiles, { action: "plan_and_run", goal });
              }}
              onResumeBuild={() => {
                dispatchTurn("【断点续建】从构建清单中当前未完成项起持续推进并完成实机验收", [], mentionedFiles, { action: "resume" });
              }}
              onStopBuild={handleStopTurn}
              onRunStep={(st) => {
                dispatchTurn(
                  `【定向功能构建】执行并实机验收构建项「${st.title}」`,
                  [],
                  mentionedFiles,
                  { action: "run_step", stepId: st.id || "" }
                );
              }}
              onDeleteStep={async (stepId) => {
                try {
                  const res = await api.deleteBuildStep(stepId, activeProjectId);
                  setBuilds((prev) => ({ ...prev, steps: res.builds?.steps || prev.steps }));
                  showToast("已从构建清单移除该项");
                } catch (e: any) {
                  showToast(`删除失败：${e?.message || String(e)}`);
                }
              }}
              onImportProof={(relPath, name) => {
                handleImportProofToSpatial(relPath, name);
                setDrawerTab(null);
              }}
            />
          )}

          {drawerTab === "workflow" && activeSession && (
            <WorkflowRunDrawer
              projectId={activeProjectId}
              sessionId={activeSession.id}
              refreshTick={workflowRefreshTick}
              onToast={showToast}
              onRefreshDiff={refreshWorkspaceAfterRestore}
            />
          )}
          </div>
        </main>
      </div>

      {/* Ultra-Minimal 24px Quiet Bottom Status Bar (Advanced tools collapsed until needed) */}
      <footer className="statusbar">
        <div className="sb-left">
          <button
            type="button"
            className={`sb-item ${studioStatus.connected ? "online" : ""}`}
            onClick={() => {
              refreshStudio();
              showToast("正在重新探测本机 Roblox Studio…");
            }}
            title="点击刷新 Roblox Studio 连接状态"
          >
            <span className={`sb-dot ${studioStatus.connected ? "online" : ""}`} />
            <span>{studioStatus.label}</span>
          </button>

          <ProxyNodePopover
            proxyStatus={proxyStatus}
            open={showProxyPopover}
            onToggle={() => {
              setShowProxyPopover((v) => !v);
              setShowMcpPopover(false);
              setShowFleetPopover(false);
              setShowUsagePopover(false);
            }}
            onClose={() => setShowProxyPopover(false)}
            onRefreshStatus={refreshProxyStatus}
            onSaveNetwork={handleSaveNetwork}
            onOpenSettings={() => openSettingsTab("general")}
            onToast={showToast}
          />

          <McpGatewayPopover
            status={mcpGatewayStatus}
            open={showMcpPopover}
            onToggle={() => {
              setShowMcpPopover((v) => !v);
              setShowProxyPopover(false);
              setShowFleetPopover(false);
              setShowUsagePopover(false);
            }}
            onClose={() => setShowMcpPopover(false)}
            onStatusChange={setMcpGatewayStatus}
            onToast={showToast}
          />

          {(builds.steps.length > 0 || showAdvancedStatus) && (
            <button
              type="button"
              className="sb-item"
              onClick={() => setDrawerTab((cur) => (cur === "builds" ? null : "builds"))}
              title="打开功能构建清单（新建拆解 / 断点续建 / 实机验收进度）"
            >
              <ListChecks size={11} />
              <span>
                {builds.steps.length > 0
                  ? `构建 ${builds.steps.filter((s) => s.status === "done").length}/${builds.steps.length}`
                  : "功能构建"}
              </span>
            </button>
          )}

          {diffBranch && (diffCount > 0 || showAdvancedStatus) && (
            <button
              type="button"
              className="sb-item"
              onClick={() => setDrawerTab((cur) => (cur === "diff" ? null : "diff"))}
              title="点击打开代码 Diff 逐行批注审阅"
            >
              <GitBranch size={11} />
              <span className="mono">{diffBranch}</span>
              {diffCount > 0 && <span className="sb-count">· {diffCount} 改动</span>}
            </button>
          )}
        </div>

        <div className="sb-right">
          {(sending || workingCount > 0 || updaterState?.status === "downloading" || updaterState?.status === "applying") && (
            <button
              type="button"
              className="sb-item stop-all"
              onClick={async () => {
                if (sending) handleStopTurn();
                try {
                  await api.cancelAllOps({ stop_workers: true, stop_playtest: studioStatus.connected });
                  refreshWorkers(activeProjectId);
                  api.getUpdaterStatus().then(setUpdaterState).catch(() => {});
                  showToast("已手动停止全部进行中的任务");
                } catch {}
              }}
              title="一键手动停止当前对话、后台并行团队、更新下载及运行中的后端任务"
            >
              <Square size={9} fill="currentColor" />
              <span>停止全部</span>
            </button>
          )}
          {(needsYouCount > 0 || workingCount > 0 || showAdvancedStatus) && (
            <WorkerFleetPopover
              projectId={activeProjectId}
              workers={workers}
              needsYouCount={needsYouCount}
              workingCount={workingCount}
              open={showFleetPopover}
              direction="up"
              onToggle={() => {
                setShowFleetPopover((v) => !v);
                setShowUsagePopover(false);
              }}
              onRefresh={() => refreshWorkers(activeProjectId)}
              onOpenWorkerSession={async (sid) => {
                const res = await api.listSessions(activeProjectId);
                const list = res.sessions || [];
                setSessions(list);
                const found = list.find((s) => s.id === sid);
                if (found) setActiveSession(found);
              }}
              onOpenWorkerSnapshot={async (snapId) => {
                try {
                  const r = await api.getSnapshot(snapId);
                  if (r.snapshot) {
                    setSnapshots((prev) => [r.snapshot, ...prev.filter((s) => s.id !== r.snapshot.id)]);
                    setActiveSnapshot(r.snapshot);
                    navigateWorkbench("spatial");
                  }
                } catch {}
              }}
              onToast={showToast}
            />
          )}

          {showAdvancedStatus && (
            <button
              type="button"
              className="sb-item"
              onClick={() => setDrawerTab((cur) => (cur === "workflow" ? null : "workflow"))}
              title="打开会话运行记忆、安全存档点回滚与门禁验收日志"
            >
              <History size={11} />
              <span>运行 · 存档</span>
            </button>
          )}

          {(showAdvancedStatus || usageSnap?.warningLevel === "critical" || usageSnap?.warningLevel === "warn") && (
            <div className="popover-wrap" ref={usagePopoverRef}>
              <button
                type="button"
                className={`sb-item ${usageSnap?.warningLevel === "warn" ? "warn" : usageSnap?.warningLevel === "critical" ? "critical" : ""}`}
                onClick={() => {
                  setShowUsagePopover((v) => !v);
                  setShowFleetPopover(false);
                }}
                title="查看实时订阅剩余额度与重置倒计时"
              >
                <Gauge size={11} />
                <span className="mono">{usageSnap?.headline || "额度"}</span>
              </button>

              {showUsagePopover && (
                <div className="quota-popover up" onClick={(e) => e.stopPropagation()}>
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                    <span style={{ fontSize: 12, fontWeight: 650 }}>实时订阅额度</span>
                    <div style={{ display: "flex", gap: 4 }}>
                      <button
                        className="btn btn-ghost btn-icon sm"
                        onClick={() => {
                          refreshUsage(true);
                          showToast("正在刷新 Antigravity / CLI 额度…");
                        }}
                        title="强制刷新"
                      >
                        <RefreshCw size={11} />
                      </button>
                      <button className="btn btn-ghost btn-icon sm" onClick={() => setShowUsagePopover(false)}>
                        <X size={12} />
                      </button>
                    </div>
                  </div>

                  {(usageSnap?.antigravity?.rows || []).length > 0 ? (
                    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                      {usageSnap!.antigravity.rows.map((row, idx) => (
                        <div key={idx} className="quota-row">
                          <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11 }}>
                            <span style={{ color: "var(--ink)" }}>{row.group} · {row.window.replace("Limit Remaining", "")}</span>
                            <span className="mono" style={{ color: row.status === "critical" ? "#e11d48" : row.status === "warn" ? "#d97706" : "var(--green)", fontWeight: 650 }}>
                              余 {row.remainingPct}%
                            </span>
                          </div>
                          <div className="quota-bar-bg">
                            <div className={`quota-bar-fill ${row.status}`} style={{ width: `${row.remainingPct}%` }} />
                          </div>
                          {row.resetAt && (
                            <div className="mono" style={{ fontSize: 9.5, color: "var(--ink-3)" }}>
                              重置：{new Date(row.resetAt).toLocaleString()}
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  ) : (
                    <div style={{ fontSize: 11, color: "var(--ink-3)" }}>暂未读到 agy 限额信息</div>
                  )}

                  <div style={{ borderTop: "1px solid var(--border)", paddingTop: 6, display: "flex", flexDirection: "column", gap: 4, fontSize: 11, color: "var(--ink-2)" }}>
                    <div>Codex CLI：{usageSnap?.codex?.installed ? `已就绪 (${usageSnap.codex.defaultModel || "默认"})` : "未安装"}</div>
                    <div>Claude Code：{usageSnap?.claude?.installed ? "已就绪" : "未安装"}</div>
                    <div>CC Switch：{usageSnap?.ccSwitchCount || 0} 条中转通道</div>
                  </div>
                  <button
                    className="btn btn-sm"
                    style={{ justifyContent: "center" }}
                    onClick={() => {
                      setShowUsagePopover(false);
                      setShowSettings(true);
                    }}
                  >
                    管理通道与设置
                  </button>
                </div>
              )}
            </div>
          )}

          <button
            type="button"
            className={`sb-item ${showAdvancedStatus ? "adv-on" : ""}`}
            onClick={() => setShowAdvancedStatus((v) => !v)}
            title="展开/收起底栏高级工程工具（并行团队 / 存档记忆 / 订阅额度 / Diff）"
          >
            <SlidersHorizontal size={10} />
            <span>{showAdvancedStatus ? "收起" : "工具"}</span>
          </button>

          <button
            type="button"
            className="sb-item"
            onClick={() => handleSaveTheme(themePref === "system" ? "light" : themePref === "light" ? "dark" : "system")}
            title="切换外观主题：跟随系统 / 柔和浅色 / 静谧深色"
          >
            {themePref === "system" ? <Monitor size={11} /> : themePref === "light" ? <Sun size={11} /> : <Moon size={11} />}
            <span>{themePref === "system" ? "跟随系统" : themePref === "light" ? "浅色" : "深色"}</span>
          </button>
        </div>
      </footer>

      <CommandPalette
        open={cmdOpen}
        projectId={activeProjectId}
        modelCatalog={modelCatalog}
        models={models}
        snapshots={snapshots}
        onClose={() => setCmdOpen(false)}
        onSelectLlmModel={(p, m) => {
          handleSaveEngine({ provider: p, model: m });
          showToast(`已切换模型：${m}`);
        }}
        onCaptureStudio={() => {
          navigateWorkbench("spatial");
          setCaptureTrigger((n) => n + 1);
        }}
        onCreateSession={handleCreateSession}
        onSwitchTab={navigateWorkbench}
        onToggleSidebar={() => setSidebarOpen((s) => !s)}
        onToggleMaximize={() => setMaximizeWorkbench((m) => !m)}
        onOpenSettings={() => setShowSettings(true)}
        onRefreshStudio={() => {
          refreshStudio();
          showToast("正在重新探测 Roblox Studio…");
        }}
        onSetMode={(m) => {
          setAgentMode(m);
          showToast(`模式已切换：${m.toUpperCase()}`);
        }}
        onOpenFile={(p) => {
          setExternalFilePath(p);
          setDrawerTab("files");
        }}
        onMentionFile={(p) => {
          handleAddMentionFile(p);
          showToast(`已将 @${p.split("/").slice(-1)[0]} 加入对话`);
        }}
        onSelectModel={(m) => {
          setActive3dModelPath(m.path);
          navigateWorkbench("assets");
        }}
        onSelectSnapshot={(s) => {
          setActiveSnapshot(s);
          navigateWorkbench("spatial");
        }}
      />

      {showMapWizard && (
        <MapBuilderWizard
          director={mapDirector}
          hasActiveSnapshot={Boolean(activeSnapshot)}
          onRunStage={handleRunMapStage}
          onLockCamera={() => handleLockCamera(activeSnapshot?.id || "")}
          onPickReferenceFromDesign={() => {
            setShowMapWizard(false);
            navigateWorkbench("design");
            showToast("在设计画布任意效果图卡片上点击「🎯 效果图」即可设为目标参考");
          }}
          onClose={() => setShowMapWizard(false)}
        />
      )}

      {showSettings && config && (
        <SettingsModal
          config={config}
          initialTab={settingsInitTab}
          updaterState={updaterState}
          onUpdaterStateChange={setUpdaterState}
          onSaveEngine={handleSaveEngine}
          onSaveUpdater={handleSaveUpdater}
          onSaveNetwork={handleSaveNetwork}
          onSaveTheme={handleSaveTheme}
          onAddProject={async (root, name) => {
            const updated = await api.addProject(root, name);
            setConfig(updated);
          }}
          onSwitchProject={async (pid) => {
            const updated = await api.patchConfig({ activeProjectId: pid });
            setConfig(updated);
            showToast(`已切换工作区：${pid}`);
          }}
          onClose={() => setShowSettings(false)}
        />
      )}

      {toastMsg && (
        <div className={`toast ${toastExiting ? "exiting" : ""}`}>
          <CheckCircle2 size={14} color="var(--green)" />
          <span>{toastMsg}</span>
        </div>
      )}

      {isFramelessWin && !winMaximized && (
        <>
          {(["n", "s", "w", "e", "nw", "ne", "sw", "se"] as const).map((edge) => (
            <div
              key={edge}
              className={`resize-grip ${edge}`}
              onMouseDown={(e) => {
                if (e.button === 0) pyApi()?.start_resize?.(edge);
              }}
            />
          ))}
        </>
      )}
    </div>
  );
}
