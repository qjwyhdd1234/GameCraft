import React, { useEffect, useRef, useState } from "react";
import type { JarvisMorphState } from "./JarvisMiniMorphOrb";
import { LumenEngine } from "./lumen/engine";
import type { LumenLod } from "./lumen/forms";
import { getLumenProfile } from "./lumen/profiles";

export type JarvisOrbMode = "booting" | "idle" | "speaking" | "listening" | "awake" | "processing";

export interface JarvisHoloOrbProps {
  mode?: JarvisOrbMode;
  morphState?: JarvisMorphState;
  energy?: number; // 0..1 live audio energy (TTS speech or mic level)
  size?: number; // default 168; scales cleanly from 28px badge to 260px cinema hero
  interactive?: boolean;
  onClick?: () => void;
  className?: string;
  title?: string;
  ariaLabel?: string;
  lod?: LumenLod;
  theme?: "dark" | "light";
  showHudRings?: boolean;
  testId?: string;
}

const DEFAULT_ARIA_LABELS: Record<JarvisOrbMode, string> = {
  booting: "J.A.R.V.I.S. 正在点火校准全息矩阵",
  idle: "J.A.R.V.I.S. 全息核心待命中",
  speaking: "J.A.R.V.I.S. 正在语音播报",
  listening: "J.A.R.V.I.S. 正在实时倾听",
  awake: "J.A.R.V.I.S. 全息核心已唤醒",
  processing: "J.A.R.V.I.S. 正在解析指令",
};

const STYLE_TAG_ID = "jarvis-holo-orb-lumen-keyframes";

const HOLO_CSS = `
@keyframes jarvisCinemaRingCW {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
@keyframes jarvisCinemaRingCCW {
  from { transform: rotate(360deg); }
  to { transform: rotate(0deg); }
}
@keyframes jarvisCinemaBootLock {
  0% { opacity: 0; transform: scale(0.76) rotate(-28deg); }
  62% { opacity: 0.96; transform: scale(1.03) rotate(4deg); }
  100% { opacity: 1; transform: scale(1) rotate(0deg); }
}
@keyframes jarvisCinemaBaseBreath {
  0%, 100% { opacity: 0.42; transform: scaleX(0.95); }
  50% { opacity: 0.82; transform: scaleX(1.06); }
}
.jarvis-orb-wrap {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  border: 0;
  padding: 0;
  margin: 0;
  background: transparent;
  overflow: visible;
  user-select: none;
  -webkit-tap-highlight-color: transparent;
}
.jarvis-orb-wrap.is-light-lens {
  border-radius: 999px;
  background:
    radial-gradient(circle at 38% 28%, rgba(36, 48, 76, 0.96) 0%, rgba(11, 15, 26, 0.98) 62%, rgba(4, 6, 12, 1) 100%);
  box-shadow:
    inset 0 1px 1.5px rgba(255, 255, 255, 0.24),
    inset 0 -2px 5px rgba(0, 0, 0, 0.65),
    0 0 0 1px rgba(15, 23, 42, 0.16),
    0 6px 16px rgba(15, 23, 42, 0.22);
  overflow: hidden;
}
.jarvis-orb-wrap.is-light-lens::after {
  content: "";
  position: absolute;
  inset: 1px;
  border-radius: 999px;
  background: linear-gradient(155deg, rgba(255, 255, 255, 0.16) 0%, rgba(255, 255, 255, 0.02) 34%, transparent 55%);
  pointer-events: none;
  z-index: 4;
}
.jarvis-orb-wrap.is-interactive {
  cursor: pointer;
}
.jarvis-orb-wrap.is-interactive:focus-visible {
  outline: 2px solid rgba(255, 186, 73, 0.85);
  outline-offset: 6px;
  border-radius: 999px;
}
.jarvis-orb-svg {
  position: absolute;
  inset: -4%;
  width: 108%;
  height: 108%;
  pointer-events: none;
  z-index: 3;
  transition: opacity 460ms cubic-bezier(0.22, 1, 0.36, 1);
}
.jarvis-orb-svg circle,
.jarvis-orb-svg line {
  transition: stroke 560ms cubic-bezier(0.22, 1, 0.36, 1), stroke-opacity 460ms ease;
}
.jarvis-orb-svg-lock {
  transform-origin: 100px 100px;
  animation: jarvisCinemaBootLock 620ms cubic-bezier(0.18, 0.92, 0.25, 1) both;
}
.jarvis-orb-ring-cw {
  transform-origin: 100px 100px;
  animation: jarvisCinemaRingCW 26s linear infinite;
}
.jarvis-orb-ring-ccw {
  transform-origin: 100px 100px;
  animation: jarvisCinemaRingCCW 18s linear infinite;
}
.jarvis-orb-ring-inner {
  transform-origin: 100px 100px;
  animation: jarvisCinemaRingCW 13s linear infinite;
}
.jarvis-orb-projector-base {
  position: absolute;
  left: 16%;
  right: 16%;
  bottom: -9%;
  height: 14%;
  border-radius: 999px;
  background: radial-gradient(ellipse at center, var(--j-base-glow, rgba(255, 158, 44, 0.34)) 0%, transparent 72%);
  filter: blur(6px);
  pointer-events: none;
  z-index: 1;
  transition: background 560ms ease, opacity 460ms ease;
  animation: jarvisCinemaBaseBreath 3.6s ease-in-out infinite;
}
@media (prefers-reduced-motion: reduce) {
  .jarvis-orb-ring-cw,
  .jarvis-orb-ring-ccw,
  .jarvis-orb-ring-inner,
  .jarvis-orb-projector-base,
  .jarvis-orb-svg-lock {
    animation: none !important;
  }
}
`;

function ensureHoloCss(): void {
  if (typeof document === "undefined") return;
  if (document.getElementById(STYLE_TAG_ID)) return;
  const style = document.createElement("style");
  style.id = STYLE_TAG_ID;
  style.textContent = HOLO_CSS;
  document.head.appendChild(style);
}

// 36 precision Stark telemetry tick marks around r=95 outer ring
const HUD_TICKS = Array.from({ length: 36 }, (_, i) => {
  const angle = (i * Math.PI * 2) / 36;
  const major = i % 3 === 0;
  const rInner = major ? 89.4 : 91.6;
  const rOuter = 94.8;
  return {
    key: i,
    major,
    x1: +(100 + Math.cos(angle) * rInner).toFixed(2),
    y1: +(100 + Math.sin(angle) * rInner).toFixed(2),
    x2: +(100 + Math.cos(angle) * rOuter).toFixed(2),
    y2: +(100 + Math.sin(angle) * rOuter).toFixed(2),
  };
});

function detectDocumentLightTheme(): boolean {
  if (typeof document === "undefined") return false;
  return document.documentElement.getAttribute("data-theme") === "light";
}

function rgbaStr(rgb: [number, number, number], alpha: number): string {
  return `rgba(${Math.round(rgb[0])},${Math.round(rgb[1])},${Math.round(rgb[2])},${Math.max(
    0,
    Math.min(1, alpha)
  ).toFixed(3)})`;
}

// Lightweight 2D Canvas fallback synchronized with Lumen profiles when WebGL2 is unavailable (or in jsdom)
function startCanvas2DFallback(
  canvas: HTMLCanvasElement,
  size: number,
  stateKeyRef: React.MutableRefObject<string>,
  energyRef: React.MutableRefObject<number>,
  reducedMotion: boolean
): (() => void) | null {
  let ctx: CanvasRenderingContext2D | null = null;
  try {
    ctx = canvas.getContext("2d");
  } catch {
    ctx = null;
  }
  if (!ctx || typeof ctx.createRadialGradient !== "function") return null;

  const dpr = Math.min(typeof window !== "undefined" ? window.devicePixelRatio || 1 : 1, 2);
  canvas.width = Math.round(size * dpr);
  canvas.height = Math.round(size * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  let rafId = 0;
  let lastTs = 0;
  let elapsed = 0;
  let smoothEnergy = energyRef.current;
  let stopped = false;

  const draw = (ts: number) => {
    if (stopped || !ctx) return;
    const dt = lastTs ? Math.min(0.05, (ts - lastTs) / 1000) : 1 / 60;
    lastTs = ts;
    const prof = getLumenProfile(stateKeyRef.current);
    smoothEnergy += (energyRef.current - smoothEnergy) * Math.min(1, dt * 10);
    if (!reducedMotion) elapsed += dt * prof.speed;

    ctx.clearRect(0, 0, size, size);
    const cx = size / 2;
    const cy = size / 2;
    const baseR = size * 0.39;
    const pulse = 1 + Math.sin(elapsed * 2.4) * 0.04 + smoothEnergy * 0.1;
    const r = baseR * pulse;

    // Ambient volumetric halo
    const halo = ctx.createRadialGradient(cx, cy, 0, cx, cy, size * 0.49);
    halo.addColorStop(0, rgbaStr(prof.accentRgb, 0.92));
    halo.addColorStop(0.28, rgbaStr(prof.primaryRgb, 0.56));
    halo.addColorStop(0.68, rgbaStr(prof.primaryRgb, 0.14));
    halo.addColorStop(1, rgbaStr(prof.primaryRgb, 0));
    ctx.fillStyle = halo;
    ctx.beginPath();
    ctx.arc(cx, cy, size * 0.49, 0, Math.PI * 2);
    ctx.fill();

    // Multi-belt rotating holographic orbital rings
    for (let ring = 0; ring < 4; ring++) {
      const rr = r * (0.48 + ring * 0.17);
      const start = elapsed * (ring % 2 === 0 ? 0.85 : -0.68) + ring * 1.1;
      ctx.strokeStyle = rgbaStr(ring % 2 === 0 ? prof.primaryRgb : prof.accentRgb, 0.82 - ring * 0.12);
      ctx.lineWidth = Math.max(1, size * (0.014 - ring * 0.0018));
      ctx.beginPath();
      ctx.arc(cx, cy, rr, start, start + Math.PI * (1.28 + 0.15 * Math.sin(elapsed + ring)));
      ctx.stroke();
    }

    // Radial telemetry spokes
    const spokes = 12;
    ctx.strokeStyle = rgbaStr(prof.accentRgb, 0.38);
    ctx.lineWidth = Math.max(0.75, size * 0.007);
    for (let s = 0; s < spokes; s++) {
      const a = (s * Math.PI * 2) / spokes + elapsed * 0.22;
      ctx.beginPath();
      ctx.moveTo(cx + Math.cos(a) * r * 0.32, cy + Math.sin(a) * r * 0.32);
      ctx.lineTo(cx + Math.cos(a) * r * 0.88, cy + Math.sin(a) * r * 0.88);
      ctx.stroke();
    }

    // Luminous inner nucleus
    const core = ctx.createRadialGradient(cx, cy, 0, cx, cy, r * 0.36);
    core.addColorStop(0, "rgba(255,254,246,0.98)");
    core.addColorStop(0.55, rgbaStr(prof.accentRgb, 0.85));
    core.addColorStop(1, rgbaStr(prof.primaryRgb, 0));
    ctx.fillStyle = core;
    ctx.beginPath();
    ctx.arc(cx, cy, r * 0.36, 0, Math.PI * 2);
    ctx.fill();

    if (!reducedMotion && !stopped) {
      rafId = window.requestAnimationFrame(draw);
    }
  };

  draw(0);
  return () => {
    stopped = true;
    if (rafId) window.cancelAnimationFrame(rafId);
  };
}

export const JarvisHoloOrb: React.FC<JarvisHoloOrbProps> = ({
  mode = "idle",
  morphState,
  energy = 0,
  size = 168,
  interactive = false,
  onClick,
  className = "",
  title,
  ariaLabel,
  lod,
  theme,
  showHudRings = true,
  testId = "jarvis-holo-orb",
}) => {
  ensureHoloCss();

  const clampedSize = Math.max(24, Math.min(360, Math.round(size)));
  const isCompact = clampedSize < 56;
  const showProjectorBase = clampedSize >= 100;
  const effectiveKey = morphState || mode;
  const prof = getLumenProfile(effectiveKey);
  const isClickable = Boolean(interactive || onClick);
  const label = ariaLabel || (morphState ? `J.A.R.V.I.S. ${prof.labelZh} · ${prof.subtitleZh}` : DEFAULT_ARIA_LABELS[mode]);

  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const svgRef = useRef<SVGSVGElement | null>(null);
  const engineRef = useRef<LumenEngine | null>(null);
  const stateKeyRef = useRef<string>(effectiveKey);
  const energyRef = useRef<number>(energy);
  const [rendererKind, setRendererKind] = useState<"lumen-webgl2" | "canvas2d" | "none">("none");
  const [docLight, setDocLight] = useState<boolean>(() =>
    theme ? theme === "light" : detectDocumentLightTheme()
  );

  const isLightTheme = theme ? theme === "light" : docLight;
  stateKeyRef.current = effectiveKey;
  energyRef.current = Math.max(0, Math.min(1, Number.isFinite(energy) ? energy : 0));

  // Observe root data-theme changes when theme prop is omitted
  useEffect(() => {
    if (theme || typeof document === "undefined" || typeof MutationObserver === "undefined") {
      return;
    }
    setDocLight(detectDocumentLightTheme());
    const obs = new MutationObserver(() => {
      setDocLight(detectDocumentLightTheme());
    });
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => obs.disconnect();
  }, [theme]);

  // Mount WebGL2 LumenEngine (or safe 2D fallback)
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    const reducedMotion =
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    let engine: LumenEngine | null = null;
    try {
      engine = new LumenEngine({
        canvas,
        initialStateKey: stateKeyRef.current,
        sizeCss: clampedSize,
        lod,
        lightTheme: isLightTheme,
        reducedMotion,
      });
      engine.setEnergy(energyRef.current);
      engineRef.current = engine;
      setRendererKind("lumen-webgl2");
    } catch {
      engineRef.current = null;
      const cleanup2d = startCanvas2DFallback(canvas, clampedSize, stateKeyRef, energyRef, reducedMotion);
      if (cleanup2d) {
        setRendererKind("canvas2d");
        return () => {
          cleanup2d();
        };
      }
      setRendererKind("none");
      return;
    }

    return () => {
      engine?.dispose();
      if (engineRef.current === engine) {
        engineRef.current = null;
      }
    };
  }, [clampedSize, lod]);

  // Live state, energy & theme updates without recreating WebGL2 context
  useEffect(() => {
    engineRef.current?.setState(effectiveKey);
  }, [effectiveKey]);

  useEffect(() => {
    engineRef.current?.setEnergy(energyRef.current);
  }, [energy]);

  useEffect(() => {
    engineRef.current?.setLightTheme(isLightTheme);
  }, [isLightTheme]);

  // Smoothly adjust outer HUD ring playback speed via Web Animations API (zero angle teleport!)
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg || typeof svg.querySelectorAll !== "function") return;
    const rate = Math.max(0.55, Math.min(2.6, 26 / Math.max(6, prof.ringOuterDur)));
    const rings = svg.querySelectorAll<SVGGElement>(".jarvis-orb-ring-cw, .jarvis-orb-ring-ccw, .jarvis-orb-ring-inner");
    rings.forEach((el) => {
      if (typeof el.getAnimations === "function") {
        try {
          el.getAnimations().forEach((anim) => {
            if (typeof anim.updatePlaybackRate === "function") {
              anim.updatePlaybackRate(rate);
            }
          });
        } catch {}
      }
    });
  }, [prof.ringOuterDur]);

  const handlePointerMove = (e: React.PointerEvent<HTMLElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const nx = ((e.clientX - rect.left) / rect.width) * 2 - 1;
    const ny = ((e.clientY - rect.top) / rect.height) * 2 - 1;
    engineRef.current?.setPointer(nx, -ny);
  };

  const handlePointerLeave = () => {
    engineRef.current?.setPointer(0, 0);
  };

  const handleClick = () => {
    engineRef.current?.tap(0, 0);
    onClick?.();
  };

  const hudPrimary = prof.hudStroke;
  const hudMajor = prof.hudTickMajor;
  const baseGlow = rgbaStr(prof.primaryRgb, isLightTheme ? 0.24 : 0.34);

  const innerContent = (
    <>
      {showProjectorBase && (
        <span
          className="jarvis-orb-projector-base"
          style={{ "--j-base-glow": baseGlow } as React.CSSProperties}
          aria-hidden="true"
        />
      )}

      {/* Lumen WebGL2 Transparent Volumetric Hologram (or Canvas2D fallback) */}
      <canvas
        ref={canvasRef}
        width={clampedSize}
        height={clampedSize}
        aria-hidden="true"
        style={{
          position: "relative",
          zIndex: 2,
          width: `${clampedSize}px`,
          height: `${clampedSize}px`,
          display: "block",
          pointerEvents: "none",
        }}
      />

      {/* Whisper-thin outer Stark HUD optical reticle overlay synced to active state palette */}
      {showHudRings && (
        <svg
          ref={svgRef}
          className="jarvis-orb-svg"
          viewBox="0 0 200 200"
          fill="none"
          aria-hidden="true"
          style={{ opacity: effectiveKey === "idle" ? 0.34 : 0.46 }}
        >
          <g className="jarvis-orb-svg-lock">
            {/* Outer precision telemetry ring */}
            <g className="jarvis-orb-ring-cw">
              <circle
                cx="100"
                cy="100"
                r="95"
                stroke={hudPrimary}
                strokeOpacity="0.22"
                strokeWidth={isCompact ? "1.6" : "0.65"}
                strokeDasharray={isCompact ? "52 24 22 24" : "68 18 14 14 48 22 10 18"}
                strokeLinecap="round"
              />
              {!isCompact &&
                HUD_TICKS.map((tk) => (
                  <line
                    key={tk.key}
                    x1={tk.x1}
                    y1={tk.y1}
                    x2={tk.x2}
                    y2={tk.y2}
                    stroke={tk.major ? hudMajor : hudPrimary}
                    strokeOpacity={tk.major ? "0.38" : "0.16"}
                    strokeWidth={tk.major ? "0.8" : "0.5"}
                    strokeLinecap="round"
                  />
                ))}
            </g>

            {/* Mid counter-rotating Stark caliper arc ring */}
            <g className="jarvis-orb-ring-ccw">
              <circle
                cx="100"
                cy="100"
                r="84"
                stroke={hudPrimary}
                strokeOpacity="0.24"
                strokeWidth={isCompact ? "1.4" : "0.75"}
                strokeDasharray="44 28 16 14 58 32"
                strokeLinecap="round"
              />
              <circle
                cx="100"
                cy="100"
                r="78"
                stroke={hudMajor}
                strokeOpacity="0.14"
                strokeWidth="0.5"
                strokeDasharray="3 7"
              />
            </g>

            {/* Inner optical framing hairline */}
            <g className="jarvis-orb-ring-inner">
              <circle
                cx="100"
                cy="100"
                r="67"
                stroke={hudMajor}
                strokeOpacity="0.18"
                strokeWidth="0.6"
                strokeDasharray="24 22 8 18 32 24"
                strokeLinecap="round"
              />
            </g>
          </g>
        </svg>
      )}
    </>
  );

  const sharedStyle: React.CSSProperties = {
    width: `${clampedSize}px`,
    height: `${clampedSize}px`,
  };
  const sharedClass = `jarvis-orb-wrap ${isLightTheme ? "is-light-lens" : ""} ${
    isClickable ? "is-interactive" : ""
  } ${className}`.trim();

  if (isClickable) {
    return (
      <button
        type="button"
        className={sharedClass}
        style={sharedStyle}
        data-testid={testId}
        data-mode={mode}
        data-morph-state={effectiveKey}
        data-renderer={rendererKind}
        aria-label={label}
        title={title || label}
        onClick={handleClick}
        onPointerMove={handlePointerMove}
        onPointerLeave={handlePointerLeave}
      >
        {innerContent}
      </button>
    );
  }

  return (
    <div
      className={sharedClass}
      style={sharedStyle}
      data-testid={testId}
      data-mode={mode}
      data-morph-state={effectiveKey}
      data-renderer={rendererKind}
      role="img"
      aria-label={label}
      title={title}
      onPointerMove={handlePointerMove}
      onPointerLeave={handlePointerLeave}
    >
      {innerContent}
    </div>
  );
};

export default JarvisHoloOrb;
