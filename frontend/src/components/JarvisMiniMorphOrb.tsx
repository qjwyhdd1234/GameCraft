import React, { useEffect, useRef } from "react";
import { getLumenProfile, type LumenFormId } from "./lumen/profiles";

export type JarvisMorphState =
  | "idle"
  | "thinking"
  | "reading"
  | "editing"
  | "building"
  | "verifying"
  | "running"
  | "listening"
  | "speaking"
  | "reconnecting"
  | "attention"
  | "done";

export interface JarvisMiniMorphOrbProps {
  state?: JarvisMorphState;
  energy?: number; // 0..1 audio or activity impulse
  connected?: boolean;
  size?: number;
  className?: string;
  testId?: string;
}

type Vec3 = [number, number, number];
type Edge = [number, number];

interface GeometryShape {
  verts: Vec3[];
  edges: Edge[];
}

function norm3(v: Vec3): Vec3 {
  const l = Math.hypot(v[0], v[1], v[2]) || 1;
  return [v[0] / l, v[1] / l, v[2] / l];
}

function buildPolyhedron(rawVerts: Vec3[], edges: Edge[]): GeometryShape {
  return { verts: rawVerts.map(norm3), edges };
}

const SHAPE_OCTAHEDRON = buildPolyhedron(
  [
    [1, 0, 0],
    [-1, 0, 0],
    [0, 1, 0],
    [0, -1, 0],
    [0, 0, 1],
    [0, 0, -1],
  ],
  [
    [0, 2], [0, 3], [0, 4], [0, 5],
    [1, 2], [1, 3], [1, 4], [1, 5],
    [2, 4], [4, 3], [3, 5], [5, 2],
  ]
);

const SHAPE_CUBE = buildPolyhedron(
  [
    [-1, -1, -1], [1, -1, -1], [1, 1, -1], [-1, 1, -1],
    [-1, -1, 1], [1, -1, 1], [1, 1, 1], [-1, 1, 1],
  ],
  [
    [0, 1], [1, 2], [2, 3], [3, 0],
    [4, 5], [5, 6], [6, 7], [7, 4],
    [0, 4], [1, 5], [2, 6], [3, 7],
  ]
);

const SHAPE_TETRAHEDRON = buildPolyhedron(
  [
    [1, 1, 1],
    [1, -1, -1],
    [-1, 1, -1],
    [-1, -1, 1],
  ],
  [
    [0, 1], [0, 2], [0, 3],
    [1, 2], [2, 3], [3, 1],
  ]
);

interface MiniMotionSpec {
  rotX: number;
  rotY: number;
  rotZ: number;
  pulseFreq: number;
  pulseAmp: number;
  coreRadius: number;
  ringSpeed: number;
  sparkCount: number;
}

const MINI_MOTION: Record<LumenFormId, MiniMotionSpec> = {
  core: { rotX: 0.32, rotY: 0.58, rotZ: 0.12, pulseFreq: 1.5, pulseAmp: 0.04, coreRadius: 0.28, ringSpeed: 0.72, sparkCount: 4 },
  ignition: { rotX: 1.2, rotY: 1.8, rotZ: 0.7, pulseFreq: 3.4, pulseAmp: 0.1, coreRadius: 0.32, ringSpeed: 2.1, sparkCount: 8 },
  galaxy: { rotX: 0.55, rotY: 1.45, rotZ: 0.35, pulseFreq: 3.0, pulseAmp: 0.09, coreRadius: 0.3, ringSpeed: 1.75, sparkCount: 7 },
  antenna: { rotX: 0.45, rotY: 1.25, rotZ: 0.22, pulseFreq: 2.4, pulseAmp: 0.06, coreRadius: 0.25, ringSpeed: 2.2, sparkCount: 5 },
  lattice: { rotX: 1.32, rotY: 1.82, rotZ: 0.88, pulseFreq: 3.6, pulseAmp: 0.1, coreRadius: 0.32, ringSpeed: 2.3, sparkCount: 8 },
  terrain: { rotX: 0.6, rotY: 1.15, rotZ: 0.2, pulseFreq: 2.8, pulseAmp: 0.08, coreRadius: 0.27, ringSpeed: 1.8, sparkCount: 6 },
  reticle: { rotX: 0.48, rotY: 1.25, rotZ: 0.3, pulseFreq: 2.6, pulseAmp: 0.07, coreRadius: 0.28, ringSpeed: 1.85, sparkCount: 6 },
  turbine: { rotX: 0.9, rotY: 2.3, rotZ: 2.2, pulseFreq: 4.3, pulseAmp: 0.1, coreRadius: 0.31, ringSpeed: 3.1, sparkCount: 8 },
  flux: { rotX: 0.78, rotY: 1.35, rotZ: 0.42, pulseFreq: 3.6, pulseAmp: 0.14, coreRadius: 0.34, ringSpeed: 1.85, sparkCount: 8 },
  reconnect: { rotX: 0.48, rotY: 0.92, rotZ: 0.2, pulseFreq: 2.5, pulseAmp: 0.09, coreRadius: 0.24, ringSpeed: 1.35, sparkCount: 4 },
  alert: { rotX: 1.2, rotY: 1.95, rotZ: 0.75, pulseFreq: 4.9, pulseAmp: 0.14, coreRadius: 0.33, ringSpeed: 2.5, sparkCount: 6 },
  bloom: { rotX: 0.42, rotY: 0.9, rotZ: 0.22, pulseFreq: 2.2, pulseAmp: 0.12, coreRadius: 0.36, ringSpeed: 1.45, sparkCount: 10 },
};

function rotPoint(v: Vec3, ax: number, ay: number, az: number): Vec3 {
  let [x, y, z] = v;
  const cx = Math.cos(ax), sx = Math.sin(ax);
  const y1 = y * cx - z * sx;
  const z1 = y * sx + z * cx;
  y = y1;
  z = z1;

  const cy = Math.cos(ay), sy = Math.sin(ay);
  const x2 = x * cy + z * sy;
  const z2 = -x * sy + z * cy;
  x = x2;
  z = z2;

  const cz = Math.cos(az), sz = Math.sin(az);
  return [x * cz - y * sz, x * sz + y * cz, z];
}

function rgba(rgb: [number, number, number], a: number, darkenLight = false): string {
  const k = darkenLight ? 0.78 : 1;
  return `rgba(${Math.round(rgb[0] * k)},${Math.round(rgb[1] * k)},${Math.round(rgb[2] * k)},${Math.max(
    0,
    Math.min(1, a)
  ).toFixed(3)})`;
}

export const JarvisMiniMorphOrb: React.FC<JarvisMiniMorphOrbProps> = ({
  state = "idle",
  energy = 0,
  connected = false,
  size = 20,
  className = "",
  testId = "jarvis-island-orb",
}) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const stateRef = useRef<JarvisMorphState>(state);
  const energyRef = useRef<number>(energy);
  const connectedRef = useRef<boolean>(connected);

  stateRef.current = state;
  energyRef.current = Math.max(0, Math.min(1, Number.isFinite(energy) ? energy : 0));
  connectedRef.current = connected;

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    let ctx: CanvasRenderingContext2D | null = null;
    try {
      ctx = canvas.getContext("2d");
    } catch {
      ctx = null;
    }
    if (!ctx) return;

    const dpr = Math.min(typeof window !== "undefined" ? window.devicePixelRatio || 1 : 1, 2);
    canvas.width = Math.round(size * dpr);
    canvas.height = Math.round(size * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const reducedMotion =
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    let rafId = 0;
    let lastTs = 0;
    let elapsed = 0;
    let angleX = 0.4;
    let angleY = 0.2;
    let angleZ = 0;
    let pausedHidden = typeof document !== "undefined" && document.hidden;

    const initProf = getLumenProfile(stateRef.current);
    const curPrimary: [number, number, number] = [...initProf.primaryRgb];
    const curAccent: [number, number, number] = [...initProf.accentRgb];
    let curCore = MINI_MOTION[initProf.formId].coreRadius;
    let smoothEnergy = energyRef.current;
    let doneBloomStart = -1;
    let prevState = stateRef.current;
    let transitionFlash = 0;

    const drawWireframe = (
      shape: GeometryShape,
      cx: number,
      cy: number,
      rad: number,
      ax: number,
      ay: number,
      az: number,
      color: [number, number, number],
      lineWidth: number,
      alpha: number,
      isLight: boolean
    ) => {
      const projected = shape.verts.map((v) => {
        const rv = rotPoint(v, ax, ay, az);
        const persp = 2.6 / (2.6 - rv[2] * 0.55);
        return [cx + rv[0] * rad * persp, cy + rv[1] * rad * persp, rv[2]] as const;
      });
      ctx!.lineWidth = lineWidth;
      ctx!.lineCap = "round";
      for (const [i, j] of shape.edges) {
        const p1 = projected[i];
        const p2 = projected[j];
        const depth = (p1[2] + p2[2]) * 0.5;
        const depthAlpha = alpha * (0.45 + 0.55 * Math.max(0, Math.min(1, (depth + 1) * 0.5)));
        ctx!.strokeStyle = rgba(color, depthAlpha, isLight);
        ctx!.beginPath();
        ctx!.moveTo(p1[0], p1[1]);
        ctx!.lineTo(p2[0], p2[1]);
        ctx!.stroke();
      }
      for (const p of projected) {
        const depth = (p[2] + 1) * 0.5;
        if (depth > 0.35) {
          ctx!.fillStyle = rgba(curAccent, 0.4 + depth * 0.55, isLight);
          ctx!.beginPath();
          ctx!.arc(p[0], p[1], Math.max(0.55, size * 0.032), 0, Math.PI * 2);
          ctx!.fill();
        }
      }
    };

    const renderFrame = (ts: number) => {
      rafId = 0;
      if (pausedHidden) return;
      const dt = lastTs ? Math.min(0.05, (ts - lastTs) / 1000) : 1 / 60;
      lastTs = ts;
      if (!reducedMotion) elapsed += dt;

      const isLight =
        typeof document !== "undefined" && document.documentElement.getAttribute("data-theme") === "light";

      const targetState = stateRef.current;
      if (targetState !== prevState) {
        transitionFlash = 1;
        if (targetState === "done") doneBloomStart = elapsed;
        prevState = targetState;
      }
      if (transitionFlash > 0) {
        transitionFlash = Math.max(0, transitionFlash - dt * 2.8);
      }

      const lumenProf = getLumenProfile(targetState);
      const motion = MINI_MOTION[lumenProf.formId] || MINI_MOTION.core;
      const k = Math.min(1, dt * 6.8);
      for (let i = 0; i < 3; i++) {
        curPrimary[i] += (lumenProf.primaryRgb[i] - curPrimary[i]) * k;
        curAccent[i] += (lumenProf.accentRgb[i] - curAccent[i]) * k;
      }
      curCore += (motion.coreRadius - curCore) * k;
      smoothEnergy += (energyRef.current - smoothEnergy) * Math.min(1, dt * 10);

      const speedBoost = 1 + smoothEnergy * 1.1;
      if (!reducedMotion) {
        angleX += motion.rotX * speedBoost * dt;
        angleY += motion.rotY * speedBoost * dt;
        angleZ += motion.rotZ * speedBoost * dt;
      }

      ctx!.clearRect(0, 0, size, size);
      const cx = size / 2;
      const cy = size / 2;
      const baseR = size * 0.43;
      const breath = 1 + Math.sin(elapsed * motion.pulseFreq) * motion.pulseAmp + smoothEnergy * 0.09;
      const r = baseR * breath;

      // 1. Ambient holographic halo (with subtle contrast backing on light frosted glass)
      const halo = ctx!.createRadialGradient(cx, cy, 0, cx, cy, size * 0.52);
      if (isLight) {
        halo.addColorStop(0, rgba(curPrimary, 0.72, true));
        halo.addColorStop(0.42, rgba(curPrimary, 0.34, true));
        halo.addColorStop(0.78, rgba(curPrimary, 0.1, true));
        halo.addColorStop(1, rgba(curPrimary, 0));
      } else {
        halo.addColorStop(0, rgba(curAccent, 0.9));
        halo.addColorStop(0.32, rgba(curPrimary, 0.52));
        halo.addColorStop(0.72, rgba(curPrimary, 0.14));
        halo.addColorStop(1, rgba(curPrimary, 0));
      }
      ctx!.fillStyle = halo;
      ctx!.beginPath();
      ctx!.arc(cx, cy, size * 0.52, 0, Math.PI * 2);
      ctx!.fill();

      // 2. Lumen-synchronized silhouette morphology
      const form = lumenProf.formId;
      if (form === "core" || form === "ignition") {
        // 环流光核: classic J.A.R.V.I.S. amber concentric copper-gold orbital belts
        for (let ringIdx = 0; ringIdx < 3; ringIdx++) {
          ctx!.save();
          ctx!.translate(cx, cy);
          ctx!.rotate(angleY * (ringIdx === 0 ? 0.65 : ringIdx === 1 ? -0.92 : 0.42) + (ringIdx * Math.PI) / 3);
          const ry = r * (0.4 + ringIdx * 0.22);
          ctx!.strokeStyle = rgba(
            ringIdx === 2 && connectedRef.current ? [72, 224, 178] : curPrimary,
            ringIdx === 0 ? 0.85 : 0.58,
            isLight
          );
          ctx!.lineWidth = Math.max(0.9, size * 0.048);
          ctx!.beginPath();
          ctx!.ellipse(0, 0, r * (0.95 - ringIdx * 0.08), ry, 0, 0, Math.PI * 2);
          ctx!.stroke();
          ctx!.restore();
        }
      } else if (form === "galaxy") {
        // 引力星旋: 4-arm luminous logarithmic spiral galaxy vortex
        for (let arm = 0; arm < 4; arm++) {
          const baseA = angleY * 1.15 + (arm * Math.PI) / 2;
          ctx!.strokeStyle = rgba(arm % 2 === 0 ? curPrimary : curAccent, 0.88, isLight);
          ctx!.lineWidth = Math.max(0.85, size * 0.044);
          ctx!.beginPath();
          for (let step = 0; step <= 10; step++) {
            const u = step / 10;
            const rr = r * (0.18 + u * 0.84);
            const theta = baseA + u * 1.85;
            const px = cx + Math.cos(theta) * rr;
            const py = cy + Math.sin(theta) * rr * 0.78;
            if (step === 0) ctx!.moveTo(px, py);
            else ctx!.lineTo(px, py);
          }
          ctx!.stroke();
        }
      } else if (form === "antenna") {
        // 深空天线: ice-cyan parabolic radar dish sweep
        const sweep = elapsed * motion.ringSpeed;
        ctx!.strokeStyle = rgba(curPrimary, 0.56, isLight);
        ctx!.lineWidth = Math.max(0.8, size * 0.044);
        ctx!.beginPath();
        ctx!.arc(cx, cy, r * 0.96, 0, Math.PI * 2);
        ctx!.stroke();
        ctx!.strokeStyle = rgba(curAccent, 0.62, isLight);
        ctx!.beginPath();
        ctx!.arc(cx, cy, r * 0.58, sweep, sweep + Math.PI * 1.3);
        ctx!.stroke();
        ctx!.fillStyle = rgba(curPrimary, 0.34, isLight);
        ctx!.beginPath();
        ctx!.moveTo(cx, cy);
        ctx!.arc(cx, cy, r * 0.94, sweep, sweep + 0.85);
        ctx!.closePath();
        ctx!.fill();
      } else if (form === "lattice") {
        // 分形晶格: nested counter-rotating golden cube lattice
        const blend = 0.5 + 0.5 * Math.sin(elapsed * 2.4);
        drawWireframe(SHAPE_CUBE, cx, cy, r * (0.96 - blend * 0.1), angleX, angleY, angleZ, curPrimary, Math.max(0.9, size * 0.048), 0.95, isLight);
        drawWireframe(SHAPE_OCTAHEDRON, cx, cy, r * (0.55 + blend * 0.2), -angleY * 0.9, angleX, -angleZ, curAccent, Math.max(0.75, size * 0.038), 0.72, isLight);
      } else if (form === "terrain") {
        // 山海测绘: isometric diamond grid base + rising blueprint contour peaks
        ctx!.strokeStyle = rgba(curPrimary, 0.86, isLight);
        ctx!.lineWidth = Math.max(0.85, size * 0.044);
        ctx!.beginPath();
        ctx!.moveTo(cx, cy - r * 0.1);
        ctx!.lineTo(cx + r * 0.94, cy + r * 0.38);
        ctx!.lineTo(cx, cy + r * 0.86);
        ctx!.lineTo(cx - r * 0.94, cy + r * 0.38);
        ctx!.closePath();
        ctx!.stroke();
        // Topographic elevation peaks pulsing with build energy
        const lift = 0.78 + 0.18 * Math.sin(elapsed * 3.1);
        ctx!.strokeStyle = rgba(curAccent, 0.92, isLight);
        ctx!.beginPath();
        ctx!.moveTo(cx - r * 0.72, cy + r * 0.32);
        ctx!.lineTo(cx - r * 0.18, cy - r * 0.68 * lift);
        ctx!.lineTo(cx + r * 0.18, cy + r * 0.05);
        ctx!.lineTo(cx + r * 0.44, cy - r * 0.42 * lift);
        ctx!.lineTo(cx + r * 0.72, cy + r * 0.32);
        ctx!.stroke();
      } else if (form === "reticle") {
        // 精密准星: emerald hexagon optical reticle + sweeping horizontal laser scan bar
        const sides = 6;
        ctx!.strokeStyle = rgba(curPrimary, 0.92, isLight);
        ctx!.lineWidth = Math.max(0.95, size * 0.05);
        ctx!.beginPath();
        for (let i = 0; i <= sides; i++) {
          const a = (i * Math.PI * 2) / sides + angleY * 0.42;
          const px = cx + Math.cos(a) * r * 0.95;
          const py = cy + Math.sin(a) * r * 0.95;
          if (i === 0) ctx!.moveTo(px, py);
          else ctx!.lineTo(px, py);
        }
        ctx!.stroke();
        // Vertical laser verification sweep
        const scanY = cy + Math.sin(elapsed * 2.6) * r * 0.62;
        ctx!.strokeStyle = rgba(curAccent, 0.92, isLight);
        ctx!.lineWidth = Math.max(0.85, size * 0.044);
        ctx!.beginPath();
        ctx!.moveTo(cx - r * 0.68, scanY);
        ctx!.lineTo(cx + r * 0.68, scanY);
        ctx!.stroke();
      } else if (form === "turbine") {
        // 涡扇引擎: high-speed multi-blade turbofan rotor inside outer casing
        ctx!.strokeStyle = rgba(curPrimary, 0.85, isLight);
        ctx!.lineWidth = Math.max(0.9, size * 0.048);
        ctx!.beginPath();
        ctx!.arc(cx, cy, r * 0.96, 0, Math.PI * 2);
        ctx!.stroke();
        const blades = 6;
        ctx!.strokeStyle = rgba(curAccent, 0.92, isLight);
        ctx!.lineWidth = Math.max(0.85, size * 0.046);
        for (let b = 0; b < blades; b++) {
          const a = angleZ * 1.45 + (b * Math.PI * 2) / blades;
          ctx!.beginPath();
          ctx!.moveTo(cx + Math.cos(a) * r * 0.24, cy + Math.sin(a) * r * 0.24);
          ctx!.quadraticCurveTo(
            cx + Math.cos(a + 0.42) * r * 0.62,
            cy + Math.sin(a + 0.42) * r * 0.62,
            cx + Math.cos(a + 0.16) * r * 0.9,
            cy + Math.sin(a + 0.16) * r * 0.9
          );
          ctx!.stroke();
        }
      } else if (form === "flux") {
        // 磁力涡环 / 声纹辐射: directional acoustic waves (listening inward vs speaking outward)
        const inward = lumenProf.voiceDir < 0;
        const pts = 24;
        const amp = 0.09 + smoothEnergy * 0.24;
        for (let layer = 0; layer < 2; layer++) {
          const phaseDir = inward ? -1 : 1;
          ctx!.strokeStyle = rgba(layer === 0 ? curPrimary : curAccent, layer === 0 ? 0.92 : 0.68, isLight);
          ctx!.lineWidth = Math.max(0.88, size * (layer === 0 ? 0.048 : 0.038));
          ctx!.beginPath();
          for (let i = 0; i <= pts; i++) {
            const theta = (i / pts) * Math.PI * 2;
            const harmonic =
              Math.sin(theta * (layer === 0 ? 4 : 6) + phaseDir * elapsed * (layer === 0 ? 6.8 : -5.4)) * amp +
              Math.cos(theta * 3 - phaseDir * elapsed * 4.2) * (amp * 0.45);
            const rr = r * (layer === 0 ? 0.88 : 0.62) * (1 + harmonic);
            const px = cx + Math.cos(theta) * rr;
            const py = cy + Math.sin(theta) * rr;
            if (i === 0) ctx!.moveTo(px, py);
            else ctx!.lineTo(px, py);
          }
          ctx!.closePath();
          ctx!.stroke();
        }
      } else if (form === "reconnect") {
        // 断链寻址: 3 cleanly severed arcs rotating & pulsing to re-establish lock
        const spin = elapsed * motion.ringSpeed;
        ctx!.lineWidth = Math.max(1.0, size * 0.052);
        ctx!.lineCap = "round";
        for (let seg = 0; seg < 3; seg++) {
          const start = spin + (seg * Math.PI * 2) / 3;
          ctx!.strokeStyle = rgba(seg === 0 ? curAccent : curPrimary, 0.88, isLight);
          ctx!.beginPath();
          ctx!.arc(cx, cy, r * 0.93, start, start + Math.PI * 0.42);
          ctx!.stroke();
        }
      } else if (form === "alert") {
        // 警戒棱镜: sharp crimson-orange tetrahedron prism + urgent expanding hazard ring
        drawWireframe(SHAPE_TETRAHEDRON, cx, cy, r * 0.98, angleX, angleY, angleZ, curPrimary, Math.max(0.95, size * 0.052), 0.96, isLight);
        const pulsePhase = (elapsed * 1.5) % 1;
        const pulseR = r * (0.62 + pulsePhase * 0.46);
        ctx!.strokeStyle = rgba(curAccent, (1 - pulsePhase) * 0.82, isLight);
        ctx!.lineWidth = Math.max(0.8, size * 0.042);
        ctx!.beginPath();
        ctx!.arc(cx, cy, pulseR, 0, Math.PI * 2);
        ctx!.stroke();
      } else if (form === "bloom") {
        // 完成收束: radiant emerald-gold expanding halo + octahedron lock
        const age = doneBloomStart >= 0 ? Math.min(1, (elapsed - doneBloomStart) / 1.2) : 0.4;
        const ringR = r * (0.52 + age * 0.56);
        ctx!.strokeStyle = rgba(curPrimary, (1 - age * 0.6) * 0.95, isLight);
        ctx!.lineWidth = Math.max(0.92, size * 0.05);
        ctx!.beginPath();
        ctx!.arc(cx, cy, ringR, 0, Math.PI * 2);
        ctx!.stroke();
        drawWireframe(SHAPE_OCTAHEDRON, cx, cy, r * 0.78, angleX, angleY, angleZ, curAccent, Math.max(0.85, size * 0.044), 0.88, isLight);
      }

      // Brief crisp transition shockwave ring on state change
      if (transitionFlash > 0.02) {
        const ringR = r * (0.35 + (1 - transitionFlash) * 0.8);
        ctx!.strokeStyle = rgba(curAccent, transitionFlash * 0.75, isLight);
        ctx!.lineWidth = Math.max(0.8, size * 0.042);
        ctx!.beginPath();
        ctx!.arc(cx, cy, ringR, 0, Math.PI * 2);
        ctx!.stroke();
      }

      // 3. Orbiting micro-sparks
      for (let s = 0; s < motion.sparkCount; s++) {
        const theta = elapsed * motion.ringSpeed * (s % 2 === 0 ? 1.15 : -0.85) + (s * Math.PI * 2) / motion.sparkCount;
        const tilt = (s % 3) * 0.65;
        const sx = cx + Math.cos(theta) * r * (0.9 + (s % 2) * 0.14);
        const sy = cy + Math.sin(theta) * r * (0.55 + Math.cos(tilt) * 0.4);
        const sparkAlpha = 0.48 + 0.48 * Math.sin(elapsed * 4 + s * 1.7);
        ctx!.fillStyle = rgba(s % 2 === 0 ? curAccent : curPrimary, sparkAlpha, isLight);
        ctx!.beginPath();
        ctx!.arc(sx, sy, Math.max(0.6, size * 0.036), 0, Math.PI * 2);
        ctx!.fill();
      }

      // 4. Crisp luminous J.A.R.V.I.S. inner nucleus
      const coreR = Math.max(1.5, baseR * curCore * breath);
      const coreGrad = ctx!.createRadialGradient(cx, cy, 0, cx, cy, coreR * 1.45);
      coreGrad.addColorStop(0, isLight ? "rgba(255,250,235,0.98)" : "rgba(255,253,242,0.98)");
      coreGrad.addColorStop(0.55, rgba(curAccent, 0.9, isLight));
      coreGrad.addColorStop(1, rgba(curPrimary, 0));
      ctx!.fillStyle = coreGrad;
      ctx!.beginPath();
      ctx!.arc(cx, cy, coreR * 1.45, 0, Math.PI * 2);
      ctx!.fill();

      if (!reducedMotion && !pausedHidden) {
        rafId = window.requestAnimationFrame(renderFrame);
      }
    };

    const handleVis = () => {
      pausedHidden = typeof document !== "undefined" && document.hidden;
      if (!pausedHidden && !reducedMotion && !rafId) {
        lastTs = 0;
        rafId = window.requestAnimationFrame(renderFrame);
      }
    };

    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", handleVis);
    }

    if (reducedMotion) {
      renderFrame(0);
    } else if (!pausedHidden) {
      rafId = window.requestAnimationFrame(renderFrame);
    }
    return () => {
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", handleVis);
      }
      if (rafId) window.cancelAnimationFrame(rafId);
    };
  }, [size]);

  return (
    <span
      className={`di-jarvis-orb-slot ${className}`.trim()}
      data-testid={testId}
      data-morph-state={state}
      style={{ width: size, height: size }}
      aria-hidden="true"
    >
      <canvas ref={canvasRef} style={{ width: size, height: size, display: "block" }} />
    </span>
  );
};
