import React, { useEffect, useMemo, useRef, useState } from "react";
import { Check, ChevronDown, Cpu, Plus, RefreshCw, Search, Sparkles } from "lucide-react";
import type { ModelCatalogGroup } from "../types";

interface Props {
  groups: ModelCatalogGroup[];
  provider: string;
  model: string;
  loading?: boolean;
  onSelect: (provider: string, model: string) => void;
  onRefresh: () => void;
  onManageProviders: () => void;
  onSwitchToGeminiWeb?: () => void;
}

export const ModelPicker: React.FC<Props> = ({
  groups,
  provider,
  model,
  loading,
  onSelect,
  onRefresh,
  onManageProviders,
  onSwitchToGeminiWeb,
}) => {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setTimeout(() => inputRef.current?.focus(), 15);
    const onDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const activeDisplay = useMemo(() => {
    const grp = groups.find((g) => g.provider === provider);
    const exact = model ? grp?.models.find((m) => m.id === model) : undefined;
    if (exact) {
      return {
        label: exact.label,
        badge: grp?.badge || "AI",
        unmatched: false,
      };
    }
    if (model) {
      return {
        label: `${model}（目录未匹配）`,
        badge: grp?.badge || "AI",
        unmatched: true,
      };
    }
    const fallback = grp?.models[0];
    return {
      label: fallback?.label || provider,
      badge: grp?.badge || "AI",
      unmatched: false,
    };
  }, [groups, provider, model]);

  const filteredGroups = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return groups;
    return groups
      .map((g) => {
        const grpHit = g.name.toLowerCase().includes(q) || g.badge.toLowerCase().includes(q);
        const ms = grpHit ? g.models : g.models.filter((m) => `${m.id} ${m.label}`.toLowerCase().includes(q));
        return { ...g, models: ms };
      })
      .filter((g) => g.models.length > 0);
  }, [groups, query]);

  return (
    <div className="popover-wrap" ref={wrapRef}>
      <button
        type="button"
        className={`popover-trigger ${open ? "open" : ""}`}
        onClick={() => setOpen((o) => !o)}
        title={`当前模型：${activeDisplay.label}（点击切换任意通道与模型）`}
      >
        <Cpu size={12} color="var(--accent)" style={{ flexShrink: 0 }} />
        <span style={{ minWidth: 0, flex: "1 1 auto", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", color: "var(--ink)" }}>
          {activeDisplay.label}
        </span>
        <span className="model-badge-mini" style={{ flexShrink: 0 }}>{activeDisplay.badge}</span>
        <ChevronDown size={11} style={{ opacity: 0.65, flexShrink: 0 }} />
      </button>

      {open && (
        <div className="model-picker-menu">
          <div className="model-picker-head">
            <Search size={12} color="var(--ink-3)" />
            <input
              ref={inputRef}
              placeholder="搜 CC Switch / Gemini / Claude / GPT / DeepSeek…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <button
              type="button"
              className="btn btn-ghost btn-icon sm"
              onClick={onRefresh}
              title="重新拉取本机与已配置模型清单"
            >
              <RefreshCw size={11} className={loading ? "spin" : ""} />
            </button>
          </div>

          <div className="model-picker-list">
            {filteredGroups.map((g) => (
              <div key={g.provider} className="model-picker-group">
                <div className="model-picker-group-head">
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 5, minWidth: 0 }}>
                    <span className={`ready-dot ${g.ready ? "on" : ""}`} />
                    <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{g.name}</span>
                  </span>
                  <span className="model-badge-mini">{g.badge}</span>
                </div>
                {g.models.map((m) => {
                  const active = g.provider === provider && (model ? m.id === model : m.id === g.models[0]?.id);
                  return (
                    <button
                      key={`${g.provider}:${m.id}`}
                      type="button"
                      className={`popover-item ${active ? "active" : ""}`}
                      onClick={() => {
                        onSelect(g.provider, m.id);
                        setOpen(false);
                      }}
                    >
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <div style={{ fontWeight: active ? 600 : 500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                          {m.label}
                        </div>
                        {m.label !== m.id && (
                          <div className="popover-item-sub mono">{m.id}</div>
                        )}
                      </div>
                      {active && <Check size={13} color="var(--accent)" />}
                    </button>
                  );
                })}
              </div>
            ))}
            {filteredGroups.length === 0 && (
              <div style={{ padding: 14, textAlign: "center", fontSize: 11.5, color: "var(--ink-3)" }}>
                无匹配模型，可点下方添加外部 API 通道
              </div>
            )}
          </div>

          <div className="model-picker-foot">
            {onSwitchToGeminiWeb && (
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                style={{ width: "100%", justifyContent: "space-between", color: "var(--ink)" }}
                onClick={() => {
                  setOpen(false);
                  onSwitchToGeminiWeb();
                }}
                title="内嵌 Chrome 原版 Gemini 网页与画布联动（免配 API，适合已登录用户）"
              >
                <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                  <Sparkles size={12} color="var(--accent)" />
                  <span>Gemini 网页伴侣模式</span>
                </span>
                <span className="model-badge-mini">免配直连</span>
              </button>
            )}
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              style={{ width: "100%", justifyContent: "flex-start", color: "var(--accent)" }}
              onClick={() => {
                setOpen(false);
                onManageProviders();
              }}
            >
              <Plus size={12} /> 管理通道 · CC Switch 自动同步 · 自定义 API
            </button>
          </div>
        </div>
      )}
    </div>
  );
};
