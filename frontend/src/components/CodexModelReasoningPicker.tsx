import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
} from "react";
import { createPortal } from "react-dom";
import {
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Globe,
  Infinity as InfinityIcon,
  RefreshCw,
  Search,
  SlidersHorizontal,
  X,
} from "lucide-react";
import type { EffortLevel, ModelCatalogGroup, ModelCatalogItem } from "../types";
import {
  VENDOR_META,
  VENDOR_ORDER,
  VendorIcon,
  extractEffortSuffix,
  inferModelFamilyKey,
  inferModelVendor,
  pickDefaultEffort,
  stripEffortSuffixFromLabel,
  type ResolvedEffortOption,
  type VendorId,
} from "./VendorIcon";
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

type IntensityLevel = "none" | "calm" | "warm" | "intense" | "ultra";

interface PickerModelEntry {
  key: string;
  provider: string;
  groupName: string;
  cleanGroupName: string;
  badge: string;
  ready: boolean;
  vendor: VendorId;
  vendorLabel: string;
  label: string;
  modelIds: string[];
  defaultModelId: string;
  defaultEffort?: EffortLevel;
  effortModelMap?: Record<string, string>;
  tierCount: number;
  searchText: string;
}

interface StarParticleSpec {
  id: number;
  x: string;
  y: string;
  size: string;
  dur: string;
  delay: string;
  driftX: string;
  driftY: string;
  tone: "white" | "blue" | "lavender" | "violet";
}

const STAR_PARTICLES: StarParticleSpec[] = [
  { id: 1, x: "9%", y: "22%", size: "2px", dur: "4.6s", delay: "-0.4s", driftX: "2px", driftY: "-12px", tone: "blue" },
  { id: 2, x: "18%", y: "68%", size: "1.5px", dur: "5.2s", delay: "-2.1s", driftX: "-2px", driftY: "-14px", tone: "white" },
  { id: 3, x: "26%", y: "14%", size: "2.5px", dur: "4.1s", delay: "-1.3s", driftX: "3px", driftY: "-10px", tone: "lavender" },
  { id: 4, x: "33%", y: "44%", size: "1.5px", dur: "5.6s", delay: "-3.2s", driftX: "-1px", driftY: "-16px", tone: "violet" },
  { id: 5, x: "42%", y: "19%", size: "2px", dur: "4.8s", delay: "-0.8s", driftX: "2px", driftY: "-11px", tone: "white" },
  { id: 6, x: "51%", y: "74%", size: "2px", dur: "5.1s", delay: "-2.7s", driftX: "-2px", driftY: "-15px", tone: "blue" },
  { id: 7, x: "58%", y: "12%", size: "3px", dur: "4.3s", delay: "-1.9s", driftX: "2px", driftY: "-12px", tone: "lavender" },
  { id: 8, x: "66%", y: "36%", size: "1.5px", dur: "5.4s", delay: "-3.6s", driftX: "-3px", driftY: "-14px", tone: "white" },
  { id: 9, x: "74%", y: "20%", size: "2px", dur: "4.5s", delay: "-1.1s", driftX: "1px", driftY: "-13px", tone: "violet" },
  { id: 10, x: "82%", y: "62%", size: "2.5px", dur: "4.9s", delay: "-2.4s", driftX: "-2px", driftY: "-15px", tone: "lavender" },
  { id: 11, x: "90%", y: "26%", size: "1.5px", dur: "5.3s", delay: "-0.5s", driftX: "-1px", driftY: "-12px", tone: "blue" },
  { id: 12, x: "14%", y: "48%", size: "2px", dur: "5.0s", delay: "-3.9s", driftX: "3px", driftY: "-13px", tone: "violet" },
  { id: 13, x: "48%", y: "30%", size: "1.5px", dur: "4.4s", delay: "-1.6s", driftX: "-2px", driftY: "-10px", tone: "blue" },
  { id: 14, x: "63%", y: "78%", size: "2px", dur: "5.5s", delay: "-2.9s", driftX: "2px", driftY: "-16px", tone: "white" },
  { id: 15, x: "79%", y: "46%", size: "1.5px", dur: "4.7s", delay: "-0.2s", driftX: "-1px", driftY: "-11px", tone: "lavender" },
  { id: 16, x: "30%", y: "82%", size: "2px", dur: "5.2s", delay: "-3.4s", driftX: "2px", driftY: "-14px", tone: "violet" },
];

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

const EFFORT_SUBS: Partial<Record<EffortLevel, string>> = {
  none: "关闭思考链，最快直答",
  minimal: "极简推理，轻量即时回复",
  low: "快速响应，适合轻量微调",
  medium: "速度与推理深度均衡",
  high: "深度思考，适合复杂任务",
  xhigh: "极高强度推理，严密推演",
  max: "最大思考预算，处理难题",
  ultra: "极致深度推理，多步验证",
  persistent: "持久深度思考，适合长链路",
};

const ULTRA_HINTS: Partial<Record<EffortLevel, string>> = {
  ultra: "多步深度推演 · 更快消耗额度",
  persistent: "持久自主推进 · 持续执行长链路任务",
};

const SLIDER_THUMB_PX = 22;

function resolveIntensity(effort: EffortLevel, hasEffort: boolean): IntensityLevel {
  if (!hasEffort) return "none";
  if (effort === "none" || effort === "minimal" || effort === "low") return "calm";
  if (effort === "medium" || effort === "high") return "warm";
  if (effort === "xhigh" || effort === "max") return "intense";
  if (effort === "ultra" || effort === "persistent") return "ultra";
  return "warm";
}

function mixChannel(a: number, b: number, t: number) {
  return Math.round(a + (b - a) * t);
}

function interpolateAccentRgb(ratio: number): string {
  const clamped = Math.max(0, Math.min(1, ratio));
  // #4D93F8 (77,147,248) -> #9333EA (147,51,234) -> #C084FC (192,132,252)
  if (clamped <= 0.62) {
    const t = clamped / 0.62;
    return `${mixChannel(77, 147, t)}, ${mixChannel(147, 51, t)}, ${mixChannel(248, 234, t)}`;
  }
  const t = (clamped - 0.62) / 0.38;
  return `${mixChannel(147, 192, t)}, ${mixChannel(51, 132, t)}, ${mixChannel(234, 252, t)}`;
}

function effortLabel(option: ResolvedEffortOption | undefined, value: EffortLevel) {
  return EFFORT_LABELS[value] || option?.label || value;
}

function effortSub(option: ResolvedEffortOption | undefined, value: EffortLevel) {
  if (EFFORT_SUBS[value]) return EFFORT_SUBS[value]!;
  return option?.sub?.trim() || "";
}

function sliderPosCalc(ratio: number) {
  const clamped = Math.max(0, Math.min(1, ratio));
  return `calc(${SLIDER_THUMB_PX / 2}px + (100% - ${SLIDER_THUMB_PX}px) * ${clamped})`;
}

function cleanGroupSubtitle(name: string) {
  const raw = (name || "").trim();
  if (!raw) return "";
  const stripped = raw.replace(/\s*[（(][^）)]*[）)]\s*$/, "").trim();
  return stripped || raw;
}

function resolveActiveModel(groups: ModelCatalogGroup[], provider: string, model: string, hasEffort: boolean) {
  const group = groups.find((entry) => entry.provider === provider);
  const current = model ? group?.models.find((entry) => entry.id === model) : group?.models[0];
  const rawLabel = current?.label || model || group?.name || provider || "选择模型";
  const label = hasEffort ? stripEffortSuffixFromLabel(rawLabel) : rawLabel;
  const vendor = inferModelVendor(current?.id || model || "", provider, current?.vendor);
  return { label, rawLabel, vendor };
}

function buildModelEntries(groups: ModelCatalogGroup[]): PickerModelEntry[] {
  const entries: PickerModelEntry[] = [];

  for (const group of groups) {
    const familyCounts = new Map<string, number>();
    const familyBuckets = new Map<
      string,
      { label: string; items: ModelCatalogItem[]; efforts: Map<EffortLevel, string> }
    >();

    for (const item of group.models) {
      const fam = inferModelFamilyKey(item, group.provider);
      if (fam) {
        familyCounts.set(fam.familyId, (familyCounts.get(fam.familyId) || 0) + 1);
      }
    }

    const emittedFamilies = new Set<string>();
    const subtitle = cleanGroupSubtitle(group.name);

    for (const item of group.models) {
      const fam = inferModelFamilyKey(item, group.provider);
      const shouldCollapse = Boolean(fam && (familyCounts.get(fam.familyId) || 0) >= 2);

      if (shouldCollapse && fam) {
        let bucket = familyBuckets.get(fam.familyId);
        if (!bucket) {
          bucket = { label: fam.familyLabel, items: [], efforts: new Map() };
          familyBuckets.set(fam.familyId, bucket);
        }
        bucket.items.push(item);
        const eff = fam.effort || item.fixedEffort || extractEffortSuffix(item.id);
        if (eff) bucket.efforts.set(eff, item.id);
        if (item.effortModelMap) {
          for (const [k, v] of Object.entries(item.effortModelMap)) {
            bucket.efforts.set(k as EffortLevel, v);
          }
        }
        if (emittedFamilies.has(fam.familyId)) continue;
        emittedFamilies.add(fam.familyId);

        const vendor = inferModelVendor(item.id, group.provider, item.vendor);
        entries.push({
          key: `${group.provider}::fam::${fam.familyId}`,
          provider: group.provider,
          groupName: group.name,
          cleanGroupName: subtitle,
          badge: group.badge,
          ready: group.ready,
          vendor,
          vendorLabel: item.vendorLabel || VENDOR_META[vendor].label,
          label: fam.familyLabel,
          modelIds: [],
          defaultModelId: item.id,
          tierCount: 0,
          searchText: "",
        });
      } else {
        const vendor = inferModelVendor(item.id, group.provider, item.vendor);
        const tierCount =
          item.supportsEffort === false
            ? 0
            : Array.isArray(item.effortLevels) && item.effortLevels.length > 0
            ? item.effortLevels.length
            : item.effortModelMap
            ? Object.keys(item.effortModelMap).length
            : 0;

        entries.push({
          key: `${group.provider}:${item.id}`,
          provider: group.provider,
          groupName: group.name,
          cleanGroupName: subtitle,
          badge: group.badge,
          ready: group.ready,
          vendor,
          vendorLabel: item.vendorLabel || VENDOR_META[vendor].label,
          label: item.label || item.id,
          modelIds: [item.id],
          defaultModelId: item.id,
          defaultEffort: item.defaultEffort || item.fixedEffort,
          effortModelMap: item.effortModelMap,
          tierCount,
          searchText: [
            item.id,
            item.label,
            group.name,
            group.badge,
            VENDOR_META[vendor].label,
            VENDOR_META[vendor].shortLabel,
            item.vendorLabel || "",
          ]
            .join(" ")
            .toLowerCase(),
        });
      }
    }

    for (const entry of entries) {
      if (entry.provider !== group.provider || !entry.key.startsWith(`${group.provider}::fam::`)) continue;
      const famId = entry.key.slice(`${group.provider}::fam::`.length);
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
      entry.defaultEffort = preferredDefault;
      entry.defaultModelId = (preferredDefault && effortMap[preferredDefault]) || bucket.items[0].id;
      entry.effortModelMap = Object.keys(effortMap).length > 0 ? effortMap : undefined;
      entry.tierCount = Math.max(availableEfforts.length, bucket.items.length);
      entry.searchText = [
        famId,
        bucket.label,
        group.name,
        group.badge,
        VENDOR_META[entry.vendor].label,
        VENDOR_META[entry.vendor].shortLabel,
        ...bucket.items.map((x) => `${x.id} ${x.label}`),
      ]
        .join(" ")
        .toLowerCase();
    }
  }

  return entries;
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
  const searchInputRef = useRef<HTMLInputElement>(null);
  const lastStandardEffortRef = useRef<EffortLevel | null>(null);
  const [open, setOpen] = useState(false);
  const [view, setView] = useState<"root" | "models">("root");
  const [query, setQuery] = useState("");
  const [activeVendorTab, setActiveVendorTab] = useState<VendorId | "all">("all");
  const [pendingEffort, setPendingEffort] = useState<EffortLevel | null>(null);
  const panelId = useId();

  useEffect(() => {
    setPendingEffort(null);
  }, [effort, provider, model]);

  const effectiveEffort = pendingEffort ?? effort;
  const hasEffort = effortOptions.length > 0;
  const currentIndex = hasEffort
    ? Math.max(0, effortOptions.findIndex((option) => option.value === effectiveEffort))
    : 0;
  const currentOption = hasEffort ? effortOptions[currentIndex] : undefined;
  const maxOption = hasEffort ? effortOptions[effortOptions.length - 1] : undefined;
  const isMaxEffort = hasEffort && currentIndex === effortOptions.length - 1;
  const sliderRatio = !hasEffort || effortOptions.length <= 1 ? 0.5 : currentIndex / (effortOptions.length - 1);
  const intensity = resolveIntensity(effectiveEffort, hasEffort);
  const currentEffortText = effortLabel(currentOption, effectiveEffort);
  const currentEffortSub = effortSub(currentOption, effectiveEffort);
  const ultraHint = intensity === "ultra" ? ULTRA_HINTS[effectiveEffort] : undefined;

  useEffect(() => {
    if (hasEffort && effectiveEffort !== "persistent") {
      lastStandardEffortRef.current = effectiveEffort;
    }
  }, [hasEffort, effectiveEffort]);

  const fxStyle = useMemo<CSSProperties>(() => {
    const ratioRounded = Number(sliderRatio.toFixed(4));
    const accentRgb = interpolateAccentRgb(ratioRounded);
    return {
      ["--gc-ratio" as string]: String(ratioRounded),
      ["--gc-accent-rgb" as string]: accentRgb,
    };
  }, [sliderRatio]);

  const active = useMemo(
    () => resolveActiveModel(groups, provider, model, hasEffort),
    [groups, provider, model, hasEffort]
  );

  const allEntries = useMemo(() => buildModelEntries(groups), [groups]);

  const vendorTabs = useMemo(() => {
    const counts = new Map<VendorId, number>();
    for (const entry of allEntries) {
      counts.set(entry.vendor, (counts.get(entry.vendor) || 0) + 1);
    }
    return VENDOR_ORDER.filter((v) => counts.has(v)).map((v) => ({
      vendor: v,
      label: VENDOR_META[v].shortLabel,
      count: counts.get(v)!,
    }));
  }, [allEntries]);

  const vendorSections = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const filtered = allEntries.filter((entry) => {
      if (activeVendorTab !== "all" && entry.vendor !== activeVendorTab) return false;
      if (needle && !entry.searchText.includes(needle)) return false;
      return true;
    });

    const buckets = new Map<VendorId, PickerModelEntry[]>();
    for (const entry of filtered) {
      const bucket = buckets.get(entry.vendor);
      if (bucket) bucket.push(entry);
      else buckets.set(entry.vendor, [entry]);
    }

    return VENDOR_ORDER.filter((v) => buckets.has(v)).map((v) => ({
      vendor: v,
      label: VENDOR_META[v].label,
      entries: buckets.get(v)!,
    }));
  }, [allEntries, query, activeVendorTab]);

  const visibleCount = useMemo(
    () => vendorSections.reduce((sum, section) => sum + section.entries.length, 0),
    [vendorSections]
  );

  const close = useCallback(() => {
    setOpen(false);
    setView("root");
    setQuery("");
    setActiveVendorTab("all");
    triggerRef.current?.focus({ preventScroll: true });
  }, []);

  useLayoutEffect(() => {
    if (!open) return;
    const trigger = triggerRef.current;
    const panel = panelRef.current;
    if (!trigger || !panel) return;

    const place = () => {
      const rect = trigger.getBoundingClientRect();
      const width = panel.offsetWidth || (view === "models" ? 340 : 264);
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

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        close();
      }
    };

    place();
    document.addEventListener("pointerdown", onPointerDown, true);
    document.addEventListener("keydown", onKeyDown);
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);

    const observer =
      typeof ResizeObserver !== "undefined" ? new ResizeObserver(place) : null;
    observer?.observe(panel);

    return () => {
      document.removeEventListener("pointerdown", onPointerDown, true);
      document.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("resize", place);
      window.removeEventListener("scroll", place, true);
      observer?.disconnect();
    };
  }, [open, view, activeVendorTab, query, visibleCount, ultraHint, close]);

  const chooseEffort = (next: EffortLevel) => {
    if (next !== effectiveEffort) {
      if (effectiveEffort !== "persistent" && next === "persistent") {
        lastStandardEffortRef.current = effectiveEffort;
      }
      setPendingEffort(next);
      onChangeEffort(next);
    }
  };

  const handleInfinityClick = () => {
    if (!maxOption) return;
    if (maxOption.value === "persistent" && effectiveEffort === "persistent") {
      const fallback = lastStandardEffortRef.current;
      if (
        fallback &&
        fallback !== "persistent" &&
        effortOptions.some((option) => option.value === fallback)
      ) {
        chooseEffort(fallback);
        return;
      }
    }
    if (effectiveEffort !== maxOption.value) {
      if (effectiveEffort !== "persistent") {
        lastStandardEffortRef.current = effectiveEffort;
      }
      chooseEffort(maxOption.value);
    } else {
      onChangeEffort(maxOption.value);
    }
  };

  const chooseModelEntry = (entry: PickerModelEntry) => {
    let targetModel = entry.defaultModelId;
    if (entry.effortModelMap) {
      if (effort && entry.effortModelMap[effort]) {
        targetModel = entry.effortModelMap[effort];
      } else if (entry.defaultEffort && entry.effortModelMap[entry.defaultEffort]) {
        targetModel = entry.effortModelMap[entry.defaultEffort];
      } else if (entry.effortModelMap.high) {
        targetModel = entry.effortModelMap.high;
      }
    }
    onSelectModel(entry.provider, targetModel);
    close();
  };

  const firstOptionLabel = hasEffort
    ? effortLabel(effortOptions[0], effortOptions[0].value)
    : "";
  const lastOptionLabel = hasEffort && maxOption
    ? effortLabel(maxOption, maxOption.value)
    : "";

  const showSectionHeaders = activeVendorTab === "all" && vendorSections.length > 0;
  const canTogglePersistent = maxOption?.value === "persistent" && effectiveEffort === "persistent";

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={`gc-codex-picker-trigger ${open ? "open" : ""}`}
        data-effort={effectiveEffort}
        data-intensity={intensity}
        style={fxStyle}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        aria-label="模型与思考程度"
        title={
          hasEffort
            ? `模型 ${active.label} · 思考程度 ${currentEffortText}`
            : `模型 ${active.label}`
        }
        onClick={() => setOpen((value) => !value)}
      >
        <VendorIcon vendor={active.vendor} size={13} className="gc-codex-trigger-icon" />
        <span className="gc-codex-trigger-model">{active.label}</span>
        {hasEffort && (
          <span className="gc-codex-trigger-effort">
            {effectiveEffort === "persistent" && (
              <InfinityIcon
                size={11}
                strokeWidth={2.2}
                className="gc-codex-trigger-infinity"
                aria-hidden="true"
              />
            )}
            <span>{currentEffortText}</span>
          </span>
        )}
        <ChevronDown size={12} className="gc-codex-trigger-chevron" aria-hidden="true" />
      </button>

      {open &&
        createPortal(
          <div
            ref={panelRef}
            id={panelId}
            className={`gc-codex-picker-popover ${view === "models" ? "models" : ""}`}
            data-effort={effectiveEffort}
            data-intensity={intensity}
            style={fxStyle}
            role="dialog"
            aria-label="模型与思考程度"
          >
            {view === "root" && hasEffort && (
              <div className="gc-codex-picker-fx-layer" aria-hidden="true">
                <div className="gc-codex-picker-aurora" aria-hidden="true" />
                <div className="gc-codex-picker-particles" aria-hidden="true">
                  {STAR_PARTICLES.map((star) => (
                    <span
                      key={star.id}
                      className={`gc-codex-star gc-codex-star--${star.tone}`}
                      style={
                        {
                          ["--x" as string]: star.x,
                          ["--y" as string]: star.y,
                          ["--size" as string]: star.size,
                          ["--dur" as string]: star.dur,
                          ["--delay" as string]: star.delay,
                          ["--drift-x" as string]: star.driftX,
                          ["--drift-y" as string]: star.driftY,
                        } as CSSProperties
                      }
                    />
                  ))}
                </div>
              </div>
            )}

            {view === "root" ? (
              <div className="gc-codex-picker-root">
                {hasEffort && (
                  <div className="gc-codex-picker-effort-head">
                    <div className="gc-codex-picker-effort-label">{currentEffortText}</div>
                    {currentEffortSub && (
                      <div className="gc-codex-picker-effort-sub" title={currentEffortSub}>
                        {currentEffortSub}
                      </div>
                    )}
                  </div>
                )}

                <button
                  type="button"
                  className="gc-codex-picker-model-row"
                  onClick={() => setView("models")}
                >
                  <VendorIcon vendor={active.vendor} size={13} />
                  <span className="gc-codex-picker-model-row-name">{active.label}</span>
                  <ChevronRight
                    size={13}
                    className="gc-codex-picker-model-row-chevron"
                    aria-hidden="true"
                  />
                </button>

                {hasEffort ? (
                  <>
                    <div className="gc-codex-picker-slider-row">
                      <div className="gc-codex-picker-slider-col">
                        <div className="gc-codex-picker-slider-wrap">
                          <div className="gc-codex-picker-track" aria-hidden="true">
                            <span
                              className="gc-codex-picker-track-fill"
                              style={{ width: sliderPosCalc(sliderRatio) }}
                            />
                            {effortOptions.map((option, index) => {
                              const dotRatio =
                                effortOptions.length <= 1
                                  ? 0.5
                                  : index / (effortOptions.length - 1);
                              const isFilled = index <= currentIndex;
                              return (
                                <i
                                  key={option.value}
                                  className={isFilled ? "filled" : ""}
                                  style={{ left: sliderPosCalc(dotRatio) }}
                                />
                              );
                            })}
                          </div>
                          <span
                            className="gc-codex-picker-thumb"
                            aria-hidden="true"
                            style={{ left: sliderPosCalc(sliderRatio) }}
                          />
                          <input
                            className="gc-codex-picker-range"
                            type="range"
                            min={0}
                            max={Math.max(0, effortOptions.length - 1)}
                            step={1}
                            value={currentIndex}
                            aria-label="推理强度"
                            aria-valuetext={currentEffortText}
                            onChange={(event) => {
                              const nextOption = effortOptions[Number(event.target.value)];
                              chooseEffort(nextOption?.value || effort);
                            }}
                          />
                        </div>
                        {effortOptions.length >= 2 && (
                          <div className="gc-codex-picker-endpoints" aria-hidden="true">
                            <span>{firstOptionLabel}</span>
                            <span>{lastOptionLabel}</span>
                          </div>
                        )}
                      </div>

                      <button
                        type="button"
                        className={`gc-codex-picker-infinity ${isMaxEffort ? "active" : ""}`}
                        aria-label="最高思考档位"
                        aria-pressed={isMaxEffort}
                        title={
                          canTogglePersistent
                            ? "再次点击切回上一常规思考档位"
                            : "切换到当前模型支持的最高思考档位"
                        }
                        onClick={handleInfinityClick}
                      >
                        <InfinityIcon size={14} strokeWidth={2.1} aria-hidden="true" />
                      </button>
                    </div>

                    {ultraHint && (
                      <div className="gc-codex-picker-ultra-hint" role="note">
                        <span className="gc-codex-picker-ultra-dot" aria-hidden="true" />
                        <span>{ultraHint}</span>
                      </div>
                    )}
                  </>
                ) : (
                  <p className="gc-codex-picker-no-effort">当前模型不支持调节思考强度</p>
                )}
              </div>
            ) : (
              <div className="gc-codex-picker-models">
                <div className="gc-codex-picker-model-head">
                  <button
                    type="button"
                    aria-label="返回模型与思考程度"
                    onClick={() => {
                      setView("root");
                      setQuery("");
                      setActiveVendorTab("all");
                    }}
                  >
                    <ChevronLeft size={15} aria-hidden="true" />
                  </button>
                  <span className="gc-codex-picker-model-title">模型</span>
                  <button
                    type="button"
                    className="gc-codex-picker-refresh"
                    aria-label="刷新模型目录"
                    title="刷新模型目录"
                    onClick={onRefresh}
                  >
                    <RefreshCw size={13} className={loading ? "spin" : ""} aria-hidden="true" />
                  </button>
                </div>

                <div className="gc-codex-picker-search">
                  <Search size={13} aria-hidden="true" />
                  <input
                    ref={searchInputRef}
                    autoFocus
                    value={query}
                    onChange={(event) => setQuery(event.target.value)}
                    placeholder="搜索 OpenAI / Gemini / Claude / 模型名…"
                  />
                  {query && (
                    <button
                      type="button"
                      className="gc-codex-picker-search-clear"
                      aria-label="清除搜索"
                      onClick={() => {
                        setQuery("");
                        searchInputRef.current?.focus({ preventScroll: true });
                      }}
                    >
                      <X size={12} aria-hidden="true" />
                    </button>
                  )}
                </div>

                {vendorTabs.length >= 2 && (
                  <div
                    className="gc-codex-picker-vendor-tabs"
                    role="tablist"
                    aria-label="按厂家筛选"
                  >
                    <button
                      type="button"
                      role="tab"
                      aria-selected={activeVendorTab === "all"}
                      className={activeVendorTab === "all" ? "active" : ""}
                      onClick={() => setActiveVendorTab("all")}
                    >
                      <span>全部</span>
                      <span className="gc-codex-tab-count">{allEntries.length}</span>
                    </button>
                    {vendorTabs.map((tab) => (
                      <button
                        key={tab.vendor}
                        type="button"
                        role="tab"
                        aria-selected={activeVendorTab === tab.vendor}
                        className={activeVendorTab === tab.vendor ? "active" : ""}
                        onClick={() => setActiveVendorTab(tab.vendor)}
                      >
                        <VendorIcon vendor={tab.vendor} size={12} />
                        <span>{tab.label}</span>
                        <span className="gc-codex-tab-count">{tab.count}</span>
                      </button>
                    ))}
                  </div>
                )}

                <div className="gc-codex-picker-model-list" role="menu" aria-label="模型列表">
                  {vendorSections.map((section) => (
                    <div key={section.vendor} className="gc-codex-picker-section">
                      {showSectionHeaders && (
                        <div className="gc-codex-picker-section-head">
                          <VendorIcon vendor={section.vendor} size={12} />
                          <span>{section.label}</span>
                          <span className="gc-codex-section-count">{section.entries.length}</span>
                        </div>
                      )}
                      {section.entries.map((entry) => {
                        const isActive =
                          entry.provider === provider && entry.modelIds.includes(model);
                        return (
                          <button
                            key={entry.key}
                            type="button"
                            role="menuitemradio"
                            aria-label={entry.label}
                            aria-checked={isActive}
                            className={`gc-codex-picker-item ${isActive ? "active" : ""}`}
                            onClick={() => chooseModelEntry(entry)}
                          >
                            <span className="gc-codex-model-icon-wrap">
                              <VendorIcon vendor={entry.vendor} size={15} />
                              <span
                                className="gc-codex-model-dot"
                                data-ready={entry.ready ? "true" : "false"}
                                aria-hidden="true"
                              />
                            </span>
                            <span className="gc-codex-model-main">
                              <span className="gc-codex-model-title-row">
                                <strong>{entry.label}</strong>
                                {entry.tierCount > 0 && (
                                  <span className="gc-codex-tier-pill">
                                    {entry.tierCount} 档思考
                                  </span>
                                )}
                              </span>
                              <small>{entry.cleanGroupName}</small>
                            </span>
                            {isActive && (
                              <Check
                                size={14}
                                className="gc-codex-model-check"
                                aria-hidden="true"
                              />
                            )}
                          </button>
                        );
                      })}
                    </div>
                  ))}
                  {!visibleCount && <p className="gc-codex-picker-empty">没有匹配的模型</p>}
                </div>

                <div className="gc-codex-picker-footer">
                  {onSwitchToGeminiWeb && (
                    <button
                      type="button"
                      onClick={() => {
                        close();
                        onSwitchToGeminiWeb();
                      }}
                    >
                      <Globe size={13} aria-hidden="true" />
                      <span>Gemini 网页伴侣模式</span>
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => {
                      close();
                      onManageProviders();
                    }}
                  >
                    <SlidersHorizontal size={13} aria-hidden="true" />
                    <span>管理模型通道</span>
                  </button>
                </div>
              </div>
            )}
          </div>,
          document.body
        )}
    </>
  );
}
