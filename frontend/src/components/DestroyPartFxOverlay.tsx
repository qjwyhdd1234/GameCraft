import React, { useEffect, useRef, useState } from "react";
import type { DestroyFxItem } from "../types";

interface Props {
  items: DestroyFxItem[];
  imgEl: HTMLImageElement | null;
  /** True plays the active 1.45s shatter + ember disintegration; false renders the quiet destroyed void ghost. */
  animate: boolean;
  fxKey: string;
}

interface Shard {
  pts: Array<[number, number]>; // relative to shard center (cx, cy)
  cx: number;
  cy: number;
  vx: number;
  vy: number;
  rot: number;
  vrot: number;
  delay: number;
  life: number;
  edgeHot: number;
}

interface Ember {
  x: number;
  y: number;
  vx: number;
  vy: number;
  r: number;
  color: string;
  delay: number;
  life: number;
}

interface CrackLine {
  pts: Array<[number, number]>;
}

function pointInPoly(x: number, y: number, poly: Array<[number, number]>): boolean {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const xi = poly[i][0], yi = poly[i][1];
    const xj = poly[j][0], yj = poly[j][1];
    const intersect = yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi + 1e-9) + xi;
    if (intersect) inside = !inside;
  }
  return inside;
}

function itemPolysPx(item: DestroyFxItem, w: number, h: number): Array<Array<[number, number]>> {
  if (Array.isArray(item.polygons) && item.polygons.length > 0) {
    const valid = item.polygons
      .filter((p) => Array.isArray(p) && p.length >= 3)
      .map((poly) => poly.map(([u, v]) => [u * w, v * h] as [number, number]));
    if (valid.length > 0) return valid;
  }
  const b = item.box && item.box.length === 4 ? item.box : [0.42, 0.42, 0.58, 0.58];
  const [u1, v1, u2, v2] = b;
  return [
    [
      [u1 * w, v1 * h],
      [u2 * w, v1 * h],
      [u2 * w, v2 * h],
      [u1 * w, v2 * h],
    ],
  ];
}

function itemBoundsPx(polys: Array<Array<[number, number]>>, w: number, h: number) {
  let minX = w, minY = h, maxX = 0, maxY = 0;
  for (const poly of polys) {
    for (const [x, y] of poly) {
      if (x < minX) minX = x;
      if (y < minY) minY = y;
      if (x > maxX) maxX = x;
      if (y > maxY) maxY = y;
    }
  }
  minX = Math.max(0, Math.min(w - 2, minX));
  minY = Math.max(0, Math.min(h - 2, minY));
  maxX = Math.max(minX + 2, Math.min(w, maxX));
  maxY = Math.max(minY + 2, Math.min(h, maxY));
  return { minX, minY, maxX, maxY, bw: maxX - minX, bh: maxY - minY };
}

function tracePolys(ctx: CanvasRenderingContext2D, polys: Array<Array<[number, number]>>) {
  ctx.beginPath();
  for (const poly of polys) {
    if (poly.length < 3) continue;
    ctx.moveTo(poly[0][0], poly[0][1]);
    for (let i = 1; i < poly.length; i++) {
      ctx.lineTo(poly[i][0], poly[i][1]);
    }
    ctx.closePath();
  }
}

function buildShatterData(item: DestroyFxItem, w: number, h: number) {
  const polys = itemPolysPx(item, w, h);
  const { minX, minY, maxX, maxY, bw, bh } = itemBoundsPx(polys, w, h);
  const centerX = item.centroid ? item.centroid[0] * w : (minX + maxX) * 0.5;
  const centerY = item.centroid ? item.centroid[1] * h : (minY + maxY) * 0.5;

  // Deterministic pseudo-random per label so motion looks organic & crisp
  let seed = 1337;
  for (let i = 0; i < (item.label || "x").length; i++) {
    seed = (seed * 31 + item.label.charCodeAt(i)) >>> 0;
  }
  const rand = () => {
    seed = (1664525 * seed + 1013904223) >>> 0;
    return seed / 4294967296;
  };

  // Jittered triangular mesh over bounding box filtered to points inside the actual silhouette
  const cols = Math.max(4, Math.min(9, Math.round(bw / 26)));
  const rows = Math.max(4, Math.min(9, Math.round(bh / 26)));
  const grid: Array<Array<[number, number]>> = [];
  for (let r = 0; r <= rows; r++) {
    const row: Array<[number, number]> = [];
    for (let c = 0; c <= cols; c++) {
      const gx = minX + (c / cols) * bw;
      const gy = minY + (r / rows) * bh;
      const jx = c > 0 && c < cols ? (rand() - 0.5) * (bw / cols) * 0.56 : 0;
      const jy = r > 0 && r < rows ? (rand() - 0.5) * (bh / rows) * 0.56 : 0;
      row.push([gx + jx, gy + jy]);
    }
    grid.push(row);
  }

  const shards: Shard[] = [];
  const pushTri = (a: [number, number], b: [number, number], c: [number, number]) => {
    const cx = (a[0] + b[0] + c[0]) / 3;
    const cy = (a[1] + b[1] + c[1]) / 3;
    const inside = polys.some((poly) => pointInPoly(cx, cy, poly));
    if (!inside) return;
    const dx = cx - centerX;
    const dy = cy - centerY;
    const dist = Math.hypot(dx, dy) || 1;
    const normDist = Math.min(1, dist / (Math.hypot(bw, bh) * 0.55 + 1));
    const blast = 42 + rand() * 115 + normDist * 65;
    shards.push({
      pts: [
        [a[0] - cx, a[1] - cy],
        [b[0] - cx, b[1] - cy],
        [c[0] - cx, c[1] - cy],
      ],
      cx,
      cy,
      vx: (dx / dist) * blast + (rand() - 0.5) * 48,
      vy: (dy / dist) * blast - 38 - rand() * 68,
      rot: 0,
      vrot: (rand() - 0.5) * 6.5,
      delay: 0.2 + normDist * 0.14 + rand() * 0.08,
      life: 0.72 + rand() * 0.36,
      edgeHot: 0.55 + rand() * 0.45,
    });
  };

  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const p00 = grid[r][c];
      const p10 = grid[r][c + 1];
      const p01 = grid[r + 1][c];
      const p11 = grid[r + 1][c + 1];
      if ((r + c) % 2 === 0) {
        pushTri(p00, p10, p11);
        pushTri(p00, p11, p01);
      } else {
        pushTri(p00, p10, p01);
        pushTri(p10, p11, p01);
      }
    }
  }

  // Radiating jagged fracture cracks from centroid
  const cracks: CrackLine[] = [];
  const numCracks = 7;
  const maxR = Math.max(24, Math.hypot(bw, bh) * 0.52);
  for (let i = 0; i < numCracks; i++) {
    const baseAngle = (i / numCracks) * Math.PI * 2 + (rand() - 0.5) * 0.38;
    const pts: Array<[number, number]> = [[centerX, centerY]];
    const segs = 4;
    for (let s = 1; s <= segs; s++) {
      const frac = s / segs;
      const ang = baseAngle + (rand() - 0.5) * 0.36;
      const rr = maxR * frac * (0.72 + rand() * 0.34);
      pts.push([centerX + Math.cos(ang) * rr, centerY + Math.sin(ang) * rr]);
    }
    cracks.push({ pts });
  }

  // Glowing embers & ash sparks
  const emberColors = ["#fef08a", "#fb923c", "#fb7185", "#f43f5e", "#fda4af"];
  const embers: Ember[] = [];
  let tries = 0;
  while (embers.length < 56 && tries < 240) {
    tries++;
    const ex = minX + rand() * bw;
    const ey = minY + rand() * bh;
    if (!polys.some((poly) => pointInPoly(ex, ey, poly))) continue;
    const dx = ex - centerX;
    const dy = ey - centerY;
    const dist = Math.hypot(dx, dy) || 1;
    embers.push({
      x: ex,
      y: ey,
      vx: (dx / dist) * (25 + rand() * 90) + (rand() - 0.5) * 40,
      vy: -30 - rand() * 95,
      r: 1.4 + rand() * 2.6,
      color: emberColors[Math.floor(rand() * emberColors.length)],
      delay: 0.16 + rand() * 0.34,
      life: 0.55 + rand() * 0.58,
    });
  }

  return { polys, centerX, centerY, bw, bh, shards, cracks, embers };
}

export const DestroyPartFxOverlay: React.FC<Props> = ({ items, imgEl, animate, fxKey }) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const itemsRef = useRef<DestroyFxItem[]>(items);
  const imgElRef = useRef<HTMLImageElement | null>(imgEl);
  itemsRef.current = items;
  imgElRef.current = imgEl;
  const [phase, setPhase] = useState<"playing" | "settled">(animate ? "playing" : "settled");

  useEffect(() => {
    const curItems = itemsRef.current;
    if (!curItems.length) return;
    if (!animate) {
      setPhase("settled");
      return;
    }
    setPhase("playing");
    const canvas = canvasRef.current;
    if (!canvas) {
      setPhase("settled");
      return;
    }

    const curImgEl = imgElRef.current;
    const parent = canvas.parentElement;
    const rect = parent ? parent.getBoundingClientRect() : null;
    const w = Math.max(120, Math.round(rect?.width || curImgEl?.clientWidth || 640));
    const h = Math.max(80, Math.round(rect?.height || curImgEl?.clientHeight || 360));
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);

    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    // Capture a clean offscreen copy of the underlying screenshot pixels for real-pixel shards
    let srcCanvas: HTMLCanvasElement | null = null;
    if (curImgEl && curImgEl.complete && curImgEl.naturalWidth > 0) {
      try {
        const off = document.createElement("canvas");
        off.width = w;
        off.height = h;
        const octx = off.getContext("2d");
        if (octx) {
          octx.drawImage(curImgEl, 0, 0, w, h);
          srcCanvas = off;
        }
      } catch {
        srcCanvas = null;
      }
    }

    // Build a tiny diagonal caution hatch pattern for the hollowed-out void
    let hatchCanvas: HTMLCanvasElement | null = null;
    const hatchPat = (() => {
      const p = document.createElement("canvas");
      p.width = 12;
      p.height = 12;
      hatchCanvas = p;
      const pc = p.getContext("2d");
      if (!pc) return null;
      pc.fillStyle = "rgba(12, 14, 22, 0.56)";
      pc.fillRect(0, 0, 12, 12);
      pc.strokeStyle = "rgba(244, 63, 94, 0.22)";
      pc.lineWidth = 1.2;
      pc.beginPath();
      pc.moveTo(-2, 12);
      pc.lineTo(12, -2);
      pc.moveTo(4, 14);
      pc.lineTo(14, 4);
      pc.stroke();
      return ctx.createPattern(p, "repeat");
    })();

    const fxPacks = curItems.map((it) => buildShatterData(it, w, h));
    const TOTAL_SEC = 1.42;
    const startTs = performance.now();
    let rafId = 0;

    const drawFrame = (now: number) => {
      const t = Math.min(TOTAL_SEC, (now - startTs) / 1000);
      ctx.save();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);

      for (const pack of fxPacks) {
        const { polys, centerX, centerY, bw, bh, shards, cracks, embers } = pack;

        // 1. Hollowed-out void inside the exact silhouette (ramps in right as shattering begins)
        const voidAlpha = t < 0.2 ? (t / 0.2) * 0.28 : Math.min(1, 0.28 + ((t - 0.2) / 0.35) * 0.72);
        ctx.save();
        tracePolys(ctx, polys);
        ctx.clip();
        ctx.globalAlpha = voidAlpha;
        if (hatchPat) {
          ctx.fillStyle = hatchPat;
          ctx.fillRect(0, 0, w, h);
        } else {
          ctx.fillStyle = "rgba(12, 14, 22, 0.62)";
          ctx.fillRect(0, 0, w, h);
        }
        // Subtle inner crimson burn rim during shatter
        if (t < 0.95) {
          ctx.globalAlpha = Math.max(0, 1 - t / 0.95) * 0.85;
          ctx.strokeStyle = "#f43f5e";
          ctx.lineWidth = 4.5;
          ctx.shadowColor = "#fb7185";
          ctx.shadowBlur = 14;
          tracePolys(ctx, polys);
          ctx.stroke();
        }
        ctx.restore();

        // 2. Stage 1 (0 - 0.28s): Impact jitter + glowing fracture cracks across the original silhouette
        if (t < 0.32) {
          const frac = Math.min(1, t / 0.24);
          const jitter = (1 - frac) * 2.4;
          const jx = Math.sin(t * 140) * jitter;
          const jy = Math.cos(t * 170) * jitter;

          if (srcCanvas && t < 0.23) {
            ctx.save();
            ctx.translate(jx, jy);
            tracePolys(ctx, polys);
            ctx.clip();
            ctx.drawImage(srcCanvas, 0, 0, w, h);
            // Hot flash overlay peaking near 0.22s
            ctx.fillStyle = `rgba(255, 215, 225, ${Math.min(0.62, frac * 0.65)})`;
            ctx.fillRect(0, 0, w, h);
            ctx.restore();
          }

          // Fracture crack lines clipped inside silhouette
          ctx.save();
          tracePolys(ctx, polys);
          ctx.clip();
          const crackAlpha = t < 0.24 ? Math.min(1, t / 0.1) : Math.max(0, 1 - (t - 0.24) / 0.08);
          ctx.globalAlpha = crackAlpha;
          for (const cr of cracks) {
            ctx.beginPath();
            ctx.moveTo(cr.pts[0][0], cr.pts[0][1]);
            const limit = Math.max(1, Math.floor(frac * (cr.pts.length - 1)) + 1);
            for (let k = 1; k < Math.min(cr.pts.length, limit + 1); k++) {
              ctx.lineTo(cr.pts[k][0], cr.pts[k][1]);
            }
            ctx.strokeStyle = "#fb7185";
            ctx.lineWidth = 3.2;
            ctx.shadowColor = "#f43f5e";
            ctx.shadowBlur = 10;
            ctx.stroke();
            ctx.strokeStyle = "#fff7ed";
            ctx.lineWidth = 1.2;
            ctx.shadowBlur = 0;
            ctx.stroke();
          }
          ctx.restore();
        }

        // 3. Expanding impact shockwave ring
        if (t >= 0.16 && t <= 0.72) {
          const p = (t - 0.16) / 0.56;
          const rad = (0.2 + p * 0.95) * Math.max(28, Math.hypot(bw, bh) * 0.55);
          ctx.save();
          ctx.globalAlpha = (1 - p) * (1 - p) * 0.72;
          ctx.strokeStyle = "#fb7185";
          ctx.lineWidth = 2.6 * (1 - p * 0.65);
          ctx.shadowColor = "#f43f5e";
          ctx.shadowBlur = 12;
          ctx.beginPath();
          ctx.arc(centerX, centerY, rad, 0, Math.PI * 2);
          ctx.stroke();
          ctx.restore();
        }

        // 4. Stage 2: Flying real-pixel polygonal shards with spin + gravity + incandescent edge
        for (const sh of shards) {
          const lt = t - sh.delay;
          if (lt < 0 || lt > sh.life) continue;
          const p = lt / sh.life;
          const easeOut = 1 - Math.pow(1 - p, 2);
          const x = sh.cx + sh.vx * lt;
          const y = sh.cy + sh.vy * lt + 195 * lt * lt; // gravity pull
          const rot = sh.vrot * lt;
          const sc = 1 - easeOut * 0.52;
          const alpha = p < 0.55 ? 1 : Math.max(0, 1 - (p - 0.55) / 0.45);

          ctx.save();
          ctx.globalAlpha = alpha;
          ctx.translate(x, y);
          ctx.rotate(rot);
          ctx.scale(sc, sc);
          ctx.beginPath();
          ctx.moveTo(sh.pts[0][0], sh.pts[0][1]);
          ctx.lineTo(sh.pts[1][0], sh.pts[1][1]);
          ctx.lineTo(sh.pts[2][0], sh.pts[2][1]);
          ctx.closePath();

          if (srcCanvas) {
            ctx.save();
            ctx.clip();
            ctx.drawImage(srcCanvas, -sh.cx, -sh.cy, w, h);
            // Warm burn tint as shard vaporizes
            ctx.fillStyle = `rgba(251, 113, 133, ${0.14 + p * 0.34})`;
            ctx.fill();
            ctx.restore();
          } else {
            ctx.fillStyle = `rgba(251, 113, 133, ${0.55 * alpha})`;
            ctx.fill();
          }

          ctx.strokeStyle = `rgba(254, 215, 170, ${sh.edgeHot * (1 - p * 0.5)})`;
          ctx.lineWidth = 1.1;
          ctx.stroke();
          ctx.restore();
        }

        // 5. Glowing ember / vapor sparks
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        for (const em of embers) {
          const lt = t - em.delay;
          if (lt < 0 || lt > em.life) continue;
          const p = lt / em.life;
          const ex = em.x + em.vx * lt;
          const ey = em.y + em.vy * lt + 45 * lt * lt;
          const alpha = Math.sin(p * Math.PI) * 0.92;
          ctx.globalAlpha = Math.max(0, alpha);
          ctx.fillStyle = em.color;
          ctx.beginPath();
          ctx.arc(ex, ey, em.r * (1 - p * 0.45), 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.restore();
      }

      ctx.restore();

      if (t < TOTAL_SEC) {
        rafId = requestAnimationFrame(drawFrame);
      } else {
        setPhase("settled");
      }
    };

    rafId = requestAnimationFrame(drawFrame);
    return () => {
      cancelAnimationFrame(rafId);
      if (srcCanvas) {
        srcCanvas.width = 0;
        srcCanvas.height = 0;
      }
      if (hatchCanvas) {
        hatchCanvas.width = 0;
        hatchCanvas.height = 0;
      }
    };
  }, [animate, fxKey]);

  if (!items.length) return null;

  const toSvgPath = (it: DestroyFxItem): string => {
    const polys =
      Array.isArray(it.polygons) && it.polygons.length > 0
        ? it.polygons
        : it.box && it.box.length === 4
        ? [[[it.box[0], it.box[1]], [it.box[2], it.box[1]], [it.box[2], it.box[3]], [it.box[0], it.box[3]]]]
        : [];
    return polys
      .filter((p) => Array.isArray(p) && p.length >= 3)
      .map((poly) => poly.map(([u, v], i) => `${i === 0 ? "M" : "L"}${(u * 1000).toFixed(1)},${(v * 1000).toFixed(1)}`).join(" ") + " Z")
      .join(" ");
  };

  return (
    <div className="destroy-fx-layer" aria-hidden="true">
      {/* Persistent translucent void silhouette + dashed rose contour */}
      <svg className="destroy-fx-svg" viewBox="0 0 1000 1000" preserveAspectRatio="none">
        <defs>
          <pattern id="gas-destroy-hatch" width="14" height="14" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <rect width="14" height="14" fill="rgba(12, 14, 22, 0.52)" />
            <line x1="0" y1="0" x2="0" y2="14" stroke="rgba(244, 63, 94, 0.24)" strokeWidth="3" />
          </pattern>
        </defs>
        {items.map((it, idx) => {
          const d = toSvgPath(it);
          if (!d) return null;
          return (
            <g key={`${fxKey}_${idx}`}>
              {phase === "settled" && <path d={d} fill="url(#gas-destroy-hatch)" />}
              <path
                d={d}
                fill="none"
                stroke={phase === "playing" ? "rgba(251, 113, 133, 0.95)" : "rgba(251, 113, 133, 0.65)"}
                strokeWidth={phase === "playing" ? 3 : 2}
                strokeDasharray="10 7"
                vectorEffect="non-scaling-stroke"
              />
            </g>
          );
        })}
      </svg>

      {/* Active 60fps real-pixel shatter canvas (kept mounted so repeated destroys always find ref) */}
      <canvas
        ref={canvasRef}
        className="destroy-fx-canvas"
        style={{ display: phase === "playing" ? "block" : "none" }}
      />

      {/* Floating translucent destroyed stamp at each part's centroid */}
      {items.map((it, idx) => {
        const cx = it.centroid ? it.centroid[0] : it.box ? (it.box[0] + it.box[2]) * 0.5 : 0.5;
        const cy = it.centroid ? it.centroid[1] : it.box ? (it.box[1] + it.box[3]) * 0.5 : 0.5;
        return (
          <div
            key={`stamp_${fxKey}_${idx}`}
            className={`destroy-fx-stamp ${phase === "playing" ? "burst" : "settled"}`}
            style={{
              left: `${Math.max(10, Math.min(90, cx * 100))}%`,
              top: `${Math.max(10, Math.min(90, cy * 100))}%`,
            }}
          >
            <span className="destroy-fx-x">✕</span>
            <span>已摧毁{it.label ? ` · ${it.label}` : ""}</span>
          </div>
        );
      })}
    </div>
  );
};
