import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  Box,
  Camera,
  Code2,
  Cpu,
  Crosshair,
  FileCode2,
  FolderOpen,
  ListChecks,
  Maximize2,
  PanelLeft,
  Plus,
  RefreshCw,
  Search,
  Settings,
  Sparkles,
} from "lucide-react";
import { api } from "../api";
import { useDialogFocusTrap } from "../hooks/useDialogFocusTrap";
import type { AgentMode, ModelCatalogGroup, ModelInfo, SearchFileItem, Snapshot } from "../types";

export interface PaletteAction {
  id: string;
  section: "命令" | "切换模型" | "项目文件" | "3D 模型" | "实机快照";
  label: string;
  sub?: string;
  kbd?: string;
  icon: React.ReactNode;
  run: () => void;
}

interface Props {
  open: boolean;
  projectId: string;
  modelCatalog: ModelCatalogGroup[];
  models: ModelInfo[];
  snapshots: Snapshot[];
  onClose: () => void;
  onSelectLlmModel: (provider: string, model: string) => void;
  onCaptureStudio: () => void;
  onCreateSession: () => void;
  onSwitchTab: (tab: "spatial" | "design" | "assets" | "diff" | "files") => void;
  onToggleSidebar: () => void;
  onToggleMaximize: () => void;
  onOpenSettings: () => void;
  onOpenDrawer?: (drawer: "workflow" | "memory" | "diff") => void;
  onRefreshStudio: () => void;
  onSetMode: (m: AgentMode) => void;
  onOpenFile: (path: string) => void;
  onMentionFile: (path: string) => void;
  onSelectModel: (m: ModelInfo) => void;
  onSelectSnapshot: (s: Snapshot) => void;
}

export const CommandPalette: React.FC<Props> = ({
  open,
  projectId,
  modelCatalog,
  models,
  snapshots,
  onClose,
  onSelectLlmModel,
  onCaptureStudio,
  onCreateSession,
  onSwitchTab,
  onToggleSidebar,
  onToggleMaximize,
  onOpenSettings,
  onOpenDrawer,
  onRefreshStudio,
  onSetMode,
  onOpenFile,
  onMentionFile,
  onSelectModel,
  onSelectSnapshot,
}) => {
  const [query, setQuery] = useState("");
  const [files, setFiles] = useState<SearchFileItem[]>([]);
  const [activeIdx, setActiveIdx] = useState(0);
  const [closing, setClosing] = useState(false);
  const closeTimerRef = useRef<number | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const inputRef = useRef<HTMLInputElement | null>(null);
  const dialogRef = useRef<HTMLDivElement | null>(null);
  useDialogFocusTrap(dialogRef, open, () => onCloseRef.current());

  useEffect(() => {
    if (!open) return;
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
    setClosing(false);
    setQuery("");
    setActiveIdx(0);
    setTimeout(() => inputRef.current?.focus(), 20);
  }, [open]);

  useEffect(
    () => () => {
      if (closeTimerRef.current !== null) {
        window.clearTimeout(closeTimerRef.current);
        closeTimerRef.current = null;
      }
    },
    []
  );

  const requestClose = () => {
    if (closeTimerRef.current !== null) return;
    setClosing(true);
    closeTimerRef.current = window.setTimeout(() => {
      closeTimerRef.current = null;
      setClosing(false);
      onCloseRef.current();
    }, 255);
  };

  useEffect(() => {
    if (!open || !projectId) return;
    let cancelled = false;
    const t = window.setTimeout(() => {
      api
        .searchFiles(query, projectId, 14)
        .then((res) => {
          if (!cancelled) setFiles(res.items || []);
        })
        .catch(() => {
          if (!cancelled) setFiles([]);
        });
    }, 80);
    return () => {
      cancelled = true;
      window.clearTimeout(t);
    };
  }, [open, query, projectId]);

  const items = useMemo<PaletteAction[]>(() => {
    const q = query.trim().toLowerCase();
    const baseCommands: PaletteAction[] = [
      {
        id: "cmd_capture",
        section: "命令",
        label: "抓取 Roblox Studio 实机截图",
        sub: "锁定相机矩阵与 3D 投影热区",
        icon: <Camera size={14} color="var(--cyan)" />,
        run: onCaptureStudio,
      },
      {
        id: "cmd_new",
        section: "命令",
        label: "新建对话线程",
        kbd: "Ctrl+N",
        icon: <Plus size={14} />,
        run: onCreateSession,
      },
      {
        id: "cmd_tab_spatial",
        section: "命令",
        label: "切换到：实机空间点选",
        icon: <Crosshair size={14} />,
        run: () => onSwitchTab("spatial"),
      },
      {
        id: "cmd_tab_design",
        section: "命令",
        label: "切换到：设计画布 (高清画廊 & 2D 画布)",
        icon: <ListChecks size={14} color="var(--purple)" />,
        run: () => onSwitchTab("design"),
      },
      {
        id: "cmd_tab_assets",
        section: "命令",
        label: "切换到：素材 & 3D 模型库",
        icon: <Box size={14} color="var(--green)" />,
        run: () => onSwitchTab("assets"),
      },
      {
        id: "cmd_tab_files",
        section: "命令",
        label: "切换到：代码与项目文件",
        icon: <FolderOpen size={14} />,
        run: () => onSwitchTab("files"),
      },
      {
        id: "cmd_mode_agent",
        section: "命令",
        label: "切换模式 → Agent 执行模式",
        sub: "允许调用 Studio MCP 与文件修改工具",
        icon: <Sparkles size={14} color="var(--accent)" />,
        run: () => onSetMode("agent"),
      },
      {
        id: "cmd_mode_plan",
        section: "命令",
        label: "切换模式 → Plan 规划模式",
        sub: "先出方案与受影响清单，不直接改动",
        icon: <Sparkles size={14} color="var(--amber)" />,
        run: () => onSetMode("plan"),
      },
      {
        id: "cmd_mode_ask",
        section: "命令",
        label: "切换模式 → Ask 只读问答",
        sub: "只分析排查，不修改任何场景和脚本",
        icon: <Sparkles size={14} color="var(--green)" />,
        run: () => onSetMode("ask"),
      },
      {
        id: "cmd_sidebar",
        section: "命令",
        label: "收起 / 展开左侧历史侧栏",
        kbd: "Ctrl+B",
        icon: <PanelLeft size={14} />,
        run: onToggleSidebar,
      },
      {
        id: "cmd_max",
        section: "命令",
        label: "最大化 / 还原右侧空间画布",
        kbd: "Ctrl+\\",
        icon: <Maximize2 size={14} />,
        run: onToggleMaximize,
      },
      {
        id: "cmd_studio",
        section: "命令",
        label: "重新探测本机 Roblox Studio 连接",
        icon: <RefreshCw size={14} />,
        run: onRefreshStudio,
      },
      ...(onOpenDrawer
        ? [
            {
              id: "cmd_drawer_workflow",
              section: "命令" as const,
              label: "打开：进度账本 · 环境健康体检 · Godot 检视",
              sub: "查看特性 checklist、8 域诊断导出、小游戏 4MB 预算与 Godot 4 状态",
              icon: <ListChecks size={14} color="var(--green)" />,
              run: () => onOpenDrawer("workflow"),
            },
            {
              id: "cmd_drawer_memory",
              section: "命令" as const,
              label: "打开：长期项目记忆与经验面板",
              sub: "查看、编辑或遗忘跨会话工程记忆",
              icon: <Sparkles size={14} color="var(--purple)" />,
              run: () => onOpenDrawer("memory"),
            },
            {
              id: "cmd_drawer_diff",
              section: "命令" as const,
              label: "打开：代码变更差异审查 (Diff)",
              sub: "核对本轮文件增删改记录",
              icon: <Code2 size={14} color="var(--cyan)" />,
              run: () => onOpenDrawer("diff"),
            },
          ]
        : []),
      {
        id: "cmd_settings",
        section: "命令",
        label: "打开引擎与项目设置",
        icon: <Settings size={14} />,
        run: onOpenSettings,
      },
    ];

    const matchedCmds = q
      ? baseCommands.filter((c) => `${c.label} ${c.sub || ""}`.toLowerCase().includes(q))
      : baseCommands;

    const matchedFiles: PaletteAction[] = files.slice(0, q ? 10 : 5).map((f) => ({
      id: `file_${f.path}`,
      section: "项目文件",
      label: f.name,
      sub: f.path,
      icon: <FileCode2 size={14} color="var(--accent)" />,
      run: () => onOpenFile(f.path),
    }));

    const matchedModels: PaletteAction[] = models
      .filter((m) => !q || `${m.name} ${m.group}`.toLowerCase().includes(q))
      .slice(0, q ? 8 : 3)
      .map((m) => ({
        id: `model_${m.path}`,
        section: "3D 模型",
        label: m.name,
        sub: m.group,
        icon: <Box size={14} color="var(--cyan)" />,
        run: () => onSelectModel(m),
      }));

    const matchedSnaps: PaletteAction[] = snapshots
      .filter((s) => !q || s.title.toLowerCase().includes(q))
      .slice(0, q ? 6 : 3)
      .map((s) => ({
        id: `snap_${s.id}`,
        section: "实机快照",
        label: s.title,
        sub: s.created_at?.slice(0, 19).replace("T", " "),
        icon: <Crosshair size={14} color="var(--pin)" />,
        run: () => onSelectSnapshot(s),
      }));

    const matchedModelsCatalog: PaletteAction[] = [];
    for (const grp of modelCatalog) {
      for (const m of grp.models) {
        if (!q || `${m.id} ${m.label} ${grp.name}`.toLowerCase().includes(q)) {
          matchedModelsCatalog.push({
            id: `mdl_${grp.provider}_${m.id}`,
            section: "切换模型",
            label: m.label,
            sub: `${grp.name} · ${m.id}`,
            icon: <Cpu size={14} color="var(--cyan)" />,
            run: () => onSelectLlmModel(grp.provider, m.id),
          });
        }
      }
    }

    return [...matchedCmds, ...matchedModelsCatalog.slice(0, q ? 10 : 4), ...matchedFiles, ...matchedModels, ...matchedSnaps];
  }, [query, files, models, snapshots, modelCatalog]);

  useEffect(() => {
    setActiveIdx(0);
  }, [query, items.length]);

  if (!open) return null;

  const execAt = (idx: number, shiftMention = false) => {
    const target = items[idx];
    if (!target) return;
    if (shiftMention && target.section === "项目文件" && target.sub) {
      onMentionFile(target.sub);
      requestClose();
      return;
    }
    target.run();
    requestClose();
  };

  let lastSection = "";

  return (
    <div className={`cmd-backdrop ${closing ? "closing" : ""}`} onClick={requestClose}>
      <div
        ref={dialogRef}
        className="cmd-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="命令面板"
        tabIndex={-1}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="cmd-input-row">
          <Search size={15} color="var(--ink-3)" />
          <input
            ref={inputRef}
            placeholder="输入命令、文件名、3D 模型或实机快照…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                e.preventDefault();
                requestClose();
              } else if (e.key === "ArrowDown") {
                e.preventDefault();
                setActiveIdx((i) => Math.min(items.length - 1, i + 1));
              } else if (e.key === "ArrowUp") {
                e.preventDefault();
                setActiveIdx((i) => Math.max(0, i - 1));
              } else if (e.key === "Enter") {
                e.preventDefault();
                execAt(activeIdx, e.shiftKey);
              }
            }}
          />
          <span className="kbd">Esc</span>
        </div>

        <div className="cmd-list">
          {items.length === 0 ? (
            <div style={{ padding: 24, textAlign: "center", fontSize: 12, color: "var(--ink-3)" }}>
              没有找到匹配的命令或文件
            </div>
          ) : (
            items.map((item, idx) => {
              const showSec = item.section !== lastSection;
              lastSection = item.section;
              return (
                <React.Fragment key={item.id}>
                  {showSec && <div className="cmd-section">{item.section}</div>}
                  <button
                    className={`cmd-item ${idx === activeIdx ? "active" : ""}`}
                    onMouseEnter={() => setActiveIdx(idx)}
                    onClick={(e) => execAt(idx, e.shiftKey)}
                  >
                    <span style={{ display: "inline-flex", flexShrink: 0 }}>{item.icon}</span>
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ fontWeight: 500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        {item.label}
                      </div>
                      {item.sub && (
                        <div className="auto-row-path">{item.sub}</div>
                      )}
                    </div>
                    {item.section === "项目文件" && (
                      <span style={{ fontSize: 10.5, color: "var(--ink-3)", display: "inline-flex", alignItems: "center", gap: 3 }}>
                        <Code2 size={11} /> Shift+Enter 引用
                      </span>
                    )}
                    {item.kbd && <span className="kbd">{item.kbd}</span>}
                  </button>
                </React.Fragment>
              );
            })
          )}
        </div>

        <div className="cmd-foot">
          <span>↑↓ 导航 · Enter 执行/打开 · Shift+Enter 直接 @ 引用文件</span>
          <span>GameCraft</span>
        </div>
      </div>
    </div>
  );
};
