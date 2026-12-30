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

interface BurstParticle {
  id: number;
  dx: string;
  dy: string;
  size: string;
  delay: string;
  color: string;
}

interface TrackParticle {
  depth: 0 | 1 | 2 | 3;
  xNorm: number; // 0..1 across filled span
  x: number; // pixel x inside canvas
  yNorm: number; // 0.14..0.86
  radius: number;
  baseAlpha: number;
  speed: number; // px/sec leftward
  bobAmp: number;
  bobFreq: number;
  phase: number;
  twinkleFreq: number;
  twinklePhase: number;
  tint: "white" | "blue" | "lavender" | "orchid";
}

const SLIDER_THUMB_PX = 32;
const SLIDER_THUMB_HALF = SLIDER_THUMB_PX / 2;
const SLIDER_FILL_UNDERLAP_PX = 14;
const NOTICE_DURATION_MS = 1900;
const EDGE_DELAY_MS = 200;
const BURST_DURATION_MS = 850;
const PARTICLE_POOL_SIZE = 52;

type RGB = [number, number, number];

// Continuous optical aurora stops: icy sky -> cobalt blue -> indigo -> violet -> orchid neon
const EFFORT_COLOR_STOPS: Array<{ t: number; rgb: RGB }> = [
  { t: 0.0, rgb: [56, 189, 248] },
  { t: 0.28, rgb: [39, 148, 255] },
  { t: 0.56, rgb: [99, 102, 241] },
  { t: 0.8, rgb: [155, 82, 245] },
  { t: 1.0, rgb: [217, 70, 239] },
];

function sampleEffortRgb(tRaw: number): RGB {
  const t = Math.max(0, Math.min(1, Number.isFinite(tRaw) ? tRaw : 0));
  for (let i = 0; i < EFFORT_COLOR_STOPS.length - 1; i++) {
    const a = EFFORT_COLOR_STOPS[i];
    const b = EFFORT_COLOR_STOPS[i + 1];
    if (t <= b.t) {
      const local = (t - a.t) / Math.max(1e-5, b.t - a.t);
      const ease = local * local * (3 - 2 * local); // smoothstep for velvety hue blend
      return [
        a.rgb[0] + (b.rgb[0] - a.rgb[0]) * ease,
        a.rgb[1] + (b.rgb[1] - a.rgb[1]) * ease,
        a.rgb[2] + (b.rgb[2] - a.rgb[2]) * ease,
      ];
    }
  }
  return [...EFFORT_COLOR_STOPS[EFFORT_COLOR_STOPS.length - 1].rgb];
}

function rgbCss(rgb: RGB, alpha?: number): string {
  const r = Math.round(rgb[0]);
  const g = Math.round(rgb[1]);
  const b = Math.round(rgb[2]);
  if (alpha == null) return `rgb(${r}, ${g}, ${b})`;
  return `rgba(${r}, ${g}, ${b}, ${Math.max(0, Math.min(1, alpha)).toFixed(3)})`;
}

function buildContinuousFillGradient(ratio: number): string {
  const t = Math.max(0, Math.min(1, ratio));
  const c0 = sampleEffortRgb(t * 0.25);
  const c1 = sampleEffortRgb(t * 0.68);
  const c2 = sampleEffortRgb(t);
  return `linear-gradient(90deg, ${rgbCss(c0)} 0%, ${rgbCss(c1)} 56%, ${rgbCss(c2)} 100%)`;
}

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

// 16 glowing orchid/magenta circular particles radiating 360° from the white thumb center
const ULTRA_BURST_PARTICLES: BurstParticle[] = [
  { id: 1, dx: "-14px", dy: "-48px", size: "5px", delay: "0ms", color: "#d946ef" },
  { id: 2, dx: "6px", dy: "-52px", size: "3.5px", delay: "18ms", color: "#e879f9" },
  { id: 3, dx: "24px", dy: "-38px", size: "4.5px", delay: "10ms", color: "#c084fc" },
  { id: 4, dx: "38px", dy: "-22px", size: "6px", delay: "28ms", color: "#e879f9" },
  { id: 5, dx: "46px", dy: "-4px", size: "3.5px", delay: "6ms", color: "#c084fc" },
  { id: 6, dx: "42px", dy: "16px", size: "5px", delay: "22ms", color: "#d946ef" },
  { id: 7, dx: "28px", dy: "34px", size: "4px", delay: "14ms", color: "#e879f9" },
  { id: 8, dx: "10px", dy: "48px", size: "3px", delay: "36ms", color: "#c084fc" },
  { id: 9, dx: "-12px", dy: "44px", size: "4.5px", delay: "12ms", color: "#d946ef" },
  { id: 10, dx: "-28px", dy: "32px", size: "5.5px", delay: "24ms", color: "#c084fc" },
  { id: 11, dx: "-44px", dy: "14px", size: "3.5px", delay: "8ms", color: "#e879f9" },
  { id: 12, dx: "-52px", dy: "-8px", size: "4px", delay: "30ms", color: "#c084fc" },
  { id: 13, dx: "-40px", dy: "-26px", size: "5px", delay: "16ms", color: "#d946ef" },
  { id: 14, dx: "-26px", dy: "-38px", size: "3px", delay: "40ms", color: "#e879f9" },
  { id: 15, dx: "18px", dy: "-24px", size: "3.5px", delay: "4ms", color: "#f0abfc" },
  { id: 16, dx: "20px", dy: "22px", size: "3px", delay: "26ms", color: "#f0abfc" },
];

function isUltraEffort(effort: EffortLevel, hasEffort: boolean): boolean {
  return hasEffort && (effort === "ultra" || effort === "persistent");
}

function resolveIntensity(effort: EffortLevel, hasEffort: boolean): IntensityLevel {
  if (!hasEffort) return "none";
  if (effort === "none" || effort === "minimal" || effort === "low") return "calm";
  if (effort === "medium" || effort === "high") return "warm";
  if (effort === "xhigh" || effort === "max") return "intense";
  if (effort === "ultra" || effort === "persistent") return "ultra";
  return "warm";
}

function effortLabel(option: ResolvedEffortOption | undefined, value: EffortLevel) {
  return EFFORT_LABELS[value] || option?.label || value;
}

function sliderCenterCalc(ratio: number) {
  const clamped = Math.max(0, Math.min(1, ratio));
  return `calc(${SLIDER_THUMB_HALF}px + (100% - ${SLIDER_THUMB_PX}px) * ${clamped})`;
}

function sliderFillWidthCalc(ratio: number) {
  const clamped = Math.max(0, Math.min(1, ratio));
  return `calc(${SLIDER_THUMB_HALF}px + (100% - ${SLIDER_THUMB_PX}px) * ${clamped} + ${SLIDER_FILL_UNDERLAP_PX}px)`;
}

function createTrackParticles(): TrackParticle[] {
  // Deterministic PRNG so layout looks balanced & artistic on every mount
  let seed = 0x51a7c3;
  const rand = () => {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    return seed / 0x100000000;
  };

  const particles: TrackParticle[] = [];
  for (let i = 0; i < PARTICLE_POOL_SIZE; i++) {
    // 4 depth layers: 0 = farthest (smaller, dimmer, faster) -> 3 = closest (larger, brighter, slower)
    const depth = (i % 4) as 0 | 1 | 2 | 3;
    const radius =
      depth === 0
        ? 0.8 + rand() * 0.35
        : depth === 1
        ? 1.15 + rand() * 0.4
        : depth === 2
        ? 1.6 + rand() * 0.5
        : 2.2 + rand() * 0.75;
    const baseAlpha =
      depth === 0
        ? 0.3 + rand() * 0.16
        : depth === 1
        ? 0.44 + rand() * 0.18
        : depth === 2
        ? 0.6 + rand() * 0.2
        : 0.8 + rand() * 0.18;
    const speed =
      depth === 0
        ? 30 + rand() * 11
        : depth === 1
        ? 23 + rand() * 8
        : depth === 2
        ? 17 + rand() * 6
        : 11 + rand() * 5;
    const tintRoll = rand();
    const tint: TrackParticle["tint"] =
      tintRoll < 0.52 ? "white" : tintRoll < 0.72 ? "blue" : tintRoll < 0.88 ? "lavender" : "orchid";

    const xNorm = (i + rand() * 0.82) / PARTICLE_POOL_SIZE;
    particles.push({
      depth,
      xNorm,
      x: -1, // initialized against live fill width on first draw
      yNorm: 0.18 + rand() * 0.64,
      radius,
      baseAlpha,
      speed,
      bobAmp: 1.0 + rand() * 1.9,
      bobFreq: 0.9 + rand() * 1.1,
      phase: rand() * Math.PI * 2,
      twinkleFreq: 1.6 + rand() * 2.2,
      twinklePhase: rand() * Math.PI * 2,
      tint,
    });
  }
  return particles;
}

function particleColorStopsContinuous(
  tint: TrackParticle["tint"],
  energy: number,
  xFrac: number,
  alpha: number
): [string, string, string] {
  const aCore = Math.min(1, alpha);
  const aMid = Math.min(1, alpha * (0.56 + energy * 0.28));
  const sampleT = Math.max(0, Math.min(1, energy * (0.35 + 0.65 * xFrac) + (tint === "orchid" ? 0.14 : tint === "lavender" ? 0.08 : tint === "blue" ? -0.1 : 0)));
  const hue = sampleEffortRgb(sampleT);
  const core: RGB = [
    Math.min(255, hue[0] * 0.2 + 255 * 0.8),
    Math.min(255, hue[1] * 0.2 + 255 * 0.8),
    Math.min(255, hue[2] * 0.2 + 255 * 0.8),
  ];
  const mid: RGB = [
    Math.min(255, hue[0] * 0.72 + 255 * 0.28),
    Math.min(255, hue[1] * 0.72 + 255 * 0.28),
    Math.min(255, hue[2] * 0.72 + 255 * 0.28),
  ];
  return [rgbCss(core, aCore), rgbCss(mid, aMid), rgbCss(hue, 0)];
}

function CapsuleParticleCanvas({
  intensity,
  ratio,
  hideFill,
  dragging,
}: {
  intensity: IntensityLevel;
  ratio: number;
  hideFill: boolean;
  dragging: boolean;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const intensityRef = useRef(intensity);
  const ratioRef = useRef(ratio);
  const hideFillRef = useRef(hideFill);
  const draggingRef = useRef(dragging);
  const particlesRef = useRef<TrackParticle[] | null>(null);

  intensityRef.current = intensity;
  ratioRef.current = ratio;
  hideFillRef.current = hideFill;
  draggingRef.current = dragging;

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    const prefersReducedMotion =
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (prefersReducedMotion) return;

    let ctx: CanvasRenderingContext2D | null = null;
    try {
      ctx = canvas.getContext("2d");
    } catch {
      ctx = null;
    }
    if (!ctx) return;

    if (!particlesRef.current) {
      particlesRef.current = createTrackParticles();
    }
    const particles = particlesRef.current;

    let width = 0;
    let height = 0;

    const resize = () => {
      const rect = canvas.getBoundingClientRect();
      const nextW = rect.width || canvas.offsetWidth || 0;
      const nextH = rect.height || canvas.offsetHeight || 0;
      if (nextW <= 0 || nextH <= 0) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      width = nextW;
      height = nextH;
      canvas.width = Math.round(nextW * dpr);
      canvas.height = Math.round(nextH * dpr);
      ctx!.setTransform(dpr, 0, 0, dpr, 0, 0);
    };

    resize();

    const observer = typeof ResizeObserver !== "undefined" ? new ResizeObserver(resize) : null;
    observer?.observe(canvas);

    let rafId = 0;
    let lastTs = 0;
    let elapsed = 0;
    let smoothOpacity = hideFillRef.current || intensityRef.current === "none" ? 0 : 1;
    let smoothRatio = Math.max(0, Math.min(1, ratioRef.current));

    const renderFrame = (ts: number) => {
      const dt = lastTs ? Math.min(0.05, (ts - lastTs) / 1000) : 1 / 60;
      lastTs = ts;
      elapsed += dt;

      if (width <= 0 || height <= 0) {
        resize();
      }

      if (width > 0 && height > 0) {
        ctx!.clearRect(0, 0, width, height);

        const targetRatio = Math.max(0, Math.min(1, ratioRef.current));
        const followRate = draggingRef.current ? 28 : 11;
        smoothRatio += (targetRatio - smoothRatio) * Math.min(1, dt * followRate);

        const isOff = hideFillRef.current || intensityRef.current === "none";
        const targetOpacity = isOff ? 0 : 0.62 + smoothRatio * 0.38;
        smoothOpacity += (targetOpacity - smoothOpacity) * Math.min(1, dt * 8);

        const fillRightPx = hideFillRef.current
          ? 0
          : Math.max(
              0,
              Math.min(
                width,
                SLIDER_THUMB_HALF + (width - SLIDER_THUMB_PX) * smoothRatio + SLIDER_FILL_UNDERLAP_PX
              )
            );
        const spawnMaxX = Math.max(
          8,
          Math.min(fillRightPx - 2, SLIDER_THUMB_HALF + (width - SLIDER_THUMB_PX) * smoothRatio - 2)
        );

        // Continuous physical scaling driven smoothly by thinking intensity (0..1)
        const energy = smoothRatio;
        const activeCount = Math.min(PARTICLE_POOL_SIZE, Math.max(10, Math.round(10 + energy * 38)));
        const speedMult = (0.38 + Math.pow(energy, 1.35) * 2.95) * (draggingRef.current ? 1.18 : 1.0);
        const ampMult = 0.42 + energy * 1.55;
        const freqMult = 0.65 + energy * 1.75;
        const streakStrength = Math.max(0, (energy - 0.32) / 0.68);

        if (smoothOpacity > 0.015 && fillRightPx > 4) {
          ctx!.save();
          // Strictly clip inside the filled rounded capsule [0, fillRightPx]
          const r = Math.min(height / 2, fillRightPx / 2);
          ctx!.beginPath();
          ctx!.moveTo(r, 0);
          ctx!.lineTo(Math.max(r, fillRightPx - r), 0);
          ctx!.arcTo(fillRightPx, 0, fillRightPx, r, r);
          ctx!.lineTo(fillRightPx, Math.max(r, height - r));
          ctx!.arcTo(fillRightPx, height, Math.max(r, fillRightPx - r), height, r);
          ctx!.lineTo(r, height);
          ctx!.arcTo(0, height, 0, Math.max(r, height - r), r);
          ctx!.lineTo(0, r);
          ctx!.arcTo(0, 0, r, 0, r);
          ctx!.closePath();
          ctx!.clip();

          // Soft luminous energy pocket right behind the sliding thumb
          const pocketR = Math.max(14, height * (0.65 + energy * 0.55));
          const pocketHue = sampleEffortRgb(Math.min(1, energy + 0.06));
          const pocketGrad = ctx!.createRadialGradient(spawnMaxX + 2, height / 2, 0, spawnMaxX + 2, height / 2, pocketR);
          pocketGrad.addColorStop(0, rgbCss([255, 255, 255], (0.14 + energy * 0.24) * smoothOpacity));
          pocketGrad.addColorStop(0.5, rgbCss(pocketHue, (0.12 + energy * 0.22) * smoothOpacity));
          pocketGrad.addColorStop(1, rgbCss(pocketHue, 0));
          ctx!.fillStyle = pocketGrad;
          ctx!.fillRect(Math.max(0, spawnMaxX - pocketR), 0, pocketR * 2, height);

          // Render farthest depth first for natural parallax
          for (let depth = 0; depth <= 3; depth++) {
            for (let i = 0; i < particles.length; i++) {
              const p = particles[i];
              if (p.depth !== depth) continue;
              if (i >= activeCount) continue;

              if (p.x < 0) {
                p.x = 6 + p.xNorm * Math.max(12, spawnMaxX - 6);
              }

              p.x -= p.speed * speedMult * dt;
              if (p.x < -p.radius * 4 || p.x > fillRightPx + 6) {
                p.x = Math.max(6, spawnMaxX - Math.random() * 14);
                p.yNorm = 0.16 + Math.random() * 0.68;
              }

              const y =
                p.yNorm * height +
                Math.sin(elapsed * p.bobFreq * freqMult + p.phase) * p.bobAmp * ampMult;
              const leftFade = Math.max(0, Math.min(1, p.x / 16));
              const rightFade = Math.max(0, Math.min(1, (spawnMaxX + 4 - p.x) / 12));
              const twinkle = 0.68 + 0.32 * Math.sin(elapsed * p.twinkleFreq * (0.8 + energy * 0.9) + p.twinklePhase);
              const alpha = p.baseAlpha * smoothOpacity * leftFade * rightFade * twinkle;
              if (alpha <= 0.02) continue;

              const xFrac = spawnMaxX > 0 ? Math.max(0, Math.min(1, p.x / spawnMaxX)) : 0.5;
              const [cCore, cMid, cOuter] = particleColorStopsContinuous(p.tint, energy, xFrac, alpha);

              // High-intensity motion streak tail for foreground/mid particles
              if (streakStrength > 0.04 && depth >= 1) {
                const tailLen = p.radius * (3.2 + streakStrength * 9.5) * (0.7 + depth * 0.25);
                const tailGrad = ctx!.createLinearGradient(p.x, y, p.x + tailLen, y);
                tailGrad.addColorStop(0, cMid);
                tailGrad.addColorStop(1, cOuter);
                ctx!.strokeStyle = tailGrad;
                ctx!.lineWidth = Math.max(0.8, p.radius * 0.95);
                ctx!.lineCap = "round";
                ctx!.beginPath();
                ctx!.moveTo(p.x, y);
                ctx!.lineTo(p.x + tailLen, y);
                ctx!.stroke();
              }

              const glowRadius = p.radius * (2.15 + energy * 0.65);
              const grad = ctx!.createRadialGradient(p.x, y, 0, p.x, y, glowRadius);
              grad.addColorStop(0, cCore);
              grad.addColorStop(0.4, cMid);
              grad.addColorStop(1, cOuter);

              ctx!.fillStyle = grad;
              ctx!.beginPath();
              ctx!.arc(p.x, y, glowRadius, 0, Math.PI * 2);
              ctx!.fill();
            }
          }

          ctx!.restore();
        }
      }

      rafId = window.requestAnimationFrame(renderFrame);
    };

    rafId = window.requestAnimationFrame(renderFrame);

    return () => {
      window.cancelAnimationFrame(rafId);
      observer?.disconnect();
    };
  }, []);

  return (
    <canvas
      ref={canvasRef}
      className="gc-codex-picker-particle-canvas"
      aria-hidden="true"
    />
  );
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
  const sliderWrapRef = useRef<HTMLDivElement>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);
  const lastStandardEffortRef = useRef<EffortLevel | null>(null);
  const prevOpenRef = useRef(false);
  const prevUltraRef = useRef(false);
  const burstSeqRef = useRef(0);
  const noticeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const edgeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const burstTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const [open, setOpen] = useState(false);
  const [view, setView] = useState<"root" | "models">("root");
  const [query, setQuery] = useState("");
  const [activeVendorTab, setActiveVendorTab] = useState<VendorId | "all">("all");
  const [pendingEffort, setPendingEffort] = useState<EffortLevel | null>(null);
  const [dragRatio, setDragRatio] = useState<number | null>(null);
  const dragPointerIdRef = useRef<number | null>(null);
  const [showNotice, setShowNotice] = useState(false);
  const [edgeActive, setEdgeActive] = useState(false);
  const [burst, setBurst] = useState<{ id: number; ratio: number } | null>(null);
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
  const visualRatio = dragRatio !== null ? dragRatio : sliderRatio;
  const isDraggingSlider = dragRatio !== null;
  const intensity = resolveIntensity(effectiveEffort, hasEffort);
  const isUltra = isUltraEffort(effectiveEffort, hasEffort);
  const hideFill = hasEffort && currentIndex === 0 && effectiveEffort === "none" && !isDraggingSlider;
  const currentEffortText = effortLabel(currentOption, effectiveEffort);

  useEffect(() => {
    if (hasEffort && effectiveEffort !== "persistent") {
      lastStandardEffortRef.current = effectiveEffort;
    }
  }, [hasEffort, effectiveEffort]);

  const clearFxTimers = useCallback(() => {
    if (noticeTimerRef.current) {
      clearTimeout(noticeTimerRef.current);
      noticeTimerRef.current = null;
    }
    if (edgeTimerRef.current) {
      clearTimeout(edgeTimerRef.current);
      edgeTimerRef.current = null;
    }
    if (burstTimerRef.current) {
      clearTimeout(burstTimerRef.current);
      burstTimerRef.current = null;
    }
  }, []);

  useEffect(() => clearFxTimers, [clearFxTimers]);

  // Orchestrate 2s "更快消耗使用额度" notice, 200ms delayed purple edge glow, and single-shot UltraBurst
  useEffect(() => {
    const wasOpen = prevOpenRef.current;
    const wasUltra = prevUltraRef.current;
    prevOpenRef.current = open;
    prevUltraRef.current = isUltra;

    if (!open || !hasEffort) {
      clearFxTimers();
      setShowNotice(false);
      setEdgeActive(false);
      setBurst(null);
      return;
    }

    if (!wasOpen && open) {
      // Initial open: silent state (no notice, no burst), edge stays lit if already ultra/persistent
      clearFxTimers();
      setShowNotice(false);
      setBurst(null);
      setEdgeActive(isUltra);
      return;
    }

    if (!wasUltra && isUltra) {
      // Switched up from a lower tier into ultra / persistent!
      clearFxTimers();
      setShowNotice(true);
      burstSeqRef.current += 1;
      setBurst({ id: burstSeqRef.current, ratio: sliderRatio });

      edgeTimerRef.current = setTimeout(() => {
        edgeTimerRef.current = null;
        setEdgeActive(true);
      }, EDGE_DELAY_MS);

      noticeTimerRef.current = setTimeout(() => {
        noticeTimerRef.current = null;
        setShowNotice(false);
      }, NOTICE_DURATION_MS);

      burstTimerRef.current = setTimeout(() => {
        burstTimerRef.current = null;
        setBurst(null);
      }, BURST_DURATION_MS);
    } else if (wasUltra && !isUltra) {
      clearFxTimers();
      setShowNotice(false);
      setEdgeActive(false);
      setBurst(null);
    }
  }, [open, hasEffort, isUltra, sliderRatio, clearFxTimers]);

  const fxStyle = useMemo<CSSProperties>(() => {
    const ratioRounded = Number(visualRatio.toFixed(4));
    const accentRgb = sampleEffortRgb(visualRatio);
    return {
      ["--gc-ratio" as string]: String(ratioRounded),
      ["--gc-slider-grad" as string]: buildContinuousFillGradient(visualRatio),
      ["--gc-glow-rgb" as string]: `${Math.round(accentRgb[0])}, ${Math.round(accentRgb[1])}, ${Math.round(accentRgb[2])}`,
      ["--gc-glow-alpha" as string]: (0.14 + visualRatio * 0.34).toFixed(3),
    };
  }, [visualRatio]);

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
      const width = panel.offsetWidth || (view === "models" ? 340 : 324);
      const height = panel.offsetHeight || 132;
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
  }, [open, view, activeVendorTab, query, visibleCount, showNotice, close]);

  const chooseEffort = (next: EffortLevel) => {
    if (next !== effectiveEffort) {
      if (effectiveEffort !== "persistent" && next === "persistent") {
        lastStandardEffortRef.current = effectiveEffort;
      }
      setPendingEffort(next);
      onChangeEffort(next);
    }
  };

  const ratioFromClientX = (clientX: number): number => {
    const wrap = sliderWrapRef.current;
    if (!wrap) return sliderRatio;
    const rect = wrap.getBoundingClientRect();
    const usable = Math.max(1, rect.width - SLIDER_THUMB_PX);
    return Math.max(0, Math.min(1, (clientX - rect.left - SLIDER_THUMB_HALF) / usable));
  };

  const commitRatioEffort = (ratio: number) => {
    if (!hasEffort) return;
    const maxIdx = Math.max(0, effortOptions.length - 1);
    const idx = Math.max(0, Math.min(maxIdx, Math.round(ratio * maxIdx)));
    const nextOpt = effortOptions[idx];
    if (nextOpt && nextOpt.value !== effectiveEffort) {
      chooseEffort(nextOpt.value);
    }
  };

  const handleSliderPointerDown = (e: React.PointerEvent<HTMLInputElement>) => {
    if (!hasEffort || (e.pointerType === "mouse" && e.button !== 0)) return;
    e.preventDefault();
    e.currentTarget.focus({ preventScroll: true });
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      // jsdom does not implement pointer capture
    }
    dragPointerIdRef.current = e.pointerId;
    const r = ratioFromClientX(e.clientX);
    setDragRatio(r);
    commitRatioEffort(r);
  };

  const handleSliderPointerMove = (e: React.PointerEvent<HTMLInputElement>) => {
    if (dragPointerIdRef.current !== e.pointerId) return;
    const r = ratioFromClientX(e.clientX);
    setDragRatio(r);
    commitRatioEffort(r);
  };

  const handleSliderPointerEnd = (e: React.PointerEvent<HTMLInputElement>) => {
    if (dragPointerIdRef.current !== e.pointerId) return;
    const r = ratioFromClientX(e.clientX);
    commitRatioEffort(r);
    dragPointerIdRef.current = null;
    try {
      if (e.currentTarget.hasPointerCapture?.(e.pointerId)) {
        e.currentTarget.releasePointerCapture(e.pointerId);
      }
    } catch {
      // ignore
    }
    setDragRatio(null);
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

  const showSectionHeaders = activeVendorTab === "all" && vendorSections.length > 0;
  const canTogglePersistent = maxOption?.value === "persistent" && effectiveEffort === "persistent";
  const showEdgeGlow = view === "root" && hasEffort && edgeActive;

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
            data-edge={showEdgeGlow ? "true" : "false"}
            style={fxStyle}
            role="dialog"
            aria-label="模型与思考程度"
          >
            {view === "root" ? (
              <div className="gc-codex-picker-root">
                {hasEffort ? (
                  <>
                    <div
                      className={`gc-codex-picker-head-slot ${showNotice ? "is-notice" : ""}`}
                    >
                      <div
                        className="gc-codex-picker-head-normal"
                        aria-hidden={showNotice ? "true" : undefined}
                      >
                        <div className="gc-codex-picker-effort-label">{currentEffortText}</div>
                        <button
                          type="button"
                          className="gc-codex-picker-model-row"
                          tabIndex={showNotice ? -1 : 0}
                          onClick={() => setView("models")}
                        >
                          <VendorIcon vendor={active.vendor} size={13} />
                          <span className="gc-codex-picker-model-row-name">{active.label}</span>
                          <ChevronDown
                            size={12}
                            className="gc-codex-picker-model-row-chevron"
                            aria-hidden="true"
                          />
                        </button>
                      </div>

                      {showNotice && (
                        <div className="gc-codex-picker-notice" role="status" aria-live="polite">
                          <span className="gc-codex-picker-notice-text">更快消耗使用额度</span>
                        </div>
                      )}
                    </div>

                    <div className="gc-codex-picker-slider-row">
                      <div
                        ref={sliderWrapRef}
                        className={`gc-codex-picker-slider-wrap ${isDraggingSlider ? "is-dragging" : ""}`}
                      >
                        <div className="gc-codex-picker-track" aria-hidden="true">
                          <span
                            className={`gc-codex-picker-track-fill ${hideFill ? "empty" : ""}`}
                            style={{ width: hideFill ? "0px" : sliderFillWidthCalc(visualRatio) }}
                          />
                          <CapsuleParticleCanvas
                            intensity={intensity}
                            ratio={visualRatio}
                            hideFill={hideFill}
                            dragging={isDraggingSlider}
                          />
                          {effortOptions.map((option, index) => {
                            const dotRatio =
                              effortOptions.length <= 1
                                ? 0.5
                                : index / (effortOptions.length - 1);
                            const isFilled = isDraggingSlider
                              ? dotRatio <= visualRatio + 0.02
                              : index <= currentIndex && !hideFill;
                            return (
                              <i
                                key={option.value}
                                className={isFilled ? "filled" : ""}
                                style={{ left: sliderCenterCalc(dotRatio) }}
                              />
                            );
                          })}
                        </div>

                        <span
                          className="gc-codex-picker-thumb"
                          aria-hidden="true"
                          style={{ left: sliderCenterCalc(visualRatio) }}
                        />

                        {burst && (
                          <div
                            key={burst.id}
                            className="gc-codex-picker-ultra-burst"
                            data-burst-id={burst.id}
                            style={{ left: sliderCenterCalc(burst.ratio) }}
                            aria-hidden="true"
                          >
                            {ULTRA_BURST_PARTICLES.map((p) => (
                              <span
                                key={p.id}
                                className="gc-codex-burst-particle"
                                style={
                                  {
                                    ["--dx" as string]: p.dx,
                                    ["--dy" as string]: p.dy,
                                    ["--size" as string]: p.size,
                                    ["--delay" as string]: p.delay,
                                    color: p.color,
                                  } as CSSProperties
                                }
                              />
                            ))}
                          </div>
                        )}

                        <input
                          className="gc-codex-picker-range"
                          type="range"
                          min={0}
                          max={Math.max(0, effortOptions.length - 1)}
                          step={1}
                          value={currentIndex}
                          aria-label="推理强度"
                          aria-valuetext={currentEffortText}
                          onPointerDown={handleSliderPointerDown}
                          onPointerMove={handleSliderPointerMove}
                          onPointerUp={handleSliderPointerEnd}
                          onPointerCancel={handleSliderPointerEnd}
                          onChange={(event) => {
                            const nextOption = effortOptions[Number(event.target.value)];
                            chooseEffort(nextOption?.value || effort);
                          }}
                        />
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
                        <InfinityIcon size={15} strokeWidth={2.1} aria-hidden="true" />
                      </button>
                    </div>
                  </>
                ) : (
                  <div className="gc-codex-picker-root-plain">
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
                    <p className="gc-codex-picker-no-effort">当前模型不支持调节思考强度</p>
                  </div>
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
