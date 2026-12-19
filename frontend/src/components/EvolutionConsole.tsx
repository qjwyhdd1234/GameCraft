import React, { useCallback, useEffect, useState } from "react";

interface EvoLogRecord {
  snapshot_id: string;
  created_at: number;
  title: string;
  tier: string;
  status: string;
  base_version: string;
  git_head?: string;
  touched_files?: string[];
  executor?: string;
  error?: string;
  rolled_back_at?: number | null;
}

interface EvoStatus {
  baseVersion: string;
  gitEnabled: boolean;
  gitHead: string;
  activeSnapshotId: string | null;
  pendingVerifySnapshotId: string | null;
  lastHealthyAt: number | null;
  lastRecoveryReport: {
    snapshotId?: string;
    reason?: string;
    rolledBack?: boolean;
    conflicts?: string[];
    missingBackups?: string[];
    verifyFailed?: string[];
  } | null;
  protectedPaths: string[];
  snapshotCount: number;
  recentLogs: EvoLogRecord[];
}

interface OverlayEntry {
  id: string;
  kind: string;
  title: string;
  enabled: boolean;
  updatedAt?: number;
  file?: string;
}

interface FleetExecutor {
  id: string;
  kind: string;
  name: string;
  role: string;
  available: boolean;
  path?: string;
  version?: string;
}

interface FleetData {
  executors: FleetExecutor[];
  authorization: {
    authorized: boolean;
    policy: string;
    allowedExecutors: string[];
  };
}

interface BasePlan {
  ok: boolean;
  mode?: string;
  targetRef?: string;
  currentHead?: string;
  targetHead?: string;
  userCommits?: number;
  baseCommits?: number;
  overlayCount?: number;
  overlappingFiles?: string[];
  workingTreeDirty?: boolean;
  riskLevel?: string;
  error?: string;
}

interface Props {
  onClose: () => void;
  onReplayOnboarding?: () => void;
  onToast: (msg: string) => void;
}

type TabKey = "snapshots" | "overlays" | "fleet" | "upgrade";

const fmtTime = (ts?: number | null) => {
  if (!ts) return "—";
  try {
    return new Date(ts * 1000).toLocaleString();
  } catch {
    return String(ts);
  }
};

export const EvolutionConsole: React.FC<Props> = ({ onClose, onToast, onReplayOnboarding }) => {
  const [tab, setTab] = useState<TabKey>("snapshots");
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<EvoStatus | null>(null);
  const [overlays, setOverlays] = useState<OverlayEntry[]>([]);
  const [fleet, setFleet] = useState<FleetData | null>(null);
  const [targetRef, setTargetRef] = useState("github/main");
  const [plan, setPlan] = useState<BasePlan | null>(null);
  const [upgradeResult, setUpgradeResult] = useState<string | null>(null);

  const [showAddOvl, setShowAddOvl] = useState(false);
  const [newOvlId, setNewOvlId] = useState("");
  const [newOvlTitle, setNewOvlTitle] = useState("");
  const [newOvlCss, setNewOvlCss] = useState("/* 示例：微调按钮圆角 */\n.btn { border-radius: 10px; }");

  const loadAll = useCallback(async (forceFleet = false) => {
    setLoading(true);
    try {
      const [sRes, oRes, fRes] = await Promise.all([
        fetch("/api/evolution/status?limit=30").then((r) => r.json()),
        fetch("/api/evolution/overlays").then((r) => r.json()),
        fetch(`/api/fleet/discover?force=${forceFleet ? "true" : "false"}`).then((r) => r.json()),
      ]);
      setStatus(sRes);
      setOverlays(Array.isArray(oRes.overlays) ? oRes.overlays : []);
      setFleet(fRes);
    } catch (err) {
      onToast(`加载进化状态失败: ${String(err)}`);
    } finally {
      setLoading(false);
    }
  }, [onToast]);

  useEffect(() => {
    loadAll(false);
  }, [loadAll]);

  const handleUndo = async () => {
    setBusy(true);
    try {
      const res = await fetch("/api/evolution/undo", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason: "控制台一键撤回" }),
      }).then((r) => r.json());
      onToast(res.ok ? "已撤回上一次修改" : `撤回未完成，${res.error || res.detail || "无可撤回快照"}`);
      await loadAll(false);
    } finally {
      setBusy(false);
    }
  };

  const handleRollback = async (snapshotId: string) => {
    setBusy(true);
    try {
      const res = await fetch("/api/evolution/rollback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ snapshotId, reason: "控制台手动回滚" }),
      }).then((r) => r.json());
      onToast(res.ok ? "已撤回所选修改" : `恢复未完成，${res.detail || res.error || "未知错误"}`);
      await loadAll(false);
    } finally {
      setBusy(false);
    }
  };

  const handleToggleOverlay = async (id: string, enabled: boolean) => {
    setBusy(true);
    try {
      await fetch(`/api/evolution/overlays/${encodeURIComponent(id)}/toggle`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled }),
      });
      onToast(enabled ? `已启用外挂样式 ${id}` : `已停用外挂样式 ${id}`);
      await loadAll(false);
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteOverlay = async (id: string) => {
    setBusy(true);
    try {
      await fetch(`/api/evolution/overlays/${encodeURIComponent(id)}`, { method: "DELETE" });
      onToast(`已删除外挂样式 ${id}`);
      await loadAll(false);
    } finally {
      setBusy(false);
    }
  };

  const handleCreateOverlay = async () => {
    const cleanId = newOvlId.trim() || `custom-${Date.now().toString(36)}`;
    setBusy(true);
    try {
      const res = await fetch("/api/evolution/overlays", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          id: cleanId,
          kind: "css",
          title: newOvlTitle.trim() || cleanId,
          content: newOvlCss,
          enabled: true,
        }),
      }).then((r) => r.json());
      if (res.ok) {
        onToast(`已热注入样式外挂：${cleanId}`);
        setShowAddOvl(false);
        setNewOvlId("");
        setNewOvlTitle("");
        await loadAll(false);
      } else {
        onToast(`保存失败: ${res.detail || "参数无效"}`);
      }
    } finally {
      setBusy(false);
    }
  };

  const updateFleetAuth = async (patch: { authorized?: boolean; policy?: string; allowedExecutors?: string[] }) => {
    setBusy(true);
    try {
      const res = await fetch("/api/fleet/authorize", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      }).then((r) => r.json());
      setFleet((prev) => (prev ? { ...prev, authorization: res } : prev));
      onToast("已更新本机模型授权策略");
    } finally {
      setBusy(false);
    }
  };

  const handlePlanUpgrade = async () => {
    setBusy(true);
    setUpgradeResult(null);
    try {
      const res = await fetch("/api/evolution/base/plan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ targetRef }),
      }).then((r) => r.json());
      setPlan(res);
    } finally {
      setBusy(false);
    }
  };

  const handleRunUpgrade = async () => {
    setBusy(true);
    try {
      const res = await fetch("/api/evolution/base/upgrade", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ targetRef, autoResolveConflicts: true }),
      }).then((r) => r.json());
      setUpgradeResult(JSON.stringify(res, null, 2));
      onToast(res.ok ? "无损地基升级完成" : `升级已安全回滚: ${res.stage || res.error || "请查看报告"}`);
      await loadAll(false);
    } finally {
      setBusy(false);
    }
  };

  const cardStyle: React.CSSProperties = {
    padding: "10px 12px",
    borderRadius: 10,
    background: "var(--ec-card, rgba(255,255,255,0.04))",
    border: "1px solid rgba(255,255,255,0.08)",
    marginBottom: 8,
  };
  const btnStyle: React.CSSProperties = {
    padding: "5px 10px",
    borderRadius: 8,
    border: "1px solid rgba(255,255,255,0.14)",
    background: "var(--ec-btn, rgba(255,255,255,0.06))",
    color: "#e2e8f0",
    fontSize: 12,
    cursor: "pointer",
  };
  const primaryBtn: React.CSSProperties = {
    ...btnStyle,
    background: "rgba(99,102,241,0.85)",
    borderColor: "rgba(129,140,248,0.6)",
    color: "#fff",
    fontWeight: 600,
  };

  const tabs: { key: TabKey; label: string }[] = [
    { key: "snapshots", label: `时光机与日志 (${status?.snapshotCount ?? 0})` },
    { key: "overlays", label: `样式外挂 (${overlays.length})` },
    { key: "fleet", label: `本机模型 (${fleet?.executors.filter((e) => e.available).length ?? 0})` },
    { key: "upgrade", label: "无损地基升级" },
  ];

  return (
    <div
      className="mc-evo-console-backdrop"
      style={{
        position: "fixed", inset: 0, zIndex: 9980, background: "var(--ec-backdrop, rgba(6,8,14,0.72))",
        backdropFilter: "blur(8px)", display: "flex", alignItems: "center", justifyContent: "center",
      }}
      onClick={onClose}
    >
      <style>{`
        [data-theme="light"] .mc-evo-console-backdrop { --ec-backdrop: rgba(241,245,249,0.68); --ec-bg: rgba(255,255,255,0.96); --ec-border: rgba(99,102,241,0.25); --ec-fg: #0f172a; --ec-card: rgba(15,23,42,0.04); --ec-btn: rgba(15,23,42,0.06); }
        [data-theme="light"] .mc-evo-console-backdrop input, [data-theme="light"] .mc-evo-console-backdrop textarea, [data-theme="light"] .mc-evo-console-backdrop select { background: #f8fafc !important; color: #0f172a !important; border-color: rgba(15,23,42,0.18) !important; }
      `}</style>
      <div
        style={{
          width: 760, maxWidth: "calc(100vw - 32px)", maxHeight: "84vh", borderRadius: 16,
          background: "var(--ec-bg, rgba(15,19,30,0.97))", border: "1px solid var(--ec-border, rgba(129,140,248,0.28))",
          boxShadow: "0 24px 64px rgba(0,0,0,0.58)", color: "#e2e8f0",
          display: "flex", flexDirection: "column", overflow: "hidden", fontSize: 13,
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", padding: "14px 18px", borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <span style={{ fontWeight: 700, fontSize: 15 }}>🧬 MyCraft 自进化控制台</span>
            {status && (
              <span style={{ fontSize: 11, color: "#94a3b8", padding: "2px 8px", borderRadius: 99, background: "rgba(255,255,255,0.06)" }}>
                地基 v{status.baseVersion} · {status.gitHead ? status.gitHead.slice(0, 7) : "无 Git"}
              </span>
            )}
          </div>
          <div style={{ display: "flex", gap: 8 }}>
            <button style={btnStyle} disabled={loading} onClick={() => loadAll(true)}>{loading ? "刷新中..." : "刷新"}</button>
            {onReplayOnboarding && <button style={btnStyle} onClick={() => { onClose(); onReplayOnboarding(); }}>🎓 语音引导</button>}
            <button style={btnStyle} onClick={onClose}>关闭</button>
          </div>
        </div>

        <div style={{ display: "flex", gap: 6, padding: "10px 18px", borderBottom: "1px solid rgba(255,255,255,0.06)" }}>
          {tabs.map((t) => (
            <button
              key={t.key}
              onClick={() => setTab(t.key)}
              style={{
                ...btnStyle,
                background: tab === t.key ? "rgba(99,102,241,0.25)" : "transparent",
                borderColor: tab === t.key ? "rgba(129,140,248,0.65)" : "transparent",
                color: tab === t.key ? "#c7d2fe" : "#94a3b8",
                fontWeight: tab === t.key ? 600 : 400,
              }}
            >
              {t.label}
            </button>
          ))}
        </div>

        <div style={{ padding: "14px 18px", overflowY: "auto", flex: 1 }}>
          {tab === "snapshots" && (
            <div>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
                <div style={{ color: "#94a3b8", fontSize: 12 }}>
                  当前快照：{status?.activeSnapshotId || "地基原始状态"} · 受保护核心文件：{status?.protectedPaths.length ?? 0} 个
                </div>
                <button style={primaryBtn} disabled={busy} onClick={handleUndo}>撤回上一次修改</button>
              </div>
              {status?.lastRecoveryReport && (
                <div style={{ ...cardStyle, borderColor: "rgba(248,113,113,0.45)", background: "rgba(248,113,113,0.08)" }}>
                  <strong>{status.lastRecoveryReport.rolledBack ? "最近一次恢复已完成" : "最近一次恢复未完成"}</strong>
                  <div style={{ fontSize: 12, marginTop: 4 }}>{status.lastRecoveryReport.reason}</div>
                  {status.lastRecoveryReport.conflicts?.map(path => <div key={path}>已保留当前内容 · {path}</div>)}
                  {status.lastRecoveryReport.missingBackups?.map(path => <div key={path}>缺少备份 · {path}</div>)}
                  {status.lastRecoveryReport.verifyFailed?.map(path => <div key={path}>校验失败 · {path}</div>)}
                </div>
              )}
              {(!status?.recentLogs || status.recentLogs.length === 0) ? (
                <div style={{ color: "#64748b", padding: "24px 0", textAlign: "center" }}>暂无进化记录。通过语音或提案修改软件后，每次快照都会记录在这里。</div>
              ) : (
                status.recentLogs.map((rec) => (
                  <div key={rec.snapshot_id} style={cardStyle}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                      <div>
                        <span style={{ fontWeight: 600 }}>{rec.title || rec.snapshot_id}</span>
                        <span style={{ marginLeft: 8, fontSize: 11, padding: "1px 6px", borderRadius: 6, background: rec.tier === "major" ? "rgba(251,146,60,0.2)" : "rgba(52,211,153,0.18)", color: rec.tier === "major" ? "#fdba74" : "#6ee7b7" }}>
                          {rec.tier} · {rec.status}
                        </span>
                      </div>
                      <button style={btnStyle} disabled={busy || !["applied", "pending_verify", "recovery_failed", "partial_rollback"].includes(rec.status)} onClick={() => handleRollback(rec.snapshot_id)}>撤回此修改</button>
                    </div>
                    <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 4 }}>
                      快照 {rec.snapshot_id} · {fmtTime(rec.created_at)}{rec.executor ? ` · 执行器 ${rec.executor}` : ""}
                    </div>
                    {rec.touched_files && rec.touched_files.length > 0 && (
                      <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 3 }}>涉及文件：{rec.touched_files.join(", ")}</div>
                    )}
                    {rec.error && <div style={{ fontSize: 11, color: "#fca5a5", marginTop: 4 }}>错误：{rec.error}</div>}
                  </div>
                ))
              )}
            </div>
          )}

          {tab === "overlays" && (
            <div>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
                <div style={{ color: "#94a3b8", fontSize: 12 }}>样式外挂独立于地基源码，开关即实时热注入，升级地基零冲突。</div>
                <button style={primaryBtn} onClick={() => setShowAddOvl((v) => !v)}>{showAddOvl ? "收起编辑器" : "+ 新建 CSS 外挂"}</button>
              </div>
              {showAddOvl && (
                <div style={{ ...cardStyle, borderColor: "rgba(129,140,248,0.4)" }}>
                  <div style={{ display: "flex", gap: 8, marginBottom: 8 }}>
                    <input value={newOvlId} onChange={(e) => setNewOvlId(e.target.value)} placeholder="ID（如 rounded-ui）" style={{ flex: 1, padding: "6px 8px", borderRadius: 6, border: "1px solid rgba(255,255,255,0.12)", background: "rgba(0,0,0,0.3)", color: "#fff" }} />
                    <input value={newOvlTitle} onChange={(e) => setNewOvlTitle(e.target.value)} placeholder="名称（如 圆角按钮风格）" style={{ flex: 1, padding: "6px 8px", borderRadius: 6, border: "1px solid rgba(255,255,255,0.12)", background: "rgba(0,0,0,0.3)", color: "#fff" }} />
                  </div>
                  <textarea value={newOvlCss} onChange={(e) => setNewOvlCss(e.target.value)} rows={4} style={{ width: "100%", padding: 8, borderRadius: 6, border: "1px solid rgba(255,255,255,0.12)", background: "rgba(0,0,0,0.35)", color: "#c7d2fe", fontFamily: "monospace", fontSize: 12 }} />
                  <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 8 }}>
                    <button style={primaryBtn} disabled={busy} onClick={handleCreateOverlay}>保存并立即热注入</button>
                  </div>
                </div>
              )}
              {overlays.length === 0 ? (
                <div style={{ color: "#64748b", padding: "24px 0", textAlign: "center" }}>暂无外挂层。</div>
              ) : (
                overlays.map((ov) => (
                  <div key={ov.id} style={{ ...cardStyle, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <div>
                      <div style={{ fontWeight: 600 }}>{ov.title || ov.id} <span style={{ fontSize: 11, color: "#94a3b8", fontWeight: 400 }}>({ov.id} · {ov.kind})</span></div>
                      <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 2 }}>更新于 {fmtTime(ov.updatedAt)}</div>
                    </div>
                    <div style={{ display: "flex", gap: 6 }}>
                      <button style={ov.enabled ? primaryBtn : btnStyle} disabled={busy} onClick={() => handleToggleOverlay(ov.id, !ov.enabled)}>
                        {ov.enabled ? "已启用" : "已停用"}
                      </button>
                      <button style={{ ...btnStyle, color: "#fca5a5" }} disabled={busy} onClick={() => handleDeleteOverlay(ov.id)}>删除</button>
                    </div>
                  </div>
                ))
              )}
            </div>
          )}

          {tab === "fleet" && fleet && (
            <div>
              <div style={{ ...cardStyle, display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10 }}>
                <div>
                  <div style={{ fontWeight: 600 }}>本机自进化执行总开关</div>
                  <div style={{ fontSize: 11, color: "#94a3b8" }}>授权后语音助手可调用下方勾选的本机模型/CLI 对软件进行自我升级</div>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <select
                    value={fleet.authorization.policy}
                    disabled={busy}
                    onChange={(e) => updateFleetAuth({ policy: e.target.value })}
                    style={{ padding: "5px 8px", borderRadius: 8, background: "rgba(0,0,0,0.35)", color: "#e2e8f0", border: "1px solid rgba(255,255,255,0.14)", fontSize: 12 }}
                  >
                    <option value="tiered">分级确认（轻改直生效 / 重改弹窗确认）</option>
                    <option value="confirm_all">全部修改均需人工确认</option>
                    <option value="auto_light">仅自动执行轻修改</option>
                  </select>
                  <button
                    style={fleet.authorization.authorized ? primaryBtn : btnStyle}
                    disabled={busy}
                    onClick={() => updateFleetAuth({ authorized: !fleet.authorization.authorized })}
                  >
                    {fleet.authorization.authorized ? "已授权" : "未授权（点击开启）"}
                  </button>
                </div>
              </div>

              {fleet.executors.map((ex) => {
                const allowed = fleet.authorization.allowedExecutors.includes(ex.id);
                return (
                  <div key={ex.id} style={{ ...cardStyle, display: "flex", justifyContent: "space-between", alignItems: "center", opacity: ex.available ? 1 : 0.55 }}>
                    <div>
                      <div style={{ fontWeight: 600 }}>
                        {ex.name} <span style={{ fontSize: 11, color: "#94a3b8", fontWeight: 400 }}>({ex.id})</span>
                      </div>
                      <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 2 }}>{ex.role}{ex.version ? ` · ${ex.version}` : ""}</div>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <span style={{ fontSize: 11, color: ex.available ? "#6ee7b7" : "#94a3b8" }}>{ex.available ? "已就绪" : "未检测到"}</span>
                      {ex.available && (
                        <button
                          style={allowed ? primaryBtn : btnStyle}
                          disabled={busy}
                          onClick={() => {
                            const next = allowed
                              ? fleet.authorization.allowedExecutors.filter((x) => x !== ex.id)
                              : [...fleet.authorization.allowedExecutors, ex.id];
                            updateFleetAuth({ allowedExecutors: next });
                          }}
                        >
                          {allowed ? "已允许调用" : "允许调用"}
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {tab === "upgrade" && (
            <div>
              <div style={cardStyle}>
                <div style={{ fontWeight: 600, marginBottom: 6 }}>三段式无损地基升级</div>
                <div style={{ fontSize: 12, color: "#94a3b8", marginBottom: 10 }}>
                  自动执行：1) Git Rebase 合并官方地基 → 2) 冲突时按 IntentSpec 调本机 CLI 重放你的定制意图 → 3) 失败自动安全回滚。
                </div>
                <div style={{ display: "flex", gap: 8 }}>
                  <input value={targetRef} onChange={(e) => setTargetRef(e.target.value)} style={{ flex: 1, padding: "6px 10px", borderRadius: 8, border: "1px solid rgba(255,255,255,0.14)", background: "rgba(0,0,0,0.35)", color: "#fff" }} />
                  <button style={btnStyle} disabled={busy} onClick={handlePlanUpgrade}>预览升级影响</button>
                  <button style={primaryBtn} disabled={busy} onClick={handleRunUpgrade}>执行无损升级</button>
                </div>
              </div>
              {plan && (
                <div style={cardStyle}>
                  <div style={{ fontWeight: 600, marginBottom: 6 }}>升级预览（风险等级：{plan.riskLevel || "未知"}）</div>
                  <div style={{ fontSize: 12, color: "#cbd5e1", lineHeight: 1.7 }}>
                    当前 HEAD：{plan.currentHead || "—"} → 目标：{plan.targetHead || "—"}<br />
                    地基新增提交：{plan.baseCommits ?? 0} · 本地定制提交：{plan.userCommits ?? 0} · 独立外挂数：{plan.overlayCount ?? 0}<br />
                    工作区有未提交改动：{plan.workingTreeDirty ? "是（建议先提交或快照）" : "否"}
                  </div>
                  {plan.overlappingFiles && plan.overlappingFiles.length > 0 && (
                    <div style={{ fontSize: 11, color: "#fdba74", marginTop: 6 }}>可能重叠文件：{plan.overlappingFiles.join(", ")}</div>
                  )}
                </div>
              )}
              {upgradeResult && (
                <pre style={{ ...cardStyle, fontSize: 11, overflowX: "auto", color: "#c7d2fe", whiteSpace: "pre-wrap" }}>{upgradeResult}</pre>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
