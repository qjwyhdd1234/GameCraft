import { EngineChoiceDialog, type EngineChoice } from "./components/EngineChoiceDialog";
import React, { Suspense, lazy, useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  AlertCircle,
  AlertTriangle,
  Info,
  ChevronDown,
  Copy,
  Crosshair,
  Database,
  FolderGit2,
  Gamepad2,
  Keyboard,
  LogOut,
  Maximize2,
  Minimize2,
  Minus,
  Palette,
  Plus,
  RefreshCw,
  Search,
  Settings,
  Square,
  X,
} from "lucide-react";
import {
  MODEL_RUNTIME_EVENT_TYPES,
  canUndoReceipt,
  chatResult,
  createInitialModelTurnLiveState,
  markCancelStopped,
  normalizeModelEvent,
  reduceModelRuntimeEvent,
  requestTurnCancel,
  type ChatResult,
} from "./runtimeChat";
import {
  buildModelFrameAck,
  computeCanvasVisibility,
  formatUndoConflict,
  validateModelFrame,
  type ActiveBuildState,
} from "./frameContract";
import {
  markFirstModelText,
  markFirstToolResult,
  markFirstVisibleFrame,
  markFrameReceived,
  markHostAck,
  markSendingPainted,
  markSteerApplied,
  markSteerQueued,
  markTurnDone,
  markTurnStart,
} from "./perfTrace";
import { api, CancelableOp, getAuthHeaders, isAbortError, withWsAuthToken } from "./api";
import type { GameCraftDragItem } from "./dragBridge";
const BoardCanvasPane = lazy(() => import("./components/BoardCanvasPane").then((m) => ({ default: m.BoardCanvasPane })));
const BuildsDrawer = lazy(() => import("./components/BuildsDrawer").then((m) => ({ default: m.BuildsDrawer })));
import { ChatPane } from "./components/ChatPane";
const CreatorWorkbenchPane = lazy(() => import("./components/CreatorWorkbenchPane").then((m) => ({ default: m.CreatorWorkbenchPane })));
import { STAGE_TABS, viewActions, type StageAgent, type WorkbenchTab } from "./components/workbenchTypes";
const CockpitAccountPopover = lazy(() => import("./components/CockpitAccountPopover").then((m) => ({ default: m.CockpitAccountPopover })));
const CommandPalette = lazy(() => import("./components/CommandPalette").then((m) => ({ default: m.CommandPalette })));
const DiffReviewPane = lazy(() => import("./components/DiffReviewPane").then((m) => ({ default: m.DiffReviewPane })));
import { DynamicIsland } from "./components/DynamicIsland";
import { ErrorBoundary } from "./components/ErrorBoundary";
import type { JarvisMorphState } from "./components/JarvisMiniMorphOrb";
const FileExplorerPane = lazy(() => import("./components/FileExplorerPane").then((m) => ({ default: m.FileExplorerPane })));
import { GameCraftMark } from "./components/GameCraftMark";
const GeminiWebPane = lazy(() => import("./components/GeminiWebPane").then((m) => ({ default: m.GeminiWebPane })));
const MapBuilderWizard = lazy(() => import("./components/MapBuilderWizard").then((m) => ({ default: m.MapBuilderWizard })));
const McpGatewayPopover = lazy(() => import("./components/McpGatewayPopover").then((m) => ({ default: m.McpGatewayPopover })));
const ModelViewer3D = lazy(() => import("./components/ModelViewer3D").then((m) => ({ default: m.ModelViewer3D })));
import { PanelToggleIcon } from "./components/PanelToggleIcon";
import { PopoverMenu } from "./components/PopoverMenu";
const ProxyNodePopover = lazy(() => import("./components/ProxyNodePopover").then((m) => ({ default: m.ProxyNodePopover })));
const QuickPeekTunerFloat = lazy(() => import("./components/QuickPeekTunerFloat").then((m) => ({ default: m.QuickPeekTunerFloat })));
const SettingsModal = lazy(() => import("./components/SettingsModal").then((m) => ({ default: m.SettingsModal })));
import { Sidebar } from "./components/Sidebar";
const SpatialViewport = lazy(() => import("./components/SpatialViewport").then((m) => ({ default: m.SpatialViewport })));
import { WebGamePreviewPane } from "./components/WebGamePreviewPane";
import { VoiceProposalDeck } from "./components/VoiceProposalDeck";
const WorkerFleetPopover = lazy(() => import("./components/WorkerFleetPopover").then((m) => ({ default: m.WorkerFleetPopover })));
const WorkflowRunDrawer = lazy(() => import("./components/WorkflowRunDrawer").then((m) => ({ default: m.WorkflowRunDrawer })));
const ProjectMemoryPanel = lazy(() => import("./components/ProjectMemoryPanel").then((m) => ({ default: m.ProjectMemoryPanel })));
import { useNativeVoice } from "./hooks/useNativeVoice";
import { useControlPlane } from "./hooks/useControlPlane";
import { EvolutionProposalCard, type EvolutionProposalItem } from "./components/EvolutionProposalCard";
import { StartupSplash } from "./components/StartupSplash";
import { resolveModelEffortSpec } from "./components/VendorIcon";
const EvolutionConsole = lazy(() => import("./components/EvolutionConsole").then((m) => ({ default: m.EvolutionConsole })));
const VoiceOnboarding = lazy(() => import("./components/VoiceOnboarding").then((m) => ({ default: m.VoiceOnboarding })));
import type {
  AgentMode,
  AppConfig,
  AttachedPickDraft,
  ChatMessage,
  CockpitAccountsResponse,
  DestroyFxEvent,
  DestroyFxItem,
  EffortLevel,
  EngineConfig,
  GenexState,
  HostLifecycleSummary,
  WebPreviewState,
  IntentResolution,
  OperationReceipt,
  LiveToolItem,
  MapDirectorState,
  McpGatewayStatus,
  ModelCatalogGroup,
  ModelInfo,
  ModelTurnLiveState,
  NetworkConfig,
  NetworkProxyStatus,
  ProjectMemoryScopeMode,
  ProjectViewportKind,
  Session,
  SessionMemory,
  Snapshot,
  SpatialPick,
  DraftOpenResult,
  TurnDeliverable,
  UpdaterConfig,
  UpdaterState,
  VoiceAgentStatus,
  VoiceLiveStatus,
  VoiceLiveSuggestion,
  VoiceProposal,
  VoiceSafetyPolicy,
  UsageSnapshot,
  VisualEvolutionRecord,
  WorkflowDomainId,
  WorkflowSpeed,
  WorkflowStage,
  WorkerTask,
} from "./types";

type RightTab = "spatial" | "canvas";
type DrawerTab = "diff" | "files" | "builds" | "workflow" | "memory" | null;
const settingsTabs = ["models", "voice", "knowledge", "viewport", "toolchain", "workflow", "workspaces", "system", "shortcuts", "general"] as const;
type SettingsTab = typeof settingsTabs[number];
type ThemePref = "system" | "light" | "dark";

export function deriveHostLifecycleSummary(input: {
  projectId: string;
  webState?: WebPreviewState | null;
  latestReceipt?: OperationReceipt | null;
  exportedRevision?: string | null;
  inFlightAction?: "build" | "export" | "preview" | null;
  externalStale?: boolean;
}): HostLifecycleSummary {
  const { projectId, webState, latestReceipt, exportedRevision, inFlightAction, externalStale } = input;
  const sourceRev = webState?.currentSourceRevision || webState?.latestSourceRevision || undefined;
  const builtRev = webState?.latestSourceRevision || (webState?.artifactId ? webState?.sourceRevision : undefined) || undefined;
  const previewRev = webState?.running ? (webState?.sourceRevision || undefined) : undefined;
  const hasExport = Boolean(webState?.lastExportZipPath || (webState?.recentExports && webState.recentExports.length > 0));
  const resolvedExportRev = exportedRevision || (hasExport ? (webState?.sourceRevision || undefined) : undefined);

  const previewBehindByEdit = Boolean(
    webState?.stale === true ||
      (previewRev && sourceRev && previewRev !== sourceRev) ||
      (builtRev && sourceRev && builtRev !== sourceRev && Boolean(webState?.running))
  );
  const exportIsHistorical = Boolean(
    hasExport && resolvedExportRev && sourceRev && resolvedExportRev !== sourceRev
  );
  const isPartialCancelled = Boolean(
    latestReceipt && (latestReceipt.status === "cancelled" || latestReceipt.status === "partial")
  );
  const verifiedTargets = Array.isArray(latestReceipt?.verifiedTargets)
    ? latestReceipt!.verifiedTargets
    : [];
  const isExternalStale = Boolean(externalStale || latestReceipt?.status === "stale");

  let phase: HostLifecycleSummary["phase"] = "preparing";
  if (isExternalStale) phase = "external_stale";
  else if (isPartialCancelled) phase = "partial_cancelled";
  else if (latestReceipt?.allGoalsVerified === true && verifiedTargets.length > 0) phase = "goal_verified";
  else if (hasExport && !exportIsHistorical) phase = "exported";
  else if (webState?.running && !previewBehindByEdit) phase = "preview_ready";
  else if (previewBehindByEdit) phase = "local_modified";
  else if (builtRev) phase = "built";
  else if (sourceRev) phase = "local_modified";

  return {
    phase,
    projectId,
    sourceRevision: sourceRev,
    builtRevision: builtRev,
    previewRevision: previewRev,
    viewedRevision: previewRev,
    exportedRevision: resolvedExportRev,
    artifactId: webState?.artifactId || webState?.latestArtifactId || undefined,
    artifactDigest: webState?.artifactDigest || undefined,
    verifiedTargets,
    pendingTargets: isPartialCancelled && latestReceipt?.remainingCount
      ? [`${latestReceipt.remainingCount} 项待完成`]
      : [],
    previewBehindByEdit,
    exportIsHistorical,
    externalStale: isExternalStale,
    inFlightAction: inFlightAction ?? null,
    lastEvidenceId: latestReceipt?.visualComparison?.afterEvidenceId || undefined,
    lastOperationId: latestReceipt?.operationId || undefined,
    lastExportPath: webState?.lastExportZipPath || webState?.recentExports?.[0] || undefined,
  };
}

export const CHAT_RECONNECT_GRACE_MS = 12000;
export const CHAT_RECONNECT_DELAYS_MS = [400, 800, 1500, 2000, 2500] as const;
export const EXEC_OUTPUT_MAX_CHARS = 2000;

export function acceptStreamSeq(
  lastSeq: number,
  rawSeq: unknown
): { accept: boolean; nextSeq: number } {
  if (typeof rawSeq !== "number" || !Number.isFinite(rawSeq) || rawSeq <= 0) {
    return { accept: true, nextSeq: lastSeq };
  }
  const seq = Math.floor(rawSeq);
  if (seq <= lastSeq) {
    return { accept: false, nextSeq: lastSeq };
  }
  return { accept: true, nextSeq: seq };
}

export function nextReconnectDelayMs(
  attempt: number,
  elapsedMs: number,
  graceMs = CHAT_RECONNECT_GRACE_MS
): number | null {
  if (elapsedMs >= graceMs) return null;
  const remaining = graceMs - elapsedMs;
  const idx = Math.max(0, Math.min(attempt, CHAT_RECONNECT_DELAYS_MS.length - 1));
  return Math.min(CHAT_RECONNECT_DELAYS_MS[idx], remaining);
}

export function appendBoundedExecOutput(
  prev: string,
  chunk: string,
  maxChars = EXEC_OUTPUT_MAX_CHARS
): string {
  const combined = `${prev || ""}${chunk || ""}`;
  if (combined.length <= maxChars) return combined;
  return combined.slice(combined.length - maxChars);
}

export interface ReconnectGraceState {
  active: boolean;
  startedAtMs: number;
  attempt: number;
  lastSeq: number;
}

export function createReconnectGraceState(lastSeq = 0): ReconnectGraceState {
  return { active: false, startedAtMs: 0, attempt: 0, lastSeq };
}

export type ReconnectTransition =
  | { action: "retry"; delayMs: number; state: ReconnectGraceState }
  | { action: "exhausted"; state: ReconnectGraceState };

export function stepReconnectGrace(
  prev: ReconnectGraceState,
  nowMs: number,
  graceMs = CHAT_RECONNECT_GRACE_MS
): ReconnectTransition {
  const startedAtMs = prev.active ? prev.startedAtMs : nowMs;
  const elapsedMs = Math.max(0, nowMs - startedAtMs);
  const delayMs = nextReconnectDelayMs(prev.attempt, elapsedMs, graceMs);
  if (delayMs === null) {
    return {
      action: "exhausted",
      state: { active: false, startedAtMs: 0, attempt: 0, lastSeq: prev.lastSeq },
    };
  }
  return {
    action: "retry",
    delayMs,
    state: {
      active: true,
      startedAtMs,
      attempt: prev.attempt + 1,
      lastSeq: prev.lastSeq,
    },
  };
}

export interface PlatformViewportMeta {
  kind: ProjectViewportKind;
  label: string;
  isWebLike: boolean;
  isMiniGame: boolean;
  isRoblox: boolean;
  supportsLocalWorkbench: boolean;
  supportsLiveStudio: boolean;
  spatialTabLabel: string;
  spatialTabTitle: string;
  defaultCreatorTab: WorkbenchTab;
  devToolsName?: string;
}

export function resolvePlatformViewportMeta(rawKind?: string | null): PlatformViewportMeta {
  const k = String(rawKind || "roblox").trim().toLowerCase();
  if (k === "web") {
    return {
      kind: "web",
      label: "Web 网页游戏",
      isWebLike: true,
      isMiniGame: false,
      isRoblox: false,
      supportsLocalWorkbench: true,
      supportsLiveStudio: false,
      spatialTabLabel: "试玩",
      spatialTabTitle: "Web 游戏隔离试玩与接管",
      defaultCreatorTab: "workbench",
    };
  }
  if (k === "mini_wx") {
    return {
      kind: "mini_wx",
      label: "微信小游戏",
      isWebLike: true,
      isMiniGame: true,
      isRoblox: false,
      supportsLocalWorkbench: true,
      supportsLiveStudio: false,
      spatialTabLabel: "小游戏",
      spatialTabTitle: "微信小游戏适配、开发者工具与本地预览",
      defaultCreatorTab: "workbench",
      devToolsName: "微信开发者工具",
    };
  }
  if (k === "mini_tt") {
    return {
      kind: "mini_tt",
      label: "抖音小游戏",
      isWebLike: true,
      isMiniGame: true,
      isRoblox: false,
      supportsLocalWorkbench: true,
      supportsLiveStudio: false,
      spatialTabLabel: "小游戏",
      spatialTabTitle: "抖音小游戏适配、开发者工具与本地预览",
      defaultCreatorTab: "workbench",
      devToolsName: "抖音开发者工具",
    };
  }
  if (k === "godot") {
    return {
      kind: "godot",
      label: "Godot 4",
      isWebLike: false,
      isMiniGame: false,
      isRoblox: false,
      supportsLocalWorkbench: true,
      supportsLiveStudio: false,
      spatialTabLabel: "Godot",
      spatialTabTitle: "Godot 4 工程状态与本地工作台",
      defaultCreatorTab: "workbench",
    };
  }
  if (k === "roblox") {
    return {
      kind: "roblox",
      label: "Roblox Studio",
      isWebLike: false,
      isMiniGame: false,
      isRoblox: true,
      supportsLocalWorkbench: true,
      supportsLiveStudio: true,
      spatialTabLabel: "实机",
      spatialTabTitle: "Roblox Studio 实机视口与指哪改哪",
      defaultCreatorTab: "entity",
    };
  }
  return {
    kind: "unsupported",
    label: `未支持工程 (${k})`,
    isWebLike: false,
    isMiniGame: false,
    isRoblox: false,
    supportsLocalWorkbench: true,
    supportsLiveStudio: false,
    spatialTabLabel: "工作台",
    spatialTabTitle: "通用本地资产工作台",
    defaultCreatorTab: "workbench",
  };
}

export const MiniGameViewportPanel: React.FC<{
  platform: PlatformViewportMeta;
  projectId: string;
  projectName?: string;
  onOpenWorkbench: () => void;
  onOpenLocalPreview?: () => void;
  onReturnToChat: () => void;
}> = ({ platform, projectId, projectName, onOpenWorkbench, onOpenLocalPreview, onReturnToChat }) => (
  <div
    className="web-preview-pane"
    data-testid="minigame-viewport-panel"
    data-platform={platform.kind}
    style={{ display: "grid", alignContent: "center", justifyItems: "center", padding: 24, gap: 12, textAlign: "center" }}
  >
    <Gamepad2 size={34} />
    <h3 style={{ margin: 0 }}>{projectName || projectId} · {platform.label}</h3>
    <div style={{ display: "flex", gap: 8, flexWrap: "wrap", justifyContent: "center", fontSize: 12 }}>
      <span className="gc-hl-badge" data-testid="mini-static-badge">静态适配：待检查/静态导出</span>
      <span className="gc-hl-badge" data-testid="mini-devtools-badge">
        {platform.devToolsName || "开发者工具"}：待探测（未验证真机）
      </span>
    </div>
    <p style={{ margin: 0, maxWidth: 460, fontSize: 12.5, opacity: 0.8 }}>
      本地建模、材质/三渲二草稿与特效预设可直接在本工程工作台使用。浏览器兼容预览不代表真机或官方模拟器已通过。
    </p>
    <div style={{ display: "flex", gap: 8, flexWrap: "wrap", justifyContent: "center" }}>
      <button type="button" className="btn btn-primary sm" data-testid="mini-open-workbench" onClick={onOpenWorkbench}>
        打开本地建模工作台
      </button>
      {onOpenLocalPreview && (
        <button type="button" className="btn btn-ghost sm" data-testid="mini-open-local-preview" onClick={onOpenLocalPreview}>
          浏览器兼容预览
        </button>
      )}
      <button type="button" className="btn btn-ghost sm" onClick={onReturnToChat}>
        返回对话
      </button>
    </div>
  </div>
);

export const HostLifecycleStrip: React.FC<{
  summary: HostLifecycleSummary;
  onLocateArtifact?: () => void;
  onUndo?: () => void;
  canUndo?: boolean;
}> = ({ summary, onLocateArtifact, onUndo, canUndo }) => {
  const hasWarning = summary.previewBehindByEdit || summary.exportIsHistorical || summary.externalStale || summary.phase === "partial_cancelled";
  const busy = Boolean(summary.inFlightAction);
  if (!hasWarning && !summary.verifiedTargets.length && !(onLocateArtifact && summary.lastExportPath) && !(canUndo && onUndo)) return null;
  return (
    <div
      className={`gc-host-lifecycle-strip ${hasWarning ? "has-warning" : ""}`}
      data-testid="host-lifecycle-strip"
      role="status"
      aria-label="宿主执行与产物状态"
    >
      <div className="gc-host-lifecycle-badges">
        {summary.verifiedTargets.length > 0 && (
          <span className="gc-hl-badge is-ok" data-testid="hl-badge-verified">
            已验证 {summary.verifiedTargets.length} 项
          </span>
        )}
        {summary.previewBehindByEdit && (
          <span className="gc-hl-badge is-warn" data-testid="hl-warn-preview-stale">
            当前预览落后一次修改
          </span>
        )}
        {summary.exportIsHistorical && (
          <span className="gc-hl-badge is-warn" data-testid="hl-warn-export-historical">
            导出的是历史版本
          </span>
        )}
        {summary.externalStale && (
          <span className="gc-hl-badge is-warn" data-testid="hl-warn-external-stale">
            外部手改导致当前状态过期
          </span>
        )}
        {summary.phase === "partial_cancelled" && (
          <span className="gc-hl-badge is-warn" data-testid="hl-warn-partial">
            已部分落地，可继续或撤销
          </span>
        )}
      </div>
      <div className="gc-host-lifecycle-actions">
        {onLocateArtifact && summary.lastExportPath && (
          <button
            type="button"
            className="btn btn-ghost sm"
            data-testid="hl-btn-locate-export"
            disabled={busy}
            onClick={onLocateArtifact}
          >
            打开导出文件夹
          </button>
        )}
        {onUndo && canUndo && (
          <button type="button" className="btn btn-ghost sm" data-testid="hl-btn-undo" disabled={busy} onClick={onUndo}>
            撤销
          </button>
        )}
      </div>
    </div>
  );
};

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
  const pendingEngine = useRef<Promise<EngineConfig | null> | null>(null);
  const engineSaveFailed = useRef(false);
  const uploadScope = useRef({ pending: 0, failed: false });
  const [runtimeProgress, setRuntimeProgress] = useState("");
  const [agentMode, setAgentMode] = useState<AgentMode>("agent");
  const [workflowSpeed, setWorkflowSpeed] = useState<WorkflowSpeed>("auto");
  const [modelCatalog, setModelCatalog] = useState<ModelCatalogGroup[]>([]);
  const [loadingCatalog, setLoadingCatalog] = useState(false);
  const syncedFixedEffortKeyRef = useRef<string>("");

  const resolveRequestEffort = (prov: string, mdl: string, configured?: string): EffortLevel => {
    const fallback = ((configured as EffortLevel) || "high") as EffortLevel;
    const spec = resolveModelEffortSpec(modelCatalog, prov, mdl);
    if (!spec.supportsEffort || spec.options.length === 0) return fallback;
    if (spec.fixedEffort && spec.options.some((o) => o.value === spec.fixedEffort)) return spec.fixedEffort;
    if (spec.options.some((o) => o.value === fallback)) return fallback;
    return spec.defaultEffort || spec.options[0].value;
  };

  const [rightTab, setRightTab] = useState<RightTab>("spatial");
  const rightTabRef = useRef<RightTab>("spatial");
  rightTabRef.current = rightTab;
  const [canvasKind, setCanvasKind] = useState<"design" | "asset" | "tuner">("asset");
  const [drawerTab, setDrawerTab] = useState<DrawerTab>(null);
  const [projectMemoryEnabled, setProjectMemoryEnabled] = useState<boolean>(false);
  const [projectMemoryScopeMode, setProjectMemoryScopeMode] = useState<ProjectMemoryScopeMode>("on_demand");
  const [projectMemorySettingsBusy, setProjectMemorySettingsBusy] = useState<boolean>(false);
  const [projectMemorySettingsError, setProjectMemorySettingsError] = useState<string | null>(null);
  const projectMemorySettingsGenRef = useRef<number>(0);
  const [sessionMemoryForPanel, setSessionMemoryForPanel] = useState<SessionMemory | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [maximizeWorkbench, setMaximizeWorkbench] = useState(false);
  const [rightPaneCollapsed, setRightPaneCollapsed] = useState(false);
  const rightPaneCollapsedRef = useRef<boolean>(false);
  rightPaneCollapsedRef.current = rightPaneCollapsed;
  const [wbPhase, setWbPhase] = useState<"open" | "collapsing" | "collapsed" | "expanding">("open");
  const [wbAnimWidth, setWbAnimWidth] = useState<number>(0);
  const [wbOffscreen, setWbOffscreen] = useState(false);
  const splitWrapRef = useRef<HTMLDivElement | null>(null);
  const workbenchRef = useRef<HTMLElement | null>(null);
  const wbAnimTimerRef = useRef<number | null>(null);
  const wbRaf1Ref = useRef<number | null>(null);
  const wbRaf2Ref = useRef<number | null>(null);

  const clearWbAnim = () => {
    if (wbAnimTimerRef.current !== null) {
      window.clearTimeout(wbAnimTimerRef.current);
      wbAnimTimerRef.current = null;
    }
    if (wbRaf1Ref.current !== null) {
      window.cancelAnimationFrame(wbRaf1Ref.current);
      wbRaf1Ref.current = null;
    }
    if (wbRaf2Ref.current !== null) {
      window.cancelAnimationFrame(wbRaf2Ref.current);
      wbRaf2Ref.current = null;
    }
  };

  useEffect(() => () => clearWbAnim(), []);

  const setRightCollapsedSmoothRef = useRef<(wantCollapse: boolean) => void>(() => {});
  const setRightCollapsedSmooth = (wantCollapse: boolean) => {
    if (wantCollapse === rightPaneCollapsed && (wbPhase === "open" || wbPhase === "collapsed")) return;
    clearWbAnim();
    if (wantCollapse) setMaximizeWorkbench(false);
    setRightPaneCollapsed(wantCollapse);

    const splitEl = splitWrapRef.current;
    const splitCs = splitEl ? window.getComputedStyle(splitEl) : null;
    const splitInnerW = splitEl
      ? splitEl.clientWidth - parseFloat(splitCs?.paddingLeft || "0") - parseFloat(splitCs?.paddingRight || "0")
      : window.innerWidth || 1200;
    const durMs = 220;

    if (wantCollapse) {
      const curW = Math.round(
        workbenchRef.current?.getBoundingClientRect().width || splitInnerW * (1 - chatWidthPct / 100)
      );
      setWbAnimWidth(Math.max(300, curW));
      setWbOffscreen(false);
      setWbPhase("collapsing");
      wbRaf1Ref.current = window.requestAnimationFrame(() => {
        wbRaf1Ref.current = null;
        wbRaf2Ref.current = window.requestAnimationFrame(() => {
          wbRaf2Ref.current = null;
          setWbOffscreen(true);
        });
      });
      wbAnimTimerRef.current = window.setTimeout(() => {
        wbAnimTimerRef.current = null;
        setWbPhase("collapsed");
        window.dispatchEvent(new Event("resize"));
      }, durMs + 16);
    } else {
      const targetW = Math.max(300, Math.round(splitInnerW * (1 - chatWidthPct / 100)) - 8);
      setWbAnimWidth(targetW);
      setWbOffscreen(true);
      setWbPhase("expanding");
      wbRaf1Ref.current = window.requestAnimationFrame(() => {
        wbRaf1Ref.current = null;
        wbRaf2Ref.current = window.requestAnimationFrame(() => {
          wbRaf2Ref.current = null;
          setWbOffscreen(false);
        });
      });
      wbAnimTimerRef.current = window.setTimeout(() => {
        wbAnimTimerRef.current = null;
        setWbPhase("open");
        window.dispatchEvent(new Event("resize"));
      }, durMs + 16);
    }
  };
  const toggleRightPaneRef = useRef<() => void>(() => {});
  toggleRightPaneRef.current = () => setRightCollapsedSmooth(!rightPaneCollapsed);
  const [active3dModelPath, setActive3dModelPath] = useState<string | null>(null);
  const [modelReloadTick, setModelReloadTick] = useState(0);
  const [liveEvolution, setLiveEvolution] = useState<VisualEvolutionRecord | null>(null);
  const [diffBranch, setDiffBranch] = useState("");
  const [cmdOpen, setCmdOpen] = useState(false);
  const [isFramelessWin, setIsFramelessWin] = useState(false);
  const [isMacUnifiedWin, setIsMacUnifiedWin] = useState(false);

  useEffect(() => {
    const html = document.documentElement;
    if (/mac/i.test(navigator.platform || navigator.userAgent || "")) html.classList.add("is-macos");
    let resizeTimer: number | null = null;
    const onWinResize = () => {
      if (!html.classList.contains("is-window-resizing")) html.classList.add("is-window-resizing");
      if (resizeTimer !== null) window.clearTimeout(resizeTimer);
      resizeTimer = window.setTimeout(() => {
        resizeTimer = null;
        html.classList.remove("is-window-resizing");
      }, 150);
    };
    window.addEventListener("resize", onWinResize, { passive: true });
    return () => {
      window.removeEventListener("resize", onWinResize);
      if (resizeTimer !== null) window.clearTimeout(resizeTimer);
      html.classList.remove("is-window-resizing");
    };
  }, []);
  const [winMaximized, setWinMaximized] = useState(false);
  const [showSettings, setShowSettings] = useState(false);
  const [settingsInitTab, setSettingsInitTab] = useState<SettingsTab>("models");
  const [updaterState, setUpdaterState] = useState<UpdaterState | null>(null);
  const [versionNotice, setVersionNotice] = useState<{ running: string; target: string; diagnostic: string } | null>(null);
  const [versionNoticeDismissed, setVersionNoticeDismissed] = useState(false);
  const [proxyStatus, setProxyStatus] = useState<NetworkProxyStatus | null>(null);
  const [showProxyPopover, setShowProxyPopover] = useState(false);
  const [leftViewMode, setLeftViewMode] = useState<"unified" | "gemini_web">("unified");
  const [mcpGatewayStatus, setMcpGatewayStatus] = useState<McpGatewayStatus | null>(null);
  const [showMcpPopover, setShowMcpPopover] = useState(false);
  const [mcpPopoverTab, setMcpPopoverTab] = useState<"gemini" | "voice">("gemini");
  const [voiceStatus, setVoiceStatus] = useState<VoiceAgentStatus | null>(null);
  const [activeVoiceProposal, setActiveVoiceProposal] = useState<VoiceProposal | null>(null);
  const [voiceLiveStatus, setVoiceLiveStatus] = useState<VoiceLiveStatus | null>(null);
  const [voiceLiveSuggestion, setVoiceLiveSuggestion] = useState<VoiceLiveSuggestion | null>(null);
  const [liveStreamMode, setLiveStreamMode] = useState(false);
  const suggestionTimerRef = useRef<number | null>(null);
  const [cockpitAccounts, setCockpitAccounts] = useState<CockpitAccountsResponse | null>(null);
  const [showCockpitPopover, setShowCockpitPopover] = useState(false);
  const [showMapWizard, setShowMapWizard] = useState(false);
  const [mapDirector, setMapDirector] = useState<MapDirectorState | null>(null);
  const [captureTrigger, setCaptureTrigger] = useState(0);
  const [decomposeTrigger, setDecomposeTrigger] = useState(0);
  const [destroyFx, setDestroyFx] = useState<DestroyFxEvent | null>(null);
  const [destroyedBySnapshot, setDestroyedBySnapshot] = useState<Record<string, DestroyFxItem[]>>({});
  const destroyFxUntilRef = useRef<number>(0);
  const pendingSnapTimerRef = useRef<number | null>(null);
  const [toastWarning, setToastWarning] = useState(false);
  const [toastLevel, setToastLevel] = useState<"success" | "warn" | "error" | "info">("success");
  const [toastMsg, setToastMsg] = useState("");
  const [pendingEvoProposal, setPendingEvoProposal] = useState<EvolutionProposalItem | null>(null);
  const [showEvolutionConsole, setShowEvolutionConsole] = useState(false);
  const [creatorPick, setCreatorPick] = useState<{ path: string } | null>(null);
  const [creatorTab, setCreatorTab] = useState<WorkbenchTab | null>(null);
  const creatorTabRef = useRef<WorkbenchTab | null>(null);
  creatorTabRef.current = creatorTab;
  const [creatorSplitLive, setCreatorSplitLive] = useState(false);
  const [workbenchCmd, setWorkbenchCmd] = useState<{ seq: number; action: string; payload: Record<string, any> } | null>(null);
  const editorAgent = useRef<StageAgent | null>(null);
  const editorLeaveGuard = useRef<(() => string) | null>(null);
  const workbenchActionRef = useRef<((action: string, payload: Record<string, any>) => Promise<Record<string, any>>) | null>(null);
  const restoreCheckpointWithLegacyConfirm = async (cpId: string, restorePlace = false) => {
    try {
      return await api.restoreCheckpoint(cpId, { project_id: activeProjectId, restore_place: restorePlace });
    } catch (err: any) {
      const msg = String(err?.message || err);
      if (msg.includes("legacy_checkpoint_root_unverified")) {
        const ok = typeof window !== "undefined" && window.confirm("该旧存档点缺少工程目录记录，是否确认仍要恢复到当前项目？");
        if (!ok) return { cancelled: true } as any;
        return await api.restoreCheckpoint(cpId, { project_id: activeProjectId, restore_place: restorePlace, confirm_legacy: true });
      }
      throw err;
    }
  };
  const [creatorLive, setCreatorLive] = useState<boolean | null>(null);
  const liveVisible = creatorTab ? (creatorLive ?? (studioStatus.connected || liveStreamMode)) : liveStreamMode;
  useEffect(() => {
    if (!creatorTab) {
      setCreatorLive(null);
      setWorkbenchCmd(null);
    }
  }, [creatorTab]);
  const [showSplash, setShowSplash] = useState(true);
  const [showOnboarding, setShowOnboarding] = useState(() => {
    try { return !(localStorage.getItem("gamecraft_onboarding_done_v1") ?? localStorage.getItem("mycraft_onboarding_done_v1")); }
    catch { return false; }
  });
  const [onboardingMountReady, setOnboardingMountReady] = useState(true);
  const onboardingHandoffRef = useRef<number | null>(null);
  useEffect(() => {
    const onReplay = () => {
      if (onboardingHandoffRef.current !== null) {
        window.clearTimeout(onboardingHandoffRef.current);
        onboardingHandoffRef.current = null;
      }
      setShowSettings(false);
      setOnboardingMountReady(true);
      setShowOnboarding(true);
    };
    window.addEventListener("gamecraft:replay-onboarding", onReplay);
    return () => {
      window.removeEventListener("gamecraft:replay-onboarding", onReplay);
      if (onboardingHandoffRef.current !== null) {
        window.clearTimeout(onboardingHandoffRef.current);
        onboardingHandoffRef.current = null;
      }
    };
  }, []);
  const [splashKey, setSplashKey] = useState(0);
  const [splashFallbackReady, setSplashFallbackReady] = useState(false);
  useEffect(() => {
    const timer = window.setTimeout(() => setSplashFallbackReady(true), 3500);
    return () => window.clearTimeout(timer);
  }, [splashKey]);

  const [chatWidthPct, setChatWidthPct] = useState(34);
  const [draggingSplit, setDraggingSplit] = useState(false);
  const splitBodyRef = useRef<HTMLDivElement | null>(null);

  const [sending, setSending] = useState(false);
  const [turnPhase, setTurnPhase] = useState<"idle" | "sending" | "accepted" | "waiting_model" | "tool_running" | "rendering" | "waiting_user" | "stopping">("idle");
  const [turnMeta, setTurnMeta] = useState<{ lastTool?: string; lastOutcome?: string; stopping?: boolean } | null>(null);
  const stopSentForRequestRef = useRef<Set<string>>(new Set());
  const userLeftWorkbenchRef = useRef<boolean>(false);
  const [liveText, setLiveText] = useState("");
  const [liveTools, setLiveTools] = useState<LiveToolItem[]>([]);
  const [modelRuntimeState, setModelRuntimeState] = useState<ModelTurnLiveState>(() =>
    createInitialModelTurnLiveState()
  );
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
  const [modelChat, setModelChat] = useState(false);
  const [modelCanvasOnly, setModelCanvasOnly] = useState(false);
  const liveBuild = useRef<ActiveBuildState | null>(null);
  const frameQueueRef = useRef<{ timer: number | null; latest: any | null }>({ timer: null, latest: null });
  useEffect(() => {
    setModelChat(!!creatorTab && (creatorTab === "map" || STAGE_TABS.includes(creatorTab)));
    if (creatorTab !== "workbench") setModelCanvasOnly(false);
  }, [creatorTab]);
  const [draftRequest, setDraftRequest] = useState<TurnDeliverable | null>(null);
  const draftRecoveryWaiterRef = useRef<Map<TurnDeliverable, (res: DraftOpenResult) => void>>(new Map());
  const lastDelivery = useRef<string>("");

  const [liveCritic, setLiveCritic] = useState<{ skipped?: boolean; score?: number; pass?: boolean; summary?: string } | null>(null);
  const [liveSteers, setLiveSteers] = useState<Array<{ id: string; text: string; state: "queued" | "applied"; queuedAtMs: number; appliedAtMs?: number }>>([]);
  const [liveIntentResolution, setLiveIntentResolution] = useState<Partial<IntentResolution> | null>(null);
  const [voiceIntentResolution, setVoiceIntentResolution] = useState<IntentResolution | null>(null);
  const [workflowRefreshTick, setWorkflowRefreshTick] = useState(0);
  const [queuedPrompts, setQueuedPrompts] = useState<Array<{
    text: string; sessionId: string; projectId: string; send: () => Promise<boolean>;
  }>>([]);

  const [workers, setWorkers] = useState<WorkerTask[]>([]);
  const [needsYouCount, setNeedsYouCount] = useState(0);
  const [workingCount, setWorkingCount] = useState(0);
  const [showFleetPopover, setShowFleetPopover] = useState(false);

  const [usageSnap, setUsageSnap] = useState<UsageSnapshot | null>(null);
  const [showUsagePopover, setShowUsagePopover] = useState(false);
  const [lastGeminiStagedText, setLastGeminiStagedText] = useState("");
  const [showAdvancedStatus, setShowAdvancedStatus] = useState(false);
  const [showBrandMenu, setShowBrandMenu] = useState(false);
  const brandMenuRef = useRef<HTMLDivElement | null>(null);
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
  const currentRequest = useRef<string | null>(null);
  const pendingUndo = useRef(new Set<string>());
  const chatHttpOpRef = useRef<CancelableOp | null>(null);
  const lastStreamSeqRef = useRef<number>(0);
  const reconnectGraceRef = useRef<ReconnectGraceState>(createReconnectGraceState(0));
  const reconnectTimerRef = useRef<number | null>(null);
  const graceDeadlineTimerRef = useRef<number | null>(null);
  const attachProbeTimerRef = useRef<number | null>(null);
  const needsAttachRef = useRef<boolean>(false);
  const activeExecOutputRef = useRef<string>("");
  const [wsReconnectTick, setWsReconnectTick] = useState(0);
  const clearReconnectTimers = () => {
    if (reconnectTimerRef.current !== null) {
      window.clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
    if (graceDeadlineTimerRef.current !== null) {
      window.clearTimeout(graceDeadlineTimerRef.current);
      graceDeadlineTimerRef.current = null;
    }
    if (attachProbeTimerRef.current !== null) {
      window.clearTimeout(attachProbeTimerRef.current);
      attachProbeTimerRef.current = null;
    }
  };
  useEffect(() => () => {
    clearReconnectTimers();
  }, []);
  const toastTimerRef = useRef<number | null>(null);
  const toastExitTimerRef = useRef<number | null>(null);
  const [toastExiting, setToastExiting] = useState(false);
  const tokenBufRef = useRef<string>("");
  const tokenRafRef = useRef<number | null>(null);
  const wsBackoffRef = useRef<number>(1500);
  const active3dModelPathRef = useRef<string>("");
  active3dModelPathRef.current = active3dModelPath || "";
  const workersInFlightRef = useRef<boolean>(false);
  const usageInFlightRef = useRef<boolean>(false);

  const activeProjectId = config?.activeProjectId || "";
  const activeProjectIdRef = useRef(activeProjectId);
  const engineBusy = useRef(false);
  const [choosing, setChoosing] = useState<{ pid: string; prompt: string } | null>(null);
  const [choosingClosing, setChoosingClosing] = useState(false);
  const choosingCloseTimerRef = useRef<number | null>(null);
  const [creating, setCreating] = useState(false);
  const [choiceError, setChoiceError] = useState("");
  const sessionLoad = useRef(0);
  const [transferDraft, setTransferDraft] = useState<{ projectId: string; sessionId: string; text: string } | null>(null);
  activeProjectIdRef.current = activeProjectId;
  const activeProjectObj = config?.projects?.find((p) => p.id === activeProjectId) || null;
  const platformMeta = resolvePlatformViewportMeta(activeProjectObj?.kind);
  const isWebProject = platformMeta.kind === "web";
  const isMiniProject = platformMeta.isMiniGame;
  const [miniLocalPreviewOpen, setMiniLocalPreviewOpen] = useState(false);
  const [webPreviewState, setWebPreviewState] = useState<WebPreviewState | null>(null);
  useEffect(() => {
    setMiniLocalPreviewOpen(false);
    setModelRuntimeState(createInitialModelTurnLiveState());
  }, [activeProjectId]);
  const webGenByProjectRef = useRef<Record<string, number>>({});
  const commitWebPreviewState = (pid: string, next: WebPreviewState | null, merge = false) => {
    if (!pid || pid !== activeProjectIdRef.current) return;
    if (!next) {
      setWebPreviewState(null);
      return;
    }
    const incomingGen = typeof next.lifecycleGen === "number" ? next.lifecycleGen : -1;
    const lastGen = webGenByProjectRef.current[pid] ?? -1;
    if (incomingGen >= 0 && lastGen >= 0 && incomingGen < lastGen) {
      return;
    }
    if (incomingGen >= 0) {
      webGenByProjectRef.current[pid] = incomingGen;
    }
    setWebPreviewState((prev) => (merge ? { ...(prev || {}), ...next } : next));
  };
  const activeSessionRef = useRef<Session | null>(activeSession);
  activeSessionRef.current = activeSession;

  // Load Web Game preview state when switching to a Web project (immediately clear previous project state & guard against stale responses)
  useEffect(() => {
    setWebPreviewState(null);
    if (!activeProjectId || !isWebProject) {
      return;
    }
    const targetPid = activeProjectId;
    let cancelled = false;
    api.getWebState(targetPid)
      .then((st) => {
        if (!cancelled && activeProjectIdRef.current === targetPid) {
          commitWebPreviewState(targetPid, st, false);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [activeProjectId, isWebProject]);

  // Load host-owned per-project memory settings whenever activeProjectId changes (no shared localStorage truth).
  useEffect(() => {
    const reqGen = ++projectMemorySettingsGenRef.current;
    setProjectMemoryEnabled(false);
    setProjectMemoryScopeMode("on_demand");
    setProjectMemorySettingsError(null);
    if (!activeProjectId) return;
    const pid = activeProjectId;
    api.getProjectMemorySettings(pid)
      .then((res) => {
        if (reqGen !== projectMemorySettingsGenRef.current || activeProjectIdRef.current !== pid) return;
        if (res && res.ok !== false) {
          const nextEnabled = Boolean(res.enabled);
          const nextMode: ProjectMemoryScopeMode =
            res.mode === "off" || res.mode === "on_demand" || res.mode === "auto"
              ? res.mode
              : (nextEnabled ? "on_demand" : "off");
          setProjectMemoryEnabled(nextEnabled);
          setProjectMemoryScopeMode(nextMode);
        }
      })
      .catch((err: any) => {
        if (reqGen !== projectMemorySettingsGenRef.current || activeProjectIdRef.current !== pid) return;
        setProjectMemorySettingsError(err?.message || "读取项目记忆配置失败");
      });
  }, [activeProjectId]);

  const updateHostProjectMemorySettings = async (patch: {
    enabled?: boolean;
    mode?: ProjectMemoryScopeMode;
  }) => {
    const pid = activeProjectIdRef.current;
    if (!pid || projectMemorySettingsBusy) return;
    const prevEnabled = projectMemoryEnabled;
    const prevMode = projectMemoryScopeMode;
    const reqGen = ++projectMemorySettingsGenRef.current;
    setProjectMemorySettingsBusy(true);
    setProjectMemorySettingsError(null);
    try {
      const res = await api.updateProjectMemorySettings(pid, patch);
      if (reqGen !== projectMemorySettingsGenRef.current || activeProjectIdRef.current !== pid) return;
      if (!res || res.ok === false) {
        throw new Error(res?.error || "宿主拒绝保存记忆配置");
      }
      const nextEnabled = Boolean(res.enabled);
      const nextMode: ProjectMemoryScopeMode =
        res.mode === "off" || res.mode === "on_demand" || res.mode === "auto"
          ? res.mode
          : (nextEnabled ? "on_demand" : "off");
      setProjectMemoryEnabled(nextEnabled);
      setProjectMemoryScopeMode(nextMode);
      if (typeof patch.enabled === "boolean") {
        showToast(nextEnabled ? "已开启项目记忆（仅限当前工程）" : "已关闭项目记忆，基本功能仍完整可用");
      } else if (patch.mode) {
        const modeLabel = nextMode === "auto" ? "少量已确认自动注入" : nextMode === "on_demand" ? "仅按需查询" : "关闭";
        showToast(`项目记忆模式已更新为：${modeLabel}`);
      }
    } catch (err: any) {
      if (reqGen !== projectMemorySettingsGenRef.current || activeProjectIdRef.current !== pid) return;
      setProjectMemoryEnabled(prevEnabled);
      setProjectMemoryScopeMode(prevMode);
      const msg = err?.message || "保存项目记忆配置失败，已恢复原状态";
      setProjectMemorySettingsError(msg);
      showToast(`记忆配置未生效：${msg}`);
    } finally {
      if (reqGen === projectMemorySettingsGenRef.current) {
        setProjectMemorySettingsBusy(false);
      }
    }
  };

  // Fetch current session summary only when the Project Memory drawer is open.
  useEffect(() => {
    if (drawerTab !== "memory" || !activeSession?.id) {
      return;
    }
    const sid = activeSession.id;
    let cancelled = false;
    api.getSessionWorkflow(sid)
      .then((wf) => {
        if (!cancelled) setSessionMemoryForPanel(wf?.memory ?? null);
      })
      .catch(() => {
        if (!cancelled) setSessionMemoryForPanel(null);
      });
    return () => {
      cancelled = true;
    };
  }, [drawerTab, activeSession?.id, workflowRefreshTick]);

  // Sync active session ID to built-in MCP gateway so Gemini Web edits/captures land in the same session!
  useEffect(() => {
    if (activeSession?.id) {
      api.setMcpActiveSession(activeSession.id).catch(() => {});
    }
  }, [activeSession?.id]);

  // Sync ref so long-lived WS effects never invoke stale closures over rightPaneCollapsed / wbPhase
  setRightCollapsedSmoothRef.current = setRightCollapsedSmooth;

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
        ws = new WebSocket(withWsAuthToken(`${proto}://${window.location.host}/ws/events`));
      } catch {
        return;
      }
      ws.onopen = () => {
        backoff = 1500;
        api.getVoiceAgentStatus().then((st) => {
          setVoiceStatus(st);
          if (st.activeProposal) setActiveVoiceProposal(st.activeProposal);
        }).catch(() => {});
        api.getVoiceLiveStatus().then(setVoiceLiveStatus).catch(() => {});
      };
      ws.onmessage = (e) => {
        try {
          const ev = JSON.parse(e.data);
          if (!ev || typeof ev !== "object") return;
          if (ev.type === "mcp_gateway_status" && ev.gateway) {
            setMcpGatewayStatus(ev.gateway);
          } else if (ev.type === "voice_live_status" && ev.live) {
            setVoiceLiveStatus(ev.live);
            if (ev.live.activeSuggestion === null) {
              setVoiceLiveSuggestion(null);
            }
          } else if (ev.type === "voice_live_suggestion") {
            if (suggestionTimerRef.current !== null) {
              window.clearTimeout(suggestionTimerRef.current);
              suggestionTimerRef.current = null;
            }
            const sug: VoiceLiveSuggestion | null = ev.suggestion || null;
            setVoiceLiveSuggestion(sug);
            if (sug) {
              suggestionTimerRef.current = window.setTimeout(() => {
                setVoiceLiveSuggestion((cur) => (cur?.id === sug.id ? null : cur));
                suggestionTimerRef.current = null;
              }, 6500);
            }
          } else if (ev.type === "voice_status" && ev.voice) {
            setVoiceStatus((prev) => ({
              ...(prev || {}),
              ...ev.voice,
              adapterKit: ev.voice.adapterKit || prev?.adapterKit,
            }));
            if (ev.voice.activeProposal !== undefined) {
              setActiveVoiceProposal(ev.voice.activeProposal || null);
            }
          } else if (ev.type === "voice_proposal" && ev.proposal) {
            const prop: VoiceProposal = ev.proposal;
            if ((prop.projectId && prop.projectId !== activeProjectIdRef.current) ||
                (prop.sessionId && prop.sessionId !== activeSessionIdRef.current)) return;
            setActiveVoiceProposal(prop.status === "dismissed" ? null : prop);
            if (ev.focusPane === "spatial" || ev.focusPane === "canvas") {
              setDrawerTab(null);
              setRightTab(ev.focusPane);
              if (rightPaneCollapsedRef.current) setRightCollapsedSmoothRef.current(false);
            }
            if (prop.brainMode === "forest" && ev.focusPane === "spatial") {
              setShowSettings(false);
              setShowEvolutionConsole(false);
              setShowMapWizard(false);
              setCreatorTab("map");
              window.dispatchEvent(new Event("gamecraft-map-updated"));
            }
          } else if (ev.type === "voice_intent_resolution" && ev.resolution) {
            setVoiceIntentResolution(ev.resolution as IntentResolution);
          } else if (ev.type === "voice_approval" && ev.approval) {
            if (ev.approval.intentResolution) {
              setVoiceIntentResolution(ev.approval.intentResolution as IntentResolution);
            }
            showToast(`🎙 待确认：${ev.approval.title}（${ev.approval.allowVoiceConfirm === false ? "请在灵动岛点击放行" : "可口头说“确认执行”或点灵动岛放行"}）`);
          } else if (ev.type === "voice_human_action" && ev.humanAction) {
            showToast(`🎙 等待手操：${ev.humanAction.prompt}`);
          } else if (ev.type === "voice_ui_direct" && ev.directive) {
            const d = ev.directive;
            if (d.pane === "spatial" || d.pane === "canvas") {
              setDrawerTab(null);
              setRightTab(d.pane);
              if (rightPaneCollapsedRef.current) setRightCollapsedSmoothRef.current(false);
            }
            if (typeof d.liveStream === "boolean") {
              setLiveStreamMode(d.liveStream);
              if (d.liveStream) {
                setDrawerTab(null);
                setRightTab("spatial");
                if (rightPaneCollapsedRef.current) setRightCollapsedSmoothRef.current(false);
              }
            }
            if (typeof d.zenMode === "boolean") {
              setMaximizeWorkbench(d.zenMode);
              if (d.zenMode) {
                setDrawerTab(null);
                setRightTab("spatial");
                if (rightPaneCollapsedRef.current) setRightCollapsedSmoothRef.current(false);
              }
            }
            if (d.focusSnapshotId) {
              setSnapshots((cur) => {
                const hit = cur.find((s) => s.id === d.focusSnapshotId);
                if (hit) setActiveSnapshot(hit);
                return cur;
              });
            }
          } else if (ev.type === "voice_toast" && ev.text) {
            showToast(String(ev.text));
          } else if (ev.type === "session_updated" && ev.sessionId) {
            if (ev.sessionId === activeSessionRef.current?.id) {
              refreshChatHistory(ev.sessionId);
            }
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
          } else if (ev.type === "canvas_updated" && ev.projectId) {
            scheduleCanvasRefresh(ev.projectId);
          } else if (ev.type === "model_updated") {
            if (!ev.projectId || ev.projectId === activeProjectIdRef.current) {
              setModelReloadTick((n) => n + 1);
              scheduleCanvasRefresh(activeProjectIdRef.current);
            }
          } else if (ev.type === "web_preview_updated") {
            const evPid = String(ev.projectId || ev.state?.projectId || "");
            if (evPid && evPid === activeProjectIdRef.current) {
              if (ev.reason === "source_changed") scheduleCanvasRefresh(evPid);
              if (ev.state) {
                commitWebPreviewState(evPid, ev.state, true);
              }
              if (ev.reason === "start" && ev.state?.running) {
                setRightPaneCollapsed(false);
                setDrawerTab(null);
                setRightTab("spatial");
              }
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
    const shell = window.gamecraftShell;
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

  const nativeVoice = useNativeVoice({
    onboarding: showOnboarding,
    liveStatus: voiceLiveStatus,
    onStatusRefresh: () => {
      api.getVoiceLiveStatus().then(setVoiceLiveStatus).catch(() => {});
    },
    onToast: (m) => showToast(m),
  });

  const showCreator = (tab: WorkbenchTab) => {
    setShowAdvancedStatus(false);
    setShowSettings(false);
    setShowEvolutionConsole(false);
    setCmdOpen(false);
    setShowMapWizard(false);
    setDrawerTab(null);
    setRightTab("spatial");
    if (rightPaneCollapsed) setRightCollapsedSmooth(false);
    if (!creatorTab) setCreatorPick(null);
    if (tab === "workbench") {
      setModelCanvasOnly(false);
      setModelChat(true);
      setRightTab("canvas");
    }
    if (sendingRef.current && tab !== "workbench") {
      userLeftWorkbenchRef.current = true;
    } else if (tab === "workbench") {
      userLeftWorkbenchRef.current = false;
    }
    setCreatorTab(tab);
  };

  const recoverSavedDraft = async (
    d: TurnDeliverable,
    opts?: { showSuccessToast?: boolean }
  ): Promise<DraftOpenResult> => {
    const draftId = d.draftId || "";
    if (!draftId) {
      return { ok: false, draftId: "", errorCode: "missing_draft_id", error: "缺少草稿编号" };
    }
    if (d.sessionId && d.sessionId !== activeSessionIdRef.current) {
      return { ok: false, draftId, errorCode: "session_mismatch", error: "草稿不属于当前会话" };
    }
    if (d.projectId && activeProjectIdRef.current && d.projectId !== activeProjectIdRef.current) {
      const msg = "草稿不属于当前工程，已停止打开";
      showToast(msg);
      return { ok: false, draftId, errorCode: "project_mismatch", error: msg };
    }
    try {
      const resp = await fetch(`/api/workbench/assets/${encodeURIComponent(draftId)}/draft`, {
        headers: getAuthHeaders(),
      });
      if (!resp.ok) throw new Error(`读取已保存草稿失败 (${resp.status})`);
      const payload = await resp.json();
      const saved = payload?.draft ?? payload;
      if (!saved || saved.draftId !== draftId || !Array.isArray(saved.parts) || saved.parts.length === 0) {
        throw new Error("草稿内容缺失或无有效部件");
      }
      if (saved.projectId && activeProjectIdRef.current && saved.projectId !== activeProjectIdRef.current) {
        throw new Error("草稿不属于当前工程");
      }
      if (d.draftVersionId && saved.versionId && saved.versionId !== d.draftVersionId) {
        const histResp = await fetch(
          `/api/workbench/assets/${encodeURIComponent(draftId)}/versions/${encodeURIComponent(d.draftVersionId)}`,
          { headers: getAuthHeaders() },
        );
        if (!histResp.ok) {
          throw new Error("未找到指定历史版本，请从版本记录查看");
        }
        const hist = await histResp.json();
        const histParts = Array.isArray(hist?.parts)
          ? hist.parts
          : Array.isArray(hist?.version?.state?.parts)
            ? hist.version.state.parts
            : [];
        if (!hist?.ok || histParts.length === 0) {
          throw new Error("未找到指定历史版本，请从版本记录查看");
        }
      }
      if ((d.sessionId && d.sessionId !== activeSessionIdRef.current) ||
          (d.projectId && d.projectId !== activeProjectIdRef.current)) throw Error("当前工程或对话已切换。");
      const resolvedVersionId = d.draftVersionId || saved.versionId;
      const req: TurnDeliverable = {
        ...d,
        name: d.name || saved.name || "模型草稿",
        draftId,
        draftVersionId: resolvedVersionId,
        draftSaved: true,
        projectId: saved.projectId || d.projectId || activeProjectIdRef.current,
        sessionId: d.sessionId || activeSessionIdRef.current,
      };
      const result = await new Promise<DraftOpenResult>((resolve) => {
        const timer = window.setTimeout(() => {
          if (draftRecoveryWaiterRef.current.has(req)) {
            draftRecoveryWaiterRef.current.delete(req);
            resolve({
              ok: false,
              draftId,
              versionId: resolvedVersionId,
              errorCode: "unmounted_timeout",
              error: "工作台未就绪或画布确认超时",
            });
          }
        }, 5000);
        draftRecoveryWaiterRef.current.set(req, (res) => {
          window.clearTimeout(timer);
          resolve(res);
        });
        setCreatorPick(null);
        setCreatorSplitLive(false);
        setModelChat(true);
        setCreatorTab("workbench");
        setDraftRequest(req);
      });
      const confirmed =
        result.ok === true &&
        result.draftId === draftId &&
        (!resolvedVersionId || result.versionId === resolvedVersionId) &&
        (result.partCount ?? 0) > 0;
      if (!confirmed) {
        const errMsg = result.error || "打开或重试显示草稿失败";
        showToast(errMsg);
        return { ...result, ok: false, error: errMsg };
      }
      const confirmedDeliverable: TurnDeliverable = {
        ...req,
        name: result.name || req.name,
        status: "ready",
        draftVersionId: result.versionId || resolvedVersionId,
        partCount: result.partCount ?? saved.parts.length,
        draftSaved: true,
        previewBound: true,
        bindError: null,
        recoveryAvailable: true,
      };
      setMessages((prev) =>
        prev.map((msg) => {
          const curDeliv = msg.meta?.deliverable;
          const curReceipt = msg.meta?.operationReceipt;
          const matchDraft =
            curDeliv?.draftId === draftId ||
            curReceipt?.draftId === draftId ||
            curReceipt?.deliverable?.draftId === draftId;
          if (!matchDraft) return msg;
          return {
            ...msg,
            meta: {
              ...msg.meta,
              deliverable: curDeliv ? { ...curDeliv, ...confirmedDeliverable } : confirmedDeliverable,
              operationReceipt: curReceipt
                ? {
                    ...curReceipt,
                    draftSaved: true,
                    draftVersionId: confirmedDeliverable.draftVersionId,
                    previewBound: true,
                    bindError: null,
                    recoveryAvailable: true,
                    deliverable: curReceipt.deliverable
                      ? { ...curReceipt.deliverable, ...confirmedDeliverable }
                      : confirmedDeliverable,
                  }
                : curReceipt,
            },
          };
        })
      );
      if (opts?.showSuccessToast) {
        showToast(`已重新显示草稿「${confirmedDeliverable.name}」`);
      }
      return result;
    } catch (err) {
      const msg = err instanceof Error ? err.message : "重试显示已保存草稿失败";
      showToast(msg);
      return { ok: false, draftId, errorCode: "recovery_error", error: msg };
    }
  };

  const openChatDraft = (d: TurnDeliverable) => {
    const canOpen = d.status === "ready" || d.status === "saved_unbound" || d.draftSaved === true;
    if (!canOpen) return;
    void recoverSavedDraft(d, { showSuccessToast: false });
  };

  const retryBindDraft = (d: TurnDeliverable) => recoverSavedDraft(d, { showSuccessToast: true });

  const dismissNavigationOverlays = (keepWorkbench = false) => {
    if (!keepWorkbench) setCreatorTab(null);
    setShowSettings(false);
    setShowEvolutionConsole(false);
    setShowMapWizard(false);
    setShowAdvancedStatus(false);
    setCmdOpen(false);
    setShowProxyPopover(false);
    setShowMcpPopover(false);
    setShowFleetPopover(false);
    setShowUsagePopover(false);
    setShowBrandMenu(false);
  };

  useControlPlane({
    uiState: {
      projectId: activeProjectId || null,
      activeView: rightTab,
      theme: document.documentElement.dataset.theme || "dark",
      openPanels: [
        ...(showSettings ? ["settings"] : []),
        ...(creatorTab ? ["creator_workbench", `creator_workbench:${creatorTab}`] : []),
        ...(showAdvancedStatus ? ["voice_panel"] : []),
        ...(showMapWizard ? ["map_wizard"] : []),
        ...(cmdOpen ? ["command_palette"] : []),
        ...(showEvolutionConsole ? ["evolution"] : []),
        ...(sidebarOpen ? ["sidebar"] : []),
        ...(drawerTab ? [`drawer:${drawerTab}`] : []),
        ...(leftViewMode === "gemini_web" ? ["gemini_web"] : []),
      ],
    },
    onRecoveryNotice: (rep) => {
      showToast(`${rep.rolledBack ? "已回滚" : "恢复未完成"}：${rep.reason.slice(0, 120)}`);
    },
    onCommand: async (cmd) => {
      const a = cmd.action;
      const pl = cmd.payload || {};
      if (a === "ui.evolution_proposal" && pl.proposal) {
        setPendingEvoProposal(pl.proposal as EvolutionProposalItem);
        return { ok: true };
      }
      if (a === "ui.toast" && pl.message) {
        showToast(String(pl.message));
        return { ok: true };
      }
      // Live can send creator destinations as a settings tab or a panel name.
      const destinations = new Map<string, WorkbenchTab>([
        ["map", "map"], ["mapeditor", "map"], ["地图", "map"], ["地图页", "map"], ["地图编辑器", "map"], ["地图编辑", "map"], ["地图工作台", "map"],
        ["entity", "entity"], ["entityinspector", "entity"], ["entityeditor", "entity"], ["character", "entity"], ["charactereditor", "entity"],
        ["实体角色配置器", "entity"], ["实体配置器", "entity"], ["角色编辑器", "entity"], ["角色配置器", "entity"], ["角色页", "entity"],
        ["playable", "playable"], ["workbench", "workbench"], ["vfx", "vfx"], ["vfxeditor", "vfx"],
        ["特效", "vfx"], ["特效页", "vfx"], ["特效编辑器", "vfx"], ["粒子编辑器", "vfx"], ["分层特效", "vfx"],
        ["modeling", "workbench"], ["model", "workbench"], ["modeleditor", "workbench"], ["建模", "workbench"], ["建模页", "workbench"],
        ["建模画面", "workbench"], ["建模编辑器", "workbench"], ["模型编辑器", "workbench"], ["建模工作台", "workbench"], ["资产建模", "workbench"],
        ["multi", "multi"], ["multiengine", "multi"], ["m4", "m4"],
      ]);
      const creator = destinations.get(String(a === "ui.toggle_panel" ? pl.panel : pl.tab)
        .toLowerCase().replace(/[\s_-]/g, ""));
      if (creator && ["ui.navigate", "ui.open_settings_tab", "ui.toggle_panel"].includes(a)) {
        if (pl.open !== undefined && typeof pl.open !== "boolean") return { ok: false, error: "面板状态无效" };
        if (pl.open !== false) showCreator(creator);
        else if (creatorTab === creator) setCreatorTab(null);
        return { ok: true, panel: "creator_workbench", tab: creator, open: pl.open !== false };
      }
      if (a === "ui.navigate") {
        const navAlias: Record<string, "spatial" | "design" | "assets" | "tuner"> = {
          spatial: "spatial", "实机": "spatial", "实机画面": "spatial", "视口": "spatial",
          canvas: "design", design: "design", board: "design", whiteboard: "design",
          "画板": "design", "设计画板": "design", "创作画板": "design", "画布": "design", "设计画布": "design",
          assets: "assets", "资产": "assets", "素材库": "assets",
          tuner: "tuner", "调参": "tuner", "调参台": "tuner",
        };
        const rawTab = String(pl.tab || "").trim().toLowerCase();
        const resolved = navAlias[rawTab];
        if (!resolved) {
          return { ok: false, error: "未知画面" };
        }
        dismissNavigationOverlays();
        navigateWorkbench(resolved);
        return { ok: true, tab: resolved };
      }
      if (a === "ui.toggle_panel") {
        const { panel, open, tab } = pl;
        if (open !== undefined && typeof open !== "boolean") return { ok: false, error: "面板状态无效" };
        if (panel === "creator_workbench") {
          if (tab !== undefined && !["entity", "map", "playable", "workbench", "vfx", "multi", "m4"].includes(tab)) {
            return { ok: false, error: "未知创作工作台页面" };
          }
          const next = (open ?? (tab !== undefined || !creatorTab)) ? tab ?? creatorTab ?? "map" : null;
          if (next) showCreator(next);
          else setCreatorTab(null);
          return { ok: true, panel, open: !!next, tab: next };
        }
        if (panel === "drawer") {
          if (tab != null && !["diff", "files", "builds", "workflow"].includes(tab)) {
            return { ok: false, error: "未知抽屉页面" };
          }
          if (open && !tab) return { ok: false, error: "缺少抽屉页面" };
          if (open === false || !tab) {
            if (!tab || tab === drawerTab) setDrawerTab(null);
          } else {
            if (tab === "workflow" && !activeSession) return { ok: false, error: "没有活动会话" };
            dismissNavigationOverlays();
            if (rightPaneCollapsed) setRightCollapsedSmooth(false);
            setDrawerTab(tab);
          }
          return { ok: true, panel, open: open ?? !!tab, tab };
        }
        if (tab !== undefined) return { ok: false, error: "该面板不支持子页" };
        const panels = new Map<string, [boolean, (value: boolean) => void]>([
          ["settings", [showSettings, setShowSettings]],
          ["evolution", [showEvolutionConsole, setShowEvolutionConsole]],
          ["sidebar", [sidebarOpen, setSidebarOpen]],
          ["map_wizard", [showMapWizard, setShowMapWizard]],
          ["voice_panel", [showAdvancedStatus, setShowAdvancedStatus]],
          ["command_palette", [cmdOpen, setCmdOpen]],
        ]);
        const target = panels.get(panel);
        if (!target) return { ok: false, error: "未知面板" };
        const next = open ?? !target[0];
        if (next && panel === "settings" && !config) return { ok: false, error: "设置尚未就绪" };
        if (next) dismissNavigationOverlays(panel === "settings" || panel === "evolution");
        target[1](next);
        return { ok: true, panel, open: next };
      }
      if (a === "agent.stage_snapshot" || a === "agent.stage_apply" || a === "agent.bind_draft" || a === "agent.restore_build") {
        if (cmd.source !== "editor_agent" || showSettings || showEvolutionConsole) {
          return { ok: false, error: "请先切到目标工作台画面。" };
        }
        const deadline = performance.now() + 1200;
        while (true) {
          const result = await editorAgent.current?.(a, pl);
          if (a !== "agent.stage_snapshot" || (result && !result.loading) || performance.now() >= deadline) {
            return result ?? { ok: false, error: "工作台未就绪。" };
          }
          await new Promise(resolve => setTimeout(resolve, 40));
        }
      }
      if (a === "ui.workbench_action") {
        const act = String(pl.action || "");
        if (!viewActions.has(act)) return { ok: false, error: "内容修改只能交给后台 Agent。" };
        if (act === "split_live") {
          const on = typeof pl.value === "boolean" ? pl.value : !creatorSplitLive;
          setCreatorSplitLive(on);
          if (on) { navigateWorkbench("spatial"); setCreatorLive(true); }
          return { ok: true, action: act, value: on };
        }
        // Auto-open appropriate editor tab if needed
        if ((act.startsWith("model_") || act === "gizmo") && creatorTab !== "workbench") showCreator("workbench");
        else if (act.startsWith("vfx_") && creatorTab !== "vfx") showCreator("vfx");
        else if (act === "entity_jump" && creatorTab !== "entity") showCreator("entity");
        else if (!creatorTab) showCreator("workbench");
        for (let i = 0; i < 40; i++) {
          if (workbenchActionRef.current) break;
          await new Promise((resolve) => setTimeout(resolve, 30));
        }
        if (workbenchActionRef.current) {
          return await workbenchActionRef.current(act, pl);
        }
        return { ok: false, error: "建模工作台尚未就绪。" };
      }
      if (a === "ui.set_theme" && (pl.theme === "dark" || pl.theme === "light" || pl.theme === "system")) {
        await handleSaveTheme(pl.theme);
        return { ok: true, theme: pl.theme };
      }
      if (a === "ui.set_layout") {
        if (typeof pl.rightPaneCollapsed === "boolean") setRightCollapsedSmooth(pl.rightPaneCollapsed);
        if (typeof pl.maximizeWorkbench === "boolean") setMaximizeWorkbench(pl.maximizeWorkbench);
        if (typeof pl.sidebarOpen === "boolean") setSidebarOpen(pl.sidebarOpen);
        return { ok: true };
      }
      if (a === "ui.open_settings_tab") {
        if (!settingsTabs.includes(pl.tab)) return { ok: false, error: "未知设置页面" };
        if (!config) return { ok: false, error: "设置尚未就绪" };
        dismissNavigationOverlays(true);
        openSettingsTab(pl.tab);
        return { ok: true, tab: pl.tab };
      }
      if (a === "ui.switch_project" && pl?.project_id) {
        const pid = String(pl.project_id);
        const updated = await api.getConfig();
        if (updated.activeProjectId !== pid) return { ok: false, error: "项目切换尚未确认" };
        setConfig(updated);
        showToast("已通过语音切换项目");
        return { ok: true, project_id: pid };
      }
      if (a === "ui.switch_session" && pl?.session_id) {
        const sid = String(pl.session_id);
        const curPid = activeProjectIdRef.current;
        if (!curPid) return { ok: false, error: "没有活动项目" };
        const { sessions } = await api.listSessions(curPid);
        const found = sessions.find((s) => s.id === sid);
        if (!found || curPid !== activeProjectIdRef.current) return { ok: false, error: "当前项目中未找到会话" };
        setSessions(sessions);
        setActiveSession(found);
        showToast("已通过语音切换会话");
        return { ok: true, session_id: sid };
      }
      if (a === "ui.set_left_view" && (pl.mode === "unified" || pl.mode === "gemini_web")) {
        dismissNavigationOverlays();
        setMaximizeWorkbench(false);
        setLeftViewMode(pl.mode);
        return { ok: true, mode: pl.mode };
      }
      if (a === "voice.toggle") {
        nativeVoice.toggle();
        return { ok: true };
      }
      if (a === "voice.stop") {
        nativeVoice.stop();
        showToast("已声控关闭语音，点击灵动岛可随时重新开启");
        return { ok: true };
      }
      if (a === "ui.replay_onboarding") {
        setShowOnboarding(true);
        return { ok: true };
      }
      if (a === "ui.onboarding_step") {
        setShowOnboarding(true);
        const step = String(pl?.step || "ext_intro");
        window.setTimeout(() => window.dispatchEvent(new CustomEvent("gamecraft:onboarding-cmd", { detail: { cmd: "step", step } })), 40);
        return { ok: true, step };
      }
      if (a === "ui.onboarding_next") {
        window.dispatchEvent(new CustomEvent("gamecraft:onboarding-cmd", { detail: { cmd: "next" } }));
        return { ok: true };
      }
      if (a === "ui.onboarding_finish") {
        window.dispatchEvent(new CustomEvent("gamecraft:onboarding-cmd", { detail: { cmd: "finish" } }));
        try { localStorage.setItem("gamecraft_onboarding_done_v1", "1"); } catch {}
        window.setTimeout(() => setShowOnboarding(false), 320);
        return { ok: true };
      }
      if (a === "ui.replay_splash") {
        setSplashFallbackReady(false);
        setSplashKey((k) => k + 1);
        setShowSplash(true);
        return { ok: true };
      }
      if (a === "ui.reload") {
        window.setTimeout(() => window.location.reload(), 120);
        return { ok: true, reloading: true };
      }
      return { ok: false, error: `Unknown control action: ${a}` };
    },
  });

  const handleSwitchToUnified = () => {
    setLeftViewMode("unified");
    api.undockGeminiDock().catch(() => {});
  };

  const handleSendToGeminiWeb = async (opts?: {
    snapshotId?: string;
    imagePath?: string;
    pickIds?: string[];
    note?: string;
    copyMode?: "auto" | "image" | "text";
    autoPaste?: boolean;
  }) => {
    const sid = activeSessionRef.current?.id || "";
    try {
      const needSwitch = leftViewMode !== "gemini_web";
      if (needSwitch) setLeftViewMode("gemini_web");
      if (maximizeWorkbench) setMaximizeWorkbench(false);
      const copyMode = opts?.copyMode || "auto";
      const wantAutoPaste = opts?.autoPaste !== undefined ? opts.autoPaste : copyMode !== "text";
      const brief = await api.stageGeminiWebHandoff({
        sessionId: sid,
        projectId: activeProjectIdRef.current,
        pickIds: opts?.pickIds,
        snapshotId: opts?.snapshotId,
        imagePath: opts?.imagePath,
        note: opts?.note || "",
        copyToClipboard: true,
        copyMode,
        focusGemini: true,
        autoPaste: wantAutoPaste,
      });
      if (brief.handoffText) {
        setLastGeminiStagedText(brief.handoffText);
      }
      if (!brief.clipboard?.copiedImage && !brief.clipboard?.copiedText && brief.handoffText) {
        navigator.clipboard?.writeText(brief.handoffText).catch(() => {});
      }
      const pastedOk = Boolean(brief.autoPasted?.pasted);
      showToast(
        brief.clipboard?.copiedImage
          ? pastedOk
            ? "已把图片自动贴进左侧 Gemini 对话框（如未入框可直接按 Ctrl+V 补粘）"
            : "已复制图片并聚焦左侧 Gemini，按 Ctrl+V 即可粘贴进输入框"
          : pastedOk
          ? "已自动贴入项目进度与 3D 锚点文字到左侧 Gemini"
          : "已复制项目进度与 3D 锚点文字并聚焦左侧 Gemini，直接按 Ctrl+V 粘贴发送"
      );
    } catch (e: any) {
      showToast(`发送给 Gemini 网页失败：${e?.message || String(e)}`);
    }
  };

  const handleDropCanvasItemToGemini = (item: GameCraftDragItem) => {
    if (!item) return;
    if (item.snapshotId) {
      void handleSendToGeminiWeb({
        snapshotId: item.snapshotId,
        note: `请查看实机画面「${item.name}」`,
        copyMode: "image",
        autoPaste: true,
      });
      return;
    }
    const isImg =
      item.kind === "image" || /\.(png|jpe?g|webp|bmp|gif)$/i.test(item.path || "");
    if (isImg && item.path) {
      void handleSendToGeminiWeb({
        imagePath: item.path,
        note: `请查看画布图片「${item.name}」`,
        copyMode: "image",
        autoPaste: true,
      });
      return;
    }
    if (item.path) {
      void handleSendToGeminiWeb({
        note: `请查看项目文件：\`${item.path}\``,
        copyMode: "text",
        autoPaste: true,
      });
    }
  };
  const activeSessionIdRef = useRef<string>(activeSession?.id || "");
  useEffect(() => {
    setDraftRequest(null);
    setModelChat(!!creatorTab && (creatorTab === "map" || STAGE_TABS.includes(creatorTab)));
    liveBuild.current = null;
    lastDelivery.current = "";
  }, [activeSession?.id, activeProjectId]);
  activeSessionIdRef.current = activeSession?.id || "";
  useEffect(() => {
    setCreatorPick(null);
    uploadScope.current = { pending: 0, failed: false };
    setMentionedFiles([]);
    setAttachedPicks([]);
    setRuntimeProgress("");
  }, [activeProjectId, activeSession?.id]);
  const sendingRef = useRef<boolean>(sending);
  sendingRef.current = sending;
  const usagePopoverRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!showUsagePopover && !showBrandMenu) return;
    const onDocDown = (e: MouseEvent) => {
      if (showUsagePopover && usagePopoverRef.current && !usagePopoverRef.current.contains(e.target as Node)) {
        setShowUsagePopover(false);
      }
      if (showBrandMenu && brandMenuRef.current && !brandMenuRef.current.contains(e.target as Node)) {
        setShowBrandMenu(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setShowUsagePopover(false);
        setShowBrandMenu(false);
      }
    };
    window.addEventListener("mousedown", onDocDown);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", onDocDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [showUsagePopover, showBrandMenu]);

  const showToast = (msg: string, levelOrWarn: boolean | "success" | "warn" | "error" | "info" = false) => {
    const level: "success" | "warn" | "error" | "info" =
      typeof levelOrWarn === "string"
        ? levelOrWarn
        : levelOrWarn
        ? "warn"
        : "success";
    setToastLevel(level);
    setToastWarning(level === "warn" || level === "error");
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
    }, level === "error" || level === "warn" ? 3600 : 2400);
  };

  const refreshStudio = async (force = false) => {
    if (!force && document.hidden) return;
    try {
      const st = await api.getStudioStatus();
      const studio = st.studios.find(s => s.id && s.mode !== 'Unavailable');
      const next =
        st.connected && studio
          ? { connected: true, label: `Studio 在线 · ${studio.file || studio.name || studio.id}` }
          : { connected: false, label: "Studio 未连接" };
      setStudioStatus((prev) => (prev.connected === next.connected && prev.label === next.label ? prev : next));
    } catch {
      setStudioStatus((prev) => (!prev.connected && prev.label === "Studio 未连接" ? prev : { connected: false, label: "Studio 未连接" }));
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

  const canvasRequest = useRef(0);
  const canvasRefresh = useRef<number | null>(null);
  const refreshGenex = async (pid = activeProjectId, assetsOnly = false) => {
    if (!pid || pid !== activeProjectIdRef.current) return;
    const request = ++canvasRequest.current;
    try {
      const st = await api.getGenexState(pid);
      if (activeProjectIdRef.current !== pid || request !== canvasRequest.current || (st.project && st.project.id !== pid)) return;
      setGenexState(prev => assetsOnly && prev?.project?.id === pid
        ? { ...prev, assetItems: st.assetItems, creations: st.creations, designItems: st.designItems }
        : st);
    } catch {
      if (pid === activeProjectIdRef.current && request === canvasRequest.current && !assetsOnly)
        showToast("读取画布失败，请稍后重新打开画布。", "warn");
    }
  };

  // Coalesce writes in a burst. Never refresh once per token or per render frame.
  const scheduleCanvasRefresh = (pid: string) => {
    if (!pid || pid !== activeProjectIdRef.current || canvasRefresh.current !== null) return;
    canvasRefresh.current = window.setTimeout(() => {
      canvasRefresh.current = null;
      void refreshGenex(pid, true);
    }, 450);
  };
  useEffect(() => () => {
    canvasRequest.current++;
    if (canvasRefresh.current !== null) window.clearTimeout(canvasRefresh.current);
    canvasRefresh.current = null;
  }, [activeProjectId]);
  useEffect(() => {
    if (rightTab === "canvas" && !creatorTab && !drawerTab) scheduleCanvasRefresh(activeProjectId);
  }, [rightTab, creatorTab, drawerTab, activeProjectId]);

  const openCanvasAssets = () => {
    if (creatorTab) return;
    navigateWorkbench("assets");
    scheduleCanvasRefresh(activeProjectId);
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

  const refreshProxyStatus = async (force = false) => {
    if (!force && document.hidden) return;
    try {
      const st = await api.getNetworkProxy();
      setProxyStatus((prev) => (prev && JSON.stringify(prev) === JSON.stringify(st) ? prev : st));
    } catch {}
  };

  const clearChoosingCloseTimer = () => {
    if (choosingCloseTimerRef.current !== null) {
      window.clearTimeout(choosingCloseTimerRef.current);
      choosingCloseTimerRef.current = null;
    }
  };

  useEffect(() => () => clearChoosingCloseTimer(), []);

  const requestCloseChoosing = () => {
    if (engineBusy.current || choosingClosing) return;
    setChoosingClosing(true);
    clearChoosingCloseTimer();
    choosingCloseTimerRef.current = window.setTimeout(() => {
      choosingCloseTimerRef.current = null;
      setChoosing(null);
      setChoosingClosing(false);
    }, 200);
  };

  const chooseEngine = (prompt = "") => {
    if (engineBusy.current || !activeProjectIdRef.current) return;
    if (sendingRef.current) {
      showToast("请等当前任务结束或停止后再新建对话", "warn");
      return;
    }
    clearChoosingCloseTimer();
    setChoosingClosing(false);
    setCmdOpen(false);
    setChoiceError("");
    setChoosing({ pid: activeProjectIdRef.current, prompt });
  };
  const handleCreateSession = () => chooseEngine();

  const confirmEngine = async ({ kind, name, reuse }: EngineChoice) => {
    if (!choosing || engineBusy.current || !config || choosing.pid !== activeProjectIdRef.current) return;
    if (sendingRef.current) return setChoiceError("请先结束当前任务。");
    engineBusy.current = true;
    setCreating(true);
    setChoiceError("");
    const current = () => choosing.pid === activeProjectIdRef.current;
    try {
      const reason = editorLeaveGuard.current?.();
      if (reason) return setChoiceError(reason);
      const next = reuse ? config : await api.newGameProject(choosing.pid, kind, name);
      const pid = next.activeProjectId;
      const entry = next.projects.find(p => p.id === pid);
      if (!current() || !entry || reuse !== (pid === choosing.pid) || resolvePlatformViewportMeta(entry.kind).kind !== kind) {
        throw Error("工程已切换，请重新选择。");
      }
      const created = await api.createSession(pid, "新对话", next.engine.provider, kind);
      if (!current() || created.project_id !== pid) throw Error("工程已切换，未打开该对话。");
      sessionLoad.current++;
      clearChoosingCloseTimer();
      setChoosingClosing(false);
      setChoosing(null);
      setTransferDraft(choosing.prompt ? { projectId: pid, sessionId: created.id, text: choosing.prompt } : null);
      setAttachedPicks([]);
      setMentionedFiles([]);
      setMessages([]);
      setMaximizeWorkbench(false);
      setLeftViewMode("unified");
      setCreatorTab(null);
      setModelChat(false);
      setDraftRequest(null);
      setCreatorSplitLive(false);
      if (!reuse) {
        setSessions([]);
        setActiveSession(null);
        setConfig(next);
        navigateWorkbench("spatial");
      } else {
        setSessions(prev => [created, ...prev.filter(item => item.id !== created.id)]);
        setActiveSession(created);
      }
    } catch (err: any) {
      // A project may have been created even if the session request failed.
      // Reconcile before a retry, so we never create another folder automatically.
      const actual = await api.getConfig().catch(() => null);
      if (current() && actual && actual.activeProjectId !== choosing.pid) {
        clearChoosingCloseTimer();
        setChoosingClosing(false);
        setChoosing(null);
        setConfig(actual);
        showToast("当前工程已变化，请确认工程后再新建对话。", "warn");
      } else {
        setChoiceError(err?.message || "无法新建对话，请重试。");
      }
    } finally {
      engineBusy.current = false;
      setCreating(false);
    }
  };

  useEffect(() => {
    api.getConfig().then((c) => {
      setConfig(c);
      const ds = c.engine?.workflow?.defaultSpeed;
      if (ds === "auto" || ds === "fast" || ds === "continuous") {
        setWorkflowSpeed(ds);
      }
    }).catch(() => {});
    fetch("/api/health")
      .then((r) => r.json())
      .then((d) => {
        if (d?.versionMismatch || d?.restartRecommended) {
          setVersionNotice({
            running: String(d.version || ""),
            target: String(d.installedAppVersion || d.diskVersion || ""),
            diagnostic: String(d.versionDiagnostic || ""),
          });
        }
      })
      .catch(() => {});
    refreshCatalog(false);
    refreshStudio();
    refreshProxyStatus();
    api.getCockpitAccounts().then(setCockpitAccounts).catch(() => {});
    const timer = setInterval(refreshStudio, 9000);
    const proxyTimer = setInterval(refreshProxyStatus, 25000);
    const onPyReady = () => {
      const apiBridge = (window as any).pywebview?.api;
      if (typeof apiBridge?.is_frameless === "function") {
        apiBridge.is_frameless().then((v: boolean) => setIsFramelessWin(Boolean(v))).catch(() => setIsFramelessWin(false));
      } else {
        setIsFramelessWin(true);
      }
      if (typeof apiBridge?.get_platform === "function") {
        apiBridge.get_platform().then((p: string) => setIsMacUnifiedWin(p === "darwin")).catch(() => setIsMacUnifiedWin(false));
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
      if (document.querySelector(".gc-engine-dialog[open]")) return;
      const mod = e.ctrlKey || e.metaKey;
      if (!mod) return;
      const k = e.key.toLowerCase();
      if (k === "k") {
        e.preventDefault();
        setCmdOpen((v) => !v);
      } else if (k === "b" && !e.shiftKey) {
        e.preventDefault();
        setSidebarOpen((v) => !v);
      } else if ((k === "b" && e.shiftKey) || e.key === "]") {
        e.preventDefault();
        toggleRightPaneRef.current();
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
    const preventExternalFileNav = (e: DragEvent) => {
      if (e.defaultPrevented) return;
      const types = Array.from(e.dataTransfer?.types || []);
      if (types.includes("Files")) {
        e.preventDefault();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("paste", onGlobalPaste);
    window.addEventListener("dragover", preventExternalFileNav);
    window.addEventListener("drop", preventExternalFileNav);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("paste", onGlobalPaste);
      window.removeEventListener("dragover", preventExternalFileNav);
      window.removeEventListener("drop", preventExternalFileNav);
    };
  }, [activeProjectId, config?.engine.provider]);

  // Resizable splitter between Chat & Workbench (rAF-throttled silky drag)
  useEffect(() => {
    if (!draggingSplit) return;
    let rafId: number | null = null;
    let latestX = 0;
    let pendingPct: number | null = null;
    const applySplit = () => {
      rafId = null;
      const el = splitBodyRef.current;
      const box = el?.getBoundingClientRect();
      if (!el || !box || box.width <= 1) return;
      const sidebarW = sidebarOpen ? 236 : 0;
      const usableW = Math.max(400, box.width - sidebarW);
      const pct = Math.max(26, Math.min(62, ((latestX - (box.left + sidebarW)) / usableW) * 100));
      pendingPct = pct;
      el.style.setProperty("--chat-w", `${pct}%`);
    };
    const onMove = (ev: MouseEvent) => {
      latestX = ev.clientX;
      if (rafId === null) rafId = requestAnimationFrame(applySplit);
    };
    const onUp = () => {
      if (rafId !== null) { cancelAnimationFrame(rafId); rafId = null; }
      splitBodyRef.current?.style.removeProperty("--chat-w");
      if (pendingPct !== null) setChatWidthPct(pendingPct);
      setDraggingSplit(false);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
    return () => {
      if (rafId !== null) cancelAnimationFrame(rafId);
      splitBodyRef.current?.style.removeProperty("--chat-w");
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
    const load = ++sessionLoad.current;
    setSessions([]);
    setCanvasKind("asset");
    clearChoosingCloseTimer();
    setChoosingClosing(false);
    setChoosing(null);
    api.listSessions(activeProjectId).then(res => {
      if (cancelled || load !== sessionLoad.current) return;
      const list = res.sessions || [];
      setSessions(list);
      setActiveSession(list[0] || null);
      if (!list.length) chooseEngine();
    }).catch(() => {
      if (!cancelled && load === sessionLoad.current) showToast("无法读取工程对话，请重试。", "error");
    });
    api.listSnapshots(activeProjectId).then((res) => {
      if (cancelled) return;
      setSnapshots(res.snapshots || []);
      setActiveSnapshot(res.snapshots?.[0] || null);
    }).catch(() => {});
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

  // Clear unintended WebView2 initial autofocus on topbar buttons (e.g., top-left brand icon)
  useEffect(() => {
    const blurTopbarAutoFocus = () => {
      const el = document.activeElement as HTMLElement | null;
      if (el && el.closest(".topbar") && el.tagName === "BUTTON") {
        el.blur();
      }
    };
    const raf = window.requestAnimationFrame(blurTopbarAutoFocus);
    const t1 = window.setTimeout(blurTopbarAutoFocus, 120);
    const t2 = window.setTimeout(blurTopbarAutoFocus, 420);
    window.addEventListener("focus", blurTopbarAutoFocus);
    return () => {
      window.cancelAnimationFrame(raf);
      window.clearTimeout(t1);
      window.clearTimeout(t2);
      window.removeEventListener("focus", blurTopbarAutoFocus);
    };
  }, []);

  const navigateWorkbench = (tab: "spatial" | "design" | "assets" | "tuner" | "diff" | "files") => {
    if (rightPaneCollapsed) setRightCollapsedSmooth(false);
    if (tab === "spatial") {
      setDrawerTab(null);
      setRightTab("spatial");
    } else if (tab === "design" || tab === "assets" || tab === "tuner") {
      setDrawerTab(null);
      setCanvasKind(tab === "assets" ? "asset" : tab);
      setActive3dModelPath(null);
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
      setUsageSnap((prev) => (prev && JSON.stringify(prev) === JSON.stringify(u) ? prev : u));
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
    if (activeSession?.id && transferDraft && transferDraft.sessionId !== activeSession.id) setTransferDraft(null);
  }, [activeSession?.id]);

  // Auto-drain queued follow-up prompts cleanly without stealing unrelated composer attachments
  useEffect(() => {
    if (!sending && queuedPrompts.length > 0 && activeSession && config) {
      const [nextPrompt, ...rest] = queuedPrompts;
      setQueuedPrompts(rest);
      if (nextPrompt.sessionId === activeSession.id && nextPrompt.projectId === activeProjectId) {
        void nextPrompt.send();
      }
    }
  }, [sending, queuedPrompts.length, activeSession?.id]);

  const resetLiveState = () => {
    clearReconnectTimers();
    currentRequest.current = null;
    lastStreamSeqRef.current = 0;
    needsAttachRef.current = false;
    reconnectGraceRef.current = createReconnectGraceState(0);
    activeExecOutputRef.current = "";
    tokenBufRef.current = "";
    if (tokenRafRef.current !== null) {
      window.clearTimeout(tokenRafRef.current);
      tokenRafRef.current = null;
    }
    sendingRef.current = false;
    setSending(false);
    setTurnPhase("idle");
    setTurnMeta(null);
    userLeftWorkbenchRef.current = false;
    if (frameQueueRef.current.timer !== null) {
      window.clearTimeout(frameQueueRef.current.timer);
      frameQueueRef.current.timer = null;
    }
    frameQueueRef.current.latest = null;
    setLiveText("");
    setLiveTools([]);
    setModelRuntimeState(createInitialModelTurnLiveState());
    setLiveStages([]);
    setLiveRoute(null);
    setLiveGate(null);
    setLiveCritic(null);
    setLiveSteers([]);
  };

  const historyVersion = useRef(0);
  const refreshChatHistory = (sessionId: string) => {
    const version = ++historyVersion.current;
    api.listMessages(sessionId).then(({ messages = [] }) => {
      if (version !== historyVersion.current || sessionId !== activeSessionIdRef.current) return;
      setMessages(prev => {
        // History can lag the terminal event or omit an unsuccessful assistant reply.
        const local = new Map(prev.filter(m => m.session_id === sessionId).map(m => [m.id, m]));
        const merged = messages.map(m => {
          const prior = local.get(m.id);
          local.delete(m.id);
          if (!prior?.meta?.workflow && !prior?.meta?.operationReceipt) return m;
          return { ...m, meta: { ...m.meta, ...prior.meta } };
        });
        for (const m of local.values()) {
          if ((m.role === "assistant" || m.role === "system") &&
              (m.meta?.workflow || m.meta?.operationReceipt || m.meta?.systemError)) merged.push(m);
          if (m.id.startsWith("local_") && (sendingRef.current || !messages.some(item =>
            item.role === "user" && item.content === m.content))) merged.push(m);
        }
        return merged;
      });
    }).catch(() => {});
  };

  // Load messages & reset live state ONLY when activeSession changes (NOT on every WS reconnect tick!)
  useEffect(() => {
    if (!activeSession) return;
    let cancelled = false;
    const sessId = activeSession.id;
    chatHttpOpRef.current?.cancel();
    chatHttpOpRef.current = null;
    wsBackoffRef.current = 1500;
    setLiveIntentResolution(null);
    resetLiveState();
    refreshChatHistory(sessId);
    Promise.resolve()
      .then(() => api.getSessionActiveRun(sessId, 0))
      .then((snap) => {
        if (cancelled || !snap?.running || sessId !== activeSessionIdRef.current) return;
        currentRequest.current = snap.requestId || currentRequest.current;
        sendingRef.current = true;
        setSending(true);
        setTurnPhase((prev) => (prev === "idle" ? "waiting_model" : prev));
        needsAttachRef.current = true;
        if (wsRef.current?.readyState === WebSocket.OPEN) {
          try {
            wsRef.current.send(JSON.stringify({ type: "attach", afterSeq: lastStreamSeqRef.current }));
          } catch {}
        } else if (!wsRef.current || wsRef.current.readyState === WebSocket.CLOSED || wsRef.current.readyState === WebSocket.CLOSING) {
          setWsReconnectTick((n) => n + 1);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [activeSession?.id]);

  // WS ready, final message and HTTP fallback share one delivery per turn.
  const presentDelivery = (d: TurnDeliverable | undefined, sessId: string, pid: string) => {
    if (!d || d.autoOpen === false || d.replayed === true || d.status !== "ready" || sessId !== activeSessionIdRef.current ||
        pid !== activeProjectIdRef.current || (d.sessionId && d.sessionId !== sessId)) return;
    if (d.turnId && lastDelivery.current === d.turnId) return;
    lastDelivery.current = d.turnId || "";
    const primary = d.primaryAsset || "";
    if (d.draftId && d.targetPanel === "modeling_editor") {
      const build = liveBuild.current;
      if (build && build.turnId === d.turnId) {
        liveBuild.current = null;
        if (d.previewBound) return;
        const bound = editorAgent.current?.("agent.bind_draft", {
          editor: "workbench", jobId: d.turnId, revision: build.revision,
          draftId: d.draftId, versionId: d.draftVersionId,
        });
        if (bound) void bound.then(r => { if (!r.ok) showToast(r.error || "模型已另存为草稿"); });
        else showToast("模型已另存为草稿");
        return;
      }
      openChatDraft(d);
    } else if (/\.(glb|gltf)$/i.test(primary)) {
      const cur = active3dModelPathRef.current;
      if (!cur || cur === primary || d.targetPanel === "modeling_editor") {
        setCanvasKind("asset");
        setActive3dModelPath(primary);
        setModelReloadTick(t => t + 1);
        setRightTab("canvas");
        if (rightPaneCollapsed) setRightCollapsedSmooth(false);
      }
      refreshModels(pid);
    }
  };

  useEffect(() => {
    if (!activeSession) return;
    let cancelled = false;
    const sessId = activeSession.id;

    if (wsRef.current) {
      wsRef.current.close();
      wsRef.current = null;
    }
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(withWsAuthToken(`${proto}//${location.host}/ws/chat/${sessId}`));
    const pendingDeltaEvents: any[] = [];
    let deltaFlushTimer: number | null = null;
    const flushModelDeltaEvents = () => {
      if (deltaFlushTimer !== null) {
        window.clearTimeout(deltaFlushTimer);
        deltaFlushTimer = null;
      }
      if (!pendingDeltaEvents.length) return;
      const batch = pendingDeltaEvents.splice(0, pendingDeltaEvents.length);
      setModelRuntimeState((prev) => {
        let next = prev;
        for (const item of batch) {
          next = reduceModelRuntimeEvent(next, item);
        }
        return next;
      });
    };
    ws.onopen = () => {
      wsBackoffRef.current = 1500;
      if (needsAttachRef.current || (sendingRef.current && !chatHttpOpRef.current)) {
        try {
          ws.send(JSON.stringify({ type: "attach", afterSeq: lastStreamSeqRef.current }));
        } catch {}
      } else if (wsReconnectTick && !sendingRef.current) {
        refreshChatHistory(sessId);
      }
    };
    ws.onmessage = (ev) => {
      if (cancelled) return;
      try {
        const data = JSON.parse(ev.data);
        const curPid = activeProjectIdRef.current;
        const eventRequest = data.request_id || data.requestId;
        if (sessId !== activeSessionIdRef.current) return;
        if (data.type === "stream_attached") {
          needsAttachRef.current = false;
          if (attachProbeTimerRef.current !== null) {
            window.clearTimeout(attachProbeTimerRef.current);
            attachProbeTimerRef.current = null;
          }
          if (graceDeadlineTimerRef.current !== null) {
            window.clearTimeout(graceDeadlineTimerRef.current);
            graceDeadlineTimerRef.current = null;
          }
          reconnectGraceRef.current = createReconnectGraceState(lastStreamSeqRef.current);
          setModelRuntimeState((prev) => ({ ...prev, connectionState: "connected" }));
          if (data.running === true) {
            if (typeof data.requestId === "string" && data.requestId && !currentRequest.current) {
              currentRequest.current = data.requestId;
            }
            if (!sendingRef.current) {
              sendingRef.current = true;
              setSending(true);
              setTurnPhase((prev) => (prev === "idle" ? "waiting_model" : prev));
            }
          } else if (data.running === false && sendingRef.current && !chatHttpOpRef.current) {
            attachProbeTimerRef.current = window.setTimeout(() => {
              attachProbeTimerRef.current = null;
              if (cancelled || sessId !== activeSessionIdRef.current) return;
              if (sendingRef.current && !chatHttpOpRef.current) {
                resetLiveState();
                refreshChatHistory(sessId);
              }
            }, 350);
          }
          return;
        }
        if (data.type !== "model_frame" && ((eventRequest && eventRequest !== currentRequest.current)
            || (data.projectId && data.projectId !== curPid) || (data.sessionId && data.sessionId !== sessId))) return;
        const seqCheck = acceptStreamSeq(lastStreamSeqRef.current, data.streamSeq);
        if (!seqCheck.accept) return;
        lastStreamSeqRef.current = seqCheck.nextSeq;
        if (reconnectGraceRef.current.active) {
          reconnectGraceRef.current = { ...reconnectGraceRef.current, lastSeq: seqCheck.nextSeq };
        }
        if (data.type === "exec_output") {
          const chunk = typeof data.chunk === "string" ? data.chunk : "";
          if (!chunk) return;
          activeExecOutputRef.current = appendBoundedExecOutput(
            activeExecOutputRef.current,
            chunk,
            EXEC_OUTPUT_MAX_CHARS
          );
          const callId = typeof data.toolCallId === "string" && data.toolCallId ? data.toolCallId : undefined;
          const reqId = eventRequest || currentRequest.current || "";
          if (reqId) markHostAck(reqId);
          setLiveTools((prev) => {
            let targetIdx = callId ? prev.findIndex((t) => t.id === callId) : -1;
            if (targetIdx === -1) {
              const revIdx = [...prev].reverse().findIndex((t) => t.status === "running");
              if (revIdx !== -1) targetIdx = prev.length - 1 - revIdx;
            }
            if (targetIdx === -1) {
              return [
                ...prev,
                {
                  id: callId,
                  tool: "gamecraft_run_command",
                  detail: typeof data.command === "string" && data.command ? data.command : "执行命令",
                  status: "running",
                  streamOutput: appendBoundedExecOutput("", chunk, EXEC_OUTPUT_MAX_CHARS),
                  startedAt: Date.now(),
                },
              ];
            }
            return prev.map((t, idx) =>
              idx === targetIdx
                ? {
                    ...t,
                    streamOutput: appendBoundedExecOutput(
                      t.streamOutput || "",
                      chunk,
                      EXEC_OUTPUT_MAX_CHARS
                    ),
                  }
                : t
            );
          });
          return;
        }
        if (data.type === "assistant_commentary" || data.type === "assistant_draft") {
          flushModelDeltaEvents();
          if (data.source !== "model" || !eventRequest || eventRequest !== currentRequest.current) return;
          if (data.text) markFirstModelText(eventRequest);
          setModelRuntimeState((prev) => reduceModelRuntimeEvent(prev, data));
          return;
        }
        if (typeof data.type === "string" && MODEL_RUNTIME_EVENT_TYPES.has(data.type as any)) {
          const reqId = eventRequest || currentRequest.current || "";
          if (reqId && (data.type === "model_text_delta" || data.type === "model_status" || data.type === "model_tool_call")) {
            markHostAck(reqId);
          }
          const event = normalizeModelEvent(data);
          if (reqId && data.type === "model_text_delta" && (event.delta || event.text)) {
            setRuntimeProgress("正在回复");
            markFirstModelText(reqId);
          }
          if (reqId && data.type === "model_tool_result") {
            markFirstToolResult(reqId);
          }
          if (data.type === "model_text_delta") {
            pendingDeltaEvents.push(data);
            if (deltaFlushTimer === null) {
              deltaFlushTimer = window.setTimeout(flushModelDeltaEvents, 45);
            }
          } else {
            flushModelDeltaEvents();
            setModelRuntimeState((prev) => reduceModelRuntimeEvent(prev, data));
          }
          return;
        }
        flushModelDeltaEvents();
        if (data.type === "request_ack") {
          const ackReqId = eventRequest || currentRequest.current || "";
          if (data.code === "REQUEST_ID_CONFLICT") {
            showToast("请求编号已占用，未替换原任务。", "warn");
            return;
          }
          if (ackReqId) markHostAck(ackReqId);
          setTurnPhase((prev) => (prev === "sending" ? "accepted" : prev));
          return;
        }
        if (data.type === "model_frame" && data.frameId) {
          const request = currentRequest.current;
          const validation = validateModelFrame(data, {
            activeProjectId: activeProjectIdRef.current,
            activeSessionId: activeSessionIdRef.current,
            activeRequestId: request,
            liveBuild: liveBuild.current,
          });
          const sendAck = (
            ok: boolean,
            opts?: {
              error?: string;
              renderRevision?: string;
              visible?: boolean;
              visibilityReason?: string;
              turnId?: string;
            }
          ) => {
            if (ws.readyState !== WebSocket.OPEN) return;
            const ackPayload = buildModelFrameAck(data, {
              requestId: eventRequest || request || "",
              turnId: opts?.turnId || data.turnId || data.runId,
              renderRevision: opts?.renderRevision ?? (ok ? liveBuild.current?.revision : undefined),
              ok,
              visible: Boolean(opts?.visible),
              visibilityReason: opts?.visibilityReason,
              error: opts?.error,
            });
            ws.send(JSON.stringify(ackPayload));
            if (ackPayload.visible && ackPayload.requestId) {
              markFirstVisibleFrame(ackPayload.requestId);
            }
          };
          if (!validation.ok) {
            markFrameReceived(eventRequest || request || "", true);
            sendAck(false, { error: validation.error });
            return;
          }
          markFrameReceived(eventRequest || request || "", false);
          const turnId = validation.turnId;
          const current = () =>
            !cancelled &&
            ws.readyState === WebSocket.OPEN &&
            Boolean(request) &&
            currentRequest.current === request &&
            (!eventRequest || request === eventRequest) &&
            data.projectId === activeProjectIdRef.current &&
            data.sessionId === activeSessionIdRef.current;

          const computeVisFromSnap = (snap: any, stepNum: number, nonEmpty: boolean) =>
            computeCanvasVisibility({
              ok: true,
              step: stepNum,
              hasNonEmptyContent: nonEmpty,
              editorActive:
                creatorTabRef.current === "workbench" &&
                rightTabRef.current === "canvas" &&
                !rightPaneCollapsedRef.current,
              documentVisibilityState:
                typeof document !== "undefined" ? document.visibilityState : "hidden",
              canvasMounted: Boolean(snap?.canvasMounted),
              canvasWidth: Number(snap?.canvasWidth || 0),
              canvasHeight: Number(snap?.canvasHeight || 0),
              rendererRendered: Boolean(snap?.rendererRendered ?? snap?.ok),
              occluded: Boolean(snap?.canvasOccluded),
            });

          void (async () => {
            if (!current()) throw Error("工程、会话或任务已切换。");
            if (validation.mode === "init") {
              // Respect user switching away manually during the turn (D01/D12).
              if (!userLeftWorkbenchRef.current) {
                setCreatorTab("workbench");
                setCreatorSplitLive(false);
                setDrawerTab(null);
                setRightTab("canvas");
                setModelChat(true);
                setMaximizeWorkbench(false);
              }
              const deadline = performance.now() + 5500;
              while (current() && performance.now() < deadline) {
                const snap = await editorAgent.current?.("agent.stage_snapshot", { editor: "workbench" });
                if (snap?.ok && current() && snap.project === curPid && snap.session === sessId) {
                  if (data.baseRevision && data.baseRevision !== snap.revision) throw Error("模型已更改，请重新发送。");
                  const prevBuild = liveBuild.current;
                  const canReplaceOwnPreview =
                    validation.reinitializedForNewCall === true &&
                    Boolean(prevBuild) &&
                    prevBuild?.turnId === turnId &&
                    prevBuild?.revision === snap.revision;
                  if (!data.editing && snap.dirty && !canReplaceOwnPreview) throw Error("请先保存当前模型。");
                  liveBuild.current = {
                    turnId,
                    callId: data.callId || undefined,
                    revision: snap.revision,
                    step: 0,
                    seq: validation.seq,
                    draftId: data.draftId || undefined,
                    contentDigest: data.contentDigest || undefined,
                    draftVersion: data.draftVersion || undefined,
                    deliveryMode: data.deliveryMode || undefined,
                  };
                  setTurnPhase("rendering");
                  sendAck(true, {
                    turnId,
                    renderRevision: snap.revision,
                    visible: false,
                    visibilityReason: "init_frame_only",
                  });
                  return;
                }
                if (snap && !snap.loading && !snap.ok) throw Error(snap.error);
                await new Promise((resolve) => setTimeout(resolve, 40));
              }
              throw Error("建模画布未就绪，请重新打开工作台。");
            }

            if (validation.mode === "direct_first") {
              // Direct step === 1 frame (e.g. mesh.py) without preceding step === 0 init frame.
              if (!userLeftWorkbenchRef.current) {
                setCreatorTab("workbench");
                setCreatorSplitLive(false);
                setDrawerTab(null);
                setRightTab("canvas");
                setModelChat(true);
                setMaximizeWorkbench(false);
              }
              const snap = await editorAgent.current?.("agent.stage_snapshot", { editor: "workbench" });
              if (!snap?.ok || !current() || snap.project !== curPid || snap.session !== sessId) {
                throw Error(snap?.error || "建模画布未就绪，请重新打开工作台。");
              }
              if (data.baseRevision && data.baseRevision !== snap.revision) {
                throw Error("模型已更改，请重新发送。");
              }
              if (!data.editing && snap.dirty) {
                throw Error("请先保存当前模型。");
              }
              liveBuild.current = {
                turnId,
                callId: data.callId || undefined,
                revision: snap.revision,
                step: 0,
                seq: 0,
                draftId: data.draftId || undefined,
                contentDigest: data.contentDigest || undefined,
                draftVersion: data.draftVersion || undefined,
                deliveryMode: data.deliveryMode || undefined,
              };
            }

            const build = liveBuild.current;
            if (!build || build.turnId !== turnId) throw Error("建模任务已切换。");
            setTurnPhase("rendering");
            const result = await editorAgent.current?.("agent.stage_apply", {
              editor: "workbench",
              revision: build.revision,
              baseRevision: data.baseRevision || undefined,
              jobId: build.turnId,
              parts: data.parts,
              ...(Object.prototype.hasOwnProperty.call(data, "materials") ? { materials: data.materials } : {}),
              ...(Object.prototype.hasOwnProperty.call(data, "toonProfile") ? { toonProfile: data.toonProfile } : {}),
              editing: data.editing,
              beginBuild: validation.step === 1,
              keepCamera: Boolean(data.editing),
              buildTitle: data.title,
              label: data.label,
            });
            if (
              !current() ||
              liveBuild.current !== build ||
              !result?.ok ||
              !result.revision ||
              result.project !== curPid ||
              result.session !== sessId ||
              JSON.stringify(result.parts) !== JSON.stringify(data.parts)
            ) {
              throw Error(result?.error || "画布已更改或未确认，已停止生成。");
            }
            build.revision = result.revision;
            build.step = validation.step;
            build.seq = validation.seq;
            if (data.callId) build.callId = data.callId;
            const vis = computeVisFromSnap(
              result,
              validation.step,
              Array.isArray(data.parts) && data.parts.length > 0
            );
            setTurnMeta((prev) => ({
              ...prev,
              lastOutcome: `${data.label || "画布帧"} · 第 ${validation.step} 批${vis.visible ? "（画面已确认）" : "（待可见确认）"}`,
            }));
            sendAck(true, {
              turnId,
              renderRevision: result.revision,
              visible: vis.visible,
              visibilityReason: vis.reason,
            });
          })().catch((e) => sendAck(false, { turnId, error: String(e?.message || e) }));
        } else if (data.type === "intent_resolution" && data.resolution) {
          setLiveIntentResolution(data.resolution as IntentResolution);
        } else if (data.type === "status" || data.type === "progress") {
          if (typeof data.text === "string" && data.text.trim() && (!eventRequest || currentRequest.current === eventRequest)) {
            setRuntimeProgress(data.text.trim().slice(0, 140));
          }
          const reqId = eventRequest || currentRequest.current || "";
          if (reqId) markHostAck(reqId);
          setTurnPhase((prev) => (prev === "sending" || prev === "accepted" ? "waiting_model" : prev));
        } else if (data.type === "token") {
          if (data.delta) setRuntimeProgress("正在回复");
          const reqId = eventRequest || currentRequest.current || "";
          if (reqId && data.delta) {
            markHostAck(reqId);
            markFirstModelText(reqId);
          }
          setTurnPhase((prev) => (prev === "sending" || prev === "accepted" ? "waiting_model" : prev));
          tokenBufRef.current += data.delta || "";
          if (tokenRafRef.current === null) {
            tokenRafRef.current = window.setTimeout(() => {
              const chunk = tokenBufRef.current;
              tokenBufRef.current = "";
              tokenRafRef.current = null;
              if (chunk) setLiveText((prev) => prev + chunk);
            }, 50);
          }
        } else if (data.type === "tool_start") {
          setRuntimeProgress("");
          const reqId = eventRequest || currentRequest.current || "";
          if (reqId) markHostAck(reqId);
          setTurnPhase((prev) => (prev === "stopping" ? prev : "tool_running"));
          setTurnMeta((prev) => ({
            ...prev,
            lastTool: data.detail ? `${data.tool} · ${data.detail}` : String(data.tool || ""),
          }));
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
          if (data.mutated || (data.ok && data.effect !== "read" && data.mutated == null)) scheduleCanvasRefresh(curPid);
          const reqId = eventRequest || currentRequest.current || "";
          if (reqId) markFirstToolResult(reqId);
          setTurnPhase((prev) => (prev === "stopping" ? prev : "waiting_model"));
          setTurnMeta((prev) => ({
            ...prev,
            lastOutcome: `${data.tool || "工具"}${data.ok ? "完成" : "失败"}`,
          }));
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
            scheduleCanvasRefresh(curPid);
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
            domain: "auto",
            domainLabel: "模型自主选择能力",
            domainShortLabel: "模型自主",
            domainIcon: "🧠",
            domainLocked: false,
          });
        } else if (data.type === "workflow_stages") {
          setLiveStages(data.stages || []);
        } else if (data.type === "workflow_gate") {
          setLiveGate({ status: data.status || "checking", kind: data.kind || "", detail: data.detail || "" });
        } else if (data.type === "workflow_critic") {
          setLiveCritic(data.critic || null);
        } else if (data.type === "decision_card" && data.decision) {
        } else if (data.type === "question_card") {
          // Handled cleanly via terminal done/HTTP payload and durable message.meta.questionCard
        } else if (data.type === "checkpoint") {
          setWorkflowRefreshTick((n) => n + 1);
          showToast(`已创建安全存档点：${data.checkpoint?.label || data.checkpoint?.id || ""}`);
        } else if (data.type === "steer_queued") {
          const txt = String(data.note?.text || "").trim();
          const noteId = String(data.noteId || data.note?.noteId || data.note?.id || `steer_${performance.now()}`);
          const reqId = eventRequest || currentRequest.current || "";
          if (reqId) markSteerQueued(reqId);
          if (txt) {
            setLiveSteers((prev) => [
              ...prev,
              { id: noteId, text: txt, state: "queued", queuedAtMs: performance.now() },
            ]);
          }
          showToast("已收到调整，将在当前步骤应用");
        } else if (data.type === "steer_consumed") {
          const consumedNotes: Array<{ id?: string; noteId?: string; text?: string }> = Array.isArray(data.notes) ? data.notes : [];
          const explicitIds = new Set(
            [
              ...(Array.isArray(data.noteIds) ? data.noteIds : []),
              ...consumedNotes.map((n) => n?.noteId || n?.id || ""),
            ]
              .map((v) => String(v || "").trim())
              .filter(Boolean)
          );
          setLiveSteers((prev) => {
            if (explicitIds.size > 0) {
              return prev.map((item) =>
                item.state === "queued" && explicitIds.has(item.id)
                  ? { ...item, state: "queued" }
                  : item
              );
            }
            return prev;
          });
        } else if (data.type === "steer_applied") {
          const reqId = eventRequest || currentRequest.current || "";
          if (reqId) markSteerApplied(reqId);
          const appliedNotes: Array<{ id?: string; noteId?: string; text?: string }> = Array.isArray(data.notes) ? data.notes : [];
          const appliedIds = new Set(
            [
              ...(Array.isArray(data.appliedNoteIds) ? data.appliedNoteIds : []),
              ...(Array.isArray(data.noteIds) ? data.noteIds : []),
              ...appliedNotes.map((n) => n?.noteId || n?.id || ""),
            ]
              .map((v) => String(v || "").trim())
              .filter(Boolean)
          );
          setLiveSteers((prev) => {
            if (appliedIds.size > 0) {
              return prev.map((item) =>
                item.state !== "applied" && appliedIds.has(item.id)
                  ? { ...item, state: "applied", appliedAtMs: performance.now() }
                  : item
              );
            }
            // Fallback when legacy event carries no noteId: consume at most one queued entry in FIFO order.
            let consumedOne = false;
            return prev.map((item) => {
              if (!consumedOne && item.state !== "applied") {
                consumedOne = true;
                return { ...item, state: "applied", appliedAtMs: performance.now() };
              }
              return item;
            });
          });
          showToast("已应用调整");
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
        } else if (data.type === "deliverable_ready" && data.deliverable) {
          scheduleCanvasRefresh(curPid);
          presentDelivery(data.deliverable, sessId, curPid);
        } else if (["done", "partial", "unknown", "cancelled", "error"].includes(data.type) || data.status === "already_running") {
          if (data.type === "cancelled") {
            setModelRuntimeState((prev) =>
              markCancelStopped(prev, true, typeof data.errorCategory === "string" ? data.errorCategory : undefined)
            );
          } else if (data.type === "error" && data.errorCategory === "STOP_FAILED") {
            setModelRuntimeState((prev) => markCancelStopped(prev, false, "STOP_FAILED"));
          }
          finishChat(data, sessId, curPid);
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
            showToast("已自动整理早期对话，原始消息仍可查看");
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
        }
      } catch {}
    };
    ws.onerror = () => {
      // Let ws.onclose handle disconnect cleanly without killing HTTP fallback or hiding toast
    };
    ws.onclose = () => {
      if (cancelled) return;
      if (sendingRef.current && !chatHttpOpRef.current) {
        const now = Date.now();
        const transition = stepReconnectGrace(
          { ...reconnectGraceRef.current, lastSeq: lastStreamSeqRef.current },
          now,
          CHAT_RECONNECT_GRACE_MS
        );
        reconnectGraceRef.current = transition.state;
        if (transition.action === "exhausted") {
          clearReconnectTimers();
          finishChat(
            { type: "unknown", detail: "连接已断开，执行结果未知。请先核对已发出的修改。" },
            sessId,
            activeProjectIdRef.current
          );
          return;
        }
        needsAttachRef.current = true;
        setModelRuntimeState((prev) => ({ ...prev, connectionState: "reconnecting" }));
        if (graceDeadlineTimerRef.current === null) {
          const remainingMs = Math.max(0, CHAT_RECONNECT_GRACE_MS - (now - transition.state.startedAtMs));
          graceDeadlineTimerRef.current = window.setTimeout(() => {
            graceDeadlineTimerRef.current = null;
            if (sessId !== activeSessionIdRef.current) return;
            if (sendingRef.current && !chatHttpOpRef.current && reconnectGraceRef.current.active) {
              clearReconnectTimers();
              reconnectGraceRef.current = createReconnectGraceState(lastStreamSeqRef.current);
              finishChat(
                { type: "unknown", detail: "连接已断开，执行结果未知。请先核对已发出的修改。" },
                sessId,
                activeProjectIdRef.current
              );
            }
          }, remainingMs);
        }
        reconnectTimerRef.current = window.setTimeout(() => {
          reconnectTimerRef.current = null;
          if (cancelled) return;
          setWsReconnectTick((n) => n + 1);
        }, transition.delayMs);
        return;
      }
      const delay = wsBackoffRef.current;
      wsBackoffRef.current = Math.min(15000, Math.round(delay * 1.8));
      const scheduleReconnect = () => {
        reconnectTimerRef.current = window.setTimeout(() => {
          reconnectTimerRef.current = null;
          if (cancelled) return;
          if (document.hidden) {
            scheduleReconnect();
            return;
          }
          setWsReconnectTick((n) => n + 1);
        }, delay);
      };
      scheduleReconnect();
    };
    wsRef.current = ws;
    return () => {
      cancelled = true;
      if (deltaFlushTimer !== null) {
        window.clearTimeout(deltaFlushTimer);
        deltaFlushTimer = null;
      }
      pendingDeltaEvents.length = 0;
      if (reconnectTimerRef.current !== null) {
        window.clearTimeout(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
      if (pendingSnapTimerRef.current !== null) {
        window.clearTimeout(pendingSnapTimerRef.current);
        pendingSnapTimerRef.current = null;
      }
      if (tokenRafRef.current !== null) {
        window.clearTimeout(tokenRafRef.current);
        tokenRafRef.current = null;
      }
      ws.close();
    };
  }, [activeSession?.id, wsReconnectTick]);

  const finishChat = (data: ChatResult, sessionId: string, projectId: string) => {
    if (sessionId !== activeSessionIdRef.current || projectId !== activeProjectIdRef.current) return;
    if (currentRequest.current) markTurnDone(currentRequest.current);
    const { message, receipt, deliverable } = chatResult(data, sessionId);
    const status = message?.meta?.workflow?.status;
    setLiveIntentResolution(prev => {
      const base = data.intentResolution || prev;
      if (!receipt) return base ? { ...base, operationReceipt: null } : null;
      const pendingId =
        receipt.pendingOperationId ??
        (typeof receipt.pendingApproval?.id === "string" ? receipt.pendingApproval.id : null) ??
        null;
      if (!base || receipt.undoKind === "runtime") {
        return { strategy: "runtime", operationReceipt: receipt, pendingOperationId: pendingId };
      }
      return { ...base, operationReceipt: receipt, pendingOperationId: pendingId };
    });
    if (message) setMessages(prev => [...prev.filter(m => m.id !== message.id), message]);
    scheduleCanvasRefresh(projectId);
    presentDelivery(deliverable, sessionId, projectId);
    if (liveBuild.current?.step && !deliverable) showToast("画布保留未保存的预览。");
    liveBuild.current = null;
    resetLiveState();
    if (status === "unknown" || receipt?.status === "unknown") setQueuedPrompts([]);
    setWorkflowRefreshTick(n => n + 1);
    refreshChatHistory(sessionId);
  };

  const sendChat = async (payload: {
    request_id: string;
    project_id: string;
    session_id: string;
    message: string;
    preview_only?: boolean;
    locked_objects?: string[];
    locked_part_paths?: string[];
    editable_fields?: string[];
    approval_id?: string;
    pending_operation_id?: string;
    confirmation_decision?: string;
    [k: string]: any;
  }) => {
    const { session_id: sessionId, project_id: projectId, request_id: requestId } = payload;
    currentRequest.current = requestId;
    const ws = wsRef.current;
    if (ws?.readyState === WebSocket.OPEN) {
      try {
        ws.send(JSON.stringify({ ...payload, modelFrames: true, model_frames: true }));
      } catch {
        finishChat({ type: "unknown", detail: "发送中断，请核对任务状态。" }, sessionId, projectId);
      }
      return;
    }
    const op = new CancelableOp("对话执行");
    chatHttpOpRef.current = op;
    const { signal, opId } = op.control;
    try {
      const resp = await fetch("/api/chat/turn", {
        method: "POST",
        headers: getAuthHeaders({ "Content-Type": "application/json", "X-GameCraft-Op-Id": opId! }),
        signal, body: JSON.stringify(payload),
      });
      const result: ChatResult = await resp.json().catch(() => ({}));
      if (op.cancelled || currentRequest.current !== requestId) return;
      if (!resp.ok || !result) {
        const errMsg = result?.detail || result?.error || `HTTP ${resp.status}`;
        if (resp.status === 409) showToast(errMsg);
        finishChat({ ...result, ok: false, type: resp.status === 499 ? "cancelled" : "error",
          detail: errMsg }, sessionId, projectId);
        return;
      }
      finishChat(result, sessionId, projectId);
      if (result.snapshot) {
        const snapshot = result.snapshot;
        setSnapshots(prev => [snapshot, ...prev.filter(s => s.id !== snapshot.id)]);
        setActiveSnapshot(snapshot);
      }
    } catch (e) {
      if (!op.cancelled && currentRequest.current === requestId) {
        finishChat({ type: "unknown", detail: "未能确认执行结果，请先核对修改。" + String(e) }, sessionId, projectId);
      }
    } finally {
      op.finish();
      if (chatHttpOpRef.current === op) chatHttpOpRef.current = null;
    }
  };

  const dispatchTurn = async (
    text: string,
    picksOverride?: AttachedPickDraft[],
    filesOverride?: string[],
    featureBuild?: { action: "plan_and_run" | "resume" | "run_step"; goal?: string; stepId?: string; mode?: "append" | "replace_pending" },
    options?: { hideUserBubble?: boolean }
  ) => {
    if (!activeSession || !config || activeSession.project_id !== activeProjectId) {
      showToast("请先选择当前工程的会话");
      return false;
    }
    const sessionId = activeSession.id;
    const projectId = activeProjectId;
    const owner = uploadScope.current;
    if (owner.pending || owner.failed) {
      showToast(owner.pending ? "附件正在上传，请完成后再发送。" : "附件上传失败，已保留草稿。请重新附加或再次发送。", "warn");
      if (!owner.pending) owner.failed = false;
      return false;
    }
    const saving = pendingEngine.current;
    const engine = saving ? await saving : config.engine;
    if (owner !== uploadScope.current || sessionId !== activeSessionIdRef.current || projectId !== activeProjectIdRef.current) return false;
    if (!engine || engineSaveFailed.current || (pendingEngine.current && saving !== pendingEngine.current)) {
      showToast("模型设置未确认，已保留草稿。请重新选择模型。", "error");
      return false;
    }
    const requestId = crypto.randomUUID();
    const picks = picksOverride ?? attachedPicks;
    const files = filesOverride ?? mentionedFiles;
    const pickIds = picks.map(p => p.pick.id);
    const focusedPartPaths = picks.flatMap(p => p.focusedPartPaths);
    const needsModel = creatorTab && (creatorTab === "map" || STAGE_TABS.includes(creatorTab)) && agentMode === "agent";
    const snapshot = needsModel
      ? Promise.resolve().then(() => editorAgent.current?.("agent.stage_snapshot", { editor: creatorTab })).catch(() => undefined)
      : undefined;
    const releaseDraftReferences = () => {
      if (!picksOverride) setAttachedPicks(prev => prev === picks ? [] : prev);
      if (!filesOverride) setMentionedFiles(prev => prev === files ? [] : prev);
    };
    const queued = sendingRef.current;
    const validSnapshot = (result: Awaited<typeof snapshot>) => {
      if (!needsModel || (result?.ok && result.project === projectId && result.session === sessionId)) return true;
      showToast("未发送 · " + (result?.error || "工作台尚未就绪或目标已切换，请核对后重试。"));
      return false;
    };

    // Capture the original selection, model and editor revision even for queued turns.
    const send = async () => {
      clearReconnectTimers();
      lastStreamSeqRef.current = 0;
      needsAttachRef.current = false;
      reconnectGraceRef.current = createReconnectGraceState(0);
      activeExecOutputRef.current = "";
      currentRequest.current = requestId;
      setRuntimeProgress("");
      sendingRef.current = true;
      userLeftWorkbenchRef.current = false;
      markTurnStart(requestId, { sessionId, projectId });
      setSending(true);
      setTurnPhase("sending");
      setTurnMeta(null);
      setModelRuntimeState(createInitialModelTurnLiveState());
      if (typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
        window.requestAnimationFrame(() => markSendingPainted(requestId));
      } else {
        markSendingPainted(requestId);
      }
      setLiveIntentResolution(null);
      if (maximizeWorkbench) setMaximizeWorkbench(false);
      liveBuild.current = null;
      const optimistic: ChatMessage = {
        id: "local_" + requestId, session_id: sessionId, role: "user", content: text,
        tool_events: [], pick_ids: pickIds, picks: picks.map(p => p.pick),
        meta: { focusedPartPaths, mentionedFiles: files, accessMode: agentMode },
        created_at: new Date().toISOString(),
      };
      const modelContext = await snapshot;
      if (sessionId !== activeSessionIdRef.current || projectId !== activeProjectIdRef.current ||
          currentRequest.current !== requestId) return false;
      if (!validSnapshot(modelContext)) {
        resetLiveState();
        return false;
      }
      if (!queued) releaseDraftReferences();
      if (!options?.hideUserBubble) {
        setMessages(prev => [...prev, optimistic]);
      }
      const mc = (modelContext || {}) as Record<string, any>;
      const toStrList = (v: unknown): string[] =>
        Array.isArray(v)
          ? [...new Set(v.map((x) => String(x || "").trim()).filter(Boolean))]
          : [];
      const previewOnly = agentMode === "plan" || Boolean(mc.previewOnly ?? mc.preview_only ?? false);
      const lockedObjects = toStrList(mc.lockedObjects ?? mc.locked_objects);
      const lockedPartPaths = toStrList(mc.lockedPartPaths ?? mc.locked_part_paths);
      const editableFields = toStrList(mc.editableFields ?? mc.editable_fields);
      const payload = {
        request_id: requestId,
        session_id: sessionId,
        project_id: projectId,
        model_context: modelContext,
        preview_only: previewOnly,
        ...(options?.hideUserBubble ? { hide_user_message: true } : {}),
        ...(lockedObjects.length > 0 ? { locked_objects: lockedObjects } : {}),
        ...(lockedPartPaths.length > 0 ? { locked_part_paths: lockedPartPaths } : {}),
        ...(editableFields.length > 0 ? { editable_fields: editableFields } : {}),
        message: text,
        pick_ids: pickIds,
        focused_part_paths: focusedPartPaths,
        mentioned_files: files,
        mode: agentMode,
        speed: featureBuild ? "continuous" : workflowSpeed,
        workflow_domain: "auto",
        feature_build: featureBuild,
        provider: engine.provider,
        model: engine.model || "",
        effort: resolveRequestEffort(engine.provider, engine.model || "", engine.effort),
      };
      await sendChat(payload);
      return true;
    };
    if (queued) {
      const original = currentRequest.current;
      const modelContext = await snapshot;
      if (sessionId !== activeSessionIdRef.current || projectId !== activeProjectIdRef.current ||
          currentRequest.current !== original || !validSnapshot(modelContext)) return false;
      releaseDraftReferences();
      setQueuedPrompts(prev => [...prev, { text, sessionId, projectId, send }]);
      showToast("当前任务执行中，已加入待发送队列");
      return true;
    }
    return send();
  };

  const patchBoundReceipt = (source: OperationReceipt, change: (r: OperationReceipt) => OperationReceipt) => {
    const matches = (r?: OperationReceipt | null): r is OperationReceipt =>
      !!r && r.operationId === source.operationId && r.turnId === source.turnId &&
      r.projectId === source.projectId && r.sessionId === source.sessionId;
    setMessages(prev => prev.map(m => {
      const current = m.meta?.operationReceipt ?? m.meta?.workflow?.operationReceipt;
      if (!matches(current)) return m;
      const next = change(current);
      const wf = m.meta?.workflow;
      return { ...m, meta: {
        ...m.meta, operationReceipt: next,
        workflow: wf && { ...wf, operationReceipt: next, conflictDiagnostics: next.conflictDiagnostics,
          undoable: next.undoable, hostSummary: next.hostSummary },
      } };
    }));
    setLiveIntentResolution(prev => matches(prev?.operationReceipt)
      ? { ...prev, operationReceipt: change(prev.operationReceipt) } : prev);
    setVoiceIntentResolution(prev => matches(prev?.operationReceipt)
      ? { ...prev, operationReceipt: change(prev.operationReceipt) } : prev);
  };

  const executeConflictRecovery = async (receipt: OperationReceipt, mode: "preview" | "apply" | "keep") => {
    const diag = receipt.conflictDiagnostics;
    if (!diag || diag.userDecision === "applied" || diag.userDecision === "keep_current") return;
    const { sessionId, projectId } = receipt;
    const current = () => projectId === activeProjectIdRef.current && sessionId === activeSessionIdRef.current;
    if (!current()) return;
    const operationId = diag.operationId;
    const lock = "recovery:" + operationId;
    if (pendingUndo.current.has(lock)) return;
    if (mode === "keep") {
      patchBoundReceipt(receipt, r => ({ ...r, hostSummary: "已保留当前版本。",
        conflictDiagnostics: { ...diag, userDecision: "keep_current", recoveryPlanId: undefined, notice: undefined } }));
      return;
    }
    if (!operationId || !diag.partialRecoveryEligible || sendingRef.current || agentMode !== "agent") {
      showToast("请在当前任务结束后切换到 Agent 模式，再查看恢复方案。", true);
      return;
    }
    if (mode === "apply" && (!diag.recoveryPlanId || !diag.proposedDiffPreview ||
        diag.userDecision !== "preview_requested")) return;
    pendingUndo.current.add(lock);
    try {
      const result = await api.recoverOperation({
        projectId, sessionId, operationId, mode,
        ...(mode === "apply" ? { recoveryPlanId: diag.recoveryPlanId, confirmed: true as const } : {}),
      });
      if (!current()) return;
      if (mode === "preview" && result.ok && result.verified && result.mutated === false &&
          result.sourceOperationId === operationId && result.requiresUserConfirmation &&
          result.recoveryPlanId && result.diffPreview?.trim()) {
        patchBoundReceipt(receipt, r => ({ ...r, conflictDiagnostics: {
          ...diag, recoveryPlanId: result.recoveryPlanId, proposedDiffPreview: result.diffPreview,
          preservedManualEdits: result.preservedManualEdits, userDecision: "preview_requested",
          expiresAt: result.expiresAt, notice: undefined,
        } }));
        return;
      }
      const message = result.systemMessage;
      if (mode === "apply" && result.ok && result.verified && result.mutated &&
          result.compensatesOperationId === operationId && result.operationReceipt?.undoable &&
          message?.session_id === sessionId) {
        patchBoundReceipt(receipt, r => ({ ...r, hostSummary: "已局部恢复，保留了其他修改。",
          conflictDiagnostics: { ...diag, userDecision: "applied", recoveryPlanId: undefined, notice: undefined } }));
        // The durable compensation has its own receipt. Retire only the matching transient notices.
        const replaced = (r?: OperationReceipt | null) => r?.projectId === projectId &&
          r.sessionId === sessionId && r.turnId === receipt.turnId && r.operationId === receipt.operationId;
        setLiveIntentResolution(prev => replaced(prev?.operationReceipt) ? null : prev);
        setVoiceIntentResolution(prev => replaced(prev?.operationReceipt) ? null : prev);
        setMessages(prev => prev.some(m => m.id === message.id) ? prev : [...prev, message]);
        refreshWorkspaceAfterRestore();
        showToast("局部恢复已完成，可在新回执中撤回");
        return;
      }
      const notice = result.code === "recovery_base_version_changed" ? "预览后文件又有修改。请重新查看差异。"
        : result.code === "recovery_plan_expired" ? "预览已过期，请重新查看差异。"
        : result.error || "没有收到完整恢复回执，请重新核对文件。";
      patchBoundReceipt(receipt, r => ({ ...r, conflictDiagnostics: {
        ...diag, ...result.conflictDiagnostics, recoveryPlanId: undefined, userDecision: undefined, notice,
      } }));
      showToast(notice, true);
    } catch {
      if (current()) {
        patchBoundReceipt(receipt, r => ({ ...r, conflictDiagnostics: {
          ...diag, recoveryPlanId: undefined, userDecision: undefined, notice: "未收到恢复结果，请先核对文件和操作记录。",
        } }));
        showToast("恢复结果尚未确认，请先核对文件。", true);
      }
    } finally {
      pendingUndo.current.delete(lock);
    }
  };

  const executeReceiptUndo = async (
    resolution: Partial<IntentResolution> | null | undefined,
    receiptArg?: OperationReceipt | null,
    undoOpts?: { scope?: "turn" | "operation"; operationId?: string }
  ) => {
    const receipt = receiptArg ?? resolution?.operationReceipt ?? null;
    if (!receipt || !canUndoReceipt(receipt)) {
      showToast("本轮尚未产生可撤回的已提交修改");
      return;
    }
    if (receipt.projectId && activeProjectIdRef.current && receipt.projectId !== activeProjectIdRef.current) {
      showToast("撤回句柄与当前项目不匹配，已阻止误撤");
      return;
    }
    if (receipt.sessionId && activeSessionIdRef.current && receipt.sessionId !== activeSessionIdRef.current) {
      showToast("撤回句柄与当前会话不匹配，已阻止误撤");
      return;
    }
    const cpId = String(receipt.checkpointId || "").trim();
    const hasToken = Boolean(String(receipt.undoToken || "").trim());
    if (!cpId && !hasToken) {
      showToast("本轮缺少绑定撤回句柄，无法执行一键撤回");
      return;
    }
    if (receipt.undoKind === "runtime") {
      const { projectId, sessionId, undoToken } = receipt;
      if (!undoToken || projectId !== activeProjectIdRef.current || sessionId !== activeSessionIdRef.current) {
        showToast("工程、会话或撤回凭据不匹配，已阻止撤回");
        return;
      }
      const reqOpId = undoOpts?.operationId ? String(undoOpts.operationId).trim() : undefined;
      const reqScope: "turn" | "operation" = undoOpts?.scope ?? (reqOpId ? "operation" : "turn");
      if (receipt.conflictDiagnostics && (!reqOpId || reqOpId === receipt.conflictDiagnostics.operationId)) {
        showToast("请先核对发生冲突的文件，其他改动可以单独撤回。", true);
        return;
      }
      const lockKey = reqOpId ? `${undoToken}:${reqOpId}` : undoToken;
      if (pendingUndo.current.has(lockKey)) return;
      pendingUndo.current.add(lockKey);
      try {
        const result = await api.undoRuntime({
          sessionId,
          projectId,
          undoToken,
          scope: reqScope,
          ...(reqOpId ? { operationId: reqOpId } : {}),
        });
        const undoneIds = new Set<string>(
          result.undoneOperationIds || result.undone || (result.ok === true && reqOpId ? [reqOpId] : [])
        );
        const remainingCount = result.remainingCount ?? result.remainingOperationIds?.length ?? 0;
        const patchReceiptPartial = (r: OperationReceipt): OperationReceipt => {
          const nextRecoveries = (r.recoveries || []).map(item =>
            item.kind === "undo" && item.operationId && undoneIds.has(item.operationId)
              ? { ...item, undoable: false, undone: true }
              : item
          );
          const stillUndoable = remainingCount > 0;
          return {
            ...r,
            undoable: stillUndoable,
            undoToken: stillUndoable ? undoToken : null,
            undoKind: stillUndoable ? "runtime" : "none",
            partialUndo: stillUndoable,
            remainingCount,
            undoneOperationIds: Array.from(new Set([...(r.undoneOperationIds || []), ...undoneIds])),
            recoveries: nextRecoveries,
            hostSummary: result.summary || result.error || r.hostSummary,
          };
        };
        if (sessionId !== activeSessionIdRef.current || projectId !== activeProjectIdRef.current) return;
        if (result.ok !== true) {
          const formatted = formatUndoConflict({
            code: (result as any).code,
            error: result.error,
            summary: result.summary,
            conflictDiagnostics: result.conflictDiagnostics,
            operationId: reqOpId || receipt.operationId,
            target: receipt.verifiedTargets?.[0],
          });
          const conflict = formatted.isConflict ? (result.conflictDiagnostics || formatted.diagnostics) : result.conflictDiagnostics;
          if (undoneIds.size || conflict) {
            patchBoundReceipt(receipt, current => {
              const r = undoneIds.size ? patchReceiptPartial(current) : current;
              if (!conflict) return r;
              return {
                ...r,
                undoable: false,
                conflictDiagnostics: conflict,
                recoveries: r.recoveries?.map(item => item.operationId === conflict.operationId
                  ? { ...item, undoable: false } : item),
                hostSummary: (undoneIds.size ? `已撤回 ${undoneIds.size} 项。` : "") + formatted.message,
              };
            });
            if (undoneIds.size) refreshWorkspaceAfterRestore();
          }
          showToast(formatted.isConflict ? formatted.message : (result.summary || result.error || "撤回未确认，请核对现场"), formatted.isConflict ? "error" : "warn");
          return;
        }
        const isPartial = Boolean(result.partialUndo && remainingCount > 0);
        if (isPartial) {
          setLiveIntentResolution(prev =>
            prev?.operationReceipt?.undoToken === undoToken
              ? { ...prev, operationReceipt: patchReceiptPartial(prev.operationReceipt) }
              : prev
          );
          setVoiceIntentResolution(prev =>
            prev?.operationReceipt?.undoToken === undoToken
              ? { ...prev, operationReceipt: patchReceiptPartial(prev.operationReceipt) }
              : prev
          );
        } else {
          setLiveIntentResolution(prev => prev?.operationReceipt?.undoToken === undoToken ? null : prev);
          setVoiceIntentResolution(prev => prev?.operationReceipt?.undoToken === undoToken ? null : prev);
        }
        if (sessionId === activeSessionIdRef.current && projectId === activeProjectIdRef.current) {
          refreshWorkspaceAfterRestore();
          setMessages(prev => prev.map(m => {
            const source = receipt.recoverySource;
            const prior = m.meta?.operationReceipt ?? m.meta?.workflow?.operationReceipt;
            if (!isPartial && source && prior && prior.projectId === projectId && prior.sessionId === sessionId &&
                prior.turnId === source.turnId && prior.conflictDiagnostics?.operationId === source.operationId) {
              const updated = { ...prior, conflictDiagnostics: null, hostSummary: "局部恢复已撤回，文件回到恢复前的版本。",
                recoveries: prior.recoveries?.map(item => item.operationId === source.operationId && !item.undone
                  ? { ...item, undoable: true } : item) };
              const wf = m.meta?.workflow;
              return { ...m, meta: { ...m.meta, operationReceipt: updated, workflow: wf && {
                ...wf, operationReceipt: updated, conflictDiagnostics: null, hostSummary: updated.hostSummary,
              } } };
            }
            if (m.meta?.operationReceipt?.undoToken !== undoToken) return m;
            if (isPartial) {
              return {
                ...m,
                meta: {
                  ...m.meta,
                  workflow: m.meta.workflow
                    ? {
                        ...m.meta.workflow,
                        undoable: true,
                        hostSummary: result.summary || m.meta.workflow.hostSummary,
                      }
                    : m.meta.workflow,
                  operationReceipt: patchReceiptPartial(m.meta.operationReceipt),
                },
              };
            }
            return {
              ...m,
              meta: {
                ...m.meta,
                workflow: m.meta.workflow
                  ? {
                      ...m.meta.workflow,
                      status: "undone",
                      conversationStatus: "undone",
                      mutationStatus: "undone",
                      goalCoverage: "undone",
                      allGoalsVerified: false,
                      mutated: false,
                      undoable: false,
                      hostSummary: "已核对撤回本轮改动。",
                    }
                  : m.meta.workflow,
                operationReceipt: {
                  ...m.meta.operationReceipt,
                  status: "undone",
                  conversationStatus: "undone",
                  mutationStatus: "undone",
                  goalCoverage: "undone",
                  allGoalsVerified: false,
                  mutated: false,
                  undoable: false,
                  undoToken: null,
                  undoKind: "none",
                  hostSummary: "已核对撤回本轮改动。",
                },
              },
            };
          }));
        }
        showToast(result.summary || (isPartial ? "已撤回指定单步修改" : "已撤回本轮修改"));
      } catch (error: any) {
        const status = typeof error?.status === "number" ? error.status : undefined;
        const body = error?.body && typeof error.body === "object" ? error.body : null;
        const formatted = formatUndoConflict({
          status,
          code: body?.code,
          error: body?.error || (error?.message ? String(error.message) : undefined),
          detail: body?.detail,
          summary: body?.summary,
          conflictDiagnostics: body?.conflictDiagnostics || null,
          operationId: reqOpId || receipt.operationId,
          target: receipt.verifiedTargets?.[0],
        });
        if (formatted.isConflict && formatted.diagnostics && sessionId === activeSessionIdRef.current && projectId === activeProjectIdRef.current) {
          const conflict = formatted.diagnostics;
          patchBoundReceipt(receipt, current => ({
            ...current,
            undoable: false,
            conflictDiagnostics: conflict,
            recoveries: current.recoveries?.map(item =>
              !conflict.operationId || item.operationId === conflict.operationId
                ? { ...item, undoable: false }
                : item
            ),
            hostSummary: formatted.message,
          }));
          showToast(formatted.message, "error");
        } else {
          showToast(formatted.message || ("撤回未确认，请核对现场。" + String(error)), "warn");
        }
      } finally {
        pendingUndo.current.delete(lockKey);
      }
      return;
    }
    if (receipt.undoKind === "map_batch" && hasToken) {
      const batchId = receipt.undoToken!;
      if (!receipt.projectId || receipt.projectId !== activeProjectIdRef.current ||
          !receipt.sessionId || receipt.sessionId !== activeSessionIdRef.current) {
        showToast("当前项目或会话已切换，未撤销地图修改");
        return;
      }
      try {
        const result = await api.undoMapBatch(batchId, receipt.projectId);
        if (!result.ok || result.batchId !== batchId || !["undone", "already_undone"].includes(result.status || "")) {
          showToast(result.error || "地图撤销未确认，请检查现场");
          return;
        }
        setLiveIntentResolution(prev => prev?.operationReceipt?.operationId === receipt.operationId ? null : prev);
        showToast("已撤销并核对本批地图修改");
      } catch (error) {
        showToast(String(error));
      }
      return;
    }
    if (cpId && receipt.undoKind !== "workbench_undo") {
      try {
        const r = await restoreCheckpointWithLegacyConfirm(cpId, false);
        if (r?.cancelled) {
          showToast("已取消恢复本轮存档点");
          return;
        }
        if (!r || r.ok === false) {
          showToast(`撤回失败：${(r as any)?.error || r?.notes?.[0] || "恢复检查点失败"}`);
          return;
        }
        refreshWorkspaceAfterRestore();
        setLiveIntentResolution((prev) =>
          prev?.operationReceipt?.operationId === receipt.operationId ? null : prev
        );
        setVoiceIntentResolution((prev) =>
          prev?.operationReceipt?.operationId === receipt.operationId ? null : prev
        );
        showToast(r.notes?.[0] || "已一键撤回本轮修改");
        return;
      } catch (e: any) {
        showToast(`撤回失败：${e?.message || String(e)}`);
        return;
      }
    }
    if (receipt.undoKind === "workbench_undo" && hasToken) {
      window.dispatchEvent(
        new CustomEvent("gamecraft-workbench-undo", {
          detail: {
            operationId: receipt.operationId,
            turnId: receipt.turnId,
            undoToken: receipt.undoToken,
          },
        })
      );
      showToast("已发送本轮工作台撤回指令");
      return;
    }
    showToast("本轮缺少绑定撤回句柄，无法执行一键撤回");
  };

  const confirmPendingIntent = async (
    pendingOperationId: string,
    decision: "confirm" | "preserve" | "cancel",
    _targets: string[] = []
  ) => {
    if (!activeSession || !pendingOperationId) {
      showToast("缺少待确认操作标识，请重新发起请求");
      return;
    }
    const reqSessionId = activeSession.id;
    const reqProjectId = activeProjectId;
    const isRuntimeApproval = pendingOperationId.startsWith("appr_");
    if (decision === "cancel") {
      try {
        let receiptOut: OperationReceipt | null = null;
        if (isRuntimeApproval) {
          const resp = await fetch(`/api/agent/approvals/${encodeURIComponent(pendingOperationId)}/resolve`, {
            method: "POST",
            headers: getAuthHeaders({ "Content-Type": "application/json" }),
            body: JSON.stringify({
              sessionId: reqSessionId,
              projectId: reqProjectId,
              decision: "cancel",
            }),
          });
          const resData = await resp.json().catch(() => ({}));
          if (!resp.ok || resData?.ok === false) {
            showToast(resData?.detail || resData?.error || `取消审批失败（HTTP ${resp.status}）`);
            return;
          }
          receiptOut = resData?.operationReceipt ?? null;
        } else {
          const res = await api.confirmIntentOperation({
            pendingOperationId,
            decision: "cancel",
            sessionId: reqSessionId,
            projectId: reqProjectId,
          });
          receiptOut = res.operationReceipt ?? null;
        }
        setMessages((prev) =>
          prev.map((m) => {
            const rc = m.meta?.operationReceipt;
            const apId =
              rc?.pendingOperationId ||
              (typeof rc?.pendingApproval?.id === "string" ? rc.pendingApproval.id : "");
            if (apId !== pendingOperationId) return m;
            return {
              ...m,
              meta: {
                ...m.meta,
                workflow: m.meta?.workflow
                  ? {
                      ...m.meta.workflow,
                      status: "cancelled",
                      pendingApproval: m.meta.workflow.pendingApproval
                        ? { ...m.meta.workflow.pendingApproval, state: "cancelled" }
                        : m.meta.workflow.pendingApproval,
                    }
                  : m.meta?.workflow,
                operationReceipt: rc
                  ? {
                      ...rc,
                      status: "cancelled",
                      pendingApproval: rc.pendingApproval
                        ? { ...rc.pendingApproval, state: "cancelled" }
                        : rc.pendingApproval,
                    }
                  : rc,
              },
            };
          })
        );
        setLiveIntentResolution((prev) =>
          prev && (prev.pendingOperationId === pendingOperationId || prev.operationReceipt?.pendingOperationId === pendingOperationId)
            ? {
                ...prev,
                pendingOperationId: null,
                operationReceipt: receiptOut ?? {
                  operationId: prev.operationReceipt?.operationId || "",
                  turnId: prev.operationReceipt?.turnId || "",
                  projectId: reqProjectId,
                  sessionId: reqSessionId,
                  status: "cancelled",
                  mutated: false,
                  checkpointId: null,
                  undoToken: null,
                  undoKind: "none",
                },
              }
            : prev
        );
        showToast("已取消该待确认操作");
      } catch (e: any) {
        showToast(`取消失败：${e?.message || String(e)}`);
      }
      return;
    }
    if (sendingRef.current) {
      showToast("当前任务执行中，请稍后再确认");
      return;
    }
    const reqId = crypto.randomUUID();
    clearReconnectTimers();
    lastStreamSeqRef.current = 0;
    needsAttachRef.current = false;
    reconnectGraceRef.current = createReconnectGraceState(0);
    activeExecOutputRef.current = "";
    currentRequest.current = reqId;
    sendingRef.current = true;
    setSending(true);
    setTurnPhase("sending");
    setTurnMeta(null);
    setModelRuntimeState(createInitialModelTurnLiveState());
    setLiveText("");
    setLiveTools([]);
    setLiveStages([]);
    setLiveRoute(null);
    setLiveGate(null);
    setLiveCritic(null);
    setLiveSteers([]);

    const payload = {
      message: "",
      request_id: reqId,
      session_id: reqSessionId,
      pending_operation_id: pendingOperationId,
      ...(isRuntimeApproval ? { approval_id: pendingOperationId } : {}),
      confirmation_decision: decision,
      project_id: reqProjectId,
      mode: agentMode,
      speed: workflowSpeed,
      workflow_domain: "auto",
      provider: config?.engine.provider,
      model: config?.engine.model || "",
      effort: resolveRequestEffort(config?.engine.provider || "", config?.engine.model || "", config?.engine.effort),
    };

    await sendChat(payload);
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
    if (!activeSession || !sendingRef.current) return;
    const reqKey = currentRequest.current || "__active__";
    if (stopSentForRequestRef.current.has(reqKey)) return;
    stopSentForRequestRef.current.add(reqKey);
    if (stopSentForRequestRef.current.size > 40) {
      const first = stopSentForRequestRef.current.values().next().value;
      if (first) stopSentForRequestRef.current.delete(first);
    }
    setTurnPhase("stopping");
    setTurnMeta((prev) => ({ ...prev, stopping: true }));
    setModelRuntimeState((prev) => requestTurnCancel(prev));
    if (chatHttpOpRef.current) {
      chatHttpOpRef.current.cancel();
      chatHttpOpRef.current = null;
      setModelRuntimeState((prev) => markCancelStopped(prev, true));
    } else if (wsRef.current?.readyState === WebSocket.OPEN) {
      try {
        wsRef.current.send(JSON.stringify({ type: "cancel", request_id: currentRequest.current }));
        return;
      } catch {
        setModelRuntimeState((prev) => markCancelStopped(prev, false));
      }
    }
    finishChat({ type: "unknown", detail: "已停止等待，执行结果尚未确认，请核对已发出的修改。" },
      activeSession.id, activeProjectId);
  };

  const handleSteerLive = async (text: string) => {
    if (!activeSession || !text.trim()) return;
    if (attachedPicks.length || mentionedFiles.length) return dispatchTurn(text);
    const requestId = crypto.randomUUID();
    if (!chatHttpOpRef.current && wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(
        JSON.stringify({
          type: "steer",
          request_id: requestId,
          message: text,
          mode: agentMode,
          speed: workflowSpeed,
          provider: config?.engine.provider,
          model: config?.engine.model || "",
          effort: resolveRequestEffort(config?.engine.provider || "", config?.engine.model || "", config?.engine.effort),
        })
      );
      return;
    }
    try {
      await api.steerSession(activeSession.id, text, requestId);
      if (currentRequest.current) markSteerQueued(currentRequest.current);
      setLiveSteers((prev) => [
        ...prev,
        { id: requestId, text, state: "queued", queuedAtMs: performance.now() },
      ]);
      showToast("已收到调整，将在当前步骤应用");
    } catch (e: any) {
      showToast(`插话失败：${e?.message || String(e)}`, "error");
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
            showToast(`发现 GameCraft 新版本 v${fresh.checkResult.latestVersion}，点右上角更新`);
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

  const handleAttachSnapshotToComposer = async (snap: Snapshot) => {
    if (!snap?.id) return;
    try {
      const res = await api.pickSnapshot(snap.id, { u: 0.5, v: 0.5, box: [0.02, 0.02, 0.98, 0.98], radius: 14 });
      if (res.pick) {
        handleAttachPick({ pick: res.pick, focusedPartPaths: [] });
        showToast(`已引用实机画面「${snap.title || "当前快照"}」进输入框`);
        return;
      }
    } catch {}
    showToast("引用快照失败，请重新抓取实机画面");
  };

  const handleDropCanvasItem = async (item: GameCraftDragItem) => {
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

  const openSettingsTab = (tab: SettingsTab = "models") => {
    setSettingsInitTab(tab);
    setShowSettings(true);
  };

  const saveSelection = async (patch: Partial<EngineConfig>, success?: string) => {
    const previous = pendingEngine.current;
    const save = (async () => {
      if (previous) await previous;
      try {
        const next = await api.patchConfig({ engine: patch });
        if (!next?.engine || (patch.provider && patch.provider !== next.engine.provider) ||
            (patch.model && patch.model !== next.engine.model) || (patch.effort && patch.effort !== next.engine.effort)) return null;
        setConfig(prev => prev ? { ...prev, engine: next.engine } : next);
        const speed = next.engine.workflow?.defaultSpeed;
        if (speed === "auto" || speed === "fast" || speed === "continuous") setWorkflowSpeed(speed);
        return next.engine;
      } catch {
        return null;
      }
    })();
    pendingEngine.current = save;
    const confirmed = await save;
    if (pendingEngine.current === save) {
      pendingEngine.current = null;
      engineSaveFailed.current = !confirmed;
      if (!confirmed) showToast("模型设置保存失败，请重新选择后发送。", "error");
      else {
        if (success) showToast(success);
        refreshCatalog(false);
      }
    }
    return confirmed;
  };
  const handleSaveEngine = async (patch: Partial<EngineConfig>) => {
    if (!await saveSelection(patch)) throw new Error("模型设置未保存");
  };

  useEffect(() => {
    const prov = config?.engine.provider || "";
    const mdl = config?.engine.model || "";
    const curEff = config?.engine.effort || "";
    if (!prov || !mdl || modelCatalog.length === 0 || pendingEngine.current || engineSaveFailed.current) return;
    const spec = resolveModelEffortSpec(modelCatalog, prov, mdl);
    if (!spec.fixedEffort || spec.fixedEffort === curEff) return;
    const alignKey = `${prov}::${mdl}::${spec.fixedEffort}`;
    if (syncedFixedEffortKeyRef.current === alignKey) return;
    syncedFixedEffortKeyRef.current = alignKey;
    void saveSelection({ effort: spec.fixedEffort }).then(updated => {
      if (!updated) syncedFixedEffortKeyRef.current = "";
    });
  }, [modelCatalog, config?.engine.provider, config?.engine.model, config?.engine.effort]);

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
    if (res.ok && res.board && activeProjectIdRef.current === activeProjectId) {
      setGenexState((prev) => (prev ? { ...prev, board: res.board } : prev));
    }
  };

  const handleToggleBuildStep = async (stepId: string, curStatus: string) => {
    if (!activeProjectId || !stepId) return;
    const next = curStatus === "done" ? "in_progress" : "done";
    try {
      const res = await api.updateGenexBuildStep(activeProjectId, stepId, next);
      if (res.ok && res.builds && activeProjectIdRef.current === activeProjectId) {
        setGenexState((prev) => (prev ? { ...prev, builds: res.builds } : prev));
        setBuilds((prev) => ({ ...prev, steps: res.builds.steps, summary: res.builds.summary }));
      }
    } catch {}
  };

  const handleUploadImage = async (dataUrl: string, title = "粘贴参考图") => {
    if (!activeProjectId) return;
    const owner = uploadScope.current;
    owner.pending++;
    try {
      const res = await api.uploadPastedImage(activeProjectId, dataUrl, title);
      if (owner !== uploadScope.current) return;
      setSnapshots((prev) => [res.snapshot, ...prev]);
      setActiveSnapshot(res.snapshot);
      handleAttachPick({ pick: res.pick, focusedPartPaths: [] });
      showToast(`已附加图片：${title}`);
    } catch (e: any) {
      if (owner !== uploadScope.current) return;
      owner.failed = true;
      showToast(`图片附加失败：${e?.message || String(e)}`);
    } finally {
      owner.pending--;
    }
  };

  const fmtAttachBytes = (bytes: number) => {
    if (!Number.isFinite(bytes) || bytes <= 0) return "";
    if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
    if (bytes >= 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
    return `${bytes} B`;
  };

  const handleUploadAttachment = async (file: File): Promise<string | null> => {
    if (!activeProjectId) {
      showToast("请先选择或创建工程后再附加文件", "warn");
      return null;
    }
    const owner = uploadScope.current;
    owner.pending++;
    try {
      const res = await api.uploadAttachment(activeProjectId, file);
      if (owner !== uploadScope.current) return null;
      if (res?.path) {
        handleAddMentionFile(res.path);
        const sz = fmtAttachBytes(res.bytes);
        showToast(`已附加文件：@${res.name}${sz ? `（${sz}）` : ""}`);
        return res.path;
      }
      return null;
    } catch (e: any) {
      if (owner !== uploadScope.current) return null;
      owner.failed = true;
      showToast(`文件附加失败：${e?.message || String(e)}`, "error");
      return null;
    } finally {
      owner.pending--;
    }
  };

  const handleImportAttachmentPath = async (sourcePath: string): Promise<string | null> => {
    if (!activeProjectId) {
      showToast("请先选择或创建工程后再附加文件", "warn");
      return null;
    }
    const owner = uploadScope.current;
    owner.pending++;
    try {
      const res = await api.importAttachment(activeProjectId, sourcePath);
      if (owner !== uploadScope.current) return null;
      if (res?.path) {
        handleAddMentionFile(res.path);
        const sz = fmtAttachBytes(res.bytes);
        showToast(`已附加文件：@${res.name}${sz ? `（${sz}）` : ""}`);
        return res.path;
      }
      return null;
    } catch (e: any) {
      if (owner !== uploadScope.current) return null;
      owner.failed = true;
      showToast(`文件导入失败：${e?.message || String(e)}`, "error");
      return null;
    } finally {
      owner.pending--;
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
    if ((!isFramelessWin && !isMacUnifiedWin) || e.button !== 0 || e.detail >= 2) return;
    if ((e.target as HTMLElement).closest("button, input, select, .popover-wrap, .status-pill, .di-anchor, .di-shell, .di-satellite, .tb-brand-pop, .brand-menu-trigger, .tb-right-tabs")) return;
    if (winMaximized) setWinMaximized(false);
    pyApi()?.start_drag?.();
  };

  const handleTopbarDoubleClick = (e: React.MouseEvent<HTMLElement>) => {
    if (!isFramelessWin && !isMacUnifiedWin) return;
    if ((e.target as HTMLElement).closest("button, input, select, .popover-wrap, .status-pill, .di-anchor, .di-shell, .di-satellite, .tb-brand-pop, .brand-menu-trigger, .tb-right-tabs")) return;
    pyApi()?.toggle_maximize?.().then((v: boolean) => setWinMaximized(Boolean(v))).catch(() => {});
  };

  const handleStopAllOps = async () => {
    if (sending) handleStopTurn();
    try {
      await api.cancelAllOps({ stop_workers: true, stop_playtest: studioStatus.connected });
      refreshWorkers(activeProjectId);
      api.getUpdaterStatus().then(setUpdaterState).catch(() => {});
      showToast("已手动停止全部进行中的任务");
    } catch {}
  };

  const handleQuickPlaytestFromIsland = () => {
    navigateWorkbench("spatial");
    api
      .verifyGameplay({
        project_id: activeProjectId,
        test_goal: "灵动岛一键 Playtest 玩法验收",
        capture_motion: true,
        stop_after: true,
      })
      .then((res) => {
        setSnapshots((prev) => [res.anim, res.sheet, ...prev.filter((s) => s.id !== res.anim.id && s.id !== res.sheet.id)]);
        setActiveSnapshot(res.anim);
        showToast(res.passed ? "Playtest 检验通过（0 报错）" : `检测到 ${res.errors.length} 处报错`);
      })
      .catch((e) => showToast(`Playtest 检验失败：${e?.message || String(e)}`));
  };

  const lazyPaneFallback = (
    <div style={{ flex: 1, padding: 20, display: "grid", alignContent: "center", justifyItems: "center", color: "var(--ink-2)", fontSize: 12.5 }}>
      正在加载面板…
    </div>
  );

  return (
    <div className={`app-shell ${isMacUnifiedWin ? "mac-unified-shell" : ""}`}>
      {/* Minimal Quiet Integrated Title Bar */}
      <header
        className={`topbar minimal ${sidebarOpen ? "has-sidebar" : ""} ${rightPaneCollapsed ? "right-collapsed" : ""}`}
        style={!isFramelessWin && !isMacUnifiedWin ? { paddingRight: 10 } : undefined}
        onMouseDown={handleTopbarMouseDown}
        onDoubleClick={handleTopbarDoubleClick}
      >
        <div className="topbar-left">
          {/* Fixed Window/Sidebar Corner Anchor — expands cleanly to 228px with Sidebar to push Chat tools in lockstep */}
          <div className={`tb-corner-slot ${sidebarOpen ? "is-sidebar-open" : ""}`}>
            <div className="popover-wrap" ref={brandMenuRef}>
            <button
              type="button"
              className={`brand-menu-trigger ${showBrandMenu ? "open" : ""}`}
              onClick={() => {
                setShowBrandMenu((v) => !v);
                setShowAdvancedStatus(false);
                setShowProxyPopover(false);
                setShowMcpPopover(false);
                setShowFleetPopover(false);
                setShowUsagePopover(false);
              }}
              title="GameCraft 主菜单"
              aria-label="GameCraft 主菜单"
              aria-expanded={showBrandMenu}
            >
              <GameCraftMark size={16} />
              <ChevronDown size={11} className="brand-menu-caret" />
            </button>

            {showBrandMenu && (
              <div className="tb-brand-pop" onMouseDown={(e) => e.stopPropagation()}>
                <div className="tb-brand-head">
                  <GameCraftMark size={15} />
                  <span className="tb-brand-name">GameCraft</span>
                  <span className="tb-brand-ver mono">
                    v{updaterState?.currentVersion || "1.0.7"}
                  </span>
                </div>

                <div className="tb-overview-section">
                  <button
                    type="button"
                    className="tb-overview-row"
                    onClick={() => {
                      setShowBrandMenu(false);
                      handleCreateSession();
                    }}
                  >
                    <Plus size={13} />
                    <span>新建对话</span>
                    <span className="tb-overview-meta mono">Ctrl+N</span>
                  </button>
                  <button
                    type="button"
                    className="tb-overview-row"
                    onClick={() => {
                      setShowBrandMenu(false);
                      setCmdOpen(true);
                    }}
                  >
                    <Search size={13} />
                    <span>命令面板</span>
                    <span className="tb-overview-meta mono">Ctrl+K</span>
                  </button>
                  <button
                    type="button"
                    className="tb-overview-row"
                    onClick={() => {
                      setShowBrandMenu(false);
                      openSettingsTab("workspaces");
                    }}
                  >
                    <FolderGit2 size={13} />
                    <span>管理项目工作区</span>
                  </button>
                </div>

                <div className="tb-overview-divider" />

                <div className="tb-overview-section">
                  <button
                    type="button"
                    className="tb-overview-row"
                    onClick={() => {
                      setShowBrandMenu(false);
                      setSidebarOpen((s) => !s);
                    }}
                  >
                    <PanelToggleIcon side="left" filled={sidebarOpen} size={13} />
                    <span>{sidebarOpen ? "收起会话侧栏" : "展开会话侧栏"}</span>
                    <span className="tb-overview-meta mono">Ctrl+B</span>
                  </button>
                  <button
                    type="button"
                    className="tb-overview-row"
                    onClick={() => {
                      setShowBrandMenu(false);
                      setRightCollapsedSmooth(!rightPaneCollapsed);
                    }}
                  >
                    <PanelToggleIcon side="right" filled={!rightPaneCollapsed} size={13} />
                    <span>{rightPaneCollapsed ? "展开右侧画布" : "收起右侧画布"}</span>
                    <span className="tb-overview-meta mono">Ctrl+]</span>
                  </button>
                  {typeof pyApi()?.hide_to_tray === "function" && (
                    <button
                      type="button"
                      className="tb-overview-row"
                      onClick={() => {
                        setShowBrandMenu(false);
                        pyApi()?.hide_to_tray?.();
                      }}
                    >
                      <Minus size={13} />
                      <span>隐藏到后台托盘</span>
                    </button>
                  )}
                </div>

                <div className="tb-overview-divider" />

                <div className="tb-overview-section">
                  <button
                    type="button"
                    className="tb-overview-row"
                    onClick={() => {
                      setShowBrandMenu(false);
                      openSettingsTab("models");
                    }}
                  >
                    <Settings size={13} />
                    <span>偏好设置与模型通道</span>
                  </button>
                  <button
                    type="button"
                    className="tb-overview-row"
                    onClick={() => {
                      setShowBrandMenu(false);
                      openSettingsTab("shortcuts");
                    }}
                  >
                    <Keyboard size={13} />
                    <span>快捷键一览</span>
                  </button>
                  <button
                    type="button"
                    className="tb-overview-row"
                    onClick={() => {
                      setShowBrandMenu(false);
                      openSettingsTab("general");
                    }}
                  >
                    <RefreshCw size={13} />
                    <span>检查更新</span>
                    {updaterState?.checkResult?.hasUpdate && (
                      <span className="tb-overview-meta mono" style={{ color: "var(--green)" }}>
                        v{updaterState.checkResult.latestVersion}
                      </span>
                    )}
                  </button>
                  <button
                    type="button"
                    className="tb-overview-row"
                    onClick={() => {
                      setShowBrandMenu(false);
                      window.location.reload();
                    }}
                  >
                    <RefreshCw size={13} />
                    <span>重新加载界面</span>
                  </button>
                  {typeof pyApi()?.close === "function" && (
                    <button
                      type="button"
                      className="tb-overview-row danger"
                      onClick={() => {
                        setShowBrandMenu(false);
                        pyApi()?.close?.();
                      }}
                    >
                      <LogOut size={13} />
                      <span>退出 GameCraft</span>
                    </button>
                  )}
                </div>
              </div>
            )}
          </div>

          <button
            className={`btn btn-ghost btn-icon sm panel-toggle-btn ${sidebarOpen ? "is-open" : ""}`}
            onClick={() => setSidebarOpen((s) => !s)}
            title={sidebarOpen ? "收起会话侧栏 (Ctrl+B)" : "展开会话侧栏 (Ctrl+B)"}
          >
            <PanelToggleIcon side="left" filled={sidebarOpen} size={15} />
          </button>
          </div>

          {/* Chat-Pane Top-Left Tools — pushed/pulled in 1:1 lockstep with Chat Window, collapses when Chat is hidden */}
          <div
            className={`tb-chat-tools-clip ${maximizeWorkbench ? "is-hidden" : ""}`}
            aria-hidden={maximizeWorkbench}
          >
            <div className="tb-chat-tools-inner">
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

              {leftViewMode === "unified" && activeSession?.title && (
                <span className="tb-session-crumb" title={activeSession.title}>
                  <span className="slash-sep">/</span>
                  <span className="tb-session-name">{activeSession.title}</span>
                </span>
              )}

              {leftViewMode === "unified" && (
                <button
                  type="button"
                  className="btn btn-ghost btn-icon sm"
                  onClick={handleCreateSession}
                  title="新建对话 (Ctrl+N)"
                >
                  <Plus size={14} />
                </button>
              )}
            </div>
          </div>
        </div>

        {/* Center: Floating Apple-Style Liquid-Morph Dynamic Island + Center Sub-Popovers */}
        <div className="topbar-center">
          <DynamicIsland
            runtimeProgress={turnPhase === "stopping" ? "正在停止" : turnPhase === "tool_running" ? "正在执行" : runtimeProgress || "等待模型"}
            open={showAdvancedStatus}
            creatorOpen={!!creatorTab}
            onOpenCreator={() => showCreator(creatorTab ?? platformMeta.defaultCreatorTab)}
            onOpenEvolution={() => {
              setShowAdvancedStatus(false);
              setShowSettings(false);
              setShowEvolutionConsole(true);
            }}
            onToggle={() => {
              setShowAdvancedStatus((v) => !v);
              setShowProxyPopover(false);
              setShowMcpPopover(false);
              setShowFleetPopover(false);
              setShowUsagePopover(false);
              setShowBrandMenu(false);
            }}
            onClose={() => setShowAdvancedStatus(false)}
            sending={sending}
            workingCount={workingCount}
            needsYouCount={needsYouCount}
            workersTotal={workers.length}
            liveActivityState={(() => {
              if (modelRuntimeState?.connectionState === "reconnecting") return "reconnecting" as JarvisMorphState;
              const runningTool = [...liveTools].reverse().find((t) => t.status === "running")?.tool?.toLowerCase() || "";
              if (runningTool) {
                if (/verify|qa|audit|capture|observe|preview|critic/.test(runningTool)) return "verifying" as JarvisMorphState;
                if (/sprite|sfx|model|effect|mesh|build|export|render/.test(runningTool)) return "building" as JarvisMorphState;
                if (/patch|edit|write|replace|create|undo|recover|plan|update/.test(runningTool)) return "editing" as JarvisMorphState;
                if (/exec|run|luau|mcp\.call/.test(runningTool)) return "running" as JarvisMorphState;
                if (/read|list|search|inspect|history|status|describe|load/.test(runningTool)) return "reading" as JarvisMorphState;
              }
              if (sending) return "thinking" as JarvisMorphState;
              if (workingCount > 0) return "building" as JarvisMorphState;
              if (needsYouCount > 0) return "attention" as JarvisMorphState;
              return "idle" as JarvisMorphState;
            })()}
            onStopAll={handleStopAllOps}
            studioConnected={platformMeta.isRoblox ? studioStatus.connected : false}
            studioLabel={platformMeta.isRoblox ? studioStatus.label : platformMeta.label}
            onRefreshStudio={() => {
              if (platformMeta.isRoblox) {
                refreshStudio();
                showToast("正在重新探测本机 Roblox Studio…");
              } else {
                showToast(`当前为 ${platformMeta.label} 工程，无需连接 Roblox Studio`);
              }
            }}
            proxyStatus={proxyStatus}
            onOpenProxy={() => setShowProxyPopover(true)}
            mcpStatus={mcpGatewayStatus}
            onOpenMcp={(tab) => {
              setMcpPopoverTab(tab || "gemini");
              setShowMcpPopover(true);
            }}
            cockpitAccounts={cockpitAccounts}
            onOpenCockpit={() => setShowCockpitPopover(true)}
            voiceStatus={voiceStatus}
            voiceLiveStatus={voiceLiveStatus}
            voiceLiveSuggestion={voiceLiveSuggestion}
            nativeVoice={nativeVoice}
            voiceIntentResolution={voiceIntentResolution}
            onDismissVoiceIntent={() => setVoiceIntentResolution(null)}
            onUndoLatestIntent={async () => {
              await executeReceiptUndo(voiceIntentResolution);
            }}
            onUpdateVoiceLiveConfig={async (patch) => {
              try {
                const next = await api.updateVoiceLiveConfig(patch);
                setVoiceLiveStatus(next);
              } catch (e: any) {
                showToast(`更新语音配置失败：${e?.message || String(e)}`);
              }
            }}
            onDownloadVoiceModels={async () => {
              try {
                await api.downloadVoiceModels();
                showToast("已开始后台下载 SenseVoice 双语识别 + Silero VAD + 3D-Speaker 声纹模型");
                api.getVoiceLiveStatus().then(setVoiceLiveStatus).catch(() => {});
              } catch (e: any) {
                showToast(`启动下载失败：${e?.message || String(e)}`);
              }
            }}
            onClearVoiceprint={async () => {
              try {
                await api.clearVoiceprint();
                showToast("已清除本机主人声纹");
                api.getVoiceLiveStatus().then(setVoiceLiveStatus).catch(() => {});
              } catch {}
            }}
            onAcceptVoiceSuggestion={async (id) => {
              try {
                setVoiceLiveSuggestion(null);
                const res = await api.acceptVoiceSuggestion(id);
                if (res?.spokenSummary) showToast(res.spokenSummary);
              } catch {}
            }}
            onDismissVoiceSuggestion={() => setVoiceLiveSuggestion(null)}
            onResolveVoiceApproval={async (approvalId, approved) => {
              try {
                const res = await api.resolveVoiceApproval(approvalId, approved);
                showToast(res?.spokenSummary || (approved ? "已放行语音任务" : "已拒绝语音任务"));
                api.getVoiceAgentStatus().then(setVoiceStatus).catch(() => {});
              } catch (e: any) {
                showToast(`处理失败：${e?.message || String(e)}`);
              }
            }}
            onCompleteVoiceHuman={async (actionId) => {
              try {
                await api.completeVoiceHumanAction(actionId, {
                  activeSnapshotId: activeSnapshot?.id || "",
                  attachedPicksCount: attachedPicks.length,
                });
                showToast("已交回给外部语音助手继续执行");
                api.getVoiceAgentStatus().then(setVoiceStatus).catch(() => {});
              } catch (e: any) {
                showToast(`交回失败：${e?.message || String(e)}`);
              }
            }}
            onSetVoicePolicy={async (pol: VoiceSafetyPolicy) => {
              try {
                const next = await api.setVoicePolicy(pol);
                setVoiceStatus((prev) => ({ ...(prev || {}), ...next, adapterKit: prev?.adapterKit }));
              } catch (e: any) {
                showToast(`切换策略失败：${e?.message || String(e)}`);
              }
            }}
            onDisconnectVoice={async () => {
              try {
                const next = await api.disconnectVoiceClient();
                setVoiceStatus((prev) => ({ ...(prev || {}), ...next, adapterKit: prev?.adapterKit }));
                showToast("已断开外部语音接管");
              } catch {}
            }}
            previewSnapshot={activeSnapshot || snapshots[0] || null}
            onOpenSnapshot={() => navigateWorkbench("spatial")}
            onQuickCapture={() => {
              navigateWorkbench("spatial");
              setCaptureTrigger((n) => n + 1);
            }}
            onQuickPlaytest={handleQuickPlaytestFromIsland}
            usageSnap={usageSnap}
            onOpenUsage={() => setShowUsagePopover(true)}
            drawerTab={drawerTab === "memory" ? null : drawerTab}
            diffCount={diffCount}
            builds={builds}
            onToggleDrawer={(tab) => {
              if (rightPaneCollapsed) setRightCollapsedSmooth(false);
              setDrawerTab((cur) => (cur === tab ? null : tab));
            }}
            onOpenWorkers={() => setShowFleetPopover(true)}
            onOpenCommandPalette={() => setCmdOpen(true)}
            onOpenSettings={(tab) => openSettingsTab(tab || "models")}
            leftViewMode={leftViewMode}
            onToggleWebCompanion={() => {
              if (leftViewMode === "gemini_web") handleSwitchToUnified();
              else handleSwitchToGeminiWeb();
            }}
            themePref={themePref}
            onChangeTheme={handleSaveTheme}
            updaterState={updaterState}
            canHideToTray={typeof pyApi()?.hide_to_tray === "function"}
            onHideToTray={() => pyApi()?.hide_to_tray?.()}
          />

          {/* Center-Anchored Island Sub-Popovers (Proxy / MCP / Workers / Quota) */}
          {showProxyPopover && (
            <ErrorBoundary scope="modal" label="代理面板" onReset={() => setShowProxyPopover(false)}>
              <Suspense fallback={null}>
                <ProxyNodePopover
                  proxyStatus={proxyStatus}
                  placement="island"
                  hideTrigger
                  open={showProxyPopover}
                  onToggle={() => {
                    setShowProxyPopover((v) => !v);
                    setShowMcpPopover(false);
                    setShowCockpitPopover(false);
                    setShowFleetPopover(false);
                    setShowUsagePopover(false);
                    setShowAdvancedStatus(false);
                    setShowBrandMenu(false);
                  }}
                  onClose={() => setShowProxyPopover(false)}
                  onRefreshStatus={refreshProxyStatus}
                  onSaveNetwork={handleSaveNetwork}
                  onOpenSettings={() => openSettingsTab("general")}
                  onToast={showToast}
                />
              </Suspense>
            </ErrorBoundary>
          )}

          {showMcpPopover && (
            <ErrorBoundary scope="modal" label="MCP 网关面板" onReset={() => setShowMcpPopover(false)}>
              <Suspense fallback={null}>
                <McpGatewayPopover
                  projectId={activeProjectId}
                  status={mcpGatewayStatus}
                  voiceStatus={voiceStatus}
                  initialTab={mcpPopoverTab}
                  placement="island"
                  hideTrigger
                  open={showMcpPopover}
                  onToggle={() => {
                    setShowMcpPopover((v) => !v);
                    setShowProxyPopover(false);
                    setShowCockpitPopover(false);
                    setShowFleetPopover(false);
                    setShowUsagePopover(false);
                    setShowAdvancedStatus(false);
                    setShowBrandMenu(false);
                  }}
                  onClose={() => setShowMcpPopover(false)}
                  onStatusChange={setMcpGatewayStatus}
                  onVoiceStatusChange={(next) => {
                    setVoiceStatus((prev) => ({
                      ...(prev || {}),
                      ...next,
                      adapterKit: next.adapterKit || prev?.adapterKit,
                    }));
                    if (next.activeProposal !== undefined) {
                      setActiveVoiceProposal(next.activeProposal || null);
                    }
                  }}
                  onToast={showToast}
                />
              </Suspense>
            </ErrorBoundary>
          )}

          {showCockpitPopover && (
            <ErrorBoundary scope="modal" label="账号切换面板" onReset={() => setShowCockpitPopover(false)}>
              <Suspense fallback={null}>
                <CockpitAccountPopover
                  status={cockpitAccounts}
                  placement="island"
                  hideTrigger
                  open={showCockpitPopover}
                  onToggle={() => {
                    setShowCockpitPopover((v) => !v);
                    setShowProxyPopover(false);
                    setShowMcpPopover(false);
                    setShowFleetPopover(false);
                    setShowUsagePopover(false);
                    setShowAdvancedStatus(false);
                    setShowBrandMenu(false);
                  }}
                  onClose={() => setShowCockpitPopover(false)}
                  onStatusChange={setCockpitAccounts}
                  onAfterSwitch={() => {
                    refreshUsage(true);
                    refreshCatalog(true);
                  }}
                  onToast={showToast}
                />
              </Suspense>
            </ErrorBoundary>
          )}

          {showFleetPopover && (
            <ErrorBoundary scope="modal" label="并发任务面板" onReset={() => setShowFleetPopover(false)}>
              <Suspense fallback={null}>
                <WorkerFleetPopover
              projectId={activeProjectId}
              workers={workers}
              needsYouCount={needsYouCount}
              workingCount={workingCount}
              open={showFleetPopover}
              direction="down"
              anchor="island"
              hideTrigger
              onToggle={() => setShowFleetPopover((v) => !v)}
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
              </Suspense>
            </ErrorBoundary>
          )}

          {showUsagePopover && (
            <div className="popover-wrap" ref={usagePopoverRef}>
              <div className="quota-popover island-center" onClick={(e) => e.stopPropagation()}>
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
                <div style={{ display: "flex", gap: 6 }}>
                  <button
                    className="btn btn-sm"
                    style={{ flex: 1, justifyContent: "center" }}
                    onClick={() => {
                      setShowUsagePopover(false);
                      setShowCockpitPopover(true);
                    }}
                  >
                    切换 AGY 账号
                  </button>
                  <button
                    className="btn btn-sm"
                    style={{ flex: 1, justifyContent: "center" }}
                    onClick={() => {
                      setShowUsagePopover(false);
                      setShowSettings(true);
                    }}
                  >
                    管理通道与设置
                  </button>
                </div>
              </div>
            </div>
          )}
        </div>

        {/* Right: Anchored Strictly Above Right Workbench Pane (Sliding Segmented Switch + Push/Pull Collapse Track) */}
        <div className="topbar-right">
          <div
            className={`tb-right-tools-clip ${rightPaneCollapsed ? "is-collapsed" : ""}`}
            aria-hidden={rightPaneCollapsed}
          >
            <div className="tb-right-tools-inner">
              <div className="tb-right-tabs" role="tablist" aria-label="右侧工作区视图">
                <span
                  className={`tb-rtab-thumb ${
                    drawerTab ? "is-hidden" : rightTab === "canvas" ? "pos-canvas" : "pos-spatial"
                  }`}
                  aria-hidden="true"
                />
                <button
                  type="button"
                  role="tab"
                  aria-selected={!drawerTab && rightTab === "spatial"}
                  className={`tb-rtab ${!drawerTab && rightTab === "spatial" ? "active" : ""}`}
                  onClick={() => {
                    if (creatorTab === "workbench") { setCreatorSplitLive(true); setCreatorLive(true); }
                    navigateWorkbench("spatial");
                  }}
                  title={platformMeta.spatialTabTitle}
                >
                  {platformMeta.isWebLike ? (
                    <><Gamepad2 size={12} /> {platformMeta.spatialTabLabel}</>
                  ) : (
                    <><Crosshair size={12} /> {platformMeta.spatialTabLabel}</>
                  )}
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={!drawerTab && rightTab === "canvas"}
                  className={`tb-rtab ${!drawerTab && rightTab === "canvas" ? "active" : ""}`}
                  onClick={() => {
                    setDrawerTab(null);
                    setRightTab("canvas");
                    if (creatorTab === "workbench") {
                      setCreatorSplitLive(false);
                      setModelChat(true);
                      setModelCanvasOnly(true);
                    }
                  }}
                  title="无限设计画布、3D 资产与实时调参台"
                >
                  <Palette size={12} /> 画布
                </button>
              </div>

              {drawerTab && (
                <button
                  type="button"
                  className="tb-drawer-pill"
                  onClick={() => setDrawerTab(null)}
                  title="关闭当前抽屉并返回实机/画布"
                >
                  <span>
                    {drawerTab === "diff"
                      ? `Diff${diffCount > 0 ? ` (${diffCount})` : ""}`
                      : drawerTab === "files"
                      ? "项目文件"
                      : drawerTab === "builds"
                      ? "构建清单"
                      : drawerTab === "memory"
                      ? "项目记忆"
                      : "运行记忆"}
                  </span>
                  <X size={11} />
                </button>
              )}

              <button
                type="button"
                className={`btn btn-ghost btn-icon sm ${drawerTab === "memory" ? "is-open" : ""}`}
                data-testid="topbar-btn-project-memory"
                onClick={() => {
                  if (rightPaneCollapsed) setRightCollapsedSmooth(false);
                  setDrawerTab((cur) => (cur === "memory" ? null : "memory"));
                }}
                title="项目记忆与会话摘要"
              >
                <Database size={14} />
              </button>

              <button
                className="btn btn-ghost btn-icon sm"
                onClick={() => {
                  setMaximizeWorkbench((m) => {
                    const next = !m;
                    if (next && rightPaneCollapsed) {
                      clearWbAnim();
                      setRightPaneCollapsed(false);
                      setWbPhase("open");
                      setWbOffscreen(false);
                    }
                    return next;
                  });
                }}
                title={maximizeWorkbench ? "恢复分栏视图 (Ctrl+\\)" : "最大化右侧空间画布 (Ctrl+\\)"}
              >
                {maximizeWorkbench ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
              </button>
            </div>
          </div>

          <button
            className={`btn btn-ghost btn-icon sm panel-toggle-btn ${!rightPaneCollapsed ? "is-open" : ""}`}
            onClick={() => setRightCollapsedSmooth(!rightPaneCollapsed)}
            title={rightPaneCollapsed ? "展开右侧实机与画布工作区 (Ctrl+])" : "收起右侧工作区 (Ctrl+])"}
          >
            <PanelToggleIcon side="right" filled={!rightPaneCollapsed} size={15} />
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

      {versionNotice && !versionNoticeDismissed && (
        <div
          role="status"
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: "12px",
            padding: "6px 14px",
            fontSize: "12px",
            background: "rgba(245, 158, 11, 0.14)",
            borderBottom: "1px solid rgba(245, 158, 11, 0.35)",
            color: "var(--text-primary, #f8fafc)",
          }}
        >
          <span>
            ⚠️ {versionNotice.diagnostic || `当前运行版本 ${versionNotice.running}，已安装版本 ${versionNotice.target}，建议保存后完全退出并重启 GameCraft。`}
          </span>
          <button
            type="button"
            onClick={() => setVersionNoticeDismissed(true)}
            aria-label="关闭版本提醒"
            style={{
              background: "transparent",
              border: "none",
              color: "inherit",
              cursor: "pointer",
              fontSize: "14px",
              lineHeight: 1,
              padding: "2px 6px",
            }}
          >
            ×
          </button>
        </div>
      )}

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

        <div className={creatorTab ? `ide-workspace-split has-creator ${modelChat && !creatorSplitLive ? "has-model-chat" : ""} ${STAGE_TABS.includes(creatorTab) && !creatorSplitLive ? "has-creator-stage" : ""}` : "ide-workspace-split"} ref={splitWrapRef}>
        {creatorTab && (
          <ErrorBoundary scope="pane" label="创作工作台" resetKey={`${activeProjectId}:${creatorTab}`} onReset={() => setCreatorTab(null)}>
          <Suspense fallback={<aside className="gc-creator">正在打开创作工作台…</aside>}>
            <CreatorWorkbenchPane studioEnabled={platformMeta.isRoblox} leaveGuardRef={editorLeaveGuard} key={JSON.stringify([activeProjectId, activeSession?.id])}
              project={activeProjectId} session={activeSession?.id} pick={creatorPick} tab={creatorTab} onTabChange={setCreatorTab}
              connected={platformMeta.isRoblox ? studioStatus.connected : false} live={platformMeta.isRoblox && liveVisible && rightTab === "spatial" && !rightPaneCollapsed}
              splitLive={creatorSplitLive}
              modelChat={modelChat && !creatorSplitLive}
              canvasOnly={creatorTab === "workbench" && modelCanvasOnly}
              onReturnToEditor={() => setModelCanvasOnly(false)}
              onToggleChat={!maximizeWorkbench && leftViewMode !== "gemini_web" ? () => {
                setModelChat(!modelChat || creatorSplitLive);
                setCreatorSplitLive(false);
              } : undefined}
              draftRequest={draftRequest}
              onDraftHandled={(d, result) => {
                setDraftRequest(current => current === d ? null : current);
                const waiter = draftRecoveryWaiterRef.current.get(d);
                if (waiter) {
                  draftRecoveryWaiterRef.current.delete(d);
                  waiter(result || { ok: false, draftId: d.draftId || "", errorCode: "cancelled", error: "草稿打开未确认" });
                }
              }}
              commandEvent={workbenchCmd} agentRef={editorAgent} workbenchActionRef={workbenchActionRef}
              agentJob={voiceStatus?.activeJobs?.find(job => job.editor === creatorTab && job.sessionId === activeSession?.id && job.projectId === activeProjectId)}
              onToggleSplitLive={() => setCreatorSplitLive((prev) => { const n = !prev; if (n) { navigateWorkbench("spatial"); setCreatorLive(true); } return n; })}
              onSendCommand={async (text) => {
                if (creatorTab && (creatorTab === "map" || STAGE_TABS.includes(creatorTab))) {
                  setModelChat(true);
                  setCreatorSplitLive(false);
                }
                if (sendingRef.current) await handleSteerLive(text);
                else await dispatchTurn(text);
                return "请在对话中查看后台进度";
              }}
              onLive={() => { navigateWorkbench("spatial"); setCreatorLive(true); void refreshStudio(true); }}
              onClose={() => { if (sendingRef.current) userLeftWorkbenchRef.current = true; setCreatorTab(null); setCreatorSplitLive(false); setModelChat(false); setDraftRequest(null); }} />
          </Suspense>
          </ErrorBoundary>
        )}
        {!maximizeWorkbench && (
          <>
            {leftViewMode === "gemini_web" ? (
              <ErrorBoundary scope="pane" label="Gemini 网页协作" resetKey={activeProjectId}>
              <Suspense fallback={lazyPaneFallback}>
              <GeminiWebPane
                widthPercent={wbPhase === "collapsed" ? 100 : chatWidthPct}
                rightCollapsed={rightPaneCollapsed}
                projectId={activeProjectId}
                activeSession={activeSession}
                mcpStatus={mcpGatewayStatus}
                overlayOpen={
                  !!choosing ||
                  showSettings ||
                  !!creatorTab ||
                  showEvolutionConsole ||
                  cmdOpen ||
                  showMapWizard ||
                  showMcpPopover ||
                  showProxyPopover ||
                  showCockpitPopover ||
                  showFleetPopover ||
                  showUsagePopover ||
                  showAdvancedStatus ||
                  showBrandMenu ||
                  sidebarOpen
                }
                lastStagedText={lastGeminiStagedText}
                onSwitchToUnified={handleSwitchToUnified}
                onExpandRight={() => setRightCollapsedSmooth(false)}
                onDropItemToGemini={handleDropCanvasItemToGemini}
                onSyncTextToGemini={() =>
                  handleSendToGeminiWeb({
                    note: "请接续当前项目进度并核对下一步任务",
                    copyMode: "text",
                    autoPaste: false,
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
                  setShowCockpitPopover(false);
                  setShowFleetPopover(false);
                  setShowUsagePopover(false);
                }}
                onToast={showToast}
              />
              </Suspense>
              </ErrorBoundary>
            ) : (
            <ErrorBoundary scope="pane" label="对话面板" resetKey={`${activeProjectId}:${activeSession?.id || ""}`}>
            <ChatPane
              projectId={activeProjectId}
              projectRoot={activeProjectObj?.root || ""}
              engineKind={activeProjectObj?.kind || "roblox"}
              platformLabel={platformMeta.label}
              onManageProjects={() => openSettingsTab("workspaces")}
              transferDraft={transferDraft}
              onDraftConsumed={() => setTransferDraft(null)}
              onChooseEngine={chooseEngine}
              assetCount={genexState?.project?.id === activeProjectId ? genexState.assetItems.length + (genexState.creations?.length || 0) : 0}
              onOpenAssets={!creatorTab ? openCanvasAssets : undefined}
              canCaptureStudio={platformMeta.isRoblox}
              widthPercent={rightPaneCollapsed ? 100 : chatWidthPct}
              rightCollapsed={rightPaneCollapsed}
              onExpandRight={() => setRightCollapsedSmooth(false)}
              activeSession={activeSession}
              messages={messages}
              modelCatalog={modelCatalog}
              loadingCatalog={loadingCatalog}
              provider={config?.engine.provider || "cli_agy"}
              model={config?.engine.model || ""}
              effort={(config?.engine.effort as EffortLevel) || "high"}
              mode={agentMode}
              speed={workflowSpeed}
              attachedPicks={attachedPicks}
              mentionedFiles={mentionedFiles}
              sending={sending}
              liveText={liveText}
              liveTools={liveTools}
              liveStages={liveStages}
              liveRoute={liveRoute}
              liveGate={liveGate}
              liveCritic={liveCritic}
              liveSteers={liveSteers}
              turnPhase={turnPhase}
              runtimeProgress={runtimeProgress}
              turnMeta={turnMeta}
              queuedPrompts={queuedPrompts.map(q => q.text)}
              onQueuePrompt={dispatchTurn}
              onSteerLive={handleSteerLive}
              onRemoveQueued={(idx) => setQueuedPrompts((prev) => prev.filter((_, i) => i !== idx))}
              onSelectModel={(p, m) => {
                const spec = resolveModelEffortSpec(modelCatalog, p, m);
                const curEff = (config?.engine.effort as EffortLevel) || "high";
                let nextEffort: EffortLevel | undefined;
                if (spec.supportsEffort && spec.options.length > 0) {
                  if (spec.fixedEffort) {
                    nextEffort = spec.fixedEffort;
                  } else if (!spec.options.some((o) => o.value === curEff)) {
                    nextEffort = spec.defaultEffort || spec.options[0].value;
                  }
                }
                const patch: Partial<EngineConfig> = { provider: p, model: m };
                if (nextEffort && nextEffort !== curEff) {
                  patch.effort = nextEffort;
                }
                void saveSelection(patch,
                  `已切换模型：${m}${
                    nextEffort && nextEffort !== curEff ? `（思考强度已同步为 ${nextEffort.toUpperCase()}）` : ""
                  }`
                );
              }}
              onRefreshCatalog={() => {
                refreshCatalog(true);
                showToast("正在刷新本机与外部模型目录…");
              }}
              onManageProviders={() => setShowSettings(true)}
              onChangeEffort={(eff) => {
                if (pendingEngine.current || engineSaveFailed.current) {
                  showToast("请先确认模型设置，再调整思考强度。", "warn");
                  return;
                }
                const curProvider = config?.engine.provider || "cli_agy";
                const curModel = config?.engine.model || "";
                const spec = resolveModelEffortSpec(modelCatalog, curProvider, curModel);
                const mappedModel = spec.effortModelMap?.[eff];
                if (mappedModel && mappedModel !== curModel) {
                  void saveSelection({ provider: curProvider, model: mappedModel, effort: eff }, `思考强度已切换为 ${eff.toUpperCase()}（模型：${mappedModel}）`);
                } else {
                  void saveSelection({ effort: eff }, `推理强度已调整为：${eff.toUpperCase()}`);
                }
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
                    : "已切为「快速」模式，保留当前模型和推理强度"
                );
              }}
              onRemovePick={(id) => setAttachedPicks((prev) => prev.filter((p) => p.pick.id !== id))}
              onAddMentionFile={handleAddMentionFile}
              onRemoveMentionFile={(fp) => setMentionedFiles((prev) => prev.filter((x) => x !== fp))}
              onDropCanvasItem={handleDropCanvasItem}
              onUploadImage={handleUploadImage}
              onUploadAttachment={handleUploadAttachment}
              onImportAttachmentPath={handleImportAttachmentPath}
              onOpenSnapshot={(snap) => {
                setActiveSnapshot(snap);
                navigateWorkbench("spatial");
              }}
              activeSnapshot={activeSnapshot}
              onAttachSnapshot={handleAttachSnapshotToComposer}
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
                  const next: WorkflowSpeed = workflowSpeed === "fast" ? "auto" : "fast";
                  setWorkflowSpeed(next);
                  showToast(
                    next === "auto"
                      ? "已切为「自动」智能分流模式"
                      : "已切为「快速」模式，保留当前模型和推理强度"
                  );
                } else if (action === "compact") {
                  if (activeSession) {
                    api.compactSession(activeSession.id)
                      .then(({ memory }) => {
                        setWorkflowRefreshTick((n) => n + 1);
                        showToast(memory.compactedNow ? "已整理早期对话，原始消息仍保留" : "暂无需要整理的早期对话");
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
                  if (prompt?.trim()) dispatchTurn(prompt);
                  else setDrawerTab("builds");
                } else if (action === "new") {
                  handleCreateSession();
                } else if (action === "status") {
                  if (platformMeta.isRoblox) {
                    refreshStudio();
                    showToast("正在重新探测 Roblox Studio…");
                  } else {
                    showToast(`当前为 ${platformMeta.label} 工程，无需连接 Roblox Studio`);
                  }
                } else if (action === "prompt" && prompt) {
                  dispatchTurn(prompt);
                }
              }}
              onSend={(text) => dispatchTurn(text)}
              onSendSilentChoice={(text) => dispatchTurn(text, undefined, undefined, undefined, { hideUserBubble: true })}
              onResumeTask={() =>
                dispatchTurn(
                  "请继续上次中断的任务，先核对当前状态，保留已经完成的改动，只处理尚未完成的部分。",
                  [],
                  [],
                  undefined,
                  { hideUserBubble: true }
                )
              }
              onRetryMessage={handleRetryMessage}
              onRestoreToComposer={handleRestoreToComposer}
              onInspectPick={(pick, focused) => {
                restorePickInViewport(pick, focused || [], true).catch(() => {});
              }}
              onStop={handleStopTurn}
              modelRuntimeState={modelRuntimeState}
              streamRequestId={currentRequest.current ?? undefined}
              liveIntentResolution={liveIntentResolution}
              onDismissIntentResolution={() => setLiveIntentResolution(null)}
              onUndoLatestIntent={async (receipt, opts) => {
                await executeReceiptUndo(liveIntentResolution, receipt, opts);
              }}
              onRecoverConflict={executeConflictRecovery}
              onConfirmPendingIntent={confirmPendingIntent}
              onUndoCheckpoint={async (cpId) => {
                try {
                  const res = await restoreCheckpointWithLegacyConfirm(cpId, false);
                  if (res?.cancelled) {
                    showToast("已取消恢复旧存档点");
                    return;
                  }
                  if (!res || res.ok === false) {
                    showToast(`撤回失败：${(res as any)?.error || res?.notes?.[0] || "恢复检查点失败"}`);
                    return;
                  }
                  refreshWorkspaceAfterRestore();
                  showToast(res.notes?.[0] || "已一键撤回本轮修改");
                } catch (e: any) {
                  showToast(`撤回失败：${e?.message || String(e)}`);
                }
              }}
              onSwitchToGeminiWeb={handleSwitchToGeminiWeb}
              onOpenFilePath={(fp) => {
                navigator.clipboard?.writeText(fp).catch(() => {});
                if (rightPaneCollapsed) setRightCollapsedSmooth(false);
                setDrawerTab("files");
                const base = fp.split(/[\\/]/).pop() || fp;
                showToast(`已打开文件面板并复制路径：${base}`);
              }}
              onInspectDeliverable3D={(d) => {
                if (d.primaryAsset && /\.(glb|gltf)$/i.test(d.primaryAsset)) {
                  setActive3dModelPath(d.primaryAsset);
                  setModelReloadTick((t) => t + 1);
                  setRightTab("canvas");
                  if (rightPaneCollapsed) setRightCollapsedSmooth(false);
                  showToast(`已打开 3D 旋转预览：${d.name}`);
                } else if (d.draftId) {
                  openChatDraft(d);
                } else if (d.primaryAsset) {
                  navigator.clipboard?.writeText(d.primaryAsset).catch(() => {});
                  if (rightPaneCollapsed) setRightCollapsedSmooth(false);
                  setDrawerTab("files");
                }
              }}
              onOpenDeliverableWorkbench={(d) => {
                if (d.draftId) {
                  openChatDraft(d);
                } else if (d.primaryAsset) {
                  showCreator("workbench");
                  showToast(`已打开建模工作台，可继续改款或精修：${d.name}`);
                }
              }}
              onPlaceDeliverableInStudio={(d) => {
                if (!platformMeta.isRoblox) {
                  showToast(`当前为 ${platformMeta.label} 工程，请先在建模工作台保存草稿或导出产物`);
                  return;
                }
                const ref = d.draftId
                  ? `草稿 ${d.draftId}`
                  : d.primaryAsset || d.name;
                dispatchTurn(`把刚才生成的「${d.name}」（${ref}）放到当前 Roblox Studio 场景中。`);
              }}
              onRefineDeliverable={(d) => {
                const ref = d.draftId ? `草稿 ${d.draftId}` : d.primaryAsset || d.name;
                dispatchTurn(`基于刚才生成的「${d.name}」（${ref}）继续改款或精修，保留当前可用预览。`);
              }}
              onExportDeliverable={(d) => {
                if (d.draftId) {
                  openChatDraft(d);
                  showToast(`请在建模工作台点击「导出往返包」导出 ${d.name}`);
                } else if (d.primaryAsset) {
                  navigator.clipboard?.writeText(d.primaryAsset).catch(() => {});
                  if (rightPaneCollapsed) setRightCollapsedSmooth(false);
                  setDrawerTab("files");
                  showToast(`已定位成品文件并复制路径：${d.primaryAsset}`);
                }
              }}
              onOpenSavedDraft={openChatDraft}
              onRetryDeliverableDisplay={retryBindDraft}
              onToast={showToast}
            />
            </ErrorBoundary>
            )}

            {wbPhase === "open" && (
              <div
                className={`split-handle ${draggingSplit ? "dragging" : ""}`}
                onMouseDown={() => setDraggingSplit(true)}
                title="左右拖拽调整分栏宽度"
              />
            )}
          </>
        )}

        {/* Column 3: Ultra-Minimal Right Workbench — ONLY 2 Main Tabs (实机 | 画布) + Slide-Over Drawer for Code/Diff/Builds */}
        <main
          ref={workbenchRef}
          className={`workbench-pane ${
            wbPhase === "collapsing" || wbPhase === "expanding"
              ? `is-gliding ${wbOffscreen ? "is-offscreen" : ""}`
              : wbPhase === "collapsed"
              ? "is-collapsed"
              : ""
          }`}
          style={
            wbPhase === "collapsing" || wbPhase === "expanding"
              ? { width: wbAnimWidth }
              : { position: "relative" }
          }
          aria-hidden={wbPhase === "collapsed"}
        >
          <div className="workbench-pop-inner">
          {drawerTab && (
            <div className="workbench-drawer-bar">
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
                <button className={drawerTab === "memory" ? "active" : ""} data-testid="drawer-tab-memory" onClick={() => setDrawerTab("memory")}>
                  记忆
                </button>
              </div>
              <button className="btn btn-ghost btn-icon sm" onClick={() => setDrawerTab(null)} title="关闭抽屉回到主视图">
                <X size={13} />
              </button>
            </div>
          )}

          {/* 2-Page Synchronized Horizontal Sliding Stage (实机 ↔ 画布) — keeps SpatialViewport & Canvas mounted so toolbars and views glide in lockstep with the top-right pill */}
          <div className="wb-slide-stage" style={{ display: drawerTab ? "none" : "block" }}>
            <div className={`wb-slide-track ${rightTab === "canvas" ? "pos-canvas" : "pos-spatial"}`}>
              <section
                className={`wb-slide-page wb-slide-spatial ${rightTab === "spatial" ? "is-active" : "is-inactive"}`}
                aria-hidden={rightTab !== "spatial"}
              >
                {isWebProject || (isMiniProject && miniLocalPreviewOpen) ? (
                  <WebGamePreviewPane
                    key={`${activeProjectId}:${platformMeta.kind}`}
                    projectId={activeProjectId}
                    projectName={activeProjectObj?.name}
                    webState={webPreviewState && (!webPreviewState.projectId || webPreviewState.projectId === activeProjectId) ? webPreviewState : null}
                    onStateChange={(next) => commitWebPreviewState(activeProjectId, next, false)}
                    onReturnToChat={() => {
                      const el = document.querySelector<HTMLTextAreaElement>(".chat-composer textarea, textarea");
                      el?.focus();
                    }}
                    onToast={showToast}
                    modalOpen={showSettings || !!choosing}
                  />
                ) : isMiniProject ? (
                  <MiniGameViewportPanel
                    platform={platformMeta}
                    projectId={activeProjectId}
                    projectName={activeProjectObj?.name}
                    onOpenWorkbench={() => showCreator("workbench")}
                    onOpenLocalPreview={() => setMiniLocalPreviewOpen(true)}
                    onReturnToChat={() => {
                      const el = document.querySelector<HTMLTextAreaElement>(".chat-composer textarea, textarea");
                      el?.focus();
                    }}
                  />
                ) : platformMeta.kind === "godot" ? (
                  <div className="web-preview-pane" data-testid="godot-viewport-panel" style={{ display: "grid", alignContent: "center", justifyItems: "center", padding: 24, gap: 10, textAlign: "center" }}>
                    <Gamepad2 size={32} />
                    <h3 style={{ margin: 0 }}>{activeProjectObj?.name || activeProjectId} · {platformMeta.label}</h3>
                    <p style={{ margin: 0, maxWidth: 420, fontSize: 12.5, opacity: 0.8 }}>
                      已就绪 Godot 4 工程目录（含 project.godot 与主场景），可在右侧工作台查看资产，或使用 Godot 编辑器与外部 MCP 桥接运行。
                    </p>
                    <button type="button" className="btn btn-primary sm" onClick={() => showCreator("workbench")}>
                      打开本地建模工作台
                    </button>
                  </div>
                ) : !platformMeta.isRoblox ? (
                  <div className="web-preview-pane" data-testid="unsupported-viewport-panel" style={{ display: "grid", alignContent: "center", justifyItems: "center", padding: 24, gap: 10, textAlign: "center" }}>
                    <h3>{platformMeta.label}</h3>
                    <p style={{ margin: 0, maxWidth: 420, fontSize: 12.5, opacity: 0.8 }}>
                      此工程类型暂不支持实时目标视口，仍可打开本地建模与材质工作台。
                    </p>
                    <button type="button" className="btn btn-primary sm" onClick={() => showCreator("workbench")}>
                      打开本地建模工作台
                    </button>
                  </div>
                ) : (
                <ErrorBoundary scope="pane" label="实机视口" resetKey={activeProjectId}>
                <Suspense fallback={lazyPaneFallback}>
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
              onEntityPicked={creatorTab ? (path) => {
                setCreatorPick({ path });
                if (creatorTab !== "workbench") setCreatorTab("entity");
              } : undefined}
              liveStreamMode={liveVisible}
              onToggleLiveStream={() => creatorTab ? setCreatorLive(!liveVisible) : setLiveStreamMode((v) => !v)}
              zenMode={maximizeWorkbench}
              onToggleZenMode={() => setMaximizeWorkbench((v) => !v)}
            />
                </Suspense>
                </ErrorBoundary>
                )}
              </section>

              <section
                className={`wb-slide-page wb-slide-canvas ${rightTab === "canvas" ? "is-active" : "is-inactive"}`}
                aria-hidden={rightTab !== "canvas"}
              >
                <ErrorBoundary scope="pane" label="画布工作区" resetKey={`${activeProjectId}:${canvasKind}:${active3dModelPath || ""}`}>
                <Suspense fallback={lazyPaneFallback}>
                <div
                  key={active3dModelPath ? `model3d:${active3dModelPath}` : `canvas:${canvasKind}`}
                  className="gc-stage-switch"
                >
                {active3dModelPath ? (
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
            ) : genexState && (!genexState.project || genexState.project.id === activeProjectId) ? (
              <BoardCanvasPane
                studioEnabled={platformMeta.isRoblox}
                key={activeProjectId}
                creations={genexState.creations}
                onOpenDraft={(draft) => {
                  if (!activeSession || activeSession.project_id !== activeProjectId || sendingRef.current) {
                    showToast("请在当前任务结束后打开模型草稿。", "warn");
                    return;
                  }
                  openChatDraft({ type: "model_3d", status: "ready", name: draft.name, draftId: draft.id,
                    draftVersionId: draft.version, projectId: activeProjectId, sessionId: activeSession.id });
                }}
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
                onSendToGeminiWeb={handleSendToGeminiWeb}
                onMentionFile={handleAddMentionFile}
                onToast={showToast}
              />
            ) : (
              <div style={{ flex: 1, padding: 20, display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(230px, 1fr))", gap: 16, alignContent: "start" }}>
                {[0, 1, 2, 3, 4, 5].map((n) => (
                  <div key={n} className="shimmer-box" style={{ height: 220, borderRadius: 10 }} />
                ))}
              </div>
            )}
                </div>
                </Suspense>
                </ErrorBoundary>
              </section>
            </div>
          </div>

          {drawerTab && (
          <div key={`drawer:${drawerTab}`} className="workbench-view-enter">
          <ErrorBoundary scope="pane" label="右侧抽屉" resetKey={`${activeProjectId}:${drawerTab}`} onReset={() => setDrawerTab(null)}>
          <Suspense fallback={lazyPaneFallback}>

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
              onSendPrompt={(prompt) => { void dispatchTurn(prompt); }}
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
                dispatchTurn(goal, undefined, mentionedFiles, { action: "plan_and_run", goal });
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
              onSendPrompt={(prompt) => { void dispatchTurn(prompt); }}
            />
          )}

          {drawerTab === "memory" && (
            <ProjectMemoryPanel
              projectId={activeProjectId}
              projectName={activeProjectObj?.name}
              sessionId={activeSession?.id}
              sessionMemory={sessionMemoryForPanel}
              referencedMemoryIds={(() => {
                const lastMsg = [...messages].reverse().find((m) => m.role === "assistant");
                const raw = (lastMsg?.meta as any)?.referencedMemoryIds || (lastMsg?.meta as any)?.workflow?.referencedMemoryIds;
                return Array.isArray(raw) ? raw.map(String) : [];
              })()}
              enabled={projectMemoryEnabled}
              scopeMode={projectMemoryScopeMode}
              settingsBusy={projectMemorySettingsBusy}
              settingsError={projectMemorySettingsError}
              onToggleEnabled={(next) => void updateHostProjectMemorySettings({ enabled: next, mode: next ? (projectMemoryScopeMode === "off" ? "on_demand" : projectMemoryScopeMode) : "off" })}
              onChangeScopeMode={(next) => void updateHostProjectMemorySettings({ mode: next, enabled: next !== "off" })}
              onSyncSettings={(s) => {
                setProjectMemoryEnabled(s.enabled);
                setProjectMemoryScopeMode(s.mode);
              }}
              onToast={showToast}
              onOpenFile={(relPath) => {
                setExternalFilePath(relPath);
                setDrawerTab("files");
              }}
              onOpenReceipt={() => setDrawerTab("workflow")}
            />
          )}
          </Suspense>
          </ErrorBoundary>
          </div>
          )}
          </div>

          {activeVoiceProposal && activeVoiceProposal.status !== "dismissed" &&
            (!activeVoiceProposal.projectId || activeVoiceProposal.projectId === activeProjectId) &&
            (!activeVoiceProposal.sessionId || activeVoiceProposal.sessionId === activeSession?.id) && (
            <VoiceProposalDeck
              key={activeVoiceProposal.id}
              proposal={activeVoiceProposal}
              studioConnected={studioStatus.connected}
              onAction={async (action, choice, tweaks) => {
                try {
                  const res = await api.respondVoiceProposal(activeVoiceProposal.id, {
                    action,
                    choice,
                    tweaks,
                  });
                  setActiveVoiceProposal(current => {
                    if (current?.id !== activeVoiceProposal.id) return current;
                    if (action === "dismiss" && res?.ok) return null;
                    return res?.proposal ?? current;
                  });
                  const msg = res?.result?.spokenSummary;
                  if (msg) showToast(msg);
                } catch (e: any) {
                  showToast(`方案操作失败：${e?.message || String(e)}`);
                }
              }}
            />
          )}
        </main>
        </div>
      </div>

      {choosing?.pid === activeProjectId && !showSplash && !showOnboarding && !showSettings && (
        <EngineChoiceDialog
          key={activeProjectId}
          project={{ name: activeProjectObj?.name || "当前工程", kind: activeProjectObj ? platformMeta.kind : "unsupported" }}
          carryPrompt={!!choosing.prompt}
          busy={creating}
          error={choiceError}
          closing={choosingClosing}
          onClose={requestCloseChoosing}
          onConfirm={confirmEngine}
        />
      )}

      {cmdOpen && (
      <ErrorBoundary scope="modal" label="命令面板" onReset={() => setCmdOpen(false)}>
      <Suspense fallback={null}>
      <CommandPalette
        open={cmdOpen}
        projectId={activeProjectId}
        modelCatalog={modelCatalog}
        models={models}
        snapshots={snapshots}
        onClose={() => setCmdOpen(false)}
        onSelectLlmModel={(p, m) => {
          void saveSelection({ provider: p, model: m }, `已切换模型：${m}`);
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
        onOpenDrawer={(drawer) => setDrawerTab(drawer)}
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
      </Suspense>
      </ErrorBoundary>
      )}

      {showMapWizard && (
        <ErrorBoundary scope="modal" label="地图向导" onReset={() => setShowMapWizard(false)}>
        <Suspense fallback={null}>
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
        </Suspense>
        </ErrorBoundary>
      )}

      {showSettings && config && (
        <ErrorBoundary scope="modal" label="偏好设置" onReset={() => setShowSettings(false)}>
        <Suspense fallback={null}>
          <SettingsModal
            key={settingsInitTab}
            config={config}
            modelCatalog={modelCatalog}
            initialTab={settingsInitTab}
            updaterState={updaterState}
            onUpdaterStateChange={setUpdaterState}
            onSaveEngine={handleSaveEngine}
            onSaveUpdater={handleSaveUpdater}
            onSaveNetwork={handleSaveNetwork}
            onSaveTheme={handleSaveTheme}
            onAddProject={async (root, name, kind) => {
              const updated = await api.addProject(root, name, kind || "roblox");
              setConfig(updated);
            }}
            onSwitchProject={async (pid) => {
              const updated = await api.patchConfig({ activeProjectId: pid });
              setConfig(updated);
              showToast(`已切换工作区：${pid}`);
            }}
            onClose={() => setShowSettings(false)}
          />
        </Suspense>
        </ErrorBoundary>
      )}

      {showSplash && (
        <StartupSplash
          key={splashKey}
          ready={Boolean(config) || splashFallbackReady}
          statusText={config ? "工作台已就绪" : "正在加载工作台与本机引擎..."}
          onFinish={() => {
            if (onboardingHandoffRef.current !== null) {
              window.clearTimeout(onboardingHandoffRef.current);
              onboardingHandoffRef.current = null;
            }
            let shouldOnboard = false;
            try {
              shouldOnboard = !(localStorage.getItem("gamecraft_onboarding_done_v1") ?? localStorage.getItem("mycraft_onboarding_done_v1"));
            } catch {}
            if (shouldOnboard) {
              setOnboardingMountReady(false);
              setShowOnboarding(true);
              setShowSplash(false);
              onboardingHandoffRef.current = window.setTimeout(() => {
                onboardingHandoffRef.current = null;
                setOnboardingMountReady(true);
              }, 160);
            } else {
              setShowSplash(false);
            }
          }}
        />
      )}

      {showOnboarding && !showSplash && onboardingMountReady && (
        <ErrorBoundary scope="modal" label="语音引导" onReset={() => setShowOnboarding(false)}>
        <Suspense fallback={null}>
        <VoiceOnboarding
          voiceActive={Boolean(nativeVoice.active)}
          onToggleVoice={() => nativeVoice.toggle()}
          onQuickThemeToggle={() => {
            const cur = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
            handleSaveTheme(cur);
          }}
          onOpenEvolutionConsole={() => { setShowSettings(false); setShowEvolutionConsole(true); }}
          onToast={showToast}
          onComplete={() => {
            void api.getVoiceLiveStatus().then(setVoiceLiveStatus).catch(() => {}).finally(() => setShowOnboarding(false));
          }}
        />
        </Suspense>
        </ErrorBoundary>
      )}

      {showEvolutionConsole && (
        <ErrorBoundary scope="modal" label="自进化控制台" onReset={() => setShowEvolutionConsole(false)}>
        <Suspense fallback={null}>
          <EvolutionConsole
            onClose={() => setShowEvolutionConsole(false)}
            onReplayOnboarding={() => setShowOnboarding(true)}
            onToast={showToast}
          />
        </Suspense>
        </ErrorBoundary>
      )}

      {pendingEvoProposal && (
        <EvolutionProposalCard
          proposal={pendingEvoProposal}
          onConfirm={async (id) => {
            const current = pendingEvoProposal;
            try {
              const resp = await fetch(`/api/evolution/proposals/${encodeURIComponent(id)}/confirm`, {
                method: "POST",
                headers: getAuthHeaders({ "Content-Type": "application/json" }),
                body: "{}",
              });
              if (!resp.ok) {
                const body = await resp.json().catch(() => null);
                const detail = body?.detail || body?.error || `HTTP ${resp.status}`;
                showToast(`自进化确认失败：${detail}`, "error");
                return;
              }
              setPendingEvoProposal((prev) => (prev?.proposal_id === current.proposal_id ? null : prev));
              showToast("🧬 已打好快照并开始执行自进化...");
            } catch (e: any) {
              showToast(`自进化确认失败：${e?.message || String(e)}`, "error");
            }
          }}
          onCancel={async (id) => {
            const current = pendingEvoProposal;
            try {
              const resp = await fetch(`/api/evolution/proposals/${encodeURIComponent(id)}/cancel`, {
                method: "POST",
                headers: getAuthHeaders(),
              });
              if (!resp.ok) {
                const body = await resp.json().catch(() => null);
                const detail = body?.detail || body?.error || `HTTP ${resp.status}`;
                showToast(`取消自进化方案失败：${detail}`, "error");
                return;
              }
              setPendingEvoProposal((prev) => (prev?.proposal_id === current.proposal_id ? null : prev));
              showToast("已取消该自进化方案");
            } catch (e: any) {
              showToast(`取消自进化方案失败：${e?.message || String(e)}`, "error");
            }
          }}
        />
      )}

      {toastMsg && (
        <div
          className={`toast is-${toastLevel} ${toastExiting ? "exiting" : ""}`}
          role={toastLevel === "error" || toastLevel === "warn" ? "alert" : "status"}
          data-testid="app-toast"
          data-toast-level={toastLevel}
        >
          {toastLevel === "error" ? (
            <AlertCircle size={14} color="#ef4444" />
          ) : toastLevel === "warn" || toastWarning ? (
            <AlertTriangle size={14} color="var(--amber)" />
          ) : toastLevel === "info" ? (
            <Info size={14} color="var(--accent)" />
          ) : (
            <CheckCircle2 size={14} color="var(--green)" />
          )}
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
