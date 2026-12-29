import React, { useEffect, useRef, useState } from "react";
import {
  Archive,
  History,
  Loader2,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  Square,
} from "lucide-react";
import { api, CancelableOp, isAbortError } from "../api";
import type { SessionWorkflowState } from "../types";

interface Props {
  projectId: string;
  sessionId: string;
  refreshTick: number;
  onToast: (msg: string) => void;
  onRefreshDiff?: () => void;
}

export const WorkflowRunDrawer: React.FC<Props> = ({
  projectId,
  sessionId,
  refreshTick,
  onToast,
  onRefreshDiff,
}) => {
  const [state, setState] = useState<SessionWorkflowState | null>(null);
  const [loading, setLoading] = useState(false);
  const [busyAction, setBusyAction] = useState("");
  const loadSeqRef = useRef(0);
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

  useEffect(() => {
    load();
    return () => {
      loadSeqRef.current += 1;
    };
  }, [sessionId, refreshTick]);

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

  const mem = state?.memory;
  const facts = mem?.facts || {};
  const checkpoints = state?.checkpoints || [];
  const journal = state?.journal || [];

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
          <button className="btn btn-ghost btn-icon sm" onClick={load} title="刷新">
            <RefreshCw size={12} className={loading ? "spin" : ""} />
          </button>
        </div>
      </div>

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
    </div>
  );
};
