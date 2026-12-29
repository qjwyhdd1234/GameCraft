import React, { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  Loader2,
  Scissors,
  X,
} from "lucide-react";
import { getAuthHeaders } from "../api";
import "./Stage3Panels.css";

export type SpriteAnchor = "bottom_center" | "center" | "top_left";

export interface SpriteProcessExternalResponse {
  ok: boolean;
  assetId?: string;
  versionId?: string;
  revision?: number;
  title?: string;
  exportDir?: string;
  previewPath?: string;
  atlasPath?: string;
  animationJsonPath?: string;
  frameCount?: number;
  qa?: {
    passed?: boolean;
    warnings?: string[];
  };
  error?: string;
  detail?: string;
}

interface Props {
  projectId: string;
  sourcePath: string;
  onClose: () => void;
  onProcessed: (result: SpriteProcessExternalResponse) => void;
  onOpenResultPath?: (relPath: string) => void;
  onToast: (msg: string) => void;
}

function clampInt(raw: string, min: number, max: number, fallback: number): number {
  const n = Number.parseInt(raw, 10);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(min, Math.min(max, n));
}

export const SpritePostProcessModal: React.FC<Props> = ({
  projectId,
  sourcePath,
  onClose,
  onProcessed,
  onOpenResultPath,
  onToast,
}) => {
  const fileName = sourcePath.split("/").slice(-1)[0] || sourcePath;
  const stem = fileName.replace(/\.[^.]+$/, "");

  const [title, setTitle] = useState("");
  const [cols, setCols] = useState(1);
  const [rows, setRows] = useState(1);
  const [removeBackground, setRemoveBackground] = useState(true);
  const [bgTolerance, setBgTolerance] = useState(28);
  const [maxColors, setMaxColors] = useState(0);
  const [anchor, setAnchor] = useState<SpriteAnchor>("bottom_center");
  const [fps, setFps] = useState(8);
  const [exportAseprite, setExportAseprite] = useState(true);

  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [result, setResult] = useState<SpriteProcessExternalResponse | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!projectId || !sourcePath) {
      setErrorMsg("缺少工程 ID 或源图片路径");
      return;
    }

    const payload = {
      project_id: projectId,
      sourcePath,
      ...(title.trim() ? { title: title.trim() } : {}),
      cols: Math.max(1, Math.min(32, cols)),
      rows: Math.max(1, Math.min(32, rows)),
      removeBackground,
      bgTolerance: Math.max(0, Math.min(255, bgTolerance)),
      maxColors,
      anchor,
      fps: Math.max(1, Math.min(60, fps)),
      exportAseprite,
    };

    setSubmitting(true);
    setErrorMsg("");
    try {
      const res = await fetch("/api/stage2/sprite/process-external", {
        method: "POST",
        headers: getAuthHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify(payload),
      });
      let data: SpriteProcessExternalResponse | null = null;
      try {
        data = (await res.json()) as SpriteProcessExternalResponse;
      } catch {
        data = null;
      }

      if (!res.ok || !data || data.ok === false) {
        const msg =
          data?.detail ||
          data?.error ||
          `精灵后处理失败（HTTP ${res.status}）`;
        setErrorMsg(msg);
        onToast(`后处理失败：${msg}`);
        return;
      }

      setResult(data);
      onProcessed(data);
      onToast(
        `精灵打包完成：${data.frameCount ?? payload.cols * payload.rows} 帧` +
          (data.assetId ? `（${data.assetId}）` : "")
      );
    } catch (err: any) {
      const msg = err?.message || String(err) || "网络请求失败";
      setErrorMsg(msg);
      onToast(`后处理失败：${msg}`);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <section
      className="s3-sprite-panel"
      aria-label="外部图片精灵后处理"
      data-testid="sprite-post-process-modal"
    >
      <div className="s3-sprite-head">
        <div className="s3-sprite-title">
          <Scissors size={13} color="var(--accent)" />
          <span>去背 / 切帧打包</span>
          <span className="s3-sprite-source mono" title={sourcePath}>
            {fileName}
          </span>
        </div>
        <button
          type="button"
          className="btn btn-ghost btn-icon sm"
          onClick={onClose}
          title="关闭后处理面板"
          aria-label="关闭后处理面板"
        >
          <X size={12} />
        </button>
      </div>

      <form onSubmit={handleSubmit} style={{ display: "flex", flexDirection: "column", gap: 8 }}>
        <div className="s3-sprite-grid">
          <div className="s3-field">
            <label htmlFor="s3-sprite-title">资产标题（可选）</label>
            <input
              id="s3-sprite-title"
              type="text"
              className="s3-input"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder={stem || "自动命名"}
            />
          </div>

          <div className="s3-field">
            <label htmlFor="s3-sprite-cols">切帧列数 cols</label>
            <input
              id="s3-sprite-cols"
              type="number"
              min={1}
              max={32}
              className="s3-input mono"
              value={cols}
              onChange={(e) => setCols(clampInt(e.target.value, 1, 32, 1))}
            />
          </div>

          <div className="s3-field">
            <label htmlFor="s3-sprite-rows">切帧行数 rows</label>
            <input
              id="s3-sprite-rows"
              type="number"
              min={1}
              max={32}
              className="s3-input mono"
              value={rows}
              onChange={(e) => setRows(clampInt(e.target.value, 1, 32, 1))}
            />
          </div>

          <div className="s3-field">
            <label htmlFor="s3-sprite-tolerance">去背容差</label>
            <input
              id="s3-sprite-tolerance"
              type="number"
              min={0}
              max={255}
              className="s3-input mono"
              value={bgTolerance}
              disabled={!removeBackground}
              onChange={(e) => setBgTolerance(clampInt(e.target.value, 0, 255, 28))}
            />
          </div>

          <div className="s3-field">
            <label htmlFor="s3-sprite-colors">调色板量化</label>
            <select
              id="s3-sprite-colors"
              className="s3-select"
              value={maxColors}
              onChange={(e) => setMaxColors(clampInt(e.target.value, 0, 256, 0))}
            >
              <option value={0}>不量化(0)</option>
              <option value={16}>16色</option>
              <option value={32}>32色</option>
              <option value={64}>64色</option>
            </select>
          </div>

          <div className="s3-field">
            <label htmlFor="s3-sprite-anchor">统一锚点</label>
            <select
              id="s3-sprite-anchor"
              className="s3-select"
              value={anchor}
              onChange={(e) => setAnchor(e.target.value as SpriteAnchor)}
            >
              <option value="bottom_center">底中 bottom_center</option>
              <option value="center">正中 center</option>
              <option value="top_left">左上 top_left</option>
            </select>
          </div>

          <div className="s3-field">
            <label htmlFor="s3-sprite-fps">动画帧率 fps</label>
            <input
              id="s3-sprite-fps"
              type="number"
              min={1}
              max={60}
              className="s3-input mono"
              value={fps}
              onChange={(e) => setFps(clampInt(e.target.value, 1, 60, 8))}
            />
          </div>
        </div>

        <div className="s3-check-row">
          <label className="s3-check-label">
            <input
              type="checkbox"
              checked={removeBackground}
              onChange={(e) => setRemoveBackground(e.target.checked)}
            />
            <span>自动去背</span>
          </label>
          <label className="s3-check-label">
            <input
              type="checkbox"
              checked={exportAseprite}
              onChange={(e) => setExportAseprite(e.target.checked)}
            />
            <span>导出 aseprite.json</span>
          </label>
        </div>

        <div className="s3-sprite-actions">
          <span className="s3-sprite-hint mono">
            预计切片：{cols}×{rows} = {cols * rows} 帧
          </span>
          <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={onClose}
              disabled={submitting}
            >
              取消
            </button>
            <button
              type="submit"
              className="btn btn-primary btn-sm"
              disabled={submitting}
              data-testid="sprite-process-submit"
            >
              {submitting ? <Loader2 size={12} className="spin" /> : <Scissors size={12} />}
              {submitting ? "处理中…" : "开始打包"}
            </button>
          </div>
        </div>
      </form>

      {errorMsg && (
        <div className="s3-alert error" role="alert" data-testid="sprite-process-error">
          <div className="s3-alert-row">
            <AlertTriangle size={12} />
            <span>{errorMsg}</span>
          </div>
        </div>
      )}

      {result && (
        <div className="s3-alert success" data-testid="sprite-process-success">
          <div className="s3-alert-row">
            <CheckCircle2 size={12} color="var(--green)" />
            <strong>处理完成</strong>
            {typeof result.frameCount === "number" && (
              <span className="s3-badge ok mono">{result.frameCount} 帧</span>
            )}
            {typeof result.revision === "number" && (
              <span className="s3-badge mono">v{result.revision}</span>
            )}
            {result.qa?.passed === true && <span className="s3-badge ok">QA 通过</span>}
            {result.qa?.passed === false && <span className="s3-badge warn">QA 警告</span>}
          </div>

          {result.qa?.warnings && result.qa.warnings.length > 0 && (
            <div style={{ fontSize: 11, color: "var(--amber)" }}>
              {result.qa.warnings.join("；")}
            </div>
          )}

          <div className="s3-alert-row">
            {result.previewPath && (
              <button
                type="button"
                className="s3-link-btn mono"
                data-testid="sprite-jump-preview"
                onClick={() => onOpenResultPath?.(result.previewPath!)}
                title={result.previewPath}
              >
                <ExternalLink size={10} />
                查看预览图
              </button>
            )}
            {result.atlasPath && (
              <button
                type="button"
                className="s3-link-btn mono"
                data-testid="sprite-jump-atlas"
                onClick={() => onOpenResultPath?.(result.atlasPath!)}
                title={result.atlasPath}
              >
                <ExternalLink size={10} />
                查看图集
              </button>
            )}
            {result.animationJsonPath && (
              <button
                type="button"
                className="s3-link-btn mono"
                data-testid="sprite-jump-json"
                onClick={() => onOpenResultPath?.(result.animationJsonPath!)}
                title={result.animationJsonPath}
              >
                <ExternalLink size={10} />
                animation.json
              </button>
            )}
          </div>
        </div>
      )}
    </section>
  );
};
