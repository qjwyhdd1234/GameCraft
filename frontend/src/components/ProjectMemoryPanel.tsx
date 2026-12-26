import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  Bookmark,
  CheckCircle2,
  Database,
  Edit3,
  EyeOff,
  FileCode2,
  RefreshCw,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { api } from "../api";
import type {
  ProjectMemoryItem,
  ProjectMemoryScopeMode,
  ProjectMemoryState,
  SessionMemory,
} from "../types";

export interface ProjectMemoryPanelProps {
  projectId: string;
  projectName?: string;
  sessionId?: string;
  sessionMemory?: SessionMemory | null;
  personalPreferenceText?: string;
  referencedMemoryIds?: string[];
  enabled: boolean;
  scopeMode: ProjectMemoryScopeMode;
  settingsBusy?: boolean;
  settingsError?: string | null;
  onToggleEnabled: (next: boolean) => void | Promise<void>;
  onChangeScopeMode: (next: ProjectMemoryScopeMode) => void | Promise<void>;
  onSyncSettings?: (settings: { enabled: boolean; mode: ProjectMemoryScopeMode }) => void;
  onToast?: (msg: string) => void;
  onOpenFile?: (relPath: string) => void;
  onOpenReceipt?: (opId: string) => void;
}

const STATE_META: Record<ProjectMemoryState, { label: string; tone: string }> = {
  fresh: { label: "有效", tone: "is-fresh" },
  stale: { label: "已过期", tone: "is-stale" },
  unknown: { label: "待核实", tone: "is-unknown" },
  superseded: { label: "已替代", tone: "is-superseded" },
  conflict: { label: "有冲突", tone: "is-conflict" },
  forgotten: { label: "已遗忘", tone: "is-forgotten" },
};

const AUTHORITY_LABELS: Record<string, string> = {
  candidate: "候选建议",
  confirmed: "用户已确认",
  verified_fact: "宿主已核验",
};

const CATEGORY_LABELS: Record<string, string> = {
  decision: "项目决定",
  architecture: "架构",
  asset: "资产",
  bug_fix: "修复",
  preference: "偏好",
  journal: "日志",
  milestone: "里程碑",
};

function makeRequestId(prefix: string): string {
  return `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
}

function formatTime(raw?: string | null): string {
  if (!raw) return "尚未验证";
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return String(raw);
  return d.toLocaleString("zh-CN", { hour12: false });
}

export const ProjectMemoryPanel: React.FC<ProjectMemoryPanelProps> = ({
  projectId,
  projectName,
  sessionId,
  sessionMemory,
  personalPreferenceText,
  referencedMemoryIds = [],
  enabled,
  scopeMode,
  settingsBusy = false,
  settingsError = null,
  onToggleEnabled,
  onChangeScopeMode,
  onSyncSettings,
  onToast,
  onOpenFile,
  onOpenReceipt,
}) => {
  const [items, setItems] = useState<ProjectMemoryItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [conflictBanner, setConflictBanner] = useState<string | null>(null);
  const [stateFilter, setStateFilter] = useState<"all" | ProjectMemoryState>("all");
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [memoryEpoch, setMemoryEpoch] = useState<number | undefined>(undefined);
  const [rebuilding, setRebuilding] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [editContent, setEditContent] = useState("");
  const [savingId, setSavingId] = useState<string | null>(null);
  const [confirmForgetId, setConfirmForgetId] = useState<string | null>(null);
  const [forgettingId, setForgettingId] = useState<string | null>(null);

  const reqGenRef = useRef(0);

  const loadMemories = useCallback(
    async (opts?: { cursor?: string; append?: boolean; state?: "all" | ProjectMemoryState }) => {
      if (!projectId || !enabled || scopeMode === "off") {
        setItems([]);
        setNextCursor(null);
        setError(null);
        return;
      }
      const myGen = ++reqGenRef.current;
      const targetState = opts?.state ?? stateFilter;
      setLoading(true);
      setError(null);
      try {
        const res = await api.listProjectMemories(projectId, {
          state: targetState,
          cursor: opts?.cursor,
          limit: 50,
        });
        if (myGen !== reqGenRef.current) return;
        setMemoryEpoch(res.memoryEpoch);
        setNextCursor(res.nextCursor ?? null);
        setItems((prev) => (opts?.append ? [...prev, ...res.items] : res.items));
        if (typeof res.enabled === "boolean" && res.mode) {
          onSyncSettings?.({ enabled: res.enabled, mode: res.mode });
        }
      } catch (err: any) {
        if (myGen !== reqGenRef.current) return;
        const status = err?.status;
        if (status === 403) {
          setError("无权访问此工程记忆（工程隔离保护已拦截）");
        } else {
          setError(err?.message || "读取项目记忆失败");
        }
        if (!opts?.append) setItems([]);
      } finally {
        if (myGen === reqGenRef.current) setLoading(false);
      }
    },
    [projectId, enabled, scopeMode, stateFilter]
  );

  useEffect(() => {
    setConflictBanner(null);
    setEditingId(null);
    setConfirmForgetId(null);
    if (enabled && scopeMode !== "off") {
      void loadMemories();
    } else {
      reqGenRef.current += 1;
      setItems([]);
      setNextCursor(null);
      setError(null);
    }
  }, [projectId, enabled, scopeMode, stateFilter, loadMemories]);

  const refSet = useMemo(() => new Set(referencedMemoryIds), [referencedMemoryIds]);

  const projectDecisions = useMemo(
    () => items.filter((it) => it.category !== "preference" && it.state !== "forgotten"),
    [items]
  );

  const preferenceItems = useMemo(
    () => items.filter((it) => it.category === "preference" && it.state !== "forgotten"),
    [items]
  );

  const referencedItems = useMemo(
    () => items.filter((it) => refSet.has(it.memoryId)),
    [items, refSet]
  );

  const startEdit = (item: ProjectMemoryItem) => {
    setConflictBanner(null);
    setEditingId(item.memoryId);
    setEditTitle(item.title);
    setEditContent(item.content);
  };

  const submitUpdate = async (
    item: ProjectMemoryItem,
    patch: { title?: string; content?: string; pinned?: boolean; authority?: "confirmed" | "candidate" }
  ) => {
    setSavingId(item.memoryId);
    setConflictBanner(null);
    setError(null);
    try {
      await api.updateProjectMemory(projectId, item.memoryId, {
        ...patch,
        expectedRevision: item.revision,
        requestId: makeRequestId("mem_upd"),
      });
      setEditingId(null);
      onToast?.("已更新项目记忆");
      await loadMemories();
    } catch (err: any) {
      if (err?.status === 409) {
        const serverRev = err?.body?.currentRevision;
        const revHint = typeof serverRev === "number" ? `（当前修订 r${serverRev}）` : "";
        setConflictBanner(
          `记忆「${item.title || item.memoryId}」版本已变化${revHint}（409 冲突）：未覆盖最新修订。请重新加载后再编辑。`
        );
      } else if (err?.status === 403) {
        setError("更新被拒绝：工程作用域不匹配或无权限（403）");
      } else {
        setError(err?.message || "更新项目记忆失败");
      }
    } finally {
      setSavingId(null);
    }
  };

  const confirmForget = async (item: ProjectMemoryItem) => {
    setForgettingId(item.memoryId);
    setError(null);
    try {
      await api.forgetProjectMemory(projectId, item.memoryId, {
        requestId: makeRequestId("mem_forget"),
        expectedRevision: item.revision,
      });
      setConfirmForgetId(null);
      setItems((prev) => prev.filter((it) => it.memoryId !== item.memoryId));
      onToast?.("已执行逻辑遗忘（不影响原工程源码）");
    } catch (err: any) {
      if (err?.status === 409) {
        setConflictBanner(
          `记忆「${item.title || item.memoryId}」版本已变化（409 冲突），未执行遗忘。请刷新后再操作。`
        );
      } else if (err?.status === 403) {
        setError("遗忘被拒绝：工程作用域不匹配（403）");
      } else {
        setError(err?.message || "遗忘项目记忆失败");
      }
    } finally {
      setForgettingId(null);
    }
  };

  const handleRebuildIndex = async () => {
    if (!projectId || rebuilding) return;
    setRebuilding(true);
    setError(null);
    try {
      const res = await api.rebuildProjectMemoryIndex(projectId);
      if (res?.ok) {
        onToast?.(
          `已重建工程派生索引${typeof res.indexedNodes === "number" ? `（${res.indexedNodes} 个节点）` : ""}`
        );
        await loadMemories();
      } else {
        setError(res?.error || "重建索引未成功");
      }
    } catch (err: any) {
      setError(err?.message || "重建索引接口不可用");
    } finally {
      setRebuilding(false);
    }
  };

  const renderItemCard = (item: ProjectMemoryItem) => {
    const meta = STATE_META[item.state] || STATE_META.unknown;
    const isEditing = editingId === item.memoryId;
    const isConfirmingForget = confirmForgetId === item.memoryId;
    const isBusy = savingId === item.memoryId || forgettingId === item.memoryId;
    const isReferenced = refSet.has(item.memoryId);

    return (
      <article
        key={item.memoryId}
        className={`pm-card ${isReferenced ? "is-referenced" : ""}`}
        data-testid={`memory-card-${item.memoryId}`}
      >
        <div className="pm-card-head">
          <div className="pm-card-title-row">
            <strong>{item.title || item.memoryId}</strong>
            <span className={`pm-badge ${meta.tone}`} data-testid={`memory-state-${item.memoryId}`}>
              {meta.label}
            </span>
            {item.authority && (
              <span className="pm-badge is-authority">
                {AUTHORITY_LABELS[item.authority] || item.authority}
              </span>
            )}
            <span className="pm-badge is-cat">
              {CATEGORY_LABELS[item.category] || item.category}
            </span>
            {isReferenced && <span className="pm-badge is-ref">本轮已引用</span>}
          </div>
          <span className="pm-rev">r{item.revision}</span>
        </div>

        {isEditing ? (
          <div className="pm-edit-form">
            <input
              type="text"
              aria-label="记忆标题"
              value={editTitle}
              onChange={(e) => setEditTitle(e.target.value)}
            />
            <textarea
              aria-label="记忆内容"
              rows={3}
              value={editContent}
              onChange={(e) => setEditContent(e.target.value)}
            />
            <div className="pm-actions">
              <button
                type="button"
                className="btn btn-primary sm"
                disabled={isBusy}
                data-testid={`memory-save-${item.memoryId}`}
                onClick={() =>
                  void submitUpdate(item, { title: editTitle.trim(), content: editContent.trim() })
                }
              >
                保存修订
              </button>
              <button
                type="button"
                className="btn btn-ghost sm"
                onClick={() => setEditingId(null)}
              >
                取消
              </button>
            </div>
          </div>
        ) : (
          <p className="pm-content">{item.content}</p>
        )}

        <div className="pm-meta">
          <span>最后验证：{formatTime(item.lastValidatedAt)}</span>
          {item.sourceRevision && <span>基线：{item.sourceRevision}</span>}
          {item.origin && <span>来源：{item.origin}</span>}
        </div>

        {item.conflictDetail && (
          <div className="pm-inline-warn" role="alert">
            <AlertTriangle size={12} /> {item.conflictDetail}
          </div>
        )}

        {(item.dependencies?.length || 0) > 0 && (
          <div className="pm-deps">
            {item.dependencies!.map((dep, idx) => (
              <button
                key={`${dep.sourceKind}:${dep.sourceRef}:${idx}`}
                type="button"
                className="pm-link-chip"
                onClick={() => onOpenFile?.(dep.sourceRef)}
              >
                <FileCode2 size={11} /> {dep.sourceRef}
                {dep.dependencyMode === "hard" ? " · 硬依赖" : ""}
              </button>
            ))}
          </div>
        )}

        {(item.evidenceRefs?.length || 0) > 0 && (
          <div className="pm-deps">
            {item.evidenceRefs!.map((ev) => (
              <button
                key={ev}
                type="button"
                className="pm-link-chip"
                onClick={() => onOpenReceipt?.(ev)}
              >
                证据：{ev}
              </button>
            ))}
          </div>
        )}

        {isConfirmingForget ? (
          <div className="pm-forget-confirm" role="alert" data-testid={`memory-forget-confirm-${item.memoryId}`}>
            <p>
              <strong>确认逻辑遗忘？</strong>
              将立即从检索、缓存与后续摘要中排除；不会删除原工程源码、聊天记录或历史备份。
            </p>
            <div className="pm-actions">
              <button
                type="button"
                className="btn btn-danger sm"
                disabled={isBusy}
                data-testid={`memory-forget-submit-${item.memoryId}`}
                onClick={() => void confirmForget(item)}
              >
                确认逻辑遗忘
              </button>
              <button
                type="button"
                className="btn btn-ghost sm"
                onClick={() => setConfirmForgetId(null)}
              >
                取消
              </button>
            </div>
          </div>
        ) : (
          <div className="pm-actions">
            <button
              type="button"
              className="btn btn-ghost sm"
              disabled={isBusy || item.state === "forgotten"}
              data-testid={`memory-edit-${item.memoryId}`}
              onClick={() => startEdit(item)}
            >
              <Edit3 size={12} /> 编辑
            </button>
            <button
              type="button"
              className="btn btn-ghost sm"
              disabled={isBusy || item.authority === "confirmed"}
              data-testid={`memory-confirm-${item.memoryId}`}
              onClick={() => void submitUpdate(item, { authority: "confirmed" })}
            >
              <ShieldCheck size={12} /> 确认
            </button>
            <button
              type="button"
              className="btn btn-ghost sm"
              disabled={isBusy}
              onClick={() => void submitUpdate(item, { pinned: !item.pinned })}
            >
              <Bookmark size={12} /> {item.pinned ? "取消固定" : "固定"}
            </button>
            <button
              type="button"
              className="btn btn-ghost sm"
              disabled={isBusy}
              data-testid={`memory-forget-${item.memoryId}`}
              onClick={() => setConfirmForgetId(item.memoryId)}
            >
              <Trash2 size={12} /> 遗忘
            </button>
          </div>
        )}
      </article>
    );
  };

  return (
    <section className="pm-panel" data-testid="project-memory-panel" aria-label="项目记忆管理">
      <header className="pm-header">
        <div className="pm-title">
          <Database size={14} />
          <div>
            <strong>项目记忆</strong>
            <span className="pm-sub">
              {projectName || projectId || "未选择工程"}
              {memoryEpoch !== undefined ? ` · 世代 #${memoryEpoch}` : ""}
            </span>
          </div>
        </div>
        <div className="pm-header-controls">
          <label className="pm-switch">
            <input
              type="checkbox"
              data-testid="memory-toggle-enabled"
              checked={enabled}
              disabled={settingsBusy}
              onChange={(e) => onToggleEnabled(e.target.checked)}
            />
            <span>{enabled ? "已开启" : "已关闭"}</span>
          </label>
          <select
            aria-label="项目记忆作用域"
            data-testid="memory-scope-select"
            value={enabled ? scopeMode : "off"}
            disabled={!enabled || settingsBusy}
            onChange={(e) => onChangeScopeMode(e.target.value as ProjectMemoryScopeMode)}
          >
            <option value="on_demand">仅按需查询</option>
            <option value="auto">少量已确认自动出现</option>
            <option value="off">关闭自动注入</option>
          </select>
          <button
            type="button"
            className="btn btn-ghost sm"
            data-testid="memory-btn-refresh"
            disabled={!enabled || scopeMode === "off" || loading}
            onClick={() => void loadMemories()}
            title="刷新记忆列表"
          >
            <RefreshCw size={12} /> 刷新
          </button>
          <button
            type="button"
            className="btn btn-ghost sm"
            data-testid="memory-btn-rebuild-index"
            disabled={!projectId || rebuilding}
            onClick={() => void handleRebuildIndex()}
          >
            {rebuilding ? "重建中…" : "重建索引"}
          </button>
        </div>
      </header>

      {!enabled || scopeMode === "off" ? (
        <div className="pm-disabled-banner" data-testid="memory-disabled-state">
          <EyeOff size={14} />
          <div>
            <strong>项目记忆已关闭</strong>
            <p>基础文件读写、撤销、任务恢复与对话功能仍完整可用；不会初始化数据库或自动注入历史片段。</p>
          </div>
        </div>
      ) : null}

      {conflictBanner && (
        <div className="pm-conflict-banner" role="alert" data-testid="memory-conflict-banner">
          <AlertTriangle size={14} />
          <span>{conflictBanner}</span>
          <button
            type="button"
            className="btn btn-ghost sm"
            data-testid="memory-btn-reload-after-conflict"
            onClick={() => {
              setConflictBanner(null);
              void loadMemories();
            }}
          >
            重新加载最新修订
          </button>
        </div>
      )}

      {settingsError && (
        <div className="pm-error-banner" role="alert" data-testid="memory-settings-error">
          <AlertTriangle size={14} />
          <span>{settingsError}</span>
        </div>
      )}

      {error && (
        <div className="pm-error-banner" role="alert" data-testid="memory-error-banner">
          <AlertTriangle size={14} />
          <span>{error}</span>
        </div>
      )}

      <div className="pm-toolbar">
        <span>状态筛选：</span>
        <select
          aria-label="按状态筛选记忆"
          data-testid="memory-state-filter"
          value={stateFilter}
          onChange={(e) => setStateFilter(e.target.value as "all" | ProjectMemoryState)}
        >
          <option value="all">全部</option>
          <option value="fresh">有效</option>
          <option value="stale">已过期</option>
          <option value="unknown">待核实</option>
          <option value="superseded">已替代</option>
          <option value="conflict">有冲突</option>
        </select>
      </div>

      <div className="pm-scroll">
        {/* Bucket 1: 本会话摘要 */}
        <section className="pm-bucket" data-testid="memory-bucket-session">
          <h4>
            本会话摘要
            {sessionId ? <small>（{sessionId.slice(0, 8)}）</small> : null}
          </h4>
          {sessionMemory?.summary_md ? (
            <div className="pm-summary-box">
              <p>{sessionMemory.summary_md}</p>
              <div className="pm-meta">
                <span>压缩次数：{sessionMemory.compacted_count}</span>
                <span>更新：{formatTime(sessionMemory.updated_at)}</span>
                <span>仅限当前会话，不等同长期授权</span>
              </div>
            </div>
          ) : (
            <p className="pm-empty">当前会话暂无压缩摘要。</p>
          )}
        </section>

        {/* Bucket 2: 本轮实际引用 */}
        <section className="pm-bucket" data-testid="memory-bucket-referenced">
          <h4>
            本轮实际引用
            <small>（{referencedMemoryIds.length}）</small>
          </h4>
          {referencedMemoryIds.length === 0 ? (
            <p className="pm-empty">本轮未自动或主动引用项目记忆条目。</p>
          ) : referencedItems.length > 0 ? (
            <div className="pm-list">
              {referencedItems.map((it) => {
                const meta = STATE_META[it.state] || STATE_META.unknown;
                return (
                  <div
                    key={`ref-${it.memoryId}`}
                    className="pm-card is-referenced"
                    data-testid={`memory-ref-card-${it.memoryId}`}
                  >
                    <div className="pm-card-head">
                      <div className="pm-card-title-row">
                        <strong>{it.title || it.memoryId}</strong>
                        <span className={`pm-badge ${meta.tone}`}>{meta.label}</span>
                        <span className="pm-badge is-ref">本轮已引用</span>
                      </div>
                      <span className="pm-rev">r{it.revision}</span>
                    </div>
                  </div>
                );
              })}
            </div>
          ) : (
            <div className="pm-ref-ids">
              {referencedMemoryIds.map((id) => (
                <span key={id} className="pm-badge is-ref">
                  <CheckCircle2 size={10} /> {id}
                </span>
              ))}
            </div>
          )}
        </section>

        {/* Bucket 3: 本项目决定 */}
        <section className="pm-bucket" data-testid="memory-bucket-project">
          <h4>
            本项目决定
            <small>（{projectDecisions.length}）</small>
          </h4>
          {!enabled || scopeMode === "off" ? (
            <p className="pm-empty">开启项目记忆后可查看、编辑与遗忘本项目决定。</p>
          ) : loading && projectDecisions.length === 0 ? (
            <p className="pm-empty">正在读取项目记忆…</p>
          ) : projectDecisions.length === 0 ? (
            <p className="pm-empty">暂无符合筛选条件的项目决定。</p>
          ) : (
            <div className="pm-list">{projectDecisions.map(renderItemCard)}</div>
          )}
          {nextCursor && enabled && scopeMode !== "off" && (
            <button
              type="button"
              className="btn btn-ghost sm pm-load-more"
              disabled={loading}
              onClick={() => void loadMemories({ cursor: nextCursor, append: true })}
            >
              加载更多
            </button>
          )}
        </section>

        {/* Bucket 4: 个人偏好 */}
        <section className="pm-bucket" data-testid="memory-bucket-preferences">
          <h4>
            个人偏好
            <small>（{preferenceItems.length + (personalPreferenceText?.trim() ? 1 : 0)}）</small>
          </h4>
          {personalPreferenceText?.trim() && (
            <div className="pm-summary-box">
              <p>{personalPreferenceText}</p>
              <div className="pm-meta">
                <span>全局设置说明（与本项目事实独立）</span>
              </div>
            </div>
          )}
          {preferenceItems.length > 0 ? (
            <div className="pm-list">{preferenceItems.map(renderItemCard)}</div>
          ) : !personalPreferenceText?.trim() ? (
            <p className="pm-empty">暂无已保存的个人偏好。</p>
          ) : null}
        </section>
      </div>
    </section>
  );
};
