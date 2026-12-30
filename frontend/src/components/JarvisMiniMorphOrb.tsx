import React, { useEffect, useRef } from "react";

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
  const len = Math.hypot(v[0], v[1], v[2]) || 1;
  return [v[0] / len, v[1] / len, v[2] / len];
}

// Precomputed unit polyhedra for smooth 3D wireframe geometric morphing
const PHI = (1 + Math.sqrt(5)) / 2;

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

const SHAPE_HEX_PRISM = (() => {
  const verts: Vec3[] = [];
  const edges: Edge[] = [];
  for (let ring = 0; ring < 2; ring++) {
    const y = ring === 0 ? 0.56 : -0.56;
    for (let i = 0; i < 6; i++) {
      const a = (i * Math.PI) / 3;
      verts.push([Math.cos(a), y, Math.sin(a)]);
    }
  }
  for (let i = 0; i < 6; i++) {
    const next = (i + 1) % 6;
    edges.push([i, next], [i + 6, next + 6], [i, i + 6]);
  }
  return buildPolyhedron(verts, edges);
})();

const SHAPE_ICOSAHEDRON = (() => {
  const raw: Vec3[] = [
    [-1, PHI, 0], [1, PHI, 0], [-1, -PHI, 0], [1, -PHI, 0],
    [0, -1, PHI], [0, 1, PHI], [0, -1, -PHI], [0, 1, -PHI],
    [PHI, 0, -1], [PHI, 0, 1], [-PHI, 0, -1], [-PHI, 0, 1],
  ];
  const edges: Edge[] = [
    [0, 11], [0, 5], [0, 1], [0, 7], [0, 10],
    [1, 5], [5, 11], [11, 10], [10, 7], [7, 1],
    [3, 9], [3, 4], [3, 2], [3, 6], [3, 8],
    [4, 9], [2, 4], [6, 2], [8, 6], [9, 8],
    [1, 9], [5, 4], [11, 2], [10, 6], [7, 8],
    [9, 5], [4, 11], [2, 10], [6, 7], [8, 1],
  ];
  return buildPolyhedron(raw, edges);
})();

interface StateVisualProfile {
  primaryRgb: [number, number, number];
  accentRgb: [number, number, number];
  rotX: number;
  rotY: number;
  rotZ: number;
  pulseFreq: number;
  pulseAmp: number;
  coreRadius: number;
  ringSpeed: number;
  sparkCount: number;
  mode:
    | "sphere"
    | "icosa"
    | "radar"
    | "octa_cube"
    | "turbine"
    | "hex_lock"
    | "gyro"
    | "voice_wave"
    | "broken_orbit"
    | "alert_tetra"
    | "done_bloom";
}

const STATE_PROFILES: Record<JarvisMorphState, StateVisualProfile> = {
  idle: {
    primaryRgb: [255, 178, 56],
    accentRgb: [255, 224, 148],
    rotX: 0.32,
    rotY: 0.55,
    rotZ: 0.12,
    pulseFreq: 1.5,
    pulseAmp: 0.04,
    coreRadius: 0.28,
    ringSpeed: 0.7,
    sparkCount: 4,
    mode: "sphere",
  },
  thinking: {
    primaryRgb: [255, 188, 66],
    accentRgb: [130, 174, 255],
    rotX: 0.95,
    rotY: 1.45,
    rotZ: 0.48,
    pulseFreq: 3.1,
    pulseAmp: 0.1,
    coreRadius: 0.31,
    ringSpeed: 1.65,
    sparkCount: 7,
    mode: "icosa",
  },
  reading: {
    primaryRgb: [86, 204, 255],
    accentRgb: [255, 198, 92],
    rotX: 0.45,
    rotY: 1.25,
    rotZ: 0.22,
    pulseFreq: 2.4,
    pulseAmp: 0.06,
    coreRadius: 0.26,
    ringSpeed: 2.15,
    sparkCount: 5,
    mode: "radar",
  },
  editing: {
    primaryRgb: [255, 162, 46],
    accentRgb: [255, 232, 138],
    rotX: 1.35,
    rotY: 1.85,
    rotZ: 0.9,
    pulseFreq: 3.8,
    pulseAmp: 0.11,
    coreRadius: 0.33,
    ringSpeed: 2.35,
    sparkCount: 8,
    mode: "octa_cube",
  },
  building: {
    primaryRgb: [56, 218, 245],
    accentRgb: [255, 182, 58],
    rotX: 1.1,
    rotY: 2.25,
    rotZ: 1.15,
    pulseFreq: 4.1,
    pulseAmp: 0.12,
    coreRadius: 0.34,
    ringSpeed: 2.7,
    sparkCount: 9,
    mode: "turbine",
  },
  verifying: {
    primaryRgb: [52, 224, 158],
    accentRgb: [160, 255, 218],
    rotX: 0.55,
    rotY: 1.4,
    rotZ: 0.35,
    pulseFreq: 2.8,
    pulseAmp: 0.08,
    coreRadius: 0.3,
    ringSpeed: 1.9,
    sparkCount: 6,
    mode: "hex_lock",
  },
  running: {
    primaryRgb: [255, 194, 52],
    accentRgb: [255, 128, 48],
    rotX: 1.8,
    rotY: 2.5,
    rotZ: 1.4,
    pulseFreq: 4.4,
    pulseAmp: 0.1,
    coreRadius: 0.32,
    ringSpeed: 3.0,
    sparkCount: 8,
    mode: "gyro",
  },
  listening: {
    primaryRgb: [255, 174, 48],
    accentRgb: [120, 220, 255],
    rotX: 0.65,
    rotY: 1.1,
    rotZ: 0.3,
    pulseFreq: 3.2,
    pulseAmp: 0.13,
    coreRadius: 0.34,
    ringSpeed: 1.5,
    sparkCount: 7,
    mode: "voice_wave",
  },
  speaking: {
    primaryRgb: [255, 190, 62],
    accentRgb: [216, 130, 255],
    rotX: 0.88,
    rotY: 1.55,
    rotZ: 0.55,
    pulseFreq: 4.2,
    pulseAmp: 0.16,
    coreRadius: 0.36,
    ringSpeed: 2.1,
    sparkCount: 9,
    mode: "voice_wave",
  },
  reconnecting: {
    primaryRgb: [245, 176, 56],
    accentRgb: [255, 224, 130],
    rotX: 0.5,
    rotY: 0.9,
    rotZ: 0.2,
    pulseFreq: 2.6,
    pulseAmp: 0.09,
    coreRadius: 0.25,
    ringSpeed: 1.35,
    sparkCount: 4,
    mode: "broken_orbit",
  },
  attention: {
    primaryRgb: [255, 122, 62],
    accentRgb: [255, 84, 96],
    rotX: 1.15,
    rotY: 1.9,
    rotZ: 0.72,
    pulseFreq: 4.8,
    pulseAmp: 0.14,
    coreRadius: 0.33,
    ringSpeed: 2.4,
    sparkCount: 6,
    mode: "alert_tetra",
  },
  done: {
    primaryRgb: [72, 232, 168],
    accentRgb: [255, 212, 96],
    rotX: 0.4,
    rotY: 0.85,
    rotZ: 0.2,
    pulseFreq: 2.2,
    pulseAmp: 0.12,
    coreRadius: 0.36,
    ringSpeed: 1.4,
    sparkCount: 10,
    mode: "done_bloom",
  },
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

function rgba(rgb: [number, number, number], a: number): string {
  return `rgba(${Math.round(rgb[0])},${Math.round(rgb[1])},${Math.round(rgb[2])},${Math.max(0, Math.min(1, a)).toFixed(3)})`;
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

    const curPrimary: [number, number, number] = [...STATE_PROFILES[stateRef.current].primaryRgb];
    const curAccent: [number, number, number] = [...STATE_PROFILES[stateRef.current].accentRgb];
    let curCore = STATE_PROFILES[stateRef.current].coreRadius;
    let smoothEnergy = energyRef.current;
    let doneBloomStart = -1;
    let prevState = stateRef.current;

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
      alpha: number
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
        const depthAlpha = alpha * (0.42 + 0.58 * Math.max(0, Math.min(1, (depth + 1) * 0.5)));
        ctx!.strokeStyle = rgba(color, depthAlpha);
        ctx!.beginPath();
        ctx!.moveTo(p1[0], p1[1]);
        ctx!.lineTo(p2[0], p2[1]);
        ctx!.stroke();
      }
      // Subtle vertex sparkles
      for (const p of projected) {
        const depth = (p[2] + 1) * 0.5;
        if (depth > 0.35) {
          ctx!.fillStyle = rgba(curAccent, 0.35 + depth * 0.55);
          ctx!.beginPath();
          ctx!.arc(p[0], p[1], Math.max(0.55, size * 0.032), 0, Math.PI * 2);
          ctx!.fill();
        }
      }
    };

    const renderFrame = (ts: number) => {
      const dt = lastTs ? Math.min(0.05, (ts - lastTs) / 1000) : 1 / 60;
      lastTs = ts;
      if (!reducedMotion) elapsed += dt;

      const targetState = stateRef.current;
      if (targetState === "done" && prevState !== "done") {
        doneBloomStart = elapsed;
      }
      prevState = targetState;

      const prof = STATE_PROFILES[targetState] || STATE_PROFILES.idle;
      const k = Math.min(1, dt * 6.5);
      for (let i = 0; i < 3; i++) {
        curPrimary[i] += (prof.primaryRgb[i] - curPrimary[i]) * k;
        curAccent[i] += (prof.accentRgb[i] - curAccent[i]) * k;
      }
      curCore += (prof.coreRadius - curCore) * k;
      smoothEnergy += (energyRef.current - smoothEnergy) * Math.min(1, dt * 10);

      const speedBoost = 1 + smoothEnergy * 1.1;
      if (!reducedMotion) {
        angleX += prof.rotX * speedBoost * dt;
        angleY += prof.rotY * speedBoost * dt;
        angleZ += prof.rotZ * speedBoost * dt;
      }

      ctx!.clearRect(0, 0, size, size);
      const cx = size / 2;
      const cy = size / 2;
      const baseR = size * 0.43;
      const breath = 1 + Math.sin(elapsed * prof.pulseFreq) * prof.pulseAmp + smoothEnergy * 0.09;
      const r = baseR * breath;

      // 1. Ambient holographic core halo
      const halo = ctx!.createRadialGradient(cx, cy, 0, cx, cy, size * 0.52);
      halo.addColorStop(0, rgba(curAccent, 0.92));
      halo.addColorStop(0.32, rgba(curPrimary, 0.52));
      halo.addColorStop(0.72, rgba(curPrimary, 0.14));
      halo.addColorStop(1, rgba(curPrimary, 0));
      ctx!.fillStyle = halo;
      ctx!.beginPath();
      ctx!.arc(cx, cy, size * 0.52, 0, Math.PI * 2);
      ctx!.fill();

      // 2. State-driven geometric morphology
      if (prof.mode === "sphere") {
        // Classic J.A.R.V.I.S. amber concentric meridian & tilted orbital rings
        for (let ring = 0; ring < 3; ring++) {
          ctx!.save();
          ctx!.translate(cx, cy);
          ctx!.rotate(angleY * (ring === 0 ? 0.6 : ring === 1 ? -0.9 : 0.4) + (ring * Math.PI) / 3);
          const ry = r * (0.42 + ring * 0.22);
          ctx!.strokeStyle = rgba(ring === 2 && connectedRef.current ? [110, 238, 196] : curPrimary, ring === 0 ? 0.78 : 0.5);
          ctx!.lineWidth = Math.max(0.85, size * 0.045);
          ctx!.beginPath();
          ctx!.ellipse(0, 0, r * (0.94 - ring * 0.08), ry, 0, 0, Math.PI * 2);
          ctx!.stroke();
          ctx!.restore();
        }
      } else if (prof.mode === "icosa") {
        // Thinking: rotating 3D icosahedron crystalline lattice
        drawWireframe(SHAPE_ICOSAHEDRON, cx, cy, r * 0.95, angleX, angleY, angleZ, curPrimary, Math.max(0.75, size * 0.04), 0.9);
        ctx!.strokeStyle = rgba(curAccent, 0.42);
        ctx!.lineWidth = Math.max(0.7, size * 0.035);
        ctx!.beginPath();
        ctx!.arc(cx, cy, r * 1.02, angleY, angleY + Math.PI * 1.25);
        ctx!.stroke();
      } else if (prof.mode === "radar") {
        // Reading / Inspecting: concentric scan rings + rotating sweep beam
        const sweep = elapsed * prof.ringSpeed;
        ctx!.strokeStyle = rgba(curPrimary, 0.48);
        ctx!.lineWidth = Math.max(0.75, size * 0.04);
        ctx!.beginPath();
        ctx!.arc(cx, cy, r * 0.96, 0, Math.PI * 2);
        ctx!.stroke();
        ctx!.strokeStyle = rgba(curAccent, 0.45);
        ctx!.beginPath();
        ctx!.arc(cx, cy, r * 0.58, sweep, sweep + Math.PI * 1.35);
        ctx!.stroke();
        // Sweep wedge
        ctx!.fillStyle = rgba(curPrimary, 0.34);
        ctx!.beginPath();
        ctx!.moveTo(cx, cy);
        ctx!.arc(cx, cy, r * 0.94, sweep, sweep + 0.85);
        ctx!.closePath();
        ctx!.fill();
      } else if (prof.mode === "octa_cube") {
        // Editing: continuously morphing octahedron + counter-rotating inner cube
        const blend = 0.5 + 0.5 * Math.sin(elapsed * 2.2);
        drawWireframe(SHAPE_OCTAHEDRON, cx, cy, r * (0.98 - blend * 0.14), angleX, angleY, angleZ, curPrimary, Math.max(0.9, size * 0.046), 0.95);
        drawWireframe(SHAPE_CUBE, cx, cy, r * (0.58 + blend * 0.24), -angleY * 0.8, angleX, -angleZ, curAccent, Math.max(0.7, size * 0.035), 0.65);
      } else if (prof.mode === "turbine") {
        // Building / Asset Creation: double counter-spinning diamond + hexagonal frame
        drawWireframe(SHAPE_HEX_PRISM, cx, cy, r * 0.95, angleX * 0.7, angleY, angleZ, curPrimary, Math.max(0.8, size * 0.042), 0.88);
        drawWireframe(SHAPE_OCTAHEDRON, cx, cy, r * 0.62, -angleX * 1.3, -angleY * 1.4, angleZ, curAccent, Math.max(0.75, size * 0.038), 0.8);
      } else if (prof.mode === "hex_lock") {
        // Verifying / Browser QA: crisp hexagonal precision reticle + rotating scan arcs
        const sides = 6;
        ctx!.strokeStyle = rgba(curPrimary, 0.9);
        ctx!.lineWidth = Math.max(0.9, size * 0.048);
        ctx!.beginPath();
        for (let i = 0; i <= sides; i++) {
          const a = (i * Math.PI * 2) / sides + angleY * 0.45;
          const px = cx + Math.cos(a) * r * 0.94;
          const py = cy + Math.sin(a) * r * 0.94;
          if (i === 0) ctx!.moveTo(px, py);
          else ctx!.lineTo(px, py);
        }
        ctx!.stroke();
        // Precision crosshair ticks
        ctx!.strokeStyle = rgba(curAccent, 0.8);
        ctx!.lineWidth = Math.max(0.75, size * 0.04);
        for (let kTick = 0; kTick < 4; kTick++) {
          const a = (kTick * Math.PI) / 2 - angleY * 0.8;
          ctx!.beginPath();
          ctx!.moveTo(cx + Math.cos(a) * r * 0.52, cy + Math.sin(a) * r * 0.52);
          ctx!.lineTo(cx + Math.cos(a) * r * 0.8, cy + Math.sin(a) * r * 0.8);
          ctx!.stroke();
        }
      } else if (prof.mode === "gyro") {
        // Running sandbox command: high-speed 3-axis gyroscope rings
        for (let g = 0; g < 3; g++) {
          ctx!.save();
          ctx!.translate(cx, cy);
          ctx!.rotate(angleZ * (g % 2 === 0 ? 1.4 : -1.7) + (g * Math.PI) / 3);
          ctx!.strokeStyle = rgba(g === 1 ? curAccent : curPrimary, 0.86);
          ctx!.lineWidth = Math.max(0.85, size * 0.044);
          ctx!.beginPath();
          ctx!.ellipse(0, 0, r * 0.96, r * (0.34 + 0.16 * Math.abs(Math.sin(elapsed * 2 + g))), 0, 0, Math.PI * 2);
          ctx!.stroke();
          ctx!.restore();
        }
      } else if (prof.mode === "voice_wave") {
        // Listening / Speaking: harmonic audio-reactive oscillating holographic wave polygon
        const pts = 24;
        const amp = 0.08 + smoothEnergy * 0.24;
        for (let layer = 0; layer < 2; layer++) {
          ctx!.strokeStyle = rgba(layer === 0 ? curPrimary : curAccent, layer === 0 ? 0.92 : 0.62);
          ctx!.lineWidth = Math.max(0.85, size * (layer === 0 ? 0.048 : 0.036));
          ctx!.beginPath();
          for (let i = 0; i <= pts; i++) {
            const theta = (i / pts) * Math.PI * 2;
            const harmonic =
              Math.sin(theta * (layer === 0 ? 4 : 6) + elapsed * (layer === 0 ? 6.5 : -5.2)) * amp +
              Math.cos(theta * 3 - elapsed * 4.1) * (amp * 0.45);
            const rr = r * (layer === 0 ? 0.86 : 0.64) * (1 + harmonic);
            const px = cx + Math.cos(theta) * rr;
            const py = cy + Math.sin(theta) * rr;
            if (i === 0) ctx!.moveTo(px, py);
            else ctx!.lineTo(px, py);
          }
          ctx!.closePath();
          ctx!.stroke();
        }
      } else if (prof.mode === "broken_orbit") {
        // Reconnecting: segmented arcs re-assembling smoothly
        const spin = elapsed * prof.ringSpeed;
        ctx!.lineWidth = Math.max(1.0, size * 0.052);
        ctx!.lineCap = "round";
        for (let seg = 0; seg < 3; seg++) {
          const start = spin + (seg * Math.PI * 2) / 3;
          ctx!.strokeStyle = rgba(seg === 0 ? curAccent : curPrimary, 0.85);
          ctx!.beginPath();
          ctx!.arc(cx, cy, r * 0.92, start, start + Math.PI * 0.44);
          ctx!.stroke();
        }
      } else if (prof.mode === "alert_tetra") {
        // Attention / Approval / Warning: sharp pulsing 3D tetrahedron prism
        drawWireframe(SHAPE_TETRAHEDRON, cx, cy, r * 0.98, angleX, angleY, angleZ, curPrimary, Math.max(0.95, size * 0.05), 0.95);
        const pulseR = r * (0.65 + ((elapsed * 1.4) % 1) * 0.45);
        const pulseA = 1 - ((elapsed * 1.4) % 1);
        ctx!.strokeStyle = rgba(curAccent, pulseA * 0.72);
        ctx!.lineWidth = Math.max(0.75, size * 0.04);
        ctx!.beginPath();
        ctx!.arc(cx, cy, pulseR, 0, Math.PI * 2);
        ctx!.stroke();
      } else if (prof.mode === "done_bloom") {
        // Completion bloom: radiant star ring + expanding shockwave
        const age = doneBloomStart >= 0 ? Math.min(1, (elapsed - doneBloomStart) / 1.4) : 0.4;
        const ringR = r * (0.55 + age * 0.56);
        ctx!.strokeStyle = rgba(curPrimary, (1 - age * 0.65) * 0.95);
        ctx!.lineWidth = Math.max(0.9, size * 0.048);
        ctx!.beginPath();
        ctx!.arc(cx, cy, ringR, 0, Math.PI * 2);
        ctx!.stroke();
        drawWireframe(SHAPE_OCTAHEDRON, cx, cy, r * 0.78, angleX, angleY, angleZ, curAccent, Math.max(0.8, size * 0.042), 0.85);
      }

      // 3. Orbiting micro-sparks
      for (let s = 0; s < prof.sparkCount; s++) {
        const theta = elapsed * prof.ringSpeed * (s % 2 === 0 ? 1.15 : -0.85) + (s * Math.PI * 2) / prof.sparkCount;
        const tilt = (s % 3) * 0.65;
        const sx = cx + Math.cos(theta) * r * (0.9 + (s % 2) * 0.14);
        const sy = cy + Math.sin(theta) * r * (0.55 + Math.cos(tilt) * 0.4);
        const sparkAlpha = 0.45 + 0.5 * Math.sin(elapsed * 4 + s * 1.7);
        ctx!.fillStyle = rgba(s % 2 === 0 ? curAccent : curPrimary, sparkAlpha);
        ctx!.beginPath();
        ctx!.arc(sx, sy, Math.max(0.6, size * 0.036), 0, Math.PI * 2);
        ctx!.fill();
      }

      // 4. Crisp luminous J.A.R.V.I.S. inner nucleus
      const coreR = Math.max(1.5, baseR * curCore * breath);
      const coreGrad = ctx!.createRadialGradient(cx, cy, 0, cx, cy, coreR * 1.45);
      coreGrad.addColorStop(0, "rgba(255,253,242,0.98)");
      coreGrad.addColorStop(0.55, rgba(curAccent, 0.88));
      coreGrad.addColorStop(1, rgba(curPrimary, 0));
      ctx!.fillStyle = coreGrad;
      ctx!.beginPath();
      ctx!.arc(cx, cy, coreR * 1.45, 0, Math.PI * 2);
      ctx!.fill();

      if (!reducedMotion) {
        rafId = window.requestAnimationFrame(renderFrame);
      }
    };

    if (reducedMotion) {
      renderFrame(0);
    } else {
      rafId = window.requestAnimationFrame(renderFrame);
    }
    return () => {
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
