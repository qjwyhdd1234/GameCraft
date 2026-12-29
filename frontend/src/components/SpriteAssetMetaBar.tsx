import React, { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  History,
  Sparkles,
  Undo2,
  XCircle,
} from "lucide-react";
import "./Stage2AssetsAudio.css";

export interface Stage2SpriteVersion {
  versionId: string;
  revision: number;
  savedAt?: string;
  label?: string;
}

export interface Stage2SpriteAsset {
  assetId: string;
  title: string;
  kind: string;
  versionId: string;
  revision: number;
  updatedAt?: string;
  exportDir?: string;
  previewPath?: string;
  outputPaths?: string[];
  qa?: Record<string, any> | string | null;
  versions: Stage2SpriteVersion[];
}

export interface Stage2SfxVersion {
  versionId: string;
  revision: number;
  createdAt?: string;
}

export interface Stage2SfxAsset {
  assetId: string;
  title: string;
  versionId: string;
  revision: number;
  updatedAt?: string;
  exportDir?: string;
  wavPaths?: string[];
  qaSummary?: Record<string, any> | string | null;
  versions: Stage2SfxVersion[];
}

export interface Stage2AssetsResponse {
  ok: boolean;
  projectId: string;
  sprites: Stage2SpriteAsset[];
  sfx: Stage2SfxAsset[];
}

export function normalizeStage2Path(raw?: string | null): string {
  if (!raw) return "";
  let p = String(raw).trim().replace(/\\/g, "/");
  while (p.startsWith("./")) p = p.slice(2);
  while (p.startsWith("/")) p = p.slice(1);
  return p.replace(/\/+$/, "");
}

function pathMatchesPrefix(targetPath: string, dirPrefix?: string | null): boolean {
  const dir = normalizeStage2Path(dirPrefix);
  if (!dir) return false;
  return targetPath === dir || targetPath.startsWith(`${dir}/`);
}

export function matchSpriteAsset(
  sprites: Stage2SpriteAsset[] | undefined,
  relPath: string
): Stage2SpriteAsset | null {
  if (!sprites || sprites.length === 0) return null;
  const target = normalizeStage2Path(relPath);
  if (!target) return null;

  for (const s of sprites) {
    if (normalizeStage2Path(s.previewPath) === target) return s;
    if (Array.isArray(s.outputPaths) && s.outputPaths.some((p) => normalizeStage2Path(p) === target)) {
      return s;
    }
  }
  for (const s of sprites) {
    if (pathMatchesPrefix(target, s.exportDir)) return s;
  }
  return null;
}

export function matchSfxAsset(
  sfxList: Stage2SfxAsset[] | undefined,
  relPath: string
): Stage2SfxAsset | null {
  if (!sfxList || sfxList.length === 0) return null;
  const target = normalizeStage2Path(relPath);
  if (!target) return null;

  for (const item of sfxList) {
    if (Array.isArray(item.wavPaths) && item.wavPaths.some((p) => normalizeStage2Path(p) === target)) {
      return item;
    }
  }
  for (const item of sfxList) {
    if (pathMatchesPrefix(target, item.exportDir)) return item;
  }
  return null;
}

export interface QaBadgeSummary {
  level: "pass" | "warn" | "fail" | "none";
  label: string;
}

export function summarizeQaStatus(qa: Record<string, any> | string | null | undefined): QaBadgeSummary {
  if (!qa) return { level: "none", label: "" };
  if (typeof qa === "string") {
    const lower = qa.toLowerCase();
    if (lower.includes("fail") || lower.includes("error")) return { level: "fail", label: qa };
    if (lower.includes("warn")) return { level: "warn", label: qa };
    return { level: "pass", label: qa };
  }
  const errors = Array.isArray(qa.errors) ? qa.errors : [];
  const warnings = Array.isArray(qa.warnings) ? qa.warnings : [];
  const statusStr = String(qa.status || "").toLowerCase();

  if (qa.ok === false || qa.passed === false || statusStr === "fail" || statusStr === "failed" || errors.length > 0) {
    const suffix = errors.length > 0 ? ` (${errors.length})` : "";
    return { level: "fail", label: `QA 异常${suffix}` };
  }
  if (statusStr === "warn" || statusStr === "warning" || warnings.length > 0) {
    const suffix = warnings.length > 0 ? ` (${warnings.length})` : "";
    return { level: "warn", label: `QA 警告${suffix}` };
  }
  if (qa.ok === true || qa.passed === true || statusStr === "pass" || statusStr === "passed" || statusStr === "ok") {
    return { level: "pass", label: "QA 通过" };
  }
  if (typeof qa.summary === "string" && qa.summary.trim()) {
    return { level: "pass", label: qa.summary.trim() };
  }
  return { level: "none", label: "" };
}

export function formatShortTime(raw?: string): string {
  if (!raw) return "";
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function QaStatusBadge({ qa, testId }: { qa: Record<string, any> | string | null | undefined; testId?: string }) {
  const summary = summarizeQaStatus(qa);
  if (summary.level === "none" || !summary.label) return null;
  const cls =
    summary.level === "pass"
      ? "is-qa-pass"
      : summary.level === "warn"
      ? "is-qa-warn"
      : "is-qa-fail";
  return (
    <span className={`stage2-badge ${cls}`} data-testid={testId || "stage2-qa-badge"}>
      {summary.level === "pass" && <CheckCircle2 size={11} />}
      {summary.level === "warn" && <AlertTriangle size={11} />}
      {summary.level === "fail" && <XCircle size={11} />}
      {summary.label}
    </span>
  );
}

interface Props {
  asset: Stage2SpriteAsset;
  filePath: string;
  onSendPrompt?: (text: string) => void;
}

export const SpriteAssetMetaBar: React.FC<Props> = ({ asset, filePath, onSendPrompt }) => {
  const [expanded, setExpanded] = useState(false);
  const versions = Array.isArray(asset.versions) ? asset.versions : [];

  const handleRefine = () => {
    if (!onSendPrompt) return;
    onSendPrompt(
      `请原地精修 2D 精灵资产「${asset.title}」（assetId: ${asset.assetId}，当前版本 v${asset.revision}，文件：${filePath}），保留现有风格与尺寸规范并提升细节质量。`
    );
  };

  const handleRevert = () => {
    if (!onSendPrompt) return;
    onSendPrompt(
      `请撤回 2D 精灵资产「${asset.title}」（assetId: ${asset.assetId}，当前版本 v${asset.revision}，文件：${filePath}）的最近一次修改，恢复到上一版本。`
    );
  };

  return (
    <div className="stage2-asset-bar" data-testid="sprite-asset-meta-bar">
      <div className="stage2-asset-bar-row">
        <div className="stage2-asset-info">
          <span className="stage2-asset-title" title={asset.title}>
            {asset.title}
          </span>
          {asset.kind && (
            <span className="stage2-badge is-kind" data-testid="sprite-kind-badge">
              {asset.kind}
            </span>
          )}
          <span className="stage2-badge is-version" data-testid="sprite-version-badge">
            v{asset.revision}
          </span>
          <QaStatusBadge qa={asset.qa} testId="sprite-qa-badge" />
        </div>

        <div className="stage2-asset-actions">
          <button
            type="button"
            className="stage2-action-btn"
            aria-expanded={expanded}
            data-testid="sprite-history-toggle"
            onClick={() => setExpanded((v) => !v)}
          >
            <History size={12} />
            版本历史 ({versions.length})
            {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
          </button>

          {onSendPrompt && (
            <>
              <button
                type="button"
                className="stage2-action-btn is-primary"
                data-testid="sprite-refine-btn"
                onClick={handleRefine}
              >
                <Sparkles size={12} /> 原地精修
              </button>
              <button
                type="button"
                className="stage2-action-btn"
                data-testid="sprite-revert-btn"
                onClick={handleRevert}
              >
                <Undo2 size={12} /> 撤回修改
              </button>
            </>
          )}
        </div>
      </div>

      {expanded && (
        <div className="stage2-history-list" data-testid="sprite-history-list">
          {versions.length === 0 ? (
            <div className="stage2-history-item">暂无版本记录</div>
          ) : (
            versions.map((ver) => {
              const isCurrent = ver.versionId === asset.versionId || ver.revision === asset.revision;
              return (
                <div
                  key={`${ver.versionId}-${ver.revision}`}
                  className={`stage2-history-item ${isCurrent ? "is-current" : ""}`}
                >
                  <span className="stage2-history-ver">v{ver.revision}</span>
                  <span className="stage2-history-id">{ver.versionId}</span>
                  <span className="stage2-history-label">{ver.label || (isCurrent ? "当前版本" : "历史快照")}</span>
                  {ver.savedAt && <span className="stage2-history-time">{formatShortTime(ver.savedAt)}</span>}
                </div>
              );
            })
          )}
        </div>
      )}
    </div>
  );
};
