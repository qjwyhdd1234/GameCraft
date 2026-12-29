export interface SpriteFrameRect {
  name: string;
  x: number;
  y: number;
  w: number;
  h: number;
  durationMs: number;
}

export interface SpriteAnchor {
  name: string;
  u: number;
  v: number;
}

export interface SpriteAnimationMeta {
  schema: "gamecraft" | "aseprite";
  title: string;
  image: string;
  fps: number;
  loop: boolean;
  anchor: SpriteAnchor;
  frames: SpriteFrameRect[];
}

export type PreviewZoom = "fit" | 1 | 2 | 4 | 8;

const MAX_SUPPORTED_FRAMES = 128;

export function normalizeRelPath(relPath: string): string {
  return String(relPath || "").replace(/\\/g, "/").replace(/^\/+/, "");
}

export function parentDirOf(relPath: string): string {
  const norm = normalizeRelPath(relPath);
  const idx = norm.lastIndexOf("/");
  return idx > 0 ? norm.slice(0, idx) : ".";
}

export function basenameOf(relPath: string): string {
  const norm = normalizeRelPath(relPath);
  const idx = norm.lastIndexOf("/");
  return idx >= 0 ? norm.slice(idx + 1) : norm;
}

export function joinSiblingPath(relPath: string, filename: string): string {
  const dir = parentDirOf(relPath);
  return dir === "." ? filename : `${dir}/${filename}`;
}

function isFiniteNonNeg(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v) && v >= 0;
}

function isFinitePos(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v) && v > 0;
}

function clampFps(raw: unknown, fallback = 8): number {
  if (typeof raw === "number" && Number.isFinite(raw) && raw >= 1 && raw <= 60) {
    return Math.round(raw);
  }
  return fallback;
}

function parseAnchor(raw: unknown): SpriteAnchor {
  if (raw && typeof raw === "object") {
    const obj = raw as Record<string, unknown>;
    const u = typeof obj.u === "number" && Number.isFinite(obj.u) ? Math.max(0, Math.min(1, obj.u)) : 0.5;
    const v = typeof obj.v === "number" && Number.isFinite(obj.v) ? Math.max(0, Math.min(1, obj.v)) : 1.0;
    const name = typeof obj.name === "string" && obj.name.trim() ? obj.name.trim() : "bottom_center";
    return { name, u, v };
  }
  return { name: "bottom_center", u: 0.5, v: 1.0 };
}

function parseSingleFrame(name: string, entry: unknown, fallbackDurationMs: number): SpriteFrameRect | null {
  if (!entry || typeof entry !== "object") return null;
  const rec = entry as Record<string, unknown>;
  const box = (rec.frame && typeof rec.frame === "object" ? rec.frame : rec) as Record<string, unknown>;
  const x = box.x;
  const y = box.y;
  const w = box.w;
  const h = box.h;
  if (!isFiniteNonNeg(x) || !isFiniteNonNeg(y) || !isFinitePos(w) || !isFinitePos(h)) {
    return null;
  }
  const rawDur = rec.durationMs ?? rec.duration;
  const durationMs =
    typeof rawDur === "number" && Number.isFinite(rawDur) && rawDur >= 16 && rawDur <= 10000
      ? Math.round(rawDur)
      : fallbackDurationMs;
  const cleanName = typeof rec.name === "string" && rec.name.trim() ? rec.name.trim() : name;
  return { name: cleanName, x, y, w, h, durationMs };
}

/**
 * Parse GameCraft `animation.json` (`gamecraft.sprite_animation.v1`) or Aseprite `aseprite.json`
 * and verify it targets `imageBasename` so sibling non-sheet PNGs (like `preview.png`) are never sliced.
 */
export function parseSpriteAnimationMeta(raw: unknown, imageBasename: string): SpriteAnimationMeta | null {
  if (!raw || typeof raw !== "object") return null;
  const doc = raw as Record<string, unknown>;
  const targetBase = basenameOf(imageBasename).toLowerCase();

  // 1) GameCraft animation.json format (array `frames` + top-level `image`)
  if (Array.isArray(doc.frames)) {
    const metaImage =
      typeof doc.image === "string"
        ? doc.image
        : doc.meta && typeof doc.meta === "object" && typeof (doc.meta as Record<string, unknown>).image === "string"
          ? String((doc.meta as Record<string, unknown>).image)
          : "";
    if (metaImage && targetBase && basenameOf(metaImage).toLowerCase() !== targetBase) {
      return null;
    }
    const fps = clampFps(doc.fps, 8);
    const defaultDur = Math.max(16, Math.round(1000 / fps));
    const parsed: SpriteFrameRect[] = [];
    for (let i = 0; i < Math.min(doc.frames.length, MAX_SUPPORTED_FRAMES); i++) {
      const f = parseSingleFrame(`frame_${i}`, doc.frames[i], defaultDur);
      if (f) parsed.push(f);
    }
    if (parsed.length === 0) return null;
    const isGameCraft = String(doc.schemaVersion || "").startsWith("gamecraft.sprite_animation");
    return {
      schema: isGameCraft ? "gamecraft" : "aseprite",
      title: typeof doc.title === "string" && doc.title.trim() ? doc.title.trim() : basenameOf(metaImage || imageBasename),
      image: metaImage || imageBasename,
      fps,
      loop: doc.loop !== false,
      anchor: parseAnchor(doc.anchor),
      frames: parsed,
    };
  }

  // 2) Aseprite JSON hash format (`frames` object map + `meta.image`)
  if (doc.frames && typeof doc.frames === "object" && !Array.isArray(doc.frames)) {
    const meta = doc.meta && typeof doc.meta === "object" ? (doc.meta as Record<string, unknown>) : {};
    const metaImage = typeof meta.image === "string" ? meta.image : "";
    if (metaImage && targetBase && basenameOf(metaImage).toLowerCase() !== targetBase) {
      return null;
    }
    const entries = Object.entries(doc.frames as Record<string, unknown>);
    if (entries.length === 0) return null;
    const parsed: SpriteFrameRect[] = [];
    for (let i = 0; i < Math.min(entries.length, MAX_SUPPORTED_FRAMES); i++) {
      const [fname, val] = entries[i];
      const f = parseSingleFrame(fname, val, 125);
      if (f) parsed.push(f);
    }
    if (parsed.length === 0) return null;
    const avgDur = parsed.reduce((acc, f) => acc + f.durationMs, 0) / parsed.length;
    const inferredFps = clampFps(avgDur > 0 ? Math.round(1000 / avgDur) : 8, 8);
    return {
      schema: "aseprite",
      title: basenameOf(metaImage || imageBasename),
      image: metaImage || imageBasename,
      fps: inferredFps,
      loop: true,
      anchor: { name: "bottom_center", u: 0.5, v: 1.0 },
      frames: parsed,
    };
  }

  return null;
}

/**
 * Automatically enable crisp pixel-art rendering for small sprites/tilesets while keeping
 * regular screenshots and concept art in smooth fit mode.
 */
export function autoPixelZoom(width: number, height: number): { pixelated: boolean; zoom: PreviewZoom } {
  if (!isFinitePos(width) || !isFinitePos(height)) {
    return { pixelated: false, zoom: "fit" };
  }
  const maxDim = Math.max(width, height);
  if (maxDim <= 64) {
    return { pixelated: true, zoom: 4 };
  }
  if (maxDim <= 256) {
    return { pixelated: true, zoom: 2 };
  }
  return { pixelated: false, zoom: "fit" };
}
