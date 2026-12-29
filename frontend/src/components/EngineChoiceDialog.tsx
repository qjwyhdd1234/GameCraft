import React, { useEffect, useRef, useState } from "react";
import { Box, Check, Cpu, FolderOpen, Globe, Smartphone, Music2, X } from "lucide-react";
import type { GameEngine } from "../types";
import "./EngineChoiceDialog.css";

const engines = [
  { kind: "roblox", title: "Roblox Studio", note: "连接 Studio 后查看与编辑场景", Icon: Box },
  { kind: "web", title: "Web 网页游戏", note: "在工作台试玩，可导出离线包", Icon: Globe },
  { kind: "mini_wx", title: "微信小游戏", note: "本地预览，真机调试用微信开发者工具", Icon: Smartphone },
  { kind: "mini_tt", title: "抖音小游戏", note: "本地预览，真机调试用抖音开发者工具", Icon: Music2 },
  { kind: "godot", title: "Godot 4", note: "创建 Godot 4 工程，支持本地场景与 GDScript 编辑", Icon: Cpu },
] as const;

export interface EngineChoice {
  kind: GameEngine;
  reuse: boolean;
  name: string;
}
interface Props {
  project: { name: string; kind: string };
  carryPrompt: boolean;
  busy: boolean;
  error: string;
  onClose: () => void;
  onConfirm: (choice: EngineChoice) => void;
}

export function EngineChoiceDialog({ project, carryPrompt, busy, error, onClose, onConfirm }: Props) {
  const ref = useRef<HTMLDialogElement>(null);
  const [choice, setChoice] = useState<GameEngine | "current" | null>(null);
  const [name, setName] = useState("");
  const current = engines.find(e => e.kind === project.kind);
  const reuse = choice === "current";
  const engine = reuse ? current : engines.find(e => e.kind === choice);

  useEffect(() => {
    const dialog = ref.current!;
    if (dialog.showModal) dialog.showModal();
    else dialog.open = true;
    return () => dialog.close?.();
  }, []);

  return (
    <dialog ref={ref} className="gc-engine-dialog" aria-labelledby="engine-title"
      onCancel={e => { e.preventDefault(); if (!busy) onClose(); }}
      onKeyDown={e => e.stopPropagation()} onPaste={e => e.stopPropagation()}>
      <form onSubmit={e => {
        e.preventDefault();
        if (engine && !busy) onConfirm({ kind: engine.kind, reuse, name: reuse ? "" : name.trim() });
      }}>
        <header>
          <h2 id="engine-title">选择游戏引擎</h2>
          <button type="button" disabled={busy} aria-label="关闭" onClick={onClose}><X size={18} /></button>
        </header>
        {current && !carryPrompt && <>
          <h3>继续当前工程</h3>
          <button type="button" className="gc-engine-option" disabled={busy}
            aria-pressed={reuse} onClick={() => setChoice("current")}>
            <FolderOpen size={20} />
            <span><strong>{project.name}</strong><small>{current.title} · 共用工程文件，单独保留对话</small></span>
            {reuse && <Check size={16} />}
          </button>
        </>}
        <h3>新建独立工程</h3>
        <div className="gc-engine-grid">
          {engines.map(({kind, title, note, Icon}) => (
            <button key={kind} type="button" disabled={busy} className="gc-engine-option"
              aria-pressed={choice === kind} onClick={() => setChoice(kind)}>
              <Icon size={20} />
              <span><strong>{title}</strong><small>{note}</small></span>
              {choice === kind && <Check size={16} />}
            </button>
          ))}
        </div>
        {engine && !reuse && (
          <input aria-label="工程名称" maxLength={80} disabled={busy} value={name}
            onChange={e => setName(e.target.value)} placeholder="工程名称（选填）" />
        )}
        <p>{carryPrompt ? "仅复制指令到新对话，检查后再发送。" :
          engine?.kind === "roblox" && !reuse ? "只创建本地工程。修改场景前，请确认 Studio 打开的是目标地图。" :
          "新工程使用独立文件夹，原工程和对话都会保留。"}</p>
        {error && <div role="alert">{error}</div>}
        <footer>
          <button type="button" className="btn" disabled={busy} onClick={onClose}>取消</button>
          <button type="submit" className="btn btn-primary" disabled={busy || !engine}>
            {busy ? "正在创建…" : reuse ? "新建对话" : "创建并开始对话"}
          </button>
        </footer>
      </form>
    </dialog>
  );
}
