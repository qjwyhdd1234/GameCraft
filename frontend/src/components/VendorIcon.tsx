import React, { useId } from "react";
import { Cpu } from "lucide-react";
import type { EffortLevel, ModelCatalogGroup, ModelCatalogItem } from "../types";

export type VendorId =
  | "openai"
  | "google"
  | "anthropic"
  | "deepseek"
  | "qwen"
  | "xai"
  | "meta"
  | "mistral"
  | "zhipu"
  | "moonshot"
  | "minimax"
  | "other";

export const VENDOR_ORDER: VendorId[] = [
  "openai",
  "google",
  "anthropic",
  "deepseek",
  "qwen",
  "xai",
  "meta",
  "mistral",
  "zhipu",
  "moonshot",
  "minimax",
  "other",
];

export const VENDOR_META: Record<VendorId, { label: string; shortLabel: string; accent: string }> = {
  openai: { label: "OpenAI", shortLabel: "OpenAI", accent: "#10a37f" },
  google: { label: "Google", shortLabel: "Google", accent: "#4285f4" },
  anthropic: { label: "Anthropic", shortLabel: "Claude", accent: "#d97757" },
  deepseek: { label: "DeepSeek", shortLabel: "DeepSeek", accent: "#4d6bfe" },
  qwen: { label: "通义千问", shortLabel: "Qwen", accent: "#615ced" },
  xai: { label: "xAI", shortLabel: "xAI", accent: "currentColor" },
  meta: { label: "Meta", shortLabel: "Meta", accent: "#0668e1" },
  mistral: { label: "Mistral", shortLabel: "Mistral", accent: "#fa500f" },
  zhipu: { label: "智谱 GLM", shortLabel: "GLM", accent: "#3366ff" },
  moonshot: { label: "Kimi", shortLabel: "Kimi", accent: "#6366f1" },
  minimax: { label: "MiniMax", shortLabel: "MiniMax", accent: "#f24822" },
  other: { label: "其他模型", shortLabel: "其他", accent: "var(--accent)" },
};

const KNOWN_VENDOR_SET = new Set<string>(VENDOR_ORDER);

export const EFFORT_ORDER: EffortLevel[] = [
  "none",
  "minimal",
  "low",
  "medium",
  "high",
  "xhigh",
  "max",
  "ultra",
  "persistent",
];

export const EFFORT_META: Record<EffortLevel, { label: string; shortLabel: string; sub: string }> = {
  none: { label: "None · 关", shortLabel: "None", sub: "关闭思考链，最快直答" },
  minimal: { label: "Min · 极简", shortLabel: "Min", sub: "极简推理，轻量即时回复" },
  low: { label: "Low · 极速", shortLabel: "Low", sub: "极速响应，适合轻量微调" },
  medium: { label: "Med · 均衡", shortLabel: "Med", sub: "速度与推理深度均衡" },
  high: { label: "High · 深度", shortLabel: "High", sub: "深度思考，适合复杂地图与脚本" },
  xhigh: { label: "XHigh · 极限", shortLabel: "XHigh", sub: "极限推理强度" },
  max: { label: "Max · 最大", shortLabel: "Max", sub: "最大思考预算，处理复杂难题" },
  ultra: { label: "Ultra · 超级", shortLabel: "Ultra", sub: "超高强度深度推理" },
  persistent: { label: "Persist · 持久", shortLabel: "Persist", sub: "持久深度思考，适合长链路任务" },
};

export interface ResolvedEffortOption {
  value: EffortLevel;
  label: string;
  sub: string;
}

export interface ResolvedEffortSpec {
  supportsEffort: boolean;
  options: ResolvedEffortOption[];
  defaultEffort?: EffortLevel;
  fixedEffort?: EffortLevel;
  effortModelMap?: Record<string, string>;
}

const EFFORT_SUFFIX_RE = /-(none|minimal|low|medium|high|xhigh|max|ultra|persistent)$/i;
const EFFORT_LABEL_SUFFIX_RE = /\s*[（(](none|minimal|min|low|medium|med|high|xhigh|max|ultra|persistent|关|极简|极速|均衡|中|低|高|极限|最大|超级|持久)[)）]\s*$/i;

function normalizeVendorHint(hint?: string): VendorId | null {
  if (!hint) return null;
  const h = hint.trim().toLowerCase();
  if (!h) return null;
  if (KNOWN_VENDOR_SET.has(h)) return h as VendorId;
  if (h.includes("openai") || h.includes("chatgpt") || h.includes("codex")) return "openai";
  if (h.includes("google") || h.includes("gemini")) return "google";
  if (h.includes("anthropic") || h.includes("claude")) return "anthropic";
  if (h.includes("deepseek")) return "deepseek";
  if (h.includes("qwen") || h.includes("tongyi") || h.includes("dashscope") || h.includes("alibaba") || h.includes("千问")) return "qwen";
  if (h === "xai" || h === "x-ai" || h.includes("grok")) return "xai";
  if (h.includes("meta") || h.includes("llama")) return "meta";
  if (h.includes("mistral")) return "mistral";
  if (h.includes("zhipu") || h.includes("glm") || h.includes("bigmodel") || h.includes("智谱")) return "zhipu";
  if (h.includes("moonshot") || h.includes("kimi")) return "moonshot";
  if (h.includes("minimax") || h.includes("abab")) return "minimax";
  return null;
}

export function inferModelVendor(modelId: string, provider?: string, vendorHint?: string): VendorId {
  const hinted = normalizeVendorHint(vendorHint);
  if (hinted && hinted !== "other") return hinted;

  const m = (modelId || "").trim().toLowerCase();
  if (m) {
    // Check explicit model family prefixes/tokens first (multi-vendor gateways like cli_agy / openrouter / ccswitch)
    if (/(?:^|[/:_.-])(claude|sonnet|opus|haiku)(?:$|[/:_.-]|\d)|anthropic/.test(m)) return "anthropic";
    if (/(?:^|[/:_.-])(gemini|gemma|imagen|veo|palm)(?:$|[/:_.-]|\d)|google/.test(m)) return "google";
    if (/(?:^|[/:_.-])(gpt|chatgpt|codex|davinci)(?:$|[/:_.-]|\d)|(?:^|\/)o[134](?:$|[-._])|openai/.test(m)) return "openai";
    if (m.includes("deepseek")) return "deepseek";
    if (m.includes("qwen") || m.includes("qwq") || m.includes("qvq") || m.includes("tongyi") || m.includes("dashscope")) return "qwen";
    if (m.includes("grok") || /(?:^|\/)x-?ai(?:\/|$)/.test(m)) return "xai";
    if (m.includes("llama") || /(?:^|\/)meta(?:-llama)?\//.test(m)) return "meta";
    if (m.includes("mistral") || m.includes("mixtral") || m.includes("codestral") || m.includes("pixtral") || m.includes("magistral")) return "mistral";
    if (m.includes("glm") || m.includes("zhipu") || m.includes("bigmodel") || m.includes("cogview")) return "zhipu";
    if (m.includes("kimi") || m.includes("moonshot")) return "moonshot";
    if (m.includes("minimax") || m.includes("abab") || m.includes("hailuo")) return "minimax";
  }

  const p = (provider || "").trim().toLowerCase();
  if (p === "cli_codex" || p === "openai_compat") return "openai";
  if (p === "cli_agy" || p === "gemini_api" || p === "cli_gemini") return "google";
  if (p === "cli_claude") return "anthropic";

  return "other";
}

export function extractEffortSuffix(modelId: string): EffortLevel | undefined {
  const m = (modelId || "").trim().match(EFFORT_SUFFIX_RE);
  if (!m) return undefined;
  const eff = m[1].toLowerCase() as EffortLevel;
  return EFFORT_ORDER.includes(eff) ? eff : undefined;
}

export function stripEffortSuffixFromId(modelId: string): string {
  return (modelId || "").trim().replace(EFFORT_SUFFIX_RE, "");
}

export function stripEffortSuffixFromLabel(label: string): string {
  return (label || "").trim().replace(EFFORT_LABEL_SUFFIX_RE, "").trim() || label;
}

export function inferModelFamilyKey(item: ModelCatalogItem, provider?: string): {
  familyId: string;
  familyLabel: string;
  effort?: EffortLevel;
} | null {
  const explicitEffort = item.fixedEffort || extractEffortSuffix(item.id);
  if (item.effortFamilyId) {
    return {
      familyId: item.effortFamilyId,
      familyLabel: item.familyLabel || stripEffortSuffixFromLabel(item.label),
      effort: explicitEffort,
    };
  }
  const suffix = extractEffortSuffix(item.id);
  if (!suffix) return null;
  // Fold suffix variants for Antigravity CLI or any model carrying an explicit "(High)" / "(Low)" style label
  if (provider === "cli_agy" || EFFORT_LABEL_SUFFIX_RE.test(item.label)) {
    return {
      familyId: stripEffortSuffixFromId(item.id),
      familyLabel: stripEffortSuffixFromLabel(item.label),
      effort: suffix,
    };
  }
  return null;
}

function isKnownNonReasoningModel(modelId: string): boolean {
  const id = (modelId || "").trim().toLowerCase();
  if (!id) return false;
  return /(?:^|\/)(gpt-4o|gpt-4\.1|gpt-4-turbo|gpt-4-\d|gpt-3\.5|chatgpt-4o)(?:$|-)/.test(id);
}

function sortEffortLevels(levels: EffortLevel[]): EffortLevel[] {
  const unique = Array.from(new Set(levels));
  return unique.sort((a, b) => EFFORT_ORDER.indexOf(a) - EFFORT_ORDER.indexOf(b));
}

export function pickDefaultEffort(levels: EffortLevel[], preferred?: EffortLevel): EffortLevel | undefined {
  if (levels.length === 0) return undefined;
  if (preferred && levels.includes(preferred)) return preferred;
  for (const candidate of ["high", "medium", "low", "xhigh", "max", "minimal", "ultra", "persistent", "none"] as EffortLevel[]) {
    if (levels.includes(candidate)) return candidate;
  }
  return levels[0];
}

export function getAllEffortOptions(): ResolvedEffortOption[] {
  return EFFORT_ORDER.map((value) => ({
    value,
    label: EFFORT_META[value].label,
    sub: EFFORT_META[value].sub,
  }));
}

export function resolveModelEffortSpec(
  groups: ModelCatalogGroup[],
  provider: string,
  model: string
): ResolvedEffortSpec {
  const group = groups.find((g) => g.provider === provider);
  const item = model ? group?.models.find((m) => m.id === model) : group?.models[0];

  // 1. Trust explicit backend metadata first
  if (item) {
    if (item.supportsEffort === false) {
      return { supportsEffort: false, options: [] };
    }
    if (Array.isArray(item.effortLevels) && item.effortLevels.length > 0) {
      const options: ResolvedEffortOption[] = item.effortLevels.map((opt) => {
        const meta = EFFORT_META[opt.value];
        return {
          value: opt.value,
          label: opt.label || meta?.label || opt.value,
          sub: opt.description || meta?.sub || "",
        };
      });
      const values = options.map((o) => o.value);
      return {
        supportsEffort: true,
        options,
        defaultEffort: pickDefaultEffort(values, item.defaultEffort || item.fixedEffort),
        fixedEffort: item.fixedEffort,
        effortModelMap: item.effortModelMap,
      };
    }
  }

  // 2. Graceful fallback when backend / test mocks omit per-model effortLevels
  if (!group || !group.supportsEffort) {
    return { supportsEffort: false, options: [] };
  }

  const effectiveId = model || item?.id || "";
  if (isKnownNonReasoningModel(effectiveId)) {
    return { supportsEffort: false, options: [] };
  }

  // 3. Infer sibling effort family map for Antigravity CLI / suffix variants
  if (item) {
    const fam = inferModelFamilyKey(item, group.provider);
    if (fam) {
      const siblings = group.models
        .map((m) => ({ m, f: inferModelFamilyKey(m, group.provider) }))
        .filter((x) => x.f && x.f.familyId === fam.familyId && x.f.effort);
      if (siblings.length >= 2) {
        const map: Record<string, string> = {};
        const rawLevels: EffortLevel[] = [];
        for (const s of siblings) {
          const eff = s.f!.effort!;
          map[eff] = s.m.id;
          rawLevels.push(eff);
        }
        const sorted = sortEffortLevels(rawLevels);
        const options = sorted.map((val) => ({
          value: val,
          label: EFFORT_META[val].label,
          sub: EFFORT_META[val].sub,
        }));
        return {
          supportsEffort: true,
          options,
          defaultEffort: pickDefaultEffort(sorted, item.defaultEffort || fam.effort),
          fixedEffort: item.fixedEffort || fam.effort,
          effortModelMap: item.effortModelMap || map,
        };
      }
      if (fam.effort) {
        return {
          supportsEffort: true,
          options: [
            {
              value: fam.effort,
              label: EFFORT_META[fam.effort].label,
              sub: EFFORT_META[fam.effort].sub,
            },
          ],
          defaultEffort: fam.effort,
          fixedEffort: item.fixedEffort || fam.effort,
          effortModelMap: item.effortModelMap,
        };
      }
    }
  }

  // 4. Default legacy fallback: low / medium / high / xhigh
  const fallbackLevels: EffortLevel[] = ["low", "medium", "high", "xhigh"];
  return {
    supportsEffort: true,
    options: fallbackLevels.map((val) => ({
      value: val,
      label: EFFORT_META[val].label,
      sub: EFFORT_META[val].sub,
    })),
    defaultEffort: item?.defaultEffort || "high",
    fixedEffort: item?.fixedEffort,
    effortModelMap: item?.effortModelMap,
  };
}

interface VendorIconProps {
  vendor: VendorId;
  size?: number;
  className?: string;
  style?: React.CSSProperties;
}

export const VendorIcon: React.FC<VendorIconProps> = ({ vendor, size = 13, className, style }) => {
  const rawId = useId().replace(/:/g, "");
  const mergedStyle: React.CSSProperties = { flexShrink: 0, display: "block", ...style };

  switch (vendor) {
    case "openai":
      // OpenAI iconic 6-petal interwoven knot
      return (
        <svg
          data-vendor="openai"
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={className}
          style={mergedStyle}
          aria-hidden="true"
        >
          <path
            fill="#10a37f"
            d="M22.282 9.821a5.985 5.985 0 0 0-.516-4.91 6.046 6.046 0 0 0-6.51-2.9A6.065 6.065 0 0 0 4.981 4.18a5.985 5.985 0 0 0-3.998 2.9 6.046 6.046 0 0 0 .743 7.097 5.98 5.98 0 0 0 .51 4.911 6.051 6.051 0 0 0 6.515 2.9A5.985 5.985 0 0 0 13.26 24a6.056 6.056 0 0 0 5.772-4.206 5.99 5.99 0 0 0 3.997-2.9 6.056 6.056 0 0 0-.747-7.073zM13.26 22.43a4.476 4.476 0 0 1-2.876-1.04l.141-.081 4.779-2.758a.795.795 0 0 0 .392-.681v-6.737l2.02 1.168a.071.071 0 0 1 .038.052v5.583a4.504 4.504 0 0 1-4.494 4.494zM3.6 18.304a4.47 4.47 0 0 1-.535-3.014l.142.085 4.783 2.759a.771.771 0 0 0 .78 0l5.843-3.369v2.332a.08.08 0 0 1-.033.062L9.74 19.95a4.5 4.5 0 0 1-6.14-1.646zM2.34 7.896a4.485 4.485 0 0 1 2.366-1.973V11.6a.766.766 0 0 0 .388.676l5.815 3.355-2.02 1.168a.076.076 0 0 1-.071 0l-4.83-2.786A4.504 4.504 0 0 1 2.34 7.872zm16.597 3.855-5.833-3.387L15.119 7.2a.076.076 0 0 1 .071 0l4.83 2.791a4.494 4.494 0 0 1-.676 8.105v-5.678a.79.79 0 0 0-.407-.667zm2.01-3.023-.141-.085-4.774-2.782a.776.776 0 0 0-.785 0L9.409 9.23V6.897a.066.066 0 0 1 .028-.061l4.83-2.787a4.5 4.5 0 0 1 6.68 4.66zm-12.64 4.135-2.02-1.164a.08.08 0 0 1-.038-.057V6.075a4.5 4.5 0 0 1 7.375-3.453l-.142.08L8.704 5.46a.795.795 0 0 0-.393.681zm1.097-2.365 2.602-1.5 2.607 1.5v2.999l-2.597 1.5-2.607-1.5z"
          />
        </svg>
      );

    case "google": {
      const gradId = `gemini-grad-${rawId}`;
      return (
        <svg
          data-vendor="google"
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={className}
          style={mergedStyle}
          aria-hidden="true"
        >
          <defs>
            <linearGradient id={gradId} x1="2" y1="22" x2="22" y2="2" gradientUnits="userSpaceOnUse">
              <stop offset="0%" stopColor="#4285f4" />
              <stop offset="52%" stopColor="#9b72cb" />
              <stop offset="100%" stopColor="#d96570" />
            </linearGradient>
          </defs>
          <path
            fill={`url(#${gradId})`}
            d="M12 1.25c.6 5.66 4.09 9.15 9.75 9.75-5.66.6-9.15 4.09-9.75 9.75-.6-5.66-4.09-9.15-9.75-9.75 5.66-.6 9.15-4.09 9.75-9.75Z"
          />
          <circle cx="19" cy="5" r="1.45" fill="#9b72cb" opacity="0.85" />
        </svg>
      );
    }

    case "anthropic":
      // Anthropic / Claude warm terracotta radial starburst
      return (
        <svg
          data-vendor="anthropic"
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={className}
          style={mergedStyle}
          aria-hidden="true"
        >
          <g stroke="#d97757" strokeWidth="2.1" strokeLinecap="round">
            <line x1="12" y1="2.4" x2="12" y2="21.6" />
            <line x1="2.4" y1="12" x2="21.6" y2="12" />
            <line x1="5.2" y1="5.2" x2="18.8" y2="18.8" />
            <line x1="18.8" y1="5.2" x2="5.2" y2="18.8" />
          </g>
          <circle cx="12" cy="12" r="2.6" fill="#d97757" />
        </svg>
      );

    case "deepseek":
      // DeepSeek stylized blue whale mark
      return (
        <svg
          data-vendor="deepseek"
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={className}
          style={mergedStyle}
          aria-hidden="true"
        >
          <path
            fill="#4d6bfe"
            d="M21.2 8.9c-1.2.4-2.1 1.1-2.8 1.9-1.1-2.5-3.6-4.2-6.6-4.2-2.7 0-5.1 1.4-6.4 3.5-.8-.8-1.8-1.4-2.9-1.6-.4-.1-.7.3-.5.7.6 1.2.7 2.5.4 3.7-.3 1.2-.8 2.2-1 2.7-.2.5.2 1 .7.9 1.1-.3 2.1-.9 2.9-1.7 1.3 2.3 3.8 3.9 6.8 3.9 4.2 0 7.7-3.2 8-7.4.8-.6 1.5-1.3 2-2.1.2-.3-.2-.5-.6-.3Z"
          />
          <circle cx="15.3" cy="11.4" r="1.1" fill="#ffffff" />
          <path
            d="M9.8 5.2c.3-1 .9-1.8 1.8-2.2M13 5c.1-.9.6-1.6 1.3-2"
            stroke="#4d6bfe"
            strokeWidth="1.6"
            strokeLinecap="round"
          />
        </svg>
      );

    case "qwen": {
      const qGradId = `qwen-grad-${rawId}`;
      return (
        <svg
          data-vendor="qwen"
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={className}
          style={mergedStyle}
          aria-hidden="true"
        >
          <defs>
            <linearGradient id={qGradId} x1="3" y1="3" x2="21" y2="21" gradientUnits="userSpaceOnUse">
              <stop offset="0%" stopColor="#6366f1" />
              <stop offset="100%" stopColor="#a855f7" />
            </linearGradient>
          </defs>
          <path
            d="M12 2.4 20.3 7.2v9.6L12 21.6 3.7 16.8V7.2L12 2.4Z"
            stroke={`url(#${qGradId})`}
            strokeWidth="2"
            strokeLinejoin="round"
          />
          <path
            d="M12 6.8 16.5 9.4v5.2L12 17.2l-4.5-2.6V9.4L12 6.8Z"
            fill={`url(#${qGradId})`}
          />
          <path d="M12 12l4.5 4.5" stroke="#fff" strokeWidth="1.6" strokeLinecap="round" opacity="0.9" />
        </svg>
      );
    }

    case "xai":
      // xAI crisp slash-star mark
      return (
        <svg
          data-vendor="xai"
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={className}
          style={mergedStyle}
          aria-hidden="true"
        >
          <path
            fill="currentColor"
            d="M4.2 19.6 10.7 10.2 6.8 4.4h3.5l2.6 4.1 5.9-5.2L20 4.6l-6.1 5.4 5.9 9.6h-3.6l-4.2-6.8-4.7 6.8H4.2Z"
          />
        </svg>
      );

    case "meta":
      // Meta infinity loop
      return (
        <svg
          data-vendor="meta"
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={className}
          style={mergedStyle}
          aria-hidden="true"
        >
          <path
            d="M7.2 16.8c-2.6 0-4.2-2.1-4.2-4.8s1.6-4.8 4.2-4.8c2.2 0 3.7 1.9 4.8 4 1.1-2.1 2.6-4 4.8-4 2.6 0 4.2 2.1 4.2 4.8s-1.6 4.8-4.2 4.8c-2.1 0-3.5-1.7-4.8-3.8-1.3 2.1-2.7 3.8-4.8 3.8Z"
            stroke="#0668e1"
            strokeWidth="2.35"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      );

    case "mistral":
      // Mistral iconic stepped pixel M-flame
      return (
        <svg
          data-vendor="mistral"
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={className}
          style={mergedStyle}
          aria-hidden="true"
        >
          <rect x="3" y="4" width="3.6" height="3.2" fill="#ffd800" />
          <rect x="17.4" y="4" width="3.6" height="3.2" fill="#ffd800" />
          <rect x="3" y="7.2" width="7.2" height="3.2" fill="#ffaf00" />
          <rect x="13.8" y="7.2" width="7.2" height="3.2" fill="#ffaf00" />
          <rect x="3" y="10.4" width="18" height="3.2" fill="#ff8205" />
          <rect x="3" y="13.6" width="3.6" height="3.2" fill="#fa500f" />
          <rect x="10.2" y="13.6" width="3.6" height="3.2" fill="#fa500f" />
          <rect x="17.4" y="13.6" width="3.6" height="3.2" fill="#fa500f" />
          <rect x="3" y="16.8" width="5.4" height="3.2" fill="#e10500" />
          <rect x="15.6" y="16.8" width="5.4" height="3.2" fill="#e10500" />
        </svg>
      );

    case "zhipu":
      // Zhipu GLM geometric blue mark
      return (
        <svg
          data-vendor="zhipu"
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={className}
          style={mergedStyle}
          aria-hidden="true"
        >
          <rect x="3" y="3" width="18" height="18" rx="5" fill="#3366ff" opacity="0.16" />
          <path
            d="M6.8 8h10.4L8.6 16h8.6"
            stroke="#3366ff"
            strokeWidth="2.5"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <circle cx="17.2" cy="8" r="1.4" fill="#38bdf8" />
        </svg>
      );

    case "moonshot":
      // Kimi / Moonshot crescent moon
      return (
        <svg
          data-vendor="moonshot"
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={className}
          style={mergedStyle}
          aria-hidden="true"
        >
          <path
            fill="#6366f1"
            d="M15.8 18.4A7.6 7.6 0 0 1 8.2 6.1a8.2 8.2 0 1 0 11.4 9.5 7.5 7.5 0 0 1-3.8 2.8Z"
          />
          <circle cx="17.6" cy="6.6" r="1.8" fill="#a5b4fc" />
        </svg>
      );

    case "minimax":
      // MiniMax soundwave bars
      return (
        <svg
          data-vendor="minimax"
          width={size}
          height={size}
          viewBox="0 0 24 24"
          fill="none"
          className={className}
          style={mergedStyle}
          aria-hidden="true"
        >
          <rect x="3" y="9.5" width="2.8" height="5" rx="1.4" fill="#f24822" opacity="0.75" />
          <rect x="7.4" y="6" width="2.8" height="12" rx="1.4" fill="#f97316" />
          <rect x="11.8" y="3.8" width="2.8" height="16.4" rx="1.4" fill="#f24822" />
          <rect x="16.2" y="7.2" width="2.8" height="9.6" rx="1.4" fill="#fb7185" />
        </svg>
      );

    default:
      return (
        <Cpu
          data-vendor="other"
          size={size}
          color="var(--accent)"
          className={className}
          style={mergedStyle}
          aria-hidden="true"
        />
      );
  }
};
