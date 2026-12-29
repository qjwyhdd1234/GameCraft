import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  ListChecks,
  Loader2,
  Play,
  Plus,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  X,
} from "lucide-react";
import {
  stage2Api,
  type ProgressFeature,
  type ProgressLedgerResponse,
  type ProgressPriority,
  type ProgressStatus,
} from "../apiStage2";
import "./Stage2Ui.css";

interface Props {
  projectId: string;
  refreshTick: number;
  onToast: (msg: string) => void;
  onSendPrompt?: (text: string) => void;
}

type FilterKey = "all" | "in_progress" | "pending" | "verified" | "blocked";

const STATUS_FILTERS: Array<{ id: FilterKey; label: string }> = [
  { id: "all", label: "全部" },
  { id: "in_progress", label: "进行中" },
  { id: "pending", label: "待做" },
  { id: "verified", label: "已验证" },
  { id: "blocked", label: "阻塞" },
];

const STATUS_LABEL: Record<ProgressStatus, string> = {
  pending: "待做",
  in_progress: "进行中",
  verified: "已验证",
  blocked: "阻塞",
  dropped: "已放弃",
};

function parseCriteriaText(raw: string): string[] {
  return raw
    .split(/[\n,;；，]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

export const ProgressLedgerPanel: React.FC<Props> = ({
  projectId,
  refreshTick,
  onToast,
  onSendPrompt,
}) => {
  const [ledger, setLedger] = useState<ProgressLedgerResponse | null>(null);
  const [filter, setFilter] = useState<FilterKey>("all");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [busyId, setBusyId] = useState("");

  // Inline verification evidence state
  const [verifyTargetId, setVerifyTargetId] = useState<string | null>(null);
  const [verifyNote, setVerifyNote] = useState("");

  // Inline add-feature form state
  const [showAddForm, setShowAddForm] = useState(false);
  const [newId, setNewId] = useState("");
  const [newTitle, setNewTitle] = useState("");
  const [newPriority, setNewPriority] = useState<ProgressPriority>("P1");
  const [newCategory, setNewCategory] = useState("");
  const [newCriteria, setNewCriteria] = useState("");
  const [adding, setAdding] = useState(false);
  const [addError, setAddError] = useState("");

  const loadSeqRef = useRef(0);

  const load = async (activeFilter: FilterKey = filter) => {
    if (!projectId) {
      setLedger(null);
      setError("");
      return;
    }
    const seq = ++loadSeqRef.current;
    setLoading(true);
    setError("");
    try {
      const res = await stage2Api.getProgress(
        projectId,
        activeFilter === "all" ? undefined : activeFilter
      );
      if (loadSeqRef.current !== seq) return;
      if (res && res.ok !== false) {
        setLedger(res);
      } else {
        setError(res?.error || "进度账本暂不可用");
      }
    } catch (e: any) {
      if (loadSeqRef.current !== seq) return;
      setError(e?.message ? `进度账本加载失败：${e.message}` : "进度账本加载失败");
    } finally {
      if (loadSeqRef.current === seq) setLoading(false);
    }
  };

  useEffect(() => {
    load(filter);
    return () => {
      loadSeqRef.current += 1;
    };
  }, [projectId, filter, refreshTick]);

  const features = Array.isArray(ledger?.features) ? ledger!.features : [];
  const nextReadySet = useMemo(
    () => new Set(ledger?.nextReadyFeatureIds || []),
    [ledger?.nextReadyFeatureIds]
  );

  const counts = ledger?.counts || {
    total: features.length,
    verified: 0,
    in_progress: 0,
    pending: 0,
    blocked: 0,
    dropped: 0,
  };
  const pct = counts.total > 0 ? Math.min(100, Math.round((counts.verified / counts.total) * 100)) : 0;

  const nextReadyFeature = useMemo<ProgressFeature | null>(() => {
    const firstId = ledger?.nextReadyFeatureIds?.[0];
    if (firstId) {
      const hit = features.find((f) => f.id === firstId);
      if (hit) return hit;
    }
    return (
      features.find((f) => f.status === "in_progress") ||
      features.find((f) => f.status === "pending") ||
      null
    );
  }, [ledger?.nextReadyFeatureIds, features]);

  const handleAdvancePrompt = (target?: ProgressFeature | null) => {
    if (!onSendPrompt) return;
    const f = target || nextReadyFeature;
    if (!f) {
      onSendPrompt("请结合当前工程的进度账本检查下一步待办特性，规划并推进下一项可立即执行的任务，完成后运行实测验收并更新账本。");
      return;
    }
    const criteriaText = f.acceptanceCriteria?.length
      ? `验收标准：${f.acceptanceCriteria.join("；")}。`
      : "";
    onSendPrompt(
      `请结合当前进度账本推进特性 [${f.id}]（${f.priority}）${f.title}。${criteriaText}完成后请执行实测验收并提供证据更新账本状态为 verified。`
    );
  };

  const handleStatusChange = async (feature: ProgressFeature, nextStatus: ProgressStatus) => {
    if (nextStatus === "verified") {
      setVerifyTargetId(feature.id);
      setVerifyNote(feature.note || "");
      return;
    }
    setBusyId(feature.id);
    try {
      const res = await stage2Api.updateProgress({
        project_id: projectId,
        featureId: feature.id,
        status: nextStatus,
        baseVersion: ledger?.versionId,
      });
      if (!res || res.ok === false) {
        onToast(`更新状态失败：${res?.error || res?.code || "操作被拒绝"}`);
        return;
      }
      onToast(`已将 ${feature.id} 标记为「${STATUS_LABEL[nextStatus]}」`);
      await load(filter);
    } catch (e: any) {
      onToast(`更新状态失败：${e?.message || String(e)}`);
    } finally {
      setBusyId("");
    }
  };

  const handleConfirmVerify = async (feature: ProgressFeature) => {
    const trimmed = verifyNote.trim();
    setBusyId(feature.id);
    try {
      const res = await stage2Api.updateProgress({
        project_id: projectId,
        featureId: feature.id,
        status: "verified",
        baseVersion: ledger?.versionId,
        note: trimmed || undefined,
        evidence: {
          verifiedLevel: "manual_review",
          testCommand: trimmed || "manual_desktop_check",
        },
      });
      if (!res || res.ok === false) {
        onToast(`验证提交失败：${res?.error || res?.code || "未满足门禁要求"}`);
        return;
      }
      setVerifyTargetId(null);
      setVerifyNote("");
      onToast(`已验证完成 ${feature.id}`);
      await load(filter);
    } catch (e: any) {
      onToast(`验证提交失败：${e?.message || String(e)}`);
    } finally {
      setBusyId("");
    }
  };

  const handleAddFeature = async (e: React.FormEvent) => {
    e.preventDefault();
    const id = newId.trim();
    const title = newTitle.trim();
    if (!id || !title) {
      setAddError("请填写特性 ID 与标题");
      return;
    }
    setAdding(true);
    setAddError("");
    try {
      const res = await stage2Api.planProgress({
        project_id: projectId,
        baseVersion: ledger?.versionId,
        replace: false,
        features: [
          {
            id,
            title,
            priority: newPriority,
            category: newCategory.trim() || undefined,
            acceptanceCriteria: parseCriteriaText(newCriteria),
          },
        ],
      });
      if (!res || res.ok === false) {
        setAddError(res?.error || res?.code || "添加特性失败");
        return;
      }
      setNewId("");
      setNewTitle("");
      setNewPriority("P1");
      setNewCategory("");
      setNewCriteria("");
      setShowAddForm(false);
      onToast(`已添加特性 ${id}`);
      await load(filter);
    } catch (err: any) {
      setAddError(err?.message || "添加特性失败");
    } finally {
      setAdding(false);
    }
  };

  return (
    <div className="wf-card s2-ledger-card" data-testid="progress-ledger-panel">
      <div className="wf-card-head s2-ledger-head">
        <ListChecks size={12} color="var(--accent)" />
        <span>特性进度账本</span>
        {typeof ledger?.revision === "number" && (
          <span className="s2-ledger-rev mono">r{ledger.revision}</span>
        )}
        <div className="s2-ledger-head-actions">
          {onSendPrompt && (
            <button
              type="button"
              className="btn btn-primary btn-xs"
              data-testid="ledger-advance-btn"
              onClick={() => handleAdvancePrompt(nextReadyFeature)}
              disabled={!projectId}
              title={
                nextReadyFeature
                  ? `让 AI 推进 ${nextReadyFeature.id}`
                  : "让 AI 检查账本并推进下一项"
              }
            >
              <Sparkles size={10} />
              让 AI 推进下一项
            </button>
          )}
          <button
            type="button"
            className="btn btn-sm"
            style={{ height: 22, fontSize: 11, padding: "0 7px" }}
            onClick={() => {
              setAddError("");
              setShowAddForm((v) => !v);
            }}
            disabled={!projectId}
            data-testid="ledger-toggle-add"
          >
            <Plus size={10} />
            添加特性
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-icon sm"
            onClick={() => load(filter)}
            title="刷新进度账本"
            disabled={!projectId || loading}
          >
            <RefreshCw size={11} className={loading ? "spin" : ""} />
          </button>
        </div>
      </div>

      {!projectId ? (
        <div className="s2-ledger-empty">请先选择工程以查看特性进度账本。</div>
      ) : (
        <>
          {ledger?.goal && (
            <div className="s2-ledger-goal" data-testid="ledger-goal">
              <span className="s2-ledger-goal-label">总目标</span>
              <span>{ledger.goal}</span>
            </div>
          )}

          <div className="s2-ledger-progress-wrap">
            <div
              className="s2-ledger-bar-track"
              role="progressbar"
              aria-valuenow={pct}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-label="特性完成进度"
            >
              <div className="s2-ledger-bar-fill" style={{ width: `${pct}%` }} />
            </div>
            <div className="s2-ledger-counts" data-testid="ledger-counts">
              <span className="s2-count-pill">
                总计 <strong className="mono">{counts.total}</strong>
              </span>
              <span className="s2-count-pill verified">
                已验证 <strong className="mono">{counts.verified}</strong>
              </span>
              <span className="s2-count-pill in_progress">
                进行中 <strong className="mono">{counts.in_progress}</strong>
              </span>
              <span className="s2-count-pill">
                待做 <strong className="mono">{counts.pending}</strong>
              </span>
              <span className="s2-count-pill blocked">
                阻塞 <strong className="mono">{counts.blocked}</strong>
              </span>
              {counts.dropped > 0 && (
                <span className="s2-count-pill">
                  放弃 <strong className="mono">{counts.dropped}</strong>
                </span>
              )}
            </div>
          </div>

          <div className="s2-filter-row" aria-label="进度状态筛选">
            {STATUS_FILTERS.map((item) => (
              <button
                key={item.id}
                type="button"
                aria-pressed={filter === item.id}
                className={`s2-filter-btn${filter === item.id ? " active" : ""}`}
                onClick={() => setFilter(item.id)}
              >
                {item.label}
              </button>
            ))}
          </div>

          {showAddForm && (
            <form className="s2-add-form" onSubmit={handleAddFeature} data-testid="ledger-add-form">
              <div className="s2-form-title">
                <Plus size={11} /> 新增特性条目
              </div>
              <div className="s2-form-grid">
                <input
                  className="input mono"
                  placeholder="特性 ID，如 feat-audio-bgm"
                  value={newId}
                  onChange={(e) => setNewId(e.target.value)}
                  aria-label="特性 ID"
                  style={{ fontSize: 11, height: 26 }}
                />
                <select
                  className="s2-status-select"
                  value={newPriority}
                  onChange={(e) => setNewPriority(e.target.value as ProgressPriority)}
                  aria-label="优先级"
                  style={{ height: 26 }}
                >
                  <option value="P0">P0</option>
                  <option value="P1">P1</option>
                  <option value="P2">P2</option>
                </select>
              </div>
              <input
                className="input"
                placeholder="特性标题，如 主界面背景音乐淡入淡出"
                value={newTitle}
                onChange={(e) => setNewTitle(e.target.value)}
                aria-label="特性标题"
                style={{ fontSize: 11.5, height: 26 }}
              />
              <input
                className="input"
                placeholder="分类（可选，如 audio / ui / gameplay）"
                value={newCategory}
                onChange={(e) => setNewCategory(e.target.value)}
                aria-label="分类"
                style={{ fontSize: 11, height: 26 }}
              />
              <input
                className="input"
                placeholder="验收标准（逗号或分号分隔）"
                value={newCriteria}
                onChange={(e) => setNewCriteria(e.target.value)}
                aria-label="验收标准"
                style={{ fontSize: 11, height: 26 }}
              />
              {addError && <div className="s2-ledger-err">{addError}</div>}
              <div className="s2-form-actions">
                <button
                  type="button"
                  className="btn btn-ghost btn-xs"
                  onClick={() => setShowAddForm(false)}
                >
                  取消
                </button>
                <button type="submit" className="btn btn-primary btn-xs" disabled={adding}>
                  {adding ? <Loader2 size={10} className="spin" /> : <Plus size={10} />}
                  保存特性
                </button>
              </div>
            </form>
          )}

          {error ? (
            <div className="s2-ledger-err" data-testid="ledger-error">
              <span>{error}</span>
              <button type="button" className="btn btn-ghost btn-xs" onClick={() => load(filter)}>
                重试
              </button>
            </div>
          ) : loading && features.length === 0 ? (
            <div className="s2-ledger-empty">正在读取进度账本…</div>
          ) : features.length === 0 ? (
            <div className="s2-ledger-empty">
              {filter === "all"
                ? "当前工程尚未规划特性条目。可点击「添加特性」创建，或在对话中让 AI 生成计划。"
                : "当前筛选条件下暂无特性条目。"}
            </div>
          ) : (
            <div className="s2-feature-list" data-testid="ledger-feature-list">
              {features.map((f) => {
                const isReady = nextReadySet.has(f.id);
                const ev = f.evidence || null;
                const hasEvidence = Boolean(
                  ev &&
                    (ev.testCommand ||
                      ev.evidenceId ||
                      ev.artifactPath ||
                      ev.verifiedLevel ||
                      ev.operationId)
                );
                const isBusy = busyId === f.id;
                const showVerify = verifyTargetId === f.id;
                return (
                  <div
                    key={f.id}
                    className={`s2-feature-item${isReady ? " ready" : ""}`}
                    data-testid={`ledger-item-${f.id}`}
                  >
                    <div className="s2-feature-top">
                      <span className="s2-feature-id mono">{f.id}</span>
                      <span className={`s2-badge ${f.priority.toLowerCase()}`}>{f.priority}</span>
                      <span className={`s2-badge status-${f.status}`}>
                        {f.status === "verified" && <CheckCircle2 size={10} />}
                        {STATUS_LABEL[f.status] || f.status}
                      </span>
                      {isReady && (
                        <span className="s2-badge ready" data-testid={`ledger-ready-${f.id}`}>
                          <Play size={9} /> 可立即推进
                        </span>
                      )}
                      {f.category && <span className="s2-badge">{f.category}</span>}
                    </div>

                    <div className="s2-feature-title">{f.title}</div>

                    {f.dependsOn && f.dependsOn.length > 0 && (
                      <div className="s2-feature-meta">
                        {f.dependsOn.map((dep) => (
                          <span key={dep} className="s2-badge mono">
                            依赖: {dep}
                          </span>
                        ))}
                      </div>
                    )}

                    {f.acceptanceCriteria && f.acceptanceCriteria.length > 0 && (
                      <ul className="s2-feature-criteria">
                        {f.acceptanceCriteria.map((c, idx) => (
                          <li key={idx}>{c}</li>
                        ))}
                      </ul>
                    )}

                    {hasEvidence && ev && (
                      <div className="s2-feature-meta">
                        {ev.testCommand && (
                          <span className="s2-badge evidence mono" title={ev.testCommand}>
                            <ShieldCheck size={9} /> {ev.testCommand}
                          </span>
                        )}
                        {ev.evidenceId && (
                          <span className="s2-badge evidence mono" title={ev.evidenceId}>
                            证据: {ev.evidenceId}
                          </span>
                        )}
                        {ev.artifactPath && (
                          <span className="s2-badge evidence mono" title={ev.artifactPath}>
                            产物: {ev.artifactPath}
                          </span>
                        )}
                        {ev.verifiedLevel && (
                          <span className="s2-badge evidence">{ev.verifiedLevel}</span>
                        )}
                      </div>
                    )}

                    {f.note && <div className="s2-feature-note">备注：{f.note}</div>}

                    <div className="s2-feature-actions">
                      <select
                        className="s2-status-select"
                        aria-label={`更新 ${f.id} 状态`}
                        value={f.status}
                        disabled={isBusy}
                        onChange={(e) =>
                          handleStatusChange(f, e.target.value as ProgressStatus)
                        }
                      >
                        <option value="pending">待做</option>
                        <option value="in_progress">进行中</option>
                        <option value="blocked">阻塞</option>
                        <option value="verified">已验证</option>
                        <option value="dropped">已放弃</option>
                      </select>

                      {f.status !== "verified" && (
                        <button
                          type="button"
                          className="btn btn-sm"
                          style={{ height: 23, fontSize: 10.5, padding: "0 7px" }}
                          disabled={isBusy}
                          onClick={() => {
                            setVerifyTargetId(f.id);
                            setVerifyNote(f.note || "");
                          }}
                        >
                          <CheckCircle2 size={10} />
                          标记已验证
                        </button>
                      )}

                      {isReady && onSendPrompt && (
                        <button
                          type="button"
                          className="btn btn-ghost btn-xs"
                          onClick={() => handleAdvancePrompt(f)}
                        >
                          <Sparkles size={10} />
                          推进此项
                        </button>
                      )}
                      {isBusy && <Loader2 size={11} className="spin" />}
                    </div>

                    {showVerify && (
                      <div className="s2-verify-box" data-testid={`ledger-verify-box-${f.id}`}>
                        <div className="s2-form-title">
                          <ShieldCheck size={11} color="var(--green)" />
                          填写实证说明以标记已验证（防伪门禁）
                        </div>
                        <input
                          className="input mono"
                          placeholder="测试命令或人工验收说明（留空默认 manual_desktop_check）"
                          value={verifyNote}
                          onChange={(e) => setVerifyNote(e.target.value)}
                          aria-label={`实证说明 ${f.id}`}
                          style={{ fontSize: 11, height: 26 }}
                        />
                        <div className="s2-form-actions">
                          <button
                            type="button"
                            className="btn btn-ghost btn-xs"
                            onClick={() => {
                              setVerifyTargetId(null);
                              setVerifyNote("");
                            }}
                          >
                            <X size={10} /> 取消
                          </button>
                          <button
                            type="button"
                            className="btn btn-primary btn-xs"
                            disabled={isBusy}
                            onClick={() => handleConfirmVerify(f)}
                            data-testid={`ledger-verify-confirm-${f.id}`}
                          >
                            {isBusy ? (
                              <Loader2 size={10} className="spin" />
                            ) : (
                              <CheckCircle2 size={10} />
                            )}
                            确认验证完成
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </>
      )}
    </div>
  );
};
