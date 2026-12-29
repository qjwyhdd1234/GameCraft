import React, { useEffect, useRef, useState } from "react";
import {
  Archive,
  BarChart3,
  History,
  Loader2,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  Square,
} from "lucide-react";
import { api, CancelableOp, isAbortError } from "../api";
import type { AgentUsageLedgerResponse, SessionWorkflowState } from "../types";
import { ProgressLedgerPanel } from "./ProgressLedgerPanel";
import { MinigamePreflightPanel } from "./MinigamePreflightPanel";
import { EnvironmentHealthPanel } from "./EnvironmentHealthPanel";

type UsageScope = "session" | "project" | "global";

const UNREPORTED = "未报告";

function isFiniteNum(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

function fmtTokens(v: number | null | undefined, emptyText = UNREPORTED): string {
  if (!isFiniteNum(v)) return emptyText;
  return Math.round(v).toLocaleString("en-US");
}

function fmtUsd(v: number | null | undefined, emptyText = UNREPORTED): string {
  if (!isFiniteNum(v)) return emptyText;
  if (v === 0) return "$0.0000";
  return v > 0 && v < 0.001 ? `$${v.toFixed(6)}` : `$${v.toFixed(4)}`;
}

function fmtPct(v: number | null | undefined, emptyText = UNREPORTED): string {
  if (!isFiniteNum(v)) return emptyText;
  return `${v.toFixed(1)}%`;
}

function fmtRatePct(v: number | null | undefined, emptyText = UNREPORTED): string {
  if (!isFiniteNum(v)) return emptyText;
  return `${(v * 100).toFixed(1)}%`;
}

function fmtSec(v: number | null | undefined, emptyText = UNREPORTED): string {
  if (!isFiniteNum(v)) return emptyText;
  return `${v.toFixed(2)}s`;
}

function fmtCount(v: number | null | undefined, emptyText = UNREPORTED): string {
  if (!isFiniteNum(v)) return emptyText;
  return String(Math.round(v));
}

const SCOPE_LABELS: Array<{ id: UsageScope; label: string }> = [
  { id: "session", label: "当前会话" },
  { id: "project", label: "当前工程" },
  { id: "global", label: "全局" },
];

interface Props {
  projectId: string;
  sessionId: string;
  refreshTick: number;
  onToast: (msg: string) => void;
  onRefreshDiff?: () => void;
  onSendPrompt?: (text: string) => void;
}

export const WorkflowRunDrawer: React.FC<Props> = ({
  projectId,
  sessionId,
  refreshTick,
  onToast,
  onRefreshDiff,
  onSendPrompt,
}) => {
  const [state, setState] = useState<SessionWorkflowState | null>(null);
  const [loading, setLoading] = useState(false);
  const [busyAction, setBusyAction] = useState("");
  const [usageScope, setUsageScope] = useState<UsageScope>(() =>
    sessionId ? "session" : projectId ? "project" : "global"
  );
  const [usage, setUsage] = useState<AgentUsageLedgerResponse | null>(null);
  const [usageLoading, setUsageLoading] = useState(false);
  const [usageError, setUsageError] = useState("");
  const loadSeqRef = useRef(0);
  const usageLoadSeqRef = useRef(0);
  const opRef = useRef<CancelableOp | null>(null);

  useEffect(() => () => opRef.current?.cancel(), []);

  const handleStopBusy = () => {
    opRef.current?.cancel();
    opRef.current = null;
    setBusyAction("");
    onToast("已手动停止当前操作");
  };

  const load = async () => {
    if (!sessionId) return;
    const seq = ++loadSeqRef.current;
    setLoading(true);
    try {
      const res = await api.getSessionWorkflow(sessionId);
      if (loadSeqRef.current !== seq) return;
      setState(res);
    } catch {
      if (loadSeqRef.current === seq) setState(null);
    } finally {
      if (loadSeqRef.current === seq) setLoading(false);
    }
  };

  const loadUsage = async (scope: UsageScope = usageScope) => {
    if (typeof api.getAgentUsageLedger !== "function") return;
    const seq = ++usageLoadSeqRef.current;
    const opts: { limit: number; projectId?: string; sessionId?: string } = { limit: 50 };
    if (scope === "session" && sessionId) {
      opts.sessionId = sessionId;
    } else if (scope === "project" && projectId) {
      opts.projectId = projectId;
    }
    setUsageLoading(true);
    setUsageError("");
    try {
      const res = await api.getAgentUsageLedger(opts);
      if (usageLoadSeqRef.current !== seq) return;
      if (res && res.ok !== false && res.summary) {
        setUsage(res);
      } else {
        setUsage(null);
        setUsageError("账本统计暂不可用");
      }
    } catch {
      if (usageLoadSeqRef.current !== seq) return;
      setUsage(null);
      setUsageError("统计加载失败，已跳过（不影响其余面板）");
    } finally {
      if (usageLoadSeqRef.current === seq) setUsageLoading(false);
    }
  };

  useEffect(() => {
    load();
    return () => {
      loadSeqRef.current += 1;
    };
  }, [sessionId, refreshTick]);

  useEffect(() => {
    loadUsage(usageScope);
    return () => {
      usageLoadSeqRef.current += 1;
    };
  }, [usageScope, projectId, sessionId, refreshTick]);

  const handleCompact = async () => {
    if (!sessionId) return;
    opRef.current?.cancel();
    const op = new CancelableOp("压缩运行记忆");
    opRef.current = op;
    setBusyAction("compact");
    try {
      const { memory } = await api.compactSession(sessionId, op.control);
      if (op.cancelled) return;
      await load();
      onToast(memory.compactedNow ? "已整理早期对话，原始消息仍保留" : "暂无需要整理的早期对话");
    } catch (e: any) {
      if (op.cancelled || isAbortError(e)) return;
      onToast(`压缩失败：${e?.message || String(e)}`);
    } finally {
      if (opRef.current === op) opRef.current = null;
      if (!op.cancelled) setBusyAction("");
    }
  };

  const handleCreateCp = async () => {
    if (!projectId) return;
    opRef.current?.cancel();
    const op = new CancelableOp("新建存档点");
    opRef.current = op;
    setBusyAction("cp");
    try {
      const res = await api.createCheckpoint(
        {
          project_id: projectId,
          session_id: sessionId,
          label: `手动存档点 · ${new Date().toLocaleTimeString()}`,
          save_studio: true,
        },
        op.control
      );
      if (op.cancelled) return;
      await load();
      onToast(`已创建存档点 ${res.checkpoint.id}`);
    } catch (e: any) {
      if (op.cancelled || isAbortError(e)) return;
      onToast(`创建存档点失败：${e?.message || String(e)}`);
    } finally {
      if (opRef.current === op) opRef.current = null;
      if (!op.cancelled) setBusyAction("");
    }
  };

  const handleRestore = async (cpId: string, restorePlace: boolean) => {
    opRef.current?.cancel();
    const op = new CancelableOp("回滚存档点");
    opRef.current = op;
    setBusyAction(`restore:${cpId}`);
    try {
      let res: any;
      try {
        res = await api.restoreCheckpoint(cpId, { project_id: projectId, restore_place: restorePlace }, op.control);
      } catch (err: any) {
        if (op.cancelled || isAbortError(err)) return;
        const msg = String(err?.message || err);
        if (msg.includes("legacy_checkpoint_root_unverified")) {
          const ok = typeof window !== "undefined" && window.confirm("该旧存档点缺少工程目录记录，是否确认仍要恢复到当前项目？");
          if (!ok) {
            onToast("已取消恢复旧存档点");
            return;
          }
          res = await api.restoreCheckpoint(cpId, { project_id: projectId, restore_place: restorePlace, confirm_legacy: true }, op.control);
        } else {
          throw err;
        }
      }
      if (op.cancelled) return;
      if (!res || res.ok === false) {
        onToast(`回滚失败：${res?.error || res?.notes?.[0] || "恢复检查点失败"}`);
        return;
      }
      await load();
      onRefreshDiff?.();
      onToast(res.notes?.[0] || `已回滚至存档点 ${cpId}`);
    } catch (e: any) {
      if (op.cancelled || isAbortError(e)) return;
      onToast(`回滚失败：${e?.message || String(e)}`);
    } finally {
      if (opRef.current === op) opRef.current = null;
      if (!op.cancelled) setBusyAction("");
    }
  };

  const handleRefreshAll = () => {
    load();
    loadUsage(usageScope);
  };

  const mem = state?.memory;
  const facts = mem?.facts || {};
  const checkpoints = state?.checkpoints || [];
  const journal = state?.journal || [];
  const summary = usage?.summary;
  const recentUsage = Array.isArray(usage?.recent) ? usage.recent.slice(0, 5) : [];
  const modelEntries = summary?.byModel ? Object.entries(summary.byModel) : [];
  const turnCount = isFiniteNum(summary?.turnCount) ? summary.turnCount : 0;
  const hasUsageObs = isFiniteNum(summary?.turnsWithUsage) ? summary.turnsWithUsage > 0 : isFiniteNum(summary?.knownTotalTokens);
  const hasCostObs = isFiniteNum(summary?.turnsWithCost) ? summary.turnsWithCost > 0 : isFiniteNum(summary?.knownTotalCostUsd);
  const usageCovText = isFiniteNum(summary?.turnsWithUsage) ? `${summary.turnsWithUsage}/${turnCount}` : UNREPORTED;
  const costCovText = isFiniteNum(summary?.costCoveragePct)
    ? `${summary.costCoveragePct.toFixed(1)}%`
    : isFiniteNum(summary?.turnsWithCost)
      ? `${summary.turnsWithCost}/${turnCount}`
      : UNREPORTED;
  const cacheHitDisplay = summary?.knownModelCacheHitPct ?? summary?.modelCacheHitPct ?? null;

  return (
    <div style={{ flex: 1, overflowY: "auto", padding: 16, display: "flex", flexDirection: "column", gap: 16 }}>
      {/* Header actions */}
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
        <span style={{ fontSize: 13, fontWeight: 650 }}>运行记忆、存档点与验收日志</span>
        <div style={{ display: "flex", gap: 6 }}>
          {busyAction !== "" && (
            <button className="btn btn-danger-ghost btn-sm" onClick={handleStopBusy} title="手动停止当前运行操作">
              <Square size={10} fill="currentColor" />
              停止
            </button>
          )}
          <button className="btn btn-sm" onClick={handleCompact} disabled={busyAction !== ""}>
            {busyAction === "compact" ? <Loader2 size={11} className="spin" /> : <Sparkles size={11} />}
            压缩记忆
          </button>
          <button className="btn btn-sm" onClick={handleCreateCp} disabled={busyAction !== ""}>
            {busyAction === "cp" ? <Loader2 size={11} className="spin" /> : <Archive size={11} />}
            新建存档点
          </button>
          <button className="btn btn-ghost btn-icon sm" onClick={handleRefreshAll} title="刷新">
            <RefreshCw size={12} className={loading || usageLoading ? "spin" : ""} />
          </button>
        </div>
      </div>

      {/* Section 0: Token Cost, Cache & Latency Telemetry (independent fail-soft) */}
      <div className="wf-card" data-testid="wf-usage-card">
        <div className="wf-card-head wf-usage-head">
          <BarChart3 size={12} color="var(--accent)" />
          <span>Token 成本与缓存统计</span>
          <div className="wf-usage-scopes" role="tablist" aria-label="统计作用域">
            {SCOPE_LABELS.map((item) => (
              <button
                key={item.id}
                type="button"
                role="tab"
                aria-selected={usageScope === item.id}
                className={`wf-usage-scope-btn${usageScope === item.id ? " active" : ""}`}
                onClick={() => setUsageScope(item.id)}
                disabled={
                  (item.id === "session" && !sessionId) ||
                  (item.id === "project" && !projectId)
                }
              >
                {item.label}
              </button>
            ))}
          </div>
        </div>
        {usageLoading && !summary ? (
          <div className="wf-usage-empty">正在读取用量账本…</div>
        ) : usageError ? (
          <div className="wf-usage-err" data-testid="wf-usage-error">{usageError}</div>
        ) : !summary || turnCount === 0 ? (
          <div className="wf-usage-empty">当前作用域暂无已记录的回合统计。</div>
        ) : (
          <>
            <div className="wf-usage-grid">
              <div className="wf-usage-metric" data-testid="wf-usage-tokens">
                <span className="wf-usage-label">已观测 Token</span>
                <span className="wf-usage-value mono">
                  {hasUsageObs ? fmtTokens(summary.knownTotalTokens) : UNREPORTED}
                </span>
                <span className="wf-usage-sub">
                  覆盖 {usageCovText} · 均耗 {hasUsageObs ? fmtTokens(summary.knownAvgTokensPerTurn) : UNREPORTED}
                </span>
              </div>
              <div className="wf-usage-metric" data-testid="wf-usage-cost">
                <span className="wf-usage-label">预估成本</span>
                <span className="wf-usage-value mono">
                  {hasCostObs ? fmtUsd(summary.knownTotalCostUsd) : UNREPORTED}
                </span>
                <span className="wf-usage-sub">
                  省 {hasCostObs ? fmtUsd(summary.knownCacheSavedUsd) : UNREPORTED} · 覆盖 {costCovText}
                </span>
              </div>
              <div className="wf-usage-metric" data-testid="wf-usage-cache">
                <span className="wf-usage-label">模型前缀缓存</span>
                <span className="wf-usage-value mono">{fmtPct(cacheHitDisplay)}</span>
                <span className="wf-usage-sub">
                  工具 {fmtRatePct(summary.toolCacheHitRate)} · 命中/未中 {fmtCount(summary.cacheHits)}/{fmtCount(summary.cacheMisses)}
                </span>
              </div>
              <div className="wf-usage-metric" data-testid="wf-usage-latency">
                <span className="wf-usage-label">平均耗时 / 首字</span>
                <span className="wf-usage-value mono">
                  {fmtSec(summary.avgDurationSec)}
                </span>
                <span className="wf-usage-sub">
                  首字 {fmtSec(summary.avgFirstUserVisibleSec)} · 重试 {fmtCount(summary.totalRetries)} · 报错 {fmtCount(summary.errorCount)}
                </span>
              </div>
            </div>

            {(isFiniteNum(summary.knownInputTokens) ||
              isFiniteNum(summary.knownOutputTokens) ||
              isFiniteNum(summary.knownCacheReadTokens) ||
              isFiniteNum(summary.knownCacheWriteTokens) ||
              isFiniteNum(summary.knownThinkingTokens) ||
              isFiniteNum(summary.compactionTotalTokens)) && (
              <div className="wf-usage-breakdown mono">
                <span>输入 {fmtTokens(summary.knownInputTokens)}</span>
                <span>输出 {fmtTokens(summary.knownOutputTokens)}</span>
                <span>缓存读 {fmtTokens(summary.knownCacheReadTokens)}</span>
                <span>缓存写 {fmtTokens(summary.knownCacheWriteTokens)}</span>
                <span>思考 {fmtTokens(summary.knownThinkingTokens)}</span>
                <span>压缩 {fmtTokens(summary.compactionTotalTokens)}</span>
              </div>
            )}

            {modelEntries.length > 0 && (
              <div className="wf-usage-section">
                <div className="wf-usage-section-title">按模型汇总 ({modelEntries.length})</div>
                <div className="wf-usage-list">
                  {modelEntries.slice(0, 6).map(([modelName, st]) => (
                    <div key={modelName} className="wf-usage-item">
                      <div className="wf-usage-item-main">
                        <span className="wf-usage-model mono" title={modelName}>{modelName}</span>
                        <span className="wf-tag">{st.turns} 轮</span>
                      </div>
                      <div className="wf-usage-item-meta mono">
                        <span>{fmtTokens(st.knownTokens ?? st.tokens)}</span>
                        <span>{fmtUsd(st.knownCostUsd ?? st.costUsd)}</span>
                        <span>命中 {fmtPct(st.knownCacheHitPct)}</span>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {recentUsage.length > 0 && (
              <div className="wf-usage-section">
                <div className="wf-usage-section-title">最近 {recentUsage.length} 轮明细</div>
                <div className="wf-usage-list">
                  {recentUsage.map((row, idx) => {
                    const rowTokens = row.knownTokens ?? row.totalTokens ?? null;
                    const rowHasErr = Boolean(row.errorCode);
                    const statusLabel = row.errorCode
                      ? row.errorCode
                      : row.status === "ok"
                        ? "正常"
                        : row.status || "—";
                    return (
                      <div key={row.runId || `${row.ts ?? idx}_${idx}`} className="wf-usage-item" data-testid="wf-usage-recent-row">
                        <div className="wf-usage-item-main">
                          <span className="wf-usage-model mono" title={row.model || UNREPORTED}>
                            {row.model || UNREPORTED}
                          </span>
                          <span className={`wf-tag ${rowHasErr ? "warn" : row.status === "ok" ? "ok" : ""}`}>
                            {statusLabel}
                          </span>
                        </div>
                        <div className="wf-usage-item-meta mono">
                          <span>{fmtTokens(rowTokens, "—")}</span>
                          <span>命中 {fmtPct(row.cacheHitPct, "—")}</span>
                          <span>{fmtSec(row.durationSec, "—")}</span>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </>
        )}
      </div>

      {/* Section 0.5: Stage 2B Feature Progress Ledger (independent fail-soft) */}
      <ProgressLedgerPanel
        projectId={projectId}
        refreshTick={refreshTick}
        onToast={onToast}
        onSendPrompt={onSendPrompt}
      />

      {/* Section 1: Compacted Session Memory */}
      {loading && !state ? (
        <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          {[0, 1, 2].map((n) => (
            <div key={n} className="wf-card" style={{ gap: 10 }}>
              <div className="shimmer-box" style={{ width: "36%", height: 12 }} />
              <div className="shimmer-box" style={{ width: "92%", height: 10 }} />
              <div className="shimmer-box" style={{ width: "74%", height: 10 }} />
            </div>
          ))}
        </div>
      ) : (
      <>
      <div className="wf-card">
        <div className="wf-card-head">
          <Sparkles size={12} color="var(--accent)" />
          <span>会话持久化记忆</span>
          {mem?.compacted_count ? (
            <span className="wf-meta">已压缩前 {mem.compacted_count} 条</span>
          ) : (
            <span className="wf-meta">实时提取坐标与文件事实</span>
          )}
        </div>
        {mem?.summary_md ? (
          <pre className="wf-memory-pre">{mem.summary_md}</pre>
        ) : (
          <div style={{ fontSize: 11.5, color: "var(--ink-3)", lineHeight: 1.5 }}>
            自动整理的消息条数可在设置中调整。也可以点击「压缩记忆」或输入 <code className="mono">/compact</code> 立即压缩。
          </div>
        )}
        {(facts.knownCoordinates?.length || facts.touchedAssets?.length) ? (
          <div style={{ display: "flex", flexWrap: "wrap", gap: 5, marginTop: 6 }}>
            {(facts.knownCoordinates || []).slice(-5).map((c) => (
              <span key={c} className="wf-pill mono" title={c}>
                📍 {c.slice(0, 38)}
              </span>
            ))}
            {(facts.touchedAssets || []).slice(-6).map((a) => (
              <span key={a} className="wf-pill mono" title={a}>
                {a.split("/").slice(-1)[0]}
              </span>
            ))}
          </div>
        ) : null}
      </div>

      {/* Section 2: Safety Checkpoints */}
      <div className="wf-card">
        <div className="wf-card-head">
          <Archive size={12} color="var(--green)" />
          <span>安全存档点 ({checkpoints.length})</span>
          <span className="wf-meta">持续模式各阶段前自动打点</span>
        </div>
        {checkpoints.length === 0 ? (
          <div style={{ fontSize: 11.5, color: "var(--ink-3)" }}>暂无存档点。进入「持续」模式或执行 /checkpoint 时会自动创建。</div>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            {checkpoints.slice(0, 10).map((cp) => (
              <div key={cp.id} className="wf-row">
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ fontSize: 12, fontWeight: 550, color: "var(--ink)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {cp.label}
                  </div>
                  <div className="mono" style={{ fontSize: 10.5, color: "var(--ink-3)", marginTop: 2 }}>
                    {cp.created_at?.slice(5, 19).replace("T", " ")}
                    {cp.git_stash_ref ? ` · git:${cp.git_stash_ref.slice(0, 7)}` : cp.git_head ? ` · HEAD:${cp.git_head.slice(0, 7)}` : ""}
                    {cp.meta?.backedFileCount ? ` · ${cp.meta.backedFileCount} 文件` : ""}
                    {cp.meta?.placeBackup ? ` · 含 ${cp.meta.placeBackup}` : ""}
                  </div>
                </div>
                <div style={{ display: "flex", gap: 4, flexShrink: 0 }}>
                  <button
                    className="btn btn-sm"
                    style={{ height: 24, fontSize: 11 }}
                    disabled={busyAction !== ""}
                    onClick={() => handleRestore(cp.id, false)}
                    title="将改动过的脚本与代码回滚到此存档点"
                  >
                    <RotateCcw size={10} /> 回滚代码
                  </button>
                  {cp.meta?.placeBackup && (
                    <button
                      className="btn btn-ghost btn-sm"
                      style={{ height: 24, fontSize: 11 }}
                      disabled={busyAction !== ""}
                      onClick={() => handleRestore(cp.id, true)}
                      title="同时还原备份的 .rbxl 场景文件"
                    >
                      含场景
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Section 3: Run Journal */}
      <div className="wf-card">
        <div className="wf-card-head">
          <History size={12} color="var(--cyan)" />
          <span>验收与运行日志 ({journal.length})</span>
        </div>
        {journal.length === 0 ? (
          <div style={{ fontSize: 11.5, color: "var(--ink-3)" }}>本会话暂无运行记录。</div>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            {journal.slice(0, 14).map((jr) => (
              <div key={jr.id} className="wf-row" style={{ alignItems: "flex-start" }}>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <span className={`wf-tag ${jr.speed === "continuous" || jr.speed === "auto" ? "auto" : ""}`}>
                      {jr.speed === "continuous" || jr.speed === "auto" ? "持续" : "快速"}
                    </span>
                    <span style={{ fontSize: 12, fontWeight: 550, color: "var(--ink)" }}>
                      {jr.stage_title || "执行回合"}
                    </span>
                    {jr.gate && jr.gate.required && jr.gate.required !== "none" && (
                      <span className={`wf-tag ${jr.gate.passed ? "ok" : "warn"}`}>
                        <ShieldCheck size={10} /> {jr.gate.passed ? "门禁通过" : "门禁拦截"}
                      </span>
                    )}
                    {jr.critic && !jr.critic.skipped && jr.critic.score !== undefined && (
                      <span className={`wf-tag ${jr.critic.pass ? "ok" : "warn"}`}>
                        评审 {jr.critic.score}/10
                      </span>
                    )}
                    <span className="mono" style={{ fontSize: 10, color: "var(--ink-3)", marginLeft: "auto" }}>
                      {jr.created_at?.slice(11, 19)}
                    </span>
                  </div>
                  {jr.summary && (
                    <div style={{ fontSize: 11, color: "var(--ink-2)", marginTop: 3, lineHeight: 1.45 }}>
                      {jr.summary.slice(0, 150)}
                    </div>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
      </>
      )}

      {/* Section 4: Stage 3B WeChat / Douyin Minigame Preflight (collapsed by default) */}
      <MinigamePreflightPanel
        projectId={projectId}
        refreshTick={refreshTick}
        onToast={onToast}
        onSendPrompt={onSendPrompt}
      />

      {/* Section 5: Stage 4A/4B Environment Health, Diagnostics Export & Godot 4 Inspect (collapsed by default) */}
      <EnvironmentHealthPanel
        projectId={projectId}
        refreshTick={refreshTick}
        onToast={onToast}
      />
    </div>
  );
};
