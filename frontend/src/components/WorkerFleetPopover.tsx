import React, { useEffect, useRef, useState } from "react";
import {
  Bot,
  CheckCircle2,
  ExternalLink,
  GitMerge,
  Loader2,
  Play,
  RefreshCw,
  Send,
  ShieldCheck,
  Square,
  Trash2,
  X,
} from "lucide-react";
import { api, CancelableOp, isAbortError } from "../api";
import type { WorkerRole, WorkerSandboxDiff, WorkerTask } from "../types";

interface Props {
  projectId: string;
  workers: WorkerTask[];
  needsYouCount: number;
  workingCount: number;
  open: boolean;
  direction?: "down" | "up";
  anchor?: "right" | "island";
  hideTrigger?: boolean;
  onToggle: () => void;
  onRefresh: () => void;
  onOpenWorkerSession: (sessionId: string) => void;
  onOpenWorkerSnapshot: (snapshotId: string) => void;
  onToast: (msg: string) => void;
}

const ROLES: Array<{ id: WorkerRole; label: string; hint: string }> = [
  { id: "modeling", label: "3D 建模工", hint: "仅写 assets/ & docs/design，不碰主场景" },
  { id: "scripting", label: "脚本逻辑工", hint: "专注 src/ 客户端与服务端脚本" },
  { id: "map", label: "地图场景工", hint: "持有 Studio 场景独占锁，防并发冲突" },
  { id: "qa", label: "验收质检工", hint: "只读体检、Playtest 报错检查与挑刺" },
];

export const WorkerFleetPopover: React.FC<Props> = ({
  projectId,
  workers,
  needsYouCount,
  workingCount,
  open,
  direction = "down",
  anchor = "right",
  hideTrigger = false,
  onToggle,
  onRefresh,
  onOpenWorkerSession,
  onOpenWorkerSnapshot,
  onToast,
}) => {
  const [role, setRole] = useState<WorkerRole>("modeling");
  const [isolatedMode, setIsolatedMode] = useState(true);
  const [prompt, setPrompt] = useState("");
  const [spawning, setSpawning] = useState(false);
  const [replyDrafts, setReplyDrafts] = useState<Record<string, string>>({});
  const [replyingId, setReplyingId] = useState("");
  const [diffByWorker, setDiffByWorker] = useState<Record<string, WorkerSandboxDiff>>({});
  const [openDiffId, setOpenDiffId] = useState("");
  const [sandboxBusyId, setSandboxBusyId] = useState("");
  const sandboxOpRef = useRef<CancelableOp | null>(null);
  const wrapRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => () => sandboxOpRef.current?.cancel(), []);

  useEffect(() => {
    if (!open) return;
    const onDocDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        onToggle();
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onToggle();
    };
    window.addEventListener("mousedown", onDocDown);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", onDocDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [open, onToggle]);

  const handleSpawn = async () => {
    const clean = prompt.trim();
    if (!clean) return;
    setSpawning(true);
    try {
      const useIso = (role === "modeling" || role === "scripting") ? isolatedMode : false;
      const res = await api.spawnWorker({
        project_id: projectId,
        role,
        prompt: clean,
        isolated: useIso,
      });
      setPrompt("");
      onRefresh();
      onToast(
        useIso
          ? `已在独立沙盒副本中派出「${res.worker.roleLabel}」（验收后再合入主工程）`
          : `已并行派出「${res.worker.roleLabel}」在后台执行`
      );
    } catch (e: any) {
      onToast(`派发 Worker 失败：${e?.message || String(e)}`);
    } finally {
      setSpawning(false);
    }
  };

  const handleToggleSandboxDiff = async (wkId: string) => {
    if (openDiffId === wkId) {
      setOpenDiffId("");
      return;
    }
    sandboxOpRef.current?.cancel();
    const op = new CancelableOp("读取沙盒改动");
    sandboxOpRef.current = op;
    setSandboxBusyId(wkId);
    try {
      const diff = await api.getWorkerSandboxDiff(wkId, op.control);
      if (op.cancelled) return;
      setDiffByWorker((prev) => ({ ...prev, [wkId]: diff }));
      setOpenDiffId(wkId);
    } catch (e: any) {
      if (!op.cancelled && !isAbortError(e)) onToast(`读取沙盒 Diff 失败：${e?.message || String(e)}`);
    } finally {
      if (sandboxOpRef.current === op) sandboxOpRef.current = null;
      if (!op.cancelled) setSandboxBusyId("");
    }
  };

  const handleMergeSandbox = async (wkId: string) => {
    sandboxOpRef.current?.cancel();
    const op = new CancelableOp("合入沙盒改动");
    sandboxOpRef.current = op;
    setSandboxBusyId(wkId);
    try {
      const res = await api.mergeWorkerSandbox(wkId, op.control);
      if (op.cancelled) return;
      setOpenDiffId((cur) => (cur === wkId ? "" : cur));
      onRefresh();
      onToast(`已安全合入 ${res.mergedCount} 个改动文件到主工程（已自动备份被覆盖文件）`);
    } catch (e: any) {
      if (!op.cancelled && !isAbortError(e)) onToast(`合入失败：${e?.message || String(e)}`);
    } finally {
      if (sandboxOpRef.current === op) sandboxOpRef.current = null;
      if (!op.cancelled) setSandboxBusyId("");
    }
  };

  const handleDiscardSandbox = async (wkId: string) => {
    sandboxOpRef.current?.cancel();
    const op = new CancelableOp("丢弃沙盒副本");
    sandboxOpRef.current = op;
    setSandboxBusyId(wkId);
    try {
      await api.discardWorkerSandbox(wkId, op.control);
      if (op.cancelled) return;
      setOpenDiffId((cur) => (cur === wkId ? "" : cur));
      onRefresh();
      onToast("已丢弃该 Worker 沙盒副本，主工程零污染");
    } catch (e: any) {
      if (!op.cancelled && !isAbortError(e)) onToast(`丢弃失败：${e?.message || String(e)}`);
    } finally {
      if (sandboxOpRef.current === op) sandboxOpRef.current = null;
      if (!op.cancelled) setSandboxBusyId("");
    }
  };

  const handleReply = async (wkId: string) => {
    const ans = (replyDrafts[wkId] || "").trim();
    if (!ans) return;
    setReplyingId(wkId);
    try {
      await api.replyWorker(wkId, ans);
      setReplyDrafts((prev) => ({ ...prev, [wkId]: "" }));
      onRefresh();
      onToast("已回复该 Worker，正在后台继续推进");
    } catch (e: any) {
      onToast(`回复失败：${e?.message || String(e)}`);
    } finally {
      setReplyingId("");
    }
  };

  const dotClass =
    needsYouCount > 0 ? "needs-you" : workingCount > 0 ? "working" : workers.length > 0 ? "done" : "";

  const pillLabel =
    needsYouCount > 0
      ? `等你拍板 (${needsYouCount})`
      : workingCount > 0
      ? `并行中 (${workingCount})`
      : `并行团队${workers.length > 0 ? ` (${workers.length})` : ""}`;

  return (
    <div className="popover-wrap" ref={wrapRef}>
      {!hideTrigger && (
        <button
          type="button"
          className={`${direction === "up" ? "sb-item" : "status-pill fleet-pill"} ${dotClass}`}
          onClick={onToggle}
          title="多 Agent 并行分工与 Needs-You 确认收件箱"
        >
          <span className={`fleet-dot ${dotClass}`} />
          <Bot size={11} />
          <span className="label">{pillLabel}</span>
        </button>
      )}

      {open && (
        <div
          className={`fleet-popover ${direction === "up" ? "up" : ""} ${hideTrigger ? (anchor === "island" ? "island-center" : "floating-top") : ""}`}
          onClick={(e) => e.stopPropagation()}
        >
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
            <span style={{ fontSize: 12.5, fontWeight: 650, display: "inline-flex", alignItems: "center", gap: 6 }}>
              <Bot size={14} color="var(--cyan)" /> 并行专家团队 · Orchestrator
            </span>
            <div style={{ display: "flex", gap: 4, alignItems: "center" }}>
              {workingCount > 0 && (
                <button
                  type="button"
                  className="btn btn-danger-ghost btn-sm"
                  style={{ height: 22, padding: "0 7px", fontSize: 10.5 }}
                  onClick={async () => {
                    await api.cancelAllWorkers();
                    onRefresh();
                    onToast("已全部停止后台并行 Worker");
                  }}
                  title="立即停止所有运行中/排队中的后台 Worker"
                >
                  <Square size={9} fill="currentColor" /> 全部停止
                </button>
              )}
              <button className="btn btn-ghost btn-icon sm" onClick={onRefresh} title="刷新状态">
                <RefreshCw size={11} />
              </button>
              <button className="btn btn-ghost btn-icon sm" onClick={onToggle}>
                <X size={12} />
              </button>
            </div>
          </div>

          {/* Quick Role + Task Dispatcher */}
          <div className="fleet-spawn-box">
            <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
              {ROLES.map((r) => (
                <button
                  key={r.id}
                  type="button"
                  className={`btn btn-sm ${role === r.id ? "btn-primary" : ""}`}
                  style={{ height: 22, padding: "0 7px", fontSize: 10.5 }}
                  onClick={() => setRole(r.id)}
                  title={r.hint}
                >
                  {r.label}
                </button>
              ))}
            </div>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
              <div style={{ fontSize: 10.5, color: "var(--ink-3)" }}>
                {ROLES.find((r) => r.id === role)?.hint}
              </div>
              {(role === "modeling" || role === "scripting") && (
                <button
                  type="button"
                  className={`pick-mini ${isolatedMode ? "use active" : ""}`}
                  onClick={() => setIsolatedMode((v) => !v)}
                  title="开启后 Worker 在独立副本工作，改坏直接丢弃、验收通过再合入主工程"
                >
                  <ShieldCheck size={10} /> {isolatedMode ? "副本隔离: 开" : "直写主目录"}
                </button>
              )}
            </div>
            <div style={{ display: "flex", gap: 6 }}>
              <input
                className="input"
                style={{ flex: 1, height: 28, fontSize: 11.5 }}
                placeholder="派发独立后台任务，例如：用 Sculta 做一座风车瞭望塔四视图…"
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                onKeyDown={(e) => {
                  if ((e.nativeEvent as any).isComposing) return;
                  if (e.key === "Enter") {
                    e.preventDefault();
                    handleSpawn();
                  }
                }}
              />
              <button
                className="btn btn-primary btn-sm"
                disabled={spawning || !prompt.trim()}
                onClick={handleSpawn}
              >
                {spawning ? <Loader2 size={12} className="spin" /> : <Play size={11} />}
                派发
              </button>
            </div>
          </div>

          {/* Live Worker Cards */}
          <div className="fleet-list">
            {workers.length === 0 ? (
              <div style={{ fontSize: 11.5, color: "var(--ink-3)", textAlign: "center", padding: "14px 8px" }}>
                暂无并行 Worker。可同时派「3D 建模工」和「脚本逻辑工」后台推进，互不干扰。
              </div>
            ) : (
              workers.map((w) => (
                <div key={w.id} className={`fleet-card st-${w.status}`}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <span className={`fleet-dot ${w.status === "needs_you" ? "needs-you" : w.status === "working" || w.status === "queued" ? "working" : w.status === "error" ? "error" : "done"}`} />
                    <span className="model-badge-mini">{w.badge}</span>
                    {w.isolated && (
                      <span className="model-badge-mini" style={{ color: "var(--cyan)" }} title="在独立沙盒副本中运行">
                        {w.sandboxState === "merged" ? "已合入" : w.sandboxState === "discarded" ? "已丢弃" : "沙盒"}
                      </span>
                    )}
                    <span style={{ flex: 1, fontSize: 11.5, fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {w.title}
                    </span>
                    <span style={{ fontSize: 10, color: "var(--ink-3)" }}>
                      {w.status === "working"
                        ? "执行中"
                        : w.status === "queued"
                        ? "排队中"
                        : w.status === "needs_you"
                        ? "等你拍板"
                        : w.status === "done"
                        ? "已完成"
                        : w.status === "error"
                        ? "报错"
                        : "已取消"}
                    </span>
                  </div>

                  <div style={{ fontSize: 11, color: "var(--ink-2)", lineHeight: 1.45 }}>
                    {w.statusText}
                  </div>

                  {w.status === "needs_you" && (
                    <div className="fleet-needs-box">
                      <div style={{ fontSize: 11, color: "#fde68a", lineHeight: 1.45, marginBottom: 5 }}>
                        {w.question || w.summary}
                      </div>
                      <div style={{ display: "flex", gap: 5 }}>
                        <input
                          className="input"
                          style={{ flex: 1, height: 26, fontSize: 11 }}
                          placeholder="输入你的决定或答复…"
                          value={replyDrafts[w.id] || ""}
                          onChange={(e) => setReplyDrafts((p) => ({ ...p, [w.id]: e.target.value }))}
                          onKeyDown={(e) => {
                            if ((e.nativeEvent as any).isComposing) return;
                            if (e.key === "Enter") handleReply(w.id);
                          }}
                        />
                        <button
                          className="btn btn-primary btn-sm"
                          disabled={replyingId === w.id || !(replyDrafts[w.id] || "").trim()}
                          onClick={() => handleReply(w.id)}
                        >
                          <Send size={10} /> 回复
                        </button>
                      </div>
                    </div>
                  )}

                  {w.summary && w.status === "done" && (
                    <div style={{ fontSize: 10.5, color: "var(--ink-3)", maxHeight: 46, overflow: "hidden", lineHeight: 1.4 }}>
                      {w.summary}
                    </div>
                  )}

                  {w.isolated && w.sandboxState === "ready_to_merge" && (
                    <div className="sandbox-merge-box">
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6, flexWrap: "wrap" }}>
                        <span style={{ fontSize: 10.5, color: w.sandboxQaPassed === false ? "var(--pin)" : "var(--green)", fontWeight: 600 }}>
                          {w.sandboxChangedCount || 0} 个副本改动 · {w.sandboxQaPassed === false ? "QA 发现问题" : "QA 已通过"}
                        </span>
                        <div style={{ display: "flex", gap: 4 }}>
                          {sandboxBusyId === w.id ? (
                            <button
                              type="button"
                              className="btn btn-danger-ghost btn-sm"
                              style={{ height: 21, padding: "0 6px", fontSize: 10.5 }}
                              onClick={() => {
                                sandboxOpRef.current?.cancel();
                                sandboxOpRef.current = null;
                                setSandboxBusyId("");
                              }}
                            >
                              <Square size={8} fill="currentColor" /> 停止
                            </button>
                          ) : (
                            <>
                              <button
                                type="button"
                                className="btn btn-ghost btn-sm"
                                style={{ height: 21, padding: "0 6px", fontSize: 10.5 }}
                                onClick={() => handleToggleSandboxDiff(w.id)}
                              >
                                {openDiffId === w.id ? "收起 Diff" : "看改动"}
                              </button>
                              <button
                                type="button"
                                className="btn btn-primary btn-sm"
                                style={{ height: 21, padding: "0 7px", fontSize: 10.5 }}
                                onClick={() => handleMergeSandbox(w.id)}
                                title="验收通过，将沙盒改动原子合入主工程（自动备份原文件）"
                              >
                                <GitMerge size={10} /> 合入主工程
                              </button>
                              <button
                                type="button"
                                className="btn btn-danger-ghost btn-sm"
                                style={{ height: 21, padding: "0 6px", fontSize: 10.5 }}
                                onClick={() => handleDiscardSandbox(w.id)}
                                title="放弃改动并删除沙盒副本，主工程零污染"
                              >
                                丢弃
                              </button>
                            </>
                          )}
                        </div>
                      </div>
                      {openDiffId === w.id && diffByWorker[w.id] && (
                        <div className="sandbox-diff-preview mono">
                          {diffByWorker[w.id].files.slice(0, 12).map((f) => (
                            <div key={f.path} style={{ marginBottom: 4 }}>
                              <div style={{ color: f.status === "added" ? "var(--green)" : f.status === "deleted" ? "var(--pin)" : "var(--cyan)" }}>
                                [{f.status === "added" ? "+" : f.status === "deleted" ? "-" : "~"}] {f.path}
                              </div>
                              {f.diff && (
                                <pre style={{ margin: "2px 0 0", whiteSpace: "pre-wrap", fontSize: 9.5, color: "var(--ink-2)", maxHeight: 80, overflowY: "auto" }}>
                                  {f.diff.slice(0, 600)}
                                </pre>
                              )}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  )}

                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6, marginTop: 2 }}>
                    <div style={{ display: "flex", gap: 4 }}>
                      <button
                        className="btn btn-ghost btn-sm"
                        style={{ height: 21, padding: "0 6px", fontSize: 10.5 }}
                        onClick={() => {
                          onOpenWorkerSession(w.sessionId);
                          onToggle();
                        }}
                      >
                        <ExternalLink size={10} /> 看详情
                      </button>
                      {w.snapshotId && (
                        <button
                          className="btn btn-ghost btn-sm"
                          style={{ height: 21, padding: "0 6px", fontSize: 10.5, color: "var(--cyan)" }}
                          onClick={() => {
                            onOpenWorkerSnapshot(w.snapshotId);
                            onToggle();
                          }}
                        >
                          <CheckCircle2 size={10} /> 看结果图
                        </button>
                      )}
                    </div>
                    <div style={{ display: "flex", gap: 4 }}>
                      {(w.status === "working" || w.status === "queued") && (
                        <button
                          className="btn btn-danger-ghost btn-sm"
                          style={{ height: 21, padding: "0 6px", fontSize: 10.5 }}
                          onClick={async () => {
                            await api.cancelWorker(w.id);
                            onRefresh();
                          }}
                        >
                          <Square size={9} fill="currentColor" /> 停止
                        </button>
                      )}
                      {w.status !== "working" && (
                        <button
                          className="btn btn-ghost btn-icon sm"
                          style={{ width: 21, height: 21 }}
                          onClick={async () => {
                            await api.deleteWorker(w.id);
                            onRefresh();
                          }}
                          title="移除记录"
                        >
                          <Trash2 size={10} />
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      )}
    </div>
  );
};
