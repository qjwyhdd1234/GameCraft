import React, { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  AtSign,
  Box,
  ChevronLeft,
  ChevronRight,
  Crosshair,
  FileText,
  Globe,
  GripVertical,
  Hand,
  Maximize,
  Minus,
  Plus,
  RefreshCw,
  Send,
  SlidersHorizontal,
  Sparkles,
  StickyNote,
  ThumbsDown,
  ThumbsUp,
  Trash2,
  X,
} from "lucide-react";
import { api } from "../api";
import { CreationCard } from "./CreationCard";
import {
  isPointNearChatPane,
  isPointOverChatPane,
  notifyCanvasDragActive,
  notifyPointerDragChat,
  notifyPointerDropChat,
  setActiveDragItem,
  startNativeCanvasDrag,
  type GameCraftDragItem,
} from "../dragBridge";
import { useDraggablePanel } from "../hooks/useDraggablePanel";
import { PopoverMenu } from "./PopoverMenu";
import type { CanvasCreation, GenexBoardData, GenexBoardItem, GenexSticky } from "../types";

interface Props {
  creations?: CanvasCreation[];
  onOpenDraft?: (draft: CanvasCreation) => void;
  kind: "design" | "asset";
  projectId: string;
  items: GenexBoardItem[];
  board: GenexBoardData;
  studioEnabled?: boolean;
  onSwitchKind?: (next: "design" | "asset" | "tuner") => void;
  onPatchBoard: (patch: Record<string, any>) => Promise<void>;
  onSendBoardFeedback: (promptText: string) => void;
  onRefresh: () => void;
  onOpenModelPath: (relPath: string) => void;
  onOpenFilePath: (relPath: string) => void;
  onImportImageToSpatial: (relPath: string, name: string) => void;
  onSetReferenceImage?: (relPath: string, name: string) => void;
  onSendToGeminiWeb?: (opts: {
    imagePath?: string;
    note?: string;
    copyMode?: "auto" | "image" | "text";
    autoPaste?: boolean;
  }) => void;
  onMentionFile: (relPath: string) => void;
  onToast: (msg: string) => void;
}

const IMG_EXTS = new Set([".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif"]);
const MODEL_EXTS = new Set([".glb", ".gltf", ".fbx", ".obj", ".blend"]);
const AUDIO_EXTS = new Set([".wav", ".mp3", ".ogg", ".m4a"]);

const CARD_W = 256;
const CARD_H_DESIGN = 250;
const CARD_H_ASSET = 272;
const GAP_X = 24;
const GAP_Y = 26;

interface SnapGuide {
  axis: "v" | "h";
  pos: number;
  from: number;
  to: number;
  label?: string;
}

const FadeThumb: React.FC<{ src: string; alt: string }> = React.memo(({ src, alt }) => {
  const [loaded, setLoaded] = useState(false);
  const imgRef = useRef<HTMLImageElement | null>(null);

  useEffect(() => {
    const el = imgRef.current;
    if (el && el.complete && el.naturalWidth > 0) {
      setLoaded(true);
    } else {
      setLoaded(false);
    }
  }, [src]);

  return (
    <div className="thumb-fade-wrap">
      <div className={`shimmer-box thumb-skeleton ${loaded ? "hidden" : ""}`} />
      <img
        ref={imgRef}
        src={src}
        alt={alt}
        loading="lazy"
        draggable={false}
        className={`thumb-fade-img ${loaded ? "loaded" : ""}`}
        onLoad={() => setLoaded(true)}
        onError={() => setLoaded(true)}
      />
    </div>
  );
});

function buildGroupedLayout(
  items: GenexBoardItem[],
  opts: { compact?: boolean; cols?: number; cardW?: number; cardH?: number; gapX?: number; gapY?: number; startY?: number } = {}
) {
  const { cols = 4, cardW = CARD_W, cardH = CARD_H_DESIGN, gapX = 24, gapY = 26, startY = 44 } = opts;
  const byGroup = new Map<string, GenexBoardItem[]>();
  for (const it of items) {
    const key = opts.compact ? "all" : it.group;
    const arr = byGroup.get(key) || [];
    arr.push(it);
    byGroup.set(key, arr);
  }
  const posMap = new Map<string, { x: number; y: number }>();
  const stepX = cardW + gapX;
  const stepY = cardH + gapY;
  let curY = startY;
  for (const [, grpItems] of byGroup.entries()) {
    const effCols = Math.max(1, Math.min(cols, grpItems.length));
    grpItems.forEach((it, idx) => {
      posMap.set(it.path, {
        x: 20 + (idx % effCols) * stepX,
        y: curY + Math.floor(idx / effCols) * stepY,
      });
    });
    curY += Math.ceil(grpItems.length / effCols) * stepY + 46;
  }
  return posMap;
}

function computeGroupHeaders(items: GenexBoardItem[], getPos: (it: GenexBoardItem) => { x: number; y: number } | undefined) {
  const stats = new Map<string, { count: number; minX: number; minY: number }>();
  for (const it of items) {
    const p = getPos(it);
    if (!p) continue;
    const cur = stats.get(it.group) || { count: 0, minX: p.x, minY: p.y };
    cur.count += 1;
    cur.minX = Math.min(cur.minX, p.x);
    cur.minY = Math.min(cur.minY, p.y);
    stats.set(it.group, cur);
  }
  return Array.from(stats.entries()).map(([group, st]) => ({
    group: group === "root" ? "根目录" : group,
    count: st.count,
    x: st.minX,
    y: st.minY - 28,
  }));
}

const DEFAULT_CANVAS_LIMIT = 240;
const CONCEPT_PATH_RE = /(archipelago-concept|concept_refs|3a-concepts|homestead\/|img\/(homestead|map-top)|00-macro-world|visual-concept|-concept|_concept|-vs-actual|compare-sheet)/i;

function isConceptEffectItem(it: GenexBoardItem): boolean {
  if (!IMG_EXTS.has(it.ext)) return false;
  return it.contentClass?.kind === "concept_art" || CONCEPT_PATH_RE.test(it.path);
}

export const BoardCanvasPane: React.FC<Props> = ({
  kind,
  projectId,
  items: files,
  creations,
  onOpenDraft,
  board,
  studioEnabled = true,
  onSwitchKind,
  onPatchBoard,
  onSendBoardFeedback,
  onRefresh,
  onOpenModelPath,
  onOpenFilePath,
  onImportImageToSpatial,
  onSetReferenceImage,
  onSendToGeminiWeb,
  onMentionFile,
  onToast,
}) => {
  const items = useMemo(() => {
    if (kind !== "asset" || !creations?.length) return files;
    // Board-only keys never go through file drag, mention, preview or modification APIs.
    const drafts = creations.map((creation): GenexBoardItem => ({
      path: "creation:" + creation.kind + ":" + creation.id,
      name: creation.name,
      group: creation.kind === "model" ? "建模草稿" : "特效作品",
      ext: creation.kind === "model" ? ".draft" : ".effect",
      bytes: 0, mtime: Date.parse(creation.date || "") / 1000 || 0, creation,
    }));
    return [...drafts, ...files].sort((a,b) => (b.mtime || 0) - (a.mtime || 0));
  }, [kind, creations, files]);
  const [tool, setTool] = useState<"move" | "sticky">("move");
  const [groupFilter, setGroupFilter] = useState("__all__");
  const [designCategory, setDesignCategory] = useState<"all" | "concept" | "image" | "html">("all");
  const [assetCategory, setAssetCategory] = useState<"all" | "3d" | "image" | "audio" | "html" | "vfx">("all");
  const [search, setSearch] = useState("");
  const [activeHtmlItem, setActiveHtmlItem] = useState<GenexBoardItem | null>(null);
  const [lightboxPath, setLightboxPath] = useState("");
  const [lightboxClosing, setLightboxClosing] = useState(false);
  const lightboxCloseTimerRef = useRef<number | null>(null);

  const closeLightbox = () => {
    if (lightboxCloseTimerRef.current !== null) return;
    setLightboxClosing(true);
    lightboxCloseTimerRef.current = window.setTimeout(() => {
      lightboxCloseTimerRef.current = null;
      setLightboxPath("");
      setLightboxClosing(false);
    }, 255);
  };

  useEffect(
    () => () => {
      if (lightboxCloseTimerRef.current !== null) {
        window.clearTimeout(lightboxCloseTimerRef.current);
        lightboxCloseTimerRef.current = null;
      }
    },
    []
  );

  const [cam, setCam] = useState<{ x: number; y: number; scale: number }>({ x: 24, y: 28, scale: 0.88 });
  const [panning, setPanning] = useState(false);
  const [canvasLimit, setCanvasLimit] = useState(DEFAULT_CANVAS_LIMIT);
  const [draggingCardPath, setDraggingCardPath] = useState<string | null>(null);
  const [draggingStickyId, setDraggingStickyId] = useState<string | null>(null);
  const [snapGuides, setSnapGuides] = useState<SnapGuide[]>([]);
  const [lightboxLoaded, setLightboxLoaded] = useState(false);
  const [lightboxZoomed, setLightboxZoomed] = useState(false);

  const vpRef = useRef<HTMLDivElement | null>(null);
  const camRef = useRef(cam);
  camRef.current = cam;
  const targetCamRef = useRef<{ x: number; y: number; scale: number }>(cam);
  const animModeRef = useRef<"idle" | "lerp" | "inertia">("idle");
  const animRafRef = useRef<number | null>(null);
  const animLastTsRef = useRef<number>(0);
  const velRef = useRef<{ vx: number; vy: number; lastX: number; lastY: number; lastT: number }>({
    vx: 0,
    vy: 0,
    lastX: 0,
    lastY: 0,
    lastT: 0,
  });
  const fittedToggleRef = useRef(false);

  const panStartRef = useRef<{ mx: number; my: number; cx: number; cy: number } | null>(null);
  const dragCardRef = useRef<{
    path: string;
    item: GameCraftDragItem;
    mx: number;
    my: number;
    ox: number;
    oy: number;
    lastPos: { x: number; y: number };
    overChat: boolean;
  } | null>(null);
  const dragStickyRef = useRef<{ id: string; mx: number; my: number; ox: number; oy: number; lastPos: { x: number; y: number } } | null>(null);
  const [localPlaces, setLocalPlaces] = useState<Record<string, { x: number; y: number }>>({});
  const [pointerGhost, setPointerGhost] = useState<{ x: number; y: number; name: string } | null>(null);

  const dockDrag = useDraggablePanel({ storageKey: `board_dock_${kind}`, containerRef: vpRef });
  const tellDrag = useDraggablePanel({ storageKey: `board_tell_${kind}`, containerRef: vpRef });

  const buildDragItem = (item: GenexBoardItem): GameCraftDragItem => {
    const isImg = IMG_EXTS.has(item.ext);
    const is3d = MODEL_EXTS.has(item.ext);
    return {
      path: item.path,
      name: item.name,
      kind: isImg ? "image" : is3d ? "model" : "file",
      projectId,
      previewUrl: isImg
        ? api.thumbUrl(item.path, projectId, 240)
        : item.previewImage
          ? api.thumbUrl(item.previewImage, projectId, 240)
          : undefined,
    };
  };

  // Global window listeners while dragging a canvas card so dragging across the divider into ChatPane never breaks!
  useEffect(() => {
    if (!draggingCardPath) return;
    let armedGeminiDrop = false;
    const onWinMove = (ev: MouseEvent) => {
      const d = dragCardRef.current;
      if (!d) return;
      const nearChat = isPointNearChatPane(ev.clientX, ev.clientY, 52);
      if (nearChat && !armedGeminiDrop) {
        armedGeminiDrop = true;
        notifyCanvasDragActive(d.item);
      } else if (!nearChat && armedGeminiDrop) {
        armedGeminiDrop = false;
        notifyCanvasDragActive(null);
      }
      if (isPointOverChatPane(ev.clientX, ev.clientY)) {
        if (!d.overChat) {
          d.overChat = true;
          setSnapGuides([]);
          notifyPointerDragChat(d.item);
        }
        setPointerGhost({ x: ev.clientX, y: ev.clientY, name: d.item.name });
        return;
      }
      if (d.overChat) {
        d.overChat = false;
        notifyPointerDragChat(null);
        setPointerGhost(null);
      }
    };
    const onWinUp = (ev: MouseEvent) => {
      const d = dragCardRef.current;
      if (!d) return;
      const droppedOnChat = d.overChat || isPointOverChatPane(ev.clientX, ev.clientY);
      dragCardRef.current = null;
      setDraggingCardPath(null);
      setSnapGuides([]);
      notifyPointerDragChat(null);
      if (armedGeminiDrop) {
        armedGeminiDrop = false;
        notifyCanvasDragActive(null);
      }
      setPointerGhost(null);
      if (droppedOnChat) {
        // Restore card to its original canvas spot and attach file to ChatPane / GeminiWebPane
        setLocalPlaces((prev) => ({ ...prev, [d.path]: { x: d.ox, y: d.oy } }));
        notifyPointerDropChat(d.item);
        return;
      }
      if (d.lastPos && (d.lastPos.x !== d.ox || d.lastPos.y !== d.oy)) {
        if (!isFilteredRef.current) {
          onPatchBoard({ path: d.path, place: d.lastPos });
        }
      }
    };
    window.addEventListener("mousemove", onWinMove);
    window.addEventListener("mouseup", onWinUp);
    return () => {
      window.removeEventListener("mousemove", onWinMove);
      window.removeEventListener("mouseup", onWinUp);
      if (armedGeminiDrop) {
        notifyCanvasDragActive(null);
      }
      if (dragCardRef.current) {
        dragCardRef.current = null;
        notifyPointerDragChat(null);
      }
    };
  }, [draggingCardPath]);
  const [localStickyPos, setLocalStickyPos] = useState<Record<string, { x: number; y: number }>>({});
  const [stickyDrafts, setStickyDrafts] = useState<Record<string, string>>({});
  const stickyDraftsRef = useRef<Record<string, string>>({});
  stickyDraftsRef.current = stickyDrafts;
  const isFilteredRef = useRef(false);
  const [vpSize, setVpSize] = useState<{ w: number; h: number }>({ w: 960, h: 680 });
  const autoFittedRef = useRef(false);

  // Sync sticky draft cache cleanly when board stickies refresh from backend
  useEffect(() => {
    const liveIds = new Set((board.stickies || []).map((s) => s.id));
    setStickyDrafts((prev) => {
      let changed = false;
      const next: Record<string, string> = {};
      for (const [k, v] of Object.entries(prev)) {
        if (liveIds.has(k)) next[k] = v;
        else changed = true;
      }
      return changed ? next : prev;
    });
  }, [board.stickies]);

  const stopCamAnim = () => {
    animModeRef.current = "idle";
    if (animRafRef.current !== null) {
      cancelAnimationFrame(animRafRef.current);
      animRafRef.current = null;
    }
  };

  const startCamLoop = () => {
    if (animRafRef.current !== null) return;
    animLastTsRef.current = performance.now();
    const tick = (now: number) => {
      const dt = Math.min(0.05, Math.max(0.004, (now - animLastTsRef.current) / 1000));
      animLastTsRef.current = now;
      const mode = animModeRef.current;

      if (mode === "lerp") {
        const cur = camRef.current;
        const tgt = targetCamRef.current;
        const alpha = 1 - Math.exp(-16 * dt);
        const nx = cur.x + (tgt.x - cur.x) * alpha;
        const ny = cur.y + (tgt.y - cur.y) * alpha;
        const ns = cur.scale + (tgt.scale - cur.scale) * alpha;
        if (Math.abs(tgt.x - nx) < 0.35 && Math.abs(tgt.y - ny) < 0.35 && Math.abs(tgt.scale - ns) < 0.0008) {
          camRef.current = tgt;
          setCam(tgt);
          animModeRef.current = "idle";
          animRafRef.current = null;
          return;
        }
        const next = { x: nx, y: ny, scale: ns };
        camRef.current = next;
        setCam(next);
        animRafRef.current = requestAnimationFrame(tick);
        return;
      }

      if (mode === "inertia") {
        const v = velRef.current;
        const dt60 = dt * 60;
        const friction = Math.pow(0.91, dt60);
        v.vx *= friction;
        v.vy *= friction;
        if (Math.hypot(v.vx, v.vy) < 0.28) {
          v.vx = 0;
          v.vy = 0;
          animModeRef.current = "idle";
          animRafRef.current = null;
          return;
        }
        const cur = camRef.current;
        const next = { x: cur.x + v.vx * dt60, y: cur.y + v.vy * dt60, scale: cur.scale };
        camRef.current = next;
        targetCamRef.current = next;
        setCam(next);
        animRafRef.current = requestAnimationFrame(tick);
        return;
      }

      animRafRef.current = null;
    };
    animRafRef.current = requestAnimationFrame(tick);
  };

  const animateCamTo = (target: { x: number; y: number; scale: number }) => {
    targetCamRef.current = target;
    animModeRef.current = "lerp";
    startCamLoop();
  };

  useEffect(() => () => {
    stopCamAnim();
    notifyPointerDragChat(null);
  }, []);

  useEffect(() => {
    stopCamAnim();
    dragCardRef.current = null;
    dragStickyRef.current = null;
    panStartRef.current = null;
    notifyPointerDragChat(null);
    setPointerGhost(null);
    setGroupFilter("__all__");
    setLocalPlaces({});
    setLocalStickyPos({});
    setStickyDrafts({});
    setSnapGuides([]);
    setDraggingCardPath(null);
    setDraggingStickyId(null);
    setPanning(false);
    setLightboxPath("");
  }, [kind, projectId]);

  useEffect(() => {
    const el = vpRef.current;
    if (!el) return;
    let rafId: number | null = null;
    let settleTimer: number | null = null;
    const commitSize = () => {
      const w = el.clientWidth || 960;
      const h = el.clientHeight || 680;
      setVpSize((prev) => (prev.w === w && prev.h === h ? prev : { w, h }));
    };
    const updateSize = () => {
      if (document.documentElement.classList.contains("is-window-resizing")) {
        if (settleTimer !== null) window.clearTimeout(settleTimer);
        settleTimer = window.setTimeout(() => { settleTimer = null; commitSize(); }, 170);
        return;
      }
      if (rafId !== null) return;
      rafId = window.requestAnimationFrame(() => { rafId = null; commitSize(); });
    };
    commitSize();
    const ro = new ResizeObserver(updateSize);
    ro.observe(el);
    return () => {
      if (rafId !== null) window.cancelAnimationFrame(rafId);
      if (settleTimer !== null) window.clearTimeout(settleTimer);
      ro.disconnect();
    };
  }, []);

  const cardH = kind === "asset" ? CARD_H_ASSET : CARD_H_DESIGN;
  const picksMap = kind === "asset" ? board.asset_picks || {} : board.picks || {};

  // Group filter options (exact Genex grouping)
  const groupOptions = useMemo(() => {
    const counts = new Map<string, number>();
    for (const it of items) counts.set(it.group, (counts.get(it.group) || 0) + 1);
    const sorted = Array.from(counts.entries()).sort((a, b) => b[1] - a[1]);
    return [
      { value: "__all__", label: `全部分组 (${items.length})` },
      ...sorted.map(([g, n]) => ({ value: g, label: `${g === "root" ? "根目录" : g} (${n})` })),
    ];
  }, [items]);

  const isFiltered =
    groupFilter !== "__all__" ||
    search.trim() !== "" ||
    (kind === "asset" ? assetCategory !== "all" : designCategory !== "all");
  isFilteredRef.current = isFiltered;

  const filteredItems = useMemo(() => {
    const q = search.trim().toLowerCase();
    return items.filter((it) => {
      if (groupFilter !== "__all__" && it.group !== groupFilter) return false;
      if (kind === "design" && designCategory !== "all") {
        if (designCategory === "concept" && !isConceptEffectItem(it)) return false;
        if (designCategory === "image" && !IMG_EXTS.has(it.ext)) return false;
        if (designCategory === "html" && it.ext !== ".html" && it.ext !== ".htm") return false;
      }
      if (kind === "asset" && assetCategory !== "all") {
        if (assetCategory === "3d" && !MODEL_EXTS.has(it.ext) && it.creation?.kind !== "model") return false;
        if (assetCategory === "vfx" && it.creation?.kind !== "vfx") return false;
        if (assetCategory === "image" && !IMG_EXTS.has(it.ext)) return false;
        if (assetCategory === "audio" && !AUDIO_EXTS.has(it.ext)) return false;
        if (assetCategory === "html" && it.ext !== ".html" && it.ext !== ".htm") return false;
      }
      if (q && !`${it.name} ${it.group} ${it.path}`.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [items, groupFilter, designCategory, assetCategory, search, kind]);

  const effectiveLimit = isFiltered ? Math.max(canvasLimit, 1200) : canvasLimit;
  const visibleItems = useMemo(() => filteredItems.slice(0, effectiveLimit), [filteredItems, effectiveLimit]);

  const assetCols = Math.max(1, Math.min(5, Math.floor((vpSize.w - 24) / ((CARD_W + GAP_X) * 0.88))));
  const autoPosMap = useMemo(() => {
    if (isFiltered) {
      return buildGroupedLayout(visibleItems, { compact: kind === "asset", cols: kind === "asset" ? assetCols : 4, cardW: CARD_W, cardH, gapX: 24, gapY: 26, startY: 44 });
    }
    const saved = board.places || {};
    let maxSavedY = -Infinity;
    const unplaced: GenexBoardItem[] = [];
    for (const it of visibleItems) {
      const sp = saved[it.path];
      if (sp) {
        if (sp.y > maxSavedY) maxSavedY = sp.y;
      } else {
        unplaced.push(it);
      }
    }
    const startY = maxSavedY > -Infinity ? maxSavedY + cardH + 76 : 44;
    return buildGroupedLayout(unplaced, { compact: kind === "asset", cols: kind === "asset" ? assetCols : 4, cardW: CARD_W, cardH, gapX: 24, gapY: 26, startY });
  }, [visibleItems, cardH, isFiltered, board.places, assetCols, kind]);

  const getPos = (it: GenexBoardItem) => {
    if (isFiltered) {
      return (dragCardRef.current?.path === it.path ? localPlaces[it.path] : undefined) || autoPosMap.get(it.path) || { x: 20, y: 44 };
    }
    return localPlaces[it.path] || (board.places || {})[it.path] || autoPosMap.get(it.path) || { x: 20, y: 44 };
  };

  const groupHeaders = useMemo(
    () => kind === "asset" ? [] : computeGroupHeaders(visibleItems, getPos),
    [visibleItems, localPlaces, board.places, autoPosMap]
  );

  // Unsent feedback counter across picks + asset_picks + stickies (including live unblurred drafts)
  const unsentCount = useMemo(() => {
    let total = 0;
    for (const v of Object.values(board.picks || {})) if (v && !v.told) total += 1;
    for (const v of Object.values(board.asset_picks || {})) if (v && !v.told) total += 1;
    for (const s of board.stickies || []) {
      if (!s) continue;
      const curText = stickyDrafts[s.id] !== undefined ? stickyDrafts[s.id] : String(s.text || "");
      const dirty = stickyDrafts[s.id] !== undefined && stickyDrafts[s.id] !== String(s.text || "");
      if ((!s.told || dirty) && curText.trim()) total += 1;
    }
    return total;
  }, [board, stickyDrafts]);

  const fitToBounds = (ptsOverride?: Array<{ x: number; y: number }>, instant = false) => {
    const pts = ptsOverride ?? visibleItems.map(getPos);
    if (!pts.length) {
      const target = { x: 20, y: 20, scale: 0.85 };
      if (instant) { stopCamAnim(); targetCamRef.current = target; setCam(target); } else animateCamTo(target);
      return;
    }
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (const p of pts) {
      if (p.x < minX) minX = p.x;
      if (p.y - 28 < minY) minY = p.y - 28;
      if (p.x + CARD_W > maxX) maxX = p.x + CARD_W;
      if (p.y + cardH > maxY) maxY = p.y + cardH;
    }
    const vw = vpRef.current?.clientWidth || 720;
    const vh = vpRef.current?.clientHeight || 520;
    const bw = Math.max(220, maxX - minX);
    const bh = Math.max(220, maxY - minY);
    const scale = Number(Math.max(0.24, Math.min(0.95, Math.min((vw - 48) / bw, (vh - 88) / bh))).toFixed(3));
    const x = Math.round((vw - bw * scale) / 2 - minX * scale);
    const y = Math.round(24 - minY * scale);
    const target = { x, y, scale };
    fittedToggleRef.current = true;
    if (instant) {
      stopCamAnim();
      targetCamRef.current = target;
      setCam(target);
    } else {
      animateCamTo(target);
    }
  };

  // Focus cleanly at readable 88% zoom on the top-left newest card (NEVER shrinking into microscopic ants)
  const focusTopReadable = (instant = false) => {
    fittedToggleRef.current = false;
    if (!visibleItems.length) {
      const target = { x: 24, y: 28, scale: 0.88 };
      if (instant) { stopCamAnim(); targetCamRef.current = target; setCam(target); } else animateCamTo(target);
      return;
    }
    const firstPos = getPos(visibleItems[0]);
    const scale = 0.88;
    const target = {
      x: Math.round(28 - firstPos.x * scale),
      y: Math.round((kind === "asset" ? 28 : 68) - firstPos.y * scale),
      scale,
    };
    if (instant) {
      stopCamAnim();
      targetCamRef.current = target;
      setCam(target);
    } else {
      animateCamTo(target);
    }
  };

  useEffect(() => {
    autoFittedRef.current = false;
  }, [projectId, groupFilter, kind, designCategory, assetCategory, search]);

  useEffect(() => {
    if (visibleItems.length > 0 && !autoFittedRef.current) {
      autoFittedRef.current = true;
      requestAnimationFrame(() => focusTopReadable(true));
    }
  }, [visibleItems.length, projectId, kind, groupFilter, designCategory, assetCategory, search]);

  // Viewport AABB culling: only mount cards/headers intersecting viewport + overscan margin
  const culledRender = useMemo(() => {
    const scale = Math.max(0.15, cam.scale);
    const pad = 420 / scale;
    const minX = -cam.x / scale - pad;
    const minY = -cam.y / scale - pad;
    const maxX = (vpSize.w - cam.x) / scale + pad;
    const maxY = (vpSize.h - cam.y) / scale + pad;

    const cards: Array<{ it: GenexBoardItem; idx: number; pos: { x: number; y: number } }> = [];
    for (let i = 0; i < visibleItems.length; i++) {
      const it = visibleItems[i];
      const pos = getPos(it);
      if (pos.x + CARD_W < minX || pos.x > maxX || pos.y + cardH < minY || pos.y > maxY) continue;
      cards.push({ it, idx: i, pos });
    }
    const headers = groupHeaders.filter((h) => h.x + 260 >= minX && h.x <= maxX && h.y + 40 >= minY && h.y <= maxY);
    return { cards, headers };
  }, [visibleItems, groupHeaders, cam.x, cam.y, cam.scale, vpSize.w, vpSize.h, localPlaces, board.places, autoPosMap, cardH]);

  // Lightbox strictly navigates image items (never passes .glb/.html/.wav to <img>)
  const lightboxImages = useMemo(() => filteredItems.filter((it) => IMG_EXTS.has(it.ext)), [filteredItems]);
  const lightboxIdx = lightboxImages.findIndex(it => it.path === lightboxPath);
  const lightboxItem = lightboxIdx >= 0 ? lightboxImages[lightboxIdx] || null : null;
  useEffect(() => {
    setLightboxLoaded(false);
    setLightboxZoomed(false);
  }, [lightboxItem?.path]);

  useEffect(() => {
    if (lightboxIdx < 0) return;
    if (lightboxCloseTimerRef.current !== null) {
      window.clearTimeout(lightboxCloseTimerRef.current);
      lightboxCloseTimerRef.current = null;
    }
    setLightboxClosing(false);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") closeLightbox();
      else if (e.key === "ArrowLeft") setLightboxPath(lightboxImages[Math.max(0, lightboxIdx - 1)].path);
      else if (e.key === "ArrowRight") setLightboxPath(lightboxImages[Math.min(lightboxImages.length - 1, lightboxIdx + 1)].path);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [lightboxIdx, lightboxImages]);

  // Native non-passive wheel listener with smooth rAF damped cursor-centered zoom
  useEffect(() => {
    const el = vpRef.current;
    if (!el) return;
    const onNativeWheel = (e: WheelEvent) => {
      e.preventDefault();
      const clampedDelta = Math.max(-140, Math.min(140, e.deltaY));
      const factor = Math.exp(-clampedDelta * (e.ctrlKey ? 0.0085 : 0.00175));
      const rect = el.getBoundingClientRect();
      const base = animModeRef.current === "lerp" ? targetCamRef.current : camRef.current;
      const nextScale = Number(Math.min(2.4, Math.max(0.22, base.scale * factor)).toFixed(4));
      if (!rect || rect.width <= 0) {
        animateCamTo({ ...base, scale: nextScale });
        return;
      }
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      const nx = mx - ((mx - base.x) / base.scale) * nextScale;
      const ny = my - ((my - base.y) / base.scale) * nextScale;
      animateCamTo({ x: nx, y: ny, scale: nextScale });
    };
    el.addEventListener("wheel", onNativeWheel, { passive: false });
    return () => el.removeEventListener("wheel", onNativeWheel);
  }, []);

  const applyCenterZoom = (factor: number) => {
    const vp = vpRef.current;
    const cx = (vp?.clientWidth || 640) / 2;
    const cy = (vp?.clientHeight || 480) / 2;
    const base = animModeRef.current === "lerp" ? targetCamRef.current : camRef.current;
    const nextScale = Number(Math.min(2.4, Math.max(0.22, base.scale * factor)).toFixed(4));
    const nx = cx - ((cx - base.x) / base.scale) * nextScale;
    const ny = cy - ((cy - base.y) / base.scale) * nextScale;
    animateCamTo({ x: nx, y: ny, scale: nextScale });
  };

  const handleTidyGroup = () => {
    const fresh = buildGroupedLayout(visibleItems, { compact: kind === "asset", cols: kind === "asset" ? assetCols : 4, cardW: CARD_W, cardH, gapX: 24, gapY: 26 });
    const batch: Record<string, { x: number; y: number }> = {};
    for (const it of visibleItems) {
      const pt = fresh.get(it.path);
      if (pt) batch[it.path] = pt;
    }
    setLocalPlaces((prev) => ({ ...prev, ...batch }));
    onPatchBoard({ places: batch });
    fitToBounds(Object.values(batch));
    onToast(`已按分组整齐排列 ${visibleItems.length} 项并保存`);
  };

  const handleTellAI = async () => {
    const drafts = stickyDraftsRef.current;
    const dirtyPatches: Array<{ sticky: { id: string; x: number; y: number; text: string } }> = [];
    const lines: string[] = [];
    for (const [p, v] of Object.entries(board.picks || {})) {
      if (v && !v.told) lines.push(`- [${v.pick === "use" ? "用这个" : "不要这个"}] 设计稿: ${p}`);
    }
    for (const [p, v] of Object.entries(board.asset_picks || {})) {
      if (v && !v.told) lines.push(`- [${v.pick === "use" ? "入选" : "弃用"}] 素材: ${p}`);
    }
    for (const s of board.stickies || []) {
      if (!s) continue;
      const curText = drafts[s.id] !== undefined ? drafts[s.id] : String(s.text || "");
      const isDirty = drafts[s.id] !== undefined && drafts[s.id] !== String(s.text || "");
      if (isDirty) {
        const pos = localStickyPos[s.id] || { x: Number(s.x || 40), y: Number(s.y || 40) };
        dirtyPatches.push({ sticky: { id: s.id, x: pos.x, y: pos.y, text: curText } });
      }
      if ((!s.told || isDirty) && curText.trim()) {
        lines.push(`- [画布便利贴] ${curText.trim()}`);
      }
    }
    if (lines.length === 0) {
      onToast("当前没有未发送的新标注或便利贴");
      return;
    }
    for (const dp of dirtyPatches) {
      await onPatchBoard(dp);
    }
    setStickyDrafts({});
    const prompt = `我在工作室画布标记了以下选型与批注，请按此继续推进：\n${lines.join("\n")}`;
    onSendBoardFeedback(prompt);
    await onPatchBoard({ markTold: true });
    onToast(`已将 ${lines.length} 条画布意见发送给 AI 并标记为「已发」`);
  };

  const handleTogglePick = (item: GenexBoardItem, target: "use" | "cut", e: React.MouseEvent) => {
    e.stopPropagation();
    const cur = picksMap[item.path]?.pick;
    onPatchBoard({ path: item.path, kind, pick: cur === target ? "clear" : target });
  };

  const handleOpenItem = (item: GenexBoardItem, _indexInFiltered: number) => {
    if (item.ext === ".html" || item.ext === ".htm") {
      setActiveHtmlItem(item);
    } else if (item.ext === ".glb" || item.ext === ".gltf") {
      onOpenModelPath(item.path);
    } else if (IMG_EXTS.has(item.ext)) {
      // Auto-decompose terrain_map / modeling / concept_art immediately upon zooming/opening!
      if (kind === "design" && item.contentClass?.autoDecompose) {
        onImportImageToSpatial(item.path, item.name);
      } else {
        setLightboxPath(item.path);
      }
    } else {
      onOpenFilePath(item.path);
    }
  };

  const computeMagneticSnap = (dragPath: string, rawX: number, rawY: number) => {
    const thresh = Math.min(16, Math.max(8, 10 / Math.max(0.5, camRef.current.scale)));
    let bestDx = thresh + 1;
    let bestDy = thresh + 1;
    let snappedX = rawX;
    let snappedY = rawY;
    let vGuide: SnapGuide | null = null;
    let hGuide: SnapGuide | null = null;

    const myR = rawX + CARD_W;
    const myB = rawY + cardH;

    for (const { it, pos } of culledRender.cards) {
      if (it.path === dragPath) continue;
      if (Math.abs(pos.x - rawX) > 1400 && Math.abs(pos.y - rawY) > 1400) continue;

      const ox = pos.x;
      const oCx = pos.x + CARD_W / 2;
      const oR = pos.x + CARD_W;
      const oy = pos.y;
      const oCy = pos.y + cardH / 2;
      const oB = pos.y + cardH;

      const xCandidates: Array<{ targetX: number; guidePos: number; label?: string }> = [
        { targetX: ox, guidePos: ox },
        { targetX: oCx - CARD_W / 2, guidePos: oCx },
        { targetX: oR - CARD_W, guidePos: oR },
        { targetX: oR + GAP_X, guidePos: oR + GAP_X, label: `${GAP_X}px` },
        { targetX: ox - CARD_W - GAP_X, guidePos: ox - GAP_X, label: `${GAP_X}px` },
      ];
      for (const c of xCandidates) {
        const d = Math.abs(c.targetX - rawX);
        if (d < bestDx) {
          bestDx = d;
          snappedX = Math.round(c.targetX);
          vGuide = {
            axis: "v",
            pos: Math.round(c.guidePos),
            from: Math.min(rawY, oy) - 22,
            to: Math.max(myB, oB) + 22,
            label: c.label,
          };
        }
      }

      const yCandidates: Array<{ targetY: number; guidePos: number; label?: string }> = [
        { targetY: oy, guidePos: oy },
        { targetY: oCy - cardH / 2, guidePos: oCy },
        { targetY: oB - cardH, guidePos: oB },
        { targetY: oB + GAP_Y, guidePos: oB + GAP_Y, label: `${GAP_Y}px` },
        { targetY: oy - cardH - GAP_Y, guidePos: oy - GAP_Y, label: `${GAP_Y}px` },
      ];
      for (const c of yCandidates) {
        const d = Math.abs(c.targetY - rawY);
        if (d < bestDy) {
          bestDy = d;
          snappedY = Math.round(c.targetY);
          hGuide = {
            axis: "h",
            pos: Math.round(c.guidePos),
            from: Math.min(rawX, ox) - 22,
            to: Math.max(myR, oR) + 22,
            label: c.label,
          };
        }
      }
    }

    const guides: SnapGuide[] = [];
    if (vGuide && bestDx <= thresh) guides.push(vGuide);
    if (hGuide && bestDy <= thresh) guides.push(hGuide);
    return { x: bestDx <= thresh ? snappedX : Math.round(rawX), y: bestDy <= thresh ? snappedY : Math.round(rawY), guides };
  };

  const onStageMouseDown = async (e: React.MouseEvent) => {
    if (e.button !== 0 && e.button !== 1 && e.button !== 2) return;
    stopCamAnim();
    if (tool === "sticky" && kind === "design" && e.button === 0) {
      const rect = vpRef.current?.getBoundingClientRect();
      if (!rect) return;
      const x = Math.round((e.clientX - rect.left - camRef.current.x) / camRef.current.scale);
      const y = Math.round((e.clientY - rect.top - camRef.current.y) / camRef.current.scale);
      const id = `sticky-${Date.now()}`;
      setTool("move");
      await onPatchBoard({ sticky: { id, x, y, text: "" } });
      onToast("已在点击处贴上便利贴");
      return;
    }
    setPanning(true);
    velRef.current = { vx: 0, vy: 0, lastX: e.clientX, lastY: e.clientY, lastT: performance.now() };
    panStartRef.current = { mx: e.clientX, my: e.clientY, cx: camRef.current.x, cy: camRef.current.y };
  };

  const onStageDoubleClick = (e: React.MouseEvent) => {
    const target = e.target as HTMLElement;
    if (target.closest(".board-card, .sticky-note, .genex-dock-left, .genex-tell-right, button, input, textarea")) return;
    if (fittedToggleRef.current) {
      focusTopReadable(false);
    } else {
      fitToBounds(undefined, false);
    }
  };

  const onStageMouseMove = (e: React.MouseEvent) => {
    const scale = camRef.current.scale;
    if (dragCardRef.current) {
      const d = dragCardRef.current;
      if (d.overChat) return;
      const rawX = d.ox + (e.clientX - d.mx) / scale;
      const rawY = d.oy + (e.clientY - d.my) / scale;
      const snapped = computeMagneticSnap(d.path, rawX, rawY);
      const pos = { x: snapped.x, y: snapped.y };
      d.lastPos = pos;
      setSnapGuides(snapped.guides);
      setLocalPlaces((prev) => ({ ...prev, [d.path]: pos }));
      return;
    }
    if (dragStickyRef.current) {
      const d = dragStickyRef.current;
      const pos = { x: Math.round(d.ox + (e.clientX - d.mx) / scale), y: Math.round(d.oy + (e.clientY - d.my) / scale) };
      d.lastPos = pos;
      setLocalStickyPos((prev) => ({ ...prev, [d.id]: pos }));
      return;
    }
    if (panStartRef.current) {
      const s = panStartRef.current;
      const now = performance.now();
      const v = velRef.current;
      const dtMs = Math.max(4, now - v.lastT);
      const instVx = ((e.clientX - v.lastX) / dtMs) * 16.67;
      const instVy = ((e.clientY - v.lastY) / dtMs) * 16.67;
      v.vx = v.vx * 0.55 + instVx * 0.45;
      v.vy = v.vy * 0.55 + instVy * 0.45;
      v.lastX = e.clientX;
      v.lastY = e.clientY;
      v.lastT = now;
      const next = { x: s.cx + (e.clientX - s.mx), y: s.cy + (e.clientY - s.my), scale: camRef.current.scale };
      camRef.current = next;
      targetCamRef.current = next;
      setCam(next);
    }
  };

  const onStageMouseUp = () => {
    if (dragCardRef.current) {
      // Handled globally by window mouseup listener so cross-pane drag to ChatPane completes cleanly
      return;
    }
    if (dragStickyRef.current) {
      const d = dragStickyRef.current;
      dragStickyRef.current = null;
      setDraggingStickyId(null);
      const st = (board.stickies || []).find((s) => s.id === d.id);
      if (st && d.lastPos) onPatchBoard({ sticky: { ...st, x: d.lastPos.x, y: d.lastPos.y } });
    }
    if (panStartRef.current) {
      panStartRef.current = null;
      setPanning(false);
      const v = velRef.current;
      const staleMs = performance.now() - v.lastT;
      if (staleMs < 90 && Math.hypot(v.vx, v.vy) > 1.8) {
        v.vx = Math.max(-42, Math.min(42, v.vx));
        v.vy = Math.max(-42, Math.min(42, v.vy));
        animModeRef.current = "inertia";
        startCamLoop();
      }
    } else {
      setPanning(false);
    }
  };

  const onStageMouseUpRef = useRef<() => void>(() => {});
  onStageMouseUpRef.current = onStageMouseUp;
  useEffect(() => {
    const onGlobalRelease = () => {
      if (panStartRef.current || dragStickyRef.current) {
        onStageMouseUpRef.current();
      }
    };
    window.addEventListener("mouseup", onGlobalRelease);
    window.addEventListener("blur", onGlobalRelease);
    return () => {
      window.removeEventListener("mouseup", onGlobalRelease);
      window.removeEventListener("blur", onGlobalRelease);
    };
  }, []);

  const renderCardMedia = (item: GenexBoardItem, allowLiveHtml: boolean) => {
    const is3d = MODEL_EXTS.has(item.ext);
    const imgSrc = IMG_EXTS.has(item.ext)
      ? api.thumbUrl(item.path, projectId, 460) + "&v=" + (item.revision || item.mtime || "")
      : item.previewImage
        ? api.thumbUrl(item.previewImage, projectId, 460) + "&v=" + (item.coverRevision || item.mtime || "")
        : null;

    if (imgSrc) {
      return (
        <>
          <FadeThumb src={imgSrc} alt={item.name} />
          {kind === "design" && item.contentClass && (
            <span className={`class-badge ${item.contentClass.autoDecompose ? "auto" : ""}`}>
              {item.contentClass.label}
            </span>
          )}
          {is3d && <span className="badge-3d">3D</span>}
        </>
      );
    }
    if (item.ext === ".html" || item.ext === ".htm") {
      if (allowLiveHtml) {
        return (
          <div className="html-mini-stage">
            <iframe src={api.siteFileUrl(item.path, projectId)} title={item.name} loading="lazy" />
            <span className="badge-3d" style={{ color: "#93c5fd", borderColor: "rgba(85,132,255,0.45)" }}>HTML</span>
          </div>
        );
      }
      return (
        <div style={{ textAlign: "center", color: "var(--ink-2)", display: "flex", flexDirection: "column", alignItems: "center", gap: 6 }}>
          <Globe size={26} color="var(--accent)" />
          <span style={{ fontSize: 11.5, fontWeight: 600 }}>交互设计画布</span>
          <span style={{ fontSize: 10.5, color: "var(--ink-3)" }}>点击实时预览</span>
        </div>
      );
    }
    if (is3d) {
      return (
        <>
          <div style={{ textAlign: "center", color: "var(--ink-2)", display: "flex", flexDirection: "column", alignItems: "center", gap: 6 }}>
            <Box size={26} color="var(--cyan)" />
            <span style={{ fontSize: 11.5, fontWeight: 600 }}>3D 模型</span>
            <span style={{ fontSize: 10.5, color: "var(--ink-3)" }}>点击进入 3D 拆件</span>
          </div>
          <span className="badge-3d">3D</span>
        </>
      );
    }
    if (AUDIO_EXTS.has(item.ext)) {
      return (
        <div style={{ textAlign: "center", color: "var(--ink-2)", display: "flex", flexDirection: "column", alignItems: "center", gap: 6 }}>
          <audio controls preload="none" aria-label={item.name} style={{ width: 226 }}
            onClick={e => e.stopPropagation()} onMouseDown={e => e.stopPropagation()}
            src={api.rawFileUrl(item.path, projectId) + "&v=" + item.revision} />
          <span style={{ fontSize: 11 }}>{item.ext.toUpperCase()} 音频</span>
        </div>
      );
    }
    return (
      <div style={{ textAlign: "center", color: "var(--ink-2)", display: "flex", flexDirection: "column", alignItems: "center", gap: 6 }}>
        <FileText size={24} color="var(--ink-3)" />
        <span style={{ fontSize: 11 }}>{item.ext || "文档"}</span>
      </div>
    );
  };

  const renderCard = (item: GenexBoardItem, indexInFiltered: number, pos?: { x: number; y: number }) => {
    if (item.creation && (item.ext === ".draft" || item.ext === ".effect")) {
      return <CreationCard projectId={projectId} key={item.path + ":" + item.creation.version} entry={item.creation} pos={pos} onOpenDraft={onOpenDraft} />;
    }
    const entry = picksMap[item.path];
    const pk = entry?.pick || "";
    const is3d = MODEL_EXTS.has(item.ext);
    const cleanName = item.name.replace(/^(00-)+/, "");

    const isDragging = draggingCardPath === item.path;

    return (
      <div
        key={item.path}
        className={`board-card ${pk === "use" ? "pick-use" : pk === "cut" ? "pick-cut" : ""} ${isDragging ? "is-dragging" : ""}`}
        style={pos ? { position: "absolute", left: pos.x, top: pos.y, width: CARD_W } : undefined}
        onMouseDown={(e) => e.stopPropagation()}
      >
        <div
          className="board-card-drag"
          style={pos ? undefined : { cursor: "default" }}
          onMouseDown={(e) => {
            if (!pos || e.button !== 0 || (e.target as HTMLElement).closest("button")) return;
            e.stopPropagation();
            stopCamAnim();
            setDraggingCardPath(item.path);
            dragCardRef.current = {
              path: item.path,
              item: buildDragItem(item),
              mx: e.clientX,
              my: e.clientY,
              ox: pos.x,
              oy: pos.y,
              lastPos: pos,
              overChat: false,
            };
          }}
          title={`${item.path} · 拖动排版，拖到左侧对话框可直接引用`}
        >
          <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", fontWeight: 550, color: "var(--ink)", flex: 1 }}>
            {cleanName}
          </span>
          <button
            type="button"
            className="pick-mini"
            style={{ height: 19, padding: "0 5px", fontSize: 10 }}
            onClick={(e) => {
              e.stopPropagation();
              handleOpenItem(item, indexInFiltered);
            }}
          >
            {is3d ? "3D预览" : AUDIO_EXTS.has(item.ext) ? "查看文件" : "放大"}
          </button>
        </div>

        <div
          className="board-card-media"
          draggable
          onDragStart={(e) => {
            e.stopPropagation();
            startNativeCanvasDrag(e, buildDragItem(item));
          }}
          onDragEnd={() => setActiveDragItem(null)}
          onClick={() => handleOpenItem(item, indexInFiltered)}
          title="点击放大查看 · 直接拖入左侧对话框即可引用"
        >
          {renderCardMedia(item, false)}
        </div>

        {kind === "asset" && (
          <div style={{ padding: "3px 8px 0", fontSize: 10.5, color: "var(--ink-3)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", background: "var(--bg-surface)" }}>
            {item.group === "root" ? "项目素材" : item.group} · {item.bytes < 1024 ? item.bytes + " B" : (item.bytes / 1024).toFixed(0) + " KB"}
          </div>
        )}

        <div className="board-card-foot">
          <div style={{ display: "flex", alignItems: "center", gap: 4, flexWrap: "wrap" }}>
            <button
              type="button"
              className={`pick-mini use ${pk === "use" ? "active" : ""}`}
              onClick={(e) => handleTogglePick(item, "use", e)}
            >
              <ThumbsUp size={10} /> 用这个
            </button>
            <button
              type="button"
              className={`pick-mini cut ${pk === "cut" ? "active" : ""}`}
              onClick={(e) => handleTogglePick(item, "cut", e)}
            >
              <ThumbsDown size={10} /> 不要
            </button>
            {pk && (
              <span className={`told-dot ${entry?.told ? "sent" : ""}`}>{entry?.told ? "已发" : "未发"}</span>
            )}
          </div>
          {item.creation && onOpenDraft && <button type="button" className="pick-mini"
            onClick={() => onOpenDraft(item.creation!)}>编辑模型</button>}
          <button
            type="button"
            className="pick-mini"
            title="引用到左侧对话"
            onClick={(e) => {
              e.stopPropagation();
              onMentionFile(item.path);
              onToast(`已引用 @${item.name} 到对话`);
            }}
          >
            <AtSign size={10} />
          </button>
        </div>
      </div>
    );
  };

  if (activeHtmlItem) {
    return (
      <div className="board-root">
        <div className="board-toolbar">
          <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
            <button className="btn btn-sm" onClick={() => setActiveHtmlItem(null)}>
              ← 返回{kind === "design" ? "设计画布" : "素材画布"}
            </button>
            <span className="mono" style={{ fontSize: 11.5, color: "var(--ink)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              {activeHtmlItem.path}
            </span>
          </div>
          <button
            className="btn btn-primary btn-sm"
            onClick={() => {
              onMentionFile(activeHtmlItem.path);
              onToast(`已引用看板 @${activeHtmlItem.name} 到对话`);
            }}
          >
            <AtSign size={12} /> 引用此看板到对话
          </button>
        </div>
        <iframe
          src={api.siteFileUrl(activeHtmlItem.path, projectId)}
          title={activeHtmlItem.name}
          style={{ flex: 1, width: "100%", border: "none", background: "#0c0d10" }}
        />
      </div>
    );
  }

  return (
    <div className="board-root">
      {/* Single-Row Clean Filter & View Bar */}
      <div className="board-toolbar">
        <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 6, minWidth: 0 }}>
          {onSwitchKind && (
            <div className="seg-pill">
              <button
                type="button"
                className={kind === "design" ? "active" : ""}
                onClick={() => onSwitchKind("design")}
              >
                设计
              </button>
              <button
                type="button"
                className={kind === "asset" ? "active" : ""}
                onClick={() => onSwitchKind("asset")}
              >
                素材
              </button>
              {studioEnabled && <button
                type="button"
                onClick={() => onSwitchKind("tuner")}
                title="直接在画布内查看实机、3D 建模与动效，并实时微调玩法数值、光影、模型与 UI（快捷键 Ctrl+Shift+T）"
              >
                <SlidersHorizontal size={11} style={{ marginRight: 3 }} /> 实时调参
              </button>}
            </div>
          )}

          <PopoverMenu
            value={groupFilter}
            options={groupOptions}
            onChange={(v) => {
              setGroupFilter(v);
              setCanvasLimit(DEFAULT_CANVAS_LIMIT);
            }}
            bordered
          />

          {kind === "design" && (
            <div className="seg-pill">
              <button className={designCategory === "all" ? "active" : ""} onClick={() => setDesignCategory("all")}>
                全部
              </button>
              <button
                className={designCategory === "concept" ? "active" : ""}
                onClick={() => setDesignCategory("concept")}
                title="只看 Web / AI 生成的效果图与概念设计图"
              >
                效果图/概念
              </button>
              <button className={designCategory === "image" ? "active" : ""} onClick={() => setDesignCategory("image")}>
                图片
              </button>
              <button className={designCategory === "html" ? "active" : ""} onClick={() => setDesignCategory("html")}>
                看板
              </button>
            </div>
          )}

          {kind === "asset" && (
            <div className="seg-pill">
              <button className={assetCategory === "all" ? "active" : ""} onClick={() => setAssetCategory("all")}>全部</button>
              <button className={assetCategory === "3d" ? "active" : ""} onClick={() => setAssetCategory("3d")}>3D</button>
              <button className={assetCategory === "image" ? "active" : ""} onClick={() => setAssetCategory("image")}>图片</button>
              {creations?.some(c => c.kind === "vfx") && <button className={assetCategory === "vfx" ? "active" : ""} onClick={() => setAssetCategory("vfx")}>特效</button>}
              <button className={assetCategory === "audio" ? "active" : ""} onClick={() => setAssetCategory("audio")}>音频</button>
            </div>
          )}
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0, flexShrink: 1 }}>
          <input
            className="input"
            style={{ width: 150, minWidth: 88, maxWidth: "100%", height: 26, fontSize: 11.5 }}
            placeholder="搜索名称…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          <button className="btn btn-ghost btn-icon sm" onClick={onRefresh} title="刷新最新文件">
            <RefreshCw size={12} />
          </button>
        </div>
      </div>

      <div
        ref={vpRef}
        className={`canvas2d-stage ${panning ? "panning" : ""} ${tool === "sticky" ? "sticky-cursor" : ""}`}
        onMouseDown={onStageMouseDown}
        onMouseMove={onStageMouseMove}
        onMouseUp={onStageMouseUp}
        onMouseLeave={onStageMouseUp}
        onDoubleClick={onStageDoubleClick}
        onContextMenu={(e) => e.preventDefault()}
      >
        <div className="canvas2d-world" style={{ transform: `translate3d(${cam.x.toFixed(1)}px, ${cam.y.toFixed(1)}px, 0) scale(${cam.scale})` }}>
          {/* Viewport-culled Group Headers */}
          {culledRender.headers.map((h) => (
            <div key={`${h.group}_${h.x}_${h.y}`} className="canvas-group-head" style={{ left: h.x, top: h.y }}>
              <span>{h.group}</span>
              <small>{h.count} 项</small>
            </div>
          ))}

          {culledRender.cards.map(({ it, idx, pos }) => renderCard(it, idx, pos))}

          {/* Magnetic Alignment Snap Guidelines */}
          {snapGuides.map((g, gi) =>
            g.axis === "v" ? (
              <React.Fragment key={`sv_${gi}_${g.pos}`}>
                <div
                  className="canvas-snap-line v"
                  style={{ left: g.pos, top: g.from, height: Math.max(40, g.to - g.from) }}
                />
                {g.label && (
                  <div className="canvas-snap-badge" style={{ left: g.pos + 5, top: (g.from + g.to) / 2 }}>
                    {g.label}
                  </div>
                )}
              </React.Fragment>
            ) : (
              <React.Fragment key={`sh_${gi}_${g.pos}`}>
                <div
                  className="canvas-snap-line h"
                  style={{ top: g.pos, left: g.from, width: Math.max(40, g.to - g.from) }}
                />
                {g.label && (
                  <div className="canvas-snap-badge" style={{ top: g.pos + 5, left: (g.from + g.to) / 2 }}>
                    {g.label}
                  </div>
                )}
              </React.Fragment>
            )
          )}

          {/* Genex Draggable Sticky Notes */}
          {kind === "design" &&
            (board.stickies || []).map((st: GenexSticky) => {
              const pos = localStickyPos[st.id] || { x: Number(st.x || 40), y: Number(st.y || 40) };
              return (
                <div
                  key={st.id}
                  className={`sticky-note ${draggingStickyId === st.id ? "is-dragging" : ""}`}
                  style={{ left: pos.x, top: pos.y }}
                  onMouseDown={(e) => e.stopPropagation()}
                >
                  <div
                    className="sticky-note-head"
                    onMouseDown={(e) => {
                      if ((e.target as HTMLElement).closest("button")) return;
                      e.stopPropagation();
                      stopCamAnim();
                      setDraggingStickyId(st.id);
                      dragStickyRef.current = { id: st.id, mx: e.clientX, my: e.clientY, ox: pos.x, oy: pos.y, lastPos: pos };
                    }}
                  >
                    <span>{st.told ? "便利贴 · 已发" : "便利贴 · 未发"}</span>
                    <button
                      className="btn btn-ghost btn-icon sm"
                      style={{ width: 18, height: 18, color: "#fde68a" }}
                      onClick={() => onPatchBoard({ deleteStickyId: st.id })}
                      title="删除便利贴"
                    >
                      <Trash2 size={10} />
                    </button>
                  </div>
                  <textarea
                    value={stickyDrafts[st.id] !== undefined ? stickyDrafts[st.id] : st.text}
                    placeholder="输入给 AI 的修改意见…"
                    onChange={(e) => {
                      const val = e.target.value;
                      setStickyDrafts((prev) => ({ ...prev, [st.id]: val }));
                    }}
                    onBlur={(e) => {
                      const val = e.target.value;
                      if (val !== st.text) {
                        onPatchBoard({ sticky: { ...st, x: pos.x, y: pos.y, text: val } });
                      }
                    }}
                  />
                </div>
              );
            })}
        </div>

        {visibleItems.length === 0 && (
          <div className="empty-state" style={{ position: "absolute", inset: 0, pointerEvents: "none" }}>
            <div>{kind === "asset" && !items.length ? "生成的模型、特效、图片和音频会出现在这里" : "没有符合条件的内容"}</div>
          </div>
        )}

        <div className="genex-bottom-hud-row">
        {/* Bottom-Left Draggable Infinite Canvas Tool Dock */}
        <div
          ref={dockDrag.panelRef}
          className={`genex-dock-left ${dockDrag.dragging ? "is-panel-dragging" : ""}`}
          style={{ transform: `translate3d(${dockDrag.offset.x}px, ${dockDrag.offset.y}px, 0)` }}
          onMouseDown={(e) => e.stopPropagation()}
        >
          <span className="toolbar-drag-grip" {...dockDrag.gripProps}>
            <GripVertical size={12} />
          </span>
          {kind === "design" && (
            <>
              <button className={`hud-btn ${tool === "move" ? "active" : ""}`} onClick={() => setTool("move")}>
                <Hand size={12} /> 移动
              </button>
              <button
                className={`hud-btn ${tool === "sticky" ? "active" : ""}`}
                onClick={() => {
                  const next = tool === "sticky" ? "move" : "sticky";
                  setTool(next);
                  if (next === "sticky") onToast("点击画布任意空白处贴上便利贴");
                }}
              >
                <StickyNote size={12} color="#fde047" /> 便利贴
              </button>
              <div className="divider-v" />
            </>
          )}
          <button className="hud-btn" onClick={() => applyCenterZoom(0.85)} title="缩小">
            <Minus size={12} />
          </button>
          <span className="mono" style={{ fontSize: 11, color: "var(--ink-2)", minWidth: 38, textAlign: "center" }}>
            {Math.round(cam.scale * 100)}%
          </span>
          <button className="hud-btn" onClick={() => applyCenterZoom(1.15)} title="放大">
            <Plus size={12} />
          </button>
          <div className="divider-v" />
          <button className="hud-btn" onClick={handleTidyGroup} title="按分组整齐排列当前画布卡片">
            <Sparkles size={11} /> 整理
          </button>
          <button className="hud-btn" onClick={() => focusTopReadable(false)} title="清晰比例定位到最新一组（也可双击空白切换）">
            聚焦最新
          </button>
          <button className="hud-btn" onClick={() => fitToBounds(undefined, false)} title="全景总览全部卡片（也可双击空白切换）">
            <Maximize size={11} /> 全景
          </button>
          {filteredItems.length > visibleItems.length && (
            <>
              <button className="hud-btn active" onClick={() => setCanvasLimit((n) => n + 240)}>
                +240 ({visibleItems.length}/{filteredItems.length})
              </button>
              <button className="hud-btn" onClick={() => setCanvasLimit(filteredItems.length)} title="一次性展开画布上全部卡片">
                显示全部
              </button>
            </>
          )}
        </div>

        {/* Bottom-Right Draggable Unsent Feedback Sync Pill */}
        <div
          ref={tellDrag.panelRef}
          className={`genex-tell-right ${tellDrag.dragging ? "is-panel-dragging" : ""}`}
          style={{ transform: `translate3d(${tellDrag.offset.x}px, ${tellDrag.offset.y}px, 0)` }}
          onMouseDown={(e) => e.stopPropagation()}
        >
          <span className="toolbar-drag-grip" {...tellDrag.gripProps}>
            <GripVertical size={12} />
          </span>
          <span>{unsentCount > 0 ? `${unsentCount} 项未发送` : "标注或贴便利贴后同步"}</span>
          <button className="btn btn-primary btn-sm" onClick={handleTellAI}>
            <Send size={11} /> 告诉 AI
          </button>
        </div>
        </div>

        {pointerGhost && (
          <div className="canvas-drag-ghost" style={{ left: pointerGhost.x + 14, top: pointerGhost.y + 12 }}>
            <span>松开加入对话 · {pointerGhost.name}</span>
          </div>
        )}
      </div>

      {/* Genex Lightbox with ← / → Prev/Next Navigation (portaled to body so fixed overlay escapes sliding transform) */}
      {lightboxItem && createPortal(
        <div className={`modal-backdrop ${lightboxClosing ? "closing" : ""}`} onClick={closeLightbox}>
          <div className="lightbox-card" onClick={(e) => e.stopPropagation()}>
            <div className="settings-head">
              <span className="mono" style={{ fontSize: 12, color: "var(--ink)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {lightboxItem.path} ({lightboxIdx + 1}/{lightboxImages.length})
              </span>
              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <button
                  className={`btn btn-sm ${picksMap[lightboxItem.path]?.pick === "use" ? "btn-primary" : ""}`}
                  onClick={(e) => handleTogglePick(lightboxItem, "use", e)}
                >
                  <ThumbsUp size={12} /> 用这个
                </button>
                <button
                  className={`btn btn-sm ${picksMap[lightboxItem.path]?.pick === "cut" ? "btn-danger-ghost" : ""}`}
                  onClick={(e) => handleTogglePick(lightboxItem, "cut", e)}
                >
                  <ThumbsDown size={12} /> 不要
                </button>
                <button
                  className="btn btn-primary btn-sm"
                  onClick={() => {
                    onImportImageToSpatial(lightboxItem.path, lightboxItem.name);
                    closeLightbox();
                  }}
                >
                  <Sparkles size={12} /> 拆解可选区域
                </button>
                {onSetReferenceImage && (
                  <button
                    className="btn btn-sm"
                    onClick={() => {
                      onSetReferenceImage(lightboxItem.path, lightboxItem.name);
                      closeLightbox();
                    }}
                  >
                    🎯 设为目标效果图
                  </button>
                )}
                {onSendToGeminiWeb && (
                  <button
                    className="btn btn-primary btn-sm"
                    onClick={() => {
                      const target = lightboxItem;
                      closeLightbox();
                      onSendToGeminiWeb({
                        imagePath: target.path,
                        note: `请查看画布图片「${target.name}」`,
                        copyMode: "image",
                        autoPaste: true,
                      });
                    }}
                    title="把这张图片直接贴进左侧 Gemini 对话框"
                  >
                    <Sparkles size={12} /> 发给 Gemini
                  </button>
                )}
                <button
                  className="btn btn-sm"
                  onClick={() => {
                    onMentionFile(lightboxItem.path);
                    onToast(`已引用 @${lightboxItem.name} 到对话`);
                  }}
                >
                  <AtSign size={12} /> 引用
                </button>
                <button className="btn btn-ghost btn-icon sm" onClick={closeLightbox}>
                  <X size={15} />
                </button>
              </div>
            </div>

            {lightboxIdx > 0 && (
              <button className="lightbox-nav prev" onClick={() => setLightboxPath(lightboxImages[Math.max(0, lightboxIdx - 1)].path)} title="上一张 (←)">
                <ChevronLeft size={20} />
              </button>
            )}
            {lightboxIdx < lightboxImages.length - 1 && (
              <button className="lightbox-nav next" onClick={() => setLightboxPath(lightboxImages[Math.min(lightboxImages.length - 1, lightboxIdx + 1)].path)} title="下一张 (→)">
                <ChevronRight size={20} />
              </button>
            )}

            <div style={{ flex: 1, position: "relative", background: "#090a0d", display: "flex", alignItems: "center", justifyContent: "center", padding: 18, overflow: "auto" }}>
              {!lightboxLoaded && (
                <div className="shimmer-box" style={{ position: "absolute", width: "62%", height: "62%", borderRadius: 10 }} />
              )}
              <img
                key={lightboxItem.path}
                src={api.rawFileUrl(lightboxItem.path, projectId) + "&v=" + (lightboxItem.revision || lightboxItem.mtime || "")}
                alt={lightboxItem.name}
                decoding="async" className={`lightbox-img ${lightboxZoomed ? "zoomed" : ""}`}
                onLoad={() => setLightboxLoaded(true)}
                onError={() => setLightboxLoaded(true)}
                onClick={() => setLightboxZoomed((z) => !z)}
                title={lightboxZoomed ? "点击还原尺寸" : "点击放大 1.75× 查看细节"}
                style={{
                  maxWidth: "100%",
                  maxHeight: "100%",
                  objectFit: "contain",
                  borderRadius: 6,
                  opacity: lightboxLoaded ? 1 : 0,
                }}
              />
            </div>
          </div>
        </div>,
        document.body
      )}
    </div>
  );
};
