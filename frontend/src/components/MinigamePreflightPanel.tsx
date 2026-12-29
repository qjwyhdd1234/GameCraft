import React, { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  HardDrive,
  Loader2,
  PackageCheck,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  Wrench,
} from "lucide-react";
import { getAuthHeaders } from "../api";
import "./Stage3Panels.css";

export type MinigamePlatform = "mini_wx" | "mini_tt";

export interface MinigameTopFile {
  path: string;
  bytes: number;
  kb: number;
  category: string;
  suggestion?: string;
}

export interface MinigameBlocker {
  code?: string;
  message?: string;
  file?: string;
  line?: number;
}

export interface MinigameAuditResponse {
  ok: boolean;
  platform: MinigamePlatform;
  platformLabel: string;
  auditSource: "exported_bundle" | "source_estimate";
  bundleRelPath?: string;
  budget: {
    mainBytes: number;
    mainLimitBytes: number;
    mainUsagePct: number;
    totalBytes: number;
    totalLimitBytes: number;
    totalUsagePct: number;
    status: "ok" | "warning" | "over_budget";
  };
  categories: {
    scripts: number;
    images: number;
    audio: number;
    data: number;
    other: number;
  };
  fileCount: number;
  topFiles: MinigameTopFile[];
  compatibility: {
    portable: boolean;
    blockerCount: number;
    blockers: MinigameBlocker[];
  };
  devtools: {
    installed: boolean;
    version?: string;
    layoutOk?: boolean;
    missingFiles?: string[];
  };
  recommendations?: string[];
  error?: string;
  detail?: string;
}

interface Props {
  projectId: string;
  refreshTick: number;
  onToast: (msg: string) => void;
  onSendPrompt?: (text: string) => void;
}

const PLATFORM_OPTIONS: Array<{ id: MinigamePlatform; label: string }> = [
  { id: "mini_wx", label: "微信小游戏" },
  { id: "mini_tt", label: "抖音小游戏" },
];

const CATEGORY_META: Array<{
  key: keyof MinigameAuditResponse["categories"];
  label: string;
}> = [
  { key: "scripts", label: "脚本" },
  { key: "images", label: "图片" },
  { key: "audio", label: "音频" },
  { key: "data", label: "数据" },
  { key: "other", label: "其他" },
];

function fmtBytes(bytes: number | undefined | null): string {
  const n = typeof bytes === "number" && Number.isFinite(bytes) ? bytes : 0;
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  if (n >= 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${Math.round(n)} B`;
}

function resolveBudgetStatus(
  budget: MinigameAuditResponse["budget"]
): "ok" | "warning" | "over_budget" {
  if (
    budget.status === "ok" ||
    budget.status === "warning" ||
    budget.status === "over_budget"
  ) {
    return budget.status;
  }
  if (budget.mainUsagePct > 100) return "over_budget";
  if (budget.mainUsagePct >= 80) return "warning";
  return "ok";
}

export const MinigamePreflightPanel: React.FC<Props> = ({
  projectId,
  refreshTick,
  onToast,
  onSendPrompt,
}) => {
  const [expanded, setExpanded] = useState(false);
  const [platform, setPlatform] = useState<MinigamePlatform>("mini_wx");
  const [audit, setAudit] = useState<MinigameAuditResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [exportBlockers, setExportBlockers] = useState<MinigameBlocker[]>([]);
  const seqRef = useRef(0);

  const loadAudit = async (targetPlatform: MinigamePlatform = platform) => {
    if (!projectId) {
      setAudit(null);
      setErrorMsg("");
      return;
    }
    const seq = ++seqRef.current;
    setLoading(true);
    setErrorMsg("");
    try {
      const res = await fetch(
        `/api/stage3/minigame/audit?project_id=${encodeURIComponent(projectId)}&platform=${encodeURIComponent(targetPlatform)}`,
        { headers: getAuthHeaders() }
      );
      let data: MinigameAuditResponse | null = null;
      try {
        data = (await res.json()) as MinigameAuditResponse;
      } catch {
        data = null;
      }
      if (seqRef.current !== seq) return;
      if (!res.ok || !data || data.ok === false) {
        setAudit(null);
        setErrorMsg(
          data?.detail || data?.error || `小游戏体检加载失败（HTTP ${res.status}）`
        );
        return;
      }
      setAudit(data);
      setExportBlockers([]);
    } catch (err: any) {
      if (seqRef.current !== seq) return;
      setAudit(null);
      setErrorMsg(err?.message || "网络异常，体检加载失败");
    } finally {
      if (seqRef.current === seq) setLoading(false);
    }
  };

  useEffect(() => {
    if (!expanded) return;
    void loadAudit(platform);
    return () => {
      seqRef.current += 1;
    };
  }, [expanded, platform, projectId, refreshTick]);

  const handleExportAndAudit = async () => {
    if (!projectId) return;
    setExporting(true);
    setErrorMsg("");
    setExportBlockers([]);
    try {
      const res = await fetch("/api/stage3/minigame/export", {
        method: "POST",
        headers: getAuthHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ project_id: projectId, platform }),
      });
      let data: any = null;
      try {
        data = await res.json();
      } catch {
        data = null;
      }
      if (!res.ok || !data || data.ok === false) {
        const msg =
          data?.detail || data?.error || `小游戏导出失败（HTTP ${res.status}）`;
        setErrorMsg(msg);
        if (Array.isArray(data?.blockers)) setExportBlockers(data.blockers);
        if (data?.audit) setAudit(data.audit as MinigameAuditResponse);
        onToast(`导出失败：${msg}`);
        return;
      }
      if (data.audit) {
        setAudit(data.audit as MinigameAuditResponse);
      } else {
        await loadAudit(platform);
      }
      onToast(
        `已完成${platform === "mini_wx" ? "微信" : "抖音"}小游戏导出并刷新体检`
      );
    } catch (err: any) {
      const msg = err?.message || "导出请求失败";
      setErrorMsg(msg);
      onToast(`导出失败：${msg}`);
    } finally {
      setExporting(false);
    }
  };

  const handleAskAiFix = () => {
    if (!onSendPrompt) return;
    const pLabel =
      audit?.platformLabel ||
      (platform === "mini_wx" ? "微信小游戏" : "抖音小游戏");
    const parts: string[] = [
      `请针对当前工程的「${pLabel}（${platform}）」小游戏发版体检结果进行瘦身优化并修复兼容性阻塞项：`,
    ];
    if (audit?.budget) {
      parts.push(
        `- 首包体积：${fmtBytes(audit.budget.mainBytes)} / ${fmtBytes(audit.budget.mainLimitBytes)}（${audit.budget.mainUsagePct.toFixed(1)}%，状态：${resolveBudgetStatus(audit.budget)}，来源：${audit.auditSource === "exported_bundle" ? "已导出包体" : "源码预估"}）`
      );
    }
    if (audit?.topFiles && audit.topFiles.length > 0) {
      const topSummary = audit.topFiles
        .slice(0, 5)
        .map(
          (f) =>
            `${f.path} (${f.kb.toFixed(1)}KB${f.suggestion ? `，建议：${f.suggestion}` : ""})`
        )
        .join("；");
      parts.push(`- 体积最大文件：${topSummary}`);
    }
    const allBlockers =
      audit?.compatibility?.blockers?.length
        ? audit.compatibility.blockers
        : exportBlockers;
    if (allBlockers.length > 0) {
      const blockerSummary = allBlockers
        .slice(0, 6)
        .map((b) => {
          const loc = b.file ? ` @ ${b.file}${b.line ? `:${b.line}` : ""}` : "";
          return `${b.code ? `[${b.code}] ` : ""}${b.message || "兼容性阻塞"}${loc}`;
        })
        .join("；");
      parts.push(`- 兼容性阻塞项（${allBlockers.length}）：${blockerSummary}`);
    }
    parts.push("完成后请重新导出并复跑体检确认首包达标且无阻塞项。");
    onSendPrompt(parts.join("\n"));
  };

  const budgetStatus = audit ? resolveBudgetStatus(audit.budget) : null;
  const barWidthPct = audit
    ? Math.max(0, Math.min(100, audit.budget.mainUsagePct))
    : 0;
  const catTotal = audit
    ? CATEGORY_META.reduce(
        (acc, c) => acc + Math.max(0, audit.categories?.[c.key] || 0),
        0
      )
    : 0;
  const blockers =
    audit?.compatibility?.blockers && audit.compatibility.blockers.length > 0
      ? audit.compatibility.blockers
      : exportBlockers;
  const blockerCount = audit?.compatibility?.blockerCount ?? blockers.length;

  return (
    <div className="wf-card s3-mg-card" data-testid="minigame-preflight-panel">
      <button
        type="button"
        className="s3-mg-toggle"
        aria-expanded={expanded}
        onClick={() => setExpanded((v) => !v)}
        data-testid="minigame-toggle-btn"
      >
        {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        <PackageCheck size={13} color="var(--accent)" />
        <span>小游戏发版体检（微信 / 抖音 4MB 首包）</span>
        <span className="s3-mg-toggle-meta">
          {budgetStatus === "ok" && (
            <span className="s3-badge ok mono">
              {audit!.budget.mainUsagePct.toFixed(1)}%
            </span>
          )}
          {budgetStatus === "warning" && (
            <span className="s3-badge warn mono">
              {audit!.budget.mainUsagePct.toFixed(1)}%
            </span>
          )}
          {budgetStatus === "over_budget" && (
            <span className="s3-badge danger mono">
              超限 {audit!.budget.mainUsagePct.toFixed(1)}%
            </span>
          )}
          {!expanded && <span>点击展开</span>}
        </span>
      </button>

      {expanded && (
        <div className="s3-mg-body" data-testid="minigame-preflight-body">
          <div className="s3-mg-toolbar">
            <div className="s3-mg-tabs" role="tablist" aria-label="小游戏目标平台">
              {PLATFORM_OPTIONS.map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  role="tab"
                  aria-selected={platform === opt.id}
                  className={`s3-mg-tab${platform === opt.id ? " active" : ""}`}
                  onClick={() => setPlatform(opt.id)}
                  data-testid={`minigame-platform-${opt.id}`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
            <button
              type="button"
              className="btn btn-ghost btn-icon sm"
              onClick={() => void loadAudit(platform)}
              disabled={loading || !projectId}
              title="刷新体检"
              aria-label="刷新小游戏体检"
            >
              <RefreshCw size={12} className={loading ? "spin" : ""} />
            </button>
          </div>

          {errorMsg && (
            <div className="s3-alert error" role="alert" data-testid="minigame-error">
              <div className="s3-alert-row">
                <AlertTriangle size={12} />
                <span>{errorMsg}</span>
              </div>
            </div>
          )}

          {loading && !audit ? (
            <div className="s3-mg-empty">
              <Loader2 size={12} className="spin" /> 正在体检小游戏首包与兼容性…
            </div>
          ) : !audit ? (
            <div className="s3-mg-empty">
              {projectId ? "暂无体检数据，可点击下方「导出并体检」生成包体报告。" : "请先选择工程。"}
            </div>
          ) : (
            <>
              {/* 4MB Main Budget Bar */}
              <div className="s3-mg-box">
                <div className="s3-mg-budget-top">
                  <div style={{ display: "inline-flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <HardDrive size={12} color="var(--ink-2)" />
                    <strong>4MB 主包体积</strong>
                    <span
                      className={`s3-badge ${
                        audit.auditSource === "exported_bundle" ? "accent" : ""
                      }`}
                      data-testid="minigame-audit-source"
                    >
                      {audit.auditSource === "exported_bundle" ? "已导出包体" : "源码预估"}
                    </span>
                  </div>
                  <span
                    className={`s3-badge mono ${
                      budgetStatus === "ok"
                        ? "ok"
                        : budgetStatus === "warning"
                          ? "warn"
                          : "danger"
                    }`}
                    data-testid="minigame-budget-badge"
                  >
                    {fmtBytes(audit.budget.mainBytes)} / {fmtBytes(audit.budget.mainLimitBytes)}（
                    {audit.budget.mainUsagePct.toFixed(1)}%）
                  </span>
                </div>

                <div
                  className="s3-mg-bar-track"
                  role="progressbar"
                  aria-label="4MB 主包体积占比"
                  aria-valuenow={Math.round(audit.budget.mainUsagePct)}
                  aria-valuemin={0}
                  aria-valuemax={100}
                >
                  <div
                    className={`s3-mg-bar-fill ${budgetStatus}`}
                    data-testid="minigame-budget-fill"
                    data-status={budgetStatus}
                    style={{ width: `${barWidthPct}%` }}
                  />
                </div>

                <div className="s3-mg-sub mono">
                  <span>
                    总包：{fmtBytes(audit.budget.totalBytes)} /{" "}
                    {fmtBytes(audit.budget.totalLimitBytes)}（
                    {audit.budget.totalUsagePct.toFixed(1)}%）
                  </span>
                  <span>文件数：{audit.fileCount}</span>
                </div>
              </div>

              {/* 5-Category Breakdown */}
              <div className="s3-mg-box" data-testid="minigame-categories">
                <div className="s3-mg-section-title">5 类资源体积分布</div>
                <div className="s3-mg-cat-bar">
                  {CATEGORY_META.map((cat) => {
                    const bytes = Math.max(0, audit.categories?.[cat.key] || 0);
                    const pct = catTotal > 0 ? (bytes / catTotal) * 100 : 0;
                    if (pct <= 0) return null;
                    return (
                      <div
                        key={cat.key}
                        className={`s3-mg-cat-seg ${cat.key}`}
                        style={{ width: `${pct}%` }}
                        title={`${cat.label}: ${fmtBytes(bytes)} (${pct.toFixed(1)}%)`}
                      />
                    );
                  })}
                </div>
                <div className="s3-mg-legend">
                  {CATEGORY_META.map((cat) => {
                    const bytes = Math.max(0, audit.categories?.[cat.key] || 0);
                    return (
                      <span key={cat.key} className="s3-mg-legend-item mono">
                        <span className={`s3-mg-dot ${cat.key}`} />
                        {cat.label} {fmtBytes(bytes)}
                      </span>
                    );
                  })}
                </div>
              </div>

              {/* Top Heavy Files */}
              {audit.topFiles && audit.topFiles.length > 0 && (
                <div className="s3-mg-box" data-testid="minigame-top-files">
                  <div className="s3-mg-section-title">
                    体积 Top 文件 ({audit.topFiles.length})
                  </div>
                  <div className="s3-mg-list">
                    {audit.topFiles.slice(0, 8).map((f) => (
                      <div key={f.path} className="s3-mg-file-row">
                        <div className="s3-mg-file-main">
                          <span className="s3-mg-file-path mono" title={f.path}>
                            {f.path}
                          </span>
                          <span className="s3-mg-file-meta mono">
                            <span className="s3-badge">{f.category}</span>
                            {f.kb.toFixed(1)} KB
                          </span>
                        </div>
                        {f.suggestion && (
                          <div className="s3-mg-file-tip">建议：{f.suggestion}</div>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Compatibility Blockers & DevTools */}
              <div className="s3-mg-box">
                <div className="s3-mg-section-title">
                  {blockerCount > 0 ? (
                    <ShieldAlert size={12} color="var(--pin)" />
                  ) : (
                    <CheckCircle2 size={12} color="var(--green)" />
                  )}
                  <span>兼容性检查</span>
                  <span
                    className={`s3-badge ${
                      blockerCount > 0 ? "danger" : "ok"
                    }`}
                    data-testid="minigame-compat-badge"
                  >
                    {blockerCount > 0 ? `${blockerCount} 个阻塞项` : "无阻塞"}
                  </span>
                </div>

                {blockers.length > 0 && (
                  <div className="s3-mg-list" data-testid="minigame-blockers">
                    {blockers.map((b, idx) => (
                      <div key={`${b.code || "blk"}-${idx}`} className="s3-mg-blocker">
                        <div className="s3-mg-blocker-head mono">
                          {b.code && <span>[{b.code}]</span>}
                          {b.file && (
                            <span>
                              {b.file}
                              {typeof b.line === "number" ? `:${b.line}` : ""}
                            </span>
                          )}
                        </div>
                        <div>{b.message || "检测到平台兼容性阻塞"}</div>
                      </div>
                    ))}
                  </div>
                )}

                <div
                  className="s3-mg-sub"
                  style={{ paddingTop: 2 }}
                  data-testid="minigame-devtools"
                >
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                    <Wrench size={11} />
                    本机开发者工具：
                    {audit.devtools?.installed ? (
                      <strong style={{ color: "var(--green)" }}>
                        已安装
                        {audit.devtools.version ? ` (${audit.devtools.version})` : ""}
                      </strong>
                    ) : (
                      <strong style={{ color: "var(--amber)" }}>未检测到</strong>
                    )}
                  </span>
                  {audit.devtools?.layoutOk === false && (
                    <span className="s3-badge warn">
                      缺失：{audit.devtools.missingFiles?.join(", ") || "工程配置文件"}
                    </span>
                  )}
                </div>
              </div>

              {audit.recommendations && audit.recommendations.length > 0 && (
                <div className="s3-mg-box">
                  <div className="s3-mg-section-title">优化建议</div>
                  <ul className="s3-mg-rec-list">
                    {audit.recommendations.map((rec, idx) => (
                      <li key={idx}>{rec}</li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          )}

          {/* Export blockers even when audit failed */}
          {!audit && exportBlockers.length > 0 && (
            <div className="s3-mg-list" data-testid="minigame-blockers">
              {exportBlockers.map((b, idx) => (
                <div key={`${b.code || "blk"}-${idx}`} className="s3-mg-blocker">
                  <div className="s3-mg-blocker-head mono">
                    {b.code && <span>[{b.code}]</span>}
                    {b.file && (
                      <span>
                        {b.file}
                        {typeof b.line === "number" ? `:${b.line}` : ""}
                      </span>
                    )}
                  </div>
                  <div>{b.message || "导出阻塞"}</div>
                </div>
              ))}
            </div>
          )}

          {/* Action Buttons */}
          <div className="s3-mg-actions">
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={handleExportAndAudit}
              disabled={exporting || !projectId}
              data-testid="minigame-export-btn"
            >
              {exporting ? (
                <Loader2 size={12} className="spin" />
              ) : (
                <PackageCheck size={12} />
              )}
              {exporting ? "导出体检中…" : "导出并体检"}
            </button>
            {onSendPrompt && (
              <button
                type="button"
                className="btn btn-sm"
                onClick={handleAskAiFix}
                disabled={!projectId}
                data-testid="minigame-ai-fix-btn"
              >
                <Sparkles size={12} />
                让 AI 瘦身 / 修复阻塞
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
