import React, { useEffect, useRef, useState } from "react";
import { Check, FolderOpen, Layers, Sparkles, X } from "lucide-react";
import type { GameEngine } from "../types";
import { ENGINE_BRAND_META, EngineBrandIcon } from "./EngineBrandIcon";
import "./EngineChoiceDialog.css";

const primaryEngines = [
  {
    kind: "roblox" as const,
    title: "Roblox Studio",
    note: "连接 Studio 实时搭建 3D 场景与 Luau 脚本",
  },
  {
    kind: "web" as const,
    title: "Web 网页游戏",
    note: "Canvas / Phaser / Three.js，支持浏览器与小游戏",
  },
  {
    kind: "godot" as const,
    title: "Godot 4",
    note: "创建本地 Godot 4 工程，支持场景与 GDScript 编辑",
  },
] as const;

const webTargets = [
  {
    kind: "web" as const,
    title: "浏览器 H5",
    shortNote: "工作台试玩 · 离线包",
    detail: "默认模式，支持完整 Web 能力与离线包导出",
  },
  {
    kind: "mini_wx" as const,
    title: "微信小游戏",
    shortNote: "无 DOM · 4MB 首包",
    detail: "开局启用微信小游戏规范，真机用微信开发者工具",
  },
  {
    kind: "mini_tt" as const,
    title: "抖音小游戏",
    shortNote: "无 DOM · 4MB 首包",
    detail: "开局启用抖音小游戏规范，真机用抖音开发者工具",
  },
] as const;

const allEngineLabels: Record<GameEngine, string> = {
  roblox: "Roblox Studio",
  web: "Web 网页游戏",
  mini_wx: "微信小游戏",
  mini_tt: "抖音小游戏",
  godot: "Godot 4",
};

const isWebEngineKind = (k: GameEngine | "current" | null): k is "web" | "mini_wx" | "mini_tt" =>
  k === "web" || k === "mini_wx" || k === "mini_tt";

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
  const currentKind = (Object.keys(allEngineLabels) as GameEngine[]).find((k) => k === project.kind) || null;
  const reuse = choice === "current";
  const resolvedKind: GameEngine | null = reuse ? currentKind : choice;
  const isWebFamily = !reuse && isWebEngineKind(choice);
  const activeBrand = resolvedKind ? ENGINE_BRAND_META[resolvedKind] : null;

  useEffect(() => {
    const dialog = ref.current!;
    if (dialog.showModal) dialog.showModal();
    else dialog.open = true;
    return () => dialog.close?.();
  }, []);

  const hintText = carryPrompt
    ? "仅复制指令到新对话，检查后再发送。"
    : resolvedKind === "roblox" && !reuse
    ? "只创建本地工程。修改场景前，请确认 Studio 打开的是目标地图。"
    : (resolvedKind === "mini_wx" || resolvedKind === "mini_tt") && !reuse
    ? `基于 Web 引擎创建${allEngineLabels[resolvedKind]}工程，开局自动启用无 DOM 与 4MB 首包校验，真机调试请使用官方开发者工具。`
    : resolvedKind === "web" && !reuse
    ? "新工程使用独立文件夹，支持浏览器试玩与离线包导出；后续也可适配导出微信/抖音小游戏。"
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
          if (resolvedKind && !busy) {
            onConfirm({ kind: resolvedKind, reuse, name: reuse ? "" : name.trim() });
          }
        }}
      >
        <header className="gc-engine-header">
          <div className="gc-engine-heading">
            <span className="gc-engine-emblem" aria-hidden="true">
              <Sparkles size={15} />
            </span>
            <div>
              <h2 id="engine-title">选择游戏引擎</h2>
              <span className="gc-engine-subtitle">先选底层引擎，再按需指定发布目标平台</span>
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

        {currentKind && !carryPrompt && (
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
                  "--card-accent": ENGINE_BRAND_META[currentKind].accent,
                  "--card-accent-soft": ENGINE_BRAND_META[currentKind].accentSoft,
                  "--card-accent-glow": ENGINE_BRAND_META[currentKind].accentGlow,
                } as React.CSSProperties
              }
              disabled={busy}
              aria-pressed={reuse}
              onClick={() => setChoice("current")}
            >
              <span className="gc-engine-icon-wrap" aria-hidden="true">
                <EngineBrandIcon kind={currentKind} size={24} />
                <span className="gc-engine-folder-pip">
                  <FolderOpen size={10} />
                </span>
              </span>
              <span className="gc-engine-copy">
                <span className="gc-engine-title-row">
                  <strong>{project.name}</strong>
                  <em className="gc-engine-tag">当前工程</em>
                </span>
                <small>{allEngineLabels[currentKind]} · 共用工程文件，单独保留对话</small>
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
            <span className="gc-engine-pill">3 大引擎</span>
          </div>
          <div className="gc-engine-grid is-three">
            {primaryEngines.map(({ kind, title, note }, idx) => {
              const selected = kind === "web" ? isWebFamily : choice === kind;
              const brand = kind === "web" && isWebFamily && resolvedKind ? ENGINE_BRAND_META[resolvedKind] : ENGINE_BRAND_META[kind];
              const cardTag = kind === "web" ? "H5 · 小游戏" : brand.tag;
              return (
                <button
                  key={kind}
                  type="button"
                  disabled={busy}
                  className="gc-engine-option gc-engine-card"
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
                  <span className="gc-engine-card-top">
                    <span className="gc-engine-icon-wrap" aria-hidden="true">
                      <EngineBrandIcon kind={kind} size={27} />
                    </span>
                    <span className={`gc-engine-check ${selected ? "is-checked" : ""}`} aria-hidden="true">
                      {selected && <Check size={13} strokeWidth={2.75} />}
                    </span>
                  </span>
                  <span className="gc-engine-copy">
                    <span className="gc-engine-title-row">
                      <strong>{title}</strong>
                    </span>
                    <span className="gc-engine-meta-row">
                      <em className="gc-engine-tag">{cardTag}</em>
                      {kind === "web" && (
                        <span className="gc-engine-subpips" aria-hidden="true">
                          <EngineBrandIcon kind="mini_wx" size={14} />
                          <EngineBrandIcon kind="mini_tt" size={14} />
                        </span>
                      )}
                    </span>
                    <small>{note}</small>
                  </span>
                </button>
              );
            })}
          </div>

          {/* Second-tier Web Publish Target Drawer (smoothly expands when Web engine is selected) */}
          <div
            className={`gc-web-targets-wrap ${isWebFamily ? "is-open" : ""}`}
            aria-hidden={!isWebFamily}
          >
            <div className="gc-web-targets-clip">
              <div className="gc-web-targets-panel" role="group" aria-label="Web 发布目标平台">
                <div className="gc-web-targets-head">
                  <span className="gc-web-targets-title">
                    <Layers size={13} />
                    <span>发布目标平台</span>
                  </span>
                  <span className="gc-engine-pill">决定开局代码规范，导出时也可切换</span>
                </div>
                <div className="gc-web-targets-grid">
                  {webTargets.map(({ kind, title, shortNote, detail }, idx) => {
                    const targetSelected = choice === kind;
                    const tBrand = ENGINE_BRAND_META[kind];
                    return (
                      <button
                        key={kind}
                        type="button"
                        disabled={busy || !isWebFamily}
                        tabIndex={isWebFamily ? 0 : -1}
                        title={detail}
                        className="gc-web-target-btn"
                        style={
                          {
                            "--target-i": idx,
                            "--card-accent": tBrand.accent,
                            "--card-accent-soft": tBrand.accentSoft,
                            "--card-accent-glow": tBrand.accentGlow,
                          } as React.CSSProperties
                        }
                        aria-pressed={targetSelected}
                        onClick={() => setChoice(kind)}
                      >
                        <span className="gc-web-target-icon" aria-hidden="true">
                          <EngineBrandIcon kind={kind} size={22} />
                        </span>
                        <span className="gc-web-target-copy">
                          <strong>{title}</strong>
                          <small>{shortNote}</small>
                        </span>
                        <span className={`gc-engine-check sm ${targetSelected ? "is-checked" : ""}`} aria-hidden="true">
                          {targetSelected && <Check size={11} strokeWidth={2.9} />}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            </div>
          </div>
        </section>

        {resolvedKind && !reuse && (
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
          <button type="submit" className="btn btn-primary gc-engine-submit" disabled={busy || !resolvedKind}>
            {busy ? "正在创建…" : reuse ? "新建对话" : "创建并开始对话"}
          </button>
        </footer>
      </form>
    </dialog>
  );
}
