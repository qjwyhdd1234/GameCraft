import { WAKE_WORD_PRESETS, WakePresetId } from "../hooks/siriWakeUtils";
import { apiFetch } from "../api";
import { createPortal } from "react-dom";
import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  Boxes,
  GitFork,
  ArrowUpCircle,
  Bell,
  Camera,
  Check,
  ChevronUp,
  Download,
  FolderOpen,
  GitBranch,
  Globe,
  Hand,
  History,
  ListChecks,
  Loader2,
  Mic,
  MicOff,
  Minus,
  Monitor,
  Moon,
  Play,
  RotateCcw,
  Search,
  Settings,
  ShieldCheck,
  Sparkles,
  Square,
  Sun,
  UserRound,
  Users,
  Volume2,
  Wifi,
  X,
} from "lucide-react";
import type {
  IntentResolution,
  McpGatewayStatus,
  NetworkProxyStatus,
  Snapshot,
  UpdaterState,
  UsageSnapshot,
  VoiceAgentStatus,
  VoiceListenMode,
  VoiceLiveSettings,
  VoiceLiveStatus,
  VoiceLiveSuggestion,
  VoiceRealtimeEngineKind,
  VoiceSafetyPolicy,
  CockpitAccountsResponse,
} from "../types";
import type { NativeVoiceController } from "../hooks/useNativeVoice";
import { JarvisMiniMorphOrb, type JarvisMorphState } from "./JarvisMiniMorphOrb";
import { JarvisHoloOrb } from "./JarvisHoloOrb";
import { getLumenProfile } from "./lumen/profiles";
import { IntentResolutionBanner } from "./IntentResolutionBanner";

export interface DynamicIslandProps {
  open: boolean;
  onToggle: () => void;
  onClose: () => void;
  // Live activity
  sending: boolean;
  workingCount: number;
  needsYouCount: number;
  workersTotal: number;
  liveActivityState?: JarvisMorphState;
  onStopAll: () => void;
  // Connections
  studioConnected: boolean;
  studioLabel: string;
  onRefreshStudio: () => void;
  proxyStatus: NetworkProxyStatus | null;
  onOpenProxy: () => void;
  mcpStatus: McpGatewayStatus | null;
  onOpenMcp: (tab?: "gemini" | "voice") => void;
  cockpitAccounts?: CockpitAccountsResponse | null;
  onOpenCockpit?: () => void;
  // Voice Co-Pilot (External + Built-In Native Realtime Voice)
  voiceStatus?: VoiceAgentStatus | null;
  voiceLiveStatus?: VoiceLiveStatus | null;
  voiceLiveSuggestion?: VoiceLiveSuggestion | null;
  nativeVoice?: NativeVoiceController;
  voiceIntentResolution?: IntentResolution | null;
  onDismissVoiceIntent?: () => void;
  onUndoLatestIntent?: () => void;
  onResolveVoiceApproval?: (approvalId: string, approved: boolean) => void;
  onCompleteVoiceHuman?: (actionId: string) => void;
  onSetVoicePolicy?: (policy: VoiceSafetyPolicy) => void;
  onDisconnectVoice?: () => void;
  onUpdateVoiceLiveConfig?: (patch: Partial<VoiceLiveSettings>) => void;
  onDownloadVoiceModels?: () => void;
  onClearVoiceprint?: () => void;
  onAcceptVoiceSuggestion?: (id: string) => void;
  onDismissVoiceSuggestion?: () => void;
  // Preview & quick triggers
  previewSnapshot: Snapshot | null;
  onOpenSnapshot: () => void;
  onQuickCapture: () => void;
  onQuickPlaytest: () => void;
  // Quota
  usageSnap: UsageSnapshot | null;
  onOpenUsage: () => void;
  // Workspace drawers & tools
  drawerTab: "diff" | "files" | "builds" | "workflow" | null;
  diffCount: number;
  builds: { steps: Array<{ status?: string }> };
  onToggleDrawer: (tab: "diff" | "files" | "builds" | "workflow") => void;
  onOpenWorkers: () => void;
  onOpenCommandPalette: () => void;
  creatorOpen?: boolean;
  onOpenCreator?: () => void;
  onOpenEvolution?: () => void;
  onOpenSettings: (tab?: "models" | "general") => void;
  leftViewMode: "unified" | "gemini_web";
  onToggleWebCompanion: () => void;
  // Theme & system
  themePref: "system" | "light" | "dark";
  onChangeTheme: (t: "system" | "light" | "dark") => void;
  updaterState: UpdaterState | null;
  canHideToTray: boolean;
  onHideToTray: () => void;
}

const POS_STORAGE_KEY = "gamecraft.island.pos.v1";
const ANCHOR_TOP = 6;
const SAFE_MARGIN = 10;
const DRAG_THRESHOLD_PX = 5;
const DOUBLE_TAP_MS = 280;

interface IslandPos {
  x: number;
  y: number;
}

function loadSavedPos(): IslandPos {
  try {
    const raw = window.localStorage.getItem(POS_STORAGE_KEY);
    if (!raw) return { x: 0, y: 0 };
    const parsed = JSON.parse(raw);
    const x = Number(parsed?.x);
    const y = Number(parsed?.y);
    if (Number.isFinite(x) && Number.isFinite(y)) {
      return { x: Math.round(x), y: Math.round(y) };
    }
  } catch {}
  return { x: 0, y: 0 };
}

function savePos(pos: IslandPos) {
  try {
    if (pos.x === 0 && pos.y === 0) {
      window.localStorage.removeItem(POS_STORAGE_KEY);
    } else {
      window.localStorage.setItem(POS_STORAGE_KEY, JSON.stringify({ x: Math.round(pos.x), y: Math.round(pos.y) }));
    }
  } catch {}
}

function fmtElapsed(sec: number): string {
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}:${s < 10 ? "0" : ""}${s}`;
}

export const DynamicIsland: React.FC<DynamicIslandProps> = React.memo(({
  open,
  onToggle,
  onClose,
  sending,
  workingCount,
  needsYouCount,
  workersTotal,
  liveActivityState,
  onStopAll,
  studioConnected,
  studioLabel,
  onRefreshStudio,
  proxyStatus,
  onOpenProxy,
  mcpStatus,
  onOpenMcp,
  cockpitAccounts,
  onOpenCockpit,
  voiceStatus,
  voiceLiveStatus,
  voiceLiveSuggestion,
  nativeVoice,
  voiceIntentResolution = null,
  onDismissVoiceIntent,
  onUndoLatestIntent,
  onResolveVoiceApproval,
  onCompleteVoiceHuman,
  onSetVoicePolicy,
  onDisconnectVoice,
  onUpdateVoiceLiveConfig,
  onDownloadVoiceModels,
  onClearVoiceprint,
  onAcceptVoiceSuggestion,
  onDismissVoiceSuggestion,
  previewSnapshot,
  onOpenSnapshot,
  onQuickCapture,
  onQuickPlaytest,
  usageSnap,
  onOpenUsage,
  drawerTab,
  diffCount,
  builds,
  onToggleDrawer,
  onOpenWorkers,
  onOpenCommandPalette,
  onOpenCreator,
  onOpenEvolution,
  creatorOpen,
  onOpenSettings,
  leftViewMode,
  onToggleWebCompanion,
  themePref,
  onChangeTheme,
  updaterState,
  canHideToTray,
  onHideToTray,
}) => {
  const clusterRef = useRef<HTMLDivElement | null>(null);
  const [elapsedSec, setElapsedSec] = useState(0);

  // Draggable integer offset relative to default top-center home (0, 0)
  const [pos, setPos] = useState<IslandPos>(() => loadSavedPos());
  const posRef = useRef<IslandPos>(pos);
  posRef.current = pos;

  const [isDragging, setIsDragging] = useState(false);
  const [isReturning, setIsReturning] = useState(false);
  const [expandShift, setExpandShift] = useState<IslandPos>({ x: 0, y: 0 });
  const expandShiftRef = useRef<IslandPos>(expandShift);
  expandShiftRef.current = expandShift;
  const [expandMode, setExpandMode] = useState<"down" | "up">("down");
  const [stageMaxH, setStageMaxH] = useState<number | null>(null);
  const [isAdaptiveMorph, setIsAdaptiveMorph] = useState(false);

  const onToggleRef = useRef(onToggle);
  onToggleRef.current = onToggle;

  const lastTapAtRef = useRef(0);
  const tapTimerRef = useRef<number | null>(null);
  const returnTimerRef = useRef<number | null>(null);
  const morphTimerRef = useRef<number | null>(null);
  const cleanupDragRef = useRef<(() => void) | null>(null);

  const isUpdating = updaterState?.status === "downloading" || updaterState?.status === "applying";
  const voiceExternal = Boolean(voiceStatus?.externalVoiceActive);
  const voiceActiveJobs = voiceStatus?.activeJobs?.length || 0;
  const voicePendingApproval = voiceStatus?.pendingApprovals?.[0] || null;
  const voicePendingHuman = voiceStatus?.pendingHumanActions?.[0] || null;
  const isBusy = Boolean(sending || workingCount > 0 || voiceActiveJobs > 0 || isUpdating);
  const mcpPending = mcpStatus?.pendingApprovals?.length || 0;
  const mcpReady = Boolean(mcpStatus?.tunnel?.running && mcpStatus?.tunnel?.origin);
  const proxyOnline = Boolean(proxyStatus?.effectiveProxy);
  const attentionCount =
    mcpPending +
    needsYouCount +
    (voiceStatus?.pendingApprovals?.length || 0) +
    (voiceStatus?.pendingHumanActions?.length || 0);
  const hasUpdate = Boolean(updaterState?.checkResult?.hasUpdate);
  const isDisplaced = pos.x !== 0 || pos.y !== 0;

  // Brief celebratory "done" geometric bloom when transitioning from busy -> idle
  const [recentDone, setRecentDone] = useState(false);
  const prevBusyRef = useRef(isBusy);
  useEffect(() => {
    let timer: number | null = null;
    if (prevBusyRef.current && !isBusy && attentionCount === 0) {
      setRecentDone(true);
      timer = window.setTimeout(() => setRecentDone(false), 1600);
    } else if (isBusy) {
      setRecentDone(false);
    }
    prevBusyRef.current = isBusy;
    return () => {
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [isBusy, attentionCount]);

  // Clamp (x, y) strictly inside current window viewport with integer coordinates
  const clampPos = useCallback(
    (x: number, y: number, estWidth?: number, estHeight?: number): IslandPos => {
      const vw = window.innerWidth || 1280;
      const vh = window.innerHeight || 800;
      const rect = clusterRef.current?.getBoundingClientRect();
      const w = estWidth ?? (rect ? Math.ceil(rect.width) : open ? 452 : 210);
      const h = estHeight ?? (rect ? Math.ceil(rect.height) : open ? 360 : 32);
      const maxAbsX = Math.max(0, Math.floor((vw - w) / 2) - SAFE_MARGIN);
      const minY = -(ANCHOR_TOP - 4);
      const maxY = Math.max(0, vh - h - ANCHOR_TOP - SAFE_MARGIN);
      return {
        x: Math.round(Math.max(-maxAbsX, Math.min(maxAbsX, x))),
        y: Math.round(Math.max(minY, Math.min(maxY, y))),
      };
    },
    [open]
  );

  // Smooth spring glide back to default top-center (0, 0)
  const snapBackHome = useCallback(() => {
    if (tapTimerRef.current !== null) {
      window.clearTimeout(tapTimerRef.current);
      tapTimerRef.current = null;
    }
    if (posRef.current.x === 0 && posRef.current.y === 0) return;
    setIsReturning(true);
    setPos({ x: 0, y: 0 });
    savePos({ x: 0, y: 0 });
    if (returnTimerRef.current !== null) window.clearTimeout(returnTimerRef.current);
    returnTimerRef.current = window.setTimeout(() => {
      setIsReturning(false);
      returnTimerRef.current = null;
    }, 500);
  }, []);

  // Adaptive directional expansion: near top -> expand down; middle -> bloom symmetrically from center; near bottom -> stretch purely upward
  useLayoutEffect(() => {
    const triggerMorph = () => {
      setIsAdaptiveMorph(true);
      if (morphTimerRef.current !== null) window.clearTimeout(morphTimerRef.current);
      morphTimerRef.current = window.setTimeout(() => {
        setIsAdaptiveMorph(false);
        morphTimerRef.current = null;
      }, 340);
    };

    if (!open) {
      if (expandShiftRef.current.x !== 0 || expandShiftRef.current.y !== 0) triggerMorph();
      setExpandShift({ x: 0, y: 0 });
      setStageMaxH(null);
      return;
    }
    const recalcAdaptive = (animate: boolean) => {
      const vw = window.innerWidth || 1280;
      const vh = window.innerHeight || 800;
      const closedH = 32;
      const openBarH = 40;
      const barGrowth = openBarH - closedH;
      const stageEl = clusterRef.current?.querySelector(".di-stage") as HTMLElement | null;
      const measuredStageH = stageEl ? Math.ceil(stageEl.scrollHeight || stageEl.offsetHeight) : 420;
      const openW = Math.min(452, vw - 24);
      const pillTop = ANCHOR_TOP + posRef.current.y;
      const spaceAbove = Math.max(0, pillTop - SAFE_MARGIN);
      const spaceBelow = Math.max(0, vh - SAFE_MARGIN - (pillTop + closedH));
      const expandDown = spaceBelow >= measuredStageH + barGrowth + 8 || spaceBelow >= spaceAbove;
      const mode: "down" | "up" = expandDown ? "down" : "up";
      const nextStageMaxH = Math.max(140, Math.floor((expandDown ? spaceBelow : spaceAbove) - barGrowth - 8));
      const openH = openBarH + Math.min(measuredStageH, nextStageMaxH);
      const shiftY = mode === "up"
        ? Math.round(Math.max(SAFE_MARGIN, pillTop - Math.max(0, openH - closedH)) - pillTop)
        : 0;
      const maxAbsX = Math.max(0, Math.floor((vw - openW) / 2) - SAFE_MARGIN);
      const shiftX = Math.round(Math.max(-maxAbsX, Math.min(maxAbsX, posRef.current.x)) - posRef.current.x);
      setExpandMode(mode);
      setStageMaxH(nextStageMaxH);
      if (shiftX !== expandShiftRef.current.x || shiftY !== expandShiftRef.current.y) {
        if (animate) triggerMorph();
        setExpandShift({ x: shiftX, y: shiftY });
      }
    };

    recalcAdaptive(true);

    // Keep bottom/center/top clamping exact if stage content height changes while open
    const stageEl = clusterRef.current?.querySelector(".di-stage") as HTMLElement | null;
    if (!stageEl || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => recalcAdaptive(true));
    ro.observe(stageEl);
    return () => ro.disconnect();
  }, [open]);

  useEffect(() => {
    const onResize = () => {
      if (posRef.current.x === 0 && posRef.current.y === 0) return;
      const clamped = clampPos(posRef.current.x, posRef.current.y);
      if (clamped.x !== posRef.current.x || clamped.y !== posRef.current.y) {
        setPos(clamped);
        savePos(clamped);
      }
    };
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, [clampPos]);

  useEffect(() => {
    return () => {
      if (tapTimerRef.current !== null) window.clearTimeout(tapTimerRef.current);
      if (returnTimerRef.current !== null) window.clearTimeout(returnTimerRef.current);
      if (morphTimerRef.current !== null) window.clearTimeout(morphTimerRef.current);
      cleanupDragRef.current?.();
    };
  }, []);

  // Unified, rock-solid Pointer State Machine (ZERO setPointerCapture click-swallowing!)
  // Handles: Single-click toggle (0ms when at home), Drag anywhere (1:1 zero-jank), Double-click spring return home
  const handleBarPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    if ((e.target as HTMLElement).closest(".di-stop-btn, .di-collapse-btn, .di-mic-btn")) return;

    e.stopPropagation();
    cleanupDragRef.current?.();

    const startClientX = e.clientX;
    const startClientY = e.clientY;
    const originX = posRef.current.x + (open ? expandShiftRef.current.x : 0);
    const originY = posRef.current.y + (open ? expandShiftRef.current.y : 0);
    const rect = clusterRef.current?.getBoundingClientRect();
    const boxW = rect ? Math.ceil(rect.width) : open ? 452 : 210;
    const boxH = rect ? Math.ceil(rect.height) : open ? 360 : 32;

    let moved = false;
    let curX = originX;
    let curY = originY;

    const cleanup = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onCancel);
      cleanupDragRef.current = null;
    };

    const onMove = (ev: PointerEvent) => {
      const dx = ev.clientX - startClientX;
      const dy = ev.clientY - startClientY;
      if (!moved) {
        if (Math.hypot(dx, dy) < DRAG_THRESHOLD_PX) return;
        moved = true;
        lastTapAtRef.current = 0;
        if (tapTimerRef.current !== null) {
          window.clearTimeout(tapTimerRef.current);
          tapTimerRef.current = null;
        }
        setIsReturning(false);
        setIsDragging(true);
      }
      const next = clampPos(originX + dx, originY + dy, boxW, boxH);
      curX = next.x;
      curY = next.y;
      if (clusterRef.current) {
        clusterRef.current.style.transform = `translate3d(${next.x}px, ${next.y}px, 0)`;
      }
    };

    const onUp = () => {
      cleanup();
      if (moved) {
        setIsDragging(false);
        // Magnetic snap back to exact home if dropped within 14px of origin
        const snapHome = Math.abs(curX) <= 14 && Math.abs(curY) <= 14;
        const finalPos = snapHome ? { x: 0, y: 0 } : { x: curX, y: curY };
        if (snapHome) {
          setIsReturning(true);
          if (returnTimerRef.current !== null) window.clearTimeout(returnTimerRef.current);
          returnTimerRef.current = window.setTimeout(() => {
            setIsReturning(false);
            returnTimerRef.current = null;
          }, 380);
        }
        setPos(finalPos);
        savePos(finalPos);
        setExpandShift({ x: 0, y: 0 });
        if (clusterRef.current) {
          clusterRef.current.style.transform =
            finalPos.x === 0 && finalPos.y === 0 && !snapHome
              ? ""
              : `translate3d(${finalPos.x}px, ${finalPos.y}px, 0)`;
        }
        return;
      }

      // Clean tap (no drag): check single-click vs double-click!
      const now = Date.now();
      const displaced = posRef.current.x !== 0 || posRef.current.y !== 0;
      const isDoubleTap = displaced && !open && now - lastTapAtRef.current <= DOUBLE_TAP_MS;
      if (isDoubleTap) {
        lastTapAtRef.current = 0;
        if (tapTimerRef.current !== null) { window.clearTimeout(tapTimerRef.current); tapTimerRef.current = null; }
        snapBackHome();
        return;
      }
      lastTapAtRef.current = now;
      if (!displaced || open) {
        // Already at home -> ZERO delay instant open/close!
        onToggleRef.current();
      } else {
        // Displaced -> short 220ms window so double-click snaps home cleanly without flashing open
        if (tapTimerRef.current !== null) window.clearTimeout(tapTimerRef.current);
        tapTimerRef.current = window.setTimeout(() => {
          tapTimerRef.current = null;
          onToggleRef.current();
        }, 220);
      }
    };

    const onCancel = () => {
      cleanup();
      if (moved) {
        setIsDragging(false);
        if (clusterRef.current) {
          clusterRef.current.style.transform =
            originX === 0 && originY === 0 ? "" : `translate3d(${originX}px, ${originY}px, 0)`;
        }
      }
    };

    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onCancel);
    cleanupDragRef.current = cleanup;
  };

  // Live 1s elapsed timer while AI is active
  useEffect(() => {
    if (!isBusy) {
      setElapsedSec(0);
      return;
    }
    const t0 = Date.now();
    const id = window.setInterval(() => {
      setElapsedSec(Math.floor((Date.now() - t0) / 1000));
    }, 500);
    return () => window.clearInterval(id);
  }, [isBusy]);

  // Click outside or Escape collapses the island smoothly
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (clusterRef.current && !clusterRef.current.contains(e.target as Node)) {
        onClose();
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [open, onClose]);

  // Primary Quota Ring metric
  const primaryQuota = usageSnap?.antigravity?.rows?.[0] || null;
  const quotaPct = primaryQuota ? Math.max(0, Math.min(100, primaryQuota.remainingPct)) : null;
  const ringR = 17;
  const ringCirc = 2 * Math.PI * ringR;
  const ringDash = quotaPct != null ? ringCirc * (1 - quotaPct / 100) : ringCirc * 0.25;
  const quotaTone =
    primaryQuota?.status === "critical"
      ? "#f43f5e"
      : primaryQuota?.status === "warn"
      ? "#f59e0b"
      : "#10b981";

  const builtinListening = Boolean(nativeVoice?.active);
  const siriStandby = Boolean(nativeVoice?.standby);
  const siriAwake = Boolean(nativeVoice?.siriAwake);
  const wakeWordEnabled = voiceLiveStatus?.settings?.wakeWordEnabled !== false;
  const wakeChimeEnabled = voiceLiveStatus?.settings?.wakeChimeEnabled !== false;
  const activeWakePreset = (voiceLiveStatus?.settings?.wakePreset || "jarvi") as WakePresetId | "custom";
  const primaryWakeWord = activeWakePreset in WAKE_WORD_PRESETS ? WAKE_WORD_PRESETS[activeWakePreset as WakePresetId].short : (voiceLiveStatus?.settings?.wakeWords?.[0] || "贾维 / Jarvi");
  const [wakeWordsDraft, setWakeWordsDraft] = useState((voiceLiveStatus?.settings?.wakeWords || WAKE_WORD_PRESETS.jarvi.words).join(", "));
  useEffect(() => {
    if (voiceLiveStatus?.settings?.wakeWords?.length) setWakeWordsDraft(voiceLiveStatus.settings.wakeWords.join(", "));
  }, [voiceLiveStatus?.settings?.wakeWords?.join(",")]);
  const builtinSpeaking = Boolean(nativeVoice?.aiSpeaking);
  const builtinYielded = Boolean(voiceLiveStatus?.yieldedToExternal || voiceExternal);
  const effEngine: VoiceRealtimeEngineKind = voiceLiveStatus?.settings?.engine || "fusion_auto";
  const isHotDuplex = builtinListening && !!nativeVoice?.connectedModel;
  const connectingLive = builtinListening && nativeVoice?.gateState === "connecting";
  const micState = builtinYielded ? "外部助手接管" : nativeVoice?.connecting ? "正在启动麦克风" :
    connectingLive ? "正在连接 Live" : isHotDuplex ? nativeVoice?.connectedModel :
    builtinListening ? "本地收音中" : siriStandby ? "等待唤醒" : "麦克风已关闭";
  const hotRemSec = nativeVoice?.hotRemainingSec || voiceLiveStatus?.hotRemainingSec || 0;
  const lastLiveTr = nativeVoice ? nativeVoice.lastTranscript : voiceLiveStatus?.lastTranscript || null;
  const aiLiveText = nativeVoice?.aiTranscript || "";
  const voiceErr = nativeVoice?.error || "";
  const [captionVisible, setCaptionVisible] = useState(false);
  const aiStreaming = Boolean(nativeVoice?.aiStreaming);
  const capsuleBusy = Boolean(builtinSpeaking || aiStreaming || nativeVoice?.vadSpeaking || nativeVoice?.waitingForReply);
  const capsuleText = voiceErr ? `语音提示：${voiceErr}` : aiLiveText ? aiLiveText : lastLiveTr?.text ? `我：${lastLiveTr.text}` : nativeVoice?.voiceNotice || "";
  const capsuleStage = voiceErr ? "语音异常" : isBusy ? (voiceStatus?.activeJobs?.[0]?.stage || "GameCraft") : nativeVoice?.vadSpeaking ? "正在听你说…" : (builtinSpeaking || aiStreaming) ? (voiceLiveStatus?.settings?.ttsEnabled ? "正在语音回复" : "AI 流式回复中") : nativeVoice?.waitingForReply ? (lastLiveTr?.text ? "正在处理…" : "正在识别语音…") : connectingLive ? "正在连接 Live…" : siriAwake ? "已唤醒 · 我在听，请说" : siriStandby ? `待机中 · 喊「${primaryWakeWord}」` : "语音已就绪";
  useEffect(() => {
    if (!capsuleText) { setCaptionVisible(false); return; }
    setCaptionVisible(true);
    if (capsuleBusy && !voiceErr) return;
    const timeoutMs = voiceErr ? 4500 : 10000;
    const t = window.setTimeout(() => setCaptionVisible(false), timeoutMs);
    return () => window.clearTimeout(t);
  }, [capsuleText, capsuleBusy, open, voiceErr]);

  // Compact status text
  const compactText = isBusy
    ? sending
      ? "GameCraft"
      : voiceActiveJobs > 0
      ? voiceStatus?.activeJobs?.[0]?.stage || "语音执行中"
      : workingCount > 0
      ? `团队并行 · ${workingCount}`
      : "正在更新"
    : voicePendingApproval
    ? "待确认执行"
    : voicePendingHuman
    ? "等待你手操"
    : voiceExternal
    ? voiceStatus?.primaryClientName || "语音直控"
    : builtinSpeaking
    ? "正在语音回复"
    : isHotDuplex
    ? hotRemSec > 0 && effEngine === "fusion_auto"
      ? `热直通 · ${hotRemSec}s`
      : nativeVoice?.connectedModel || "Live"
    : builtinListening
    ? nativeVoice?.vadSpeaking
      ? "正在听你说…"
      : micState
    : siriStandby ? "等待唤醒 · " + primaryWakeWord
    : studioConnected
    ? "Studio 在线"
    : mcpReady
    ? "MCP 常驻中"
    : "GameCraft 就绪";

  // Split-island satellite badge (when closed and secondary event exists)
  const satellite =
    !open && attentionCount > 0
      ? {
          kind: "warn" as const,
          icon: <Bell size={12} />,
          text: `${attentionCount}`,
          title: mcpPending > 0 ? `${mcpPending} 条 MCP 待审批` : `${needsYouCount} 项并行任务待你拍板`,
          onClick: () => (mcpPending > 0 ? onOpenMcp() : onOpenWorkers()),
        }
      : !open && hasUpdate
      ? {
          kind: "update" as const,
          icon: <ArrowUpCircle size={12} />,
          text: `v${updaterState?.checkResult?.latestVersion}`,
          title: `发现新版本 v${updaterState?.checkResult?.latestVersion}，点击更新`,
          onClick: () => onOpenSettings("general"),
        }
      : !open && diffCount > 0
      ? {
          kind: "diff" as const,
          icon: <GitBranch size={12} />,
          text: `${diffCount}`,
          title: `${diffCount} 个代码文件有未审查改动，点击直接审查`,
          onClick: () => onToggleDrawer("diff"),
        }
      : null;

  const doneBuilds = builds.steps.filter((s) => s.status === "done").length;

  // Apply transform ONLY while displaced, adaptive-morphing, or gliding home so default home renders at native HiDPI sharpness
  const renderX = pos.x + (open ? expandShift.x : 0);
  const renderY = pos.y + (open ? expandShift.y : 0);
  const hasTransform = renderX !== 0 || renderY !== 0 || isReturning || isAdaptiveMorph;
  const clusterStyle: React.CSSProperties | undefined =
    hasTransform || stageMaxH !== null
      ? ({
          ...(hasTransform ? { transform: `translate3d(${renderX}px, ${renderY}px, 0)` } : {}),
          ...(stageMaxH !== null ? { "--di-stage-max-h": `${stageMaxH}px` } : {}),
        } as React.CSSProperties)
      : undefined;

  // Resolve dynamic geometric morph state for the J.A.R.V.I.S. holographic island core
  const jarvisMorphState: JarvisMorphState = (() => {
    if (liveActivityState === "reconnecting") return "reconnecting";
    if (attentionCount > 0 && !isBusy) return "attention";
    if (builtinSpeaking || aiStreaming) return "speaking";
    if (siriAwake || nativeVoice?.vadSpeaking) return "listening";
    if (isUpdating) return "building";
    if (liveActivityState && liveActivityState !== "idle") return liveActivityState;
    if (isBusy) return workingCount > 0 ? "building" : "thinking";
    if (recentDone) return "done";
    return "idle";
  })();
  const jarvisEnergy =
    builtinSpeaking || aiStreaming
      ? 0.78
      : nativeVoice?.vadSpeaking
      ? 0.62
      : siriAwake
      ? 0.42
      : isBusy
      ? 0.36
      : 0;

  // The top bar creates a stacking context below blurred settings and workbench overlays.
  const showCaption = !open && (captionVisible || siriAwake || capsuleBusy) && Boolean(capsuleText || siriAwake);
  return createPortal(
    <div className={showCaption || open ? "di-anchor is-foreground" : "di-anchor"}>
      <div
        ref={clusterRef}
        className={`di-cluster ${open ? "is-open" : ""} ${isDragging ? "is-dragging" : ""} ${
          isReturning ? "is-returning" : ""
        } ${isAdaptiveMorph && !isDragging ? "is-morphing" : ""} ${isDisplaced ? "is-displaced" : ""}`}
        style={clusterStyle}
      >
        {/* Single Apple Liquid Glass Dynamic Island Shell */}
        <div
          data-expand-mode={expandMode}
          className={`di-shell ${open ? "is-open" : ""} ${siriAwake || builtinSpeaking || aiStreaming || nativeVoice?.vadSpeaking ? "is-siri-awake" : siriStandby ? "is-siri-standby" : ""} ${isBusy ? "is-busy" : ""} ${showCaption ? "has-voice-inline" : ""} ${showCaption && !voiceErr && capsuleText.length > 24 ? "is-voice-long" : ""} ${showCaption && !voiceErr && capsuleText.length > 68 ? "is-voice-xl" : ""} ${showCaption && voiceErr ? "is-voice-warn" : ""} ${attentionCount > 0 && !isBusy ? "is-warn" : ""}`}
        >
          {/* GPU-lightweight aurora ring (mounted ONLY when busy or alert) */}
          {(isBusy || attentionCount > 0) && <div className="di-aurora" aria-hidden="true" />}

          {/* Specular optical liquid glass curved meniscus highlight */}
          <div className="di-glass-sheen" aria-hidden="true" />

          <div className="di-inner">
            {/* Persistent Draggable Capsule Bar (Click toggle · Drag move · Double-click spring return) */}
            <div
              className="di-bar"
              role="button"
              tabIndex={0}
              aria-expanded={open}
              onPointerDown={handleBarPointerDown}
              onMouseDown={(e) => e.stopPropagation()}
              onDoubleClick={(e) => e.stopPropagation()}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  onToggle();
                }
              }}
              title={
                isDisplaced
                  ? open
                    ? "单击收起 · 拖动自由移动 · 双击自动回到顶部居中"
                    : "单击展开 · 拖动自由移动 · 双击自动回到顶部居中"
                  : open
                  ? "单击收起 (Esc) · 按住拖动可自由移动"
                  : "单击展开灵动岛 · 按住拖动可自由移动"
              }
            >
              <div className="di-bar-hit">
                <JarvisMiniMorphOrb
                  state={jarvisMorphState}
                  energy={jarvisEnergy}
                  connected={studioConnected || mcpReady}
                  size={20}
                />

                <span className="di-bar-title">
                  {!open && (voiceExternal || voicePendingApproval || voicePendingHuman || voiceActiveJobs > 0) && (
                    <Mic size={11} style={{ marginRight: 4, verticalAlign: "-1.5px", color: "#10b981", flexShrink: 0 }} />
                  )}
                  {open ? (isBusy ? compactText : "GameCraft") : showCaption ? capsuleStage : compactText}
                </span>

                {isBusy && <span className="di-bar-timer mono">{fmtElapsed(elapsedSec)}</span>}

                {!open && !isBusy && (
                  <span className="di-micro-leds" aria-hidden="true">
                    <span className={`di-led ${studioConnected ? "ok" : ""}`} title={studioLabel} />
                    <span className={`di-led ${proxyOnline ? "ok" : ""}`} title="网络代理" />
                    <span className={`di-led ${mcpPending > 0 ? "warn" : mcpReady ? "cyan" : ""}`} title="内置 MCP" />
                    {voiceExternal && <span className="di-led ok" title={`外部语音协作中 (${voiceStatus?.primaryClientName})`} />}
                  </span>
                )}
              </div>

              {nativeVoice && (
                <button
                  type="button"
                  className={`di-mic-btn ${builtinListening ? "is-live" : ""} ${builtinSpeaking ? "is-speaking" : ""} ${
                    builtinYielded ? "is-yielded" : ""
                  }`}
                  onClick={(e) => {
                    e.stopPropagation();
                    nativeVoice.toggle();
                  }}
                  title={
                    builtinYielded
                      ? `外部语音（${voiceStatus?.primaryClientName || "外接端"}）接管中，内置麦自动退让`
                      : builtinListening
                      ? "正在实时聆听（点击关闭 · Alt+Space）"
                      : "一键开启 GameCraft 原生实时语音（Alt+Space）"
                  }
                >
                  {nativeVoice.connecting ? (
                    <Loader2 size={11} className="spin" />
                  ) : builtinYielded ? (
                    <MicOff size={11} />
                  ) : builtinSpeaking ? (
                    <Volume2 size={11} />
                  ) : (
                    <Mic size={11} />
                  )}
                </button>
              )}

              {isBusy && (
                <button
                  type="button"
                  className="di-stop-btn"
                  onClick={(e) => {
                    e.stopPropagation();
                    onStopAll();
                  }}
                  title="立即停止全部进行中的任务"
                >
                  <Square size={8} fill="currentColor" />
                  {open && <span>停止</span>}
                </button>
              )}

              {!open && showCaption && (
                <span className="di-vc-actions">
                  <button type="button" className="di-vc-btn" title={voiceLiveStatus?.settings?.ttsEnabled ? "切回仅文字静音" : "一键开启语音播报"} onClick={(e) => { e.stopPropagation(); onUpdateVoiceLiveConfig?.({ ttsEnabled: !voiceLiveStatus?.settings?.ttsEnabled }); }}>{voiceLiveStatus?.settings?.ttsEnabled ? "🔊" : "🔇"}</button>
                  {(builtinSpeaking || aiStreaming || isBusy) && (
                    <button type="button" className="di-vc-btn stop" title="打断 / 停止当前输出" onClick={(e) => { e.stopPropagation(); nativeVoice?.bargeIn?.(); }}>⏹</button>
                  )}
                </span>
              )}
              {open && (
                <button
                  type="button"
                  className="di-collapse-btn"
                  onClick={(e) => {
                    e.stopPropagation();
                    onClose();
                  }}
                  title="收起灵动岛 (Esc)"
                >
                  <ChevronUp size={14} />
                </button>
              )}
            </div>

            {showCaption && capsuleText && (
              <div className={`di-inline-voice ${voiceErr ? "kind-warn" : ""}`} role="button" tabIndex={0} aria-label="查看语音回复" onClick={onToggle} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") onToggle(); }} title="点击展开完整灵动岛">
                <div className="di-vc-body" role="status" aria-live="polite">{capsuleText}</div>
                {voiceErr && (
                  <button
                    type="button"
                    className="di-inline-voice-dismiss"
                    aria-label="关闭语音提示"
                    title="关闭语音提示"
                    onClick={(e) => {
                      e.stopPropagation();
                      setCaptionVisible(false);
                    }}
                  >
                    ×
                  </button>
                )}
              </div>
            )}

            {/* Zero-Reflow Fixed-Width Expanding Stage */}
            <div className="di-expand-grid" aria-hidden={!open}>
              <div className="di-expand-clip">
                <div className="di-stage">
                  {open && (() => {
                    const lumenMeta = getLumenProfile(jarvisMorphState);
                    const lumenStyle = {
                      "--lumen-rgb": lumenMeta.primaryRgb.join(", "),
                      "--lumen-accent-rgb": lumenMeta.accentRgb.join(", "),
                    } as React.CSSProperties;
                    return (
                      <div className="di-lumen-card" data-morph-state={jarvisMorphState} style={lumenStyle}>
                        <div className="di-lumen-orb-wrap">
                          <JarvisHoloOrb
                            morphState={jarvisMorphState}
                            energy={jarvisEnergy}
                            size={56}
                            lod="medium"
                            showHudRings={false}
                            interactive
                            testId="jarvis-island-lumen-orb"
                            title={`点击触发全息脉冲 · ${lumenMeta.labelZh}`}
                          />
                        </div>
                        <div className="di-lumen-meta">
                          <div className="di-lumen-head">
                            <span className="di-lumen-eyebrow">J.A.R.V.I.S. · LUMEN</span>
                            <span className="di-lumen-form">{lumenMeta.labelZh}</span>
                          </div>
                          <div className="di-lumen-sub">
                            {isBusy ? compactText : lumenMeta.subtitleZh}
                          </div>
                        </div>
                        <span
                          className={`di-lumen-dot ${isBusy ? "is-busy" : attentionCount > 0 ? "is-warn" : studioConnected || mcpReady ? "is-ok" : ""}`}
                          title={studioLabel}
                        />
                      </div>
                    );
                  })()}
                  {open && onOpenCreator && onOpenEvolution && (
                    <nav className="gc-island-tools" aria-label="创作工具">
                      <button type="button" title="GameCraft 创作工作台" onClick={onOpenCreator}>
                        <Boxes size={17} /><span>{creatorOpen ? "返回工作台" : "创作工作台"}</span>
                      </button>
                      <button type="button" title="GameCraft 自进化控制台" onClick={onOpenEvolution}>
                        <GitFork size={17} /><span>自进化</span>
                      </button>
                    </nav>
                  )}
                  {/* Live Voice Co-Pilot Banner (when external voice connected or waiting action) */}
                  {(voiceExternal || voicePendingApproval || voicePendingHuman) && (
                    <div className="di-voice-card">
                      <div className="di-voice-top">
                        <span className="di-voice-who">
                          <span className="vp-pulse-dot" />
                          <Mic size={11} />
                          <strong>{voiceStatus?.primaryClientName || "外部语音直控"}</strong>
                          <span className="di-voice-yield">内置麦已退让</span>
                        </span>
                        <div className="di-voice-pols">
                          {(
                            [
                              ["copilot_safe", "保护"],
                              ["copilot_auto", "全速"],
                              ["strict_ask", "严格"],
                            ] as const
                          ).map(([k, lbl]) => (
                            <button
                              key={k}
                              type="button"
                              className={voiceStatus?.policy === k ? "active" : ""}
                              onClick={() => onSetVoicePolicy?.(k)}
                              title="切换语音写入安全策略"
                            >
                              {lbl}
                            </button>
                          ))}
                          <button
                            type="button"
                            className="di-voice-disc"
                            onClick={() => onDisconnectVoice?.()}
                            title="断开外部语音接管"
                          >
                            <X size={10} />
                          </button>
                        </div>
                      </div>

                      {voicePendingApproval && (() => {
                        const ir = voicePendingApproval.intentResolution;
                        const isConflict = ir?.strategy === "confirm_constraint_conflict";
                        const targets = (ir?.constraintConflicts || []).map((c) => c.target).filter(Boolean);
                        return (
                          <div className="di-voice-alert">
                            <div className="di-voice-alert-txt">
                              <strong>
                                {isConflict ? "保护冲突：" : "待确认："}
                                {voicePendingApproval.title}
                              </strong>
                              <span>
                                {isConflict
                                  ? `涉及受保护对象（${targets.join("、") || "保护约束"}），确认后将解除保护并自动建备份`
                                  : "可口头说“确认执行”或点右侧放行（自动建备份）"}
                              </span>
                            </div>
                            <div className="di-voice-alert-btns">
                              <button
                                type="button"
                                className="ok"
                                onClick={() => onResolveVoiceApproval?.(voicePendingApproval.id, true)}
                              >
                                <Check size={11} /> {isConflict ? "解除保护放行" : "放行"}
                              </button>
                              <button
                                type="button"
                                className="no"
                                onClick={() => onResolveVoiceApproval?.(voicePendingApproval.id, false)}
                              >
                                {isConflict ? "保留取消" : "拒绝"}
                              </button>
                            </div>
                          </div>
                        );
                      })()}

                      {!voicePendingApproval && voiceIntentResolution && (
                        <IntentResolutionBanner
                          resolution={voiceIntentResolution}
                          variant="island"
                          onUndo={() => onUndoLatestIntent?.()}
                          onDismiss={onDismissVoiceIntent}
                        />
                      )}

                      {voicePendingHuman && (
                        <div className="di-voice-alert cyan">
                          <div className="di-voice-alert-txt">
                            <strong>
                              <Hand size={11} style={{ verticalAlign: "-1px", marginRight: 4 }} />
                              {voicePendingHuman.prompt}
                            </strong>
                            <span>完成操作后点击交回，外部语音立刻续跑</span>
                          </div>
                          <div className="di-voice-alert-btns">
                            <button
                              type="button"
                              className="ok"
                              onClick={() => onCompleteVoiceHuman?.(voicePendingHuman.id)}
                            >
                              <Check size={11} /> 交回语音
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                  )}

                  {/* Built-In Native Dual-Engine Realtime Voice Control Card */}
                  {nativeVoice && !voiceExternal && (
                    <div className={`di-native-voice ${builtinListening ? "is-live" : ""} ${isHotDuplex ? "is-hot" : ""}`}>
                      <div className="di-nv-head">
                        <div className="di-nv-title">
                          <span className={`vp-pulse-dot ${builtinListening ? (isHotDuplex ? "hot" : "") : "idle"}`} />
                          <strong>原生实时语音</strong>
                          <span className={`di-nv-badge ${isHotDuplex ? "hot" : ""}`}>
                            {builtinSpeaking
                              ? "播报中"
                              : isHotDuplex
                              ? effEngine === "fusion_auto" && hotRemSec > 0
                                ? `⚡ 热直通 ${hotRemSec}s`
                                : "⚡ 全双工直通"
                              : micState}
                          </span>
                        </div>
                        <div className="di-nv-right">
                          {builtinListening && (
                            <span className="di-nv-meter" aria-hidden="true">
                              {[0.35, 0.75, 1.0, 0.55].map((k, idx) => (
                                <i
                                  key={idx}
                                  style={{
                                    transform: `scaleY(${Math.max(0.22, Math.min(1, (nativeVoice.micLevel || 0.12) * k * 1.4))})`,
                                  }}
                                />
                              ))}
                            </span>
                          )}
                          <button
                            type="button"
                            className={`di-nv-toggle ${builtinListening ? "on" : ""}`}
                            onClick={() => nativeVoice.toggle()}
                          >
                            {nativeVoice.connecting ? (
                              <Loader2 size={11} className="spin" />
                            ) : builtinListening ? (
                              <Square size={9} fill="currentColor" />
                            ) : (
                              <Mic size={11} />
                            )}
                            <span>{builtinListening ? "停止" : "开麦"}</span>
                          </button>
                        </div>
                      </div>

                      <div className="di-voice-diagnostics" role="status">
                        <span>{micState}</span>
                        {(builtinListening || siriStandby) && <span>输入 {Math.round(100 * (nativeVoice?.micLevel || 0))}%</span>}
                        {nativeVoice?.responseMs != null && <span title="本地断句或收到首段转写至首条回复">首条回复 {nativeVoice.responseMs} ms</span>}
                        {nativeVoice?.voiceNotice && <span>{nativeVoice.voiceNotice}</span>}
                      </div>
                      <div className="di-nv-row">
                        <div className="di-nv-seg" title="融合模式先在本地识别，按需连接实时模型。">
                          {(
                            [
                              ["fusion_auto", "融合全速"],
                              ["local_hybrid", "纯本地"],
                              ["gemini_live", "纯 Live"],
                            ] as Array<[VoiceRealtimeEngineKind, string]>
                          ).map(([k, lbl]) => (
                            <button
                              key={k}
                              type="button"
                              className={effEngine === k ? "active" : ""}
                              onClick={() => {
                                onUpdateVoiceLiveConfig?.({ engine: k });
                              }}
                            >
                              {lbl}
                            </button>
                          ))}
                        </div>

                        <div className="di-nv-seg" title="切换免开关常开或按住 Alt+Space 说话">
                          {(
                            [
                              ["always_on", "免开关"],
                              ["push_to_talk", "按键说"],
                            ] as Array<[VoiceListenMode, string]>
                          ).map(([k, lbl]) => (
                            <button
                              key={k}
                              type="button"
                              className={(voiceLiveStatus?.settings?.listenMode || "always_on") === k ? "active" : ""}
                              onClick={() => onUpdateVoiceLiveConfig?.({ listenMode: k })}
                            >
                              {lbl}
                            </button>
                          ))}
                        </div>
                      </div>

                      {effEngine !== "gemini_live" && (
                        <div className="di-nv-subrow">
                          <button
                            type="button"
                            className={`di-nv-mini-btn ${voiceLiveStatus?.voiceprintEnrolled ? "ok" : ""}`}
                            onClick={() => nativeVoice.enrollVoiceprint5s()}
                            disabled={nativeVoice.enrollingSec > 0}
                            title="录 5 秒主人声音锁声纹，自动区分旁人与手机外放"
                          >
                            <ShieldCheck size={11} />
                            <span>
                              {nativeVoice.enrollingSec > 0
                                ? `录音中 ${nativeVoice.enrollingSec}s…`
                                : voiceLiveStatus?.voiceprintEnrolled
                                ? "重录声纹 · 5 秒"
                                : "5秒录主人声纹"}
                            </span>
                          </button>
                          {voiceLiveStatus?.voiceprintEnrolled && (
                            <button
                              type="button"
                              className="di-nv-x"
                              onClick={() => onClearVoiceprint?.()}
                              title="清除主人声纹"
                            >
                              <X size={10} />
                            </button>
                          )}

                          {voiceLiveStatus?.models?.allReady ? (
                            <span className="di-nv-ready">SenseVoice + 声纹就绪</span>
                          ) : voiceLiveStatus?.models?.downloading ? (
                            <span className="di-nv-dl">
                              <Loader2 size={10} className="spin" />
                              {voiceLiveStatus.models.downloadStage} {voiceLiveStatus.models.downloadProgress}%
                            </span>
                          ) : (
                            <button
                              type="button"
                              className="di-nv-mini-btn"
                              onClick={() => onDownloadVoiceModels?.()}
                              title="下载本地 SenseVoice 双语识别 + Silero VAD + 3D-Speaker 声纹（约 190MB；未下载前也可直接走云端快速音频）"
                            >
                              <Download size={10} />
                              <span>下本地模型</span>
                            </button>
                          )}
                        </div>
                      )}

                      <div className="di-nv-subrow">
                        <span className="di-nv-lbl">类 Siri 唤醒</span>
                        <div className="di-nv-chips">
                          <button type="button" className={wakeWordEnabled ? "active" : ""} onClick={() => onUpdateVoiceLiveConfig?.({ wakeWordEnabled: !wakeWordEnabled })}>{wakeWordEnabled ? "唤醒词待机：开" : "唤醒词待机：关"}</button>
                          <button type="button" className={wakeChimeEnabled ? "active" : ""} onClick={() => onUpdateVoiceLiveConfig?.({ wakeChimeEnabled: !wakeChimeEnabled })}>{wakeChimeEnabled ? "叮咚提示音：开" : "提示音：关"}</button>
                          {siriStandby && <button type="button" className="active" onClick={() => nativeVoice?.wakeNow?.()}>立即唤醒</button>}
                          {siriAwake && wakeWordEnabled && <button type="button" onClick={() => nativeVoice?.enterSleep?.("manual")}>回到待机</button>}
                          {(siriStandby || siriAwake) && <button type="button" onClick={() => nativeVoice?.stop?.()}>彻底关麦</button>}
                        </div>
                      </div>
                      {wakeWordEnabled && (
                        <>
                          <div className="di-nv-subrow">
                            <span className="di-nv-lbl">唤醒人设</span>
                            <div className="di-nv-chips">
                              {(["jarvi", "steve", "gamecraft"] as WakePresetId[]).map((pid) => (
                                <button key={pid} type="button" className={activeWakePreset === pid ? "active" : ""} onClick={() => { const words = WAKE_WORD_PRESETS[pid].words; setWakeWordsDraft(words.join(", ")); onUpdateVoiceLiveConfig?.({ wakePreset: pid, wakeWords: words }); }}>{WAKE_WORD_PRESETS[pid].label}</button>
                              ))}
                            </div>
                          </div>
                          <div className="di-nv-subrow">
                            <span className="di-nv-lbl">唤醒词</span>
                            <input className="di-nv-wake-input" value={wakeWordsDraft} onChange={(e) => setWakeWordsDraft(e.target.value)} onBlur={() => { const arr = wakeWordsDraft.split(/[,，;；]+/).map((s) => s.trim()).filter(Boolean); if (arr.length) onUpdateVoiceLiveConfig?.({ wakePreset: "custom", wakeWords: arr }); }} onKeyDown={(e) => { if (e.key === "Enter") (e.target as HTMLInputElement).blur(); }} placeholder="贾维, Jarvi, 史蒂夫, Steve, GameCraft" />
                          </div>
                        </>
                      )}
                      {effEngine !== "local_hybrid" && (
                        <div className="di-nv-subrow">
                          <span className="di-nv-lbl">实时模型</span>
                          <div className="di-nv-chips">
                            {(voiceLiveStatus?.availableLiveModels || [
                              "gemini-4-live",
                              "gemini-live-1",
                              "gemini-live-duplex-1",
                              "gemini-3.8-live",
                              "gemini-3.1-flash-live-preview",
                              "gemini-2.5-flash-native-audio-latest",
                            ]).map((m) => (
                                <button
                                  key={m}
                                  type="button"
                                  className={voiceLiveStatus?.settings?.liveModel === m ? "active" : ""}
                                  title={
                                    m === "gemini-4-live"
                                      ? "Gemini 4 Live · 连接成功后显示实际模型"
                                      : m === "gemini-live-1"
                                      ? "Gemini Live 1"
                                      : m === "gemini-live-duplex-1"
                                      ? "全双工边看边听边说（Live Interactions API，适合共创评审）"
                                      : m
                                  }
                                  onClick={() => {
                                    onUpdateVoiceLiveConfig?.({ liveModel: m });
                                  }}
                                >
                                  {m === "gemini-live-1"
                                    ? "Live 1"
                                    : m === "gemini-live-duplex-1"
                                    ? "Duplex 1"
                                    : m
                                        .replace("gemini-", "")
                                        .replace("-native-audio-latest", " Native")
                                        .replace("-flash-live-preview", " Live")
                                        .replace("-live", " Live")}
                                </button>
                              ))}
                            <button
                              type="button"
                              className={voiceLiveStatus?.settings?.ttsEnabled ? "active" : ""}
                              title="默认静音仅在灵动岛显示文字；点击可开启语音助手声音播报"
                              onClick={() =>
                                onUpdateVoiceLiveConfig?.({
                                  ttsEnabled: !voiceLiveStatus?.settings?.ttsEnabled,
                                })
                              }
                            >
                              {voiceLiveStatus?.settings?.ttsEnabled ? "🔊 播报" : "🔇 仅文字"}
                            </button>
                            <button
                              type="button"
                              className={voiceLiveStatus?.settings?.visionFeedEnabled !== false ? "active" : ""}
                              title="开启后会在开口/切镜时自动按需推送实时 3D 关键帧给 Live 模型（省 TPM 防撞限）"
                              onClick={() =>
                                onUpdateVoiceLiveConfig?.({
                                  visionFeedEnabled: voiceLiveStatus?.settings?.visionFeedEnabled === false,
                                })
                              }
                            >
                              👁 3D直推
                            </button>
                            {(voiceLiveStatus?.keyCount || 0) > 1 && (
                              <span
                                style={{
                                  fontSize: 10,
                                  padding: "2px 6px",
                                  borderRadius: 999,
                                  background: "rgba(56,189,248,0.16)",
                                  color: "#7dd3fc",
                                  border: "1px solid rgba(56,189,248,0.35)",
                                }}
                                title="已启用多账号 API Key 自动轮换 + 限流无感降级"
                              >
                                Key {voiceLiveStatus?.activeKeyIndex || 1}/{voiceLiveStatus?.keyCount}
                              </span>
                            )}
                          </div>
                        </div>
                      )}

                      {voiceLiveStatus?.fallbackNotice && (
                        <div className="di-nv-notice">⚡ {voiceLiveStatus.fallbackNotice}</div>
                      )}

                      {voiceErr && (
                        <div className="di-nv-error">
                          <span>⚠️ {voiceErr}</span>
                          {(/系统|权限|permission|denied|notallowed/i.test(voiceErr)) && (
                            <button
                              type="button"
                              className="di-nv-err-btn"
                              onClick={(e) => {
                                e.stopPropagation();
                                apiFetch("/api/system/open-mic-settings", {
                                  method: "POST",
                                }).catch(() => {});
                              }}
                            >
                              打开系统麦克风设置
                            </button>
                          )}
                        </div>
                      )}

                      {lastLiveTr && (
                        <div className="di-nv-whisper">
                          <span className={`di-nv-tag ${lastLiveTr.decision === "ignore" ? "muted" : lastLiveTr.decision === "suggest" ? "amber" : "ok"}`}>
                            {lastLiveTr.speaker !== "owner"
                              ? "旁人忽略"
                              : lastLiveTr.decision === "ignore"
                              ? "闲聊静默"
                              : lastLiveTr.decision === "suggest"
                              ? "无声建议"
                              : "我"}
                          </span>
                          <span className="di-nv-txt" title={lastLiveTr.text}>
                            {lastLiveTr.text}
                          </span>
                        </div>
                      )}

                      {aiLiveText && (
                        <div className="di-nv-whisper">
                          <span className="di-nv-tag cyan">AI</span>
                          <span className="di-nv-txt" title={aiLiveText}>
                            {aiLiveText}
                          </span>
                        </div>
                      )}
                    </div>
                  )}

                  {/* Top Monitor Duo: Live Studio Mini-Viewport + Quota Ring & Live Connections */}
                  <div className="di-hero-row">
                    {/* Left: Studio Viewport Live Mini-Card */}
                    <div className="di-monitor-card">
                      <button
                        type="button"
                        className="di-thumb-box"
                        onClick={() => {
                          onClose();
                          onOpenSnapshot();
                        }}
                        title="点击切到右侧实机视口查看"
                      >
                        {previewSnapshot?.imageUrl ? (
                          <img src={previewSnapshot.imageUrl} alt={previewSnapshot.title || "Studio 实机"} />
                        ) : (
                          <div className="di-thumb-empty">
                            <JarvisMiniMorphOrb
                              state={jarvisMorphState}
                              energy={jarvisEnergy}
                              connected={studioConnected || mcpReady}
                              size={24}
                              testId="jarvis-thumb-orb"
                            />
                            <span>暂无实机画面</span>
                          </div>
                        )}
                        <span className={`di-live-tag ${studioConnected ? "on" : ""}`}>
                          <span className="di-live-dot" />
                          {studioConnected ? "STUDIO LIVE" : "OFFLINE"}
                        </span>
                      </button>

                      <div className="di-quick-pair">
                        <button
                          type="button"
                          className="di-pill-act"
                          onClick={() => {
                            onClose();
                            onQuickCapture();
                          }}
                          title="立刻抓取 Roblox Studio 实机快照"
                        >
                          <Camera size={12} />
                          <span>抓图</span>
                        </button>
                        <button
                          type="button"
                          className="di-pill-act primary"
                          onClick={() => {
                            onClose();
                            onQuickPlaytest();
                          }}
                          title="启动实机 Playtest 验证玩法并查错"
                        >
                          <Play size={10} fill="currentColor" />
                          <span>Playtest</span>
                        </button>
                      </div>
                    </div>

                    {/* Right: SVG Quota Ring + 3 Interactive Connection Chips */}
                    <div className="di-telemetry-col">
                      <button
                        type="button"
                        className="di-quota-card"
                        onClick={() => {
                          onClose();
                          onOpenUsage();
                        }}
                        title="查看实时订阅额度与 CLI 详情"
                      >
                        <div className="di-ring-wrap">
                          <svg width="44" height="44" viewBox="0 0 44 44" shapeRendering="geometricPrecision">
                            <circle
                              cx="22"
                              cy="22"
                              r={ringR}
                              fill="none"
                              className="di-ring-track"
                              strokeWidth="3.5"
                            />
                            <circle
                              cx="22"
                              cy="22"
                              r={ringR}
                              fill="none"
                              stroke={quotaTone}
                              strokeWidth="3.5"
                              strokeLinecap="round"
                              strokeDasharray={ringCirc}
                              strokeDashoffset={ringDash}
                              transform="rotate(-90 22 22)"
                              style={{ transition: "stroke-dashoffset 360ms cubic-bezier(0.22, 1, 0.36, 1)" }}
                            />
                          </svg>
                          <span className="di-ring-val mono">
                            {quotaPct != null ? `${quotaPct}%` : "--"}
                          </span>
                        </div>
                        <div className="di-quota-meta">
                          <div className="di-quota-title">订阅额度</div>
                          <div className="di-quota-sub mono">
                            {primaryQuota
                              ? `${primaryQuota.group} · ${primaryQuota.window.replace("Limit Remaining", "").trim()}`
                              : usageSnap?.headline || "点击查看详情"}
                          </div>
                        </div>
                      </button>

                      <div className="di-conn-row">
                        <button
                          type="button"
                          className={`di-conn-chip ${studioConnected ? "ok" : ""}`}
                          onClick={onRefreshStudio}
                          title={`${studioLabel} · 点击重新探测`}
                        >
                          <span className={`di-led ${studioConnected ? "ok" : ""}`} />
                          <span>Studio</span>
                        </button>
                        <button
                          type="button"
                          className={`di-conn-chip ${proxyOnline ? "ok" : ""}`}
                          onClick={() => {
                            onClose();
                            onOpenProxy();
                          }}
                          title="点击切换网络代理节点"
                        >
                          <Wifi size={11} />
                          <span>{proxyStatus?.mode === "direct" ? "直连" : proxyOnline ? "代理" : "网络"}</span>
                        </button>
                        <button
                          type="button"
                          className={`di-conn-chip ${mcpPending > 0 ? "warn" : mcpReady ? "cyan" : ""}`}
                          onClick={() => {
                            onClose();
                            onOpenMcp("gemini");
                          }}
                          title="内置常驻 MCP 网关与授权"
                        >
                          <Globe size={11} />
                          <span>{mcpPending > 0 ? `MCP·${mcpPending}` : "MCP"}</span>
                        </button>
                        <button
                          type="button"
                          className={`di-conn-chip ${voiceExternal ? "ok" : ""}`}
                          onClick={() => {
                            onClose();
                            onOpenMcp("voice");
                          }}
                          title="AI 语音直控接口（Freefall / Opensky / Skydive 免点屏接入）"
                        >
                          <Mic size={11} />
                          <span>{voiceExternal ? "语音中" : "语音口"}</span>
                        </button>
                        {onOpenCockpit && (
                          <button
                            type="button"
                            className={`di-conn-chip ${cockpitAccounts?.running ? "ok" : ""}`}
                            onClick={() => {
                              onClose();
                              onOpenCockpit();
                            }}
                            title={
                              cockpitAccounts?.running
                                ? `Antigravity 当前账号：${cockpitAccounts.currentEmail || "已连接"}（点击切换）`
                                : "通过 Cockpit Tools 一键切换 Antigravity 账号"
                            }
                          >
                            <UserRound size={11} />
                            <span>切号</span>
                          </button>
                        )}
                      </div>
                    </div>
                  </div>

                  {/* Action Dock — 4x2 Apple Liquid Glass Control Tiles */}
                  <div className="di-dock">
                    <button
                      type="button"
                      className={`di-dock-btn ${drawerTab === "diff" ? "active" : ""}`}
                      onClick={() => {
                        onClose();
                        onToggleDrawer("diff");
                      }}
                    >
                      <GitBranch size={14} />
                      <span>代码审查</span>
                      {diffCount > 0 && <em className="di-dock-badge mono">{diffCount}</em>}
                    </button>
                    <button
                      type="button"
                      className={`di-dock-btn ${drawerTab === "files" ? "active" : ""}`}
                      onClick={() => {
                        onClose();
                        onToggleDrawer("files");
                      }}
                    >
                      <FolderOpen size={14} />
                      <span>项目文件</span>
                    </button>
                    <button
                      type="button"
                      className={`di-dock-btn ${drawerTab === "builds" ? "active" : ""}`}
                      onClick={() => {
                        onClose();
                        onToggleDrawer("builds");
                      }}
                    >
                      <ListChecks size={14} />
                      <span>构建清单</span>
                      {builds.steps.length > 0 && (
                        <em className="di-dock-badge mono">
                          {doneBuilds}/{builds.steps.length}
                        </em>
                      )}
                    </button>
                    <button
                      type="button"
                      className={`di-dock-btn ${drawerTab === "workflow" ? "active" : ""}`}
                      onClick={() => {
                        onClose();
                        onToggleDrawer("workflow");
                      }}
                    >
                      <History size={14} />
                      <span>运行记忆</span>
                    </button>
                    <button
                      type="button"
                      className="di-dock-btn"
                      onClick={() => {
                        onClose();
                        onOpenWorkers();
                      }}
                    >
                      <Users size={14} />
                      <span>并行团队</span>
                      {(workingCount > 0 || needsYouCount > 0 || workersTotal > 0) && (
                        <em className="di-dock-badge mono">
                          {workingCount > 0 ? workingCount : needsYouCount > 0 ? `!${needsYouCount}` : workersTotal}
                        </em>
                      )}
                    </button>
                    <button
                      type="button"
                      className="di-dock-btn"
                      onClick={() => {
                        onClose();
                        onOpenCommandPalette();
                      }}
                    >
                      <Search size={14} />
                      <span>命令面板</span>
                    </button>
                    <button
                      type="button"
                      className="di-dock-btn"
                      onClick={() => {
                        onClose();
                        onOpenSettings("models");
                      }}
                    >
                      <Settings size={14} />
                      <span>模型通道</span>
                    </button>
                    <button
                      type="button"
                      className={`di-dock-btn ${leftViewMode === "gemini_web" ? "active" : ""}`}
                      onClick={() => {
                        onClose();
                        onToggleWebCompanion();
                      }}
                    >
                      <Sparkles size={14} />
                      <span>{leftViewMode === "gemini_web" ? "回标准对话" : "网页伴侣"}</span>
                    </button>
                  </div>

                  {/* Bottom Whisper Bar: Theme + Snap Home / Update / Tray */}
                  <div className="di-foot">
                    <div className="di-theme-seg">
                      <button
                        type="button"
                        className={themePref === "system" ? "active" : ""}
                        onClick={() => onChangeTheme("system")}
                      >
                        <Monitor size={11} /> 自动
                      </button>
                      <button
                        type="button"
                        className={themePref === "light" ? "active" : ""}
                        onClick={() => onChangeTheme("light")}
                      >
                        <Sun size={11} /> 浅色
                      </button>
                      <button
                        type="button"
                        className={themePref === "dark" ? "active" : ""}
                        onClick={() => onChangeTheme("dark")}
                      >
                        <Moon size={11} /> 深色
                      </button>
                    </div>

                    {isDisplaced ? (
                      <button
                        type="button"
                        className="di-foot-btn"
                        onClick={() => snapBackHome()}
                        title="也可直接双击灵动岛顶栏自动归位"
                      >
                        <RotateCcw size={11} />
                        <span>回到顶部居中</span>
                      </button>
                    ) : hasUpdate ? (
                      <button
                        type="button"
                        className="di-foot-btn ok"
                        onClick={() => {
                          onClose();
                          onOpenSettings("general");
                        }}
                      >
                        <ArrowUpCircle size={11} />
                        <span>更新 v{updaterState?.checkResult?.latestVersion}</span>
                      </button>
                    ) : canHideToTray ? (
                      <button
                        type="button"
                        className="di-foot-btn"
                        onClick={() => {
                          onClose();
                          onHideToTray();
                        }}
                      >
                        <Minus size={11} />
                        <span>隐藏托盘</span>
                      </button>
                    ) : null}
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>

        {/* Split-Island Liquid Glass Satellite Bubble (双岛分离 · 随主岛联动移动) */}
        {!open && voicePendingApproval ? (
          <div className="di-sat-group">
            <button
              type="button"
              className="di-satellite kind-warn"
              onClick={() => onResolveVoiceApproval?.(voicePendingApproval.id, true)}
              title={`放行：${voicePendingApproval.title}`}
            >
              <Check size={12} />
              <span>放行</span>
            </button>
            <button
              type="button"
              className="di-satellite kind-diff"
              onClick={() => onResolveVoiceApproval?.(voicePendingApproval.id, false)}
              title="拒绝本次语音写入"
            >
              <X size={12} />
            </button>
          </div>
        ) : !open && voicePendingHuman ? (
          <button
            type="button"
            className="di-satellite kind-update"
            onClick={() => onCompleteVoiceHuman?.(voicePendingHuman.id)}
            title={voicePendingHuman.prompt}
          >
            <Hand size={12} />
            <span>交回语音</span>
          </button>
        ) : !open && voiceLiveSuggestion ? (
          <div className="di-sat-group di-suggest-pill" title="中置信度无声建议 · 顺嘴说“嗯”或点击执行，5秒自动淡出">
            <button
              type="button"
              className="di-satellite kind-update"
              onClick={() => onAcceptVoiceSuggestion?.(voiceLiveSuggestion.id)}
            >
              <Sparkles size={11} />
              <span>{voiceLiveSuggestion.label}</span>
            </button>
            <button
              type="button"
              className="di-satellite kind-diff"
              onClick={() => onDismissVoiceSuggestion?.()}
              title="忽略建议"
            >
              <X size={11} />
            </button>
          </div>
        ) : satellite ? (
          <button
            type="button"
            className={`di-satellite kind-${satellite.kind}`}
            onClick={satellite.onClick}
            title={satellite.title}
          >
            {satellite.icon}
            <span className="mono">{satellite.text}</span>
          </button>
        ) : null}
      </div>
    </div>,
    document.body,
  );
});
