import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  AlertTriangle,
  ArrowDownToLine,
  ArrowLeft,
  ArrowUp,
  Box,
  Camera,
  Check,
  CheckCircle2,
  Columns2,
  Copy,
  Crosshair,
  Download,
  Eye,
  EyeOff,
  FileCode2,
  Film,
  GripVertical,
  Hand,
  Layers,
  Loader2,
  Lock,
  Map as MapIcon,
  Maximize,
  Minus,
  Play,
  Plus,
  Radio,
  RefreshCw,
  Send,
  ShieldAlert,
  SlidersHorizontal,
  Smartphone,
  Sparkles,
  Square,
  X,
} from "lucide-react";
import { api, CancelableOp, isAbortError } from "../api";
import { PanelToggleIcon } from "./PanelToggleIcon";
import { BeforeAfterSlider } from "./BeforeAfterSlider";
import { setActiveDragItem, startNativeCanvasDrag } from "../dragBridge";
import { useDraggablePanel } from "../hooks/useDraggablePanel";
import {
  alignClosedRing,
  interpolateRingsToSvgPath,
  resampleClosedPoly,
  samplePointRing,
  sampleRectPerimeter,
  type Pt2,
} from "../utils/contourMorph";
import { DestroyPartFxOverlay } from "./DestroyPartFxOverlay";
import { LiveStudioViewport } from "./LiveStudioViewport";
import { PopoverMenu } from "./PopoverMenu";
import type {
  AttachedPickDraft,
  DestroyFxEvent,
  DestroyFxItem,
  MapDirectorState,
  QaModelReport,
  QaScriptReport,
  QaSecurityReport,
  QaUiReport,
  Snapshot,
  SpatialPick,
  SpatialRegion,
  StudioTunableObject,
  VisualEvolutionRecord,
} from "../types";

interface Props {
  projectId: string;
  snapshots: Snapshot[];
  activeSnapshot: Snapshot | null;
  mapDirector: MapDirectorState | null;
  liveEvolution?: VisualEvolutionRecord | null;
  externalRestorePick?: { pick: SpatialPick; focusedPartPaths?: string[]; nonce: number } | null;
  onExternalRestoreHandled?: () => void;
  captureTrigger?: number;
  decomposeTrigger?: number;
  onCaptureHandled?: () => void;
  onDecomposeHandled?: () => void;
  destroyFx?: DestroyFxEvent | null;
  destroyedBySnapshot?: Record<string, DestroyFxItem[]>;
  onSelectSnapshot: (snap: Snapshot) => void;
  onSnapshotCreated: (snap: Snapshot) => void;
  onSnapshotsAdded?: (snaps: Snapshot[], focusSnap: Snapshot) => void;
  onSnapshotUpdated: (snap: Snapshot) => void;
  onDeleteSnapshot?: (snap: Snapshot) => Promise<void> | void;
  onAttachPick: (draft: AttachedPickDraft) => void;
  onQuickSendPick: (draft: AttachedPickDraft, prompt: string) => void;
  onSendToGeminiWeb?: (payload: {
    snapshotId?: string;
    imagePath?: string;
    pickIds?: string[];
    note?: string;
    copyMode?: "auto" | "image" | "text";
    autoPaste?: boolean;
  }) => void;
  onSendPrompt: (prompt: string) => void;
  onLockCamera: (snapshotId?: string) => void;
  onOpenMapWizard: () => void;
  onToast: (msg: string) => void;
  studioConnected: boolean;
  onEntityPicked?: (path: string) => void;
  liveStreamMode?: boolean;
  onToggleLiveStream?: () => void;
  zenMode?: boolean;
  onToggleZenMode?: () => void;
}

const CAMERA_PRESETS = [
  { value: "current", label: "当前 Studio 镜头", sub: "默认按你正在看的角度直接抓拍" },
  { value: "reference_match", label: "对齐效果图机位", sub: "复原已锁定的对比视角，1:1 像素对照" },
  { value: "hero_34", label: "黄金 3/4 视角（防遮挡）", sub: "自动避开树冠与墙体，适合主场景展示" },
  { value: "eye_level", label: "玩家平视体验", sub: "人眼高度 Y+6.5，检查沉浸感与比例" },
  { value: "overview_45", label: "45° 全局鸟瞰", sub: "俯瞰整片地形起伏与动线布局" },
];

const PIN_QUICK_CHIPS: Array<{ label: string; text: string; danger?: boolean }> = [
  { label: "删除此部件", text: "删掉这个部件", danger: true },
  { label: "单独渲染检查", text: "请在 Roblox Studio 中把选中的这个模型单独隔离渲染四视图放到画布里给我检查，并分析它的比例、穿模与材质细节。" },
  { label: "贴地对齐", text: "检查并把这里精确贴地对齐，避免悬空或下沉穿模。" },
  { label: "换材质配色", text: "对照目标效果图优化这一处部件的材质粗糙度与色彩层次，让画面更融合。" },
  { label: "排查穿模", text: "检查该坐标附近所有子部件与相邻物体是否有穿模或比例失调，做精准微调。" },
  { label: "替换精致资产", text: "把当前选中的这处元素替换为更精致协调的资产并保持射线贴地落位。" },
];

function polygonsToSvgPath(polys: Array<Array<[number, number]>>): string {
  return polys
    .filter((p) => Array.isArray(p) && p.length >= 3)
    .map((poly) => {
      const cmds = poly.map(([u, v], i) => `${i === 0 ? "M" : "L"}${(u * 1000).toFixed(1)},${(v * 1000).toFixed(1)}`);
      return `${cmds.join(" ")} Z`;
    })
    .join(" ");
}

function regionPolygons(reg: SpatialRegion): Array<Array<[number, number]>> {
  if (Array.isArray(reg.polygons) && reg.polygons.length > 0) return reg.polygons;
  if (Array.isArray(reg.box) && reg.box.length === 4) {
    const [u1, v1, u2, v2] = reg.box;
    return [[[u1, v1], [u2, v1], [u2, v2], [u1, v2]]];
  }
  return [];
}

function pointInPolygon(u: number, v: number, poly: Array<[number, number]>): boolean {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const xi = poly[i][0];
    const yi = poly[i][1];
    const xj = poly[j][0];
    const yj = poly[j][1];
    const intersect = yi > v !== yj > v && u < ((xj - xi) * (v - yi)) / (yj - yi || 1e-9) + xi;
    if (intersect) inside = !inside;
  }
  return inside;
}

function polygonArea(poly: Array<[number, number]>): number {
  let acc = 0;
  for (let i = 0; i < poly.length; i++) {
    const [x1, y1] = poly[i];
    const [x2, y2] = poly[(i + 1) % poly.length];
    acc += x1 * y2 - x2 * y1;
  }
  return Math.abs(acc) * 0.5;
}

function PathBreadcrumbs({ path }: { path: string }) {
  const segs = path.split(".").filter(Boolean);
  return (
    <div className="breadcrumb-path">
      {segs.map((seg, i) => (
        <React.Fragment key={`${seg}_${i}`}>
          {i > 0 && <span className="breadcrumb-sep">▸</span>}
          <span className={i === segs.length - 1 ? "breadcrumb-leaf" : ""}>{seg}</span>
        </React.Fragment>
      ))}
    </div>
  );
}

export const SpatialViewport: React.FC<Props> = ({
  projectId,
  snapshots,
  activeSnapshot,
  mapDirector,
  liveEvolution = null,
  externalRestorePick = null,
  onExternalRestoreHandled,
  captureTrigger,
  decomposeTrigger,
  onCaptureHandled,
  onDecomposeHandled,
  destroyFx = null,
  destroyedBySnapshot,
  onSelectSnapshot,
  onSnapshotCreated,
  onSnapshotsAdded,
  onSnapshotUpdated,
  onDeleteSnapshot,
  onAttachPick,
  onQuickSendPick,
  onSendToGeminiWeb,
  onSendPrompt,
  onLockCamera,
  onOpenMapWizard,
  onToast,
  studioConnected,
  onEntityPicked,
  liveStreamMode = false,
  onToggleLiveStream,
  zenMode = false,
  onToggleZenMode,
}) => {
  const [tool, setTool] = useState<"select" | "pan">("select");
  const [cameraPreset, setCameraPreset] = useState<string>("current");
  const [showRegions, setShowRegions] = useState(true);
  const [showAllOutlines, setShowAllOutlines] = useState(false);
  const [hoveredRegionId, setHoveredRegionId] = useState<string | null>(null);
  const [showInspector, setShowInspector] = useState(false);
  const [livePartObj, setLivePartObj] = useState<StudioTunableObject | null>(null);
  const [tuningPartBusy, setTuningPartBusy] = useState(false);
  const [showEvoCompare, setShowEvoCompare] = useState(false);
  const [showFilmstrip, setShowFilmstrip] = useState(true);
  const [hoverDelSnapId, setHoverDelSnapId] = useState<string | null>(null);
  const [qaBusy, setQaBusy] = useState<"" | "scripts" | "models" | "security" | "ui" | "install">("");
  const [qaReport, setQaReport] = useState<
    | { kind: "scripts"; data: QaScriptReport }
    | { kind: "models"; data: QaModelReport }
    | { kind: "security"; data: QaSecurityReport }
    | { kind: "ui"; data: QaUiReport }
    | null
  >(null);
  const [qaExpanded, setQaExpanded] = useState(true);
  const [deletingSnapId, setDeletingSnapId] = useState<string | null>(null);
  const hoverDelTimerRef = useRef<number | null>(null);
  const filmstripWheelCleanupRef = useRef<(() => void) | null>(null);
  const filmstripRef = useCallback((el: HTMLDivElement | null) => {
    if (filmstripWheelCleanupRef.current) {
      filmstripWheelCleanupRef.current();
      filmstripWheelCleanupRef.current = null;
    }
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      if (el.scrollWidth <= el.clientWidth + 1) return;
      const scale = e.deltaMode === 1 ? 32 : e.deltaMode === 2 ? el.clientWidth : 1;
      const dx = e.deltaX * scale;
      const dy = e.deltaY * scale;
      const delta = Math.abs(dy) >= Math.abs(dx) ? dy : dx;
      if (!delta) return;
      e.preventDefault();
      e.stopPropagation();
      el.scrollLeft += delta;
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    filmstripWheelCleanupRef.current = () => el.removeEventListener("wheel", onWheel);
  }, []);
  const activeOpsRef = useRef<Record<string, CancelableOp>>({});

  const startOp = (key: string, label: string): CancelableOp => {
    activeOpsRef.current[key]?.cancel();
    const op = new CancelableOp(label);
    activeOpsRef.current[key] = op;
    return op;
  };

  const finishOp = (key: string, op: CancelableOp) => {
    if (activeOpsRef.current[key] === op) {
      delete activeOpsRef.current[key];
    }
  };

  const stopOp = (key: string, label?: string) => {
    const op = activeOpsRef.current[key];
    if (op) {
      op.cancel();
      delete activeOpsRef.current[key];
    }
    if (key === "pick") {
      pickSeqRef.current += 1;
      setPendingMorphBox(null);
      setGrounding(false);
    } else if (key === "refine") {
      pickSeqRef.current += 1;
      setRefining(false);
    } else if (key === "decompose") {
      setDecomposing(false);
    } else if (key === "capture") {
      setCapturing(false);
    } else if (key === "audit") {
      setAuditing(false);
    } else if (key === "qa") {
      setQaBusy("");
    } else if (key === "isolate") {
      setIsolating(false);
    } else if (key === "motion") {
      setCapturingMotion(false);
    } else if (key === "playtest") {
      setVerifyingPlay(false);
    }
    if (label) onToast(`已手动停止${label}`);
  };

  const stopAllSpatialOps = () => {
    const keys = Object.keys(activeOpsRef.current);
    for (const k of keys) {
      activeOpsRef.current[k]?.cancel();
      delete activeOpsRef.current[k];
    }
    pickSeqRef.current += 1;
    setPendingMorphBox(null);
    setCapturing(false);
    setDecomposing(false);
    setGrounding(false);
    setRefining(false);
    setIsolating(false);
    setCapturingMotion(false);
    setVerifyingPlay(false);
    setAuditing(false);
    setQaBusy("");
    onToast("已手动停止当前实机操作");
  };

  const clearHoverDelTimer = () => {
    if (hoverDelTimerRef.current !== null) {
      window.clearTimeout(hoverDelTimerRef.current);
      hoverDelTimerRef.current = null;
    }
  };

  useEffect(
    () => () => {
      clearHoverDelTimer();
      Object.values(activeOpsRef.current).forEach((op) => op.cancel());
      activeOpsRef.current = {};
    },
    []
  );
  const [capturing, setCapturing] = useState(false);
  const [decomposing, setDecomposing] = useState(false);
  const [grounding, setGrounding] = useState(false);
  const [isolating, setIsolating] = useState(false);
  const [capturingMotion, setCapturingMotion] = useState(false);
  const [verifyingPlay, setVerifyingPlay] = useState(false);
  const [auditing, setAuditing] = useState(false);
  const [showToolsMenu, setShowToolsMenu] = useState(false);
  const [auditReport, setAuditReport] = useState<any | null>(null);
  const [error, setError] = useState("");
  const [activePick, setActivePick] = useState<SpatialPick | null>(null);
  const [showPinCard, setShowPinCard] = useState(false);
  const [refineMode, setRefineMode] = useState<"none" | "add" | "exclude">("none");
  const [promptPoints, setPromptPoints] = useState<Array<{ u: number; v: number; label: 1 | 0 }>>([]);
  const [refining, setRefining] = useState(false);
  const [hoveringSelectedStroke, setHoveringSelectedStroke] = useState(false);
  const [samInfo, setSamInfo] = useState<{ ready: boolean; providerLabel: string } | null>(null);
  const [inlinePrompt, setInlinePrompt] = useState("");
  const [focusedParts, setFocusedParts] = useState<string[]>([]);
  const [partSearch, setPartSearch] = useState("");
  const [copiedCoord, setCopiedCoord] = useState(false);
  const [parentSnapshot, setParentSnapshot] = useState<Snapshot | null>(null);

  // Visual Compare Modes: none | before_after | ref_side | ref_overlay
  const [compareMode, setCompareMode] = useState<"none" | "before_after" | "ref_side" | "ref_overlay">("none");
  const [diffSplit, setDiffSplit] = useState(50);
  const [refOpacity, setRefOpacity] = useState(42);

  // Smooth Damped Zoom & Inertial Pan
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [panning, setPanning] = useState(false);
  const [shotLoaded, setShotLoaded] = useState(false);
  const shotImgRef = useRef<HTMLImageElement | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const viewRef = useRef({ zoom: 1, x: 0, y: 0 });
  viewRef.current = { zoom, x: pan.x, y: pan.y };
  const targetViewRef = useRef({ zoom: 1, x: 0, y: 0 });
  const viewAnimModeRef = useRef<"idle" | "lerp" | "inertia">("idle");
  const viewRafRef = useRef<number | null>(null);
  const viewLastTsRef = useRef(0);
  const panVelRef = useRef({ vx: 0, vy: 0, lastX: 0, lastY: 0, lastT: 0 });
  const panStartRef = useRef<{ mx: number; my: number; px: number; py: number } | null>(null);
  const spaceDownRef = useRef(false);

  const stopViewAnim = () => {
    viewAnimModeRef.current = "idle";
    if (viewRafRef.current !== null) {
      cancelAnimationFrame(viewRafRef.current);
      viewRafRef.current = null;
    }
  };

  const startViewLoop = () => {
    if (viewRafRef.current !== null) return;
    viewLastTsRef.current = performance.now();
    const tick = (now: number) => {
      const dt = Math.min(0.05, Math.max(0.004, (now - viewLastTsRef.current) / 1000));
      viewLastTsRef.current = now;
      const mode = viewAnimModeRef.current;

      if (mode === "lerp") {
        const cur = viewRef.current;
        const tgt = targetViewRef.current;
        const alpha = 1 - Math.exp(-16 * dt);
        const nz = cur.zoom + (tgt.zoom - cur.zoom) * alpha;
        const nx = cur.x + (tgt.x - cur.x) * alpha;
        const ny = cur.y + (tgt.y - cur.y) * alpha;
        if (Math.abs(tgt.zoom - nz) < 0.001 && Math.abs(tgt.x - nx) < 0.35 && Math.abs(tgt.y - ny) < 0.35) {
          viewRef.current = tgt;
          setZoom(tgt.zoom);
          setPan({ x: tgt.x, y: tgt.y });
          viewAnimModeRef.current = "idle";
          viewRafRef.current = null;
          return;
        }
        viewRef.current = { zoom: nz, x: nx, y: ny };
        setZoom(nz);
        setPan({ x: nx, y: ny });
        viewRafRef.current = requestAnimationFrame(tick);
        return;
      }

      if (mode === "inertia") {
        const v = panVelRef.current;
        const dt60 = dt * 60;
        const friction = Math.pow(0.9, dt60);
        v.vx *= friction;
        v.vy *= friction;
        if (Math.hypot(v.vx, v.vy) < 0.25) {
          v.vx = 0;
          v.vy = 0;
          viewAnimModeRef.current = "idle";
          viewRafRef.current = null;
          return;
        }
        const cur = viewRef.current;
        const next = { zoom: cur.zoom, x: cur.x + v.vx * dt60, y: cur.y + v.vy * dt60 };
        viewRef.current = next;
        targetViewRef.current = next;
        setPan({ x: next.x, y: next.y });
        viewRafRef.current = requestAnimationFrame(tick);
        return;
      }

      viewRafRef.current = null;
    };
    viewRafRef.current = requestAnimationFrame(tick);
  };

  const animateViewTo = (nextZoom: number, nextX: number, nextY: number) => {
    targetViewRef.current = { zoom: nextZoom, x: nextX, y: nextY };
    viewAnimModeRef.current = "lerp";
    startViewLoop();
  };

  useEffect(() => () => stopViewAnim(), []);

  const frameRef = useRef<HTMLDivElement | null>(null);
  const pointerStartRef = useRef<{ clientX: number; clientY: number; u: number; v: number; dragging: boolean } | null>(null);
  const [dragBox, setDragBox] = useState<[number, number, number, number] | null>(null);
  const [pendingMorphBox, setPendingMorphBox] = useState<[number, number, number, number] | null>(null);
  const [morphPathD, setMorphPathD] = useState<string>("");
  const [snapFlash, setSnapFlash] = useState(false);
  const morphRafRef = useRef<number | null>(null);
  const snapFlashTimerRef = useRef<number | null>(null);

  const hudDrag = useDraggablePanel({ storageKey: "spatial_floating_hud", containerRef: stageRef });
  const refineDrag = useDraggablePanel({ storageKey: "spatial_refine_bar", containerRef: stageRef });
  const pinCardDrag = useDraggablePanel({ storageKey: "spatial_pin_card", containerRef: stageRef, scale: zoom });
  const contourTagDrag = useDraggablePanel({ storageKey: "spatial_contour_tag", containerRef: stageRef, scale: zoom });

  const stopMorphAnim = () => {
    if (morphRafRef.current !== null) {
      cancelAnimationFrame(morphRafRef.current);
      morphRafRef.current = null;
    }
    if (snapFlashTimerRef.current !== null) {
      window.clearTimeout(snapFlashTimerRef.current);
      snapFlashTimerRef.current = null;
    }
    setMorphPathD("");
    setPendingMorphBox(null);
  };

  useEffect(() => () => stopMorphAnim(), []);

  const triggerContourMorph = (
    targetPolys: Array<Array<[number, number]>>,
    fromBox: [number, number, number, number] | null,
    fromPt: [number, number],
    onDone: () => void
  ) => {
    stopMorphAnim();
    if (!Array.isArray(targetPolys) || targetPolys.length === 0) {
      onDone();
      return;
    }
    // Morph primary (largest) silhouette polygon smoothly from the dragged box or click ring
    let primaryPoly = targetPolys[0];
    let bestArea = polygonArea(primaryPoly);
    for (let i = 1; i < targetPolys.length; i++) {
      const a = polygonArea(targetPolys[i]);
      if (a > bestArea) {
        bestArea = a;
        primaryPoly = targetPolys[i];
      }
    }
    if (!primaryPoly || primaryPoly.length < 3) {
      onDone();
      return;
    }

    const SAMPLES = 72;
    const dstRing: Pt2[] = resampleClosedPoly(primaryPoly as Pt2[], SAMPLES);
    const rawSrc: Pt2[] = fromBox
      ? sampleRectPerimeter(fromBox, SAMPLES)
      : samplePointRing(fromPt[0], fromPt[1], 0.009, SAMPLES);
    const srcRing = alignClosedRing(rawSrc, dstRing);
    const durationMs = fromBox ? 480 : 270;
    const t0 = performance.now();

    const step = (now: number) => {
      const t = Math.min(1, (now - t0) / durationMs);
      setMorphPathD(interpolateRingsToSvgPath(srcRing, dstRing, t));
      if (t < 1) {
        morphRafRef.current = requestAnimationFrame(step);
      } else {
        morphRafRef.current = null;
        setMorphPathD("");
        setSnapFlash(true);
        snapFlashTimerRef.current = window.setTimeout(() => setSnapFlash(false), 360);
        onDone();
      }
    };
    setMorphPathD(interpolateRingsToSvgPath(srcRing, dstRing, 0));
    morphRafRef.current = requestAnimationFrame(step);
  };

  const refUrl = mapDirector?.referenceUrl || "";
  const hasLockedCam = Boolean(mapDirector?.referenceCamera);
  const lastHandledCaptureRef = useRef<number>(0);
  const lastHandledDecomposeRef = useRef<number>(0);
  const activeSnapIdRef = useRef<string>(activeSnapshot?.id || "");
  activeSnapIdRef.current = activeSnapshot?.id || "";
  const activePickRef = useRef<SpatialPick | null>(activePick);
  activePickRef.current = activePick;
  const pickSeqRef = useRef<number>(0);
  const restoredForSnapRef = useRef<{ snapId: string; nonce: number } | null>(null);
  const lastRestoreNonceRef = useRef<number>(0);
  const toolsMenuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!showToolsMenu) return;
    const onDocDown = (e: MouseEvent) => {
      if (toolsMenuRef.current && !toolsMenuRef.current.contains(e.target as Node)) {
        setShowToolsMenu(false);
      }
    };
    window.addEventListener("mousedown", onDocDown);
    return () => window.removeEventListener("mousedown", onDocDown);
  }, [showToolsMenu]);

  useEffect(() => {
    api
      .getSamStatus()
      .then((res) => setSamInfo({ ready: Boolean(res.ready), providerLabel: res.providerLabel || "CPU" }))
      .catch(() => {});
  }, []);

  const runDecompose = async (snap: Snapshot, silent = false, mode: "auto" | "sam_local" | "vlm_semantic" = "auto") => {
    const op = startOp("decompose", "轮廓拆解");
    setDecomposing(true);
    setError("");
    try {
      const res = await api.decomposeSnapshot(snap.id, mode, op.control);
      if (op.cancelled) return;
      onSnapshotUpdated(res.snapshot);
      if (!silent) {
        const engTag =
          res.engine === "studio_ray_sam"
            ? "Studio 3D 射线 + SAM"
            : res.engine === "mobilesam_onnx"
            ? `本地 SAM (${samInfo?.providerLabel || "ONNX"})`
            : res.engine === "vlm_sam"
            ? "VLM 语义 + SAM 轮廓"
            : "轮廓引擎";
        onToast(`${engTag} 已拆解 ${res.vlmCount || res.snapshot.regions?.length || 0} 个可点选轮廓`);
      }
    } catch (err: any) {
      if (op.cancelled || isAbortError(err)) return;
      if (!silent) setError(err?.message || "自动拆解失败");
    } finally {
      finishOp("decompose", op);
      if (!op.cancelled) setDecomposing(false);
    }
  };

  useEffect(() => {
    stopViewAnim();
    stopMorphAnim();
    pickSeqRef.current += 1;
    setPendingMorphBox(null);
    setActivePick(null);
    setShowPinCard(false);
    setRefineMode("none");
    setPromptPoints([]);
    setHoveringSelectedStroke(false);
    setInlinePrompt("");
    setFocusedParts([]);
    setPartSearch("");
    setCompareMode("none");
    setParentSnapshot(null);
    setError("");
    setShotLoaded(false);
    setZoom(1);
    setPan({ x: 0, y: 0 });
    targetViewRef.current = { zoom: 1, x: 0, y: 0 };
    if (restoredForSnapRef.current && restoredForSnapRef.current.snapId !== activeSnapshot?.id) {
      restoredForSnapRef.current = null;
    }
    if (!activeSnapshot) return;
    const loadedRaf = requestAnimationFrame(() => {
      const img = shotImgRef.current;
      if (img && img.complete && img.naturalWidth > 0) setShotLoaded(true);
    });

    let cancelled = false;
    api
      .getSnapshot(activeSnapshot.id)
      .then((res) => {
        if (cancelled) return;
        setParentSnapshot(res.parentSnapshot || null);
        // Never overwrite an explicitly restored pick/contour (from Retry / Edit-Resend / Chip click) with default picks[0]
        if (restoredForSnapRef.current?.snapId === activeSnapshot.id) return;
        if (res.picks && res.picks.length > 0) setActivePick(res.picks[0]);
      })
      .catch(() => {});

    return () => {
      cancelled = true;
      cancelAnimationFrame(loadedRaf);
      stopMorphAnim();
    };
  }, [activeSnapshot?.id]);

  // Restore exact historical pick + glowing contour polygons when retrying, editing, or clicking a user-message pick chip
  useEffect(() => {
    if (!externalRestorePick || !activeSnapshot) return;
    if (externalRestorePick.pick.snapshot_id !== activeSnapshot.id) return;
    if (externalRestorePick.nonce === lastRestoreNonceRef.current) return;
    lastRestoreNonceRef.current = externalRestorePick.nonce;
    restoredForSnapRef.current = { snapId: activeSnapshot.id, nonce: externalRestorePick.nonce };
    stopMorphAnim();
    setPendingMorphBox(null);
    setActivePick(externalRestorePick.pick);
    setFocusedParts(externalRestorePick.focusedPartPaths || []);
    const pts = externalRestorePick.pick.anchor?.promptPoints;
    setPromptPoints(Array.isArray(pts) ? pts : []);
    setRefineMode("none");
    setShowPinCard(false);
    setSnapFlash(true);
    onExternalRestoreHandled?.();
    const t = window.setTimeout(() => setSnapFlash(false), 650);
    return () => window.clearTimeout(t);
  }, [externalRestorePick?.nonce, activeSnapshot?.id]);

  useEffect(() => {
    if (!destroyFx || !activeSnapshot) return;
    const hit = destroyFx.items.some((it) => !it.snapshotId || it.snapshotId === activeSnapshot.id);
    if (hit) {
      setShowPinCard(false);
      setActivePick(null);
      setRefineMode("none");
      stopMorphAnim();
    }
  }, [destroyFx?.id]);

  useEffect(() => {
    const val = captureTrigger || 0;
    if (val > 0 && val !== lastHandledCaptureRef.current) {
      lastHandledCaptureRef.current = val;
      onCaptureHandled?.();
      handleCaptureStudio(cameraPreset);
    } else if (val === 0) {
      lastHandledCaptureRef.current = 0;
    }
  }, [captureTrigger]);

  useEffect(() => {
    const val = decomposeTrigger || 0;
    if (val > 0 && val !== lastHandledDecomposeRef.current) {
      lastHandledDecomposeRef.current = val;
      onDecomposeHandled?.();
      if (activeSnapshot) runDecompose(activeSnapshot, false);
    } else if (val === 0) {
      lastHandledDecomposeRef.current = 0;
    }
  }, [decomposeTrigger]);

  useEffect(() => {
    const onDown = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      const inEditable = tag === "INPUT" || tag === "TEXTAREA" || (e.target as HTMLElement)?.isContentEditable;
      if (e.code === "Space" && !inEditable) {
        spaceDownRef.current = true;
      } else if (e.key === "Escape") {
        setShowToolsMenu(false);
        setRefineMode("none");
        if (!inEditable) {
          setShowPinCard(false);
          setActivePick(null);
          stopMorphAnim();
        }
      } else if ((e.key === "Backspace" || e.key === "Delete") && !inEditable) {
        if (activePickRef.current) {
          setActivePick(null);
          setShowPinCard(false);
          setRefineMode("none");
          setPromptPoints([]);
          setFocusedParts([]);
          onToast("已取消选中的轮廓");
        }
      } else if (e.key === "0" && !inEditable && !e.ctrlKey && !e.metaKey && !e.altKey) {
        animateViewTo(1, 0, 0);
      }
    };
    const onUp = (e: KeyboardEvent) => {
      if (e.code === "Space") spaceDownRef.current = false;
    };
    const onBlur = () => {
      spaceDownRef.current = false;
    };
    window.addEventListener("keydown", onDown);
    window.addEventListener("keyup", onUp);
    window.addEventListener("blur", onBlur);
    return () => {
      window.removeEventListener("keydown", onDown);
      window.removeEventListener("keyup", onUp);
      window.removeEventListener("blur", onBlur);
    };
  }, []);

  const toUV = (e: React.MouseEvent): { u: number; v: number } | null => {
    const el = frameRef.current;
    if (!el) return null;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 1 || rect.height <= 1) return null;
    const u = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    const v = Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height));
    return { u, v };
  };

  const runGroundPick = async (u: number, v: number, box: [number, number, number, number] | null = null) => {
    if (restoredForSnapRef.current && restoredForSnapRef.current.snapId !== activeSnapshot?.id) {
      restoredForSnapRef.current = null;
    }
    if (!activeSnapshot) return;
    const snapId = activeSnapshot.id;
    const seq = ++pickSeqRef.current;
    const op = startOp("pick", "选区定位");
    stopMorphAnim();
    pinCardDrag.resetOffset();
    contourTagDrag.resetOffset();
    if (box) setPendingMorphBox(box);
    setShowPinCard(false);
    setGrounding(true);
    setError("");
    try {
      const res = await api.pickSnapshot(snapId, { u, v, box, radius: 14 }, op.control);
      if (op.cancelled || pickSeqRef.current !== seq || activeSnapIdRef.current !== snapId) return;
      setPendingMorphBox(null);
      setActivePick(res.pick);
      setPromptPoints([{ u, v, label: 1 }]);
      setRefineMode("none");
      setFocusedParts([]);
      setInlinePrompt("");
      // Auto-expand sleek right-side live micro-tuner when user clicks a localized Studio part!
      const pPrimary = res.pick?.anchor?.primary;
      const pTargetFull = String(pPrimary?.ownerModel?.fullName || pPrimary?.hitInstance?.fullName || "");
      const pBox = res.pick?.anchor?.box;
      const pArea = Array.isArray(pBox) && pBox.length === 4 ? Math.abs(pBox[2] - pBox[0]) * Math.abs(pBox[3] - pBox[1]) : 0;
      if (studioConnected && pTargetFull && pArea < 0.42) {
        setShowInspector(true);
        api.listStudioTunableObjects("", pTargetFull, 4).then((r) => {
          if (r.focused) setLivePartObj(r.focused);
        }).catch(() => {});
      }
      const polys = res.pick?.anchor?.silhouette?.polygons || [];
      if (polys.length > 0) {
        triggerContourMorph(polys, box, [u, v], () => {
          if (pickSeqRef.current === seq && activeSnapIdRef.current === snapId) setShowPinCard(true);
        });
      } else {
        setShowPinCard(true);
      }
    } catch (err: any) {
      if (op.cancelled || isAbortError(err) || pickSeqRef.current !== seq || activeSnapIdRef.current !== snapId) return;
      setPendingMorphBox(null);
      setError(err?.message || "反查三维坐标失败");
    } finally {
      finishOp("pick", op);
      if (!op.cancelled && pickSeqRef.current === seq) setGrounding(false);
    }
  };

  const applyRefinePoints = async (nextPoints: Array<{ u: number; v: number; label: 1 | 0 }>, keepCardHidden = true) => {
    if (!activeSnapshot || !activePick || nextPoints.length === 0) return;
    const snapId = activeSnapshot.id;
    const seq = ++pickSeqRef.current;
    const op = startOp("refine", "轮廓精修");
    setPromptPoints(nextPoints);
    setRefining(true);
    try {
      const res = await api.refineSegment(
        snapId,
        {
          pick_id: activePick.id,
          prompt_points: nextPoints,
        },
        op.control
      );
      if (op.cancelled || pickSeqRef.current !== seq || activeSnapIdRef.current !== snapId) return;
      if (res.pick) {
        setActivePick(res.pick);
      } else if (res.silhouette) {
        setActivePick((prev) =>
          prev
            ? {
                ...prev,
                box: res.silhouette.box || prev.box,
                anchor: {
                  ...prev.anchor,
                  silhouette: { ...(prev.anchor?.silhouette || {}), ...res.silhouette },
                },
              }
            : prev
        );
      }
      if (!keepCardHidden) setShowPinCard(true);
    } catch (err: any) {
      if (op.cancelled || isAbortError(err) || pickSeqRef.current !== seq || activeSnapIdRef.current !== snapId) return;
      onToast(`轮廓精修失败：${err?.message || "请重试"}`);
    } finally {
      finishOp("refine", op);
      if (!op.cancelled && pickSeqRef.current === seq) setRefining(false);
    }
  };

  const handleCaptureStudio = async (presetOverride?: string) => {
    const usePreset = presetOverride || cameraPreset;
    const op = startOp("capture", "实机抓拍");
    setCapturing(true);
    setError("");
    try {
      const label = CAMERA_PRESETS.find((p) => p.value === usePreset)?.label || "Roblox Studio 实机快照";
      const res = await api.captureStudio(
        {
          project_id: projectId,
          title: `实机 · ${label}`,
          parent_snapshot_id: activeSnapshot?.source === "roblox_studio" ? activeSnapshot.id : "",
          camera_preset: usePreset,
        },
        op.control
      );
      if (op.cancelled) return;
      onSnapshotCreated(res.snapshot);
      onToast(`已按「${label}」抓取实机快照并自动投影热区`);
    } catch (err: any) {
      if (op.cancelled || isAbortError(err)) return;
      setError(err?.message || "抓拍 Roblox Studio 失败，请确认 Studio 已打开并开启 Assistant / MCP。");
    } finally {
      finishOp("capture", op);
      if (!op.cancelled) setCapturing(false);
    }
  };

  const handleRunAudit = async () => {
    const op = startOp("audit", "场景体检");
    setAuditing(true);
    setError("");
    try {
      const res = await api.auditLiveScene(projectId, op.control);
      if (op.cancelled) return;
      setAuditReport(res.audit);
      const fc = res.audit?.floatingCount || 0;
      const gc = res.audit?.primitiveGreyBlockCount || 0;
      onToast(`体检完成：发现 ${fc} 处悬空模型、${gc} 块灰色白模`);
    } catch (err: any) {
      if (op.cancelled || isAbortError(err)) return;
      setError(err?.message || "场景体检失败（请确认 Roblox Studio 已连接）");
    } finally {
      finishOp("audit", op);
      if (!op.cancelled) setAuditing(false);
    }
  };

  const handleRunScriptQa = async () => {
    const op = startOp("qa", "脚本检查");
    setQaBusy("scripts");
    setError("");
    try {
      const res = await api.qaCheckScripts({ project_id: projectId, all_files: true }, op.control);
      if (op.cancelled) return;
      setQaReport({ kind: "scripts", data: res });
      setQaExpanded(!res.passed || (res.warnings?.length || 0) > 0);
      onToast(res.summary);
    } catch (err: any) {
      if (op.cancelled || isAbortError(err)) return;
      setError(err?.message || "离线脚本检查失败");
    } finally {
      finishOp("qa", op);
      if (!op.cancelled) setQaBusy("");
    }
  };

  const handleInstallScriptTools = async () => {
    const op = startOp("qa", "工具安装");
    setQaBusy("install");
    setError("");
    try {
      const res = await api.qaInstallScriptTools({ project_id: projectId }, op.control);
      if (op.cancelled) return;
      onToast(res.summary || "检查工具安装完成");
      if (res.installed && res.installed.length > 0) {
        const recheck = await api.qaCheckScripts({ project_id: projectId, all_files: true }, op.control);
        if (!op.cancelled) setQaReport({ kind: "scripts", data: recheck });
      }
    } catch (err: any) {
      if (op.cancelled || isAbortError(err)) return;
      setError(err?.message || "安装离线脚本检查器失败（请检查网络/代理）");
    } finally {
      finishOp("qa", op);
      if (!op.cancelled) setQaBusy("");
    }
  };

  const handleRunModelQa = async () => {
    const op = startOp("qa", "模型全检");
    setQaBusy("models");
    setError("");
    try {
      const res = await api.qaCheckModel({ project_id: projectId }, op.control);
      if (op.cancelled) return;
      setQaReport({ kind: "models", data: res });
      setQaExpanded(!res.passed || (res.warningCount || 0) > 0);
      onToast(res.summary);
    } catch (err: any) {
      if (op.cancelled || isAbortError(err)) return;
      setError(err?.message || "3D 模型入库预检失败");
    } finally {
      finishOp("qa", op);
      if (!op.cancelled) setQaBusy("");
    }
  };

  const handleRunSecurityQa = async () => {
    const op = startOp("qa", "防外挂压测");
    setQaBusy("security");
    setError("");
    try {
      const res = await api.qaCheckSecurity({ project_id: projectId, stop_after: true }, op.control);
      if (op.cancelled) return;
      setQaReport({ kind: "security", data: res });
      setQaExpanded(!res.passed || (res.findings?.length || 0) > 0);
      onToast(res.summary);
    } catch (err: any) {
      if (op.cancelled || isAbortError(err)) return;
      setError(err?.message || "防外挂安全压测失败");
    } finally {
      finishOp("qa", op);
      if (!op.cancelled) setQaBusy("");
    }
  };

  const handleRunUiQa = async () => {
    const op = startOp("qa", "多屏 UI 体检");
    setQaBusy("ui");
    setError("");
    try {
      const res = await api.qaCheckUi({ project_id: projectId }, op.control);
      if (op.cancelled) return;
      setQaReport({ kind: "ui", data: res });
      setQaExpanded(!res.passed || (res.findings?.length || 0) > 0);
      if (res.snapshot) {
        onSnapshotCreated(res.snapshot);
      }
      onToast(res.summary);
    } catch (err: any) {
      if (op.cancelled || isAbortError(err)) return;
      setError(err?.message || "多屏 UI 适配体检失败");
    } finally {
      finishOp("qa", op);
      if (!op.cancelled) setQaBusy("");
    }
  };

  const handleIsolateRender = async (overridePath?: string, overrideQuery?: string) => {
    if (restoredForSnapRef.current && restoredForSnapRef.current.snapId !== activeSnapshot?.id) {
      restoredForSnapRef.current = null;
    }
    if (!activeSnapshot) return;
    const tPath =
      overridePath ||
      activePick?.anchor?.isolatedFrom ||
      activePick?.anchor?.primary?.ownerModel?.fullName ||
      activePick?.anchor?.primary?.hitInstance?.fullName ||
      "";
    const tQuery =
      overrideQuery ||
      activePick?.anchor?.primary?.ownerModel?.name ||
      activePick?.anchor?.primary?.hitInstance?.name ||
      activePick?.anchor?.silhouette?.label ||
      "";
    if (!tPath && !tQuery) {
      onToast("请先点击选择一个要检查的模型或区域");
      return;
    }
    const op = startOp("isolate", "隔离四视图渲染");
    setIsolating(true);
    setShowPinCard(false);
    setError("");
    try {
      const res = await api.isolateRenderModel(
        {
          project_id: projectId,
          target_path: tPath,
          query: tQuery,
          source_snapshot_id: activeSnapshot.id,
          pick_id: activePick?.id || "",
        },
        op.control
      );
      if (op.cancelled) return;
      const added = [res.sheet, ...(res.views || [])];
      if (onSnapshotsAdded) {
        onSnapshotsAdded(added, res.sheet);
      } else {
        onSnapshotCreated(res.sheet);
      }
      onToast(`已在 Studio 隔离渲染「${res.isolation?.targetName || tQuery}」（四视图 + 4 独立角度）`);
    } catch (err: any) {
      if (op.cancelled || isAbortError(err)) return;
      setError(err?.message || "实机单独渲染失败，请确认 Roblox Studio 已打开且 MCP 在线。");
    } finally {
      finishOp("isolate", op);
      if (!op.cancelled) setIsolating(false);
    }
  };

  const handleCaptureMotion = async (inPlaytest = false) => {
    const primary = activePick?.anchor?.primary;
    const owner = primary?.ownerModel || primary?.hitInstance;
    const targetPath = String(activePick?.anchor?.isolatedFrom || owner?.fullName || "").trim();
    const query = String(owner?.name || activePick?.anchor?.silhouette?.label || "").trim();
    if (!targetPath && !query && !inPlaytest) {
      onToast("请先在实机截图上点选一个模型，或开启实时动作采样");
      return;
    }
    const op = startOp("motion", "动态动作采样");
    setCapturingMotion(true);
    setShowPinCard(false);
    setError("");
    try {
      const res = await api.captureMotion(
        {
          project_id: projectId,
          target_path: targetPath,
          query,
          frame_count: 8,
          in_playtest: inPlaytest,
        },
        op.control
      );
      if (op.cancelled) return;
      if (onSnapshotsAdded) onSnapshotsAdded([res.anim, res.sheet], res.anim);
      else onSnapshotCreated(res.anim);
      onToast(`已生成 8 帧动态动作预览（自动循环动图 + 关键帧分解条）`);
    } catch (err: any) {
      if (op.cancelled || isAbortError(err)) return;
      setError(err?.message || "动态动作采样失败，请确认 Roblox Studio 已连接。");
    } finally {
      finishOp("motion", op);
      if (!op.cancelled) setCapturingMotion(false);
    }
  };

  const handleVerifyGameplay = async () => {
    const op = startOp("playtest", "Playtest 玩法检验");
    setVerifyingPlay(true);
    setError("");
    try {
      const res = await api.verifyGameplay(
        {
          project_id: projectId,
          test_goal: "一键实机 Playtest 玩法与控制台检验",
          capture_motion: true,
          stop_after: true,
        },
        op.control
      );
      if (op.cancelled) return;
      if (onSnapshotsAdded) onSnapshotsAdded([res.anim, res.sheet], res.anim);
      else onSnapshotCreated(res.anim);
      onToast(
        res.passed
          ? "Playtest 玩法验收通过（0 报错），已生成运行动图与分帧条"
          : `Playtest 检测到 ${res.errors?.length || 0} 处运行期报错，已抓取运行帧与日志`
      );
    } catch (err: any) {
      if (op.cancelled || isAbortError(err)) return;
      setError(err?.message || "实机 Playtest 检验失败，请确认 Roblox Studio 已开启并连接 MCP。");
    } finally {
      finishOp("playtest", op);
      if (!op.cancelled) setVerifyingPlay(false);
    }
  };

  const handleSwitchIsolationView = async (snapshotId: string) => {
    if (!snapshotId || snapshotId === activeSnapshot?.id) return;
    const found = snapshots.find((s) => s.id === snapshotId);
    if (found) {
      onSelectSnapshot(found);
      return;
    }
    try {
      const res = await api.getSnapshot(snapshotId);
      if (res.snapshot) {
        if (onSnapshotsAdded) onSnapshotsAdded([res.snapshot], res.snapshot);
        else onSelectSnapshot(res.snapshot);
      }
    } catch {}
  };

  const findHoveredRegion = (u: number, v: number): SpatialRegion | null => {
    const regs = activeSnapshot?.regions || [];
    let best: SpatialRegion | null = null;
    let bestArea = Number.POSITIVE_INFINITY;
    for (const r of regs) {
      const polys = regionPolygons(r);
      for (const poly of polys) {
        if (pointInPolygon(u, v, poly)) {
          const area = polygonArea(poly);
          if (area < bestArea) {
            bestArea = area;
            best = r;
          }
        }
      }
    }
    return best;
  };

  // Native non-passive wheel zoom with smooth cursor-anchored damping
  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const onNativeWheel = (e: WheelEvent) => {
      if (!activeSnapshot || compareMode === "ref_side") return;
      e.preventDefault();
      const clampedDelta = Math.max(-140, Math.min(140, e.deltaY));
      const factor = Math.exp(-clampedDelta * (e.ctrlKey ? 0.0085 : 0.0018));
      const base = viewAnimModeRef.current === "lerp" ? targetViewRef.current : viewRef.current;
      const nextZoom = Number(Math.max(0.55, Math.min(4.0, base.zoom * factor)).toFixed(4));
      const rect = el.getBoundingClientRect();
      const cx = e.clientX - (rect.left + rect.width / 2);
      const cy = e.clientY - (rect.top + rect.height / 2);
      const ratio = nextZoom / base.zoom;
      const nx = cx - (cx - base.x) * ratio;
      const ny = cy - (cy - base.y) * ratio;
      animateViewTo(nextZoom, nx, ny);
    };
    el.addEventListener("wheel", onNativeWheel, { passive: false });
    return () => el.removeEventListener("wheel", onNativeWheel);
  }, [activeSnapshot?.id, compareMode]);

  const handleStageMouseDown = (e: React.MouseEvent) => {
    if (tool === "pan" || e.button === 2 || e.button === 1 || spaceDownRef.current) {
      e.preventDefault();
      stopViewAnim();
      setPanning(true);
      panVelRef.current = { vx: 0, vy: 0, lastX: e.clientX, lastY: e.clientY, lastT: performance.now() };
      panStartRef.current = { mx: e.clientX, my: e.clientY, px: viewRef.current.x, py: viewRef.current.y };
    }
  };

  const handleStageMouseMove = (e: React.MouseEvent) => {
    if (panStartRef.current) {
      const now = performance.now();
      const v = panVelRef.current;
      const dtMs = Math.max(4, now - v.lastT);
      const instVx = ((e.clientX - v.lastX) / dtMs) * 16.67;
      const instVy = ((e.clientY - v.lastY) / dtMs) * 16.67;
      v.vx = v.vx * 0.55 + instVx * 0.45;
      v.vy = v.vy * 0.55 + instVy * 0.45;
      v.lastX = e.clientX;
      v.lastY = e.clientY;
      v.lastT = now;
      const dx = e.clientX - panStartRef.current.mx;
      const dy = e.clientY - panStartRef.current.my;
      const nx = panStartRef.current.px + dx;
      const ny = panStartRef.current.py + dy;
      viewRef.current = { ...viewRef.current, x: nx, y: ny };
      targetViewRef.current = viewRef.current;
      setPan({ x: nx, y: ny });
    }
  };

  const handleStageMouseUp = () => {
    if (pointerStartRef.current && pointerStartRef.current.dragging && dragBox) {
      const [u1, v1, u2, v2] = dragBox;
      pointerStartRef.current = null;
      setDragBox(null);
      if (u2 - u1 > 0.012 && v2 - v1 > 0.012) {
        runGroundPick((u1 + u2) / 2, (v1 + v2) / 2, [u1, v1, u2, v2]);
      }
    } else if (pointerStartRef.current) {
      pointerStartRef.current = null;
      setDragBox(null);
    }
    if (panStartRef.current) {
      panStartRef.current = null;
      setPanning(false);
      const v = panVelRef.current;
      if (performance.now() - v.lastT < 90 && Math.hypot(v.vx, v.vy) > 1.8) {
        v.vx = Math.max(-38, Math.min(38, v.vx));
        v.vy = Math.max(-38, Math.min(38, v.vy));
        viewAnimModeRef.current = "inertia";
        startViewLoop();
      }
    } else {
      setPanning(false);
    }
  };

  const handleStageMouseUpRef = useRef<() => void>(() => {});
  handleStageMouseUpRef.current = handleStageMouseUp;
  useEffect(() => {
    const onGlobalRelease = () => {
      if (panStartRef.current || pointerStartRef.current) {
        handleStageMouseUpRef.current();
      }
    };
    window.addEventListener("mouseup", onGlobalRelease);
    window.addEventListener("blur", onGlobalRelease);
    return () => {
      window.removeEventListener("mouseup", onGlobalRelease);
      window.removeEventListener("blur", onGlobalRelease);
    };
  }, []);

  const handleStageDoubleClick = (e: React.MouseEvent) => {
    if ((e.target as HTMLElement).closest(".spatial-image-frame, .floating-hud, button, input")) return;
    animateViewTo(1, 0, 0);
  };

  const handleFrameMouseDown = (e: React.MouseEvent) => {
    if (compareMode === "before_after" || !activeSnapshot) return;
    if (tool === "pan" || e.button !== 0 || spaceDownRef.current) return;
    const uv = toUV(e);
    if (!uv) return;
    if (activePick && refineMode !== "none") return;
    pointerStartRef.current = { clientX: e.clientX, clientY: e.clientY, u: uv.u, v: uv.v, dragging: false };
  };

  const handleFrameMouseMove = (e: React.MouseEvent) => {
    const uv = toUV(e);
    if (!uv) return;
    if (pointerStartRef.current) {
      const s = pointerStartRef.current;
      const distPx = Math.hypot(e.clientX - s.clientX, e.clientY - s.clientY);
      if (s.dragging || distPx >= 6) {
        s.dragging = true;
        setHoveredRegionId(null);
        setDragBox([Math.min(s.u, uv.u), Math.min(s.v, uv.v), Math.max(s.u, uv.u), Math.max(s.v, uv.v)]);
      }
      return;
    }
    if (showRegions && compareMode !== "before_after" && tool !== "pan" && !spaceDownRef.current) {
      const hit = findHoveredRegion(uv.u, uv.v);
      const nextId = hit ? hit.id : null;
      if (nextId !== hoveredRegionId) setHoveredRegionId(nextId);
    }
  };

  const handleFrameMouseUp = (e: React.MouseEvent) => {
    if (compareMode === "before_after" || !activeSnapshot) return;
    if (tool === "pan" || e.button !== 0 || spaceDownRef.current) return;
    const uv = toUV(e);
    if (!uv) return;

    // Interactive SAM +/- refinement mode: click adds or excludes region in ~15ms
    if (activePick && refineMode !== "none") {
      const lbl: 1 | 0 = refineMode === "add" ? 1 : 0;
      const basePts = promptPoints.length > 0 ? promptPoints : [{ u: activePick.u, v: activePick.v, label: 1 as const }];
      applyRefinePoints([...basePts, { u: uv.u, v: uv.v, label: lbl }], true);
      return;
    }

    const s = pointerStartRef.current;
    pointerStartRef.current = null;
    if (s && s.dragging) {
      const u1 = Math.min(s.u, uv.u);
      const v1 = Math.min(s.v, uv.v);
      const u2 = Math.max(s.u, uv.u);
      const v2 = Math.max(s.v, uv.v);
      setDragBox(null);
      if (u2 - u1 > 0.012 && v2 - v1 > 0.012) {
        runGroundPick((u1 + u2) / 2, (v1 + v2) / 2, [u1, v1, u2, v2]);
      } else {
        runGroundPick(uv.u, uv.v, null);
      }
      return;
    }
    setDragBox(null);
    if (tool === "select") {
      runGroundPick(uv.u, uv.v, null);
    }
  };

  const clearActiveContour = () => {
    setActivePick(null);
    setShowPinCard(false);
    setRefineMode("none");
    setPromptPoints([]);
    setFocusedParts([]);
    setHoveringSelectedStroke(false);
    onToast("已取消选中的轮廓");
  };

  const togglePart = (key: string) => {
    setFocusedParts((prev) => (prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]));
  };

  const primary = activePick?.anchor?.primary;
  const hitPos = primary?.worldPosition || activePick?.anchor?.hitMesh?.localPosition;
  const targetLabel =
    primary?.ownerModel?.name ||
    primary?.hitInstance?.name ||
    activePick?.anchor?.hitMesh?.name ||
    "选中区域";
  const containedParts = activePick?.anchor?.containedParts || [];
  const filteredParts = containedParts.filter((pt) =>
    `${pt.name} ${pt.material || ""} ${pt.className || ""}`.toLowerCase().includes(partSearch.trim().toLowerCase())
  );
  const nearbyObjects = activePick?.anchor?.nearbyObjects || [];

  const copyVector3 = () => {
    if (!hitPos) return;
    navigator.clipboard?.writeText(`Vector3.new(${hitPos[0]}, ${hitPos[1]}, ${hitPos[2]})`).catch(() => {});
    setCopiedCoord(true);
    setTimeout(() => setCopiedCoord(false), 1400);
  };

  const submitInline = (overrideText?: string) => {
    if (!activePick) return;
    const text = (overrideText ?? inlinePrompt).trim();
    if (!text) return;
    onQuickSendPick({ pick: activePick, focusedPartPaths: focusedParts }, text);
    setInlinePrompt("");
    setShowPinCard(false);
  };

  const hoveredRegion = (activeSnapshot?.regions || []).find((r) => r.id === hoveredRegionId) || null;
  const isolation = activeSnapshot?.meta?.isolation || null;
  const activeSilhouettePolys = activePick?.anchor?.silhouette?.polygons || [];
  const memoFinalPathD = React.useMemo(
    () => (activePick && activeSilhouettePolys.length > 0 ? polygonsToSvgPath(activeSilhouettePolys) : ""),
    [activePick?.id, activeSilhouettePolys]
  );
  const regionPathMap = React.useMemo(() => {
    const m = new Map<string, string>();
    for (const reg of activeSnapshot?.regions || []) {
      const d = polygonsToSvgPath(regionPolygons(reg));
      if (d) m.set(reg.id, d);
    }
    return m;
  }, [activeSnapshot?.id, activeSnapshot?.regions]);

  const renderInteractiveFrame = (compactMax = false) => {
    if (!activeSnapshot) return null;
    return (
      <div
        ref={frameRef}
        className="spatial-image-frame"
        style={{
          cursor:
            panning
              ? "grabbing"
              : tool === "pan"
              ? "grab"
              : hoveringSelectedStroke
              ? "pointer"
              : refineMode === "add"
              ? "cell"
              : refineMode === "exclude"
              ? "not-allowed"
              : hoveredRegion
              ? "pointer"
              : "crosshair",
        }}
        onMouseDown={handleFrameMouseDown}
        onMouseMove={handleFrameMouseMove}
        onMouseLeave={() => {
          setHoveredRegionId(null);
          setHoveringSelectedStroke(false);
        }}
        onMouseUp={handleFrameMouseUp}
        onContextMenu={(e) => e.preventDefault()}
      >
        {!shotLoaded && (
          <div className="shimmer-box" style={{ position: "absolute", inset: 0, borderRadius: 6, zIndex: 2 }} />
        )}
        <img
          ref={shotImgRef}
          key={activeSnapshot.id}
          className="main-shot"
          style={compactMax ? { maxWidth: "100%", maxHeight: "calc(100vh - 230px)" } : undefined}
          src={activeSnapshot.imageUrl}
          alt={activeSnapshot.title}
          draggable={false}
          onLoad={() => setShotLoaded(true)}
          onError={() => setShotLoaded(true)}
        />

        {/* Reference Concept Art Ghost Overlay */}
        {compareMode === "ref_overlay" && refUrl && (
          <img
            src={refUrl}
            alt="Target Reference Overlay"
            draggable={false}
            style={{
              position: "absolute",
              inset: 0,
              width: "100%",
              height: "100%",
              objectFit: "cover",
              borderRadius: 6,
              opacity: refOpacity / 100,
              pointerEvents: "none",
            }}
          />
        )}

        {/* Before/After Split Comparison */}
        {compareMode === "before_after" && parentSnapshot && (
          <>
            <img
              src={parentSnapshot.imageUrl}
              alt="Before"
              draggable={false}
              style={{
                position: "absolute",
                inset: 0,
                width: "100%",
                height: "100%",
                objectFit: "fill",
                borderRadius: 6,
                clipPath: `inset(0 ${100 - diffSplit}% 0 0)`,
                pointerEvents: "none",
              }}
            />
            <div
              style={{
                position: "absolute",
                top: 0,
                bottom: 0,
                left: `${diffSplit}%`,
                width: 2,
                background: "var(--cyan)",
                pointerEvents: "none",
              }}
            />
          </>
        )}

        {/* Part Destruction Real-Pixel Shatter & Void Ghost Overlay */}
        {compareMode !== "before_after" && (() => {
          const activeBurst =
            destroyFx && activeSnapshot
              ? destroyFx.items.filter((it) => !it.snapshotId || it.snapshotId === activeSnapshot.id)
              : [];
          const ghostItems = activeSnapshot ? destroyedBySnapshot?.[activeSnapshot.id] || [] : [];
          const showItems = activeBurst.length > 0 ? activeBurst : ghostItems;
          if (!showItems.length) return null;
          return (
            <DestroyPartFxOverlay
              items={showItems}
              imgEl={shotImgRef.current}
              animate={activeBurst.length > 0}
              fxKey={activeBurst.length > 0 ? destroyFx!.id : `ghost_${activeSnapshot?.id}_${ghostItems.length}`}
            />
          );
        })()}

        {/* Pixel-Hugging SVG Contour Silhouettes — Zero Interior Fill + Flowing Iridescent Light Ribbon + Magnetic Morph */}
        {compareMode !== "before_after" && (() => {
          const activePathD = morphPathD || memoFinalPathD;
          const isMorphing = Boolean(morphPathD);
          const hasAnimatedRibbon = Boolean(activePathD || hoveredRegionId);
          return (
            <svg className="silhouette-svg" viewBox="0 0 1000 1000" preserveAspectRatio="none">
              {hasAnimatedRibbon && (
              <defs>
                <linearGradient id="gas-rainbow-ribbon" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="1000" y2="1000">
                  <stop offset="0%" stopColor="#38bdf8" />
                  <stop offset="20%" stopColor="#818cf8" />
                  <stop offset="40%" stopColor="#e879f9" />
                  <stop offset="60%" stopColor="#fb7185" />
                  <stop offset="80%" stopColor="#fbbf24" />
                  <stop offset="100%" stopColor="#34d399" />
                  <animateTransform
                    attributeName="gradientTransform"
                    type="rotate"
                    from="0 500 500"
                    to="360 500 500"
                    dur="3.6s"
                    repeatCount="indefinite"
                  />
                </linearGradient>
                <linearGradient id="gas-rainbow-stream" gradientUnits="userSpaceOnUse" x1="1000" y1="0" x2="0" y2="1000">
                  <stop offset="0%" stopColor="#7dd3fc" />
                  <stop offset="28%" stopColor="#ffffff" />
                  <stop offset="52%" stopColor="#f0abfc" />
                  <stop offset="76%" stopColor="#fde047" />
                  <stop offset="100%" stopColor="#6ee7b7" />
                  <animateTransform
                    attributeName="gradientTransform"
                    type="rotate"
                    from="360 500 500"
                    to="0 500 500"
                    dur="2.8s"
                    repeatCount="indefinite"
                  />
                </linearGradient>
              </defs>
              )}

              {showRegions &&
                (activeSnapshot.regions || []).map((reg) => {
                  const isHovered = reg.id === hoveredRegionId;
                  if (!isHovered && !showAllOutlines) return null;
                  const d = regionPathMap.get(reg.id);
                  if (!d) return null;
                  if (isHovered) {
                    return (
                      <g key={reg.id}>
                        <path d={d} fill="none" className="silhouette-ribbon-hover-glow" stroke="url(#gas-rainbow-ribbon)" />
                        <path d={d} fill="none" className="silhouette-ribbon-hover-base" stroke="url(#gas-rainbow-ribbon)" />
                        <path d={d} fill="none" pathLength={100} className="silhouette-ribbon-hover-flow" stroke="url(#gas-rainbow-stream)" />
                      </g>
                    );
                  }
                  return <path key={reg.id} d={d} fill="none" className="silhouette-path" />;
                })}

              {activePathD && (
                <g className={`silhouette-selected-group ${hoveringSelectedStroke ? "stroke-hovered" : ""} ${isMorphing ? "is-morphing" : ""} ${snapFlash ? "snap-flash" : ""}`}>
                  <path d={activePathD} fill="none" className="silhouette-ribbon-glow" stroke="url(#gas-rainbow-ribbon)" />
                  <path d={activePathD} fill="none" className="silhouette-ribbon-base" stroke="url(#gas-rainbow-ribbon)" />
                  <path d={activePathD} fill="none" pathLength={100} className="silhouette-ribbon-flow" stroke="url(#gas-rainbow-stream)" />
                  {(hoveringSelectedStroke || snapFlash) && (
                    <path d={activePathD} fill="none" className="silhouette-ribbon-highlight" />
                  )}
                  {/* Wide stroke-only hit target: hover glows contour line, single left-click cancels contour, interior stays pass-through */}
                  <path
                    d={activePathD}
                    fill="none"
                    className="silhouette-stroke-hit"
                    onMouseEnter={() => setHoveringSelectedStroke(true)}
                    onMouseLeave={() => setHoveringSelectedStroke(false)}
                    onMouseDown={(e) => {
                      if (e.button === 0 && tool !== "pan" && !spaceDownRef.current && refineMode === "none") {
                        e.stopPropagation();
                      }
                    }}
                    onMouseUp={(e) => {
                      if (e.button === 0 && tool !== "pan" && !spaceDownRef.current && refineMode === "none") {
                        e.stopPropagation();
                        clearActiveContour();
                      }
                    }}
                  />
                </g>
              )}
            </svg>
          );
        })()}

        {compareMode !== "before_after" && activePick && hoveringSelectedStroke && activeSilhouettePolys.length > 0 && (() => {
          const c = activePick.anchor?.silhouette?.centroid || [activePick.u, activePick.v];
          return (
            <div
              className="silhouette-pill cancel-hint"
              style={{
                left: `${c[0] * 100}%`,
                top: `${Math.max(0.06, c[1]) * 100}%`,
                transform: `translate(-50%, -125%) scale(${1 / zoom})`,
              }}
            >
              点击轮廓线取消选中
            </div>
          );
        })()}

        {/* Single Clean Floating Label Pill for the Currently Hovered Contour Only */}
        {compareMode !== "before_after" && showRegions && hoveredRegion && !showPinCard && (() => {
          const c = hoveredRegion.centroid || [
            (hoveredRegion.box[0] + hoveredRegion.box[2]) * 0.5,
            hoveredRegion.box[1] + 0.04,
          ];
          return (
            <div
              className="silhouette-pill"
              style={{
                left: `${c[0] * 100}%`,
                top: `${Math.max(0.06, c[1]) * 100}%`,
                transform: `translate(-50%, -115%) scale(${1 / zoom})`,
              }}
            >
              {hoveredRegion.label}
              {hoveredRegion.fullName ? ` · 点击定位` : ""}
            </div>
          );
        })()}

        {(dragBox || pendingMorphBox) && (() => {
          const b = dragBox || pendingMorphBox!;
          const isPending = !dragBox && Boolean(pendingMorphBox);
          return (
            <div
              className={`drag-rect ${isPending ? "scanning" : ""}`}
              style={{
                left: `${b[0] * 100}%`,
                top: `${b[1] * 100}%`,
                width: `${(b[2] - b[0]) * 100}%`,
                height: `${(b[3] - b[1]) * 100}%`,
              }}
            />
          );
        })()}

        {compareMode !== "before_after" && activePick && (
          <>
            {promptPoints.length > 1 ? (
              promptPoints.map((pt, pi) => (
                <div
                  key={`rp_${pi}_${pt.u}_${pt.v}`}
                  className={`refine-pt-dot ${pt.label === 1 ? "pos" : "neg"}`}
                  style={{
                    left: `${pt.u * 100}%`,
                    top: `${pt.v * 100}%`,
                    transform: `scale(${1 / zoom})`,
                  }}
                >
                  {pt.label === 1 ? "+" : "−"}
                </div>
              ))
            ) : activeSilhouettePolys.length === 0 ? (
              <div
                className="pin-marker"
                style={{
                  left: `${activePick.u * 100}%`,
                  top: `${activePick.v * 100}%`,
                  transform: `scale(${1 / zoom})`,
                }}
              />
            ) : null}

            {/* Collapsed Ultra-Transparent Draggable Contour Tag (when card closed, drag anywhere so it never blocks the scene) */}
            {!showPinCard && refineMode === "none" && activeSilhouettePolys.length > 0 && !hoveringSelectedStroke && (() => {
              const c = activePick.anchor?.silhouette?.centroid || [activePick.u, activePick.v];
              return (
                <div
                  ref={contourTagDrag.panelRef}
                  className={`contour-float-tag ${contourTagDrag.dragging ? "is-panel-dragging" : ""}`}
                  style={{
                    left: `${c[0] * 100}%`,
                    top: `${Math.max(0.06, c[1]) * 100}%`,
                    transform: `translate3d(${contourTagDrag.offset.x}px, ${contourTagDrag.offset.y}px, 0) translate(-50%, -125%) scale(${1 / zoom})`,
                  }}
                  onMouseDown={(e) => {
                    e.stopPropagation();
                    contourTagDrag.gripProps.onMouseDown(e);
                  }}
                  onDoubleClick={contourTagDrag.gripProps.onDoubleClick}
                  onMouseUp={(e) => {
                    if (!panStartRef.current && !pointerStartRef.current) e.stopPropagation();
                  }}
                  onClick={(e) => e.stopPropagation()}
                  title="按住任意拖动轮廓标签 · 双击复位"
                >
                  <GripVertical size={11} style={{ opacity: 0.72, flexShrink: 0 }} />
                  <button
                    type="button"
                    className="contour-tag-open"
                    onClick={() => setShowPinCard(true)}
                    title="展开透明快捷编辑卡"
                  >
                    {targetLabel}
                  </button>
                  <button
                    type="button"
                    className="contour-tag-close"
                    onClick={() => clearActiveContour()}
                    title="取消轮廓选中"
                  >
                    <X size={11} />
                  </button>
                </div>
              );
            })()}

            {showPinCard && refineMode === "none" && (
              <div
                ref={pinCardDrag.panelRef}
                className={`pin-inline-card ${pinCardDrag.dragging ? "is-panel-dragging" : ""}`}
                style={{
                  left: activePick.u > 0.56 ? `calc(${activePick.u * 100}% - 16px)` : `calc(${activePick.u * 100}% + 16px)`,
                  top: `${activePick.v * 100}%`,
                  transform: `translate3d(${pinCardDrag.offset.x}px, ${pinCardDrag.offset.y}px, 0) translate(${activePick.u > 0.56 ? "-100%" : "0"}, ${activePick.v > 0.62 ? "-88%" : "-12%"}) scale(${1 / zoom})`,
                  transformOrigin: `${activePick.u > 0.56 ? "right" : "left"} ${activePick.v > 0.62 ? "bottom" : "top"}`,
                }}
                onMouseDown={(e) => {
                  e.stopPropagation();
                  pinCardDrag.gripProps.onMouseDown(e);
                }}
                onDoubleClick={pinCardDrag.gripProps.onDoubleClick}
                onMouseUp={(e) => {
                  if (!panStartRef.current && !pointerStartRef.current) e.stopPropagation();
                }}
                onClick={(e) => e.stopPropagation()}
                title="按住标题或空白处即可任意拖动 · 双击复位"
              >
                <div className="pin-inline-head">
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 4, minWidth: 0 }}>
                    <GripVertical size={11} style={{ color: "var(--ink-3)", flexShrink: 0 }} />
                    <span className="pin-inline-title">{targetLabel}</span>
                  </span>
                  <button
                    className="btn btn-ghost btn-icon sm"
                    onClick={() => setShowPinCard(false)}
                    title="收起为透明迷你轮廓标签"
                  >
                    <X size={12} />
                  </button>
                </div>

                <div className="pin-inline-coord">
                  {hitPos ? `Vector3(${hitPos[0]}, ${hitPos[1]}, ${hitPos[2]})` : `轮廓 (${activePick.u.toFixed(2)}, ${activePick.v.toFixed(2)})`}
                  {containedParts.length > 0 ? ` · ${containedParts.length} 子件` : ""}
                </div>

                {/* Interactive SAM +/- Contour Refinement Strip */}
                <div className="refine-mini-strip">
                  <button
                    type="button"
                    className="pick-mini"
                    onClick={() => {
                      setRefineMode("add");
                      setShowPinCard(false);
                      onToast("加选模式：左键点击画面加选相连/相邻部件");
                    }}
                    title="左键点击画面额外加选区域（SAM 实时融合）"
                  >
                    <Plus size={10} color="var(--green)" /> 加选轮廓
                  </button>
                  <button
                    type="button"
                    className="pick-mini"
                    onClick={() => {
                      setRefineMode("exclude");
                      setShowPinCard(false);
                      onToast("排除模式：左键点击画面扣除多余区域");
                    }}
                    title="左键点击画面排除误选区"
                  >
                    <Minus size={10} color="var(--pin)" /> 排除误选
                  </button>
                  {promptPoints.length > 1 && (
                    <button
                      type="button"
                      className="pick-mini"
                      onClick={() => applyRefinePoints([promptPoints[0]], false)}
                      title="还原到最初单点轮廓"
                    >
                      重置
                    </button>
                  )}
                  {refining && <Loader2 size={11} className="spin" color="var(--cyan)" />}
                </div>

                {/* One-click Live Studio Isolated 4-View & Dynamic Motion Inspection */}
                {!isolation && (
                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6, marginBottom: 7 }}>
                    <button
                      className="btn btn-isolate btn-sm"
                      style={{ justifyContent: "center" }}
                      disabled={isolating}
                      onClick={() => handleIsolateRender()}
                      title="在 Studio 中无损克隆此模型到纯净转台，渲染四视图与 4 角度放到画布检查"
                    >
                      {isolating ? <Loader2 size={12} className="spin" /> : <Box size={12} />}
                      隔离四视图
                    </button>
                    <button
                      className="btn btn-sm"
                      style={{ justifyContent: "center" }}
                      disabled={capturingMotion}
                      onClick={() => handleCaptureMotion(false)}
                      title="采样 8 帧连续动作 / 360° 轨迹并生成自动循环动图 + 关键帧分解图"
                    >
                      {capturingMotion ? <Loader2 size={12} className="spin" /> : <Film size={12} color="var(--cyan)" />}
                      动态动作图
                    </button>
                  </div>
                )}

                <div className="pin-quick-chips">
                  {PIN_QUICK_CHIPS.map((c) => (
                    <button
                      key={c.label}
                      className={`pin-quick-chip ${c.danger ? "danger" : ""}`}
                      onClick={() => setInlinePrompt(c.text)}
                    >
                      {c.label}
                    </button>
                  ))}
                </div>

                <div className="pin-inline-form">
                  <input
                    className="input"
                    placeholder="直接改这里… Enter 发送"
                    value={inlinePrompt}
                    autoFocus
                    onChange={(e) => setInlinePrompt(e.target.value)}
                    onKeyDown={(e) => {
                      if ((e.nativeEvent as any).isComposing) return;
                      if (e.key === "Enter") {
                        e.preventDefault();
                        submitInline();
                      } else if (e.key === "Escape") {
                        setShowPinCard(false);
                      }
                    }}
                  />
                  <button
                    className="btn btn-pin btn-icon"
                    disabled={!inlinePrompt.trim()}
                    onClick={() => submitInline()}
                    title="携带此区域精确坐标发给 AI"
                  >
                    <ArrowUp size={13} />
                  </button>
                </div>

                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 7, fontSize: 10.5, color: "var(--ink-3)" }}>
                  <button
                    className="btn btn-ghost btn-sm"
                    style={{ height: 21, padding: "0 5px", fontSize: 10.5 }}
                    onClick={() => setShowInspector(true)}
                  >
                    子部件详情 ({containedParts.length})
                  </button>
                  <button
                    className="btn btn-ghost btn-sm"
                    style={{ height: 21, padding: "0 6px", fontSize: 10.5, color: "var(--accent)" }}
                    onClick={() => {
                      onAttachPick({ pick: activePick, focusedPartPaths: focusedParts });
                      setShowPinCard(false);
                      onToast("已挂载选区到左侧对话框");
                    }}
                  >
                    仅挂载到对话
                  </button>
                </div>
              </div>
            )}
          </>
        )}

        {(grounding || isolating || capturingMotion || verifyingPlay || auditing || qaBusy === "security" || qaBusy === "models" || qaBusy === "ui" || qaBusy === "install") && !pendingMorphBox && (
          <div className="spatial-busy-veil">
            <div className="spatial-busy-pill">
              <Loader2 size={15} className="spin" color="var(--cyan)" />
              <span>
                {verifyingPlay
                  ? "正在自动启动 Roblox Studio Playtest 验证玩法、抓取动态帧与控制台…"
                  : qaBusy === "security"
                  ? "正在执行防外挂安全压测（静态审计 + Studio Playtest Remote 恶意包测试）…"
                  : qaBusy === "ui"
                  ? "正在对桌面/手机横竖屏/平板 4 端分辨率做 UI 适配体检并生成布局线框图…"
                  : qaBusy === "models"
                  ? "正在扫描项目 GLB/glTF 模型并校验面数/封闭体/材质/贴图预算…"
                  : qaBusy === "install"
                  ? "正在通过代理下载并安装离线 Luau 脚本检查工具…"
                  : auditing
                  ? "正在扫描实机场景悬空模型、灰白模与光照参数…"
                  : capturingMotion
                  ? "正在连续采样 8 帧模型动作并合成循环动图与关键帧…"
                  : isolating
                  ? "正在 Studio 隔离棚拍 4 个视角（绝不改动原场景）…"
                  : "正在贴合轮廓并定位精确三维坐标与子部件…"}
              </span>
              <button
                type="button"
                className="btn btn-danger-ghost btn-sm"
                style={{ marginLeft: 4, flexShrink: 0 }}
                onMouseDown={(e) => e.stopPropagation()}
                onClick={(e) => {
                  e.stopPropagation();
                  stopAllSpatialOps();
                }}
              >
                <Square size={10} fill="currentColor" /> 手动停止
              </button>
            </div>
            <div className="shimmer-box" style={{ width: 180, height: 4, borderRadius: 99 }} />
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="spatial-root">
      {/* Minimal 3-Control Single-Row Spatial Toolbar */}
      <div className="spatial-toolbar">
        <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 6, minWidth: 0 }}>
          {onToggleLiveStream && (
            <button
              type="button"
              className={`btn btn-sm ${liveStreamMode ? "btn-primary" : ""}`}
              onClick={onToggleLiveStream}
              title="开启/关闭 30–60 FPS 后台零拷贝实时 3D 视口流（支持左键点选、右键环绕与语音飞镜）"
              style={
                liveStreamMode
                  ? {
                      background: "linear-gradient(135deg, #0ea5e9, #22c55e)",
                      borderColor: "transparent",
                      color: "#fff",
                    }
                  : undefined
              }
            >
              <Radio size={12} />
              {liveStreamMode ? "实时 3D 中" : "实时 3D"}
            </button>
          )}

          {capturing ? (
            <button
              className="btn btn-danger-ghost btn-sm"
              onClick={() => stopOp("capture", "实机抓拍")}
              title="点击手动停止当前抓拍"
            >
              <Square size={10} fill="currentColor" />
              停止抓图
            </button>
          ) : (
            <button className="btn btn-primary btn-sm" onClick={() => handleCaptureStudio()}>
              <Camera size={12} />
              抓实机
            </button>
          )}

          <PopoverMenu
            value={cameraPreset}
            options={CAMERA_PRESETS}
            onChange={(v) => {
              setCameraPreset(v);
              onToast(`机位已切至：${CAMERA_PRESETS.find((p) => p.value === v)?.label}`);
            }}
            bordered
            title="防遮挡构图机位"
          />

          <div className="popover-wrap" ref={toolsMenuRef}>
            <button
              type="button"
              className={`btn btn-sm ${showToolsMenu ? "btn-primary" : ""}`}
              onClick={() => setShowToolsMenu((v) => !v)}
              title="玩法检验、全图体检、建图向导、锁定机位与拆解"
            >
              {verifyingPlay || auditing || decomposing || Boolean(qaBusy) ? (
                <Loader2 size={12} className="spin" />
              ) : (
                <Sparkles size={12} />
              )}
              验收工具 ▾
            </button>

            {showToolsMenu && (
              <div className="popover-menu down left" style={{ width: 242 }} onClick={() => setShowToolsMenu(false)}>
                <button
                  type="button"
                  className="popover-item"
                  disabled={verifyingPlay}
                  onClick={() => handleVerifyGameplay()}
                >
                  <Play size={13} />
                  <div style={{ flex: 1 }}>
                    <div style={{ fontWeight: 550 }}>Playtest 玩法检验</div>
                    <div style={{ fontSize: 10.5, color: "var(--ink-3)" }}>真跑运行态、抓动图并查控制台报错</div>
                  </div>
                </button>
                <button
                  type="button"
                  className="popover-item"
                  disabled={auditing}
                  onClick={() => handleRunAudit()}
                >
                  <Activity size={13} />
                  <div style={{ flex: 1 }}>
                    <div style={{ fontWeight: 550 }}>全图悬空与白模体检</div>
                    <div style={{ fontSize: 10.5, color: "var(--ink-3)" }}>扫描悬空件、灰块与光照参数</div>
                  </div>
                </button>
                <button
                  type="button"
                  className="popover-item"
                  disabled={Boolean(qaBusy)}
                  onClick={() => handleRunScriptQa()}
                >
                  <FileCode2 size={13} color="var(--cyan)" />
                  <div style={{ flex: 1 }}>
                    <div style={{ fontWeight: 550 }}>离线脚本静态门禁</div>
                    <div style={{ fontSize: 10.5, color: "var(--ink-3)" }}>Luau 语法/安全/Selene 免启动秒检</div>
                  </div>
                </button>
                <button
                  type="button"
                  className="popover-item"
                  disabled={Boolean(qaBusy)}
                  onClick={() => handleRunModelQa()}
                >
                  <Box size={13} color="var(--green)" />
                  <div style={{ flex: 1 }}>
                    <div style={{ fontWeight: 550 }}>3D 模型入库全检 (GLB)</div>
                    <div style={{ fontSize: 10.5, color: "var(--ink-3)" }}>面数/封闭体/材质槽/贴图尺寸预算</div>
                  </div>
                </button>
                <button
                  type="button"
                  className="popover-item"
                  disabled={Boolean(qaBusy)}
                  onClick={() => handleRunSecurityQa()}
                >
                  <ShieldAlert size={13} color="var(--amber)" />
                  <div style={{ flex: 1 }}>
                    <div style={{ fontWeight: 550 }}>防外挂 Remote 压测</div>
                    <div style={{ fontSize: 10.5, color: "var(--ink-3)" }}>静态权限审计 + 实机恶意包轰炸</div>
                  </div>
                </button>
                <button
                  type="button"
                  className="popover-item"
                  disabled={Boolean(qaBusy)}
                  onClick={() => handleRunUiQa()}
                >
                  <Smartphone size={13} color="var(--purple)" />
                  <div style={{ flex: 1 }}>
                    <div style={{ fontWeight: 550 }}>手机/平板多屏 UI 体检</div>
                    <div style={{ fontSize: 10.5, color: "var(--ink-3)" }}>4 端分辨率防裁切/防重叠 + 线框图</div>
                  </div>
                </button>
                <button type="button" className="popover-item" onClick={onOpenMapWizard}>
                  <MapIcon size={13} />
                  <div style={{ flex: 1 }}>
                    <div style={{ fontWeight: 550 }}>效果图 5 步建图向导</div>
                    <div style={{ fontSize: 10.5, color: "var(--ink-3)" }}>锁定参考图按 5 层闭环精修</div>
                  </div>
                </button>
                <button
                  type="button"
                  className="popover-item"
                  onClick={() => onLockCamera(activeSnapshot?.source === "roblox_studio" ? activeSnapshot.id : "")}
                >
                  <Lock size={13} />
                  <div style={{ flex: 1 }}>
                    <div style={{ fontWeight: 550 }}>{hasLockedCam ? "更新已锁对比机位" : "锁定当前为对比机位"}</div>
                    <div style={{ fontSize: 10.5, color: "var(--ink-3)" }}>固定 1:1 前后对照视角</div>
                  </div>
                </button>
                <button
                  type="button"
                  className="popover-item"
                  disabled={!activeSnapshot || decomposing}
                  onClick={() => activeSnapshot && runDecompose(activeSnapshot, false, "auto")}
                >
                  <Crosshair size={13} />
                  <div style={{ flex: 1 }}>
                    <div style={{ fontWeight: 550 }}>
                      本地毫秒级重建轮廓{samInfo?.ready ? ` (${samInfo.providerLabel})` : ""}
                    </div>
                    <div style={{ fontSize: 10.5, color: "var(--ink-3)" }}>0 额度 · Studio 射线 ID + MobileSAM ONNX</div>
                  </div>
                </button>
                <button
                  type="button"
                  className="popover-item"
                  disabled={!activeSnapshot || decomposing}
                  onClick={() => activeSnapshot && runDecompose(activeSnapshot, false, "vlm_semantic")}
                >
                  <Sparkles size={13} color="var(--purple)" />
                  <div style={{ flex: 1 }}>
                    <div style={{ fontWeight: 550 }}>AI 美术语义精标（VLM + SAM）</div>
                    <div style={{ fontSize: 10.5, color: "var(--ink-3)" }}>大模型中文命名 + SAM 像素贴合轮廓</div>
                  </div>
                </button>
              </div>
            )}
          </div>

          {(verifyingPlay || auditing || decomposing || Boolean(qaBusy) || isolating || capturingMotion || grounding || refining) && (
            <button
              type="button"
              className="btn btn-danger-ghost btn-sm"
              onClick={() => stopAllSpatialOps()}
              title="立即手动停止当前正在运行的体检、拆解、采样或 Playtest 任务"
            >
              <Square size={10} fill="currentColor" />
              停止
            </button>
          )}
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 5, flexShrink: 0 }}>
          {liveEvolution?.inProgress && (
            <button
              type="button"
              className="ba-live-pill"
              style={{ position: "static", cursor: "pointer", border: "none" }}
              onClick={() => setShowEvoCompare((v) => !v)}
              title="查看 AI 实时改动进展与横拉对比"
            >
              <Loader2 size={10} className="spin" /> AI 实时进度 ({liveEvolution.steps.length}步)
            </button>
          )}
          {liveEvolution && liveEvolution.beforeUrl && liveEvolution.afterUrl && (
            <button
              type="button"
              className={`btn btn-ghost btn-sm ${showEvoCompare ? "active-subtle" : ""}`}
              onClick={() => setShowEvoCompare((v) => !v)}
              title="横拉二合一对比：初始状态 vs 最终修改结果"
            >
              <Columns2 size={12} /> 初始/最终对比
            </button>
          )}
          {snapshots.length > 1 && (
            <button className="btn btn-ghost btn-sm" onClick={() => setShowFilmstrip((v) => !v)}>
              历史 ({snapshots.length})
            </button>
          )}
          <button
            className={`btn btn-ghost btn-sm panel-toggle-btn ${showInspector ? "is-open" : ""}`}
            onClick={() => setShowInspector((s) => !s)}
          >
            <PanelToggleIcon side="right" filled={showInspector} size={13} />
            微调 & 详情{containedParts.length > 0 ? ` (${containedParts.length})` : ""}
          </button>
        </div>
      </div>

      {/* Inline AI Live Evolution Before/After Horizontal Split-Curtain Compare Overlay */}
      {showEvoCompare && liveEvolution && liveEvolution.beforeUrl && liveEvolution.afterUrl && (() => {
        const compareBlocked =
          liveEvolution.comparison?.comparable === false || liveEvolution.comparable === false;
        const compareReason =
          liveEvolution.comparison?.reason || liveEvolution.comparison?.comparabilityReason || liveEvolution.compareReason || "机位、帧代次或时间顺序不一致，无法直接对比。";
        return (
          <div className="m3d-evo-overlay" style={{ top: 44 }} onMouseDown={(e) => e.stopPropagation()}>
            <div className="m3d-evo-head">
              <span style={{ fontWeight: 650, fontSize: 12.5 }}>
                实时制作演进对比 · {liveEvolution.title}
              </span>
              <button className="btn btn-ghost btn-icon sm" onClick={() => setShowEvoCompare(false)}>
                <X size={13} />
              </button>
            </div>
            {compareBlocked ? (
              <div
                role="alert"
                data-testid="evo-compare-blocked"
                style={{
                  padding: "16px",
                  margin: 12,
                  borderRadius: 10,
                  border: "1px solid rgba(245, 158, 11, 0.4)",
                  background: "rgba(245, 158, 11, 0.1)",
                  color: "#fde68a",
                  fontSize: 12,
                }}
              >
                当前前后帧不可直接对比：{compareReason}
              </div>
            ) : (
              <div style={{ flex: 1, minHeight: 0, display: "flex" }}>
                <BeforeAfterSlider
                  beforeUrl={liveEvolution.beforeUrl}
                  afterUrl={liveEvolution.afterUrl}
                  beforeLabel={liveEvolution.beforeLabel || "修改前初始状态"}
                  afterLabel={liveEvolution.afterLabel || "最终修改结果"}
                  steps={liveEvolution.steps || []}
                  liveBadge={liveEvolution.inProgress ? `AI 实时改动中 · 第 ${liveEvolution.steps.length} 步` : ""}
                />
              </div>
            )}
          </div>
        );
      })()}

      {error && (
        <div style={{ padding: "7px 12px", background: "rgba(244,63,94,0.12)", color: "#fda4af", fontSize: 12, borderBottom: "1px solid rgba(244,63,94,0.28)" }}>
          {error}
        </div>
      )}

      {/* Isolated Live Model 4-View Inspection Switcher Bar */}
      {isolation && (
        <div className="isolation-bar">
          <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
            {isolation.sourceSnapshotId && (
              <button
                className="btn btn-sm"
                onClick={() => handleSwitchIsolationView(isolation.sourceSnapshotId)}
                title="返回原始场景截图"
              >
                <ArrowLeft size={12} /> 返回场景
              </button>
            )}
            <Box size={14} color="var(--cyan)" />
            <span style={{ fontSize: 12, fontWeight: 650, color: "#e0f2fe" }}>
              单模型隔离检查 · {isolation.targetName}
            </span>
            {Array.isArray(isolation.sizeStuds) && (
              <span className="mono" style={{ fontSize: 10.5, color: "var(--ink-3)" }}>
                {isolation.sizeStuds[0]}×{isolation.sizeStuds[1]}×{isolation.sizeStuds[2]} stud · {isolation.partCount} 子件
              </span>
            )}
          </div>

          <div className="isolation-tabs">
            {(isolation.views || []).map((vw: any) => (
              <button
                key={vw.snapshotId}
                className={`isolation-tab ${isolation.activeViewKey === vw.key ? "active" : ""}`}
                onClick={() => handleSwitchIsolationView(vw.snapshotId)}
              >
                {vw.label}
              </button>
            ))}
            <button
              className="btn btn-primary btn-sm"
              style={{ marginLeft: 4 }}
              onClick={() =>
                onSendPrompt(
                  `请仔细检查刚隔离渲染出来的实机模型「${isolation.targetName}」（真实路径：${isolation.targetFullName}，尺寸 ${isolation.sizeStuds?.join("×")} stud，${isolation.partCount} 个子部件）。请指出这个模型在造型比例、穿模缝隙、材质配色和细节精致度上最需要改进的地方，并给出精准修复方案。`
                )
              }
            >
              <Sparkles size={11} /> 让 AI 检查此模型
            </button>
          </div>
        </div>
      )}

      {/* Motion / Gameplay Dynamic Verification Switcher Bar */}
      {(activeSnapshot?.meta?.motion || activeSnapshot?.meta?.gameplayVerify) && (() => {
        const mot = activeSnapshot?.meta?.motion;
        const gv = activeSnapshot?.meta?.gameplayVerify;
        const altId = mot?.sheetSnapshotId || mot?.animSnapshotId;
        const showingAnim = Boolean(mot?.sheetSnapshotId || gv);
        return (
          <div className="isolation-bar">
            <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
              <Film size={14} color="var(--cyan)" />
              <span style={{ fontSize: 12, fontWeight: 650, color: "#e0f2fe" }}>
                {gv
                  ? `Playtest 玩法验收 · ${gv.passed ? "✅ 0 报错通过" : `❌ 检测到 ${gv.errorCount} 处报错`}`
                  : `动态动作检验 · ${mot?.targetName || "模型动作"} (${mot?.frameCount || 8} 帧)`}
              </span>
            </div>
            <div className="isolation-tabs">
              {altId && (
                <button className="isolation-tab active" onClick={() => handleSwitchIsolationView(altId)}>
                  {showingAnim ? "切换到 8 帧分解图" : "切换到循环动图"}
                </button>
              )}
              {gv && !gv.passed && Array.isArray(gv.errors) && gv.errors.length > 0 && (
                <button
                  className="btn btn-primary btn-sm"
                  onClick={() =>
                    onSendPrompt(
                      `Playtest 玩法验收检测到运行期报错，请直接排查并修复以下问题：\n${gv.errors.slice(0, 6).join("\n")}`
                    )
                  }
                >
                  <Sparkles size={11} /> 让 AI 修复报错
                </button>
              )}
            </div>
          </div>
        );
      })()}

      {/* Live Scene Audit Diagnostics Strip */}
      {auditReport && (
        <div className="audit-strip">
          <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
            <strong style={{ color: "var(--cyan)" }}>场景体检</strong>
            <span>模型 {auditReport.modelCount}</span>
            <span style={{ color: auditReport.floatingCount > 0 ? "var(--pin)" : "var(--green)" }}>
              悬空 {auditReport.floatingCount} 处
            </span>
            <span style={{ color: auditReport.primitiveGreyBlockCount > 0 ? "var(--amber)" : "var(--green)" }}>
              灰白模 {auditReport.primitiveGreyBlockCount} 块
            </span>
            <span style={{ color: "var(--ink-3)" }}>
              Atmosphere: {auditReport.lighting?.hasAtmosphere ? "✓" : "缺失"} · Bloom: {auditReport.lighting?.hasBloom ? "✓" : "缺失"}
            </span>
          </div>
          <div style={{ display: "flex", gap: 6 }}>
            {(auditReport.floatingCount > 0 || auditReport.primitiveGreyBlockCount > 0) && (
              <button
                className="btn btn-primary btn-sm"
                onClick={() => {
                  const flist = (auditReport.floatingModels || []).slice(0, 8).map((m: any) => `${m.fullName}(悬空${m.gapStuds}stud)`).join("、");
                  onSendPrompt(
                    `刚运行了场景体检，发现 ${auditReport.floatingCount} 处悬空模型（${flist || "见体检结果"}）和 ${auditReport.primitiveGreyBlockCount} 块灰色未材质化方块。请用 Workspace:Raycast 把悬空物体精确贴地（下沉 0.2 stud），并把灰色白模美化或替换为精致资产，保留其他正常建筑不动，修完后按对齐机位截屏保存。`
                  );
                  setAuditReport(null);
                }}
              >
                一键让 AI 修复
              </button>
            )}
            <button className="btn btn-ghost btn-icon sm" onClick={() => setAuditReport(null)}>
              <X size={12} />
            </button>
          </div>
        </div>
      )}

      {/* Unified Multi-Platform QA Report Strip (Scripts / GLB Models / Anti-Cheat Security) */}
      {qaReport && (() => {
        const passed = qaReport.data.passed;
        const fixPrompt = qaReport.data.fixPrompt || "";
        const items: Array<{ sev: string; loc: string; msg: string; hint?: string }> =
          qaReport.kind === "scripts"
            ? [
                ...(qaReport.data.errors || []).map((e) => ({
                  sev: "error",
                  loc: `${e.file}:${e.line} [${e.tool}]`,
                  msg: e.message,
                })),
                ...(qaReport.data.warnings || []).map((w) => ({
                  sev: "warn",
                  loc: `${w.file}:${w.line} [${w.tool}]`,
                  msg: w.message,
                })),
              ]
            : qaReport.kind === "models"
            ? (qaReport.data.issues || []).map((it) => ({
                sev: it.severity === "error" ? "error" : "warn",
                loc: it.path || qaReport.data.path || it.code,
                msg: it.message,
                hint: it.hint,
              }))
            : qaReport.kind === "ui"
            ? (qaReport.data.findings || []).map((f) => ({
                sev: f.severity === "critical" || f.severity === "high" ? "error" : "warn",
                loc: f.device ? `[${f.device}] ${f.file ? `${f.file}:${f.line || 1}` : f.target || f.code}` : f.file ? `${f.file}:${f.line || 1}` : f.target || f.code,
                msg: f.message,
                hint: f.hint,
              }))
            : (qaReport.data.findings || []).map((f) => ({
                sev: f.severity === "critical" || f.severity === "high" ? "error" : "warn",
                loc: f.file ? `${f.file}:${f.line || 1}` : f.target || f.code,
                msg: f.message,
                hint: f.hint,
              }));

        const missingTools = qaReport.kind === "scripts" ? qaReport.data.missingTools || [] : [];

        return (
          <div className={`qa-report-strip ${passed ? "pass" : "fail"}`}>
            <div className="qa-report-head">
              <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0, flex: 1 }}>
                {passed ? (
                  <CheckCircle2 size={14} color="var(--green)" style={{ flexShrink: 0 }} />
                ) : (
                  <AlertTriangle size={14} color="var(--pin)" style={{ flexShrink: 0 }} />
                )}
                <span className="qa-report-summary" title={qaReport.data.summary}>
                  {qaReport.data.summary}
                </span>
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
                {missingTools.length > 0 && (
                  qaBusy === "install" ? (
                    <button
                      className="btn btn-danger-ghost btn-sm"
                      onClick={() => stopOp("qa", "工具安装")}
                      title="手动停止下载安装"
                    >
                      <Square size={10} fill="currentColor" /> 停止安装
                    </button>
                  ) : (
                    <button
                      className="btn btn-sm"
                      disabled={Boolean(qaBusy)}
                      onClick={handleInstallScriptTools}
                      title={`自动通过代理安装缺失检查器：${missingTools.join(", ")}`}
                    >
                      <Download size={11} />
                      补齐工具 ({missingTools.length})
                    </button>
                  )
                )}
                {items.length > 0 && (
                  <button className="btn btn-ghost btn-sm" onClick={() => setQaExpanded((v) => !v)}>
                    {qaExpanded ? "收起明细" : `展开明细 (${items.length})`}
                  </button>
                )}
                {fixPrompt && (
                  <button
                    className="btn btn-primary btn-sm"
                    onClick={() => {
                      onSendPrompt(fixPrompt);
                      setQaExpanded(false);
                    }}
                  >
                    <Sparkles size={11} /> 一键让 AI 修复
                  </button>
                )}
                <button className="btn btn-ghost btn-icon sm" onClick={() => setQaReport(null)}>
                  <X size={12} />
                </button>
              </div>
            </div>
            {qaExpanded && items.length > 0 && (
              <div className="qa-finding-list">
                {items.slice(0, 12).map((it, idx) => (
                  <div key={idx} className={`qa-finding-item ${it.sev}`}>
                    <span className={`qa-sev-badge ${it.sev}`}>
                      {it.sev === "error" ? "阻断" : "建议"}
                    </span>
                    <span className="qa-finding-loc mono">{it.loc}</span>
                    <span className="qa-finding-msg" title={it.hint || it.msg}>
                      {it.msg}
                    </span>
                  </div>
                ))}
                {items.length > 12 && (
                  <div style={{ fontSize: 10.5, color: "var(--ink-3)", padding: "2px 4px" }}>
                    还有 {items.length - 12} 条未展开，点「一键让 AI 修复」可批量处理。
                  </div>
                )}
              </div>
            )}
          </div>
        );
      })()}

      <div className="spatial-body" style={{ position: "relative" }}>
        <div className="spatial-canvas-col">
          <div
            ref={stageRef}
            className="spatial-stage"
            style={{ cursor: panning ? "grabbing" : tool === "pan" ? "grab" : "default" }}
            onMouseDown={handleStageMouseDown}
            onMouseMove={handleStageMouseMove}
            onMouseUp={handleStageMouseUp}
            onMouseLeave={handleStageMouseUp}
            onDoubleClick={handleStageDoubleClick}
            onContextMenu={(e) => e.preventDefault()}
          >
            {decomposing && (
              <div className="decompose-banner">
                <Loader2 size={13} className="spin" color="var(--cyan)" />
                <span>
                  {samInfo?.ready
                    ? `本地 SAM (${samInfo.providerLabel}) 正在贴合像素级物体轮廓…`
                    : "AI 正在自动识别分解画面中的可选部分…"}
                </span>
                <button
                  type="button"
                  className="btn btn-danger-ghost btn-sm"
                  style={{ height: 22, padding: "0 7px", fontSize: 11, marginLeft: 4 }}
                  onMouseDown={(e) => e.stopPropagation()}
                  onClick={() => stopOp("decompose", "轮廓拆解")}
                >
                  <Square size={9} fill="currentColor" /> 停止
                </button>
              </div>
            )}

            {activePick && refineMode !== "none" && !decomposing && (
              <div
                ref={refineDrag.panelRef}
                className={`decompose-banner refine-floating-bar ${refineDrag.dragging ? "is-panel-dragging" : ""}`}
                style={{ transform: `translate3d(calc(-50% + ${refineDrag.offset.x}px), ${refineDrag.offset.y}px, 0)` }}
                onMouseDown={(e) => e.stopPropagation()}
              >
                <span className="toolbar-drag-grip" {...refineDrag.gripProps}>
                  <GripVertical size={12} />
                </span>
                {refining ? (
                  <>
                    <Loader2 size={13} className="spin" color="var(--cyan)" />
                    <button
                      type="button"
                      className="btn btn-danger-ghost btn-sm"
                      style={{ height: 20, padding: "0 6px", fontSize: 10.5 }}
                      onClick={() => stopOp("refine", "轮廓精修")}
                    >
                      <Square size={8} fill="currentColor" /> 停止
                    </button>
                  </>
                ) : (
                  <Sparkles size={13} color="var(--cyan)" />
                )}
                <span>{refineMode === "add" ? "加选模式：左键加选 · 右键拖移视图" : "排除模式：左键扣除多余区域 · 右键拖移视图"}</span>
                <div className="seg-pill" style={{ marginLeft: 4 }}>
                  <button
                    type="button"
                    className={refineMode === "add" ? "active" : ""}
                    onClick={() => setRefineMode("add")}
                  >
                    + 加选
                  </button>
                  <button
                    type="button"
                    className={refineMode === "exclude" ? "active" : ""}
                    onClick={() => setRefineMode("exclude")}
                  >
                    − 排除
                  </button>
                </div>
                {promptPoints.length > 1 && (
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    style={{ height: 22, padding: "0 7px", fontSize: 11 }}
                    onClick={() => applyRefinePoints(promptPoints.slice(0, -1), true)}
                  >
                    撤回一点
                  </button>
                )}
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  style={{ height: 22, padding: "0 9px", fontSize: 11 }}
                  onClick={() => {
                    setRefineMode("none");
                    setShowPinCard(true);
                  }}
                >
                  完成精修
                </button>
              </div>
            )}

            {liveStreamMode ? (
              <LiveStudioViewport
                onEntityPicked={onEntityPicked}
                projectId={projectId}
                zenMode={zenMode}
                onToggleZenMode={() => onToggleZenMode?.()}
                onSnapshotFrozen={(snap) => {
                  onSnapshotCreated(snap);
                  onToggleLiveStream?.();
                }}
                onSendPrompt={onSendPrompt}
                onToast={onToast}
              />
            ) : !activeSnapshot ? (
              <div className="empty-state">
                <Crosshair size={28} color="var(--accent)" strokeWidth={1.6} />
                <div style={{ fontSize: 14, color: "var(--ink)", fontWeight: 650 }}>实机点选 & 效果图对照视口</div>
                <div style={{ maxWidth: 400, fontSize: 12, lineHeight: 1.6 }}>
                  {studioConnected
                    ? "Roblox Studio 已在线！点左上角「抓实机图」立即拍取并自动识别可点击区域，或点「建图向导」照着效果图 5 步精修。"
                    : "可在「设计画布」直接点开任意地形图、建模图或效果图，放大后会自动拆解成可点击区域；连上 Studio 后可实时抓拍并射线定位 3D 坐标。"}
                </div>
              </div>
            ) : compareMode === "ref_side" && refUrl ? (
              <div className="ref-side-by-side">
                <div className="ref-side-panel">
                  <span className="ref-side-tag">目标效果图 · {mapDirector?.referenceTitle}</span>
                  <img src={refUrl} alt="Target Concept" style={{ maxWidth: "100%", maxHeight: "100%", objectFit: "contain", borderRadius: 4 }} />
                </div>
                <div className="ref-side-panel">
                  <span className="ref-side-tag" style={{ color: "#86efac" }}>当前实机（点击可直接修改）</span>
                  {renderInteractiveFrame(true)}
                </div>
              </div>
            ) : (
              <div
                className="spatial-transform-layer"
                style={{ transform: `translate3d(${pan.x.toFixed(1)}px, ${pan.y.toFixed(1)}px, 0) scale(${zoom})` }}
              >
                {renderInteractiveFrame(false)}
              </div>
            )}

            {/* Draggable Floating Bottom Tool + Reference Comparison HUD */}
            {!liveStreamMode && activeSnapshot && (
              <div
                ref={hudDrag.panelRef}
                className={`floating-hud ${hudDrag.dragging ? "is-panel-dragging" : ""}`}
                style={{ transform: `translate3d(calc(-50% + ${hudDrag.offset.x}px), ${hudDrag.offset.y}px, 0)` }}
                onMouseDown={(e) => e.stopPropagation()}
              >
                <span className="toolbar-drag-grip" {...hudDrag.gripProps}>
                  <GripVertical size={12} />
                </span>
                <button
                  className={`hud-btn ${tool === "select" && compareMode !== "before_after" ? "active" : ""}`}
                  onClick={() => { if (compareMode === "before_after") setCompareMode("none"); setTool("select"); }}
                  title="左键轻点识别部位 · 左键拖框贴合物体 · 点轮廓线取消 · 右键拖动 · 滚轮缩放"
                >
                  <Crosshair size={12} /> 点选 / 拖框
                </button>
                <button
                  className={`hud-btn ${tool === "pan" ? "active" : ""}`}
                  onClick={() => setTool("pan")}
                  title="随时可按住鼠标右键拖动视图，滚轮缩放"
                >
                  <Hand size={12} /> 平移
                </button>

                <div className="divider-v" />

                <button
                  className={`hud-btn ${showRegions ? "active" : ""}`}
                  onClick={() => setShowRegions((s) => !s)}
                  title="开启后鼠标移到物体上即沿真实轮廓发光高亮"
                >
                  {showRegions ? <Eye size={12} /> : <EyeOff size={12} />}
                  轮廓选区 ({activeSnapshot.regions?.length || 0})
                </button>
                {showRegions && (activeSnapshot.regions?.length || 0) > 0 && (
                  <button
                    className={`hud-btn ${showAllOutlines ? "active" : ""}`}
                    onClick={() => setShowAllOutlines((v) => !v)}
                    title="显示或隐藏所有物体的淡描边（默认仅悬停时显示，零干扰）"
                  >
                    {showAllOutlines ? "全描边" : "仅悬停"}
                  </button>
                )}

                {refUrl && (
                  <>
                    <div className="divider-v" />
                    <button
                      className={`hud-btn ${compareMode === "ref_side" ? "active" : ""}`}
                      onClick={() => setCompareMode((m) => (m === "ref_side" ? "none" : "ref_side"))}
                      title="左：目标效果图 ｜ 右：当前实机"
                    >
                      <Columns2 size={12} /> 并排效果图
                    </button>
                    <button
                      className={`hud-btn ${compareMode === "ref_overlay" ? "active" : ""}`}
                      onClick={() => setCompareMode((m) => (m === "ref_overlay" ? "none" : "ref_overlay"))}
                      title="半透明效果图叠在实机画面上对齐透视"
                    >
                      叠图对照
                    </button>
                  </>
                )}

                {parentSnapshot && (
                  <button
                    className={`hud-btn ${compareMode === "before_after" ? "active" : ""}`}
                    onClick={() => setCompareMode((m) => (m === "before_after" ? "none" : "before_after"))}
                  >
                    改前/改后
                  </button>
                )}

                <div className="divider-v" />

                <button
                  className="hud-btn"
                  onClick={() => {
                    const cur = viewAnimModeRef.current === "lerp" ? targetViewRef.current : viewRef.current;
                    animateViewTo(Math.max(0.55, Number((cur.zoom / 1.2).toFixed(3))), cur.x, cur.y);
                  }}
                >
                  <Minus size={12} />
                </button>
                <button
                  className="hud-btn mono"
                  style={{ minWidth: 42, justifyContent: "center", fontSize: 11 }}
                  onClick={() => animateViewTo(1, 0, 0)}
                  title="复位到 100% 居中（也可双击空白复位）"
                >
                  {Math.round(zoom * 100)}%
                </button>
                <button
                  className="hud-btn"
                  onClick={() => {
                    const cur = viewAnimModeRef.current === "lerp" ? targetViewRef.current : viewRef.current;
                    animateViewTo(Math.min(4, Number((cur.zoom * 1.2).toFixed(3))), cur.x, cur.y);
                  }}
                >
                  <Plus size={12} />
                </button>
                <button className="hud-btn" onClick={() => animateViewTo(1, 0, 0)} title="复位居中">
                  <Maximize size={11} />
                </button>
                {onSendToGeminiWeb && (
                  <>
                    <div className="divider-v" />
                    <button
                      className="hud-btn active"
                      onClick={() =>
                        onSendToGeminiWeb({
                          snapshotId: activeSnapshot.id,
                          pickIds: activePick ? [activePick.id] : [],
                          note: activePick
                            ? `请查看当前选中的实机轮廓与 3D 坐标并给出/执行调整方案`
                            : `请查看当前实机画面「${activeSnapshot.title}」`,
                          copyMode: "image",
                          autoPaste: true,
                        })
                      }
                      title="把当前实机画面与选中轮廓一键自动贴进左侧 Gemini 网页输入框（也可直接把下方缩略图拖过去）"
                    >
                      <Sparkles size={11} /> 发给 Gemini
                    </button>
                  </>
                )}
              </div>
            )}
          </div>

          {compareMode === "ref_overlay" && refUrl && (
            <div style={{ padding: "6px 14px", background: "var(--bg-surface)", borderTop: "1px solid var(--border)", display: "flex", alignItems: "center", gap: 10 }}>
              <span style={{ fontSize: 11, color: "var(--ink-2)" }}>效果图透明度</span>
              <input type="range" min={0} max={90} value={refOpacity} onChange={(e) => setRefOpacity(Number(e.target.value))} style={{ flex: 1 }} />
              <span className="mono" style={{ fontSize: 11, color: "var(--cyan)", width: 34 }}>{refOpacity}%</span>
            </div>
          )}

          {compareMode === "before_after" && parentSnapshot && (
            <div style={{ padding: "6px 14px", background: "var(--bg-surface)", borderTop: "1px solid var(--border)", display: "flex", alignItems: "center", gap: 10 }}>
              <span style={{ fontSize: 11, color: "var(--ink-2)" }}>修改前</span>
              <input type="range" min={0} max={100} value={diffSplit} onChange={(e) => setDiffSplit(Number(e.target.value))} style={{ flex: 1 }} />
              <span style={{ fontSize: 11, color: "var(--cyan)", fontWeight: 600 }}>修改后</span>
            </div>
          )}

          {showFilmstrip && snapshots.length > 0 && (
            <div ref={filmstripRef} className="filmstrip">
              {snapshots.map((s) => (
                <div
                  key={s.id}
                  className={`film-thumb ${activeSnapshot?.id === s.id ? "active" : ""}`}
                  draggable
                  onMouseEnter={() => {
                    clearHoverDelTimer();
                    const sid = s.id;
                    hoverDelTimerRef.current = window.setTimeout(() => {
                      hoverDelTimerRef.current = null;
                      setHoverDelSnapId(sid);
                    }, 420);
                  }}
                  onMouseLeave={() => {
                    clearHoverDelTimer();
                    setHoverDelSnapId((cur) => (cur === s.id ? null : cur));
                  }}
                  onDragStart={(e) => {
                    clearHoverDelTimer();
                    setHoverDelSnapId(null);
                    startNativeCanvasDrag(e, {
                      path: s.meta?.sourcePath || s.image_path || s.title,
                      name: s.title,
                      kind: "snapshot",
                      projectId,
                      snapshotId: s.id,
                      previewUrl: s.imageUrl,
                    });
                  }}
                  onDragEnd={() => setActiveDragItem(null)}
                  onClick={() => onSelectSnapshot(s)}
                  title={`${s.title} · 点击查看，拖入左侧对话框可直接引用`}
                >
                  <img src={s.imageUrl} alt={s.title} loading="lazy" decoding="async" draggable={false} />
                  {onDeleteSnapshot && (hoverDelSnapId === s.id || deletingSnapId === s.id) && (
                    <button
                      type="button"
                      className="film-thumb-del"
                      draggable={false}
                      disabled={deletingSnapId === s.id}
                      title="删除该文件"
                      aria-label={`删除 ${s.title}`}
                      onMouseDown={(e) => e.stopPropagation()}
                      onClick={async (e) => {
                        e.stopPropagation();
                        e.preventDefault();
                        if (deletingSnapId) return;
                        clearHoverDelTimer();
                        setDeletingSnapId(s.id);
                        try {
                          await onDeleteSnapshot(s);
                        } finally {
                          setDeletingSnapId((cur) => (cur === s.id ? null : cur));
                          setHoverDelSnapId((cur) => (cur === s.id ? null : cur));
                        }
                      }}
                    >
                      {deletingSnapId === s.id ? (
                        <Loader2 size={10} className="spin" />
                      ) : (
                        <X size={10} strokeWidth={2.5} />
                      )}
                    </button>
                  )}
                  <div className="film-thumb-cap">{s.title}</div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Floating Slide-Over Spatial Inspector Drawer */}
        {showInspector && (
          <div className="inspector-drawer">
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", padding: "0 2px 4px", borderBottom: "1px solid var(--border)" }}>
              <span style={{ fontSize: 12, fontWeight: 650, color: "var(--ink)" }}>空间坐标与子部件</span>
              <button className="btn btn-ghost btn-icon sm" onClick={() => setShowInspector(false)}>
                <X size={13} />
              </button>
            </div>

            {!activePick ? (
              <div className="empty-state" style={{ margin: "auto 0" }}>
                <Crosshair size={22} strokeWidth={1.6} color="var(--accent)" />
                <div style={{ fontSize: 11.5, lineHeight: 1.6 }}>
                  点击画面里的任意热区或像素，这里会展示精确 3D 世界坐标、完整层级路径与可勾选子部件树。
                </div>
              </div>
            ) : (
              <>
                <div style={{ display: "flex", gap: 6 }}>
                  <button
                    className="btn btn-pin"
                    style={{ flex: 1 }}
                    onClick={() => {
                      onAttachPick({ pick: activePick, focusedPartPaths: focusedParts });
                      onToast("已挂载空间选区到左侧对话");
                    }}
                  >
                    <Send size={12} /> 挂载到对话
                    {focusedParts.length > 0 ? ` (${focusedParts.length})` : ""}
                  </button>
                  <button className="btn btn-icon" onClick={() => setShowPinCard((v) => !v)} title="呼出标点就地微调框">
                    <Sparkles size={13} color="var(--accent)" />
                  </button>
                </div>

                {!isolation && (
                  <button
                    className="btn btn-isolate btn-sm"
                    style={{ width: "100%", justifyContent: "center" }}
                    disabled={isolating}
                    onClick={() => handleIsolateRender()}
                  >
                    {isolating ? <Loader2 size={12} className="spin" /> : <Box size={12} />}
                    实机单独渲染此模型（4 视角检查）
                  </button>
                )}

                {/* Inline Real-Time Part/Model Micro-Tuner (Scale / Pos / Yaw / Snap-to-Ground / Color) */}
                {studioConnected && (primary?.ownerModel?.fullName || primary?.hitInstance?.fullName) && (() => {
                  const targetFull = String(primary?.ownerModel?.fullName || primary?.hitInstance?.fullName || "");
                  const isSynced = livePartObj?.path === targetFull;
                  const loadTargetObj = async () => {
                    setTuningPartBusy(true);
                    try {
                      const r = await api.listStudioTunableObjects("", targetFull, 4);
                      if (r.focused) setLivePartObj(r.focused);
                    } catch {
                      // ignore
                    } finally {
                      setTuningPartBusy(false);
                    }
                  };
                  const applyPartPatch = async (patch: Record<string, any>) => {
                    setTuningPartBusy(true);
                    try {
                      const r = await api.applyStudioObject({ target_path: targetFull, patch, capture_frame: false });
                      if (r.object) setLivePartObj(r.object);
                    } catch (e: any) {
                      onToast(`实时微调失败：${e?.message || String(e)}`);
                    } finally {
                      setTuningPartBusy(false);
                    }
                  };
                  return (
                    <div className="inspector-card sp-tuner-card">
                      <div className="inspector-title">
                        <span>
                          <SlidersHorizontal size={11} style={{ verticalAlign: -1, marginRight: 4 }} />
                          部件实时微调
                        </span>
                        <div style={{ display: "flex", gap: 4 }}>
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            style={{ height: 20, padding: "0 5px", fontSize: 10 }}
                            disabled={tuningPartBusy}
                            onClick={loadTargetObj}
                            title="从 Studio 读取该部件最新变换数据"
                          >
                            <RefreshCw size={10} className={tuningPartBusy ? "spin" : ""} /> {isSynced ? "刷新" : "读取数据"}
                          </button>
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            style={{ height: 20, padding: "0 5px", fontSize: 10 }}
                            disabled={capturing}
                            onClick={() => handleCaptureStudio("current")}
                            title="在当前视角重拍刷新实机画布"
                          >
                            <Camera size={10} /> 刷新图
                          </button>
                        </div>
                      </div>

                      <div style={{ display: "flex", gap: 5, marginBottom: 6 }}>
                        <button type="button" className="btn btn-sm" style={{ flex: 1, justifyContent: "center" }} disabled={tuningPartBusy} onClick={() => applyPartPatch({ snapToGround: true })}>
                          <ArrowDownToLine size={11} /> 一键贴地
                        </button>
                        <button type="button" className="btn btn-sm" style={{ flex: 1, justifyContent: "center" }} disabled={tuningPartBusy} onClick={() => applyPartPatch({ focusCamera: true })}>
                          <Crosshair size={11} /> 聚焦镜头
                        </button>
                      </div>

                      <div className="qpt-param-row" style={{ marginBottom: 5 }}>
                        <div className="qpt-param-top">
                          <span className="qpt-param-key">整体缩放 Scale</span>
                          <span className="mono" style={{ fontSize: 10.5 }}>{(isSynced ? livePartObj!.scale : 1.0).toFixed(2)}×</span>
                        </div>
                        <div className="qpt-slider-line">
                          <input
                            type="range"
                            min={0.2}
                            max={3.0}
                            step={0.05}
                            value={isSynced ? livePartObj!.scale : 1.0}
                            onChange={(e) => {
                              const sc = parseFloat(e.target.value);
                              setLivePartObj((prev) =>
                                prev && prev.path === targetFull
                                  ? { ...prev, scale: sc }
                                  : {
                                      name: primary?.ownerModel?.name || primary?.hitInstance?.name || "Object",
                                      path: targetFull,
                                      className: primary?.hitInstance?.className || "Model",
                                      pos: (hitPos as [number, number, number]) || [0, 0, 0],
                                      size: [1, 1, 1],
                                      rotDeg: [0, 0, 0],
                                      scale: sc,
                                      color: "#cccccc",
                                      transparency: 0,
                                      material: "SmoothPlastic",
                                      partCount: 1,
                                      dist: 0,
                                    }
                              );
                            }}
                            onPointerUp={(e) => applyPartPatch({ scale: parseFloat((e.target as HTMLInputElement).value) })}
                            onKeyUp={(e) => applyPartPatch({ scale: parseFloat((e.target as HTMLInputElement).value) })}
                          />
                        </div>
                      </div>

                      <div className="qpt-param-row" style={{ marginBottom: 5 }}>
                        <div className="qpt-param-top">
                          <span className="qpt-param-key">水平旋转 Yaw</span>
                          <span className="mono" style={{ fontSize: 10.5 }}>{(isSynced ? livePartObj!.rotDeg[1] : 0).toFixed(0)}°</span>
                        </div>
                        <div className="qpt-slider-line">
                          <input
                            type="range"
                            min={-180}
                            max={180}
                            step={5}
                            value={isSynced ? livePartObj!.rotDeg[1] : 0}
                            onChange={(e) => {
                              const yw = parseFloat(e.target.value);
                              setLivePartObj((prev) =>
                                prev && prev.path === targetFull
                                  ? { ...prev, rotDeg: [prev.rotDeg[0], yw, prev.rotDeg[2]] }
                                  : {
                                      name: primary?.ownerModel?.name || primary?.hitInstance?.name || "Object",
                                      path: targetFull,
                                      className: primary?.hitInstance?.className || "Model",
                                      pos: (hitPos as [number, number, number]) || [0, 0, 0],
                                      size: [1, 1, 1],
                                      rotDeg: [0, yw, 0],
                                      scale: 1,
                                      color: "#cccccc",
                                      transparency: 0,
                                      material: "SmoothPlastic",
                                      partCount: 1,
                                      dist: 0,
                                    }
                              );
                            }}
                            onPointerUp={(e) => applyPartPatch({ yawDeg: parseFloat((e.target as HTMLInputElement).value) })}
                            onKeyUp={(e) => applyPartPatch({ yawDeg: parseFloat((e.target as HTMLInputElement).value) })}
                          />
                        </div>
                      </div>

                      <div className="qpt-param-row" style={{ marginBottom: 5 }}>
                        <div className="qpt-param-top">
                          <span className="qpt-param-key">位置微移 (stud)</span>
                        </div>
                        <div className="qpt-nudge-grid">
                          {([
                            ["X", [1, 0, 0]],
                            ["Y", [0, 1, 0]],
                            ["Z", [0, 0, 1]],
                          ] as const).map(([axis, vec]) => (
                            <div key={axis} className="qpt-nudge-row">
                              <span className="mono">{axis}</span>
                              {[-5, -1, 1, 5].map((d) => (
                                <button
                                  key={d}
                                  type="button"
                                  className="qpt-chip"
                                  disabled={tuningPartBusy}
                                  onClick={() => applyPartPatch({ deltaPos: [vec[0] * d, vec[1] * d, vec[2] * d] })}
                                >
                                  {d > 0 ? `+${d}` : d}
                                </button>
                              ))}
                            </div>
                          ))}
                        </div>
                      </div>

                      <div className="qpt-param-row">
                        <div className="qpt-color-line" style={{ justifyContent: "space-between" }}>
                          <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                            <span>染色</span>
                            <input
                              type="color"
                              value={isSynced ? livePartObj!.color : "#cccccc"}
                              onChange={(e) => applyPartPatch({ color: e.target.value })}
                            />
                          </label>
                          <label style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                            <span>透明</span>
                            <input
                              type="range"
                              min={0}
                              max={1}
                              step={0.05}
                              style={{ width: 68 }}
                              value={isSynced ? livePartObj!.transparency : 0}
                              onChange={(e) => {
                                const tr = parseFloat(e.target.value);
                                setLivePartObj((prev) =>
                                  prev && prev.path === targetFull
                                    ? { ...prev, transparency: tr }
                                    : {
                                        name: primary?.ownerModel?.name || primary?.hitInstance?.name || "Object",
                                        path: targetFull,
                                        className: primary?.hitInstance?.className || "Model",
                                        pos: (hitPos as [number, number, number]) || [0, 0, 0],
                                        size: [1, 1, 1],
                                        rotDeg: [0, 0, 0],
                                        scale: 1,
                                        color: "#cccccc",
                                        transparency: tr,
                                        material: "SmoothPlastic",
                                        partCount: 1,
                                        dist: 0,
                                      }
                                );
                              }}
                              onPointerUp={(e) => applyPartPatch({ transparency: parseFloat((e.target as HTMLInputElement).value) })}
                              onKeyUp={(e) => applyPartPatch({ transparency: parseFloat((e.target as HTMLInputElement).value) })}
                            />
                          </label>
                        </div>
                      </div>
                    </div>
                  );
                })()}

                {activePick.cropUrl && (
                  <div className="inspector-card">
                    <div className="inspector-title">
                      <span>2.5× 局部放大</span>
                      <span className="mono" style={{ fontSize: 10, color: "var(--ink-3)" }}>
                        {activePick.u.toFixed(2)}, {activePick.v.toFixed(2)}
                      </span>
                    </div>
                    <div className="loupe-frame">
                      <img src={activePick.cropUrl} alt="Zoomed crop" />
                    </div>
                  </div>
                )}

                <div className="inspector-card">
                  <div className="inspector-title">
                    <span>精确三维定位</span>
                    {hitPos && (
                      <button className="btn btn-ghost btn-sm" style={{ height: 20, padding: "0 5px", fontSize: 10.5 }} onClick={copyVector3}>
                        {copiedCoord ? <Check size={11} color="var(--green)" /> : <Copy size={11} />}
                        {copiedCoord ? "已复制" : "Vector3"}
                      </button>
                    )}
                  </div>
                  {hitPos && (
                    <div className="xyz-grid" style={{ marginBottom: 8 }}>
                      <div className="xyz-cell"><span className="xyz-axis x">X</span><span>{hitPos[0]}</span></div>
                      <div className="xyz-cell"><span className="xyz-axis y">Y</span><span>{hitPos[1]}</span></div>
                      <div className="xyz-cell"><span className="xyz-axis z">Z</span><span>{hitPos[2]}</span></div>
                    </div>
                  )}
                  {primary?.ownerModel && (
                    <div style={{ marginBottom: 6 }}>
                      <div style={{ fontSize: 10.5, color: "var(--ink-3)", marginBottom: 3 }}>所属模型层级</div>
                      <PathBreadcrumbs path={primary.ownerModel.fullName} />
                    </div>
                  )}
                  {primary?.hitInstance && (
                    <div style={{ marginBottom: 5 }}>
                      <div style={{ fontSize: 10.5, color: "var(--ink-3)", marginBottom: 3 }}>
                        直接命中 · {primary.hitInstance.className}
                      </div>
                      <PathBreadcrumbs path={primary.hitInstance.fullName} />
                    </div>
                  )}
                </div>

                <div className="inspector-card">
                  <div className="inspector-title">
                    <span>
                      <Layers size={11} style={{ verticalAlign: -1, marginRight: 4 }} />
                      包含子部件 ({containedParts.length})
                    </span>
                    {focusedParts.length > 0 && (
                      <button className="btn btn-ghost btn-sm" style={{ height: 20, padding: "0 5px", fontSize: 10.5 }} onClick={() => setFocusedParts([])}>
                        清空
                      </button>
                    )}
                  </div>
                  {containedParts.length > 5 && (
                    <input
                      className="input"
                      placeholder="过滤子部件名或材质…"
                      value={partSearch}
                      onChange={(e) => setPartSearch(e.target.value)}
                      style={{ width: "100%", marginBottom: 6, height: 26, fontSize: 11.5 }}
                    />
                  )}
                  {filteredParts.length === 0 ? (
                    <div style={{ fontSize: 11.5, color: "var(--ink-3)" }}>无下级子部件</div>
                  ) : (
                    <div className="part-list">
                      {filteredParts.map((pt, i) => {
                        const key = pt.fullName || pt.name;
                        const selected = focusedParts.includes(key);
                        const sz = pt.size || pt.localSize;
                        return (
                          <div key={`${key}_${i}`} className={`part-row ${selected ? "selected" : ""}`} onClick={() => togglePart(key)}>
                            <input type="checkbox" checked={selected} readOnly />
                            {pt.color && <span className="swatch" style={{ background: pt.color }} />}
                            <div style={{ flex: 1, minWidth: 0 }}>
                              <div style={{ fontWeight: 500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{pt.name}</div>
                              <div style={{ fontSize: 10.5, color: "var(--ink-3)" }}>
                                {pt.material || (pt.materials || []).join("/") || pt.className}
                                {sz ? ` · ${sz[0]}×${sz[1]}×${sz[2]}` : ""}
                              </div>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>

                {nearbyObjects.length > 0 && (
                  <div className="inspector-card">
                    <div className="inspector-title">周边邻近物体 ({nearbyObjects.length})</div>
                    <div className="part-list" style={{ maxHeight: 110 }}>
                      {nearbyObjects.map((nb, i) => (
                        <div key={i} className="part-row" style={{ cursor: "default" }}>
                          <div style={{ flex: 1, minWidth: 0 }}>
                            <div style={{ fontWeight: 500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{nb.name}</div>
                            <div style={{ fontSize: 10.5, color: "var(--ink-3)" }}>距命中点 {nb.distanceFromHit ?? "?"} stud</div>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        )}
      </div>
    </div>
  );
};
