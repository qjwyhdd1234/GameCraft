import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Camera,
  Crosshair,
  Crop,
  Maximize2,
  Minimize2,
  Radio,
  RefreshCw,
  RotateCcw,
  RotateCw,
  Search,
  Sparkles,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { api, withWsAuthToken } from "../api";
import type { Snapshot, ViewportCandidateHighlight, ViewportFrameMeta } from "../types";

interface TrackingBox {
  label: string;
  fullName: string;
  size?: number[];
  u1: number;
  v1: number;
  u2: number;
  v2: number;
  primary?: boolean;
  regionLabel?: string;
}

interface FocusCandidate {
  index: number;
  name: string;
  fullName: string;
  instanceId?: string;
  box2d?: [number, number, number, number];
}

interface StreamStatus {
  running: boolean;
  backend: string;
  studioFound: boolean;
  studioMinimized: boolean;
  windowTitle: string;
  targetFps: number;
  measuredFps: number;
  captureMs: number;
  throttled: boolean;
  frameWidth: number;
  frameHeight: number;
  cropMode: "auto" | "full" | "custom";
  cropRect: { x: number; y: number; w: number; h: number };
  turntableActive: boolean;
  activeFocus?: {
    name?: string;
    fullName?: string;
    region?: string;
    regionLabel?: string;
    candidates?: FocusCandidate[];
  } | null;
  trackingBoxes?: TrackingBox[];
  selectionContours?: Array<{
    id: string;
    index: number;
    label: string;
    fullName?: string;
    color?: string;
    polygons: number[][][];
    box?: number[];
    locked?: boolean;
    method?: string;
  }>;
  hudBanner?: string;
  bookmarks?: Array<{ slot: number; label: string; pos: number[]; focus: number[]; fov?: number; savedAt?: number }>;
  qualityPreset?: "smooth" | "balanced" | "hd";
  adaptiveHd?: boolean;
  isHdRefined?: boolean;
}

interface Props {
  projectId: string;
  zenMode: boolean;
  onEntityPicked?: (path: string) => void;
  onToggleZenMode: () => void;
  onSnapshotFrozen: (snap: Snapshot) => void;
  onSendPrompt: (prompt: string) => void;
  onToast: (msg: string) => void;
}

export const LiveStudioViewport: React.FC<Props> = ({
  projectId,
  zenMode,
  onToggleZenMode,
  onEntityPicked,
  onSnapshotFrozen,
  onSendPrompt,
  onToast,
}) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const onPickRef = useRef(onEntityPicked);
  onPickRef.current = onEntityPicked;
  const onToastRef = useRef(onToast);
  onToastRef.current = onToast;

  const [connected, setConnected] = useState(false);
  const [hasFrame, setHasFrame] = useState(false);
  const [status, setStatus] = useState<StreamStatus | null>(null);
  const [locateInput, setLocateInput] = useState("");
  const [locating, setLocating] = useState(false);
  const [freezing, setFreezing] = useState(false);
  const [showCropGuide, setShowCropGuide] = useState(false);
  const pendingFrameMetaRef = useRef<ViewportFrameMeta | null>(null);
  const displayedFrameMetaRef = useRef<ViewportFrameMeta | null>(null);
  const renderedFrameSeqRef = useRef(0);
  const [displayedFrameMeta, setDisplayedFrameMeta] = useState<ViewportFrameMeta | null>(null);
  const [localHighlight, setLocalHighlight] = useState<ViewportCandidateHighlight | null>(null);
  const localHighlightRef = useRef<ViewportCandidateHighlight | null>(null);
  const hasFrameRef = useRef(false);
  const pickRequestSeqRef = useRef(0);
  const selectionEpochRef = useRef(0);
  const pendingPickSeqRef = useRef<number | null>(null);
  const pendingPickMetaRef = useRef<{
    requestSeq: number;
    epoch: number;
    generation: number;
    frameId: number;
    renderedFrameSeq?: number;
    frameHash?: string;
  } | null>(null);
  const inFlightPickRef = useRef(false);

  const updateLocalHighlight = useCallback(
    (
      next:
        | ViewportCandidateHighlight
        | null
        | ((prev: ViewportCandidateHighlight | null) => ViewportCandidateHighlight | null),
    ) => {
      if (typeof next === "function") {
        setLocalHighlight((prev) => {
          const resolved = next(prev);
          localHighlightRef.current = resolved;
          return resolved;
        });
      } else {
        localHighlightRef.current = next;
        setLocalHighlight(next);
      }
    },
    [],
  );
  const wheelAccRef = useRef<{ delta: number; timer: number | null }>({ delta: 0, timer: null });
  const stageHoverRef = useRef(false);
  const keysHeldRef = useRef<Set<string>>(new Set());

  // Pointer drag state for native 3D camera orbit/pan & left-click raycast pick
  const dragRef = useRef<{
    mode: "none" | "orbit" | "pan" | "click";
    startX: number;
    startY: number;
    lastX: number;
    lastY: number;
    accDx: number;
    accDy: number;
    lastSend: number;
    moved: boolean;
  }>({
    mode: "none",
    startX: 0,
    startY: 0,
    lastX: 0,
    lastY: 0,
    accDx: 0,
    accDy: 0,
    lastSend: 0,
    moved: false,
  });

  const sendWs = useCallback((payload: Record<string, any>) => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      try {
        ws.send(JSON.stringify(payload));
        return true;
      } catch {
        return false;
      }
    }
    return false;
  }, []);

  const requestBookmark = useCallback((slot: number, action: "save" | "goto") => {
    if (!sendWs({ type: "bookmark", action, slot })) {
      onToastRef.current(action === "save" ? "视口未连接，无法保存机位" : "视口未连接，无法切换机位");
    } else if (action === "save") {
      onToastRef.current(`已发送保存视角到 ${slot} 号机位的请求`);
    }
  }, [sendWs]);

  // Connect to /ws/viewport-stream binary JPEG feed
  useEffect(() => {
    let closed = false;
    let timer: number | null = null;
    let backoff = 800;
    let decoding = false;

    const connect = () => {
      if (closed) return;
      if (timer !== null) { window.clearTimeout(timer); timer = null; }
      if (wsRef.current) {
        const prev = wsRef.current; wsRef.current = null;
        try { prev.onopen = null; prev.onmessage = null; prev.onclose = null; prev.onerror = null; prev.close(); } catch {}
      }
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      const ws = new WebSocket(withWsAuthToken(`${proto}//${window.location.host}/ws/viewport-stream`));
      ws.binaryType = "blob";
      wsRef.current = ws;

      ws.onopen = () => {
        if (closed || wsRef.current !== ws) { try { ws.close(); } catch {} return; }
        backoff = 800;
        setConnected(true);
      };

      ws.onmessage = (ev) => {
        if (closed || wsRef.current !== ws) return;
        if (typeof ev.data === "string") {
          try {
            const msg = JSON.parse(ev.data);
            if (msg.type === "frame_meta" && typeof msg.frameId === "number") {
              pendingFrameMetaRef.current = {
                frameId: msg.frameId,
                generation: typeof msg.generation === "number" ? msg.generation : 1,
                sourceSequence: typeof msg.sourceSequence === "number" ? msg.sourceSequence : msg.frameId,
                frameHash: typeof msg.frameHash === "string" && msg.frameHash.trim() ? msg.frameHash.trim() : undefined,
                imageSizePx: Array.isArray(msg.imageSizePx) && msg.imageSizePx.length === 2 ? [Number(msg.imageSizePx[0]), Number(msg.imageSizePx[1])] : undefined,
                capturedAt: typeof msg.capturedAt === "number" ? msg.capturedAt : undefined,
                cameraCapturedAt: typeof msg.cameraCapturedAt === "number" ? msg.cameraCapturedAt : null,
                cameraAgeMs: typeof msg.cameraAgeMs === "number" ? msg.cameraAgeMs : null,
                alignment: typeof msg.alignment === "string" ? msg.alignment : undefined,
              };
            } else if (msg.type === "status") {
              setStatus(msg as StreamStatus);
              if (["macos_capture_unavailable", "waiting_studio", "studio_minimized"].includes(msg.backend) || msg.running === false) {
                hasFrameRef.current = false;
                setHasFrame(false);
                displayedFrameMetaRef.current = null;
                setDisplayedFrameMeta(null);
                selectionEpochRef.current += 1;
                const hadInFlight = inFlightPickRef.current;
                inFlightPickRef.current = false;
                pendingPickSeqRef.current = null;
                pendingPickMetaRef.current = null;
                const hadHighlight = localHighlightRef.current !== null;
                updateLocalHighlight(null);
                if (hadHighlight || hadInFlight) {
                  sendWs({ type: "set_highlight", highlight: null });
                }
              }
            } else if (msg.type === "pick_ack") {
              if (typeof msg.requestSeq === "number" && msg.requestSeq !== pendingPickSeqRef.current) {
                return;
              }
              const curMeta = displayedFrameMetaRef.current;
              const pending = pendingPickMetaRef.current;
              if (!inFlightPickRef.current || pendingPickSeqRef.current === null || !hasFrameRef.current || curMeta === null) {
                return;
              }
              const crossGeneration =
                (typeof msg.generation === "number" && curMeta.generation !== msg.generation) ||
                (pending !== null && curMeta.generation !== pending.generation) ||
                (pending !== null && typeof msg.generation === "number" && msg.generation !== pending.generation);
              if (crossGeneration) {
                selectionEpochRef.current += 1;
                inFlightPickRef.current = false;
                pendingPickSeqRef.current = null;
                pendingPickMetaRef.current = null;
                const hadHighlight = localHighlightRef.current !== null;
                updateLocalHighlight(null);
                if (hadHighlight) {
                  sendWs({ type: "set_highlight", highlight: null });
                }
                return;
              }
              if (pending !== null && pending.epoch !== selectionEpochRef.current) {
                return;
              }
              if (Boolean(msg.stale) || msg.errorCode === "STALE_PICK") {
                inFlightPickRef.current = false;
                pendingPickSeqRef.current = null;
                pendingPickMetaRef.current = null;
                return;
              }
              inFlightPickRef.current = false;
              pendingPickSeqRef.current = null;
              pendingPickMetaRef.current = null;
              if (msg.ok && msg.pick?.fullName) {
                onPickRef.current?.(msg.pick.fullName);
                const parseBox = (raw: any): [number, number, number, number] | undefined =>
                  raw && typeof raw.u1 === "number" && typeof raw.v1 === "number" && typeof raw.u2 === "number" && typeof raw.v2 === "number"
                    ? [raw.u1, raw.v1, raw.u2, raw.v2]
                    : Array.isArray(raw) && raw.length === 4
                      ? (raw as [number, number, number, number])
                      : undefined;
                const box2d = parseBox(msg.pick.outerBox) || parseBox(msg.pick.box) || parseBox(msg.pick.box2d);
                const partBox2d = parseBox(msg.pick.partBox) || box2d;
                const nearestBox2d = parseBox(msg.pick.nearestBox) || box2d;
                const outerBox2d = parseBox(msg.pick.outerBox) || box2d;
                updateLocalHighlight({
                  pickId: msg.pick.pickId ? String(msg.pick.pickId) : undefined,
                  candidateId: msg.pick.candidateId ? String(msg.pick.candidateId) : undefined,
                  instanceId: msg.pick.instanceId ? String(msg.pick.instanceId) : undefined,
                  instanceHandle: msg.pick.instanceHandle ? String(msg.pick.instanceHandle) : undefined,
                  name: String(msg.pick.name || msg.pick.fullName.split(".").pop() || "Target"),
                  fullName: String(msg.pick.fullName),
                  className: msg.pick.className ? String(msg.pick.className) : undefined,
                  box2d,
                  partBox2d,
                  nearestBox2d,
                  outerBox2d,
                  hitPart: msg.pick.hitPart ? String(msg.pick.hitPart) : String(msg.pick.fullName),
                  hitPartId: msg.pick.hitPartId ? String(msg.pick.hitPartId) : undefined,
                  hitPartHandle: msg.pick.hitPartHandle ? String(msg.pick.hitPartHandle) : undefined,
                  nearestModel: msg.pick.nearestModel ? String(msg.pick.nearestModel) : String(msg.pick.fullName),
                  nearestModelId: msg.pick.nearestModelId ? String(msg.pick.nearestModelId) : undefined,
                  nearestModelHandle: msg.pick.nearestModelHandle ? String(msg.pick.nearestModelHandle) : undefined,
                  outerModel: msg.pick.outerModel ? String(msg.pick.outerModel) : String(msg.pick.fullName),
                  outerModelId: msg.pick.outerModelId ? String(msg.pick.outerModelId) : undefined,
                  outerModelHandle: msg.pick.outerModelHandle ? String(msg.pick.outerModelHandle) : undefined,
                  level: "outer",
                  frameId: typeof msg.frameId === "number" ? msg.frameId : (pending?.frameId ?? curMeta.frameId),
                  generation: typeof msg.generation === "number" ? msg.generation : curMeta.generation,
                });
              } else if (!msg.ok) {
                const hadHighlight = localHighlightRef.current !== null;
                updateLocalHighlight(null);
                if (hadHighlight) {
                  sendWs({ type: "set_highlight", highlight: null });
                }
                if (msg.error && msg.error !== "MISS") onToastRef.current(`点选提示：${msg.error}`);
              }
            } else if (msg.type === "sync_selection_ack") {
              if (!msg.ok && msg.error) onToastRef.current(`同步选择失败：${msg.error}`);
            } else if (msg.type === "locate_ack") {
              setLocating(false);
              if (!msg.ok && msg.error) onToastRef.current(msg.error);
            }
          } catch {}
          return;
        }
        if (ev.data instanceof Blob) {
          if (decoding) return; // Drop stale frame if GPU still decoding previous
          decoding = true;
          const metaForBlob = pendingFrameMetaRef.current;
          createImageBitmap(ev.data)
            .then((bmp) => {
              if (closed || wsRef.current !== ws) { bmp.close(); return; }
              const canvas = canvasRef.current;
              let drawn = false;
              if (canvas) {
                if (canvas.width !== bmp.width || canvas.height !== bmp.height) {
                  canvas.width = bmp.width;
                  canvas.height = bmp.height;
                }
                const ctx = canvas.getContext("2d");
                if (ctx) {
                  ctx.drawImage(bmp, 0, 0);
                  drawn = true;
                }
              }
              bmp.close();
              if (drawn && metaForBlob) {
                const prevMeta = displayedFrameMetaRef.current;
                const genChanged = prevMeta !== null && prevMeta.generation !== metaForBlob.generation;
                renderedFrameSeqRef.current += 1;
                const drawnMeta: ViewportFrameMeta = {
                  ...metaForBlob,
                  renderedFrameSeq: renderedFrameSeqRef.current,
                };
                displayedFrameMetaRef.current = drawnMeta;
                setDisplayedFrameMeta(drawnMeta);
                hasFrameRef.current = true;
                setHasFrame(true);
                if (genChanged) {
                  selectionEpochRef.current += 1;
                  const hadInFlight = inFlightPickRef.current;
                  inFlightPickRef.current = false;
                  pendingPickSeqRef.current = null;
                  pendingPickMetaRef.current = null;
                  const hadHighlight = localHighlightRef.current !== null;
                  updateLocalHighlight(null);
                  if (hadHighlight || hadInFlight) {
                    sendWs({ type: "set_highlight", highlight: null });
                  }
                }
              } else if (drawn) {
                renderedFrameSeqRef.current += 1;
                hasFrameRef.current = true;
                setHasFrame(true);
              }
            })
            .catch(() => {})
            .finally(() => {
              decoding = false;
            });
        }
      };

      ws.onclose = () => {
        if (wsRef.current !== ws) return;
        wsRef.current = null;
        setConnected(false);
        setLocating(false);
        selectionEpochRef.current += 1;
        inFlightPickRef.current = false;
        pendingPickSeqRef.current = null;
        pendingPickMetaRef.current = null;
        hasFrameRef.current = false;
        setHasFrame(false);
        displayedFrameMetaRef.current = null;
        setDisplayedFrameMeta(null);
        updateLocalHighlight(null);
        if (closed) return;
        if (timer !== null) window.clearTimeout(timer);
        timer = window.setTimeout(connect, backoff);
        backoff = Math.min(6000, Math.round(backoff * 1.5));
      };

      ws.onerror = () => {
        if (closed || wsRef.current !== ws) return;
        try { ws.close(); } catch {}
      };
    };

    connect();
    return () => {
      closed = true;
      if (timer !== null) { window.clearTimeout(timer); timer = null; }
      if (wheelAccRef.current.timer !== null) {
        window.clearTimeout(wheelAccRef.current.timer);
        wheelAccRef.current.timer = null;
        wheelAccRef.current.delta = 0;
      }
      const cur = wsRef.current; wsRef.current = null;
      if (cur) { try { cur.onopen = null; cur.onmessage = null; cur.onclose = null; cur.onerror = null; cur.close(); } catch {} }
    };
  }, []);

  // Compute normalized (u, v) within the rendered canvas rect
  const eventToUv = (e: React.MouseEvent): { u: number; v: number } | null => {
    const canvas = canvasRef.current;
    if (!canvas) return null;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 10 || rect.height < 10) return null;
    const u = (e.clientX - rect.left) / rect.width;
    const v = (e.clientY - rect.top) / rect.height;
    if (u < 0 || u > 1 || v < 0 || v > 1) return null;
    return { u, v };
  };

  const handleMouseDown = (e: React.MouseEvent) => {
    if (e.button === 2) {
      dragRef.current = {
        mode: "orbit",
        startX: e.clientX,
        startY: e.clientY,
        lastX: e.clientX,
        lastY: e.clientY,
        accDx: 0,
        accDy: 0,
        lastSend: performance.now(),
        moved: false,
      };
    } else if (e.button === 1 || (e.button === 0 && e.shiftKey)) {
      dragRef.current = {
        mode: "pan",
        startX: e.clientX,
        startY: e.clientY,
        lastX: e.clientX,
        lastY: e.clientY,
        accDx: 0,
        accDy: 0,
        lastSend: performance.now(),
        moved: false,
      };
    } else if (e.button === 0) {
      dragRef.current = {
        mode: "click",
        startX: e.clientX,
        startY: e.clientY,
        lastX: e.clientX,
        lastY: e.clientY,
        accDx: 0,
        accDy: 0,
        lastSend: performance.now(),
        moved: false,
      };
    }
  };

  const handleMouseMove = (e: React.MouseEvent) => {
    const d = dragRef.current;
    if (d.mode === "none") return;
    const dx = e.clientX - d.lastX;
    const dy = e.clientY - d.lastY;
    d.lastX = e.clientX;
    d.lastY = e.clientY;
    if (Math.hypot(e.clientX - d.startX, e.clientY - d.startY) > 4) {
      d.moved = true;
    }
    if (d.mode === "orbit" || d.mode === "pan") {
      d.accDx += dx;
      d.accDy += dy;
      const now = performance.now();
      if (now - d.lastSend >= 55 && (Math.abs(d.accDx) > 1 || Math.abs(d.accDy) > 1)) {
        d.lastSend = now;
        if (d.mode === "orbit") {
          sendWs({
            type: "camera",
            action: "orbit",
            yawDeg: -d.accDx * 0.42,
            pitchDeg: d.accDy * 0.32,
          });
        } else {
          sendWs({
            type: "camera",
            action: "pan",
            dx: -d.accDx * 0.14,
            dy: d.accDy * 0.14,
          });
        }
        d.accDx = 0;
        d.accDy = 0;
      }
    }
  };

  const handleMouseUp = (e: React.MouseEvent) => {
    const d = dragRef.current;
    if (d.mode === "click" && !d.moved) {
      const uv = eventToUv(e);
      if (uv) {
        const bound = displayedFrameMetaRef.current;
        if (!hasFrameRef.current || !bound) {
          onToastRef.current("当前尚无已绘制帧，请等待画面刷新后再点选。");
          d.mode = "none";
          return;
        }
        pickRequestSeqRef.current += 1;
        const reqSeq = pickRequestSeqRef.current;
        pendingPickSeqRef.current = reqSeq;
        pendingPickMetaRef.current = {
          requestSeq: reqSeq,
          epoch: selectionEpochRef.current,
          generation: bound.generation,
          frameId: bound.frameId,
          renderedFrameSeq: bound.renderedFrameSeq,
          frameHash: bound.frameHash,
        };
        inFlightPickRef.current = true;
        sendWs({
          type: "pick",
          u: uv.u,
          v: uv.v,
          requestSeq: reqSeq,
          syncSelection: false,
          frameId: bound.frameId,
          generation: bound.generation,
          ...(bound.renderedFrameSeq != null ? { renderedFrameSeq: bound.renderedFrameSeq } : {}),
          ...(bound.frameHash ? { frameHash: bound.frameHash } : {}),
        });
      }
    } else if ((d.mode === "orbit" || d.mode === "pan") && (Math.abs(d.accDx) > 1 || Math.abs(d.accDy) > 1)) {
      if (d.mode === "orbit") {
        sendWs({
          type: "camera",
          action: "orbit",
          yawDeg: -d.accDx * 0.42,
          pitchDeg: d.accDy * 0.32,
        });
      } else {
        sendWs({
          type: "camera",
          action: "pan",
          dx: -d.accDx * 0.14,
          dy: d.accDy * 0.14,
        });
      }
    }
    d.mode = "none";
  };

  const handleWheel = (e: React.WheelEvent) => {
    e.preventDefault();
    const step = e.deltaY < 0 ? 6.5 : -6.5;
    const acc = wheelAccRef.current;
    acc.delta = Math.max(-45, Math.min(45, acc.delta + step));
    if (acc.timer === null) {
      acc.timer = window.setTimeout(() => {
        const d = acc.delta;
        acc.delta = 0;
        acc.timer = null;
        if (Math.abs(d) > 0.1) sendWs({ type: "camera", action: "zoom", delta: d });
      }, 45);
    }
  };

  useEffect(() => {
    const isTyping = (el: EventTarget | null) => {
      const node = el as HTMLElement | null;
      if (!node) return false;
      const tag = node.tagName;
      return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || node.isContentEditable;
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !isTyping(e.target)) {
        selectionEpochRef.current += 1;
        const hadInFlight = inFlightPickRef.current;
        inFlightPickRef.current = false;
        pendingPickSeqRef.current = null;
        pendingPickMetaRef.current = null;
        const hadHighlight = localHighlightRef.current !== null;
        updateLocalHighlight(null);
        if (hadHighlight || hadInFlight) {
          sendWs({ type: "set_highlight", highlight: null });
        }
        return;
      }
      if (!stageHoverRef.current || isTyping(e.target) || e.ctrlKey || e.metaKey) return;
      const k = e.key.toLowerCase();
      if (["w", "a", "s", "d", "q", "e", "shift"].includes(k)) { keysHeldRef.current.add(k); return; }
      if (k === "f") { e.preventDefault(); sendWs({ type: "camera", action: "focus_selected" }); return; }
      if (/^[1-6]$/.test(k)) {
        e.preventDefault();
        const slot = Number(k);
        requestBookmark(slot, e.altKey ? "save" : "goto");
      }
    };
    const onKeyUp = (e: KeyboardEvent) => { keysHeldRef.current.delete(e.key.toLowerCase()); };
    const onBlur = () => keysHeldRef.current.clear();
    const tick = window.setInterval(() => {
      const held = keysHeldRef.current;
      if (held.size === 0 || !stageHoverRef.current) return;
      const speed = held.has("shift") ? 7.5 : 3.0;
      const forward = (held.has("w") ? 1 : 0) - (held.has("s") ? 1 : 0);
      const right = (held.has("d") ? 1 : 0) - (held.has("a") ? 1 : 0);
      const up = (held.has("e") ? 1 : 0) - (held.has("q") ? 1 : 0);
      if (forward || right || up) {
        sendWs({ type: "camera", action: "fly", forward: forward * speed, right: right * speed, up: up * speed });
      }
    }, 60);
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("keyup", onKeyUp);
    window.addEventListener("blur", onBlur);
    return () => { window.clearInterval(tick); window.removeEventListener("keydown", onKeyDown); window.removeEventListener("keyup", onKeyUp); window.removeEventListener("blur", onBlur); };
  }, [requestBookmark, sendWs]);

  const handleLocateSubmit = (e?: React.FormEvent, overrideQuery?: string, overrideRegion?: string) => {
    e?.preventDefault();
    const q = (overrideQuery ?? locateInput).trim();
    const r = (overrideRegion ?? "").trim();
    if (!q && !r) return;
    setLocating(true);
    if (!sendWs({ type: "locate", query: q, region: r })) {
      api
        .locateViewportTarget({ query: q, region: r })
        .then((res) => {
          if (!res.ok && res.error) onToast(res.error);
        })
        .catch(() => {})
        .finally(() => setLocating(false));
    }
  };

  const handleFreezeSnapshot = async () => {
    if (freezing) return;
    setFreezing(true);
    try {
      const bound = displayedFrameMetaRef.current;
      const res = await api.freezeViewportSnapshot(
        projectId,
        "",
        bound
          ? {
              frameId: bound.frameId,
              generation: bound.generation,
              ...(bound.renderedFrameSeq != null ? { renderedFrameSeq: bound.renderedFrameSeq } : {}),
              ...(bound.frameHash ? { frameHash: bound.frameHash } : {}),
            }
          : undefined,
      );
      if (res.ok && res.snapshot) {
        onSnapshotFrozen(res.snapshot);
        onToast("已定格当前实时画面为快照（可立即拆解轮廓或对比）");
      }
    } catch (err: any) {
      onToast(`定格失败：${err?.message || String(err)}`);
    } finally {
      setFreezing(false);
    }
  };

  const toggleCropMode = () => {
    const next = status?.cropMode === "full" ? "auto" : "full";
    sendWs({ type: "config", cropMode: next });
  };

  const toggleFps = () => {
    const next = (status?.targetFps || 30) >= 50 ? 30 : 60;
    sendWs({ type: "config", fps: next });
  };

  const toggleTurntable = () => {
    const active = Boolean(status?.turntableActive);
    sendWs({ type: "camera", action: active ? "turntable_stop" : "turntable_start", yawDeg: 20 });
  };

  const studioPreview = status?.backend === "studio_preview";
  const backendLabel =
    status?.backend === "wgc"
      ? "WGC 硬件零拷贝"
      : status?.backend === "printwindow"
      ? "Win32 后台捕获"
      : studioPreview
      ? "Studio 低频预览"
      : status?.backend === "macos_quartz"
      ? "macOS 窗口流"
      : status?.backend === "macos_capture_unavailable"
      ? "暂时无法读取 Studio 窗口"
      : status?.backend === "studio_minimized"
      ? "Studio 已最小化（请取消最小化，无需置顶）"
      : status?.backend === "waiting_studio"
      ? "等待 Roblox Studio 启动..."
      : "连接中...";

  const activeFocus = status?.activeFocus;
  const trackingBoxes = status?.trackingBoxes || [];
  const candidates = activeFocus?.candidates || [];

  return (
    <div
      ref={stageRef}
        onMouseEnter={() => { stageHoverRef.current = true; }}
      className="live-viewport-root"
      style={{
        position: "relative",
        flex: 1,
        width: "100%",
        height: "100%",
        minHeight: 320,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        background: "radial-gradient(circle at 50% 40%, #111827 0%, #070b14 100%)",
        overflow: "hidden",
        userSelect: "none",
      }}
      onMouseDown={handleMouseDown}
      onMouseMove={handleMouseMove}
      onMouseUp={handleMouseUp}
      onMouseLeave={() => {
        stageHoverRef.current = false;
        keysHeldRef.current.clear();
        dragRef.current.mode = "none";
      }}
      onWheel={handleWheel}
      onContextMenu={(e) => e.preventDefault()}
    >
      {/* Live 30-60 FPS Canvas + Transparent 3D Tracking SVG Overlay */}
      <div
        style={{
          position: "relative",
          maxWidth: "100%",
          maxHeight: "100%",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
        }}
      >
        <canvas
          ref={canvasRef}
          style={{
            maxWidth: "100%",
            maxHeight: zenMode ? "calc(100vh - 90px)" : "calc(100vh - 175px)",
            objectFit: "contain",
            borderRadius: 10,
            boxShadow: "0 18px 48px rgba(0,0,0,0.52)",
            display: hasFrame ? "block" : "none",
            cursor: "crosshair",
          }}
        />

        {/* Full-Transparent 3D Tracking + Fluorescent MobileSAM Contour Overlay */}
        {hasFrame && (trackingBoxes.length > 0 || (status?.selectionContours?.length || 0) > 0) && (
          <svg
            viewBox="0 0 1000 1000"
            preserveAspectRatio="none"
            style={{
              position: "absolute",
              inset: 0,
              width: "100%",
              height: "100%",
              pointerEvents: "none",
              borderRadius: 10,
            }}
          >
            <defs>
              <filter id="liveContourGlow" x="-20%" y="-20%" width="140%" height="140%">
                <feGaussianBlur stdDeviation="4" result="blur" />
                <feMerge>
                  <feMergeNode in="blur" />
                  <feMergeNode in="SourceGraphic" />
                </feMerge>
              </filter>
            </defs>
            {trackingBoxes.map((b, i) => {
              const x = b.u1 * 1000;
              const y = b.v1 * 1000;
              const w = Math.max(12, (b.u2 - b.u1) * 1000);
              const h = Math.max(12, (b.v2 - b.v1) * 1000);
              const color = b.primary ? "#38bdf8" : "#a78bfa";
              return (
                <g key={`${b.fullName}_${i}`}>
                  <rect
                    x={x}
                    y={y}
                    width={w}
                    height={h}
                    rx={6}
                    fill={b.primary ? "rgba(56,189,248,0.08)" : "rgba(167,139,250,0.06)"}
                    stroke={color}
                    strokeWidth={2}
                    strokeDasharray={b.primary ? undefined : "8 5"}
                  />
                </g>
              );
            })}
            {(status?.selectionContours || []).map((c, ci) => {
              const col = c.color || "#22d3ee";
              return (
                <g key={c.id || `contour_${ci}`} filter="url(#liveContourGlow)">
                  {(c.polygons || []).map((poly, pi) => {
                    const pts = poly
                      .map((p) => `${(p[0] * 1000).toFixed(1)},${(p[1] * 1000).toFixed(1)}`)
                      .join(" ");
                    return (
                      <polygon
                        key={`poly_${pi}`}
                        points={pts}
                        fill={`${col}24`}
                        stroke={col}
                        strokeWidth={3.5}
                        strokeLinejoin="round"
                      />
                    );
                  })}
                </g>
              );
            })}
          </svg>
        )}

        {/* Crisp HTML Labels for Tracked 3D Objects (avoid SVG aspect-ratio text stretch) */}
        {hasFrame &&
          trackingBoxes.map((b, i) => (
            <div
              key={`lbl_${b.fullName}_${i}`}
              style={{
                position: "absolute",
                left: `${Math.min(82, Math.max(1, b.u1 * 100))}%`,
                top: `${Math.max(2, b.v1 * 100 - 4.5)}%`,
                padding: "2px 8px",
                borderRadius: 999,
                background: "rgba(10, 16, 28, 0.78)",
                backdropFilter: "blur(10px)",
                border: "1px solid rgba(56, 189, 248, 0.55)",
                color: "#e0f2fe",
                fontSize: 11,
                fontWeight: 600,
                pointerEvents: "none",
                whiteSpace: "nowrap",
                boxShadow: "0 4px 14px rgba(0,0,0,0.35)",
              }}
            >
              🎯 {b.label}
              {b.regionLabel ? ` · ${b.regionLabel}` : ""}
              {b.size ? ` (${b.size[0]}×${b.size[1]}×${b.size[2]})` : ""}
            </div>
          ))}
      </div>

      {/* Empty / Waiting State */}
      {!hasFrame && (
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            gap: 10,
            color: "#b9c7dd",
            textAlign: "center",
            padding: 28,
          }}
        >
          <Radio size={28} color="#38bdf8" className={connected ? "spin" : ""} />
          <div style={{ fontSize: 14, fontWeight: 650, color: "#f2f6ff" }}>{backendLabel}</div>
          <div style={{ fontSize: 12, maxWidth: 380, lineHeight: 1.6 }}>
            {status?.backend === "macos_capture_unavailable"
              ? "请确认 Studio 窗口已展开，并在 Mac 系统设置的「隐私与安全性」中检查 GameCraft 的屏幕录制权限。"
              : "请在 Roblox Studio 中打开一个工程，保持窗口展开。连接后可在画面中点选角色或物件。"}
          </div>
        </div>
      )}

      {/* Top-Left Liquid Glass Telemetry & Active Focus Pill */}
      <div
        onMouseDown={(e) => e.stopPropagation()}
        style={{
          position: "absolute",
          top: 12,
          left: 12,
          display: "flex",
          alignItems: "center",
          gap: 8,
          flexWrap: "wrap",
          zIndex: 10,
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 6,
            padding: "4px 10px",
            borderRadius: 999,
            background: "rgba(10, 15, 28, 0.72)",
            backdropFilter: "blur(14px)",
            border: "1px solid rgba(255,255,255,0.12)",
            fontSize: 11,
            color: "#e2e8f0",
          }}
        >
          <span
            style={{
              width: 7,
              height: 7,
              borderRadius: "50%",
              background: hasFrame ? "#22c55e" : "#f59e0b",
              boxShadow: hasFrame ? "0 0 8px #22c55e" : "none",
            }}
          />
          <strong title={studioPreview ? "当前使用 Studio 编辑视口。要获得更高帧率，请检查 GameCraft 的屏幕录制权限。" : undefined}>{studioPreview ? "预览" : "LIVE"}</strong>
          <span style={{ opacity: 0.75 }}>{backendLabel}</span>
          {hasFrame && status && !studioPreview && (
            <>
              <span style={{ opacity: 0.4 }}>·</span>
              <span>
                {status.measuredFps} FPS{status.throttled ? " (节能)" : ""}
              </span>
              <span style={{ opacity: 0.4 }}>·</span>
              <span>{status.captureMs}ms</span>
            </>
          )}
        </div>

        {status?.hudBanner && (
          <div
            style={{
              padding: "4px 11px",
              borderRadius: 999,
              background: "rgba(14, 165, 233, 0.22)",
              backdropFilter: "blur(14px)",
              border: "1px solid rgba(56, 189, 248, 0.45)",
              fontSize: 11.5,
              color: "#e0f2fe",
              fontWeight: 550,
            }}
          >
            {status.hudBanner}
          </div>
        )}
      </div>

      {/* Top-Right Quick Director Controls */}
      <div
        onMouseDown={(e) => e.stopPropagation()}
        style={{
          position: "absolute",
          top: 12,
          right: 12,
          display: "flex",
          alignItems: "center",
          gap: 6,
          zIndex: 10,
        }}
      >
        {!studioPreview && <>
        <button
          type="button"
          className="btn btn-sm"
          style={{
            background: "rgba(10, 15, 28, 0.72)",
            backdropFilter: "blur(14px)",
            border: "1px solid rgba(255,255,255,0.14)",
            color: "#e2e8f0",
          }}
          onClick={toggleCropMode}
          title="切换自动去边纯净 3D 视口 / 完整 Studio 窗口"
        >
          <Crop size={12} />
          {status?.cropMode === "full" ? "全窗口" : "纯净3D"}
        </button>

        <button
          type="button"
          className="btn btn-sm"
          style={{
            background: "rgba(10, 15, 28, 0.72)",
            backdropFilter: "blur(14px)",
            border: "1px solid rgba(255,255,255,0.14)",
            color: "#e2e8f0",
          }}
          onClick={() => sendWs({ type: "calibrate" })}
          title="重新读取 Studio 视口尺寸校准去边"
        >
          <RefreshCw size={12} />
        </button>

        <button
          type="button"
          className="btn btn-sm"
          style={{
            background: "rgba(10, 15, 28, 0.72)",
            backdropFilter: "blur(14px)",
            border: "1px solid rgba(255,255,255,0.14)",
            color: "#e2e8f0",
          }}
          onClick={toggleFps}
          title="切换 30 / 60 FPS 上限"
        >
          {(status?.targetFps || 30) >= 50 ? "60P" : "30P"}
        </button>
        </>}

        <button
          type="button"
          className="btn btn-sm"
          style={{
            background: status?.turntableActive ? "rgba(56, 189, 248, 0.3)" : "rgba(10, 15, 28, 0.72)",
            backdropFilter: "blur(14px)",
            border: status?.turntableActive ? "1px solid #38bdf8" : "1px solid rgba(255,255,255,0.14)",
            color: "#e2e8f0",
          }}
          onClick={toggleTurntable}
          title="360° 展台平滑环绕欣赏"
        >
          <Sparkles size={12} />
          {status?.turntableActive ? "停转" : "360°"}
        </button>

        <button
          type="button"
          className="btn btn-sm"
          disabled={!hasFrame || freezing}
          style={{
            background: "rgba(10, 15, 28, 0.72)",
            backdropFilter: "blur(14px)",
            border: "1px solid rgba(255,255,255,0.14)",
            color: "#e2e8f0",
          }}
          onClick={handleFreezeSnapshot}
          title="0ms 定格当前实时画面为高分快照（用于 SAM 轮廓精修与前后对比）"
        >
          <Camera size={12} />
          定格快照
        </button>

        <button
          type="button"
          className="btn btn-sm"
          style={{
            background: zenMode ? "rgba(56, 189, 248, 0.3)" : "rgba(10, 15, 28, 0.72)",
            backdropFilter: "blur(14px)",
            border: zenMode ? "1px solid #38bdf8" : "1px solid rgba(255,255,255,0.14)",
            color: "#e2e8f0",
          }}
          onClick={onToggleZenMode}
          title={zenMode ? "退出禅模式" : "进入全屏纯净 3D 禅模式"}
        >
          {zenMode ? <Minimize2 size={12} /> : <Maximize2 size={12} />}
          {zenMode ? "退出禅" : "禅模式"}
        </button>
      </div>

      {/* Disambiguation 1/2/3 Candidate Bubbles */}
      {candidates.length > 1 && (
        <div
          onMouseDown={(e) => e.stopPropagation()}
          style={{
            position: "absolute",
            top: 52,
            left: 12,
            display: "flex",
            alignItems: "center",
            gap: 6,
            zIndex: 10,
          }}
        >
          <span style={{ fontSize: 11, color: "rgba(226,232,240,0.8)" }}>候选切换（仅本地高亮）：</span>
          {candidates.map((c) => {
            const candId = String(c.index).padStart(2, "0");
            const active = localHighlight
              ? c.instanceId && localHighlight.instanceId
                ? localHighlight.instanceId === c.instanceId
                : localHighlight.candidateId
                  ? localHighlight.candidateId === candId
                  : localHighlight.fullName === c.fullName
              : activeFocus?.fullName === c.fullName;
            return (
              <button
                key={`${c.index}-${c.instanceId || c.fullName}`}
                type="button"
                onClick={() => {
                  const bound = displayedFrameMetaRef.current;
                  const nextHighlight: ViewportCandidateHighlight = {
                    candidateId: candId,
                    instanceId: c.instanceId,
                    name: c.name,
                    fullName: c.fullName,
                    box2d: c.box2d,
                    hitPart: c.fullName,
                    hitPartId: c.instanceId,
                    nearestModel: c.fullName,
                    nearestModelId: c.instanceId,
                    outerModel: c.fullName,
                    outerModelId: c.instanceId,
                    level: "outer",
                    frameId: bound?.frameId,
                    generation: bound?.generation,
                  };
                  selectionEpochRef.current += 1;
                  inFlightPickRef.current = false;
                  pendingPickSeqRef.current = null;
                  pendingPickMetaRef.current = null;
                  updateLocalHighlight(nextHighlight);
                  sendWs({ type: "set_highlight", highlight: nextHighlight });
                }}
                style={{
                  padding: "3px 9px",
                  borderRadius: 999,
                  background: active ? "rgba(56,189,248,0.32)" : "rgba(10,15,28,0.74)",
                  backdropFilter: "blur(12px)",
                  border: active ? "1px solid #38bdf8" : "1px solid rgba(255,255,255,0.16)",
                  color: "#f8fafc",
                  fontSize: 11,
                  cursor: "pointer",
                }}
              >
                {c.index}. {c.name}{c.instanceId ? ` (${c.instanceId.slice(-6)})` : ""}
              </button>
            );
          })}
        </div>
      )}

      {/* Visible 2D Local Highlight Box Overlay */}
      {localHighlight?.box2d && (
        <div
          data-testid="local-highlight-box"
          style={{
            position: "absolute",
            left: `${Math.max(0, Math.min(100, localHighlight.box2d[0] * 100))}%`,
            top: `${Math.max(0, Math.min(100, localHighlight.box2d[1] * 100))}%`,
            width: `${Math.max(0, Math.min(100, (localHighlight.box2d[2] - localHighlight.box2d[0]) * 100))}%`,
            height: `${Math.max(0, Math.min(100, (localHighlight.box2d[3] - localHighlight.box2d[1]) * 100))}%`,
            border: "2px solid #38bdf8",
            borderRadius: 6,
            boxShadow: "0 0 0 1px rgba(15,23,42,0.8), 0 0 14px rgba(56,189,248,0.45)",
            pointerEvents: "none",
            zIndex: 9,
          }}
        />
      )}

      {/* Purely Local Candidate Highlight & Ancestor Level Bar (Opt-in Studio Selection Sync) */}
      {localHighlight && (
        <div
          data-testid="local-highlight-bar"
          onMouseDown={(e) => e.stopPropagation()}
          style={{
            position: "absolute",
            top: candidates.length > 1 ? 86 : 52,
            left: 12,
            display: "flex",
            alignItems: "center",
            flexWrap: "wrap",
            gap: 6,
            padding: "5px 10px",
            borderRadius: 10,
            background: "rgba(10,15,28,0.84)",
            backdropFilter: "blur(12px)",
            border: "1px solid rgba(56,189,248,0.55)",
            color: "#f8fafc",
            fontSize: 11,
            zIndex: 11,
          }}
        >
          <span data-testid="local-highlight-target" style={{ fontWeight: 600, color: "#7dd3fc" }}>
            当帧高亮：{
              localHighlight.level === "part"
                ? (localHighlight.hitPart || localHighlight.fullName)
                : localHighlight.level === "nearest"
                  ? (localHighlight.nearestModel || localHighlight.fullName)
                  : (localHighlight.outerModel || localHighlight.fullName)
            }
          </span>
          {displayedFrameMeta && (
            <span data-testid="displayed-frame-badge" style={{ fontSize: 10, color: "rgba(148,163,184,0.9)" }}>
              #{displayedFrameMeta.frameId}·g{displayedFrameMeta.generation}
              {displayedFrameMeta.renderedFrameSeq != null ? `·r${displayedFrameMeta.renderedFrameSeq}` : ""}
              {displayedFrameMeta.frameHash ? `·${displayedFrameMeta.frameHash.slice(0, 6)}` : ""}
            </span>
          )}
          {([
            { key: "part", label: "部件" },
            { key: "nearest", label: "最近模型" },
            { key: "outer", label: "外层模型" },
          ] as const).map((lvl) => (
            <button
              key={lvl.key}
              type="button"
              onClick={() => {
                selectionEpochRef.current += 1;
                inFlightPickRef.current = false;
                pendingPickSeqRef.current = null;
                pendingPickMetaRef.current = null;
                updateLocalHighlight((prev) => {
                  if (!prev) return prev;
                  const next: ViewportCandidateHighlight = {
                    ...prev,
                    level: lvl.key,
                    instanceId:
                      lvl.key === "part"
                        ? (prev.hitPartId || prev.instanceId)
                        : lvl.key === "nearest"
                          ? (prev.nearestModelId || prev.instanceId)
                          : (prev.outerModelId || prev.instanceId),
                    instanceHandle:
                      lvl.key === "part"
                        ? (prev.hitPartHandle || prev.instanceHandle)
                        : lvl.key === "nearest"
                          ? (prev.nearestModelHandle || prev.instanceHandle)
                          : (prev.outerModelHandle || prev.instanceHandle),
                    box2d:
                      lvl.key === "part"
                        ? (prev.partBox2d || prev.box2d)
                        : lvl.key === "nearest"
                          ? (prev.nearestBox2d || prev.box2d)
                          : (prev.outerBox2d || prev.box2d),
                  };
                  sendWs({ type: "set_highlight", highlight: next });
                  return next;
                });
              }}
              style={{
                padding: "2px 7px",
                borderRadius: 999,
                border: localHighlight.level === lvl.key ? "1px solid #38bdf8" : "1px solid rgba(255,255,255,0.18)",
                background: localHighlight.level === lvl.key ? "rgba(56,189,248,0.28)" : "transparent",
                color: "#f8fafc",
                fontSize: 10,
                cursor: "pointer",
              }}
            >
              {lvl.label}
            </button>
          ))}
          <button
            type="button"
            onClick={() => {
              const targetPath =
                localHighlight.level === "part"
                  ? (localHighlight.hitPart || localHighlight.fullName)
                  : localHighlight.level === "nearest"
                    ? (localHighlight.nearestModel || localHighlight.fullName)
                    : (localHighlight.outerModel || localHighlight.fullName);
              const targetInstanceId =
                localHighlight.level === "part"
                  ? (localHighlight.hitPartId || localHighlight.instanceId)
                  : localHighlight.level === "nearest"
                    ? (localHighlight.nearestModelId || localHighlight.instanceId)
                    : (localHighlight.outerModelId || localHighlight.instanceId);
              sendWs({
                type: "sync_selection",
                fullName: targetPath,
                ...(targetInstanceId ? { instanceId: targetInstanceId } : {}),
              });
            }}
            style={{
              padding: "2px 8px",
              borderRadius: 999,
              border: "1px solid rgba(16,185,129,0.55)",
              background: "rgba(16,185,129,0.22)",
              color: "#a7f3d0",
              fontSize: 10,
              cursor: "pointer",
            }}
          >
            同步选择到 Studio
          </button>
          <button
            type="button"
            onClick={() => {
              selectionEpochRef.current += 1;
              const hadInFlight = inFlightPickRef.current;
              inFlightPickRef.current = false;
              pendingPickSeqRef.current = null;
              pendingPickMetaRef.current = null;
              const hadHighlight = localHighlightRef.current !== null;
              updateLocalHighlight(null);
              if (hadHighlight || hadInFlight) {
                sendWs({ type: "set_highlight", highlight: null });
              }
            }}
            style={{
              padding: "2px 7px",
              borderRadius: 999,
              border: "1px solid rgba(255,255,255,0.18)",
              background: "transparent",
              color: "rgba(226,232,240,0.85)",
              fontSize: 10,
              cursor: "pointer",
            }}
          >
            清除高亮
          </button>
        </div>
      )}

      {/* Bottom Floating Liquid Glass Director Bar (Semantic Fly-To + Region Chips + Camera) */}
      <div
        onMouseDown={(e) => e.stopPropagation()}
        style={{
          position: "absolute",
          bottom: 14,
          left: "50%",
          transform: "translateX(-50%)",
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          gap: 6,
          maxWidth: "94%",
          zIndex: 10,
        }}
      >
        {/* Quick Anatomical / Sub-Region & AI Action Chips */}
        <div style={{ display: "flex", alignItems: "center", gap: 5, flexWrap: "wrap", justifyContent: "center" }}>
          {[
            { label: "头部/顶", region: "头部" },
            { label: "躯干/中", region: "躯干" },
            { label: "腿部/底", region: "腿部" },
            { label: "背面", region: "背面" },
          ].map((chip) => (
            <button
              key={chip.region}
              type="button"
              onClick={() => handleLocateSubmit(undefined, "", chip.region)}
              style={{
                padding: "2px 8px",
                borderRadius: 999,
                background: "rgba(10,15,28,0.68)",
                backdropFilter: "blur(10px)",
                border: "1px solid rgba(255,255,255,0.14)",
                color: "#cbd5e1",
                fontSize: 11,
                cursor: "pointer",
              }}
            >
              {chip.label}
            </button>
          ))}
          {activeFocus?.name && (
            <button
              type="button"
              onClick={() => {
                const r = activeFocus.regionLabel ? `的${activeFocus.regionLabel}` : "";
                onSendPrompt(`针对当前镜头聚焦的「${activeFocus.name}」${r}进行细节精修优化`);
              }}
              style={{
                padding: "2px 9px",
                borderRadius: 999,
                background: "rgba(56,189,248,0.24)",
                backdropFilter: "blur(10px)",
                border: "1px solid rgba(56,189,248,0.5)",
                color: "#e0f2fe",
                fontSize: 11,
                cursor: "pointer",
              }}
            >
              ✨ 让 AI 精修「{activeFocus.name}{activeFocus.regionLabel ? `·${activeFocus.regionLabel}` : ""}」
            </button>
          )}
        </div>

        {/* Main Search + Camera Control Pill */}
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 6,
            padding: "5px 10px",
            borderRadius: 999,
            background: "rgba(10, 15, 28, 0.78)",
            backdropFilter: "blur(18px)",
            border: "1px solid rgba(255,255,255,0.14)",
            boxShadow: "0 10px 30px rgba(0,0,0,0.45)",
          }}
        >
          <form onSubmit={handleLocateSubmit} style={{ display: "flex", alignItems: "center", gap: 4 }}>
            <Search size={13} color="#94a3b8" />
            <input
              type="text"
              value={locateInput}
              onChange={(e) => setLocateInput(e.target.value)}
              placeholder="找地图建筑/部件或切部位（如：酒馆吧台、腿部细节）"
              style={{
                width: 240,
                background: "transparent",
                border: "none",
                outline: "none",
                color: "#f8fafc",
                fontSize: 12,
              }}
            />
            <button
              type="submit"
              disabled={locating || !locateInput.trim()}
              style={{
                padding: "3px 9px",
                borderRadius: 999,
                background: "rgba(56,189,248,0.28)",
                border: "1px solid rgba(56,189,248,0.5)",
                color: "#e0f2fe",
                fontSize: 11,
                cursor: "pointer",
              }}
            >
              {locating ? "飞镜中..." : "飞过去"}
            </button>
          </form>

          <span style={{ width: 1, height: 16, background: "rgba(255,255,255,0.14)" }} />

          <button
            type="button"
            className="hud-btn"
            onClick={() => sendWs({ type: "camera", action: "orbit", yawDeg: -30 })}
            title="左转 30°（或按住右键拖动）"
          >
            <RotateCcw size={12} />
          </button>
          <button
            type="button"
            className="hud-btn"
            onClick={() => sendWs({ type: "camera", action: "orbit", yawDeg: 30 })}
            title="右转 30°（或按住右键拖动）"
          >
            <RotateCw size={12} />
          </button>
          <button
            type="button"
            className="hud-btn"
            onClick={() => sendWs({ type: "camera", action: "zoom", delta: 10 })}
            title="拉近（或滚轮上滑）"
          >
            <ZoomIn size={12} />
          </button>
          <button
            type="button"
            className="hud-btn"
            onClick={() => sendWs({ type: "camera", action: "zoom", delta: -12 })}
            title="拉远（或滚轮下滑）"
          >
            <ZoomOut size={12} />
          </button>
          <button
            type="button"
            className="hud-btn"
            onClick={() => sendWs({ type: "camera", action: "preset", preset: "overview_45" })}
            title="45° 鸟瞰全图"
          >
            全图
          </button>
          <button
            type="button"
            className="hud-btn"
            onClick={() => sendWs({ type: "camera", action: "focus_selected" })}
            title="聚焦当前选中物体（快捷键 F；视口内可用 WASD/QE 飞行）"
          >
            <Crosshair size={12} />
          </button>
          <span style={{ width: 1, height: 16, background: "rgba(255,255,255,0.14)", flexShrink: 0 }} />
          {[1, 2, 3, 4, 5, 6].map((slot) => {
            const bm = status?.bookmarks?.find((b) => b.slot === slot);
            return (
              <button
                key={slot}
                type="button"
                className="hud-btn"
                onClick={(ev) => {
                  requestBookmark(slot, ev.shiftKey || ev.altKey || !bm ? "save" : "goto");
                }}
                onContextMenu={(ev) => {
                  ev.preventDefault();
                  requestBookmark(slot, "save");
                }}
                title={bm ? `${slot}号机位「${bm.label}」：点击/按${slot}切镜，右键或Alt+${slot}覆写` : `${slot}号空机位：点击或Alt+${slot}保存当前视角`}
                style={{
                  minWidth: 20, padding: "2px 5px", fontSize: 10, fontWeight: 600, flexShrink: 0,
                  color: bm ? "#38bdf8" : "rgba(226,232,240,0.48)",
                  borderColor: bm ? "rgba(56,189,248,0.45)" : undefined,
                }}
              >
                {slot}
              </button>
            );
          })}
          <span style={{ width: 1, height: 16, background: "rgba(255,255,255,0.14)" }} />
          <button
            type="button"
            className="hud-btn"
            onClick={() => sendWs({ type: "segment", action: "select" })}
            title="本地 MobileSAM 荧光圈出当前物体（0 额度，也可直接语音说“圈出这个”）"
            style={{ color: "#22d3ee" }}
          >
            ✨圈选
          </button>
          {(status?.selectionContours?.length || 0) > 0 && (
            <>
              <button
                type="button"
                className="hud-btn"
                onClick={() => sendWs({ type: "segment", action: "expand" })}
                title="扩大选区一圈"
              >
                +扩
              </button>
              <button
                type="button"
                className="hud-btn"
                onClick={() => sendWs({ type: "segment", action: "shrink" })}
                title="收紧选区一圈"
              >
                -缩
              </button>
              <button
                type="button"
                className="hud-btn"
                onClick={() => sendWs({ type: "segment", action: "clear" })}
                title="清除荧光轮廓"
              >
                清
              </button>
            </>
          )}
          <span style={{ width: 1, height: 16, background: "rgba(255,255,255,0.14)", flexShrink: 0 }} />
          <button
            type="button"
            className="hud-btn"
            onClick={() => {
              const cur = status?.qualityPreset || "balanced";
              const next = cur === "smooth" ? "balanced" : cur === "balanced" ? "hd" : "smooth";
              sendWs({ type: "config", qualityPreset: next, adaptiveHd: true });
              const names: Record<string, string> = { smooth: "流畅", balanced: "平衡", hd: "高清" };
              onToast(`画质档位已切换为「${names[next]}」（停稳 0.4s 自动补高清）`);
            }}
            title="点击切换画质档位（流畅 / 平衡 / 高清），拖拽优先流畅、停稳 0.4s 自动补高清帧"
            style={{ fontSize: 10.5, flexShrink: 0, display: "inline-flex", alignItems: "center", gap: 4 }}
          >
            <span>{status?.qualityPreset === "smooth" ? "流畅" : status?.qualityPreset === "hd" ? "高清" : "平衡"}</span>
            {status?.isHdRefined && <span style={{ color: "#38bdf8", fontSize: 9, fontWeight: 700 }}>HD</span>}
          </button>
          <button
            type="button"
            className="hud-btn"
            onClick={() => {
              const cur = status?.targetFps || 30;
              const steps = [24, 30, 45, 60];
              const next = steps[(steps.indexOf(cur) + 1) % steps.length];
              sendWs({ type: "config", fps: next });
              onToast(`目标帧率已切换为 ${next} FPS`);
            }}
            title="点击循环切换目标帧率（24 / 30 / 45 / 60 FPS）"
            style={{ fontSize: 10, fontFamily: "monospace", color: "rgba(226,232,240,0.8)", flexShrink: 0 }}
          >
            {Math.round(status?.measuredFps || status?.targetFps || 30)}fps·{Math.round(status?.captureMs || 0)}ms
          </button>
        </div>

        <div style={{ fontSize: 10.5, color: "rgba(148,163,184,0.75)" }}>
          左键点选 · 右键环绕 · WASD/QE 飞行 · F 聚焦 · 1~6 切机位 · 滚轮缩放 · 或直接动嘴指挥
        </div>
      </div>

      {showCropGuide && (
        <button
          type="button"
          onClick={() => setShowCropGuide(false)}
          style={{ position: "absolute", top: 48, right: 12, zIndex: 11 }}
        >
          关闭校准
        </button>
      )}
    </div>
  );
};
