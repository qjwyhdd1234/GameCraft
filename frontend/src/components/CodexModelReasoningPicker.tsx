import { useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Check, ChevronDown, ChevronLeft, ChevronRight, RefreshCw, Search, Zap } from "lucide-react";
import type { EffortLevel, ModelCatalogGroup } from "../types";
import type { ResolvedEffortOption } from "./VendorIcon";
import "./CodexModelReasoningPicker.css";

type Props = {
  groups: ModelCatalogGroup[];
  provider: string;
  model: string;
  effort: EffortLevel;
  effortOptions: ResolvedEffortOption[];
  loading?: boolean;
  onSelectModel: (provider: string, model: string) => void;
  onChangeEffort: (effort: EffortLevel) => void;
  onRefresh: () => void;
  onManageProviders: () => void;
  onSwitchToGeminiWeb?: () => void;
};

const EFFORT_LABELS: Partial<Record<EffortLevel, string>> = {
  none: "关闭",
  minimal: "极低",
  low: "低",
  medium: "中",
  high: "高",
  xhigh: "极高",
  max: "最高",
  ultra: "极致",
  persistent: "持久",
};

function effortLabel(option: ResolvedEffortOption | undefined, value: EffortLevel) {
  return EFFORT_LABELS[value] || option?.label || value;
}

function modelLabel(groups: ModelCatalogGroup[], provider: string, model: string) {
  const group = groups.find((entry) => entry.provider === provider);
  const current = group?.models.find((entry) => entry.id === model);
  return current?.label || model || group?.name || provider || "选择模型";
}

function modelEntries(groups: ModelCatalogGroup[]) {
  return groups.flatMap((group) =>
    group.models.map((entry) => ({
      provider: group.provider,
      groupName: group.name,
      badge: group.badge,
      ready: group.ready,
      id: entry.id,
      label: entry.label || entry.id,
    }))
  );
}

export function CodexModelReasoningPicker({
  groups,
  provider,
  model,
  effort,
  effortOptions,
  loading,
  onSelectModel,
  onChangeEffort,
  onRefresh,
  onManageProviders,
  onSwitchToGeminiWeb,
}: Props) {
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [view, setView] = useState<"root" | "models">("root");
  const [query, setQuery] = useState("");
  const panelId = useId();
  const hasEffort = effortOptions.length > 0;
  const currentIndex = Math.max(0, effortOptions.findIndex((option) => option.value === effort));
  const currentOption = effortOptions[currentIndex];
  const activeModelLabel = useMemo(() => modelLabel(groups, provider, model), [groups, provider, model]);
  const entries = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return modelEntries(groups).filter((entry) => {
      if (!needle) return true;
      return `${entry.label} ${entry.id} ${entry.groupName}`.toLowerCase().includes(needle);
    });
  }, [groups, query]);

  const close = () => {
    setOpen(false);
    setView("root");
    setQuery("");
    triggerRef.current?.focus({ preventScroll: true });
  };

  useLayoutEffect(() => {
    if (!open) return;
    const trigger = triggerRef.current;
    const panel = panelRef.current;
    if (!trigger || !panel) return;
    const place = () => {
      const rect = trigger.getBoundingClientRect();
      const width = panel.offsetWidth || 260;
      const height = panel.offsetHeight || 180;
      const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
      const top = Math.max(8, rect.top - height - 8);
      panel.style.left = `${left}px`;
      panel.style.top = `${top}px`;
    };
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!panel.contains(target) && !trigger.contains(target)) close();
    };
    place();
    document.addEventListener("pointerdown", onPointerDown, true);
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown, true);
      window.removeEventListener("resize", place);
      window.removeEventListener("scroll", place, true);
    };
  }, [open, view, entries.length]);

  const chooseEffort = (next: EffortLevel) => {
    if (next !== effort) onChangeEffort(next);
  };
  const chooseModel = (nextProvider: string, nextModel: string) => {
    onSelectModel(nextProvider, nextModel);
    close();
  };

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={`gc-codex-picker-trigger ${open ? "open" : ""}`}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        aria-label="模型与思考程度"
        title={hasEffort ? `模型 ${activeModelLabel} · 思考程度 ${effortLabel(currentOption, effort)}` : `模型 ${activeModelLabel}`}
        onClick={() => setOpen((value) => !value)}
        onKeyDown={(event) => {
          if (event.key === "Escape" && open) {
            event.preventDefault();
            close();
          }
        }}
      >
        <Zap size={13} fill="currentColor" aria-hidden="true" />
        <span className="gc-codex-trigger-model">{activeModelLabel}</span>
        {hasEffort && <span className="gc-codex-trigger-effort">{effortLabel(currentOption, effort)}</span>}
        <ChevronDown size={12} aria-hidden="true" />
      </button>

      {open && createPortal(
        <div
          ref={panelRef}
          id={panelId}
          className={`gc-codex-picker-popover ${view === "models" ? "models" : ""}`}
          role="dialog"
          aria-label="模型与思考程度"
        >
          {view === "root" ? (
            <>
              {hasEffort && <div className="gc-codex-picker-effort-label">{effortLabel(currentOption, effort)}</div>}
              <button type="button" className="gc-codex-picker-model-row" onClick={() => setView("models")}>
                <span>{activeModelLabel}</span>
                <ChevronRight size={14} aria-hidden="true" />
              </button>
              {hasEffort && <div className="gc-codex-picker-slider-row" aria-label="推理强度">
                <div className="gc-codex-picker-slider-wrap">
                  <div className="gc-codex-picker-track" aria-hidden="true">
                    <span className="gc-codex-picker-track-fill" style={{ width: `${effortOptions.length <= 1 ? 100 : (currentIndex / (effortOptions.length - 1)) * 100}%` }} />
                    {effortOptions.map((option, index) => (
                      <i key={option.value} style={{ left: `${effortOptions.length <= 1 ? 50 : (index / (effortOptions.length - 1)) * 100}%` }} />
                    ))}
                  </div>
                  <input
                    className="gc-codex-picker-range"
                    type="range"
                    min={0}
                    max={Math.max(0, effortOptions.length - 1)}
                    step={1}
                    value={currentIndex}
                    aria-label="推理强度"
                    onChange={(event) => chooseEffort(effortOptions[Number(event.target.value)]?.value || effort)}
                  />
                </div>
                <button
                  type="button"
                  className="gc-codex-picker-infinity"
                  aria-label="最高思考档位"
                  title="切换到当前模型支持的最高思考档位"
                  onClick={() => chooseEffort(effortOptions[effortOptions.length - 1]?.value || effort)}
                >∞</button>
              </div>}
            </>
          ) : (
            <>
              <div className="gc-codex-picker-model-head">
                <button type="button" aria-label="返回模型与思考程度" onClick={() => setView("root")}><ChevronLeft size={14} /></button>
                <span>模型</span>
                <button type="button" className="gc-codex-picker-refresh" aria-label="刷新模型目录" title="刷新模型目录" onClick={onRefresh}>
                  <RefreshCw size={12} className={loading ? "spin" : ""} />
                </button>
              </div>
              <div className="gc-codex-picker-search"><Search size={12} aria-hidden="true" /><input autoFocus value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索模型" /></div>
              <div className="gc-codex-picker-model-list">
                {entries.map((entry) => {
                  const active = entry.provider === provider && entry.id === model;
                                  return <button key={`${entry.provider}:${entry.id}`} type="button" role="menuitemradio" aria-label={entry.label} aria-checked={active} className={active ? "active" : ""} onClick={() => chooseModel(entry.provider, entry.id)}>
                    <span className="gc-codex-model-dot" data-ready={entry.ready ? "true" : "false"} />
                    <span className="gc-codex-model-main"><strong>{entry.label}</strong><small>{entry.groupName}</small></span>
                    {active && <Check size={14} aria-hidden="true" />}
                  </button>;
                })}
                {!entries.length && <p className="gc-codex-picker-empty">没有匹配的模型</p>}
              </div>
              <div className="gc-codex-picker-footer">
                {onSwitchToGeminiWeb && <button type="button" onClick={() => { close(); onSwitchToGeminiWeb(); }}>Gemini 网页伴侣模式</button>}
                <button type="button" onClick={() => { close(); onManageProviders(); }}>管理模型通道</button>
              </div>
            </>
          )}
        </div>,
        document.body
      )}
    </>
  );
}
