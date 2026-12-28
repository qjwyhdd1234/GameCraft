import React, { useEffect, useRef, useState } from "react";
import { Box, Sparkles } from "lucide-react";
import { getAuthHeaders } from "../api";
import type { CanvasCreation } from "../types";

type EffectFrame = { timeSec: number; activeLayers: string[] };

function DraftCover({ projectId, entry }: { projectId: string; entry: CanvasCreation }) {
  const [src, setSrc] = useState("");
  const cover = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const node = cover.current;
    if (!node || !entry.count || entry.count > 256 || typeof IntersectionObserver === "undefined") return;
    const controller = new AbortController();
    const signal = controller.signal;
    const load = async () => {
      try {
        const params = new URLSearchParams({ project_id: projectId, version_id: entry.version });
        const res = await fetch("/api/workbench/assets/" + encodeURIComponent(entry.id) + "/canvas-geometry?" + params,
          { headers: getAuthHeaders(), signal });
        if (res.status !== 200 || signal.aborted) return;
        const snapshot = await res.json();
        if (signal.aborted || snapshot.projectId !== projectId || snapshot.draftId !== entry.id ||
            snapshot.versionId !== entry.version || snapshot.parts?.length !== entry.count) return;
        const { renderDraftThumbnail } = await import("./draftThumbnail");
        if (!signal.aborted) setSrc(renderDraftThumbnail(snapshot) || "");
      } catch {
        // Missing geometry or WebGL only affects the cover. The draft remains accessible.
      }
    };
    const observer = new IntersectionObserver(events => {
      if (!events.some(e => e.isIntersecting)) return;
      observer.disconnect();
      void load();
    });
    observer.observe(node);
    return () => { observer.disconnect(); controller.abort(); };
  }, [projectId, entry.id, entry.version, entry.count]);
  return <span ref={cover} style={{display: "grid", placeItems: "center"}}>
    {src ? <img width={200} height={98} src={src} alt="" data-testid="canvas-model-cover" /> : <Box size={34} />}
  </span>;
}

export function CreationCard({ projectId, entry, pos, onOpenDraft }: {
  projectId: string;
  entry: CanvasCreation;
  pos?: { x: number; y: number };
  onOpenDraft?: (draft: CanvasCreation) => void;
}) {
  const isModel = entry.kind === "model";
  const [loading, setLoading] = useState(false);
  const [frames, setFrames] = useState<EffectFrame[] | null>(null);
  const [error, setError] = useState("");
  const showTimeline = async () => {
    setLoading(true);
    setError("");
    try {
      const response = await fetch("/api/workbench/vfx/" + encodeURIComponent(entry.id) + "/timeline/preview?sample_count=24", {
        headers: getAuthHeaders(),
      });
      if (!response.ok) throw Error();
      const data = await response.json();
      if (!data.ok || data.vfxId !== entry.id || data.versionId !== entry.version ||
          !Array.isArray(data.frames) || !data.frames.every((f: EffectFrame) => Array.isArray(f.activeLayers))) throw Error();
      setFrames(data.frames);
    } catch {
      setError("特效已变化或无法读取，请刷新画布。");
    } finally {
      setLoading(false);
    }
  };
  return <article className="board-card" aria-label={entry.name}
    style={{position:"absolute", left:pos?.x, top:pos?.y, width:256}}
    onMouseDown={e => e.stopPropagation()} onDoubleClick={e => e.stopPropagation()}>
    <div className="board-card-drag" style={{cursor:"default"}}>
      <strong style={{overflow:"hidden",whiteSpace:"nowrap",textOverflow:"ellipsis",color:"var(--ink)"}}>{entry.name}</strong>
    </div>
    <button type="button" className="board-card-media"
      style={{color:"#bed1ff",border:0,flexDirection:"column",gap:10,fontSize:12}}
      disabled={loading || (isModel && !onOpenDraft)}
      onClick={() => isModel ? onOpenDraft?.(entry) : frames ? setFrames(null) : void showTimeline()}>
      {isModel ? <DraftCover key={projectId + entry.id + entry.version} projectId={projectId} entry={entry} /> : frames ? (
        <span style={{height:68,display:"flex",gap:3,alignItems:"end"}}>
          {frames.map((f, i) => <span key={i} title={f.timeSec + " 秒 · " + f.activeLayers.length + " 层"}
            style={{width:5,borderRadius:3,background:"currentColor",height:Math.max(2,68*f.activeLayers.length/Math.max(1,entry.count))}} />)}
        </span>
      ) : <Sparkles size={34} />}
      {error || (isModel ? "打开建模草稿" : loading ? "正在读取…" : frames ? "各时刻启用的图层数" : "查看特效时间轴")}
    </button>
    <div className="board-card-foot" style={{color:"var(--ink-2)",fontSize:12}}>
      {isModel ? entry.count + " 个部件" : entry.count + " 个图层"} · 已保存
    </div>
  </article>;
}
