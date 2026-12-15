/**
 * Smooth geometric morphing from a user-dragged rectangle (or click point)
 * onto an arbitrary closed MobileSAM / Studio silhouette polygon without twisting.
 */

export type Pt2 = [number, number];

export function signedArea(poly: Pt2[]): number {
  let acc = 0;
  const n = poly.length;
  for (let i = 0; i < n; i++) {
    const [x1, y1] = poly[i];
    const [x2, y2] = poly[(i + 1) % n];
    acc += x1 * y2 - x2 * y1;
  }
  return acc * 0.5;
}

export function resampleClosedPoly(poly: Pt2[], count = 72): Pt2[] {
  if (!poly || poly.length < 2) return [];
  const n = poly.length;
  const cum: number[] = [0];
  let total = 0;
  for (let i = 0; i < n; i++) {
    const a = poly[i];
    const b = poly[(i + 1) % n];
    total += Math.hypot(b[0] - a[0], b[1] - a[1]);
    cum.push(total);
  }
  if (total <= 1e-7) {
    return Array.from({ length: count }, () => [poly[0][0], poly[0][1]] as Pt2);
  }

  const out: Pt2[] = [];
  let seg = 0;
  for (let i = 0; i < count; i++) {
    const target = (i / count) * total;
    while (seg < n - 1 && cum[seg + 1] < target) seg++;
    const segStart = cum[seg];
    const segLen = Math.max(1e-8, cum[seg + 1] - segStart);
    const t = Math.max(0, Math.min(1, (target - segStart) / segLen));
    const a = poly[seg];
    const b = poly[(seg + 1) % n];
    out.push([a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]);
  }
  return out;
}

export function sampleRectPerimeter(box: [number, number, number, number], count = 72): Pt2[] {
  const [u1, v1, u2, v2] = box;
  const rectPoly: Pt2[] = [
    [u1, v1],
    [u2, v1],
    [u2, v2],
    [u1, v2],
  ];
  return resampleClosedPoly(rectPoly, count);
}

export function samplePointRing(u: number, v: number, radius = 0.01, count = 72): Pt2[] {
  const out: Pt2[] = [];
  for (let i = 0; i < count; i++) {
    const a = (i / count) * Math.PI * 2;
    out.push([u + Math.cos(a) * radius, v + Math.sin(a) * radius]);
  }
  return out;
}

/**
 * Align closed ring `src` to `dst` (matching winding order + optimal cyclic shift)
 * so every point travels straight inward onto the target silhouette with zero twisting.
 */
export function alignClosedRing(src: Pt2[], dst: Pt2[]): Pt2[] {
  const n = Math.min(src.length, dst.length);
  if (n < 3) return src;
  const oriented = signedArea(src) * signedArea(dst) < 0 ? [...src].reverse() : src;

  let bestShift = 0;
  let bestCost = Number.POSITIVE_INFINITY;
  for (let shift = 0; shift < n; shift++) {
    let cost = 0;
    for (let i = 0; i < n; i++) {
      const a = oriented[(i + shift) % n];
      const b = dst[i];
      const dx = a[0] - b[0];
      const dy = a[1] - b[1];
      cost += dx * dx + dy * dy;
    }
    if (cost < bestCost) {
      bestCost = cost;
      bestShift = shift;
    }
  }
  return Array.from({ length: n }, (_, i) => oriented[(i + bestShift) % n]);
}

/** Smooth liquid shrink-wrap easing with subtle tactile settle on lock-in. */
export function easeMagneticWrap(t: number): number {
  const c = Math.max(0, Math.min(1, t));
  if (c >= 1) return 1;
  // Smooth ease-out-quartic + subtle 2.2% elastic kiss around t=0.82
  const base = 1 - Math.pow(1 - c, 4);
  const settle = Math.sin(c * Math.PI) * Math.pow(c, 2.2) * 0.024;
  return base + settle;
}

export function interpolateRingsToSvgPath(src: Pt2[], dst: Pt2[], t: number): string {
  const n = Math.min(src.length, dst.length);
  if (n < 3) return "";
  const k = easeMagneticWrap(t);
  let d = "";
  for (let i = 0; i < n; i++) {
    const x = (src[i][0] + (dst[i][0] - src[i][0]) * k) * 1000;
    const y = (src[i][1] + (dst[i][1] - src[i][1]) * k) * 1000;
    d += i === 0 ? `M${x.toFixed(1)},${y.toFixed(1)}` : ` L${x.toFixed(1)},${y.toFixed(1)}`;
  }
  return `${d} Z`;
}
