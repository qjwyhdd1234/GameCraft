import React, { useEffect, useRef, useState } from "react";
import {
  FileCode2,
  GitBranch,
  Loader2,
  MessageSquarePlus,
  RefreshCw,
  Send,
  Trash2,
  X,
} from "lucide-react";
import { api } from "../api";
import type { DiffFile, DiffLine, DiffResponse } from "../types";

interface DiffComment {
  id: string;
  filePath: string;
  lineNumber: number;
  lineKind: DiffLine["kind"];
  lineText: string;
  note: string;
}

interface Props {
  projectId: string;
  onSendBatchPrompt: (prompt: string) => void;
  onMentionFile: (relPath: string) => void;
  onCountChange?: (fileCount: number) => void;
  onToast: (msg: string) => void;
}

export const DiffReviewPane: React.FC<Props> = ({
  projectId,
  onSendBatchPrompt,
  onMentionFile,
  onCountChange,
  onToast,
}) => {
  const [diff, setDiff] = useState<DiffResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [selectedPath, setSelectedPath] = useState("");
  const [comments, setComments] = useState<DiffComment[]>([]);
  const [editingKey, setEditingKey] = useState<string>("");
  const [draftNote, setDraftNote] = useState("");
  const diffSeqRef = useRef(0);

  const loadDiff = async () => {
    if (!projectId) return;
    const seq = ++diffSeqRef.current;
    setLoading(true);
    try {
      const res = await api.getDiff(projectId);
      if (diffSeqRef.current !== seq) return;
      setDiff(res);
      onCountChange?.(res.files?.length || 0);
      setSelectedPath((cur) => (res.files?.length && !res.files.some((f) => f.path === cur) ? res.files[0].path : cur));
    } catch (e: any) {
      if (diffSeqRef.current === seq) onToast(`读取 Git Diff 失败：${e?.message || String(e)}`);
    } finally {
      if (diffSeqRef.current === seq) setLoading(false);
    }
  };

  useEffect(() => {
    diffSeqRef.current += 1;
    setComments([]);
    setEditingKey("");
    loadDiff();
  }, [projectId]);

  const activeFile: DiffFile | null =
    (diff?.files || []).find((f) => f.path === selectedPath) || (diff?.files || [])[0] || null;

  const commitComment = (filePath: string, line: DiffLine, fallbackIdx: number) => {
    const clean = draftNote.trim();
    if (!clean) {
      setEditingKey("");
      return;
    }
    const lineNum = line.newLine ?? line.oldLine ?? fallbackIdx;
    setComments((prev) => [
      ...prev,
      {
        id: `dc_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
        filePath,
        lineNumber: lineNum,
        lineKind: line.kind,
        lineText: line.text.slice(0, 140),
        note: clean,
      },
    ]);
    setDraftNote("");
    setEditingKey("");
    onToast(`已标注 ${filePath}:${lineNum}`);
  };

  const sendAllComments = () => {
    if (comments.length === 0) return;
    const grouped = new Map<string, DiffComment[]>();
    for (const c of comments) {
      const arr = grouped.get(c.filePath) || [];
      arr.push(c);
      grouped.set(c.filePath, arr);
    }
    const blocks: string[] = [
      `我在代码 Diff 审阅中标注了以下 ${comments.length} 处行级修改意见，请严格按对应文件与行号逐项修改，改完后同步检查：`,
    ];
    for (const [fp, items] of grouped.entries()) {
      blocks.push(`\n### 文件：\`${fp}\``);
      for (const it of items) {
        const prefix = it.lineKind === "add" ? "+" : it.lineKind === "del" ? "-" : " ";
        blocks.push(`- **第 ${it.lineNumber} 行** (\`${prefix}${it.lineText.trim()}\`)：${it.note}`);
      }
    }
    onSendBatchPrompt(blocks.join("\n"));
    setComments([]);
    onToast(`已将 ${comments.length} 条行锚定代码批注打包发给 AI`);
  };

  const statusColor = (st: DiffFile["status"]) =>
    st === "A" || st === "?" ? "var(--green)" : st === "D" ? "#fb7185" : "#fbbf24";

  return (
    <div className="diff-root">
      <div className="board-toolbar">
        <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
          <GitBranch size={13} color="var(--cyan)" />
          <span className="mono" style={{ fontSize: 11.5, fontWeight: 600 }}>
            {diff?.isGitRepo ? diff.branch : "非 Git 仓库"}
          </span>
          {diff?.isGitRepo && (
            <span className="mono" style={{ fontSize: 11, color: "var(--ink-3)" }}>
              {diff.files.length} 个改动 · <span style={{ color: "var(--green)" }}>+{diff.totalAdditions}</span>{" "}
              <span style={{ color: "#fb7185" }}>-{diff.totalDeletions}</span>
            </span>
          )}
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
          {comments.length > 0 && (
            <>
              <button className="btn btn-primary btn-sm" onClick={sendAllComments}>
                <Send size={11} /> 打包发给 AI 修改 ({comments.length})
              </button>
              <button
                className="btn btn-ghost btn-icon sm"
                onClick={() => setComments([])}
                title="清空所有暂存批注"
              >
                <Trash2 size={12} />
              </button>
            </>
          )}
          <button className="btn btn-ghost btn-icon sm" onClick={loadDiff} disabled={loading} title="刷新最新 Diff">
            {loading ? <Loader2 size={12} className="spin" /> : <RefreshCw size={12} />}
          </button>
        </div>
      </div>

      {!diff?.isGitRepo ? (
        <div className="empty-state">
          <GitBranch size={26} color="var(--ink-3)" />
          <div style={{ fontSize: 12.5, fontWeight: 600 }}>当前项目目录未初始化 Git</div>
          <div style={{ fontSize: 11.5, color: "var(--ink-3)" }}>
            在项目目录执行 `git init` 后即可在此逐行审阅 AI 改动的 Luau / Python / TS 代码并批量批注发回。
          </div>
        </div>
      ) : diff.files.length === 0 ? (
        <div className="empty-state">
          <FileCode2 size={26} color="var(--green)" />
          <div style={{ fontSize: 12.5, fontWeight: 600 }}>工作区干净 · 当前无未提交代码改动</div>
          <div style={{ fontSize: 11.5, color: "var(--ink-3)" }}>
            当 AI 修改或新建脚本后，点右上角刷新即可在这里逐行点 `+` 写行级修改批注。
          </div>
        </div>
      ) : (
        <div className="diff-split">
          <div className="diff-file-list">
            {diff.files.map((f) => {
              const cnt = comments.filter((c) => c.filePath === f.path).length;
              const active = activeFile?.path === f.path;
              return (
                <button
                  key={f.path}
                  type="button"
                  className={`diff-file-row ${active ? "active" : ""}`}
                  onClick={() => setSelectedPath(f.path)}
                  title={f.path}
                >
                  <span className="mono" style={{ color: statusColor(f.status), fontWeight: 700, width: 14, flexShrink: 0 }}>
                    {f.status}
                  </span>
                  <span style={{ flex: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", textAlign: "left" }}>
                    {f.path.split("/").slice(-1)[0]}
                    <span style={{ display: "block", fontSize: 10, color: "var(--ink-3)" }}>{f.path}</span>
                  </span>
                  {cnt > 0 && <span className="wb-badge" style={{ background: "rgba(85,132,255,0.28)", color: "#bfdbfe" }}>{cnt}</span>}
                </button>
              );
            })}
          </div>

          <div className="diff-code-pane">
            {activeFile && (
              <>
                <div className="diff-file-head">
                  <span className="mono" style={{ fontSize: 11.5, color: "var(--ink)", fontWeight: 600 }}>
                    {activeFile.path}
                  </span>
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <span className="mono" style={{ fontSize: 11, color: "var(--green)" }}>+{activeFile.additions}</span>
                    <span className="mono" style={{ fontSize: 11, color: "#fb7185" }}>-{activeFile.deletions}</span>
                    <button
                      className="btn btn-sm"
                      onClick={() => {
                        onMentionFile(activeFile.path);
                        onToast(`已引用 @${activeFile.path.split("/").slice(-1)[0]} 到对话`);
                      }}
                    >
                      引用文件
                    </button>
                  </div>
                </div>

                {activeFile.isBinary ? (
                  <div className="empty-state" style={{ padding: 28 }}>
                    <div style={{ fontSize: 12, color: "var(--ink-3)" }}>二进制文件变更（不支持行级文本 Diff）</div>
                  </div>
                ) : (
                  <div className="diff-hunks">
                    {activeFile.hunks.map((hunk, hi) => (
                      <div key={hi} className="diff-hunk">
                        <div className="diff-hunk-head mono">{hunk.header}</div>
                        {hunk.lines.map((ln, li) => {
                          const rowKey = `${activeFile.path}::${hi}::${li}`;
                          const lnNum = ln.newLine ?? ln.oldLine ?? li + 1;
                          const rowComments = comments.filter(
                            (c) => c.filePath === activeFile.path && c.lineNumber === lnNum && c.lineKind === ln.kind
                          );
                          const isEditing = editingKey === rowKey;
                          return (
                            <React.Fragment key={rowKey}>
                              <div className={`diff-line ${ln.kind}`}>
                                <button
                                  type="button"
                                  className="diff-add-btn"
                                  title="在此行添加 AI 批注"
                                  onClick={() => {
                                    setEditingKey(rowKey);
                                    setDraftNote("");
                                  }}
                                >
                                  <MessageSquarePlus size={11} />
                                </button>
                                <span className="diff-ln mono">{ln.oldLine ?? ""}</span>
                                <span className="diff-ln mono">{ln.newLine ?? ""}</span>
                                <span className="diff-sign mono">
                                  {ln.kind === "add" ? "+" : ln.kind === "del" ? "-" : " "}
                                </span>
                                <span className="diff-text mono">{ln.text}</span>
                              </div>

                              {rowComments.map((cm) => (
                                <div key={cm.id} className="diff-comment-card">
                                  <span style={{ flex: 1 }}>
                                    <strong style={{ color: "#93c5fd" }}>L{cm.lineNumber}</strong> · {cm.note}
                                  </span>
                                  <button
                                    className="btn btn-ghost btn-icon sm"
                                    onClick={() => setComments((prev) => prev.filter((x) => x.id !== cm.id))}
                                  >
                                    <X size={11} />
                                  </button>
                                </div>
                              ))}

                              {isEditing && (
                                <div className="diff-comment-editor">
                                  <input
                                    className="input"
                                    autoFocus
                                    placeholder={`针对第 ${lnNum} 行写修改要求…（Enter 保存，Esc 取消）`}
                                    value={draftNote}
                                    onChange={(e) => setDraftNote(e.target.value)}
                                    onKeyDown={(e) => {
                                      if ((e.nativeEvent as any).isComposing) return;
                                      if (e.key === "Enter") {
                                        e.preventDefault();
                                        commitComment(activeFile.path, ln, li + 1);
                                      } else if (e.key === "Escape") {
                                        setEditingKey("");
                                      }
                                    }}
                                  />
                                  <button
                                    className="btn btn-primary btn-sm"
                                    onClick={() => commitComment(activeFile.path, ln, li + 1)}
                                  >
                                    保存批注
                                  </button>
                                  <button className="btn btn-ghost btn-sm" onClick={() => setEditingKey("")}>
                                    取消
                                  </button>
                                </div>
                              )}
                            </React.Fragment>
                          );
                        })}
                      </div>
                    ))}
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
