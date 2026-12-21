import type { StagePart, StageSocket } from "./RenderStage3D";

export type PropPresetId = "cabin" | "fence" | "campfire" | "streetlamp" | "boulder";
export type PaletteId = "camp_warm" | "magic_forest" | "cyber_neon" | "snow_ruin";

export interface PropParamDef {
  key: string;
  label: string;
  min: number;
  max: number;
  step: number;
  unit?: string;
}

export interface PropPresetMeta {
  id: PropPresetId;
  label: string;
  category: string;
  defaults: Record<string, number>;
  params: PropParamDef[];
}

export const PROP_PRESETS: PropPresetMeta[] = [
  {
    id: "cabin",
    label: "营地木屋",
    category: "architecture",
    defaults: { width: 6.0, depth: 5.2, wallHeight: 3.2, roofHeight: 1.8 },
    params: [
      { key: "width", label: "屋宽", min: 3.6, max: 10.0, step: 0.2, unit: "m" },
      { key: "depth", label: "进深", min: 3.6, max: 10.0, step: 0.2, unit: "m" },
      { key: "wallHeight", label: "墙高", min: 2.2, max: 5.4, step: 0.2, unit: "m" },
      { key: "roofHeight", label: "屋顶高", min: 0.8, max: 3.0, step: 0.1, unit: "m" },
    ],
  },
  {
    id: "fence",
    label: "木栅栏",
    category: "props",
    defaults: { segments: 4, length: 8.0, height: 1.4, postThickness: 0.24 },
    params: [
      { key: "segments", label: "节数", min: 2, max: 8, step: 1 },
      { key: "length", label: "总长", min: 3.0, max: 16.0, step: 0.5, unit: "m" },
      { key: "height", label: "高度", min: 0.8, max: 2.6, step: 0.1, unit: "m" },
      { key: "postThickness", label: "立柱粗细", min: 0.14, max: 0.42, step: 0.02, unit: "m" },
    ],
  },
  {
    id: "campfire",
    label: "营地篝火",
    category: "props",
    defaults: { radius: 1.25, stoneCount: 8, logCount: 4 },
    params: [
      { key: "radius", label: "石圈半径", min: 0.7, max: 2.4, step: 0.05, unit: "m" },
      { key: "stoneCount", label: "围石数量", min: 5, max: 12, step: 1 },
      { key: "logCount", label: "柴火根数", min: 3, max: 6, step: 1 },
    ],
  },
  {
    id: "streetlamp",
    label: "铁艺路灯",
    category: "lighting",
    defaults: { height: 5.2, armReach: 1.1, lanternScale: 1.0 },
    params: [
      { key: "height", label: "灯柱高", min: 3.0, max: 8.5, step: 0.2, unit: "m" },
      { key: "armReach", label: "挑臂伸出", min: 0.4, max: 2.2, step: 0.1, unit: "m" },
      { key: "lanternScale", label: "灯罩倍率", min: 0.6, max: 1.6, step: 0.1, unit: "x" },
    ],
  },
  {
    id: "boulder",
    label: "岩石堆",
    category: "nature",
    defaults: { scale: 2.0, clusterCount: 4, seed: 17 },
    params: [
      { key: "scale", label: "主体尺寸", min: 1.0, max: 4.5, step: 0.1, unit: "m" },
      { key: "clusterCount", label: "岩块数量", min: 2, max: 6, step: 1 },
      { key: "seed", label: "随机种子", min: 1, max: 99, step: 1 },
    ],
  },
];

export const COLOR_PALETTES: Array<{
  id: PaletteId;
  label: string;
  primary: string;
  secondary: string;
  accent: string;
  glow: string;
}> = [
  { id: "camp_warm", label: "写实营地", primary: "#6b4f3a", secondary: "#475569", accent: "#8c3b2b", glow: "#fde047" },
  { id: "magic_forest", label: "魔法森林", primary: "#2d5a47", secondary: "#3b4252", accent: "#6d28d9", glow: "#67e8f9" },
  { id: "cyber_neon", label: "赛博霓虹", primary: "#1e293b", secondary: "#0f172a", accent: "#ec4899", glow: "#22d3ee" },
  { id: "snow_ruin", label: "雪原遗迹", primary: "#cbd5e1", secondary: "#64748b", accent: "#334155", glow: "#bae6fd" },
];

const r2 = (n: number) => Number(n.toFixed(2));

function seeded(seed: number, idx: number): number {
  const x = Math.sin(seed * 127.1 + idx * 311.7) * 43758.5453;
  return x - Math.floor(x);
}

export function generateParametricProp(
  presetId: PropPresetId,
  rawParams?: Record<string, number>
): { title: string; category: string; parts: StagePart[]; sockets: StageSocket[] } {
  const meta = PROP_PRESETS.find((p) => p.id === presetId) || PROP_PRESETS[0];
  const p = { ...meta.defaults, ...(rawParams || {}) };

  if (presetId === "cabin") {
    const w = Math.max(3.2, Number(p.width || 6));
    const d = Math.max(3.2, Number(p.depth || 5.2));
    const wh = Math.max(2.0, Number(p.wallHeight || 3.2));
    const rh = Math.max(0.7, Number(p.roofHeight || 1.8));
    const baseH = 0.4;
    const parts: StagePart[] = [
      { name: "Foundation", shape: "block", pos: [0, r2(baseH / 2), 0], size: [r2(w + 0.5), baseH, r2(d + 0.5)], color: "#475569", material: "Slate" },
      { name: "CabinBody", shape: "block", pos: [0, r2(baseH + wh / 2), 0], size: [r2(w), r2(wh), r2(d)], color: "#7c5338", material: "WoodPlanks" },
      { name: "RoofFront", shape: "wedge", pos: [0, r2(baseH + wh + rh / 2), r2(-d / 4)], size: [r2(w + 0.8), r2(rh), r2(d / 2 + 0.35)], color: "#7f1d1d", material: "Wood" },
      { name: "RoofBack", shape: "wedge", pos: [0, r2(baseH + wh + rh / 2), r2(d / 4)], rot: [0, Math.PI, 0], size: [r2(w + 0.8), r2(rh), r2(d / 2 + 0.35)], color: "#7f1d1d", material: "Wood" },
      { name: "Door", shape: "block", pos: [0, r2(baseH + 1.05), r2(-d / 2 - 0.06)], size: [1.15, 2.1, 0.14], color: "#451a03", material: "Wood" },
      { name: "WindowLeft", shape: "block", pos: [r2(-w * 0.28), r2(baseH + wh * 0.56), r2(-d / 2 - 0.06)], size: [0.95, 0.9, 0.12], color: "#fef08a", material: "Neon" },
      { name: "WindowRight", shape: "block", pos: [r2(w * 0.28), r2(baseH + wh * 0.56), r2(-d / 2 - 0.06)], size: [0.95, 0.9, 0.12], color: "#fef08a", material: "Neon" },
      { name: "Chimney", shape: "block", pos: [r2(w * 0.3), r2(baseH + wh + rh * 0.72), r2(d * 0.18)], size: [0.75, r2(rh + 0.9), 0.75], color: "#334155", material: "Slate" },
    ];
    const sockets: StageSocket[] = [
      { name: "ChimneySmoke", offset: [r2(w * 0.3), r2(baseH + wh + rh * 1.2 + 0.45), r2(d * 0.18)] },
      { name: "DoorLantern", offset: [0.85, r2(baseH + 1.95), r2(-d / 2 - 0.35)] },
    ];
    return { title: `参数化 · ${meta.label}`, category: meta.category, parts, sockets };
  }

  if (presetId === "fence") {
    const segs = Math.max(2, Math.min(8, Math.round(Number(p.segments || 4))));
    const len = Math.max(3.0, Number(p.length || 8));
    const h = Math.max(0.8, Number(p.height || 1.4));
    const t = Math.max(0.14, Number(p.postThickness || 0.24));
    const parts: StagePart[] = [];
    for (let i = 0; i <= segs; i++) {
      const x = r2(-len / 2 + (len / segs) * i);
      parts.push({ name: `Post_${i + 1}`, shape: "block", pos: [x, r2(h / 2), 0], size: [r2(t), r2(h), r2(t)], color: "#6b4f3a", material: "Wood" });
    }
    parts.push({ name: "RailTop", shape: "block", pos: [0, r2(h * 0.76), 0], size: [r2(len), r2(t * 0.65), r2(t * 0.55)], color: "#855e42", material: "WoodPlanks" });
    parts.push({ name: "RailBottom", shape: "block", pos: [0, r2(h * 0.34), 0], size: [r2(len), r2(t * 0.65), r2(t * 0.55)], color: "#855e42", material: "WoodPlanks" });
    return {
      title: `参数化 · ${meta.label}`,
      category: meta.category,
      parts,
      sockets: [{ name: "FenceCenter", offset: [0, r2(h), 0] }],
    };
  }

  if (presetId === "campfire") {
    const radius = Math.max(0.7, Number(p.radius || 1.25));
    const stones = Math.max(5, Math.min(12, Math.round(Number(p.stoneCount || 8))));
    const logs = Math.max(3, Math.min(6, Math.round(Number(p.logCount || 4))));
    const parts: StagePart[] = [
      { name: "EmberBed", shape: "cylinder", pos: [0, 0.1, 0], size: [r2(radius * 1.3), 0.2, r2(radius * 1.3)], color: "#ea580c", material: "Neon" },
    ];
    for (let i = 0; i < stones; i++) {
      const ang = (i / stones) * Math.PI * 2;
      parts.push({
        name: `Stone_${i + 1}`,
        shape: "ball",
        pos: [r2(Math.cos(ang) * radius), 0.24, r2(Math.sin(ang) * radius)],
        size: [0.46, 0.34, 0.42],
        color: i % 2 === 0 ? "#475569" : "#64748b",
        material: "Slate",
      });
    }
    for (let i = 0; i < logs; i++) {
      const ang = (i / logs) * Math.PI;
      parts.push({
        name: `Log_${i + 1}`,
        shape: "cylinder",
        pos: [0, r2(0.24 + i * 0.06), 0],
        rot: [0, ang, Math.PI / 2],
        size: [0.22, r2(radius * 1.45), 0.22],
        color: "#5c4033",
        material: "Wood",
      });
    }
    return {
      title: `参数化 · ${meta.label}`,
      category: meta.category,
      parts,
      sockets: [
        { name: "FireFlame", offset: [0, 0.45, 0] },
        { name: "FireSmoke", offset: [0, 1.3, 0] },
      ],
    };
  }

  if (presetId === "streetlamp") {
    const h = Math.max(3.0, Number(p.height || 5.2));
    const reach = Math.max(0.4, Number(p.armReach || 1.1));
    const ls = Math.max(0.6, Number(p.lanternScale || 1.0));
    const parts: StagePart[] = [
      { name: "BasePlinth", shape: "cylinder", pos: [0, 0.3, 0], size: [1.0, 0.6, 1.0], color: "#334155", material: "Metal" },
      { name: "LampPole", shape: "cylinder", pos: [0, r2(h / 2), 0], size: [0.26, r2(h), 0.26], color: "#1e293b", material: "Metal" },
      { name: "CrossArm", shape: "block", pos: [r2(reach / 2), r2(h - 0.18), 0], size: [r2(reach + 0.2), 0.16, 0.16], color: "#1e293b", material: "Metal" },
      { name: "LanternFrame", shape: "block", pos: [r2(reach), r2(h - 0.65 * ls), 0], size: [r2(0.75 * ls), r2(0.95 * ls), r2(0.75 * ls)], color: "#0f172a", material: "Metal" },
      { name: "LanternCore", shape: "block", pos: [r2(reach), r2(h - 0.65 * ls), 0], size: [r2(0.56 * ls), r2(0.7 * ls), r2(0.56 * ls)], color: "#fef08a", material: "Neon", transparency: 0.15 },
      { name: "LanternRoof", shape: "wedge", pos: [r2(reach), r2(h - 0.08 * ls), 0], size: [r2(0.95 * ls), r2(0.35 * ls), r2(0.95 * ls)], color: "#1e293b", material: "Metal" },
    ];
    return {
      title: `参数化 · ${meta.label}`,
      category: meta.category,
      parts,
      sockets: [{ name: "LampGlow", offset: [r2(reach), r2(h - 0.65 * ls), 0] }],
    };
  }

  // boulder
  const scale = Math.max(1.0, Number(p.scale || 2.0));
  const count = Math.max(2, Math.min(6, Math.round(Number(p.clusterCount || 4))));
  const seed = Math.round(Number(p.seed || 17));
  const parts: StagePart[] = [
    { name: "MainRock", shape: "ball", pos: [0, r2(scale * 0.36), 0], size: [r2(scale * 1.15), r2(scale * 0.78), r2(scale * 0.96)], color: "#64748b", material: "Slate" },
  ];
  for (let i = 1; i < count; i++) {
    const ang = (i / (count - 1)) * Math.PI * 2 + seeded(seed, i) * 0.9;
    const dist = scale * (0.42 + seeded(seed, i + 10) * 0.35);
    const sx = scale * (0.45 + seeded(seed, i + 20) * 0.38);
    const sy = scale * (0.35 + seeded(seed, i + 30) * 0.34);
    const sz = scale * (0.42 + seeded(seed, i + 40) * 0.36);
    parts.push({
      name: `RockChunk_${i}`,
      shape: i % 2 === 0 ? "wedge" : "ball",
      pos: [r2(Math.cos(ang) * dist), r2(sy * 0.45), r2(Math.sin(ang) * dist)],
      rot: [0, r2(ang), 0],
      size: [r2(sx), r2(sy), r2(sz)],
      color: i % 2 === 0 ? "#475569" : "#94a3b8",
      material: "Slate",
    });
  }
  return {
    title: `参数化 · ${meta.label}`,
    category: meta.category,
    parts,
    sockets: [{ name: "RockTop", offset: [0, r2(scale * 0.78), 0] }],
  };
}

export function applyColorPaletteToParts(parts: StagePart[], paletteId: PaletteId): StagePart[] {
  const pal = COLOR_PALETTES.find((c) => c.id === paletteId);
  if (!pal) return parts;
  return parts.map((pt, idx) => {
    const lower = `${pt.name} ${pt.material || ""}`.toLowerCase();
    if (lower.includes("glow") || lower.includes("glass") || lower.includes("window") || lower.includes("ember") || lower.includes("flame") || lower.includes("core") || pt.material === "Neon") {
      return { ...pt, color: pal.glow };
    }
    if (lower.includes("roof") || lower.includes("cap") || lower.includes("canopy") || lower.includes("fruit")) {
      return { ...pt, color: pal.accent };
    }
    return { ...pt, color: idx % 2 === 0 ? pal.primary : pal.secondary };
  });
}
