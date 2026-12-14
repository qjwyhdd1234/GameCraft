import React, { useState } from "react";
import {
  Bot,
  CheckCircle2,
  ExternalLink,
  Loader2,
  Play,
  RefreshCw,
  Send,
  Square,
  Trash2,
  X,
} from "lucide-react";
import { api } from "../api";
import type { WorkerRole, WorkerTask } from "../types";

interface Props {
  projectId: string;
  workers: WorkerTask[];
  needsYouCount: number;
  workingCount: number;
  open: boolean;
  direction?: "down" | "up";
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
  onToggle,
  onRefresh,
  onOpenWorkerSession,
  onOpenWorkerSnapshot,
  onToast,
}) => {
  const [role, setRole] = useState<WorkerRole>("modeling");
  const [prompt, setPrompt] = useState("");
  const [spawning, setSpawning] = useState(false);
  const [replyDrafts, setReplyDrafts] = useState<Record<string, string>>({});
  const [replyingId, setReplyingId] = useState("");

  const handleSpawn = async () => {
    const clean = prompt.trim();
    if (!clean) return;
    setSpawning(true);
    try {
      const res = await api.spawnWorker({
        project_id: projectId,
        role,
        prompt: clean,
      });
      setPrompt("");
      onRefresh();
      onToast(`已并行派出「${res.worker.roleLabel}」在后台执行`);
    } catch (e: any) {
      onToast(`派发 Worker 失败：${e?.message || String(e)}`);
    } finally {
      setSpawning(false);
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
    <div className="popover-wrap">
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

      {open && (
        <div className={`fleet-popover ${direction === "up" ? "up" : ""}`} onClick={(e) => e.stopPropagation()}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
            <span style={{ fontSize: 12.5, fontWeight: 650, display: "inline-flex", alignItems: "center", gap: 6 }}>
              <Bot size={14} color="var(--cyan)" /> 并行专家团队 · Orchestrator
            </span>
            <div style={{ display: "flex", gap: 4 }}>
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
            <div style={{ fontSize: 10.5, color: "var(--ink-3)" }}>
              {ROLES.find((r) => r.id === role)?.hint}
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
