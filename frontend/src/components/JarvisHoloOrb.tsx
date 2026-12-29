import React, { useEffect, useRef } from "react";

export type JarvisOrbMode = "booting" | "idle" | "speaking" | "listening" | "awake" | "processing";

export interface JarvisHoloOrbProps {
  mode?: JarvisOrbMode;
  energy?: number; // 0..1 live audio energy (TTS speech or mic level)
  size?: number; // default 156; scales cleanly from 28px badge to 220px hero
  interactive?: boolean;
  onClick?: () => void;
  className?: string;
  title?: string;
  ariaLabel?: string;
}

interface SpherePoint {
  x: number;
  y: number;
  z: number;
  theta: number;
  phi: number;
  shell: 0 | 1; // 0 = inner dense plasma matrix, 1 = outer geodesic lattice
  phase: number;
}

interface SphereEdge {
  a: number;
  b: number;
  shell: 0 | 1 | 2; // 2 = inter-shell synaptic bridge
}

interface ShockwaveRing {
  progress: number; // 0..1
  speed: number;
  alpha: number;
}

interface ModeProfile {
  rotY: number;
  rotX: number;
  waveSpeed: number;
  waveAmp: number;
  coreBoost: number;
  pulseInterval: number;
  bloomScale: number;
  bloomAlpha: number;
  ringOuterDur: number;
  ringMidDur: number;
  ringInnerDur: number;
  ringOpacity: number;
}

const MODE_PROFILES: Record<JarvisOrbMode, ModeProfile> = {
  booting: {
    rotY: 1.85,
    rotX: 0.72,
    waveSpeed: 7.2,
    waveAmp: 0.14,
    coreBoost: 0.45,
    pulseInterval: 0.85,
    bloomScale: 1.12,
    bloomAlpha: 0.95,
    ringOuterDur: 7,
    ringMidDur: 4.5,
    ringInnerDur: 3.4,
    ringOpacity: 1,
  },
  idle: {
    rotY: 0.28,
    rotX: 0.09,
    waveSpeed: 2.2,
    waveAmp: 0.035,
    coreBoost: 0.05,
    pulseInterval: 3.4,
    bloomScale: 1,
    bloomAlpha: 0.72,
    ringOuterDur: 28,
    ringMidDur: 20,
    ringInnerDur: 14,
    ringOpacity: 0.78,
  },
  speaking: {
    rotY: 0.78,
    rotX: 0.24,
    waveSpeed: 6.4,
    waveAmp: 0.19,
    coreBoost: 0.34,
    pulseInterval: 1.05,
    bloomScale: 1.14,
    bloomAlpha: 1,
    ringOuterDur: 14,
    ringMidDur: 9.5,
    ringInnerDur: 6.8,
    ringOpacity: 0.96,
  },
  listening: {
    rotY: 0.54,
    rotX: 0.17,
    waveSpeed: 4.4,
    waveAmp: 0.12,
    coreBoost: 0.24,
    pulseInterval: 1.45,
    bloomScale: 1.08,
    bloomAlpha: 0.9,
    ringOuterDur: 18,
    ringMidDur: 12,
    ringInnerDur: 8.5,
    ringOpacity: 0.92,
  },
  awake: {
    rotY: 1.22,
    rotX: 0.42,
    waveSpeed: 5.8,
    waveAmp: 0.16,
    coreBoost: 0.42,
    pulseInterval: 0.95,
    bloomScale: 1.16,
    bloomAlpha: 1,
    ringOuterDur: 10,
    ringMidDur: 7,
    ringInnerDur: 5,
    ringOpacity: 1,
  },
  processing: {
    rotY: 1.52,
    rotX: 0.58,
    waveSpeed: 6.8,
    waveAmp: 0.13,
    coreBoost: 0.32,
    pulseInterval: 1.1,
    bloomScale: 1.1,
    bloomAlpha: 0.94,
    ringOuterDur: 9,
    ringMidDur: 6,
    ringInnerDur: 4.2,
    ringOpacity: 0.96,
  },
};

const DEFAULT_ARIA_LABELS: Record<JarvisOrbMode, string> = {
  booting: "J.A.R.V.I.S. 正在启动全息核心",
  idle: "J.A.R.V.I.S. 待命中",
  speaking: "J.A.R.V.I.S. 正在播报",
  listening: "J.A.R.V.I.S. 正在倾听",
  awake: "J.A.R.V.I.S. 已唤醒",
  processing: "J.A.R.V.I.S. 正在处理指令",
};

const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5));

function buildFibonacciShell(count: number, radius: number, shell: 0 | 1): SpherePoint[] {
  const pts: SpherePoint[] = [];
  for (let i = 0; i < count; i++) {
    const t = (i + 0.5) / count;
    const y = 1 - 2 * t;
    const r = Math.sqrt(Math.max(0, 1 - y * y));
    const phi = GOLDEN_ANGLE * i + shell * 1.17;
    const x = Math.cos(phi) * r;
    const z = Math.sin(phi) * r;
    const theta = Math.acos(Math.max(-1, Math.min(1, y)));
    pts.push({
      x: x * radius,
      y: y * radius,
      z: z * radius,
      theta,
      phi,
      shell,
      phase: i * 0.43 + shell * 2.1,
    });
  }
  return pts;
}

function distSq(a: SpherePoint, b: SpherePoint): number {
  const dx = a.x - b.x;
  const dy = a.y - b.y;
  const dz = a.z - b.z;
  return dx * dx + dy * dy + dz * dz;
}

// Precompute 76-node dual-shell Fibonacci sphere + nearest-neighbor geodesic edges once.
const INNER_COUNT = 28;
const OUTER_COUNT = 48;
const INNER_PTS = buildFibonacciShell(INNER_COUNT, 0.62, 0);
const OUTER_PTS = buildFibonacciShell(OUTER_COUNT, 1.0, 1);
const SPHERE_POINTS: SpherePoint[] = [...INNER_PTS, ...OUTER_PTS];
const POINT_COUNT = SPHERE_POINTS.length;

function buildEdges(): SphereEdge[] {
  const edges: SphereEdge[] = [];
  const seen = new Set<number>();

  const addEdge = (a: number, b: number, shell: 0 | 1 | 2) => {
    const lo = a < b ? a : b;
    const hi = a < b ? b : a;
    const key = lo * 128 + hi;
    if (seen.has(key)) return;
    seen.add(key);
    edges.push({ a: lo, b: hi, shell });
  };

  // Inner dense plasma matrix: 3 nearest neighbors per node
  for (let i = 0; i < INNER_COUNT; i++) {
    const neighbors: Array<{ idx: number; d: number }> = [];
    for (let j = 0; j < INNER_COUNT; j++) {
      if (i === j) continue;
      neighbors.push({ idx: j, d: distSq(SPHERE_POINTS[i], SPHERE_POINTS[j]) });
    }
    neighbors.sort((p, q) => p.d - q.d);
    for (let k = 0; k < 3; k++) {
      addEdge(i, neighbors[k].idx, 0);
    }
  }

  // Outer geodesic lattice: 3 nearest neighbors per node within clean chord cutoff
  for (let i = INNER_COUNT; i < POINT_COUNT; i++) {
    const neighbors: Array<{ idx: number; d: number }> = [];
    for (let j = INNER_COUNT; j < POINT_COUNT; j++) {
      if (i === j) continue;
      neighbors.push({ idx: j, d: distSq(SPHERE_POINTS[i], SPHERE_POINTS[j]) });
    }
    neighbors.sort((p, q) => p.d - q.d);
    for (let k = 0; k < 3; k++) {
      if (neighbors[k].d < 0.62) addEdge(i, neighbors[k].idx, 1);
    }
  }

  // Sparse inter-shell synaptic filaments connecting inner core to outer lattice
  for (let i = 0; i < INNER_COUNT; i += 2) {
    let best = INNER_COUNT;
    let bestD = Infinity;
    for (let j = INNER_COUNT; j < POINT_COUNT; j++) {
      const d = distSq(SPHERE_POINTS[i], SPHERE_POINTS[j]);
      if (d < bestD) {
        bestD = d;
        best = j;
      }
    }
    addEdge(i, best, 2);
  }

  return edges;
}

const SPHERE_EDGES: SphereEdge[] = buildEdges();
const EDGE_COUNT = SPHERE_EDGES.length;

// Precompute 24 radial telemetry ticks for the outer HUD reticle.
const HUD_TICKS = Array.from({ length: 24 }, (_, i) => {
  const angle = (i * Math.PI * 2) / 24 - Math.PI / 2;
  const major = i % 6 === 0;
  const medium = i % 3 === 0;
  const rInner = major ? 85.5 : medium ? 87.2 : 88.6;
  const rOuter = 92;
  return {
    x1: Number((100 + Math.cos(angle) * rInner).toFixed(2)),
    y1: Number((100 + Math.sin(angle) * rInner).toFixed(2)),
    x2: Number((100 + Math.cos(angle) * rOuter).toFixed(2)),
    y2: Number((100 + Math.sin(angle) * rOuter).toFixed(2)),
    major,
    medium,
  };
});

const STYLES_ID = "jarvis-holo-orb-styles";
const STYLES_CSS = `
@keyframes jarvisRingCW {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
@keyframes jarvisRingCCW {
  from { transform: rotate(360deg); }
  to { transform: rotate(0deg); }
}
@keyframes jarvisBootLock {
  0% { transform: scale(0.76) rotate(-26deg); opacity: 0.25; }
  62% { transform: scale(1.04) rotate(5deg); opacity: 1; }
  100% { transform: scale(1) rotate(0deg); opacity: 1; }
}
@keyframes jarvisCoreBreath {
  0%, 100% { transform: scale(0.96); opacity: 0.86; }
  50% { transform: scale(1.05); opacity: 1; }
}
.jarvis-holo-orb-root {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  user-select: none;
  -webkit-tap-highlight-color: transparent;
  background: transparent;
  border: 0;
  padding: 0;
  margin: 0;
  outline: none;
  flex-shrink: 0;
}
.jarvis-holo-orb-root--interactive {
  cursor: pointer;
  border-radius: 9999px;
  transition: transform 200ms cubic-bezier(0.22, 1, 0.36, 1), filter 200ms ease;
}
.jarvis-holo-orb-root--interactive:hover {
  transform: scale(1.04);
  filter: brightness(1.09);
}
.jarvis-holo-orb-root--interactive:active {
  transform: scale(0.97);
}
.jarvis-holo-orb-root--interactive:focus-visible {
  box-shadow: 0 0 0 2px rgba(255, 184, 77, 0.85), 0 0 18px rgba(255, 145, 0, 0.45);
}
.jarvis-holo-ring-cw {
  transform-origin: 100px 100px;
  animation: jarvisRingCW var(--jarvis-dur, 20s) linear infinite;
}
.jarvis-holo-ring-ccw {
  transform-origin: 100px 100px;
  animation: jarvisRingCCW var(--jarvis-dur, 16s) linear infinite;
}
.jarvis-holo-boot-lock {
  transform-origin: 50% 50%;
  animation: jarvisBootLock 0.88s cubic-bezier(0.16, 1, 0.3, 1) forwards;
}
.jarvis-holo-bloom-pulse {
  animation: jarvisCoreBreath 3.6s ease-in-out infinite;
}
@media (prefers-reduced-motion: reduce) {
  .jarvis-holo-ring-cw,
  .jarvis-holo-ring-ccw,
  .jarvis-holo-boot-lock,
  .jarvis-holo-bloom-pulse {
    animation: none !important;
  }
  .jarvis-holo-orb-root--interactive {
    transition: none;
  }
}
`;

function ensureJarvisStyles(): void {
  if (typeof document === "undefined") return;
  if (document.getElementById(STYLES_ID)) return;
  const styleEl = document.createElement("style");
  styleEl.id = STYLES_ID;
  styleEl.textContent = STYLES_CSS;
  document.head.appendChild(styleEl);
}

function clamp01(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return value < 0 ? 0 : value > 1 ? 1 : value;
}

export const JarvisHoloOrb: React.FC<JarvisHoloOrbProps> = ({
  mode = "idle",
  energy = 0,
  size = 156,
  interactive = false,
  onClick,
  className = "",
  title,
  ariaLabel,
}) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const modeRef = useRef<JarvisOrbMode>(mode);
  const energyRef = useRef<number>(clamp01(energy));
  const sizeRef = useRef<number>(size);

  modeRef.current = mode;
  energyRef.current = clamp01(energy);
  sizeRef.current = size;

  const safeSize = Math.max(20, Math.round(size));
  const clampedEnergy = clamp01(energy);
  const profile = MODE_PROFILES[mode] || MODE_PROFILES.idle;
  const isCompact = safeSize < 48;

  useEffect(() => {
    ensureJarvisStyles();
  }, []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    let ctx: CanvasRenderingContext2D | null = null;
    try {
      ctx = canvas.getContext("2d");
    } catch {
      return;
    }
    if (!ctx) return;

    const reducedMotion =
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    // Reusable typed buffers to eliminate per-frame allocations.
    const projX = new Float32Array(POINT_COUNT);
    const projY = new Float32Array(POINT_COUNT);
    const projZ = new Float32Array(POINT_COUNT);
    const projScale = new Float32Array(POINT_COUNT);
    const pointOrder = new Int16Array(POINT_COUNT);
    const edgeOrder = new Int16Array(EDGE_COUNT);
    const edgeDepth = new Float32Array(EDGE_COUNT);
    for (let i = 0; i < POINT_COUNT; i++) pointOrder[i] = i;
    for (let i = 0; i < EDGE_COUNT; i++) edgeOrder[i] = i;

    const shockwaves: ShockwaveRing[] = [
      { progress: 1.0, speed: 0.72, alpha: 0 },
      { progress: 1.0, speed: 0.56, alpha: 0 },
    ];
    let nextWaveSlot = 0;
    let pulseTimer = 0;
    let prevEnergyPeak = 0;

    let angleY = 0.45;
    let angleX = 0.24;
    let simTime = 0;
    let smoothEnergy = energyRef.current;
    let lastTs = 0;
    let rafId = 0;
    let disposed = false;

    const triggerShockwave = (strength: number) => {
      const wave = shockwaves[nextWaveSlot];
      nextWaveSlot = (nextWaveSlot + 1) & 1;
      wave.progress = 0;
      wave.speed = 0.58 + strength * 0.44;
      wave.alpha = 0.42 + strength * 0.44;
    };

    const drawFrame = (dt: number) => {
      if (disposed || !ctx) return;
      const curSize = Math.max(20, Math.round(sizeRef.current));
      const dpr =
        typeof window !== "undefined" ? Math.min(2.5, Math.max(1, window.devicePixelRatio || 1)) : 1;
      const targetW = Math.round(curSize * dpr);
      const targetH = Math.round(curSize * dpr);
      if (canvas.width !== targetW || canvas.height !== targetH) {
        canvas.width = targetW;
        canvas.height = targetH;
      }

      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, curSize, curSize);

      const curMode = modeRef.current;
      const p = MODE_PROFILES[curMode] || MODE_PROFILES.idle;
      const rawEnergy = energyRef.current;
      const energyLerp = Math.min(1, dt * (rawEnergy > smoothEnergy ? 18 : 7.5));
      smoothEnergy += (rawEnergy - smoothEnergy) * energyLerp;

      if (!reducedMotion) {
        simTime += dt;
        const speedMult = 1 + smoothEnergy * 0.9;
        angleY += p.rotY * speedMult * dt;
        const targetTilt =
          curMode === "speaking"
            ? Math.sin(simTime * 1.65) * 0.24
            : curMode === "listening"
              ? Math.sin(simTime * 0.9) * 0.1
              : 0;
        angleX += (p.rotX + targetTilt) * dt;
      }

      const cx = curSize * 0.5;
      const cy = curSize * 0.5;
      const baseRadius = curSize * (curSize < 48 ? 0.31 : 0.295);
      const fov = 3.1;

      const sinY = Math.sin(angleY);
      const cosY = Math.cos(angleY);
      const sinX = Math.sin(angleX);
      const cosX = Math.cos(angleX);

      // Update & draw acoustic shockwave pulses
      if (!reducedMotion) {
        pulseTimer += dt;
        const peakTriggered =
          rawEnergy > 0.38 && rawEnergy - prevEnergyPeak > 0.12 && shockwaves[0].progress > 0.22;
        prevEnergyPeak = rawEnergy;

        if (peakTriggered) {
          triggerShockwave(rawEnergy);
          pulseTimer = 0;
        } else if (
          pulseTimer >= p.pulseInterval &&
          (curMode === "awake" || curMode === "booting" || curMode === "speaking" || rawEnergy > 0.16)
        ) {
          triggerShockwave(Math.max(0.28, smoothEnergy));
          pulseTimer = 0;
        }
      }

      ctx.save();
      ctx.globalCompositeOperation = "lighter";

      // Inner warm radial plasma core glow
      const coreGlowRadius = baseRadius * (1.28 + smoothEnergy * 0.44 + p.coreBoost * 0.28);
      const coreGrad = ctx.createRadialGradient(cx, cy, baseRadius * 0.04, cx, cy, coreGlowRadius);
      const hotAlpha = Math.min(0.95, 0.46 + smoothEnergy * 0.36 + p.coreBoost * 0.32);
      coreGrad.addColorStop(0, `rgba(255, 243, 204, ${hotAlpha.toFixed(3)})`);
      coreGrad.addColorStop(0.26, `rgba(255, 198, 92, ${(hotAlpha * 0.68).toFixed(3)})`);
      coreGrad.addColorStop(0.58, `rgba(255, 122, 0, ${(hotAlpha * 0.28).toFixed(3)})`);
      coreGrad.addColorStop(1, "rgba(255, 109, 0, 0)");
      ctx.fillStyle = coreGrad;
      ctx.beginPath();
      ctx.arc(cx, cy, coreGlowRadius, 0, Math.PI * 2);
      ctx.fill();

      // Secondary inner solar disc for unmistakable Stark core presence
      const discR = baseRadius * (0.34 + smoothEnergy * 0.12 + (reducedMotion ? 0 : Math.sin(simTime * 3.8) * 0.025));
      const discGrad = ctx.createRadialGradient(cx, cy, 0, cx, cy, discR);
      discGrad.addColorStop(0, "rgba(255, 250, 224, 0.88)");
      discGrad.addColorStop(0.55, "rgba(255, 178, 56, 0.42)");
      discGrad.addColorStop(1, "rgba(255, 109, 0, 0)");
      ctx.fillStyle = discGrad;
      ctx.beginPath();
      ctx.arc(cx, cy, discR, 0, Math.PI * 2);
      ctx.fill();

      // Acoustic shockwave rings radiating outward
      for (let w = 0; w < shockwaves.length; w++) {
        const wave = shockwaves[w];
        if (wave.progress >= 1 || wave.alpha <= 0.01) continue;
        if (!reducedMotion) {
          wave.progress += wave.speed * dt;
        }
        if (wave.progress >= 1) {
          wave.progress = 1;
          wave.alpha = 0;
          continue;
        }
        const eased = 1 - Math.pow(1 - wave.progress, 2.2);
        const r = baseRadius * (0.48 + eased * 1.18);
        const a = wave.alpha * (1 - wave.progress) * (1 - wave.progress);
        ctx.strokeStyle =
          w === 0
            ? `rgba(255, 209, 102, ${a.toFixed(3)})`
            : `rgba(255, 132, 0, ${(a * 0.85).toFixed(3)})`;
        ctx.lineWidth = Math.max(0.75, (curSize / 156) * (1.8 - wave.progress * 1.1));
        ctx.beginPath();
        ctx.arc(cx, cy, r, 0, Math.PI * 2);
        ctx.stroke();
      }

      // Project Fibonacci sphere points with spherical harmonic audio ripples
      const modeWaveBias =
        curMode === "speaking" || curMode === "listening"
          ? Math.max(smoothEnergy, 0.14)
          : curMode === "awake" || curMode === "processing" || curMode === "booting"
            ? Math.max(smoothEnergy, 0.18)
            : smoothEnergy;

      for (let i = 0; i < POINT_COUNT; i++) {
        const pt = SPHERE_POINTS[i];
        const ripple =
          modeWaveBias > 0.005
            ? Math.sin(pt.theta * 3 + simTime * p.waveSpeed) *
                Math.cos(pt.phi * 2 - simTime * (p.waveSpeed * 0.58)) *
                p.waveAmp *
                modeWaveBias +
              Math.sin(pt.phase + simTime * 2.4) * 0.025 * (0.35 + modeWaveBias)
            : 0;

        const disp = 1 + ripple;
        const x0 = pt.x * disp;
        const y0 = pt.y * disp;
        const z0 = pt.z * disp;

        // Rotate Y then X
        const x1 = x0 * cosY - z0 * sinY;
        const z1 = x0 * sinY + z0 * cosY;
        const y2 = y0 * cosX - z1 * sinX;
        const z2 = y0 * sinX + z1 * cosX;

        const persp = fov / (fov - z2 * 0.72);
        projX[i] = cx + x1 * baseRadius * persp;
        projY[i] = cy + y2 * baseRadius * persp;
        projZ[i] = z2;
        projScale[i] = persp;
      }

      // Depth-sort edges (back to front) via lightweight insertion sort
      for (let i = 0; i < EDGE_COUNT; i++) {
        const e = SPHERE_EDGES[i];
        edgeDepth[i] = (projZ[e.a] + projZ[e.b]) * 0.5;
        edgeOrder[i] = i;
      }
      for (let i = 1; i < EDGE_COUNT; i++) {
        const key = edgeOrder[i];
        const keyD = edgeDepth[key];
        let j = i - 1;
        while (j >= 0 && edgeDepth[edgeOrder[j]] > keyD) {
          edgeOrder[j + 1] = edgeOrder[j];
          j--;
        }
        edgeOrder[j + 1] = key;
      }

      const lineScale = Math.max(0.55, curSize / 156);
      for (let i = 0; i < EDGE_COUNT; i++) {
        const eIdx = edgeOrder[i];
        const e = SPHERE_EDGES[eIdx];
        const depthNorm = Math.max(0, Math.min(1, (edgeDepth[eIdx] + 1.05) / 2.1));
        const boost = 1 + smoothEnergy * 0.55;

        let alpha: number;
        if (e.shell === 0) {
          alpha = (0.11 + depthNorm * 0.34) * boost;
          ctx.strokeStyle = depthNorm > 0.62 ? "#ffd166" : "#ff9e2c";
          ctx.lineWidth = (0.68 + depthNorm * 0.45) * lineScale;
        } else if (e.shell === 2) {
          alpha = (0.06 + depthNorm * 0.2) * boost;
          ctx.strokeStyle = "#ff6d00";
          ctx.lineWidth = 0.58 * lineScale;
        } else {
          alpha = (0.14 + depthNorm * 0.44) * boost;
          ctx.strokeStyle = depthNorm > 0.68 ? "#ffd166" : depthNorm > 0.36 ? "#ff9e2c" : "#ff6d00";
          ctx.lineWidth = (0.62 + depthNorm * 0.68) * lineScale;
        }

        ctx.globalAlpha = Math.min(0.95, alpha);
        ctx.beginPath();
        ctx.moveTo(projX[e.a], projY[e.a]);
        ctx.lineTo(projX[e.b], projY[e.b]);
        ctx.stroke();
      }

      // Depth-sort points (back to front)
      for (let i = 1; i < POINT_COUNT; i++) {
        const key = pointOrder[i];
        const keyZ = projZ[key];
        let j = i - 1;
        while (j >= 0 && projZ[pointOrder[j]] > keyZ) {
          pointOrder[j + 1] = pointOrder[j];
          j--;
        }
        pointOrder[j + 1] = key;
      }

      const nodeScale = Math.max(0.55, curSize / 156);
      for (let i = 0; i < POINT_COUNT; i++) {
        const idx = pointOrder[i];
        const pt = SPHERE_POINTS[idx];
        const x = projX[idx];
        const y = projY[idx];
        const depthNorm = Math.max(0, Math.min(1, (projZ[idx] + 1.05) / 2.1));
        const pulse = 1 + smoothEnergy * 0.55;
        const r = (pt.shell === 0 ? 1.15 : 1.45) * (0.68 + depthNorm * 0.85) * nodeScale * projScale[idx] * (0.9 + smoothEnergy * 0.32);

        // Soft warm outer halo for synaptic node
        ctx.globalAlpha = Math.min(0.9, (0.14 + depthNorm * 0.42) * pulse);
        ctx.fillStyle = depthNorm > 0.55 ? "#ff9e2c" : "#ff6d00";
        ctx.beginPath();
        ctx.arc(x, y, r * 2.15, 0, Math.PI * 2);
        ctx.fill();

        // Crisp hot-core pinpoint
        ctx.globalAlpha = Math.min(1, (0.34 + depthNorm * 0.66) * pulse);
        ctx.fillStyle = depthNorm > 0.5 ? "#fff3cc" : "#ffd166";
        ctx.beginPath();
        ctx.arc(x, y, Math.max(0.55, r * 0.78), 0, Math.PI * 2);
        ctx.fill();
      }

      ctx.restore();
    };

    const tick = (ts: number) => {
      if (disposed) return;
      const dt = lastTs ? Math.min(0.05, Math.max(0.001, (ts - lastTs) / 1000)) : 1 / 60;
      lastTs = ts;
      drawFrame(dt);
      if (!reducedMotion && typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
        rafId = window.requestAnimationFrame(tick);
      }
    };

    drawFrame(1 / 60);
    if (!reducedMotion && typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
      rafId = window.requestAnimationFrame(tick);
    }

    return () => {
      disposed = true;
      if (rafId && typeof window !== "undefined" && typeof window.cancelAnimationFrame === "function") {
        window.cancelAnimationFrame(rafId);
      }
    };
  }, []);

  const bloomScale = profile.bloomScale + clampedEnergy * 0.14;
  const bloomOpacity = Math.min(1, profile.bloomAlpha + clampedEnergy * 0.25);
  const label = ariaLabel || title || DEFAULT_ARIA_LABELS[mode] || "J.A.R.V.I.S.";
  const isButton = interactive || (Boolean(onClick) && interactive !== false);

  const sharedStyle: React.CSSProperties = {
    width: safeSize,
    height: safeSize,
  };

  const innerContent = (
    <>
      {/* 1. Volumetric warm amber ambient bloom */}
      <span
        aria-hidden="true"
        className="jarvis-holo-bloom-pulse"
        style={{
          position: "absolute",
          inset: isCompact ? "-18%" : "-12%",
          borderRadius: "9999px",
          pointerEvents: "none",
          background:
            "radial-gradient(circle, rgba(255, 196, 86, 0.28) 0%, rgba(255, 145, 0, 0.22) 34%, rgba(255, 184, 77, 0.08) 62%, rgba(255, 145, 0, 0) 78%)",
          transform: `scale(${bloomScale.toFixed(3)})`,
          opacity: bloomOpacity,
          transition: "transform 160ms ease-out, opacity 160ms ease-out",
        }}
      />

      {/* 2. Precision counter-rotating SVG holographic HUD telemetry rings */}
      <svg
        aria-hidden="true"
        viewBox="0 0 200 200"
        width={safeSize}
        height={safeSize}
        className={mode === "booting" ? "jarvis-holo-boot-lock" : undefined}
        style={{
          position: "absolute",
          inset: 0,
          overflow: "visible",
          pointerEvents: "none",
          opacity: profile.ringOpacity,
          filter: isCompact ? undefined : "drop-shadow(0 0 4px rgba(255, 145, 0, 0.45))",
        }}
      >
        {/* Outer segmented reticle + 24 radial ticks (CW) */}
        <g
          className="jarvis-holo-ring-cw"
          style={{ ["--jarvis-dur" as string]: `${profile.ringOuterDur}s` }}
        >
          <circle
            cx="100"
            cy="100"
            r="92"
            fill="none"
            stroke="#ffb347"
            strokeWidth={isCompact ? 2.4 : 1.2}
            strokeOpacity="0.46"
            strokeDasharray="68 18 28 16 112 22 44 18"
          />
          {!isCompact && (
            <g>
              {HUD_TICKS.map((t, i) => (
                <line
                  key={i}
                  x1={t.x1}
                  y1={t.y1}
                  x2={t.x2}
                  y2={t.y2}
                  stroke={t.major ? "#ffd98e" : "#ffb347"}
                  strokeWidth={t.major ? 1.6 : t.medium ? 1.15 : 0.75}
                  strokeOpacity={t.major ? 0.92 : t.medium ? 0.65 : 0.36}
                  strokeLinecap="round"
                />
              ))}
            </g>
          )}
          {/* Two opposite orbital diamonds on outer ring */}
          <polygon points="100,4 103.5,8 100,12 96.5,8" fill="#ffd98e" fillOpacity="0.92" />
          <polygon points="100,188 103.5,192 100,196 96.5,192" fill="#ff7a00" fillOpacity="0.88" />
        </g>

        {/* Middle dual-sweep telemetry arcs + 4 cardinal orbital nodes (CCW) */}
        <g
          className="jarvis-holo-ring-ccw"
          style={{ ["--jarvis-dur" as string]: `${profile.ringMidDur}s` }}
        >
          <circle
            cx="100"
            cy="100"
            r="81"
            fill="none"
            stroke="#ff7a00"
            strokeWidth={isCompact ? 2.8 : 2.1}
            strokeOpacity="0.72"
            strokeDasharray="96 58 64 56 122 112"
            strokeLinecap="round"
          />
          <circle
            cx="100"
            cy="100"
            r="77.5"
            fill="none"
            stroke="#ffd98e"
            strokeWidth={isCompact ? 1.4 : 0.75}
            strokeOpacity="0.4"
            strokeDasharray="16 14"
          />
          <polygon points="181,96.8 184.2,100 181,103.2 177.8,100" fill="#ffd98e" fillOpacity="0.95" />
          <polygon points="19,96.8 22.2,100 19,103.2 15.8,100" fill="#ffd98e" fillOpacity="0.95" />
          {!isCompact && (
            <>
              <circle cx="100" cy="19" r="1.9" fill="#ffb347" fillOpacity="0.9" />
              <circle cx="100" cy="181" r="1.9" fill="#ffb347" fillOpacity="0.9" />
            </>
          )}
        </g>

        {/* Inner precision calibration reticle (CW) */}
        <g
          className="jarvis-holo-ring-cw"
          style={{ ["--jarvis-dur" as string]: `${profile.ringInnerDur}s` }}
        >
          <circle
            cx="100"
            cy="100"
            r="69"
            fill="none"
            stroke="#ffd98e"
            strokeWidth={isCompact ? 2 : 1.05}
            strokeOpacity="0.62"
            strokeDasharray="46 28 18 22 72 34 38 26"
            strokeLinecap="round"
          />
          <circle
            cx="100"
            cy="100"
            r="63.5"
            fill="none"
            stroke="#ff7a00"
            strokeWidth={isCompact ? 1.1 : 0.65}
            strokeOpacity="0.32"
            strokeDasharray="6 10"
          />
        </g>
      </svg>

      {/* 3. 60fps HiDPI 3D Fibonacci geodesic holographic matrix */}
      <canvas
        ref={canvasRef}
        aria-hidden="true"
        className={mode === "booting" ? "jarvis-holo-boot-lock" : undefined}
        style={{
          position: "relative",
          width: safeSize,
          height: safeSize,
          display: "block",
          pointerEvents: "none",
        }}
      />
    </>
  );

  const rootClassName = [
    "jarvis-holo-orb-root",
    isButton ? "jarvis-holo-orb-root--interactive" : "",
    className,
  ]
    .filter(Boolean)
    .join(" ");

  if (isButton) {
    return (
      <button
        type="button"
        data-testid="jarvis-holo-orb"
        data-mode={mode}
        aria-label={label}
        title={title}
        onClick={onClick}
        className={rootClassName}
        style={sharedStyle}
      >
        {innerContent}
      </button>
    );
  }

  return (
    <div
      data-testid="jarvis-holo-orb"
      data-mode={mode}
      role={ariaLabel ? "img" : undefined}
      aria-label={ariaLabel}
      title={title}
      className={rootClassName}
      style={sharedStyle}
    >
      {innerContent}
    </div>
  );
};

export default JarvisHoloOrb;
