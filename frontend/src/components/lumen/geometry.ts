// Pure TypeScript geometry & procedural drafting primitives ported from Lumen-Hologram.
// Local coordinates use +Y as up; all 4x4 matrices are column-major.

export type Vec3 = [number, number, number];
export type Mat4 = number[];
export type FrameFn = (r: number, a: number, h?: number) => Vec3;
export type MotionFn = (t: number, beat: number, separate: number) => Mat4;

export const TAU = Math.PI * 2;
export const PI = Math.PI;
export const { sin, cos, abs, sqrt, pow, exp, max, min, atan2, floor } = Math;

export const X: Vec3 = [1, 0, 0];
export const Y: Vec3 = [0, 1, 0];
export const Z: Vec3 = [0, 0, 1];
export const O: Vec3 = [0, 0, 0];

export const clamp = (x: number, lo = 0, hi = 1): number => max(lo, min(x, hi));
export const mix = (a: number, b: number, f: number): number => a + (b - a) * f;
export const ease = (x: number): number => {
  const c = clamp(x);
  return c * c * (3 - 2 * c);
};

export const add = (a: Vec3, b: Vec3): Vec3 => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
export const sub = (a: Vec3, b: Vec3): Vec3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
export const mul = (a: Vec3, t: number): Vec3 => [a[0] * t, a[1] * t, a[2] * t];
export const mad = (a: Vec3, b: Vec3, t: number): Vec3 => [a[0] + b[0] * t, a[1] + b[1] * t, a[2] + b[2] * t];
export const interp = (a: Vec3, b: Vec3, t: number): Vec3 => [
  mix(a[0], b[0], t),
  mix(a[1], b[1], t),
  mix(a[2], b[2], t),
];
export const cross = (a: Vec3, b: Vec3): Vec3 => [
  a[1] * b[2] - a[2] * b[1],
  a[2] * b[0] - a[0] * b[2],
  a[0] * b[1] - a[1] * b[0],
];
export const dot = (a: Vec3, b: Vec3): number => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
export const len = (a: Vec3): number => sqrt(dot(a, a));
export const norm = (a: Vec3): Vec3 => mul(a, 1 / (len(a) || 1));
export const rotateY = (a: Vec3, t: number): Vec3 => [
  a[0] * cos(t) + a[2] * sin(t),
  a[1],
  a[2] * cos(t) - a[0] * sin(t),
];
export const circle: FrameFn = (r, a, h = 0) => [r * cos(a), h, r * sin(a)];
export const globe = (r: number, a: number, lat: number): Vec3 => [
  r * cos(lat) * cos(a),
  r * sin(lat),
  r * cos(lat) * sin(a),
];
export const forward: FrameFn = (r, t, h = 0) => [r * cos(t), r * sin(t), h];
export const turn = (i: number, n: number): number => (i * TAU) / n;

export const plane = (axis: Vec3, origin: Vec3 = O, ref?: Vec3): FrameFn => {
  const w = norm(axis);
  const u = norm(cross(ref || (abs(w[1]) < 0.98 ? Y : Z), w));
  const v = cross(w, u);
  return (r: number, a: number, h = 0): Vec3 =>
    mad(mad(mad(origin, u, cos(a) * r), v, sin(a) * r), w, h);
};

export type RngFn = (a?: number, b?: number) => number;

export function rng(seed: number): RngFn {
  let n = seed | 0;
  return (a = 0, b = 1): number => {
    n |= 0;
    n = (n + 0x6d2b79f5) | 0;
    let t = Math.imul(n ^ (n >>> 15), 1 | n);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return a + (b - a) * (((t ^ (t >>> 14)) >>> 0) / 4294967296);
  };
}

export const identity = (): Mat4 => [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];

export function rotation(axis: Vec3, angle: number, scale = 1, translation: Vec3 = O): Mat4 {
  const [x, y, z] = norm(axis);
  const c = cos(angle) * scale;
  const s = sin(angle) * scale;
  const f = scale - c;
  return [
    x * x * f + c, x * y * f + z * s, x * z * f - y * s, 0,
    x * y * f - z * s, y * y * f + c, y * z * f + x * s, 0,
    x * z * f + y * s, y * z * f - x * s, z * z * f + c, 0,
    translation[0], translation[1], translation[2], 1,
  ];
}

export function product(a: Mat4, b: Mat4): Mat4 {
  const m: number[] = new Array(16);
  let idx = 0;
  for (let i = 0; i < 16; i += 4) {
    for (let j = 0; j < 4; j++) {
      m[idx++] =
        a[j] * b[i] +
        a[4 + j] * b[i + 1] +
        a[8 + j] * b[i + 2] +
        a[12 + j] * b[i + 3];
    }
  }
  return m;
}

export const MAX_GROUPS = 24;
export const STRIDE = 16;
export const FACE_STRIDE = 12;

class GrowableFloatBuffer {
  data: Float32Array;
  end = 0;

  constructor(size: number) {
    this.data = new Float32Array(size);
  }

  grow(n: number): void {
    if (this.end + n <= this.data.length) return;
    let nextLen = this.data.length * 2;
    while (this.end + n > nextLen) nextLen *= 2;
    const next = new Float32Array(nextLen);
    next.set(this.data);
    this.data = next;
  }

  finish(): Float32Array {
    return this.data.slice(0, this.end);
  }
}

export interface DraftOutput {
  lines: Float32Array;
  faces: Float32Array;
  motions: MotionFn[];
  seed: number;
}

// Procedural luminous line / dot / surface builder with per-group animation matrices
// and explosion vectors for smooth expansion and GPU vertex-shader morphing.
export class Draft {
  seed: number;
  density: number;
  random: RngFn;
  private strokes: GrowableFloatBuffer;
  private surfaces: GrowableFloatBuffer;
  motions: MotionFn[];
  part = 0;
  offset: Vec3 = O;
  hue = 0.44;

  constructor(seed = 0, density = 1) {
    this.seed = seed;
    this.density = clamp(density, 0.25, 1);
    this.random = rng(seed + 149);
    const initialStrokes = Math.max(2048, Math.round(16384 * this.density));
    this.strokes = new GrowableFloatBuffer(STRIDE * initialStrokes);
    this.surfaces = new GrowableFloatBuffer(FACE_STRIDE * 1024);
    this.motions = [identity];
  }

  scaleCount(n: number, minimum = 1): number {
    return Math.max(minimum, Math.round(n * this.density));
  }

  group(fn: MotionFn = identity): number {
    if (this.motions.length >= MAX_GROUPS) {
      throw new Error("Exceeded Lumen matrix palette");
    }
    this.part = this.motions.push(fn) - 1;
    this.offset = O;
    return this.part;
  }

  spin(axis: Vec3, speed: number, start = 0, wave = 0): number {
    return this.group((t, beat) => rotation(axis, start + t * speed, 1 + wave * beat));
  }

  use(i = 0, offset: Vec3 = O): this {
    this.part = i;
    this.offset = offset;
    return this;
  }

  line(
    a: Vec3,
    b: Vec3,
    power = 0.55,
    width = 0.88,
    phase = 0,
    flow = 0,
    hue = this.hue
  ): void {
    const buf = this.strokes;
    buf.grow(STRIDE);
    let i = buf.end;
    const d = buf.data;
    const o = this.offset;
    d[i++] = a[0]; d[i++] = a[1]; d[i++] = a[2]; d[i++] = width;
    d[i++] = b[0]; d[i++] = b[1]; d[i++] = b[2]; d[i++] = power;
    d[i++] = this.part; d[i++] = phase; d[i++] = flow; d[i++] = hue;
    d[i++] = o[0]; d[i++] = o[1]; d[i++] = o[2]; d[i++] = 0;
    buf.end = i;
  }

  dot(p: Vec3, size = 2, power = 1.1, phase = 0, flow = 0, hue = this.hue): void {
    this.line(p, p, power, size, phase, flow, hue);
  }

  path(
    points: Vec3[],
    power = 0.58,
    width = 0.9,
    closed = false,
    flow = 0,
    phase = 0,
    hue = this.hue
  ): void {
    const n = points.length - (closed ? 0 : 1);
    for (let i = 0; i < n; i++) {
      this.line(points[i], points[(i + 1) % points.length], power, width, phase + i / Math.max(1, n), flow, hue);
    }
  }

  curve(
    fn: (u: number) => Vec3,
    n: number,
    power = 0.58,
    width = 0.9,
    flow = 0,
    phase = 0,
    hue = this.hue
  ): void {
    const segs = Math.max(2, Math.round(n * (0.55 + 0.45 * this.density)));
    let prev = fn(0);
    for (let i = 1; i <= segs; i++) {
      const p = fn(i / segs);
      this.line(prev, p, power, width, phase + i / segs, flow, hue);
      prev = p;
    }
  }

  arc(
    frame: FrameFn,
    r: number,
    h: number,
    start: number,
    angle: number,
    power = 0.45,
    width = 0.92,
    flow = 0,
    phase = 0,
    n = 0,
    hue = this.hue
  ): void {
    const segs = n || max(3, Math.ceil(abs(angle) * sqrt(max(0.05, r)) * 30));
    this.curve((t) => frame(r, start + t * angle, h), segs, power, width, flow, phase, hue);
  }

  tri(a: Vec3, b: Vec3, c: Vec3, power = 0.15, hue = this.hue, etch = 0): void {
    const buf = this.surfaces;
    buf.grow(FACE_STRIDE * 3);
    const d = buf.data;
    const o = this.offset;
    let i = buf.end;
    for (const p of [a, b, c]) {
      d[i++] = p[0]; d[i++] = p[1]; d[i++] = p[2]; d[i++] = power;
      d[i++] = this.part; d[i++] = hue; d[i++] = etch; d[i++] = 0;
      d[i++] = o[0]; d[i++] = o[1]; d[i++] = o[2]; d[i++] = 0;
    }
    buf.end = i;
  }

  quad(a: Vec3, b: Vec3, c: Vec3, d: Vec3, power = 0.15, hue = this.hue, etch = 0): void {
    this.tri(a, b, c, power, hue, etch);
    this.tri(a, c, d, power, hue, etch);
  }

  finish(): DraftOutput {
    return {
      lines: this.strokes.finish(),
      faces: this.surfaces.finish(),
      motions: this.motions,
      seed: this.seed,
    };
  }
}

// Structural drafting helpers
export const ring = (
  g: Draft,
  F: FrameFn,
  r: number,
  h: number,
  u = 0.64,
  w = 1,
  n = 72
): void => g.arc(F, r, h, 0, TAU, u, w, 0, 0, n);

export function extrude(
  g: Draft,
  F: FrameFn,
  profile: Array<[number, number]>,
  n = 48,
  light = 0.08,
  edge = 0.63,
  lines = 8,
  etch = 0,
  phase = 0
): void {
  const segs = Math.max(8, Math.round(n * (0.5 + 0.5 * g.density)));
  let last: Vec3[] | undefined;
  for (let j = 0; j < profile.length; j++) {
    const [r, h] = profile[j];
    const row: Vec3[] = [];
    for (let i = 0; i < segs; i++) row.push(F(r, phase + turn(i, segs), h));
    if (r && edge > 0) g.path(row, edge, j === 0 ? 1.08 : 0.83, true, 0, 0, 0.69);
    if (last) {
      const step = lines ? Math.max(1, Math.round(segs / lines)) : 0;
      for (let i = 0; i < segs; i++) {
        const k = (i + 1) % segs;
        if (light > 0) g.quad(last[i], last[k], row[k], row[i], light, 0.47, etch);
        if (step && i % step === 0) g.line(last[i], row[i], edge * 0.58, 0.86);
      }
    }
    last = row;
  }
}

function rectVerts(center: Vec3, w: number, d: number, a = 0): Vec3[] {
  const x = w / 2;
  const z = d / 2;
  const raw: Vec3[] = [[-x, 0, -z], [x, 0, -z], [x, 0, z], [-x, 0, z]];
  return raw.map((p) => add(center, rotateY(p, a)));
}

export function block(
  g: Draft,
  p: Vec3,
  w: number,
  h: number,
  d: number,
  a = 0,
  k = 1,
  etch = 0,
  taper = 1
): [Vec3[], Vec3[]] {
  const A = rectVerts(p, w, d, a);
  const B = rectVerts(mad(p, Y, h), w * taper, d * taper, a);
  for (let i = 0; i < 4; i++) {
    const j = (i + 1) % 4;
    g.quad(A[i], A[j], B[j], B[i], 0.065 * k, 0.45, etch);
    g.line(A[i], B[i], k * 0.66, 0.92, 0, 0, 0.6);
  }
  g.quad(B[0], B[1], B[2], B[3], 0.14 * k, 0.72);
  g.path(B, k * 1.02, 1, true, 0, 0, 0.83);
  g.path(A, k * 0.45, 0.86, true);
  return [A, B];
}

export function beacon(g: Draft, p: Vec3, size = 1, rate = 0.35): void {
  g.dot(p, size * 3.5, 2.46, g.random(), rate, 0.97);
  g.dot(p, size * 8.5, 0.28, g.random(), rate, 0.74);
  g.dot(p, size * 16, 0.052);
}

export function datum(g: Draft, F: FrameFn, r: number, h: number, n = 96): void {
  ring(g, F, r, h, 0.4, 0.84, Math.max(48, n));
  const ticks = g.scaleCount(n, 36);
  const d = TAU / ticks;
  for (let i = 0; i < ticks; i++) {
    const a = d * i;
    const f = i % 10 === 0 ? 1 : i % 5 === 0 ? 0.61 : 0.23;
    g.line(F(r + 0.012, a, h), F(r + 0.012 + 0.049 * f, a, h), 0.22 + f * 0.94, f > 0.5 ? 1.23 : 0.84);
    if (f === 1) {
      g.arc(F, r - 0.014, h, a, d * 4, 0.69, 1.46, 0.21, i / ticks);
      g.dot(F(r - 0.014, a, h), 2.8, 1.18);
    }
  }
}

export function guide(g: Draft, a: Vec3, b: Vec3, n = 14, k = 0.5, rate = 0.23): void {
  g.curve((f) => interp(a, b, f), n, k, 0.86, rate, g.random(), 0.82);
}

export function boom(g: Draft, a: Vec3, b: Vec3, width = 0.03, n = 12): void {
  const N = norm(sub(b, a));
  const U = norm(cross(N, abs(N[1]) > 0.95 ? Z : Y));
  const V = cross(N, U);
  const corners = [add(U, V), sub(U, V), mul(add(U, V), -1), sub(V, U)].map((v) => mul(v, width * 0.5));
  const segs = Math.max(4, Math.round(n * (0.55 + 0.45 * g.density)));
  let prev = corners.map((v) => add(a, v));
  for (let i = 1; i <= segs; i++) {
    const pts = corners.map((v) => add(interp(a, b, i / segs), v));
    for (let j = 0; j < 4; j++) {
      g.line(prev[j], pts[j], 0.71, 0.96, i / segs, 0.26);
      g.line(prev[j], pts[(j + 1) % 4], 0.27, 0.76);
    }
    g.path(pts, 0.39, 0.8, true);
    prev = pts;
  }
}
