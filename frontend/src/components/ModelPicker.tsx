import React, { useEffect, useMemo, useRef, useState } from "react";
import { Check, ChevronDown, Plus, RefreshCw, Search, Sparkles } from "lucide-react";
import type { EffortLevel, ModelCatalogGroup, ModelCatalogItem } from "../types";
import {
  VENDOR_META,
  VENDOR_ORDER,
  VendorIcon,
  extractEffortSuffix,
  inferModelFamilyKey,
  inferModelVendor,
  pickDefaultEffort,
  type VendorId,
} from "./VendorIcon";

interface Props {
  groups: ModelCatalogGroup[];
  provider: string;
  model: string;
  effort?: EffortLevel;
  loading?: boolean;
  onSelect: (provider: string, model: string) => void;
  onRefresh: () => void;
  onManageProviders: () => void;
  onSwitchToGeminiWeb?: () => void;
}

interface PickerEntry {
  key: string;
  provider: string;
  groupName: string;
  badge: string;
  ready: boolean;
  vendor: VendorId;
  vendorLabel: string;
  label: string;
  subId: string;
  searchText: string;
  modelIds: string[];
  defaultModelId: string;
  defaultEffort?: EffortLevel;
  effortModelMap?: Record<string, string>;
  tierCount: number;
  isFirstInGroup: boolean;
}

function buildPickerEntries(groups: ModelCatalogGroup[]): PickerEntry[] {
  const entries: PickerEntry[] = [];

  for (const g of groups) {
    // Count how many items share each family key within this provider group
    const familyBuckets = new Map<string, { label: string; items: ModelCatalogItem[]; efforts: Map<EffortLevel, string> }>();
    const familyCounts = new Map<string, number>();

    for (const m of g.models) {
      const fam = inferModelFamilyKey(m, g.provider);
      if (fam) {
        familyCounts.set(fam.familyId, (familyCounts.get(fam.familyId) || 0) + 1);
      }
    }

    const emittedFamilies = new Set<string>();
    const firstModelId = g.models[0]?.id;

    for (const m of g.models) {
      const fam = inferModelFamilyKey(m, g.provider);
      const bucketSize = fam ? familyCounts.get(fam.familyId) || 0 : 0;
      const shouldCollapse = Boolean(fam && bucketSize >= 2);

      if (shouldCollapse && fam) {
        let bucket = familyBuckets.get(fam.familyId);
        if (!bucket) {
          bucket = { label: fam.familyLabel, items: [], efforts: new Map() };
          familyBuckets.set(fam.familyId, bucket);
        }
        bucket.items.push(m);
        const eff = fam.effort || m.fixedEffort || extractEffortSuffix(m.id);
        if (eff) bucket.efforts.set(eff, m.id);
        if (m.effortModelMap) {
          for (const [k, v] of Object.entries(m.effortModelMap)) {
            bucket.efforts.set(k as EffortLevel, v);
          }
        }
        if (emittedFamilies.has(fam.familyId)) continue;
        emittedFamilies.add(fam.familyId);

        // Build placeholder; finalize after collecting all siblings
        const vendor = inferModelVendor(m.id, g.provider, m.vendor);
        entries.push({
          key: `${g.provider}::fam::${fam.familyId}`,
          provider: g.provider,
          groupName: g.name,
          badge: g.badge,
          ready: g.ready,
          vendor,
          vendorLabel: m.vendorLabel || VENDOR_META[vendor].label,
          label: fam.familyLabel,
          subId: fam.familyId,
          searchText: "",
          modelIds: [],
          defaultModelId: m.id,
          tierCount: 0,
          isFirstInGroup: m.id === firstModelId,
        });
      } else {
        const vendor = inferModelVendor(m.id, g.provider, m.vendor);
        const tierCount =
          m.supportsEffort === false
            ? 0
            : Array.isArray(m.effortLevels) && m.effortLevels.length > 0
            ? m.effortLevels.length
            : m.effortModelMap
            ? Object.keys(m.effortModelMap).length
            : 0;
        entries.push({
          key: `${g.provider}:${m.id}`,
          provider: g.provider,
          groupName: g.name,
          badge: g.badge,
          ready: g.ready,
          vendor,
          vendorLabel: m.vendorLabel || VENDOR_META[vendor].label,
          label: m.label,
          subId: m.id,
          searchText: `${m.id} ${m.label} ${g.name} ${g.badge} ${VENDOR_META[vendor].label} ${m.vendorLabel || ""}`.toLowerCase(),
          modelIds: [m.id],
          defaultModelId: m.id,
          defaultEffort: m.defaultEffort || m.fixedEffort,
          effortModelMap: m.effortModelMap,
          tierCount,
          isFirstInGroup: m.id === firstModelId,
        });
      }
    }

    // Finalize collapsed family entries with complete sibling lists & effort maps
    for (const entry of entries) {
      if (entry.provider !== g.provider || !entry.key.startsWith(`${g.provider}::fam::`)) continue;
      const famId = entry.key.slice(`${g.provider}::fam::`.length);
      const bucket = familyBuckets.get(famId);
      if (!bucket) continue;
      const effortMap: Record<string, string> = {};
      bucket.efforts.forEach((mid, eff) => {
        effortMap[eff] = mid;
      });
      const availableEfforts = Array.from(bucket.efforts.keys());
      const preferredDefault = pickDefaultEffort(
        availableEfforts,
        bucket.items.find((x) => x.defaultEffort)?.defaultEffort
      );
      entry.modelIds = bucket.items.map((x) => x.id);
      entry.isFirstInGroup = Boolean(firstModelId && entry.modelIds.includes(firstModelId));
      entry.defaultEffort = preferredDefault;
      entry.defaultModelId = (preferredDefault && effortMap[preferredDefault]) || bucket.items[0].id;
      entry.effortModelMap = Object.keys(effortMap).length > 0 ? effortMap : undefined;
      entry.tierCount = Math.max(availableEfforts.length, bucket.items.length);
      entry.searchText = [
        famId,
        bucket.label,
        g.name,
        g.badge,
        VENDOR_META[entry.vendor].label,
        ...bucket.items.map((x) => `${x.id} ${x.label}`),
      ]
        .join(" ")
        .toLowerCase();
    }
  }

  return entries;
}

export const ModelPicker: React.FC<Props> = ({
  groups,
  provider,
  model,
  effort,
  loading,
  onSelect,
  onRefresh,
  onManageProviders,
  onSwitchToGeminiWeb,
}) => {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [selectedVendor, setSelectedVendor] = useState<VendorId | "all">("all");
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setSelectedVendor("all");
    const timer = setTimeout(() => inputRef.current?.focus(), 15);
    const onDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      clearTimeout(timer);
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
        vendor: inferModelVendor(exact.id, provider, exact.vendor),
        unmatched: false,
      };
    }
    if (model) {
      return {
        label: `${model}（目录未匹配）`,
        badge: grp?.badge || "AI",
        vendor: inferModelVendor(model, provider),
        unmatched: true,
      };
    }
    const fallback = grp?.models[0];
    return {
      label: fallback?.label || provider,
      badge: grp?.badge || "AI",
      vendor: inferModelVendor(fallback?.id || "", provider, fallback?.vendor),
      unmatched: false,
    };
  }, [groups, provider, model]);

  const allEntries = useMemo(() => buildPickerEntries(groups), [groups]);

  const vendorTabs = useMemo(() => {
    const counts = new Map<VendorId, { count: number; label: string }>();
    for (const entry of allEntries) {
      const prev = counts.get(entry.vendor);
      counts.set(entry.vendor, {
        count: (prev?.count || 0) + 1,
        label: prev?.label || VENDOR_META[entry.vendor].shortLabel,
      });
    }
    return VENDOR_ORDER.filter((v) => counts.has(v)).map((v) => ({
      vendor: v,
      label: counts.get(v)!.label,
      count: counts.get(v)!.count,
    }));
  }, [allEntries]);

  const vendorSections = useMemo(() => {
    const q = query.trim().toLowerCase();
    const filtered = allEntries.filter((entry) => {
      if (selectedVendor !== "all" && entry.vendor !== selectedVendor) return false;
      if (q && !entry.searchText.includes(q)) return false;
      return true;
    });

    const map = new Map<VendorId, PickerEntry[]>();
    for (const entry of filtered) {
      const bucket = map.get(entry.vendor);
      if (bucket) bucket.push(entry);
      else map.set(entry.vendor, [entry]);
    }

    return VENDOR_ORDER.filter((v) => map.has(v)).map((v) => ({
      vendor: v,
      label: VENDOR_META[v].label,
      entries: map.get(v)!,
    }));
  }, [allEntries, query, selectedVendor]);

  const handleChooseEntry = (entry: PickerEntry) => {
    let targetModel = entry.defaultModelId;
    if (entry.effortModelMap) {
      if (effort && entry.effortModelMap[effort]) {
        targetModel = entry.effortModelMap[effort];
      } else if (entry.defaultEffort && entry.effortModelMap[entry.defaultEffort]) {
        targetModel = entry.effortModelMap[entry.defaultEffort];
      }
    }
    onSelect(entry.provider, targetModel);
    setOpen(false);
  };

  return (
    <div className="popover-wrap" ref={wrapRef}>
      <button
        type="button"
        className={`popover-trigger ${open ? "open" : ""}`}
        onClick={() => setOpen((o) => !o)}
        title={`当前模型：${activeDisplay.label}（点击切换任意通道与模型）`}
      >
        <VendorIcon vendor={activeDisplay.vendor} size={13} />
        <span style={{ minWidth: 0, flex: "1 1 auto", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", color: "var(--ink)" }}>
          {activeDisplay.label}
        </span>
        <span className="model-badge-mini" style={{ flexShrink: 0 }}>{activeDisplay.badge}</span>
        <ChevronDown size={11} className="popover-chevron" style={{ opacity: 0.65, flexShrink: 0 }} />
      </button>

      {open && (
        <div className="model-picker-menu">
          <div className="model-picker-head">
            <Search size={12} color="var(--ink-3)" />
            <input
              ref={inputRef}
              placeholder="搜 OpenAI / Gemini / Claude / DeepSeek / 通道…"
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

          {vendorTabs.length > 1 && (
            <div className="model-vendor-tabs" role="tablist" aria-label="按厂家筛选模型">
              <button
                type="button"
                role="tab"
                aria-selected={selectedVendor === "all"}
                className={`model-vendor-tab ${selectedVendor === "all" ? "active" : ""}`}
                onClick={() => setSelectedVendor("all")}
              >
                <span>全部</span>
                <span className="model-vendor-count">{allEntries.length}</span>
              </button>
              {vendorTabs.map((tab) => (
                <button
                  key={tab.vendor}
                  type="button"
                  role="tab"
                  aria-selected={selectedVendor === tab.vendor}
                  className={`model-vendor-tab ${selectedVendor === tab.vendor ? "active" : ""}`}
                  data-vendor-tab={tab.vendor}
                  onClick={() => setSelectedVendor(tab.vendor)}
                >
                  <VendorIcon vendor={tab.vendor} size={12} />
                  <span>{tab.label}</span>
                  <span className="model-vendor-count">{tab.count}</span>
                </button>
              ))}
            </div>
          )}

          <div className="model-picker-list">
            {vendorSections.map((sec) => (
              <div key={sec.vendor} className="model-picker-group" data-vendor-section={sec.vendor}>
                <div className="model-picker-group-head">
                  <span className="model-vendor-head-left">
                    <VendorIcon vendor={sec.vendor} size={13} />
                    <span className="model-vendor-head-title">{sec.label}</span>
                  </span>
                  <span className="model-vendor-head-count">{sec.entries.length}</span>
                </div>
                {sec.entries.map((entry) => {
                  const active =
                    entry.provider === provider &&
                    (model ? entry.modelIds.includes(model) : entry.isFirstInGroup);
                  return (
                    <button
                      key={entry.key}
                      type="button"
                      className={`popover-item model-picker-item ${active ? "active" : ""}`}
                      onClick={() => handleChooseEntry(entry)}
                    >
                      <div className="model-picker-item-main">
                        <div className="model-picker-item-title-row">
                          <span className="model-picker-item-label" style={{ fontWeight: active ? 600 : 500 }}>
                            {entry.label}
                          </span>
                          {entry.tierCount >= 2 && (
                            <span className="model-tier-pill">{entry.tierCount} 档思考</span>
                          )}
                        </div>
                        <div className="popover-item-sub model-picker-item-sub">
                          <span className={`ready-dot ${entry.ready ? "on" : ""}`} />
                          <span className="model-picker-source">{entry.groupName}</span>
                          <span className="model-picker-dot-sep">·</span>
                          <span className="mono model-picker-sub-id">{entry.subId}</span>
                        </div>
                      </div>
                      <div className="model-picker-item-right">
                        <span className="model-badge-mini">{entry.badge}</span>
                        {active && <Check size={13} color="var(--accent)" />}
                      </div>
                    </button>
                  );
                })}
              </div>
            ))}
            {vendorSections.length === 0 && (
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
