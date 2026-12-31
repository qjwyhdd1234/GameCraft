import React, { useEffect, useRef, useState } from "react";
import { Check, FolderOpen, Sparkles, X } from "lucide-react";
import type { GameEngine } from "../types";
import { ENGINE_BRAND_META, EngineBrandIcon } from "./EngineBrandIcon";
import "./EngineChoiceDialog.css";

const engines = [
  { kind: "roblox", title: "Roblox Studio", note: "连接 Studio 后查看与编辑场景" },
  { kind: "web", title: "Web 网页游戏", note: "在工作台试玩，可导出离线包" },
  { kind: "mini_wx", title: "微信小游戏", note: "本地预览，真机调试用微信开发者工具" },
  { kind: "mini_tt", title: "抖音小游戏", note: "本地预览，真机调试用抖音开发者工具" },
  { kind: "godot", title: "Godot 4", note: "创建 Godot 4 工程，支持本地场景与 GDScript 编辑" },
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
  closing?: boolean;
  onClose: () => void;
  onConfirm: (choice: EngineChoice) => void;
}

export function EngineChoiceDialog({
  project,
  carryPrompt,
  busy,
  error,
  closing = false,
  onClose,
  onConfirm,
}: Props) {
  const ref = useRef<HTMLDialogElement>(null);
  const [choice, setChoice] = useState<GameEngine | "current" | null>(null);
  const [name, setName] = useState("");
  const current = engines.find((e) => e.kind === project.kind);
  const reuse = choice === "current";
  const engine = reuse ? current : engines.find((e) => e.kind === choice);
  const activeBrand = engine ? ENGINE_BRAND_META[engine.kind] : null;

  useEffect(() => {
    const dialog = ref.current!;
    if (dialog.showModal) dialog.showModal();
    else dialog.open = true;
    return () => dialog.close?.();
  }, []);

  const hintText = carryPrompt
    ? "仅复制指令到新对话，检查后再发送。"
    : engine?.kind === "roblox" && !reuse
    ? "只创建本地工程。修改场景前，请确认 Studio 打开的是目标地图。"
    : "新工程使用独立文件夹，原工程和对话都会保留。";

  return (
    <dialog
      ref={ref}
      className={`gc-engine-dialog ${closing ? "closing" : ""} ${activeBrand ? "has-selection" : ""}`}
      style={
        activeBrand
          ? ({
              "--engine-accent": activeBrand.accent,
              "--engine-accent-soft": activeBrand.accentSoft,
              "--engine-accent-glow": activeBrand.accentGlow,
            } as React.CSSProperties)
          : undefined
      }
      aria-labelledby="engine-title"
      onMouseDown={(e) => {
        if (e.target === ref.current && !busy) onClose();
      }}
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) onClose();
      }}
      onKeyDown={(e) => e.stopPropagation()}
      onPaste={(e) => e.stopPropagation()}
    >
      <div className="gc-engine-ambient" aria-hidden="true" />
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (engine && !busy) onConfirm({ kind: engine.kind, reuse, name: reuse ? "" : name.trim() });
        }}
      >
        <header className="gc-engine-header">
          <div className="gc-engine-heading">
            <span className="gc-engine-emblem" aria-hidden="true">
              <Sparkles size={15} />
            </span>
            <div>
              <h2 id="engine-title">选择游戏引擎</h2>
              <span className="gc-engine-subtitle">为新创作挑选运行平台，独立目录互不干扰</span>
            </div>
          </div>
          <button
            type="button"
            className="gc-engine-close"
            disabled={busy}
            aria-label="关闭"
            onClick={onClose}
          >
            <X size={16} />
          </button>
        </header>

        {current && !carryPrompt && (
          <section className="gc-engine-section">
            <div className="gc-engine-section-head">
              <h3>继续当前工程</h3>
              <span className="gc-engine-pill">复用上下文</span>
            </div>
            <button
              type="button"
              className="gc-engine-option gc-engine-current"
              style={
                {
                  "--stagger-i": 0,
                  "--card-accent": ENGINE_BRAND_META[current.kind].accent,
                  "--card-accent-soft": ENGINE_BRAND_META[current.kind].accentSoft,
                  "--card-accent-glow": ENGINE_BRAND_META[current.kind].accentGlow,
                } as React.CSSProperties
              }
              disabled={busy}
              aria-pressed={reuse}
              onClick={() => setChoice("current")}
            >
              <span className="gc-engine-icon-wrap" aria-hidden="true">
                <EngineBrandIcon kind={current.kind} size={24} />
                <span className="gc-engine-folder-pip">
                  <FolderOpen size={10} />
                </span>
              </span>
              <span className="gc-engine-copy">
                <span className="gc-engine-title-row">
                  <strong>{project.name}</strong>
                  <em className="gc-engine-tag">当前工程</em>
                </span>
                <small>{current.title} · 共用工程文件，单独保留对话</small>
              </span>
              <span className={`gc-engine-check ${reuse ? "is-checked" : ""}`} aria-hidden="true">
                {reuse && <Check size={13} strokeWidth={2.75} />}
              </span>
            </button>
          </section>
        )}

        <section className="gc-engine-section">
          <div className="gc-engine-section-head">
            <h3>新建独立工程</h3>
            <span className="gc-engine-pill">{engines.length} 大平台</span>
          </div>
          <div className="gc-engine-grid">
            {engines.map(({ kind, title, note }, idx) => {
              const selected = choice === kind;
              const brand = ENGINE_BRAND_META[kind];
              const isFullRow = engines.length % 2 === 1 && idx === engines.length - 1;
              return (
                <button
                  key={kind}
                  type="button"
                  disabled={busy}
                  className={`gc-engine-option ${isFullRow ? "is-wide" : ""}`}
                  style={
                    {
                      "--stagger-i": idx + 1,
                      "--card-accent": brand.accent,
                      "--card-accent-soft": brand.accentSoft,
                      "--card-accent-glow": brand.accentGlow,
                    } as React.CSSProperties
                  }
                  aria-pressed={selected}
                  onClick={() => setChoice(kind)}
                >
                  <span className="gc-engine-icon-wrap" aria-hidden="true">
                    <EngineBrandIcon kind={kind} size={26} />
                  </span>
                  <span className="gc-engine-copy">
                    <span className="gc-engine-title-row">
                      <strong>{title}</strong>
                      <em className="gc-engine-tag">{brand.tag}</em>
                    </span>
                    <small>{note}</small>
                  </span>
                  <span className={`gc-engine-check ${selected ? "is-checked" : ""}`} aria-hidden="true">
                    {selected && <Check size={13} strokeWidth={2.75} />}
                  </span>
                </button>
              );
            })}
          </div>
        </section>

        {engine && !reuse && (
          <div className="gc-engine-name-wrap">
            <input
              aria-label="工程名称"
              maxLength={80}
              disabled={busy}
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="工程名称（选填）"
            />
          </div>
        )}

        <p key={hintText} className="gc-engine-hint">
          {hintText}
        </p>

        {error && <div className="gc-engine-alert" role="alert">{error}</div>}

        <footer className="gc-engine-footer">
          <button type="button" className="btn" disabled={busy} onClick={onClose}>
            取消
          </button>
          <button type="submit" className="btn btn-primary gc-engine-submit" disabled={busy || !engine}>
            {busy ? "正在创建…" : reuse ? "新建对话" : "创建并开始对话"}
          </button>
        </footer>
      </form>
    </dialog>
  );
}
