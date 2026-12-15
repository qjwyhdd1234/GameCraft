import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  Circle,
  Loader2,
  Play,
  Plus,
  RefreshCw,
  Square,
  Trash2,
  XCircle,
} from "lucide-react";
import { api, CancelableOp, isAbortError, type ReqControl } from "../api";

interface BuildStepItem {
  id?: string;
  title: string;
  status: string;
  note?: string;
  proofPath?: string;
}

interface Props {
  projectId: string;
  sending: boolean;
  builds: {
    summary?: string;
    updatedAt?: string;
    steps: BuildStepItem[];
    boards?: Array<{ name: string; path: string; url: string }>;
    proofs: Array<{ name: string; path: string }>;
  };
  onRefresh: () => void;
  onToggleStep: (stepId: string, curStatus: string) => void;
  onStartFeatureBuild: (goal: string, planOnly?: boolean, ctrl?: ReqControl) => Promise<void> | void;
  onResumeBuild: () => void;
  onStopBuild?: () => void;
  onRunStep: (step: BuildStepItem) => void;
  onDeleteStep: (stepId: string) => void;
  onImportProof: (relPath: string, name: string) => void;
}

export const BuildsDrawer: React.FC<Props> = ({
  projectId,
  sending,
  builds,
  onRefresh,
  onToggleStep,
  onStartFeatureBuild,
  onResumeBuild,
  onStopBuild,
  onRunStep,
  onDeleteStep,
  onImportProof,
}) => {
  const [goalInput, setGoalInput] = useState("");
  const [planningOnly, setPlanningOnly] = useState(false);
  const planOpRef = useRef<CancelableOp | null>(null);

  useEffect(() => () => planOpRef.current?.cancel(), []);

  const stats = useMemo(() => {
    const steps = builds.steps || [];
    const done = steps.filter((s) => s.status === "done").length;
    const next =
      steps.find((s) => s.status === "in_progress") ||
      steps.find((s) => s.status === "failed") ||
      steps.find((s) => s.status === "pending") ||
      null;
    return { total: steps.length, done, next };
  }, [builds.steps]);

  const handleCreate = async (planOnly: boolean) => {
    const trimmed = goalInput.trim();
    if (!trimmed) return;
    if (!planOnly && sending) return;
    if (planOnly) {
      planOpRef.current?.cancel();
      const op = new CancelableOp("拆解功能清单");
      planOpRef.current = op;
      setPlanningOnly(true);
      try {
        await onStartFeatureBuild(trimmed, true, op.control);
        if (!op.cancelled) setGoalInput("");
      } catch (e: any) {
        if (op.cancelled || isAbortError(e)) return;
        // Error toast handled by parent
      } finally {
        if (planOpRef.current === op) planOpRef.current = null;
        if (!op.cancelled) setPlanningOnly(false);
      }
      return;
    }
    setGoalInput("");
    onStartFeatureBuild(trimmed, false);
  };

  return (
    <div style={{ flex: 1, overflowY: "auto", padding: 16, display: "flex", flexDirection: "column", gap: 14 }}>
      {/* Header */}
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <span style={{ fontSize: 13, fontWeight: 650 }}>功能构建清单</span>
          <span className="wf-tag ok">
            {stats.done}/{stats.total} 已验收
          </span>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
          {sending && onStopBuild && (
            <button
              className="btn btn-danger-ghost btn-sm"
              onClick={onStopBuild}
              title="立即手动停止正在运行的功能构建与实机验收"
            >
              <Square size={10} fill="currentColor" /> 停止构建
            </button>
          )}
          {stats.next && !sending && (
            <button
              className="btn btn-primary btn-sm"
              onClick={onResumeBuild}
              title={`从「${stats.next.title}」起持续推进剩余未完成项并自动验收打勾`}
            >
              <Play size={11} fill="currentColor" /> 断点续建
            </button>
          )}
          <button className="btn btn-ghost btn-icon sm" onClick={onRefresh} title="刷新构建进度">
            <RefreshCw size={12} />
          </button>
        </div>
      </div>

      {/* New Feature Build quick launcher */}
      <div className="wf-card" style={{ gap: 8 }}>
        <div style={{ fontSize: 11.5, fontWeight: 600, color: "var(--ink-2)" }}>
          新建功能构建（自动拆解 → 写入清单 → 逐项开发 + Playtest 实机验收 + 自动打勾）
        </div>
        <div style={{ display: "flex", gap: 6 }}>
          <input
            className="input"
            style={{ flex: 1, height: 30, fontSize: 12 }}
            placeholder="描述要构建的新功能（如：宠物跟随与喂食系统、商店抽卡 UI…）"
            value={goalInput}
            onChange={(e) => setGoalInput(e.target.value)}
            onKeyDown={(e) => {
              if ((e.nativeEvent as any).isComposing) return;
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                if (!sending) handleCreate(false);
              }
            }}
          />
          {planningOnly ? (
            <button
              type="button"
              className="btn btn-danger-ghost btn-sm"
              style={{ height: 30 }}
              onClick={() => {
                planOpRef.current?.cancel();
                planOpRef.current = null;
                setPlanningOnly(false);
              }}
              title="手动停止拆解"
            >
              <Square size={10} fill="currentColor" />
              停止
            </button>
          ) : (
            <button
              type="button"
              className="btn btn-sm"
              style={{ height: 30 }}
              disabled={!goalInput.trim()}
              onClick={() => handleCreate(true)}
              title="只拆解加入清单，稍后再点执行"
            >
              <Plus size={12} />
              仅拆解
            </button>
          )}
          {sending && onStopBuild ? (
            <button
              type="button"
              className="btn btn-danger-ghost btn-sm"
              style={{ height: 30 }}
              onClick={onStopBuild}
              title="立即手动停止当前构建"
            >
              <Square size={10} fill="currentColor" /> 停止
            </button>
          ) : (
            <button
              type="button"
              className="btn btn-primary btn-sm"
              style={{ height: 30 }}
              disabled={!goalInput.trim() || sending}
              onClick={() => handleCreate(false)}
              title="拆解并立刻以「持续」模式开始构建与验收"
            >
              <Play size={11} fill="currentColor" /> 构建
            </button>
          )}
        </div>
      </div>

      {/* Summary */}
      {builds.summary && (
        <div
          style={{
            fontSize: 12,
            color: "var(--ink)",
            background: "var(--accent-soft)",
            border: "1px solid var(--border-strong)",
            borderRadius: 8,
            padding: "9px 12px",
            lineHeight: 1.55,
          }}
        >
          {builds.summary}
        </div>
      )}

      {/* Steps List */}
      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        {builds.steps.length === 0 ? (
          <div style={{ fontSize: 12, color: "var(--ink-3)", padding: "12px 4px" }}>
            暂无功能构建项。在上方输入新功能需求，或在对话输入 <code className="mono">/build 需求描述</code> 即可自动建单并推进。
          </div>
        ) : (
          builds.steps.map((st, idx) => {
            const isDone = st.status === "done";
            const isProg = st.status === "in_progress";
            const isFail = st.status === "failed";
            return (
              <div key={st.id || idx} className="wf-row" style={{ alignItems: "flex-start" }}>
                <button
                  type="button"
                  className="btn btn-ghost btn-icon sm"
                  style={{ width: 20, height: 20, marginTop: 1, flexShrink: 0 }}
                  onClick={() => st.id && onToggleStep(st.id, st.status)}
                  title="点击切换完成状态"
                >
                  {isDone ? (
                    <CheckCircle2 size={14} color="var(--green)" />
                  ) : isProg ? (
                    <Loader2 size={13} className="spin" color="var(--accent)" />
                  ) : isFail ? (
                    <XCircle size={14} color="var(--pin)" />
                  ) : (
                    <Circle size={13} color="var(--ink-3)" />
                  )}
                </button>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div
                    style={{
                      fontWeight: 550,
                      fontSize: 12,
                      color: isDone ? "var(--ink-2)" : "var(--ink)",
                      textDecoration: isDone ? "line-through" : "none",
                    }}
                  >
                    {st.title}
                  </div>
                  {st.note && (
                    <div style={{ fontSize: 11, color: "var(--ink-3)", marginTop: 2, lineHeight: 1.45 }}>
                      {st.note}
                    </div>
                  )}
                  {st.proofPath && (
                    <button
                      type="button"
                      className="wf-pill mono"
                      style={{ marginTop: 5, cursor: "pointer" }}
                      onClick={() => onImportProof(st.proofPath!, st.title)}
                    >
                      📷 查看验收证明图 ({st.proofPath.split("/").slice(-1)[0]})
                    </button>
                  )}
                </div>
                <div style={{ display: "flex", gap: 3, flexShrink: 0 }}>
                  {!isDone && (
                    <button
                      type="button"
                      className="btn btn-sm"
                      style={{ height: 24, fontSize: 11, padding: "0 7px" }}
                      disabled={sending}
                      onClick={() => onRunStep(st)}
                      title="由 AI 执行此项并跑实机门禁验收，通过后自动打勾"
                    >
                      <Play size={10} /> 执行
                    </button>
                  )}
                  {st.id && (
                    <button
                      type="button"
                      className="btn btn-ghost btn-icon sm"
                      style={{ width: 24, height: 24 }}
                      onClick={() => onDeleteStep(st.id!)}
                      title="删除此项"
                    >
                      <Trash2 size={11} color="var(--ink-3)" />
                    </button>
                  )}
                </div>
              </div>
            );
          })
        )}
      </div>

      {/* Latest Proofs */}
      {builds.proofs.length > 0 && (
        <>
          <div style={{ fontSize: 11.5, fontWeight: 600, color: "var(--ink-3)", marginTop: 4 }}>
            最新实机证明图（点击直接导入实机点选）
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(145px, 1fr))", gap: 8 }}>
            {builds.proofs.slice(0, 12).map((pf) => (
              <div
                key={pf.path}
                className="msg-snap-card"
                style={{ marginTop: 0 }}
                onClick={() => onImportProof(pf.path, pf.name)}
              >
                <img
                  src={api.thumbUrl(pf.path, projectId, 320)}
                  alt={pf.name}
                  style={{ width: "100%", height: 88, objectFit: "cover", display: "block" }}
                  loading="lazy"
                />
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
};
