import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  ChevronLeft,
  ChevronRight,
  Crosshair,
  Film,
  Grid,
  Image as ImageIcon,
  Pause,
  Play,
  Sparkles,
} from "lucide-react";
import { api } from "../api";
import {
  autoPixelZoom,
  basenameOf,
  joinSiblingPath,
  parentDirOf,
  parseSpriteAnimationMeta,
  type PreviewZoom,
  type SpriteAnimationMeta,
} from "../utils/spritePreview";
import "./ImagePreviewStage.css";

export interface ImagePreviewStageProps {
  imagePath: string;
  imageUrl: string;
  projectId: string;
  alt: string;
  /** Optional filenames already known in the same directory to skip extra listFiles calls. */
  siblingFiles?: string[];
  /** Use dark lightbox backdrop (#090a0d) instead of theme stage background. */
  darkStage?: boolean;
  /** Optional shimmer/loading callback fired when the underlying image finishes loading or errors. */
  onLoaded?: () => void;
}

const ZOOM_OPTIONS: Array<{ value: PreviewZoom; label: string }> = [
  { value: "fit", label: "适应" },
  { value: 1, label: "1×" },
  { value: 2, label: "2×" },
  { value: 4, label: "4×" },
  { value: 8, label: "8×" },
];

const BASE_FPS_OPTIONS = [4, 8, 12, 16, 24];
const SPRITE_META_CANDIDATES = ["animation.json", "aseprite.json"] as const;

export const ImagePreviewStage: React.FC<ImagePreviewStageProps> = ({
  imagePath,
  imageUrl,
  projectId,
  alt,
  siblingFiles,
  darkStage = false,
  onLoaded,
}) => {
  const imgRef = useRef<HTMLImageElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const probeSeqRef = useRef(0);
  const onLoadedRef = useRef(onLoaded);
  onLoadedRef.current = onLoaded;

  const [loaded, setLoaded] = useState(false);
  const [naturalSize, setNaturalSize] = useState<{ w: number; h: number } | null>(null);
  const [zoom, setZoom] = useState<PreviewZoom>("fit");
  const [pixelated, setPixelated] = useState(false);
  const [checkerboard, setCheckerboard] = useState(false);

  const [animMeta, setAnimMeta] = useState<SpriteAnimationMeta | null>(null);
  const [viewMode, setViewMode] = useState<"sheet" | "animate">("sheet");
  const [playing, setPlaying] = useState(true);
  const [frameIdx, setFrameIdx] = useState(0);
  const [fps, setFps] = useState(8);
  const [showAnchor, setShowAnchor] = useState(false);

  const siblingKey = useMemo(() => {
    if (!siblingFiles) return "";
    const hits = siblingFiles.filter((n) => {
      const low = String(n || "").toLowerCase();
      return low === "animation.json" || low === "aseprite.json";
    });
    return hits.sort().join("|");
  }, [siblingFiles]);

  // Reset per-image visual state cleanly when switching target path
  useEffect(() => {
    setLoaded(false);
    setNaturalSize(null);
    setZoom("fit");
    setPixelated(false);
    setCheckerboard(false);
    setAnimMeta(null);
    setViewMode("sheet");
    setPlaying(true);
    setFrameIdx(0);
    setShowAnchor(false);
  }, [imagePath, imageUrl]);

  // Probe sibling animation.json / aseprite.json cleanly without 404 console spam
  useEffect(() => {
    const seq = ++probeSeqRef.current;
    const base = basenameOf(imagePath);
    const low = base.toLowerCase();
    if (!projectId || !imagePath || !(low.endsWith(".png") || low.endsWith(".webp") || low.endsWith(".gif"))) {
      setAnimMeta(null);
      return;
    }

    let cancelled = false;
    const run = async () => {
      try {
        let candidates: string[] = [];
        if (siblingFiles !== undefined) {
          const lowerMap = new Map<string, string>();
          for (const name of siblingFiles) {
            lowerMap.set(String(name || "").toLowerCase(), String(name || ""));
          }
          for (const target of SPRITE_META_CANDIDATES) {
            const actual = lowerMap.get(target);
            if (actual) candidates.push(actual);
          }
        } else {
          const dir = parentDirOf(imagePath);
          const listed = await api.listFiles(dir, projectId);
          if (cancelled || probeSeqRef.current !== seq) return;
          const lowerMap = new Map<string, string>();
          for (const item of listed.items || []) {
            if (!item.isDir) {
              lowerMap.set(String(item.name || "").toLowerCase(), String(item.name || ""));
            }
          }
          for (const target of SPRITE_META_CANDIDATES) {
            const actual = lowerMap.get(target);
            if (actual) candidates.push(actual);
          }
        }

        for (const metaName of candidates) {
          if (cancelled || probeSeqRef.current !== seq) return;
          const metaPath = joinSiblingPath(imagePath, metaName);
          const res = await api.readFile(metaPath, projectId);
          if (cancelled || probeSeqRef.current !== seq) return;
          let parsedJson: unknown;
          try {
            parsedJson = JSON.parse(res.content);
          } catch {
            continue;
          }
          const meta = parseSpriteAnimationMeta(parsedJson, base);
          if (meta) {
            setAnimMeta(meta);
            setFps(meta.fps);
            setFrameIdx(0);
            if (meta.frames.length > 1) {
              setViewMode("animate");
              setPlaying(true);
              setCheckerboard(true);
              const first = meta.frames[0];
              const auto = autoPixelZoom(first.w, first.h);
              setPixelated(auto.pixelated);
              setZoom(auto.zoom);
            }
            return;
          }
        }
        if (!cancelled && probeSeqRef.current === seq) {
          setAnimMeta(null);
        }
      } catch {
        if (!cancelled && probeSeqRef.current === seq) {
          setAnimMeta(null);
        }
      }
    };

    void run();
    return () => {
      cancelled = true;
    };
  }, [imagePath, projectId, siblingKey, siblingFiles !== undefined]);

  // Animation ticker
  useEffect(() => {
    if (viewMode !== "animate" || !playing || !animMeta || animMeta.frames.length <= 1) {
      return;
    }
    const intervalMs = Math.max(16, Math.round(1000 / Math.max(1, fps)));
    const timer = window.setInterval(() => {
      setFrameIdx((prev) => {
        const next = prev + 1;
        if (next < animMeta.frames.length) return next;
        return animMeta.loop ? 0 : animMeta.frames.length - 1;
      });
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [viewMode, playing, animMeta, fps]);

  const currentFrame = animMeta && animMeta.frames.length > 0 ? animMeta.frames[frameIdx % animMeta.frames.length] : null;

  // Draw active frame onto <canvas>
  useEffect(() => {
    if (viewMode !== "animate" || !currentFrame || !loaded) return;
    const canvas = canvasRef.current;
    const img = imgRef.current;
    if (!canvas || !img) return;
    if (canvas.width !== currentFrame.w) canvas.width = currentFrame.w;
    if (canvas.height !== currentFrame.h) canvas.height = currentFrame.h;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.imageSmoothingEnabled = !pixelated;
    ctx.clearRect(0, 0, currentFrame.w, currentFrame.h);
    try {
      ctx.drawImage(
        img,
        currentFrame.x,
        currentFrame.y,
        currentFrame.w,
        currentFrame.h,
        0,
        0,
        currentFrame.w,
        currentFrame.h
      );
    } catch {
      // Ignore transient drawImage errors if source dimensions are still settling
    }
  }, [viewMode, currentFrame, loaded, pixelated]);

  const handleImgLoad = (e: React.SyntheticEvent<HTMLImageElement>) => {
    const el = e.currentTarget;
    const nw = el.naturalWidth || 0;
    const nh = el.naturalHeight || 0;
    setLoaded(true);
    if (nw > 0 && nh > 0) {
      setNaturalSize({ w: nw, h: nh });
      // Auto-enable crisp pixel art zoom for small sprites/tiles when not overridden by animation metadata
      if (!animMeta) {
        const auto = autoPixelZoom(nw, nh);
        if (auto.pixelated) {
          setPixelated(true);
          setZoom(auto.zoom);
          setCheckerboard(true);
        }
      }
    }
    onLoadedRef.current?.();
  };

  const handleImgError = () => {
    setLoaded(true);
    onLoadedRef.current?.();
  };

  const fpsOptions = useMemo(() => {
    const set = new Set<number>(BASE_FPS_OPTIONS);
    if (animMeta?.fps) set.add(animMeta.fps);
    return Array.from(set).sort((a, b) => a - b);
  }, [animMeta?.fps]);

  const canvasScale = zoom === "fit" ? (currentFrame ? (autoPixelZoom(currentFrame.w, currentFrame.h).zoom === "fit" ? 1 : (autoPixelZoom(currentFrame.w, currentFrame.h).zoom as number)) : 4) : zoom;
  const imgDisplayStyle: React.CSSProperties =
    zoom === "fit" || !naturalSize
      ? {
          maxWidth: "100%",
          maxHeight: "100%",
          objectFit: "contain",
          imageRendering: pixelated ? "pixelated" : "auto",
          borderRadius: 6,
          border: "1px solid var(--border)",
          cursor: "zoom-in",
        }
      : {
          width: Math.max(1, Math.round(naturalSize.w * zoom)),
          height: Math.max(1, Math.round(naturalSize.h * zoom)),
          maxWidth: "none",
          maxHeight: "none",
          imageRendering: pixelated ? "pixelated" : "auto",
          borderRadius: 6,
          border: "1px solid var(--border)",
          cursor: "zoom-out",
        };

  return (
    <div className={`img-preview-stage ${darkStage ? "is-dark" : ""}`}>
      <div className="img-preview-bar" role="toolbar" aria-label="图片预览控制">
        {naturalSize && (
          <span className="img-preview-meta" data-testid="img-preview-dims">
            {naturalSize.w}×{naturalSize.h}
            {animMeta ? ` · ${animMeta.frames.length} 帧` : ""}
          </span>
        )}

        {animMeta && animMeta.frames.length > 0 && (
          <>
            <span className="img-preview-sep" />
            <div className="img-preview-group">
              <button
                type="button"
                className="img-preview-pill"
                aria-pressed={viewMode === "sheet"}
                onClick={() => setViewMode("sheet")}
                title="查看完整精灵表原图"
              >
                <ImageIcon size={11} /> 整张图
              </button>
              <button
                type="button"
                className="img-preview-pill"
                aria-pressed={viewMode === "animate"}
                onClick={() => setViewMode("animate")}
                title="按 animation.json 切帧播放动画"
              >
                <Film size={11} /> 播动画
              </button>
            </div>
          </>
        )}

        <span className="img-preview-sep" />
        <div className="img-preview-group" aria-label="缩放倍数">
          {ZOOM_OPTIONS.map((opt) => (
            <button
              key={String(opt.value)}
              type="button"
              className="img-preview-pill"
              aria-pressed={zoom === opt.value}
              onClick={() => setZoom(opt.value)}
            >
              {opt.label}
            </button>
          ))}
        </div>

        <span className="img-preview-sep" />
        <div className="img-preview-group">
          <button
            type="button"
            className="img-preview-pill"
            aria-pressed={pixelated}
            onClick={() => setPixelated((p) => !p)}
            title="像素近邻缩放（放大不发糊）"
          >
            <Sparkles size={11} /> 像素锐利
          </button>
          <button
            type="button"
            className="img-preview-pill"
            aria-pressed={checkerboard}
            onClick={() => setCheckerboard((c) => !c)}
            title="显示透明通道棋盘格"
          >
            <Grid size={11} /> 棋盘格
          </button>
        </div>

        {viewMode === "animate" && animMeta && currentFrame && (
          <>
            <span className="img-preview-sep" />
            <div className="img-preview-group" data-testid="sprite-anim-controls">
              <button
                type="button"
                className="img-preview-pill"
                onClick={() => setPlaying((p) => !p)}
                title={playing ? "暂停播放" : "继续播放"}
              >
                {playing ? <Pause size={11} /> : <Play size={11} />}
                {playing ? "暂停" : "播放"}
              </button>
              <button
                type="button"
                className="img-preview-pill"
                aria-label="上一帧"
                title="上一帧"
                onClick={() => {
                  setPlaying(false);
                  setFrameIdx((prev) => (prev - 1 + animMeta.frames.length) % animMeta.frames.length);
                }}
              >
                <ChevronLeft size={11} />
              </button>
              <span className="img-preview-meta" data-testid="sprite-frame-label">
                {(frameIdx % animMeta.frames.length) + 1}/{animMeta.frames.length} · {currentFrame.name}
              </span>
              <button
                type="button"
                className="img-preview-pill"
                aria-label="下一帧"
                title="下一帧"
                onClick={() => {
                  setPlaying(false);
                  setFrameIdx((prev) => (prev + 1) % animMeta.frames.length);
                }}
              >
                <ChevronRight size={11} />
              </button>
              <select
                aria-label="播放帧率"
                className="img-preview-select"
                value={fps}
                onChange={(e) => setFps(Number(e.target.value) || animMeta.fps)}
              >
                {fpsOptions.map((v) => (
                  <option key={v} value={v}>
                    {v} FPS
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="img-preview-pill"
                aria-pressed={showAnchor}
                onClick={() => setShowAnchor((a) => !a)}
                title={`显示锚点 (${animMeta.anchor.name}: ${animMeta.anchor.u}, ${animMeta.anchor.v})`}
              >
                <Crosshair size={11} /> 锚点
              </button>
            </div>
          </>
        )}
      </div>

      <div
        className={`img-preview-viewport ${checkerboard ? "checkerboard" : ""}`}
        data-testid="img-preview-viewport"
      >
        <img
          ref={imgRef}
          key={imageUrl}
          src={imageUrl}
          alt={alt}
          decoding="async"
          onLoad={handleImgLoad}
          onError={handleImgError}
          onClick={() => {
            if (viewMode !== "sheet") return;
            setZoom((z) => (z === "fit" ? 2 : "fit"));
          }}
          title={zoom === "fit" ? "点击放大 2×" : "点击恢复适应窗口"}
          style={
            viewMode === "animate"
              ? { position: "absolute", width: 1, height: 1, opacity: 0, pointerEvents: "none" }
              : { ...imgDisplayStyle, opacity: loaded ? 1 : 0 }
          }
        />

        {viewMode === "animate" && animMeta && currentFrame && (
          <div
            className="img-preview-frame-wrap"
            style={{
              width: Math.max(1, Math.round(currentFrame.w * canvasScale)),
              height: Math.max(1, Math.round(currentFrame.h * canvasScale)),
            }}
          >
            <canvas
              ref={canvasRef}
              data-testid="sprite-anim-canvas"
              width={currentFrame.w}
              height={currentFrame.h}
              style={{
                width: "100%",
                height: "100%",
                imageRendering: pixelated ? "pixelated" : "auto",
                display: "block",
              }}
            />
            {showAnchor && (
              <svg
                className="img-preview-anchor-svg"
                viewBox="0 0 100 100"
                preserveAspectRatio="none"
                data-testid="sprite-anchor-overlay"
              >
                <line
                  x1={animMeta.anchor.u * 100}
                  y1={0}
                  x2={animMeta.anchor.u * 100}
                  y2={100}
                  stroke="#38bdf8"
                  strokeWidth="1"
                  strokeDasharray="3 2"
                  vectorEffect="non-scaling-stroke"
                />
                <line
                  x1={0}
                  y1={animMeta.anchor.v * 100}
                  x2={100}
                  y2={animMeta.anchor.v * 100}
                  stroke="#38bdf8"
                  strokeWidth="1"
                  strokeDasharray="3 2"
                  vectorEffect="non-scaling-stroke"
                />
                <circle
                  cx={animMeta.anchor.u * 100}
                  cy={animMeta.anchor.v * 100}
                  r="3"
                  fill="#38bdf8"
                  stroke="#090a0d"
                  strokeWidth="1"
                  vectorEffect="non-scaling-stroke"
                />
              </svg>
            )}
          </div>
        )}
      </div>
    </div>
  );
};
