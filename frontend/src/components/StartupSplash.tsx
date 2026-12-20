import React, { useEffect, useMemo, useRef, useState } from "react";

interface CubeDef {
  id: number;
  u: number; // +u: down-right (30 deg)
  v: number; // +v: down-left (150 deg)
  w: number; // +w: straight up (-90 deg)
  cwIndex: number; // Clockwise path index around the hexagonal G
  dropOrder: number; // Physical bottom-up drop assembly order
}

// Exact 3D isometric hexagonal "G" matching assets/gamecraft_mark.svg & icon.png:
// 19 identical isometric cubes along the 4x4x4 cube-frame perimeter + inward center hook
const G_CUBES: CubeDef[] = [
  // Top apex -> top-right arm
  { id: 0, u: 0, v: 0, w: 3, cwIndex: 0, dropOrder: 13 },
  { id: 1, u: 1, v: 0, w: 3, cwIndex: 1, dropOrder: 14 },
  { id: 2, u: 2, v: 0, w: 3, cwIndex: 2, dropOrder: 15 },
  // Inward center hook -> right-mid corner
  { id: 3, u: 3, v: 2, w: 2, cwIndex: 3, dropOrder: 12 },
  { id: 4, u: 3, v: 1, w: 2, cwIndex: 4, dropOrder: 11 },
  { id: 5, u: 3, v: 0, w: 2, cwIndex: 5, dropOrder: 10 },
  // Right lower vertical
  { id: 6, u: 3, v: 0, w: 1, cwIndex: 6, dropOrder: 7 },
  // Bottom-right corner -> bottom apex
  { id: 7, u: 3, v: 0, w: 0, cwIndex: 7, dropOrder: 0 },
  { id: 8, u: 3, v: 1, w: 0, cwIndex: 8, dropOrder: 1 },
  { id: 9, u: 3, v: 2, w: 0, cwIndex: 9, dropOrder: 2 },
  { id: 10, u: 3, v: 3, w: 0, cwIndex: 10, dropOrder: 3 },
  // Bottom-left edge -> bottom-left corner
  { id: 11, u: 2, v: 3, w: 0, cwIndex: 11, dropOrder: 4 },
  { id: 12, u: 1, v: 3, w: 0, cwIndex: 12, dropOrder: 5 },
  { id: 13, u: 0, v: 3, w: 0, cwIndex: 13, dropOrder: 6 },
  // Left vertical
  { id: 14, u: 0, v: 3, w: 1, cwIndex: 14, dropOrder: 8 },
  { id: 15, u: 0, v: 3, w: 2, cwIndex: 15, dropOrder: 9 },
  // Top-left corner -> top-left edge back to top apex
  { id: 16, u: 0, v: 3, w: 3, cwIndex: 16, dropOrder: 16 },
  { id: 17, u: 0, v: 2, w: 3, cwIndex: 17, dropOrder: 17 },
  { id: 18, u: 0, v: 1, w: 3, cwIndex: 18, dropOrder: 18 },
];

// True 30-degree isometric unit cube vectors (DX, DY, DZ = 2*DY)
const DX = 18;
const DY = 10.4;
const DZ = 20.8;
const OX = 110;
const OY = 108;

function cubeFaces(u: number, v: number, w: number) {
  // Center of cube's top-front-bottom-center junction vertex
  const cx = OX + (u - v) * DX;
  const cy = OY + (u + v) * DY - w * DZ;
  const p = (x: number, y: number) => `${x.toFixed(1)},${y.toFixed(1)}`;
  const top = [
    p(cx, cy),
    p(cx + DX, cy - DY),
    p(cx, cy - 2 * DY),
    p(cx - DX, cy - DY),
  ].join(" ");
  const left = [
    p(cx - DX, cy - DY),
    p(cx, cy),
    p(cx, cy + DZ),
    p(cx - DX, cy - DY + DZ),
  ].join(" ");
  const right = [
    p(cx, cy),
    p(cx + DX, cy - DY),
    p(cx + DX, cy - DY + DZ),
    p(cx, cy + DZ),
  ].join(" ");
  return { top, left, right };
}

interface Props {
  ready: boolean;
  statusText?: string;
  onFinish: () => void;
}

export const StartupSplash: React.FC<Props> = ({ ready, statusText, onFinish }) => {
  const [phase, setPhase] = useState<"dropping" | "looping" | "exiting">("dropping");
  const [activeCw, setActiveCw] = useState<number>(-1);
  const [prevCw, setPrevCw] = useState<number>(-1);
  const [loopTicks, setLoopTicks] = useState<number>(0);

  // Exact 3D isometric painter's order: lowest (u + v + w) back-most -> highest front-most
  const sortedCubes = useMemo(
    () => [...G_CUBES].sort((a, b) => (a.u + a.v + a.w) - (b.u + b.v + b.w)),
    []
  );

  // Wait for all 19 cubes to land (~1.25s) before starting the clockwise transparent-cube loop
  useEffect(() => {
    const t = window.setTimeout(() => {
      setPhase("looping");
      setActiveCw(0);
    }, 1250);
    return () => window.clearTimeout(t);
  }, []);

  // Clockwise loop: active cube becomes transparent, previous returns to grey-black, then settles to matte black
  useEffect(() => {
    if (phase !== "looping") return;
    const iv = window.setInterval(() => {
      setActiveCw((curr) => {
        setPrevCw(curr);
        return (curr + 1) % G_CUBES.length;
      });
      setLoopTicks((n) => n + 1);
    }, 105);
    return () => window.clearInterval(iv);
  }, [phase]);

  // Smooth exit once app is ready AND at least ~14 clockwise ticks have run
  useEffect(() => {
    if (phase !== "looping" || !ready || loopTicks < 14) return;
    setPhase("exiting");
  }, [phase, ready, loopTicks]);

  const finish = useRef(onFinish);
  finish.current = onFinish;
  useEffect(() => {
    if (phase !== "exiting") return;
    const done = window.setTimeout(() => finish.current(), 420);
    return () => window.clearTimeout(done);
  }, [phase]);

  return (
    <div
      className={`mc-splash-overlay ${phase === "exiting" ? "is-exiting" : ""}`}
      aria-busy={phase !== "exiting"}
      aria-label="正在启动工作台"
    >
      <style>{`
        .mc-splash-overlay {
          position: fixed;
          inset: 0;
          z-index: 9999;
          display: flex;
          flex-direction: column;
          align-items: center;
          justify-content: center;
          background: rgba(14, 17, 24, 0.54);
          backdrop-filter: blur(28px) saturate(1.35);
          -webkit-backdrop-filter: blur(28px) saturate(1.35);
          transition: opacity 420ms cubic-bezier(0.22, 1, 0.36, 1), transform 420ms cubic-bezier(0.22, 1, 0.36, 1);
          user-select: none;
        }
        [data-theme="light"] .mc-splash-overlay {
          background: rgba(244, 246, 250, 0.62);
        }
        .mc-splash-overlay.is-exiting {
          opacity: 0;
          transform: scale(1.03);
          pointer-events: none;
        }
        @keyframes mcCubeDrop {
          0% {
            opacity: 0;
            transform: translateY(-96px) scale(0.92);
          }
          74% {
            opacity: 1;
            transform: translateY(3px) scale(1);
          }
          100% {
            opacity: 1;
            transform: translateY(0) scale(1);
          }
        }
        .mc-cube-group {
          opacity: 0;
          animation: mcCubeDrop 420ms cubic-bezier(0.22, 1, 0.36, 1) forwards;
          transform-box: fill-box;
          transform-origin: center;
        }
        .mc-cube-face {
          transition: fill 140ms ease, stroke 140ms ease, opacity 140ms ease, filter 140ms ease;
        }
        .mc-splash-caption {
          margin-top: 14px;
          font-size: 13px;
          letter-spacing: 0.08em;
          color: rgba(226, 232, 240, 0.78);
          font-weight: 500;
        }
        [data-theme="light"] .mc-splash-caption {
          color: rgba(30, 41, 59, 0.72);
        }
      `}</style>

      <div style={{ position: "relative", display: "flex", flexDirection: "column", alignItems: "center" }}>
        <svg
          width="220"
          height="220"
          viewBox="0 0 220 220"
          fill="none"
          style={{ overflow: "visible", filter: "drop-shadow(0 20px 36px rgba(0,0,0,0.38))" }}
        >
          {sortedCubes.map((cube) => {
            const { top, left, right } = cubeFaces(cube.u, cube.v, cube.w);
            const isTransparent = phase === "looping" && cube.cwIndex === activeCw;
            const isGreyBlack = phase === "looping" && cube.cwIndex === prevCw;

            const topFill = isTransparent
              ? "rgba(255, 255, 255, 0.18)"
              : isGreyBlack
                ? "#434856"
                : "#2b2f38";
            const leftFill = isTransparent
              ? "rgba(255, 255, 255, 0.10)"
              : isGreyBlack
                ? "#303540"
                : "#1b1e25";
            const rightFill = isTransparent
              ? "rgba(255, 255, 255, 0.05)"
              : isGreyBlack
                ? "#22262f"
                : "#111318";
            const strokeColor = isTransparent
              ? "rgba(255, 255, 255, 0.78)"
              : isGreyBlack
                ? "rgba(255, 255, 255, 0.20)"
                : "rgba(255, 255, 255, 0.09)";

            return (
              <g
                key={cube.id}
                className="mc-cube-group"
                style={{
                  animationDelay: `${cube.dropOrder * 44}ms`,
                  filter: isTransparent ? "drop-shadow(0 0 10px rgba(255,255,255,0.38))" : undefined,
                }}
              >
                <polygon
                  className="mc-cube-face"
                  points={top}
                  fill={topFill}
                  stroke={strokeColor}
                  strokeWidth={isTransparent ? 1.15 : 0.7}
                  strokeLinejoin="round"
                />
                <polygon
                  className="mc-cube-face"
                  points={left}
                  fill={leftFill}
                  stroke={strokeColor}
                  strokeWidth={isTransparent ? 1.15 : 0.7}
                  strokeLinejoin="round"
                />
                <polygon
                  className="mc-cube-face"
                  points={right}
                  fill={rightFill}
                  stroke={strokeColor}
                  strokeWidth={isTransparent ? 1.15 : 0.7}
                  strokeLinejoin="round"
                />
              </g>
            );
          })}
        </svg>

        <div className="mc-splash-caption">
          {statusText || (phase === "dropping" ? "正在构建工作台..." : "正在加载核心模块...")}
        </div>
      </div>
    </div>
  );
};
