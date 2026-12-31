// Curated GameCraft holographic form library built on Lumen-Hologram's procedural Draft engine.
// Retains 7 signature Lumen forms (shell, galaxy, flux, lattice, antenna, terrain, turbine)
// and adds 5 bespoke GameCraft agent-state forms (ignition, reticle, alert, reconnect, bloom).

import {
  Draft,
  type DraftOutput,
  type FrameFn,
  type RngFn,
  type Vec3,
  X,
  Y,
  Z,
  O,
  TAU,
  PI,
  cos,
  sin,
  sqrt,
  abs,
  floor,
  max,
  exp,
  add,
  sub,
  mul,
  mad,
  interp,
  norm,
  len,
  globe,
  plane,
  circle,
  forward,
  turn,
  rotation,
  product,
  ring,
  extrude,
  block,
  beacon,
  datum,
  guide,
  boom,
} from "./geometry";
import type { LumenFormId } from "./profiles";

export type LumenLod = "full" | "medium" | "compact";

export interface LumenModel extends DraftOutput {
  formId: LumenFormId;
  lod: LumenLod;
  scale: number;
  pitch: number;
  yaw: number;
  spinRate: number;
  beacon: number;
  limit: number;
  splitFit: number;
  offsetY: number;
  blueBias: number;
  birth?: number;
  block?: Float32Array;
}

const randomUnit = (R: RngFn): Vec3 => globe(1, R(0, TAU), Math.asin(R(-1, 1)));
const sign = (i: number): number => (i % 2 ? -1 : 1);
const phase = (i: number, n: number): number => (TAU * i) / n;
const wobble = (g: Draft, axis: Vec3, speed: number, rock: Vec3, amp: number, ph = 0): number =>
  g.group((t, beat) =>
    product(rotation(rock, amp * sin(t * 0.23 + ph)), rotation(axis, speed * t, 1 + beat * 0.02))
  );

function track(
  g: Draft,
  P: FrameFn,
  r: number,
  h: number,
  from: number,
  arc: number,
  n: number,
  quality = 1
): void {
  const R = g.random;
  const cells = max(2, Math.round(n * (0.55 + 0.45 * g.density)));
  const unit = arc / cells;
  const side = R() < 0.5 ? 1 : -1;
  const k = quality;
  const rate = R(0.09, 0.21) * side;
  const seed = R();
  g.arc(P, r, h, from, arc, 0.27 * k, 0.85, rate, seed);
  g.arc(P, r - 0.014, h, from, arc, 0.18 * k, 0.72, rate, seed + 0.03);
  for (let i = 0; i < cells; i++) {
    const a = from + unit * i;
    const dt = unit * R(0.39, 0.96);
    const energy = R(0.18, 0.85) * k;
    const w = R(0.74, 1.6);
    const roll = i / cells + seed;
    if (R() < 0.88) g.arc(P, r + 0.009, h, a, dt, energy, w, rate * 2, roll, max(3, Math.ceil(dt * 30)));
    if (R() < 0.68) g.arc(P, r - 0.025, h, a + 0.009, dt * 0.8, 0.28 * k, 0.7, 0, 0, 0, 0.14);
    if (R() < 0.4) g.arc(P, r + 0.027, h + 0.004, a, dt * 0.55, energy * 0.44, 2.4, 0, 0, 0, 0.26);
    const count = g.scaleCount(floor(R(5, 13)), 3);
    const style = R();
    for (let j = 0; j < count; j++) {
      const t = a + (unit * j) / count;
      const heavy = j % 5 === 0;
      const r1 = r + 0.016;
      const r2 = r1 + (heavy ? 0.024 : 0.009) * R(0.6, 1.2);
      if (style < 0.39 || heavy) {
        g.line(P(r1, t, h), P(r2, t, h), energy * (heavy ? 1.32 : 0.62), heavy ? 1.16 : 0.72, roll + j * 0.003, rate, 0.79);
      }
      if (style > 0.64) {
        const v = 0.005 * (1 + floor(R(0, 5)));
        g.line(P(r - 0.003, t, h + 0.003), P(r - 0.003, t, h + v + 0.004), energy * 0.82, R(0.6, 1.55), roll + j * 0.004, rate, 0.36);
      }
      if (style > 0.27 && j < count - 2) {
        const x = r - 0.035;
        const z = h + R(0, 0.001);
        g.dot(P(x, t, z), R(0.9, 1.9), energy * 0.68, roll + j * 0.002, rate, 0.82);
        if (R() > 0.59) g.dot(P(x - 0.009, t, z), 1.32, energy * 0.9, roll + j * 0.002, rate, 0.4);
      }
    }
    if (i % 4 === 0) {
      const pt = P(r + 0.009, a, h);
      g.dot(pt, 2.7, k * 2, roll, rate, 0.95);
      g.dot(pt, 6.2, k * 0.12);
    }
  }
}

function sparkNode(g: Draft, p: Vec3, R: RngFn, f = 1): void {
  g.dot(p, R(1.3, 3.2) * f, R(1.3, 3.5), R(), R(0.12, 0.6), 0.93);
  g.dot(p, 6 * f, 0.15, 0, 0, 0.32);
  if (R() < 0.17) g.dot(p, 11 * f, 0.049, 0, 0, 0.28);
}

function polyhedron(g: Draft, r: number, level: number, brightness: number, w: number): void {
  const d = (1 + sqrt(5)) / 2;
  const ps: Vec3[] = [];
  for (const x of [-1, 1]) {
    for (const y of [-d, d]) {
      ps.push(norm([0, x, y]), norm([x, y, 0]), norm([y, 0, x]));
    }
  }
  const edge = (i: number, j: number) => len(sub(ps[i], ps[j])) < 1.1;
  const edges = new Set<string>();
  const divide = (a: Vec3, b: Vec3, c: Vec3, l: number) => {
    if (l) {
      const u = norm(add(a, b));
      const v = norm(add(b, c));
      const h = norm(add(c, a));
      divide(a, u, h, l - 1);
      divide(u, b, v, l - 1);
      divide(h, v, c, l - 1);
      divide(u, v, h, l - 1);
    } else {
      for (const [u, v] of [[a, b], [b, c], [c, a]] as Array<[Vec3, Vec3]>) {
        const key = add(u, v).map((x) => x.toFixed(4)).join("/");
        if (edges.has(key)) continue;
        edges.add(key);
        g.line(mul(u, r), mul(v, r), brightness * g.random(0.4, 1), w, g.random(), 0.1, 0.52);
      }
    }
  };
  for (let i = 0; i < 12; i++) {
    for (let j = i + 1; j < 12; j++) {
      if (edge(i, j)) {
        for (let k = j + 1; k < 12; k++) {
          if (edge(i, k) && edge(j, k)) divide(ps[i], ps[j], ps[k], level);
        }
      }
    }
  }
}

function heart(g: Draft, r = 1): void {
  const R = g.random;
  g.spin(norm([0.13, 1, 0.3]), -0.3, 0, 0.18);
  polyhedron(g, 0.134 * r, 1, 1.29, 1.15);
  g.spin(norm([0.56, -0.4, 0.6]), 0.23, 0, 0.14);
  polyhedron(g, 0.24 * r, g.density < 0.6 ? 0 : 1, 0.38, 0.85);
  const rays = g.density < 0.6 ? 96 : g.scaleCount(420, 160);
  for (let i = 0; i < rays; i++) {
    const u = randomUnit(R);
    const p = mul(u, R(0.028, 0.178) * r);
    g.line(p, mad(p, u, R(0.003, 0.054) * r), R(0.14, 0.62), R(0.5, 1.15), R(), R(0.1, 0.5), R(0.2, 1));
    if (R() < 0.14) g.dot(mul(u, 0.176 * r), 1.9, 1.2);
  }
  g.use(0);
  g.dot(O, 10 * r, 4.8, 0, 0, 0.98);
  g.dot(O, 24 * r, 0.58, 0, 0, 0.65);
  g.dot(O, 48 * r, 0.12);
}

function harness(
  g: Draft,
  P: FrameFn,
  angle: number,
  start: number,
  outer: number,
  h: number,
  width: number,
  sense: number
): void {
  const R = g.random;
  const span = R(0.065, 0.35) * sense;
  const pivot = R(0.45, 0.72);
  const energy = R(0.22, 0.58);
  const seed = R();
  const rate = R(0.23, 0.5) * sense;
  const dt = angle + span;
  const strands = max(1, Math.round(width * (0.5 + 0.5 * g.density)));
  for (let i = 0; i < strands; i++) {
    const o = (i - strands * 0.5) * 0.012;
    const r = pivot + o;
    const a = angle + o;
    const b = dt + o;
    const x = R(0.68, 1.1);
    const pts: Vec3[] = [
      P(start + R(-0.02, 0.015), a, -h * 0.18),
      P(r - 0.044, a, h * 0.4),
      P(r, a + 0.04 * sense, h * 0.5),
      P(r, b, h * 0.53),
      P(r + 0.048, b + 0.05 * sense, h * 0.66),
      P(outer, b + 0.05 * sense, h),
    ];
    const power = energy * x * (i === 0 ? 1.5 : 0.7);
    for (let j = 0; j < pts.length - 1; j++) {
      const n = j === 0 || j === 4 ? 5 : j === 2 ? 3 : 1;
      for (let q = 0; q < n; q++) {
        const A = interp(pts[j], pts[j + 1], q / n);
        const B = interp(pts[j], pts[j + 1], (q + 1) / n);
        g.line(A, B, power, i === 0 ? 1.1 : 0.78, seed + (0.87 * (j + q / n)) / 5, rate, i % 3 ? 0.46 : 0.16);
      }
    }
    if (i === 0) {
      sparkNode(g, pts[2], R, 0.98);
      sparkNode(g, pts[5], R, 1.12);
      g.dot(pts[1], 1.78, 0.68);
    }
  }
}

// 1. 环流光核 (Classic J.A.R.V.I.S. Radiant Core — idle & awake)
function buildCore(g: Draft): void {
  const R = g.random;
  heart(g);
  const belts: Array<[Vec3, number, number, number, number]> = [
    [[0.08, 0.2, 1], 0.327, -0.49, 1.1, 0],
    [[0.3, 0.89, -0.39], 0.39, 0.31, 0.82, 0],
    [[-0.64, 0.25, 0.85], 0.486, 0.21, 0.7, 0.13],
    [[0.25, 0.79, 0.62], 0.64, -0.125, 0.69, -0.03],
    [[0.58, -0.48, 0.69], 0.774, 0.15, 0.97, 0.07],
    [[0.91, 0.31, 0.2], 0.85, -0.126, 0.71, 0.03],
    [[-0.43, 0.74, 0.54], 0.927, 0.118, 1.06, 0.016],
    [[0.25, 0.185, 0.975], 1.016, -0.072, 1.21, -0.07],
    [[-0.18, 1, 0.13], 1.095, 0.105, 0.77, -0.085],
  ];
  for (let i = 0; i < belts.length; i++) {
    const [initial, r, speed, energy, h] = belts[i];
    const axis = norm(initial);
    const P = plane(axis);
    const group = wobble(g, axis, speed, randomUnit(R), R(0.05, 0.165), i * 0.9);
    const sections = i < 3 ? 3 : i > 6 ? 4 : 5;
    const start = R(0, TAU);
    const d = TAU / sections;
    for (let j = 0; j < sections; j++) {
      const a = start + d * j;
      const span = d * R(0.61, 0.945);
      g.use(group, add(mul(axis, (i - 4) * 0.075), mul(P(1, a + span * 0.5), 0.24 * r)));
      track(g, P, r, h, a, span, floor(((6 + 8 * r) * span) / 1.4) + 1, energy);
      if (i > 2 && j % 2 === 0) {
        const o = R(0.034, 0.06) * sign(i);
        g.arc(P, r - 0.016, h + o, a + 0.04, span * 0.75, 0.38, 0.86, speed, 0.23);
        const bars = g.scaleCount(20, 8);
        for (let b = 0; b < bars; b++) {
          const t = a + 0.04 + (span * 0.75 * b) / bars;
          g.line(P(r - 0.016, t, h + o), P(r - 0.016, t, h + o * 0.62), R(0.16, 0.39), 0.78, t, speed, 0.26);
        }
      }
      if (i >= 4 && i <= 7) {
        const hCount = g.density < 0.6 ? 1 : 2;
        for (let b = 0; b < hCount; b++) {
          harness(g, P, a + (span * (b + 0.5)) / hCount, 0.234, r - 0.035, h, floor(R(2, 5)), sign(i + j + b));
        }
      }
    }
    if (i === 7) {
      for (let j = 0; j < 9; j++) {
        const a = phase(j, 9) + 0.27;
        const h1 = R(0.088, 0.23);
        g.use(group, mul(P(1, a), 0.39));
        g.arc(P, 1.07, h1, a, R(0.14, 0.52), 0.55, 0.85, 0.14, a);
        const p = P(1.07, a, h1);
        sparkNode(g, p, R, 1.17);
        g.path([p, P(1.11, a + 0.017, h1), P(1.114, a + 0.05, h1)], 0.48, 0.8);
      }
    }
  }
  const g1 = g.spin(norm([0.18, 1, 0.07]), 0.081);
  const clusters = g.density < 0.6 ? 14 : g.scaleCount(46, 20);
  for (let i = 0; i < clusters; i++) {
    const dir = randomUnit(R);
    const P = plane(dir);
    const r = R(0.35, 0.94);
    const n = g.density < 0.6 ? 4 : g.scaleCount(floor(R(6, 14)), 4);
    const a = R(0, TAU);
    g.use(g1, mul(dir, r * 0.29));
    const center = mul(dir, r);
    for (let j = 0; j < n; j++) {
      const b = a + j * 0.22;
      const p = P(R(0.008, 0.08), b, r + R(-0.035, 0.065));
      g.dot(p, R(0.7, 1.65), R(0.28, 1.18), b / TAU, 0.21, R(0.36, 0.95));
      if (j % 4 === 0) g.line(p, mad(p, dir, R(0.02, 0.106)), 0.27, 0.72);
    }
    if (i % 3 === 0) {
      const size = R(0.022, 0.081);
      g.arc(P, size, r, 0, TAU * 0.89, 0.53, 0.89, 0.17, a, 20);
      sparkNode(g, center, R, 0.82);
    }
    if (i % 2) g.line(center, mul(dir, 0.215), R(0.15, 0.43), 0.63);
  }
  const g2 = g.spin(norm([0.3, 0.5, 1]), -0.039);
  const motes = g.density < 0.6 ? 180 : g.scaleCount(1800, 600);
  for (let j = 0; j < motes; j++) {
    const r = R(0.25, 1.055);
    const p = mul(randomUnit(R), r);
    g.use(g2, mul(p, 0.36));
    g.dot(p, R(0.5, 1.5), R(0.16, 0.58), R(), R(0.12, 0.41), R(0.13, 0.98));
  }
  const strips: Array<[Vec3, number, number, number]> = [
    [[0.12, 0.856, -0.505], 0.722, -0.205, 0.193],
    [[-0.53, 0.112, 0.91], 0.902, 0.18, -0.138],
    [[0.695, 0.653, 0.285], 0.984, 0.022, 0.101],
    [[-0.49, 0.35, 0.778], 0.564, 0.225, 0.207],
  ];
  for (let k = 0; k < strips.length; k++) {
    const [axis, r, h, speed] = strips[k];
    const P = plane(axis);
    const id = wobble(g, axis, speed, Y, 0.107, k * 1.46);
    const n = 4 + (k % 3);
    const q = R(0, TAU);
    for (let j = 0; j < n; j++) {
      const a = q + phase(j, n);
      const span = R(0.205, 0.61);
      const l = R(0.042, 0.082);
      g.use(id, mul(P(1, a + span / 2), 0.34));
      const P1 = (x: number, y: number): Vec3 => P(r, x, h + y);
      g.arc(P, r, h, a, span, 0.48, 1.02, speed, a);
      g.arc(P, r, h + l, a, span * 0.842, 0.23, 0.83);
      g.line(P1(a, 0), P1(a, l), 0.85, 1.16);
      const cols = g.scaleCount(floor(r * span * 52), 8);
      const rows = g.density < 0.6 ? 3 : 5;
      for (let c = 0; c < cols; c++) {
        const x = a + (c / cols) * span;
        if (c % 7 === 0) g.line(P1(x, -0.006), P1(x, -0.023), 0.91, 1.04);
        for (let m = 0; m < rows; m++) {
          if (R() < 0.32 + 0.065 * m) continue;
          const y = ((m + 1) * l) / (rows + 1);
          g.line(
            P1(x, y),
            P1(x + (span / cols) * R(0.42, 0.83), y),
            R(0.25, 0.82),
            R(0.64, 1.24),
            (c / cols) * 0.76 + 0.021 * m + j * 0.75,
            speed * 1.46,
            R(0.15, 0.89)
          );
        }
      }
      if (j % 2 === 0) {
        const port = P1(a + span, 0);
        const D = plane(port, port);
        for (let qRing = 0; qRing < 3; qRing++) {
          g.arc(D, 0.016 + qRing * 0.012, 0, a + qRing * 0.6, TAU * (0.56 + 0.12 * qRing), 0.54, 1, 0.26, a, 18);
        }
        sparkNode(g, port, R, 1.24);
      }
    }
  }
}

// 2. 引力星旋 (Spiral Galaxy — thinking & processing)
function buildGalaxy(g: Draft): void {
  const R = g.random;
  const arms = 4;
  const twist = 5.3;
  const tilt = rotation(X, 0.56);
  g.group((t) => product(tilt, rotation(Y, t * 0.16)));
  for (let arm = 0; arm < arms; arm++) {
    const base = phase(arm, arms);
    const mod = R(0.92, 1.12);
    g.offset = [0, (arm - (arms - 1) * 0.5) * 0.19, 0];
    const strands = g.scaleCount(floor(132 / arms), 12);
    for (let j = 0; j < strands; j++) {
      const shift = R(-0.34, 0.34);
      const disp = R(0.006, 0.056);
      const w = R(-1, 1);
      const s = R(0, TAU);
      const path = (f: number): Vec3 => {
        const a = base + twist * sqrt(f) + shift + 0.06 * sin(14 * f + s);
        return circle(0.065 + f * mod, a, w * 0.09 * (1 - f) + 0.035 * sin(a * 2) * f);
      };
      const f0 = R(0.09, 0.65);
      g.curve((x) => path(f0 + x * R(0.99, 1) * (1 - f0) * 0.95), 54, 0.12 + R(0, 0.16), R(0.58, 1.08), -0.18, s, 0.34);
      const stars = g.scaleCount(120, 28);
      for (let k = 0; k < stars; k++) {
        const u = R(0.035, 1);
        const p = mad(path(u), randomUnit(R), disp * (0.2 + u));
        const high = R() > 0.97;
        g.dot(p, high ? R(2, 3.6) : R(0.65, 1.9), high ? R(0.74, 2.2) : R(0.16, 0.56), u + s, -0.12, R(0.18, 0.99));
      }
    }
  }
  g.group((t) => product(tilt, rotation(Y, -t * 0.09)));
  for (let j = 0; j < 14; j++) {
    const r = R(0.37, 1.12);
    const start = R(0, TAU);
    g.arc(circle, r, 0, start, R(0.36, 1.78), 0.38, 1.04, 0.25, start);
    sparkNode(g, circle(r, start), R);
  }
  heart(g, 0.76);
}

// 3. 磁力涡环 (Flux Torus — listening & speaking acoustic resonator)
function buildFlux(g: Draft): void {
  const R = g.random;
  const twist = 0.96;
  const tilt = rotation(X, 0.52);
  const id = g.group((t, beat) => product(tilt, rotation(Y, -t * 0.16, 1 + beat * 0.04)));
  const filaments = g.scaleCount(164, 56);
  for (let j = 0; j < filaments; j++) {
    const a = phase(j, filaments);
    const f = R(0.9, 1.035);
    g.use(id, circle(0.38, a, 0.17 * sin(5 * a)));
    const fn = (x: number): Vec3 => circle(0.609 + 0.4 * cos(x * TAU) * f, a + x * twist, 0.48 * sin(x * TAU) * f);
    g.curve(fn, 72, j % 7 ? 0.2 : 0.68, j % 7 ? 0.8 : 1.24, 0.26, a / TAU, 0.14 + (j % 9) * 0.1);
    const dots = g.scaleCount(44, 14);
    for (let i = 0; i < dots; i++) {
      const u = R();
      g.dot(mad(fn(u), randomUnit(R), R(0, 0.025)), R(0.7, 2.25), R(0.22, 1.0), u + a / TAU, 0.34, 0.8);
    }
    if (j % 16 === 0) sparkNode(g, fn(0), R);
  }
  g.group((t, beat) => product(tilt, rotation(Y, t * 0.24, 1 + beat * 0.07)));
  track(g, circle, 1.05, 0, 0, TAU, 54, 0.95);
  for (let i = -2; i < 3; i++) g.arc(circle, 0.19, i * 0.128, 0, TAU, 0.48, 1.02, sign(i) * 0.28);
  heart(g, 0.74);
}

// 4. 分形晶格 (Fractal Lattice — editing code & config)
function buildLattice(g: Draft): void {
  const R = g.random;
  const edges: Array<[number, number]> = [];
  for (let i = 0; i < 8; i++) {
    for (let j = i + 1; j < 8; j++) {
      const q = i ^ j;
      if (!(q & (q - 1))) edges.push([i, j]);
    }
  }
  const cube = (p: Vec3, s: number, k: number) => {
    const ps: Vec3[] = Array.from({ length: 8 }, (_, i) =>
      add(p, [s * sign(i), s * sign(i >> 1), s * sign(i >> 2)])
    );
    for (const [a, b] of edges) {
      g.line(ps[a], ps[b], k, k > 0.68 ? 1.24 : 0.8, R(), 0.22, R(0.18, 0.86));
    }
    if (k > 0.47) {
      for (const v of ps) g.dot(v, 2.38, k * 1.6);
    }
  };
  const id = g.group((t) => product(rotation(X, 0.42), rotation(Y, t * 0.22 + 0.48)));
  for (let a = -1; a <= 1; a++) {
    for (let b = -1; b <= 1; b++) {
      for (let c = -1; c <= 1; c++) {
        if ((a === 0 ? 1 : 0) + (b === 0 ? 1 : 0) + (c === 0 ? 1 : 0) >= 2) continue;
        const origin = mul([a, b, c], 0.45);
        g.use(id, mul(origin, 0.68));
        cube(origin, 0.214, 0.86);
        cube(origin, 0.2, 0.24);
        const subStep = g.density < 0.6 ? 2 : 1;
        for (let i = -1; i <= 1; i += subStep) {
          for (let j = -1; j <= 1; j += subStep) {
            for (let k = -1; k <= 1; k += subStep) {
              if ((i === 0 ? 1 : 0) + (j === 0 ? 1 : 0) + (k === 0 ? 1 : 0) >= 2) continue;
              const v = mad(origin, [i, j, k], 0.142);
              cube(v, R(0.042, 0.069), R(0.16, 0.58));
              if (R() > 0.74) cube(v, 0.032, 0.94);
              const dots = g.scaleCount(18, 4);
              for (let m = 0; m < dots; m++) {
                const p = mad(v, randomUnit(R), R(0.012, 0.067));
                g.dot(p, R(0.65, 2), R(0.14, 0.7), R(), R(0.19, 0.37), R());
              }
              if (R() > 0.86) sparkNode(g, v, R, 0.87);
            }
          }
        }
      }
    }
  }
  heart(g, 1.08);
}

// 5. 深空天线 (Deep-Space Radar Dish — reading & inspecting workspace)
function buildAntenna(g: Draft): void {
  const R = g.random;
  const bottom = -0.78;
  g.offset = [0, -0.16, 0];
  extrude(g, circle, [[0, bottom], [0.68, bottom], [0.66, bottom + 0.07], [0.46, bottom + 0.12], [0, bottom + 0.126]], 60, 0.106, 0.78, 30, 1);
  datum(g, circle, 0.703, bottom + 0.031, 96);
  for (let i = 0; i < 5; i++) ring(g, circle, 0.45 + i * 0.04, bottom + 0.141, 0.58, 0.84);
  for (const s of [-1, 1]) {
    g.offset = [s * 0.175, 0, 0];
    block(g, [s * 0.222, -0.66, 0], 0.166, 0.44, 0.29, 0, 1.25, 1, 0.72);
    const F: FrameFn = (r, a, x = 0) => [s * x, r * sin(a) - 0.21, r * cos(a)];
    extrude(g, F, [[0.093, 0.091], [0.116, 0.244], [0.118, 0.343], [0.069, 0.366], [0, 0.366]], 28, 0.119, 0.86, 14, 1);
    for (let j = 0; j < 3; j++) boom(g, [s * 0.296, -0.67, (j - 1) * 0.24], [s * 0.222, -0.25, 0], 0.033, 6);
  }
  const id = g.group((t) => product(rotation(Y, t * 0.26, 1, [0, -0.21, 0]), rotation(X, 0.62 + 0.14 * sin(0.65 * t))));
  const h = 0.092;
  const bowl = (r: number, a: number, offset = 0): Vec3 => circle(r, a, h + 0.413 * r * r + offset);
  g.use(id, [0, 0.153, 0]);
  extrude(g, circle, [[0.22, -0.086], [0.238, 0.026], [0.207, 0.094], [0, 0.135]], 32, 0.086, 0.79, 18, 1);
  const segments = g.scaleCount(64, 28);
  const ringsCount = g.scaleCount(16, 8);
  for (let i = 0; i < segments; i++) {
    const a = turn(i, segments);
    const b = turn(i + 1, segments);
    for (let j = 0; j < ringsCount; j++) {
      const r = 0.143 + (0.84 * j) / ringsCount;
      const s = 0.143 + (0.84 * (j + 1)) / ringsCount;
      const A = bowl(r, a);
      const B = bowl(s, a);
      const C = bowl(s, b);
      const D = bowl(r, b);
      g.quad(A, B, C, D, j % 2 ? 0.115 : 0.13, 0.6);
      g.line(A, B, i % 3 ? 0.35 : 0.85, i % 3 ? 0.8 : 1.12);
      g.line(B, C, j % 4 ? 0.32 : 0.88, j % 4 ? 0.78 : 1.15);
      if (i % 2 === 0) g.dot(A, 1.43, 0.65);
    }
  }
  for (let j = 0; j < 4; j++) ring(g, (r, a, off = 0) => bowl(r, a, off), 0.986, -0.014 * j, 0.86, 1, 96);
  g.offset = [0, 0.436, 0];
  for (let i = 0; i < 4; i++) {
    const a = turn(i, 4) + 0.34;
    boom(g, bowl(0.827, a), circle(0.048, a, 0.859), 0.019, 10);
    beacon(g, bowl(0.984, a), 0.88);
  }
  extrude(g, circle, [[0.061, 0.729], [0.094, 0.83], [0.071, 0.946], [0, 0.971]], 24, 0.129, 0.97, 12, 1);
  beacon(g, [0, 0.98, 0], 1.25);
  const beams = g.scaleCount(72, 24);
  for (let i = 0; i < beams; i++) {
    const a = R(0, TAU);
    const r = R(0.235, 0.968);
    guide(g, bowl(r, a), [0, 0.762, 0], 12, 0.14, 0.32);
  }
}

// 6. 山海测绘 (Relief Topographic Survey — building levels, maps, 3D assets)
function buildTerrain(g: Draft): void {
  const R = g.random;
  const n = g.density < 0.6 ? 48 : 88;
  const seed = R(-11, 9);
  const y0 = -0.329;
  const water = -0.211;
  const bumps: Array<[number, number, number, number]> = [
    [-0.21, 0.06, 0.726, 0.38],
    [0.351, -0.123, 0.51, 0.29],
    [0.46, 0.38, 0.44, 0.33],
    [-0.43, -0.45, 0.38, 0.34],
  ];
  function height(x: number, z: number): number {
    let h = -0.28;
    for (const [a, b, r, s] of bumps) h += r * exp(-((x - a) ** 2 + (z - b) ** 2) / (s * s));
    let k = 0.174;
    for (let j = 1; j <= 4; j++) {
      const f = 5.47 * 2.09 ** j;
      h += k * (1 - abs(cos(x * f + z * 3.21 + seed) * sin(z * f - x * 3.78) - 0.17) - 0.492);
      k *= 0.51;
    }
    return max(water, h - 0.152 * (x * x + z * z));
  }
  const rows: Vec3[][] = Array.from({ length: n + 1 }, (_, i) =>
    Array.from({ length: n + 1 }, (_, j) => {
      const x = ((i * 2) / n - 1) * 0.984;
      const z = ((j * 2) / n - 1) * 0.856;
      return [x, height(x, z), z] as Vec3;
    })
  );
  g.offset = [0, -0.26, 0];
  block(g, [0, y0 - 0.062, 0], 2.021, 0.062, 1.774, 0, 0.83);
  const gridLines = g.density < 0.6 ? 20 : 36;
  for (let k = 0; k <= gridLines; k++) {
    const x = (k * 2) / gridLines - 1;
    g.line([x, y0, -0.88], [x, y0, 0.88], 0.26, 0.78);
    g.line([-1, y0, 0.88 * x], [1, y0, 0.88 * x], 0.26, 0.78);
  }
  g.offset = [0, 0.11, 0];
  const tri = (a: Vec3, b: Vec3, c: Vec3) => {
    const lo = Math.min(a[1], b[1], c[1]);
    const hi = max(a[1], b[1], c[1]);
    const v = (a[1] + b[1] + c[1]) / 3;
    g.tri(a, b, c, hi === water ? 0.053 : 0.104 + v * 0.195, 0.56 + v * 0.48);
    for (let l = Math.ceil(lo / 0.048); l * 0.048 < hi; l++) {
      const h = l * 0.048;
      const ps: Vec3[] = [];
      for (const [p, q] of [[a, b], [b, c], [c, a]] as Array<[Vec3, Vec3]>) {
        if ((p[1] <= h) !== (q[1] <= h)) ps.push(interp(p, q, (h - p[1]) / (q[1] - p[1])));
      }
      if (ps.length === 2) g.line(ps[0], ps[1], l % 4 === 0 ? 1.25 : 0.71, l % 4 === 0 ? 1.43 : 0.84, ps[0][0], 0.12, 0.86);
    }
  };
  for (let i = 0; i < n; i++) {
    for (let j = 0; j < n; j++) {
      const a = rows[i][j];
      const b = rows[i + 1][j];
      const c = rows[i + 1][j + 1];
      const d = rows[i][j + 1];
      tri(a, b, c);
      tri(a, c, d);
      if (i % 2 === 0) g.line(a, d, 0.223, 0.69);
      if (j % 2 === 0) g.line(a, b, 0.223, 0.69);
      if ((i * j) % 6 === 0) g.dot(a, 0.97, 0.39, i / n, 0.12);
    }
  }
  for (const [x, z] of bumps) {
    const y = height(x, z);
    const p: Vec3 = [x, y + 0.012, z];
    const q = mad(p, Y, 0.21);
    g.line(p, q, 1.12, 1.23);
    beacon(g, q);
    const F: FrameFn = (r, a, h = 0) => add(circle(r, a, h), q);
    ring(g, F, 0.051, 0, 0.9, 0.98, 24);
    ring(g, F, 0.074, 0, 0.47, 0.85, 28);
    g.dot(p, 4.8, 1.86);
    g.arc(F, 0.096, 0.018, 0.16, 3.7, 1.13, 1, 0.54, 0, 24);
  }
}

// 7. 涡扇引擎 (Turbofan Engine — running commands, builds, playtest)
function buildTurbine(g: Draft): void {
  const R = g.random;
  const count = g.density < 0.6 ? 18 : 26;
  const spin = g.spin(Z, 1.15);
  g.use(spin);
  extrude(g, forward, [[0, -1.0], [0.084, -0.92], [0.084, 0.88], [0.112, 1.02], [0.076, 1.11], [0, 1.15]], 40, 0.14, 0.9, 12, 1);
  const disks: Array<[number, number, number]> = [
    [-0.728, 0.41, 18],
    [-0.526, 0.384, 17],
    [-0.32, 0.345, 16],
    [-0.08, 0.312, 16],
    [0.149, 0.328, 18],
    [0.391, 0.413, 20],
    [0.736, 0.662, count],
  ];
  for (let k = 0; k < disks.length; k++) {
    const [h, r, nRaw] = disks[k];
    const n = g.density < 0.6 ? Math.max(10, Math.round(nRaw * 0.65)) : nRaw;
    const fan = k === 6;
    const off: Vec3 = [0, 0, (k - 3) * 0.176];
    g.use(spin, off);
    extrude(g, forward, [[0.08, h - 0.077], [0.153, h - 0.046], [0.16, h + 0.013], [0.086, h + 0.117]], 36, 0.12, 0.7, 12, 1);
    const bladeSteps = g.density < 0.6 ? 5 : 8;
    for (let i = 0; i < n; i++) {
      const a = turn(i, n);
      const b = TAU / n;
      const blade = (u: number, v: number): Vec3 => {
        const x = 0.148 + u * (r - 0.149);
        const s = a + b * (v * (0.73 + 0.215 * u) + 1.46 * u * u);
        return forward(x, s, h + 0.024 * u + 0.104 * (v - 0.5) * (1.67 - 0.78 * u) + 0.043 * sin(PI * u));
      };
      let prev: Vec3[] | undefined;
      for (let j = 0; j <= bladeSteps; j++) {
        const u = j / bladeSteps;
        const row = [blade(u, 0), blade(u, 0.5), blade(u, 1)];
        if (prev) {
          for (let t = 0; t < 2; t++) {
            g.quad(prev[t], prev[t + 1], row[t + 1], row[t], fan ? 0.198 : 0.119, 0.68);
            g.line(prev[t], row[t], t ? 0.3 : 0.9, t ? 0.67 : 1.02, u, 0.48, 0.75);
          }
          g.line(prev[2], row[2], 0.62, 0.88);
        }
        if (j % 4 === 0) g.path(row, 0.86, 1);
        prev = row;
      }
    }
    g.use(0, off);
    extrude(g, forward, [[r + 0.009, h - 0.053], [r + 0.009, h + 0.054], [r + 0.034, h + 0.054], [r + 0.034, h - 0.053]], 64, 0.076, 0.86, 32, 1);
    if (fan) datum(g, forward, r + 0.047, h + 0.076, 120);
  }
  g.use(0, [0, 0, -0.69]);
  extrude(g, forward, [[0.406, -0.782], [0.381, -0.912], [0.29, -1.12], [0.274, -1.12], [0.291, -0.83]], 44, 0.13, 0.91, 20, 1);
  g.use(0, [0, 0, 0.685]);
  extrude(g, forward, [[0.695, 0.778], [0.737, 0.826], [0.753, 0.912], [0.728, 0.984], [0.702, 0.987], [0.671, 0.942], [0.674, 0.859]], 72, 0.091, 0.93, 14);
  for (let i = 0; i < 16; i++) {
    const a = turn(i, 16);
    g.offset = forward(0.23, a, 0);
    const pts = disks.map(([h, r]) => forward(r + 0.069, a, h));
    g.path(pts, 0.64, 0.94);
    for (let j = 0; j < 6; j++) {
      guide(g, pts[j], pts[j + 1], 8, 0.58, 0.34);
      g.dot(pts[j], 2.97, 1.44);
    }
  }
}

// ===== 5 BESPOKE GAMECRAFT AGENT FORMS =====

// 8. 点火校准 (Boot Ignition Gimbal — booting)
function buildIgnition(g: Draft): void {
  const R = g.random;
  heart(g, 1.05);

  // 4 high-speed orthogonal locking gimbals that converge tightly during boot
  const gimbals: Array<[Vec3, number, number, number]> = [
    [[0, 1, 0.12], 0.42, 0.95, 1.05],
    [[1, 0.15, 0.2], 0.64, -0.78, 0.95],
    [[0.2, 0.1, 1], 0.86, 0.64, 1.1],
    [[-0.6, 0.75, 0.28], 1.04, -0.52, 0.92],
  ];
  for (let i = 0; i < gimbals.length; i++) {
    const [axis, r, speed, energy] = gimbals[i];
    const P = plane(axis);
    const gid = wobble(g, axis, speed, randomUnit(R), 0.09, i * 1.1);
    g.use(gid, mul(axis, (i - 1.5) * 0.14));
    track(g, P, r, 0, 0, TAU, 16 + i * 4, energy);
    // 4 cardinal lock calipers on each gimbal
    for (let c = 0; c < 4; c++) {
      const a = phase(c, 4) + i * 0.4;
      const p1 = P(r - 0.06, a, 0);
      const p2 = P(r + 0.085, a, 0);
      g.line(p1, p2, 1.55, 1.45, c / 4, 0.45, 0.95);
      sparkNode(g, p2, R, 1.2);
    }
  }

  // Converging radial ignition needles streaming inward toward the core
  const streamGroup = g.spin(norm([0.2, 1, 0.1]), 0.45);
  const needles = g.scaleCount(180, 72);
  for (let i = 0; i < needles; i++) {
    const dir = randomUnit(R);
    const r0 = R(0.28, 0.56);
    const r1 = R(0.82, 1.12);
    g.use(streamGroup, mul(dir, 0.45));
    g.curve((u) => mul(dir, r1 - (r1 - r0) * u), 8, R(0.32, 0.88), R(0.7, 1.25), 0.65, R(), R(0.35, 0.98));
  }
}

// 9. 精密准星 (Precision Hexagonal Verification Reticle — verifying)
function buildReticle(g: Draft): void {
  const R = g.random;
  const tilt = rotation(X, 0.28);

  // Outer rotating hexagonal optical frame
  const gOuter = g.group((t) => product(tilt, rotation(Z, t * 0.24)));
  g.use(gOuter, [0, 0, 0.12]);
  const hexVerts = (r: number, z = 0): Vec3[] =>
    Array.from({ length: 6 }, (_, i) => {
      const a = phase(i, 6) + PI / 6;
      return [cos(a) * r, sin(a) * r, z];
    });
  for (const [r, z, powVal, w] of [
    [1.04, 0, 1.25, 1.45],
    [0.98, 0.04, 0.55, 0.85],
    [0.98, -0.04, 0.55, 0.85],
    [0.74, 0.02, 0.88, 1.1],
  ] as Array<[number, number, number, number]>) {
    const pts = hexVerts(r, z);
    g.path(pts, powVal, w, true, 0.22, 0, 0.78);
    for (let i = 0; i < 6; i++) {
      g.dot(pts[i], 2.8, 1.9, i / 6, 0.3, 0.95);
    }
  }
  // Connect front & back hex corners + precision tick marks
  const outerFront = hexVerts(1.04, 0.05);
  const outerBack = hexVerts(1.04, -0.05);
  for (let i = 0; i < 6; i++) {
    g.line(outerFront[i], outerBack[i], 0.95, 1.15, i / 6, 0.25, 0.88);
    const a = phase(i, 6) + PI / 6;
    g.line([cos(a) * 0.74, sin(a) * 0.74, 0], [cos(a) * 1.04, sin(a) * 1.04, 0], 0.75, 1.0, i / 6, 0.32, 0.9);
  }
  datum(g, forward, 0.88, 0, 96);

  // Counter-rotating inner caliper rings & orthogonal crosshairs
  const gInner = g.group((t) => product(tilt, rotation(Z, -t * 0.42)));
  g.use(gInner, [0, 0, -0.1]);
  for (let k = 0; k < 4; k++) {
    const a = phase(k, 4);
    g.arc(forward, 0.58, 0, a + 0.14, PI / 2 - 0.28, 1.15, 1.35, -0.35, k * 0.25, 22, 0.86);
    g.arc(forward, 0.44, 0.03, a - 0.1, PI / 2 - 0.32, 0.72, 0.95, 0.38, k * 0.25, 18, 0.62);
    // Crisp target crosshair ticks
    g.line([cos(a) * 0.24, sin(a) * 0.24, 0], [cos(a) * 0.7, sin(a) * 0.7, 0], 1.2, 1.25, k / 4, 0.48, 0.96);
    g.dot([cos(a) * 0.58, sin(a) * 0.58, 0], 3.2, 2.2, k / 4, 0.4, 0.98);
  }

  // Sweeping vertical laser verification plane oscillating across the target
  const gScan = g.group((t) => product(tilt, rotation(Y, 0, 1, [0, sin(t * 1.9) * 0.68, 0])));
  g.use(gScan, [0, 0.25, 0]);
  const scanBars = g.scaleCount(24, 10);
  for (let i = 0; i <= scanBars; i++) {
    const u = (i / scanBars) * 2 - 1;
    const x = u * 0.78;
    const zSpan = sqrt(max(0.02, 1 - u * u)) * 0.36;
    g.line([x, 0, -zSpan], [x, 0, zSpan], 0.85, 1.1, abs(u), 0.55, 0.92);
  }
  g.line([-0.82, 0, 0], [0.82, 0, 0], 1.65, 1.65, 0, 0.65, 0.98);

  // Central locked diamond core + verification telemetry sparks
  const gCore = g.group((t) => product(tilt, rotation(Y, t * 0.7)));
  g.use(gCore);
  polyhedron(g, 0.2, 0, 1.35, 1.2);
  const probes = g.scaleCount(260, 90);
  for (let i = 0; i < probes; i++) {
    const a = R(0, TAU);
    const r = R(0.24, 0.92);
    g.dot([cos(a) * r, sin(a) * r, R(-0.18, 0.18)], R(0.9, 2.1), R(0.24, 0.86), R(), 0.28, R(0.45, 0.98));
  }
  g.use(0);
  g.dot(O, 10, 4.2, 0, 0, 0.98);
  g.dot(O, 28, 0.6, 0, 0, 0.7);
}

// 10. 警戒棱镜 (Sharp Alert Prism & Hazard Brackets — attention / approval / error)
function buildAlert(g: Draft): void {
  const R = g.random;

  // Outer sharp rotating octahedron cage
  const gOct = g.group((t, beat) =>
    product(rotation(X, 0.35 + 0.12 * sin(t * 2.2)), rotation(Y, t * 0.88, 1 + 0.04 * sin(t * 5.2) + beat * 0.06))
  );
  g.use(gOct, [0, 0.14, 0]);
  const octVerts: Vec3[] = [
    [0, 1.02, 0],
    [0, -1.02, 0],
    [0.88, 0, 0],
    [-0.88, 0, 0],
    [0, 0, 0.88],
    [0, 0, -0.88],
  ];
  const octEdges: Array<[number, number]> = [
    [0, 2], [0, 3], [0, 4], [0, 5],
    [1, 2], [1, 3], [1, 4], [1, 5],
    [2, 4], [4, 3], [3, 5], [5, 2],
  ];
  for (const [i, j] of octEdges) {
    // Double parallel crisp prism rails for unmistakable sharp silhouette
    g.curve((u) => interp(octVerts[i], octVerts[j], u), 14, 1.45, 1.55, 0.52, (i + j) * 0.08, 0.9);
    const aIn = mul(octVerts[i], 0.86);
    const bIn = mul(octVerts[j], 0.86);
    g.curve((u) => interp(aIn, bIn, u), 10, 0.68, 0.95, -0.45, (i + j) * 0.08, 0.45);
  }
  for (const v of octVerts) sparkNode(g, v, R, 1.45);

  // Counter-spinning inner sharp tetrahedron core
  const gTet = g.group((t) =>
    product(rotation(Z, t * 1.1), rotation(Y, -t * 1.35, 1 + 0.07 * sin(t * 6.4)))
  );
  g.use(gTet, [0, -0.14, 0]);
  const tetVerts: Vec3[] = [
    [0.54, 0.54, 0.54],
    [0.54, -0.54, -0.54],
    [-0.54, 0.54, -0.54],
    [-0.54, -0.54, 0.54],
  ];
  const tetEdges: Array<[number, number]> = [
    [0, 1], [0, 2], [0, 3], [1, 2], [2, 3], [3, 1],
  ];
  for (const [i, j] of tetEdges) {
    g.curve((u) => interp(tetVerts[i], tetVerts[j], u), 12, 1.7, 1.6, 0.72, i * 0.2, 0.98);
  }
  for (const v of tetVerts) g.dot(v, 3.8, 2.8, R(), 0.5, 0.99);

  // Pulsing segmented equatorial hazard rings + alert spikes
  const gRing = g.group((t) => product(rotation(X, 0.48), rotation(Y, -t * 0.72, 1 + 0.06 * sin(t * 5.8))));
  g.use(gRing, [0, 0, 0.22]);
  for (let seg = 0; seg < 6; seg++) {
    const a = phase(seg, 6);
    g.arc(circle, 1.06, 0, a, TAU / 12, 1.25, 1.6, 0.6, seg / 6, 14, 0.92);
    g.arc(circle, 0.94, 0.06 * sign(seg), a + 0.08, TAU / 15, 0.75, 1.05, -0.5, seg / 6, 10, 0.55);
  }
  const sparks = g.scaleCount(340, 110);
  for (let i = 0; i < sparks; i++) {
    const u = randomUnit(R);
    const r = R(0.22, 0.98);
    g.line(mul(u, r), mul(u, r + R(0.03, 0.09)), R(0.3, 0.95), R(0.7, 1.3), R(), 0.62, R(0.4, 0.99));
  }
  g.use(0);
  g.dot(O, 14, 5.6, 0, 0, 0.99);
  g.dot(O, 36, 0.85, 0, 0, 0.72);
}

// 11. 断链寻址 (Severed Reconnecting Orbital Arcs — reconnecting)
function buildReconnect(g: Draft): void {
  const R = g.random;

  // Three distinct severed orbital clusters pulled apart along outward vectors by `separate`
  const clusters: Array<[Vec3, number, number]> = [
    [norm([0.85, 0.42, 0.25]), 0.42, 0],
    [norm([-0.78, 0.5, -0.32]), -0.36, TAU / 3],
    [norm([0.08, -0.88, 0.45]), 0.32, (2 * TAU) / 3],
  ];
  for (let c = 0; c < clusters.length; c++) {
    const [dir, speed, baseAngle] = clusters[c];
    const gid = g.group((t) => product(rotation(X, 0.34), rotation(Y, t * speed + sin(t * 2.1 + c) * 0.14)));
    g.use(gid, mul(dir, 0.62));
    for (let layer = 0; layer < 3; layer++) {
      const r = 0.56 + layer * 0.21;
      const span = 0.74 - layer * 0.06;
      const a0 = baseAngle + layer * 0.18;
      const h = (layer - 1) * 0.11;
      g.arc(circle, r, h, a0, span, 1.15 - layer * 0.15, 1.4 - layer * 0.12, speed * 1.6, c / 3, 28, 0.72 + layer * 0.08);
      g.arc(circle, r - 0.024, h, a0 + 0.04, span * 0.85, 0.45, 0.82, 0, 0, 20, 0.38);
      // Glowing severed endpoints searching for handshake
      const pStart = circle(r, a0, h);
      const pEnd = circle(r, a0 + span, h);
      sparkNode(g, pStart, R, 1.35);
      sparkNode(g, pEnd, R, 1.35);
      // Faint dotted handshake search arc reaching into the gap
      for (let d = 1; d <= 5; d++) {
        const pt = circle(r, a0 + span + d * 0.075, h);
        g.dot(pt, 1.9 - d * 0.2, 0.95 - d * 0.14, d * 0.18 + c * 0.3, 0.85, 0.94);
      }
    }
    const localMotes = g.scaleCount(110, 40);
    for (let m = 0; m < localMotes; m++) {
      const a = baseAngle + R(-0.1, 0.85);
      const r = R(0.45, 1.02);
      g.dot(circle(r, a, R(-0.18, 0.18)), R(0.8, 2.0), R(0.24, 0.85), R(), 0.45, R(0.35, 0.95));
    }
  }

  // Pulsing dim core heartbeat waiting for lock
  const gCore = g.spin(Y, 0.55);
  g.use(gCore);
  polyhedron(g, 0.2, 0, 0.95, 1.05);
  g.use(0);
  g.dot(O, 10, 3.6, 0, 0, 0.96);
  g.dot(O, 28, 0.55, 0, 0, 0.65);
}

// 12. 完成收束 (Radiant Completion Bloom — done)
function buildBloom(g: Draft): void {
  const R = g.random;
  heart(g, 0.95);

  // Harmonic twin confirmation halos
  const gHalo1 = g.group((t) => product(rotation(X, 0.46), rotation(Y, t * 0.32)));
  g.use(gHalo1, [0, 0.12, 0]);
  track(g, circle, 0.92, 0, 0, TAU, 36, 1.15);
  ring(g, circle, 1.06, 0.03, 0.95, 1.35, 84);
  ring(g, circle, 1.06, -0.03, 0.55, 0.88, 72);

  const gHalo2 = g.group((t) => product(rotation(X, -0.58), rotation(Z, -t * 0.28)));
  g.use(gHalo2, [0, -0.12, 0]);
  ring(g, circle, 0.74, 0, 0.9, 1.2, 64);
  for (let i = 0; i < 12; i++) {
    const a = phase(i, 12);
    const p1 = circle(0.28, a, 0);
    const p2 = circle(0.98, a, 0.14 * sin(a * 3));
    g.curve((u) => interp(p1, p2, u), 10, 0.72, 1.0, 0.42, i / 12, 0.88);
    sparkNode(g, p2, R, 1.15);
  }

  // Radiant star-field sparkles expanding cleanly from center
  const gStars = g.spin(Y, 0.18);
  const count = g.scaleCount(640, 200);
  for (let i = 0; i < count; i++) {
    const dir = randomUnit(R);
    const r = R(0.24, 1.08);
    g.use(gStars, mul(dir, 0.28));
    g.dot(mul(dir, r), R(0.85, 2.5), R(0.26, 1.25), R(), 0.34, R(0.45, 0.99));
  }
}

interface FormMeta {
  build: (g: Draft) => void;
  scale: number;
  pitch: number;
  yaw: number;
  spinRate: number;
  beacon: number;
  limit: number;
  splitFit: number;
  offsetY: number;
  blueBias: number;
}

const FORM_SPECS: Record<LumenFormId, FormMeta> = {
  core: { build: buildCore, scale: 1.0, pitch: 0, yaw: 0, spinRate: 0.08, beacon: 1.0, limit: 0.67, splitFit: 0.25, offsetY: 0, blueBias: 0 },
  ignition: { build: buildIgnition, scale: 0.98, pitch: 0.18, yaw: 0, spinRate: 0.22, beacon: 1.1, limit: 0, splitFit: 0.22, offsetY: 0, blueBias: 0 },
  galaxy: { build: buildGalaxy, scale: 1.06, pitch: 0, yaw: 0, spinRate: 0.06, beacon: 0.78, limit: 0.67, splitFit: 0.16, offsetY: 0, blueBias: 0.15 },
  flux: { build: buildFlux, scale: 1.05, pitch: 0, yaw: 0, spinRate: 0.06, beacon: 0.62, limit: 0.7, splitFit: 0.17, offsetY: 0, blueBias: 0.08 },
  lattice: { build: buildLattice, scale: 0.95, pitch: 0, yaw: 0, spinRate: 0.05, beacon: 0.68, limit: 0.63, splitFit: 0.24, offsetY: 0.02, blueBias: 0 },
  antenna: { build: buildAntenna, scale: 0.98, pitch: 0.3, yaw: -0.68, spinRate: 0.09, beacon: 0.25, limit: 0, splitFit: 0.16, offsetY: 0.06, blueBias: 1 },
  terrain: { build: buildTerrain, scale: 0.94, pitch: 0.54, yaw: -0.52, spinRate: 0.07, beacon: 0.18, limit: 0, splitFit: 0.16, offsetY: 0.1, blueBias: 1 },
  turbine: { build: buildTurbine, scale: 0.96, pitch: 0.28, yaw: 0.82, spinRate: 0.08, beacon: 0.22, limit: 0, splitFit: 0.22, offsetY: 0, blueBias: 0.9 },
  reticle: { build: buildReticle, scale: 1.0, pitch: 0.12, yaw: 0, spinRate: 0.06, beacon: 0.48, limit: 0.45, splitFit: 0.18, offsetY: 0, blueBias: 0.85 },
  alert: { build: buildAlert, scale: 0.98, pitch: 0.14, yaw: 0, spinRate: 0.14, beacon: 0.82, limit: 0, splitFit: 0.22, offsetY: 0, blueBias: 0 },
  reconnect: { build: buildReconnect, scale: 1.0, pitch: 0.62, yaw: 0.2, spinRate: 0.12, beacon: 0.58, limit: 0, splitFit: 0.22, offsetY: 0, blueBias: 0 },
  bloom: { build: buildBloom, scale: 1.02, pitch: 0.12, yaw: 0, spinRate: 0.07, beacon: 0.95, limit: 0.5, splitFit: 0.2, offsetY: 0, blueBias: 0.5 },
};

const MODEL_CACHE = new Map<string, LumenModel>();

export function getLumenModel(formId: LumenFormId, lod: LumenLod = "full"): LumenModel {
  const key = `${formId}:${lod}`;
  const cached = MODEL_CACHE.get(key);
  if (cached) return cached;

  const spec = FORM_SPECS[formId] || FORM_SPECS.core;
  const density = lod === "compact" ? 0.28 : lod === "medium" ? 0.42 : 0.88;
  const draft = new Draft(0, density);
  spec.build(draft);
  const built: LumenModel = {
    ...draft.finish(),
    formId,
    lod,
    scale: spec.scale,
    pitch: spec.pitch,
    yaw: spec.yaw,
    spinRate: spec.spinRate,
    beacon: spec.beacon,
    limit: spec.limit,
    splitFit: spec.splitFit,
    offsetY: spec.offsetY,
    blueBias: spec.blueBias,
  };
  MODEL_CACHE.set(key, built);
  return built;
}

export function clearLumenModelCache(): void {
  MODEL_CACHE.clear();
}
