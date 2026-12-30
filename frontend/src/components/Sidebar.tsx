import React, { useMemo, useState } from "react";
import { MessageSquare, Pencil, Plus, Search, Settings, Trash2 } from "lucide-react";
import type { Session } from "../types";

interface Props {
  sessions: Session[];
  activeSession: Session | null;
  snapshotCount: number;
  modelCount: number;
  onSelect: (s: Session) => void;
  onCreate: () => void;
  onRename: (id: string, title: string) => void;
  onDelete: (id: string) => void;
  onOpenSettings: () => void;
}

function isToday(iso?: string): boolean {
  if (!iso) return true;
  const d = new Date(iso);
  const now = new Date();
  return d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
}

function shortTime(iso?: string): string {
  if (!iso) return "";
  if (isToday(iso)) return iso.slice(11, 16);
  return iso.slice(5, 10);
}

export const Sidebar: React.FC<Props> = React.memo(({
  sessions,
  activeSession,
  snapshotCount,
  modelCount,
  onSelect,
  onCreate,
  onRename,
  onDelete,
  onOpenSettings,
}) => {
  const [query, setQuery] = useState("");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draftTitle, setDraftTitle] = useState("");

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return q ? sessions.filter((s) => s.title.toLowerCase().includes(q)) : sessions;
  }, [sessions, query]);

  const todayList = filtered.filter((s) => isToday(s.updated_at));
  const earlierList = filtered.filter((s) => !isToday(s.updated_at));

  const startRename = (s: Session) => {
    setEditingId(s.id);
    setDraftTitle(s.title);
  };

  const commitRename = (id: string) => {
    const clean = draftTitle.trim();
    if (clean) onRename(id, clean);
    setEditingId(null);
  };

  const renderRow = (s: Session) => {
    const active = activeSession?.id === s.id;
    const editing = editingId === s.id;
    return (
      <div
        key={s.id}
        className={`thread-item ${active ? "active" : ""}`}
        onClick={() => !editing && onSelect(s)}
        onDoubleClick={() => startRename(s)}
      >
        <MessageSquare size={13} style={{ flexShrink: 0, opacity: active ? 0.95 : 0.55 }} />
        {editing ? (
          <input
            className="thread-rename-input"
            value={draftTitle}
            autoFocus
            onChange={(e) => setDraftTitle(e.target.value)}
            onBlur={() => commitRename(s.id)}
            onKeyDown={(e) => {
              if (e.key === "Enter") commitRename(s.id);
              if (e.key === "Escape") setEditingId(null);
            }}
            onClick={(e) => e.stopPropagation()}
          />
        ) : (
          <>
            <span className="thread-title" title={s.title}>
              {s.title}
            </span>
            <span className="thread-meta">{shortTime(s.updated_at)}</span>
            <div className="thread-actions" onClick={(e) => e.stopPropagation()}>
              <button
                className="btn btn-ghost btn-icon sm"
                title="重命名（或双击标题）"
                onClick={() => startRename(s)}
              >
                <Pencil size={11} />
              </button>
              {sessions.length > 1 && (
                <button
                  className="btn btn-ghost btn-icon sm"
                  title="删除对话"
                  onClick={() => onDelete(s.id)}
                >
                  <Trash2 size={11} />
                </button>
              )}
            </div>
          </>
        )}
      </div>
    );
  };

  return (
    <aside className="sidebar">
      <div className="sidebar-head">
        <button className="sidebar-new-btn" onClick={onCreate} title="新建对话 (Ctrl+N)">
          <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            <Plus size={14} /> 新建对话
          </span>
          <span className="kbd">Ctrl+N</span>
        </button>

        <div className="sidebar-search">
          <Search size={12} />
          <input
            placeholder="过滤历史对话…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
      </div>

      <div className="sidebar-list">
        {todayList.length > 0 && (
          <>
            <div className="sidebar-group-label">今天</div>
            {todayList.map(renderRow)}
          </>
        )}
        {earlierList.length > 0 && (
          <>
            <div className="sidebar-group-label">更早</div>
            {earlierList.map(renderRow)}
          </>
        )}
        {filtered.length === 0 && (
          <div style={{ padding: "18px 10px", fontSize: 11.5, color: "var(--ink-3)", textAlign: "center" }}>
            无匹配的历史对话
          </div>
        )}
      </div>

      <div className="sidebar-foot">
        <span>
          {snapshotCount} 快照 · {modelCount} 模型
        </span>
        <button className="btn btn-ghost btn-icon sm" onClick={onOpenSettings} title="引擎与工作区设置">
          <Settings size={13} />
        </button>
      </div>
    </aside>
  );
});
