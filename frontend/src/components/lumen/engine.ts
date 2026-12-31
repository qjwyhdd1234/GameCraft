// Standalone, leak-free WebGL2 Lumen hologram engine for GameCraft React surfaces.
// Features:
// - Transparent premultiplied-alpha compositing + dark/light theme adaptation
// - Multi-palette smooth RGB interpolation across all 12+ GameCraft agent states
// - Fast GPU vertex-shader morphing with rapid-state debounce (240ms)
// - Directional audio reactivity (listening inward vs speaking outward)
// - Boot ignition gather animation & click/wake pressure-wave pulse
// - Automatic document.hidden pause, prefers-reduced-motion support, and full GPU dispose()

import {
  MAX_GROUPS,
  STRIDE,
  FACE_STRIDE,
  clamp,
  mix,
  ease,
  rotation,
  product,
  X,
  Y,
} from "./geometry";
import {
  COMMON_GLSL,
  STROKE_VERT_GLSL,
  STROKE_FRAG_GLSL,
  FACE_VERT_GLSL,
  FACE_FRAG_GLSL,
  SCREEN_VERT_GLSL,
  FILTER_FRAG_GLSL,
  GRADE_FRAG_GLSL,
} from "./shaders";
import { getLumenModel, type LumenLod, type LumenModel } from "./forms";
import { getLumenProfile, type LumenStateProfile, type Rgb01 } from "./profiles";

interface ProgramBundle {
  program: WebGLProgram;
  u: Record<string, WebGLUniformLocation | null>;
}

interface RenderTarget {
  texture: WebGLTexture;
  fbo: WebGLFramebuffer;
  w: number;
  h: number;
  rb: WebGLRenderbuffer | null;
}

interface GeometrySlot {
  vao: WebGLVertexArrayObject;
  vbo: WebGLBuffer;
  lines: WebGLBuffer;
}

function linkProgram(
  gl: WebGL2RenderingContext,
  vs: string,
  fs: string,
  label: string
): ProgramBundle {
  const program = gl.createProgram();
  if (!program) throw new Error(`${label} / failed to create program`);

  const compiled: WebGLShader[] = [];
  try {
    for (const [type, text] of [
      [gl.VERTEX_SHADER, vs],
      [gl.FRAGMENT_SHADER, fs],
    ] as const) {
      const shader = gl.createShader(type);
      if (!shader) throw new Error(`${label} / failed to create shader`);
      gl.shaderSource(shader, `#version 300 es\n${COMMON_GLSL}\n${text}`);
      gl.compileShader(shader);
      if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
        const log = gl.getShaderInfoLog(shader) || "compile error";
        gl.deleteShader(shader);
        throw new Error(`${label} / ${log}`);
      }
      gl.attachShader(program, shader);
      compiled.push(shader);
    }
    gl.linkProgram(program);
    for (const s of compiled) {
      gl.detachShader(program, s);
      gl.deleteShader(s);
    }
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
      const log = gl.getProgramInfoLog(program) || "link error";
      gl.deleteProgram(program);
      throw new Error(`${label} / ${log}`);
    }
  } catch (err) {
    for (const s of compiled) {
      try { gl.deleteShader(s); } catch {}
    }
    try { gl.deleteProgram(program); } catch {}
    throw err;
  }

  const u: Record<string, WebGLUniformLocation | null> = {};
  const count = gl.getProgramParameter(program, gl.ACTIVE_UNIFORMS) as number;
  for (let i = 0; i < count; i++) {
    const info = gl.getActiveUniform(program, i);
    if (info) {
      u[info.name.replace("[0]", "")] = gl.getUniformLocation(program, info.name);
    }
  }
  return { program, u };
}

function createTarget(
  gl: WebGL2RenderingContext,
  w: number,
  h: number,
  withDepth: boolean,
  useFloat: boolean
): RenderTarget {
  const texture = gl.createTexture();
  const fbo = gl.createFramebuffer();
  if (!texture || !fbo) throw new Error("Failed to allocate WebGL2 target");

  gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
  gl.bindTexture(gl.TEXTURE_2D, texture);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  gl.texStorage2D(gl.TEXTURE_2D, 1, useFloat ? gl.RGBA16F : gl.RGBA8, w, h);
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0);

  let rb: WebGLRenderbuffer | null = null;
  if (withDepth) {
    rb = gl.createRenderbuffer();
    if (!rb) throw new Error("Failed to allocate depth renderbuffer");
    gl.bindRenderbuffer(gl.RENDERBUFFER, rb);
    gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT24, w, h);
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, rb);
  }
  if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
    gl.deleteFramebuffer(fbo);
    gl.deleteTexture(texture);
    if (rb) gl.deleteRenderbuffer(rb);
    throw new Error("Framebuffer incomplete");
  }
  return { texture, fbo, w, h, rb };
}

function bindAttrib(
  gl: WebGL2RenderingContext,
  idx: number,
  stride: number,
  start: number,
  divisor: number
): void {
  gl.enableVertexAttribArray(idx);
  gl.vertexAttribPointer(idx, 4, gl.FLOAT, false, stride * 4, start * 4);
  gl.vertexAttribDivisor(idx, divisor);
}

function expandInstances(array: Float32Array, count: number): Float32Array {
  const n = array.length;
  if (n === count * STRIDE) return array;
  const padded = new Float32Array(count * STRIDE);
  padded.set(array);
  if (n > 0) {
    for (let k = n; k < padded.length; k += STRIDE) {
      const start = k % n;
      for (let i = 0; i < STRIDE; i++) padded[k + i] = array[start + i];
      padded[k + 7] = 0; // hide padded clones cleanly
    }
  }
  return padded;
}

function rgbToHsv(c: Rgb01): [number, number, number] {
  const r = c[0], g = c[1], b = c[2];
  const mx = Math.max(r, g, b);
  const mn = Math.min(r, g, b);
  const d = mx - mn;
  let h = 0;
  if (d > 1e-5) {
    if (mx === r) h = ((g - b) / d + (g < b ? 6 : 0)) / 6;
    else if (mx === g) h = ((b - r) / d + 2) / 6;
    else h = ((r - g) / d + 4) / 6;
  }
  const s = mx > 1e-5 ? d / mx : 0;
  return [h, s, mx];
}

function hsvToRgb(h: number, s: number, v: number): Rgb01 {
  const i = Math.floor(h * 6);
  const f = h * 6 - i;
  const p = v * (1 - s);
  const q = v * (1 - f * s);
  const t = v * (1 - (1 - f) * s);
  switch (((i % 6) + 6) % 6) {
    case 0: return [v, t, p];
    case 1: return [q, v, p];
    case 2: return [p, v, t];
    case 3: return [p, q, v];
    case 4: return [t, p, v];
    default: return [v, p, q];
  }
}

// Perceptual shortest-arc HSV interpolation so same-form color shifts stay vivid and silky
function lerpVividRgb(cur: Rgb01, target: Rgb01, k: number): void {
  const [h1, s1, v1] = rgbToHsv(cur);
  const [h2, s2, v2] = rgbToHsv(target);
  if (v1 < 1e-4 || v2 < 1e-4) {
    cur[0] += (target[0] - cur[0]) * k;
    cur[1] += (target[1] - cur[1]) * k;
    cur[2] += (target[2] - cur[2]) * k;
    return;
  }
  let dh = h2 - h1;
  if (dh > 0.5) dh -= 1;
  if (dh < -0.5) dh += 1;
  if (Math.abs(dh) >= 0.34) {
    cur[0] += (target[0] - cur[0]) * k;
    cur[1] += (target[1] - cur[1]) * k;
    cur[2] += (target[2] - cur[2]) * k;
    return;
  }
  const next = hsvToRgb(((h1 + dh * k) % 1 + 1) % 1, s1 + (s2 - s1) * k, v1 + (v2 - v1) * k);
  cur[0] = next[0];
  cur[1] = next[1];
  cur[2] = next[2];
}

function computeCameraBlock(
  model: LumenModel,
  time: number,
  angle: number,
  yawIn: number,
  pitchIn: number,
  separate: number,
  voice: number
): Float32Array {
  const shape = angle - (model.birth || 0);
  const base = model.spinRate;
  const limited = model.limit;
  const turnVal = limited ? limited * Math.sin((shape * base) / limited) : base * shape;
  const yaw = model.yaw + yawIn + turnVal;
  const pitch = model.pitch + pitchIn;
  const scale = model.scale * (1 - (model.splitFit || 0.19) * separate);
  const shift: [number, number, number] = [0, model.offsetY || 0, 0];
  const matrix = product(rotation(X, pitch, scale, shift), rotation(Y, yaw));
  const block = model.block || (model.block = new Float32Array(MAX_GROUPS * 16));
  for (let i = 0; i < model.motions.length; i++) {
    block.set(product(matrix, model.motions[i](time, voice, separate)), i * 16);
  }
  return block;
}

export function tryAcquireWebGL2(canvas: HTMLCanvasElement): WebGL2RenderingContext | null {
  try {
    const raw = canvas.getContext("webgl2", {
      alpha: true,
      premultipliedAlpha: true,
      antialias: false,
      depth: false,
      stencil: false,
      preserveDrawingBuffer: false,
      powerPreference: "high-performance",
    }) as WebGL2RenderingContext | null;
    if (
      !raw ||
      typeof raw.createProgram !== "function" ||
      typeof raw.createVertexArray !== "function" ||
      typeof raw.texStorage2D !== "function" ||
      typeof raw.drawArraysInstanced !== "function"
    ) {
      return null;
    }
    return raw;
  } catch {
    return null;
  }
}

export interface LumenEngineOptions {
  canvas: HTMLCanvasElement;
  initialStateKey: string;
  sizeCss: number;
  lod?: LumenLod;
  lightTheme?: boolean;
  reducedMotion?: boolean;
}

const DEBOUNCE_MS = 230;

export class LumenEngine {
  private canvas: HTMLCanvasElement;
  private gl: WebGL2RenderingContext;
  private useFloat: boolean;
  private hdr: number;
  private lod: LumenLod;
  private bloomLevels: number;
  private strokes: ProgramBundle;
  private faces: ProgramBundle;
  private filter: ProgramBundle;
  private grade: ProgramBundle;
  private blankVao: WebGLVertexArrayObject;
  private lineVao: WebGLVertexArrayObject;
  private slots: [GeometrySlot, GeometrySlot];
  private targets: RenderTarget[] = [];

  private currentModel: LumenModel;
  private incomingModel: LumenModel | null = null;
  private pendingProfile: LumenStateProfile | null = null;
  private activeProfile: LumenStateProfile;
  private incomingProfile: LumenStateProfile | null = null;
  private count = 0;

  private rafId = 0;
  private lastTs = 0;
  private disposed = false;
  private contextLost = false;
  private pausedHidden = false;
  private reducedMotion: boolean;
  private sizeCss: number;
  private lightTheme: boolean;

  private debounceTimer: number | null = null;

  // Dynamic simulation state
  private simTime = 0;
  private simAngle = 0;
  private morphProgress = 0;
  private morphDuration = 0.6;
  private bridgeKind = 4;
  private speed = 1;
  private separate = 0;
  private twist = 0;
  private wave = 0;
  private light = 1;
  private voiceSmooth = 0;
  private voiceTarget = 0;
  private voiceDir = 0;
  private bootGather = 0;
  private yaw = 0;
  private pitch = 0;
  private goalYaw = 0;
  private goalPitch = 0;
  private parallaxX = 0;
  private parallaxY = 0;
  private tapAge = 3;
  private tapAmpScale = 1;
  private impulse: [number, number, number, number] = [0, 0, 8, 0];
  private synapticCooldown = 2.4;
  private alertBeatPhase = 0;

  // Smooth interpolated RGB palettes
  private curLow: Rgb01;
  private curHigh: Rgb01;
  private curHot: Rgb01;
  private targetLow: Rgb01;
  private targetHigh: Rgb01;
  private targetHot: Rgb01;

  private onVisibilityChange: () => void;
  private onContextLost: (e: Event) => void;
  private onContextRestored: () => void;

  constructor(opts: LumenEngineOptions) {
    const gl = tryAcquireWebGL2(opts.canvas);
    if (!gl) {
      throw new Error("WebGL2 unavailable");
    }
    this.canvas = opts.canvas;
    this.gl = gl;
    this.sizeCss = Math.max(20, opts.sizeCss);
    this.lod = opts.lod ?? (this.sizeCss < 40 ? "compact" : this.sizeCss < 96 ? "medium" : "full");
    this.bloomLevels = this.lod === "compact" ? 3 : this.lod === "medium" ? 4 : 7;
    this.lightTheme = Boolean(opts.lightTheme);
    this.reducedMotion = Boolean(opts.reducedMotion);

    this.useFloat = Boolean(
      gl.getExtension("EXT_color_buffer_float") || gl.getExtension("EXT_color_buffer_half_float")
    );
    this.hdr = this.useFloat ? 1 : 0.218;

    this.strokes = linkProgram(gl, STROKE_VERT_GLSL, STROKE_FRAG_GLSL, "lumen-strokes");
    this.faces = linkProgram(gl, FACE_VERT_GLSL, FACE_FRAG_GLSL, "lumen-faces");
    this.filter = linkProgram(gl, SCREEN_VERT_GLSL, FILTER_FRAG_GLSL, "lumen-filter");
    this.grade = linkProgram(gl, SCREEN_VERT_GLSL, GRADE_FRAG_GLSL, "lumen-grade");

    const blankVao = gl.createVertexArray();
    const lineVao = gl.createVertexArray();
    if (!blankVao || !lineVao) throw new Error("Failed to create VAO");
    this.blankVao = blankVao;
    this.lineVao = lineVao;

    const makeSlot = (): GeometrySlot => {
      const vao = gl.createVertexArray();
      const vbo = gl.createBuffer();
      const lines = gl.createBuffer();
      if (!vao || !vbo || !lines) throw new Error("Failed to allocate WebGL buffers");
      gl.bindVertexArray(vao);
      gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
      for (let j = 0; j < 3; j++) bindAttrib(gl, j, FACE_STRIDE, j * 4, 0);
      return { vao, vbo, lines };
    };
    this.slots = [makeSlot(), makeSlot()];

    gl.bindVertexArray(this.blankVao);
    gl.useProgram(this.grade.program);
    const samplers = ["original", "halfRes", "quarterRes", "eighthRes", "broad", "aura", "mist"];
    samplers.forEach((key, idx) => {
      if (this.grade.u[key]) gl.uniform1i(this.grade.u[key], idx);
    });
    if (this.grade.u.hdr) gl.uniform1f(this.grade.u.hdr, this.hdr);
    if (this.grade.u.bloomLevels) gl.uniform1i(this.grade.u.bloomLevels, this.bloomLevels);

    gl.useProgram(this.filter.program);
    if (this.filter.u.source) gl.uniform1i(this.filter.u.source, 0);
    gl.clearColor(0, 0, 0, 0);

    const profile = getLumenProfile(opts.initialStateKey);
    this.activeProfile = profile;
    this.curLow = [...profile.colorLow];
    this.curHigh = [...profile.colorHigh];
    this.curHot = [...profile.colorHot];
    this.targetLow = [...profile.colorLow];
    this.targetHigh = [...profile.colorHigh];
    this.targetHot = [...profile.colorHot];
    this.speed = profile.speed;
    this.separate = profile.separate;
    this.twist = profile.twist;
    this.wave = profile.wave;
    this.light = profile.light;
    this.voiceDir = profile.voiceDir;
    this.bootGather = profile.bootGather && !this.reducedMotion ? 1.0 : 0;

    this.currentModel = getLumenModel(profile.formId, this.lod);
    this.currentModel.birth = 0;
    this.resize(this.sizeCss);
    this.prepare(this.currentModel, null);
    if (profile.pulseOnEnter) this.tap(0, 0);

    this.onVisibilityChange = () => {
      this.pausedHidden = typeof document !== "undefined" && document.hidden;
      if (!this.pausedHidden && !this.disposed && !this.reducedMotion && !this.rafId) {
        this.lastTs = 0;
        this.rafId = window.requestAnimationFrame(this.loop);
      }
    };
    this.onContextLost = (e: Event) => {
      e.preventDefault();
      this.contextLost = true;
    };
    this.onContextRestored = () => {
      this.contextLost = false;
    };

    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", this.onVisibilityChange);
      this.pausedHidden = document.hidden;
    }
    this.canvas.addEventListener("webglcontextlost", this.onContextLost);
    this.canvas.addEventListener("webglcontextrestored", this.onContextRestored);

    if (this.reducedMotion) {
      this.drawFrame();
    } else if (!this.pausedHidden) {
      this.rafId = window.requestAnimationFrame(this.loop);
    }
  }

  resize(sizeCss: number): void {
    if (this.disposed || this.contextLost) return;
    this.sizeCss = Math.max(20, sizeCss);
    const dpr = Math.min(typeof window !== "undefined" ? window.devicePixelRatio || 1 : 1, 2);
    // Supersample compact 24-32px capsule orbs to >= 76px backing buffer for Retina hairline sharpness
    const minPx = this.lod === "compact" ? 76 : 32;
    const px = Math.max(minPx, Math.round(this.sizeCss * (this.lod === "compact" ? Math.max(dpr, 2.5) : dpr)));
    if (px === this.canvas.width && px === this.canvas.height && this.targets.length === this.bloomLevels) {
      return;
    }
    this.canvas.width = px;
    this.canvas.height = px;

    const gl = this.gl;
    for (const t of this.targets) {
      gl.deleteFramebuffer(t.fbo);
      gl.deleteTexture(t.texture);
      if (t.rb) gl.deleteRenderbuffer(t.rb);
    }
    this.targets = Array.from({ length: this.bloomLevels }, (_, i) =>
      createTarget(gl, Math.max(1, px >> i), Math.max(1, px >> i), i === 0, this.useFloat)
    );
    if (this.reducedMotion) this.drawFrame();
  }

  setLightTheme(isLight: boolean): void {
    if (this.lightTheme === isLight) return;
    this.lightTheme = isLight;
    if (this.reducedMotion && !this.disposed) this.drawFrame();
  }

  setEnergy(energy: number): void {
    this.voiceTarget = clamp(Number.isFinite(energy) ? energy : 0, 0, 1);
  }

  setPointer(nx: number, ny: number): void {
    this.goalYaw = clamp(nx, -1, 1) * 0.42;
    this.goalPitch = clamp(ny, -1, 1) * 0.32;
    this.parallaxX = clamp(nx, -1, 1) * 0.5;
    this.parallaxY = clamp(ny, -1, 1) * 0.5;
  }

  tap(x = 0, y = 0, ampScale = 1): void {
    this.tapAge = 0;
    this.tapAmpScale = clamp(ampScale, 0.15, 1.35);
    this.impulse = [x, y, 0, this.tapAmpScale];
  }

  setState(stateKey: string): void {
    if (this.disposed) return;
    const next = getLumenProfile(stateKey);
    if (next === this.activeProfile && !this.pendingProfile && !this.incomingProfile) {
      return;
    }

    if (this.debounceTimer !== null) {
      window.clearTimeout(this.debounceTimer);
      this.debounceTimer = null;
    }

    const applyNow = () => {
      if (this.disposed) return;
      this.applyProfile(next);
    };

    if (this.reducedMotion || next.immediate || next.formId === this.activeProfile.formId) {
      applyNow();
    } else {
      this.debounceTimer = window.setTimeout(() => {
        this.debounceTimer = null;
        applyNow();
      }, DEBOUNCE_MS);
    }
  }

  private applyProfile(next: LumenStateProfile): void {
    this.activeProfile = next;
    this.voiceDir = next.voiceDir;
    this.bootGather = next.bootGather && !this.reducedMotion ? 1.0 : 0;
    if (next.pulseOnEnter) {
      this.tap(0, 0);
    }

    // Same geometry form (e.g. idle <-> awake, listening <-> speaking): smooth palette/motion shift only
    if (next.formId === this.currentModel.formId && !this.incomingModel) {
      this.targetLow = [...next.colorLow];
      this.targetHigh = [...next.colorHigh];
      this.targetHot = [...next.colorHot];
      if (this.reducedMotion) {
        this.curLow = [...next.colorLow];
        this.curHigh = [...next.colorHigh];
        this.curHot = [...next.colorHot];
        this.separate = next.separate;
        this.twist = next.twist;
        this.wave = next.wave;
        this.light = next.light;
        this.drawFrame();
      }
      return;
    }

    if (this.reducedMotion) {
      this.currentModel = getLumenModel(next.formId, this.lod);
      this.currentModel.birth = this.simAngle;
      this.incomingModel = null;
      this.incomingProfile = null;
      this.pendingProfile = null;
      this.morphProgress = 0;
      this.separate = next.separate;
      this.twist = next.twist;
      this.wave = next.wave;
      this.light = next.light;
      this.curLow = [...next.colorLow];
      this.curHigh = [...next.colorHigh];
      this.curHot = [...next.colorHot];
      this.targetLow = [...next.colorLow];
      this.targetHigh = [...next.colorHigh];
      this.targetHot = [...next.colorHot];
      this.prepare(this.currentModel, null);
      this.drawFrame();
      return;
    }

    if (this.incomingModel) {
      // Queue only the latest destination; accelerate current morph cleanly
      this.pendingProfile = next;
      return;
    }

    this.incomingProfile = next;
    this.incomingModel = getLumenModel(next.formId, this.lod);
    this.incomingModel.birth = this.simAngle;
    this.morphProgress = 0;
    this.morphDuration = next.morphSec;
    this.bridgeKind = next.bridgeKind;
    this.targetLow = [...next.colorLow];
    this.targetHigh = [...next.colorHigh];
    this.targetHot = [...next.colorHot];
    this.prepare(this.currentModel, this.incomingModel);
    // Subtle optical phase ripple stitches form + color transition organically
    if (!next.pulseOnEnter) {
      this.tap(0, 0, 0.42);
    }
  }

  private prepare(A: LumenModel, B: LumenModel | null): void {
    if (this.disposed || this.contextLost) return;
    const gl = this.gl;
    const count = Math.max(A.lines.length, B ? B.lines.length : 0) / STRIDE;
    gl.bindVertexArray(this.lineVao);
    for (let i = 0; i < 2; i++) {
      const item = i === 1 && B ? B : A;
      const slot = this.slots[B ? i : 0];
      gl.bindBuffer(gl.ARRAY_BUFFER, slot.lines);
      if (!i || B) {
        gl.bufferData(gl.ARRAY_BUFFER, expandInstances(item.lines, count), gl.STATIC_DRAW);
      }
      for (let j = 0; j < 4; j++) bindAttrib(gl, j + i * 4, STRIDE, j * 4, 1);
      if (item.faces.length && (!i || B)) {
        gl.bindBuffer(gl.ARRAY_BUFFER, slot.vbo);
        gl.bufferData(gl.ARRAY_BUFFER, item.faces, gl.STATIC_DRAW);
      }
    }
    gl.bindVertexArray(this.blankVao);
    this.count = count;
  }

  private loop = (ts: number): void => {
    this.rafId = 0;
    if (this.disposed || this.pausedHidden) return;
    const dt = this.lastTs ? Math.min(0.05, Math.max(0.001, (ts - this.lastTs) / 1000)) : 1 / 60;
    this.lastTs = ts;

    if (!this.contextLost) {
      this.step(dt);
      this.drawFrame();
    }

    if (!this.disposed && !this.pausedHidden && !this.reducedMotion) {
      this.rafId = window.requestAnimationFrame(this.loop);
    }
  };

  private step(dt: number): void {
    const p = this.activeProfile;
    const fast = 1 - Math.exp(-dt * 8.5);
    // Smooth inertial spin-up & coast-down (especially noticeable entering/leaving turbofan running)
    const speedRate = p.speed > this.speed ? 4.4 : 2.6;
    const speedBlend = 1 - Math.exp(-dt * speedRate);
    const slow = 1 - Math.exp(-dt * 4.2);

    this.speed = mix(this.speed, p.speed, speedBlend);
    this.separate = mix(this.separate, p.separate, slow);
    this.twist = mix(this.twist, p.twist, slow);
    this.wave = mix(this.wave, p.wave, slow);

    // Living micro-dynamics:
    // - attention: double-beat heartbeat ("lub-dub") light emphasis
    // - thinking / editing / verifying: periodic gentle synaptic core wave so the AI feels alive
    let dynamicLight = p.light;
    if (p.formId === "alert") {
      this.alertBeatPhase = (this.alertBeatPhase + dt * 1.15) % 1;
      const b1 = Math.exp(-Math.pow((this.alertBeatPhase - 0.14) * 16, 2));
      const b2 = Math.exp(-Math.pow((this.alertBeatPhase - 0.31) * 18, 2)) * 0.72;
      dynamicLight = p.light * (0.9 + 0.32 * (b1 + b2));
    } else if (p.formId === "galaxy" || p.formId === "lattice" || p.formId === "reticle") {
      this.synapticCooldown -= dt;
      if (this.synapticCooldown <= 0 && !this.incomingModel && this.tapAge > 1.8) {
        this.tap(0, 0, 0.34);
        this.synapticCooldown = p.formId === "galaxy" ? 2.6 : 3.2;
      }
    }

    this.light = mix(this.light, dynamicLight, fast);
    this.voiceSmooth = mix(this.voiceSmooth, this.voiceTarget, 1 - Math.exp(-dt * 11));
    this.yaw = mix(this.yaw, this.goalYaw, fast);
    this.pitch = mix(this.pitch, this.goalPitch, fast);

    const elapsed = dt * this.speed * (1 + this.voiceSmooth * 0.45);
    this.simTime += elapsed;
    this.simAngle += elapsed;

    if (this.bootGather > 0) {
      this.bootGather = Math.max(0, this.bootGather - dt / 0.92);
    }

    if (this.tapAge < 2.2) {
      this.tapAge += dt;
      const t = this.tapAge;
      this.impulse[2] = t * 1.85;
      this.impulse[3] = Math.exp(-1.75 * t) * Math.min(1, t * 14) * this.tapAmpScale;
    } else {
      this.impulse[3] = 0;
    }

    if (!this.incomingModel) {
      lerpVividRgb(this.curLow, this.targetLow, slow);
      lerpVividRgb(this.curHigh, this.targetHigh, slow);
      lerpVividRgb(this.curHot, this.targetHot, slow);
    } else {
      const dur = this.pendingProfile ? Math.min(0.32, this.morphDuration * 0.55) : this.morphDuration;
      this.morphProgress += dt / Math.max(0.22, dur);
      if (this.morphProgress >= 1) {
        this.currentModel = this.incomingModel;
        this.incomingModel = null;
        if (this.incomingProfile) {
          this.curLow = [...this.incomingProfile.colorLow];
          this.curHigh = [...this.incomingProfile.colorHigh];
          this.curHot = [...this.incomingProfile.colorHot];
        }
        this.incomingProfile = null;
        this.morphProgress = 0;
        const queued = this.pendingProfile;
        this.pendingProfile = null;
        if (queued) {
          this.applyProfile(queued);
        } else {
          this.prepare(this.currentModel, null);
        }
      }
    }
  }

  private drawFrame(): void {
    const gl = this.gl;
    if (!this.targets.length || this.count <= 0) return;

    const A = this.currentModel;
    const B = this.incomingModel;
    const { w, h } = this.targets[0];
    const scale = Math.min(w, h) * (this.lod === "compact" ? 0.425 : 0.37);
    const frame = [w, h, scale, h * 0.5];
    const prog = B ? clamp(this.morphProgress, 0, 1) : 0;

    // Hairline calibration: compact 26px capsule uses crisp readable rings + clean luminance punch
    const strokeBoost =
      this.lod === "compact" ? 1.06 : this.sizeCss < 96 ? 0.92 : this.sizeCss < 160 ? 0.96 : 1.0;
    const compactBrightness = this.lod === "compact" ? 1.38 : this.sizeCss < 96 ? 1.24 : 1.0;
    const flareScale = this.lod === "compact" ? 0.48 : this.sizeCss < 96 ? 0.58 : this.sizeCss < 160 ? 0.78 : 0.92;

    const timeFx = [this.simTime, this.separate, this.voiceSmooth, this.lightTheme ? 1 : 0];
    const look = [A.blueBias, B ? B.blueBias : A.blueBias, prog, this.light * compactBrightness];
    const beaconMix = mix(A.beacon, B ? B.beacon : A.beacon, ease(prog)) * (1 - 3.6 * prog * (1 - prog));
    const viewFx = [this.parallaxX, this.parallaxY, scale, beaconMix];
    const audioFx = [this.voiceDir, this.bootGather, strokeBoost, flareScale];

    const colLowB = B && this.incomingProfile ? this.incomingProfile.colorLow : this.curLow;
    const colHighB = B && this.incomingProfile ? this.incomingProfile.colorHigh : this.curHigh;
    const colHotB = B && this.incomingProfile ? this.incomingProfile.colorHot : this.curHot;

    const usePass = (bundle: ProgramBundle) => {
      gl.useProgram(bundle.program);
      const u = bundle.u;
      if (u.frame) gl.uniform4fv(u.frame, frame);
      if (u.timeFx) gl.uniform4fv(u.timeFx, timeFx);
      if (u.look) gl.uniform4fv(u.look, look);
      if (u.viewFx) gl.uniform4fv(u.viewFx, viewFx);
      if (u.shapeFx) gl.uniform4f(u.shapeFx, this.twist, this.wave, 0, this.bridgeKind);
      if (u.audioFx) gl.uniform4fv(u.audioFx, audioFx);
      if (u.impulse) gl.uniform4fv(u.impulse, this.impulse);
      if (u.uColorLow) gl.uniform3fv(u.uColorLow, this.curLow);
      if (u.uColorHigh) gl.uniform3fv(u.uColorHigh, this.curHigh);
      if (u.uColorHot) gl.uniform3fv(u.uColorHot, this.curHot);
      if (u.uColorLowB) gl.uniform3fv(u.uColorLowB, colLowB);
      if (u.uColorHighB) gl.uniform3fv(u.uColorHighB, colHighB);
      if (u.uColorHotB) gl.uniform3fv(u.uColorHotB, colHotB);
      return u;
    };

    const m1 = computeCameraBlock(A, this.simTime, this.simAngle, this.yaw, this.pitch, this.separate, this.voiceSmooth);
    const m2 = B
      ? computeCameraBlock(B, this.simTime, this.simAngle, this.yaw, this.pitch, this.separate, this.voiceSmooth)
      : m1;

    gl.viewport(0, 0, w, h);
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.targets[0].fbo);
    gl.depthMask(true);
    gl.disable(gl.BLEND);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.enable(gl.DEPTH_TEST);
    gl.depthFunc(gl.LEQUAL);

    let hasFaces = false;
    const facePass = (
      which: 0 | 1,
      model: LumenModel | null,
      matrix: Float32Array,
      opacity: number,
      low: Rgb01,
      high: Rgb01,
      hot: Rgb01
    ) => {
      if (!model || !model.faces.length || opacity <= 0.001) return;
      const u = usePass(this.faces);
      if (u.ma) gl.uniformMatrix4fv(u.ma, false, matrix);
      if (u.opacity) gl.uniform1f(u.opacity, opacity);
      if (u.gain) gl.uniform1f(u.gain, this.hdr);
      if (u.uFaceLow) gl.uniform3fv(u.uFaceLow, low);
      if (u.uFaceHigh) gl.uniform3fv(u.uFaceHigh, high);
      if (u.uFaceHot) gl.uniform3fv(u.uFaceHot, hot);
      gl.bindVertexArray(this.slots[which].vao);
      gl.drawArrays(gl.TRIANGLES, 0, model.faces.length / FACE_STRIDE);
      hasFaces = true;
    };
    facePass(0, A, m1, 1 - ease(prog / 0.32), this.curLow, this.curHigh, this.curHot);
    facePass(1, B, m2, ease((prog - 0.68) / 0.32), colLowB, colHighB, colHotB);

    gl.depthMask(false);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE);
    const uStroke = usePass(this.strokes);
    if (uStroke.ma) gl.uniformMatrix4fv(uStroke.ma, false, m1);
    if (uStroke.mb) gl.uniformMatrix4fv(uStroke.mb, false, m2);
    if (uStroke.gain) gl.uniform1f(uStroke.gain, this.hdr);
    gl.bindVertexArray(this.lineVao);
    gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, this.count);

    if (hasFaces) {
      gl.depthFunc(gl.GREATER);
      if (uStroke.gain) gl.uniform1f(uStroke.gain, this.hdr * 0.098);
      gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, this.count);
    }

    gl.disable(gl.DEPTH_TEST);
    gl.disable(gl.BLEND);
    gl.bindVertexArray(this.blankVao);

    // Multi-level Kawase-like bloom pyramid
    gl.activeTexture(gl.TEXTURE0);
    gl.useProgram(this.filter.program);
    for (let i = 1; i < this.targets.length; i++) {
      const dest = this.targets[i];
      const src = this.targets[i - 1];
      gl.bindFramebuffer(gl.FRAMEBUFFER, dest.fbo);
      gl.viewport(0, 0, dest.w, dest.h);
      gl.bindTexture(gl.TEXTURE_2D, src.texture);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    }

    // Final transparent premultiplied-alpha optical grade pass
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.viewport(0, 0, w, h);
    usePass(this.grade);
    for (let i = 0; i < this.targets.length; i++) {
      gl.activeTexture(gl.TEXTURE0 + i);
      gl.bindTexture(gl.TEXTURE_2D, this.targets[i].texture);
    }
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    gl.activeTexture(gl.TEXTURE0);
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    if (this.rafId) {
      window.cancelAnimationFrame(this.rafId);
      this.rafId = 0;
    }
    if (this.debounceTimer !== null) {
      window.clearTimeout(this.debounceTimer);
      this.debounceTimer = null;
    }
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", this.onVisibilityChange);
    }
    this.canvas.removeEventListener("webglcontextlost", this.onContextLost);
    this.canvas.removeEventListener("webglcontextrestored", this.onContextRestored);

    const gl = this.gl;
    try {
      for (const t of this.targets) {
        gl.deleteFramebuffer(t.fbo);
        gl.deleteTexture(t.texture);
        if (t.rb) gl.deleteRenderbuffer(t.rb);
      }
      this.targets = [];
      for (const slot of this.slots) {
        gl.deleteVertexArray(slot.vao);
        gl.deleteBuffer(slot.vbo);
        gl.deleteBuffer(slot.lines);
      }
      gl.deleteVertexArray(this.blankVao);
      gl.deleteVertexArray(this.lineVao);
      gl.deleteProgram(this.strokes.program);
      gl.deleteProgram(this.faces.program);
      gl.deleteProgram(this.filter.program);
      gl.deleteProgram(this.grade.program);
    } catch {
      // Ignore cleanup errors if context was already lost
    }
  }
}
