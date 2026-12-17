import React, { useCallback, useEffect, useRef, useState } from "react";
import { MoveHorizontal } from "lucide-react";
import type { VisualEvolutionStep } from "../types";

interface Props {
  beforeUrl: string;
  afterUrl: string;
  beforeLabel?: string;
  afterLabel?: string;
  steps?: VisualEvolutionStep[];
  liveBadge?: string;
  compact?: boolean;
}

/**
 * Interactive horizontal split-curtain Before / After comparison viewer
 * with optional intermediate step timeline scrubber (初始 -> 过程第 N 步 -> 最终结果).
 */
export const BeforeAfterSlider: React.FC<Props> = ({
  beforeUrl,
  afterUrl,
  beforeLabel = "初始状态",
  afterLabel = "最终结果",
  steps = [],
  liveBadge = "",
  compact = false,
}) => {
  const [splitPct, setSplitPct] = useState(50);
  const [dragging, setDragging] = useState(false);
  const draggingRef = useRef(false);
  const rafRef = useRef<number | null>(null);
  const pendingXRef = useRef<number>(0);
  const [selectedAfterIdx, setSelectedAfterIdx] = useState<number | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const timelineWheelCleanupRef = useRef<(() => void) | null>(null);
  const timelineRef = useCallback((el: HTMLDivElement | null) => {
    if (timelineWheelCleanupRef.current) {
      timelineWheelCleanupRef.current();
      timelineWheelCleanupRef.current = null;
    }
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      if (el.scrollWidth <= el.clientWidth + 1) return;
      const scale = e.deltaMode === 1 ? 32 : e.deltaMode === 2 ? el.clientWidth : 1;
      const dx = e.deltaX * scale;
      const dy = e.deltaY * scale;
      const delta = Math.abs(dy) >= Math.abs(dx) ? dy : dx;
      if (!delta) return;
      e.preventDefault();
      e.stopPropagation();
      el.scrollLeft += delta;
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    timelineWheelCleanupRef.current = () => el.removeEventListener("wheel", onWheel);
  }, []);

  // Reset selected step whenever switching to a different evolution record
  useEffect(() => {
    setSelectedAfterIdx(null);
  }, [beforeUrl, afterUrl, steps.length]);

  useEffect(() => () => {
    if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
  }, []);

  const imgSteps = steps.filter((s) => Boolean(s.imageUrl));
  const resolvedBefore = beforeUrl || (imgSteps[0]?.imageUrl ?? "");
  const activeStep =
    selectedAfterIdx !== null && imgSteps[selectedAfterIdx]
      ? imgSteps[selectedAfterIdx]
      : null;
  const resolvedAfter = activeStep?.imageUrl || afterUrl || (imgSteps[imgSteps.length - 1]?.imageUrl ?? resolvedBefore);
  const resolvedAfterLabel = activeStep?.label || afterLabel;

  const updateFromClientX = (clientX: number) => {
    const el = stageRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 1) return;
    const pct = ((clientX - rect.left) / rect.width) * 100;
    setSplitPct(Math.max(2, Math.min(98, Math.round(pct * 10) / 10)));
  };

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.stopPropagation();
    try {
      (e.currentTarget as HTMLDivElement).setPointerCapture(e.pointerId);
    } catch {}
    draggingRef.current = true;
    setDragging(true);
    updateFromClientX(e.clientX);
  };

  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!draggingRef.current) return;
    pendingXRef.current = e.clientX;
    if (rafRef.current === null) {
      rafRef.current = requestAnimationFrame(() => {
        rafRef.current = null;
        updateFromClientX(pendingXRef.current);
      });
    }
  };

  const onPointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!draggingRef.current) return;
    draggingRef.current = false;
    setDragging(false);
    try {
      (e.currentTarget as HTMLDivElement).releasePointerCapture(e.pointerId);
    } catch {}
  };

  if (!resolvedBefore && !resolvedAfter) {
    return (
      <div className="qpt-empty-stage">
        <span>暂无可对比的初始与最终画面</span>
      </div>
    );
  }

  return (
    <div className={`ba-wrap ${compact ? "compact" : ""}`}>
      <div
        ref={stageRef}
        className={`ba-stage ${dragging ? "dragging" : ""}`}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        title="按住左右横拉滑杆对比初始与最终结果"
      >
        {/* Right / Bottom layer: After (最终结果) */}
        <img src={resolvedAfter} alt={resolvedAfterLabel} className="ba-img" draggable={false} />

        {/* Left / Clipped overlay: Before (初始状态) */}
        <div
          className="ba-before-clip"
          style={{ clipPath: `inset(0 ${100 - splitPct}% 0 0)` }}
        >
          <img src={resolvedBefore} alt={beforeLabel} className="ba-img" draggable={false} />
        </div>

        {/* Vertical curtain divider + handle */}
        <div className="ba-divider" style={{ left: `${splitPct}%` }}>
          <div className="ba-handle">
            <MoveHorizontal size={13} />
          </div>
        </div>

        {/* Corner labels */}
        <div className="ba-tag left">{beforeLabel}</div>
        <div className="ba-tag right">{resolvedAfterLabel}</div>
        {liveBadge && <div className="ba-live-pill">{liveBadge}</div>}
      </div>

      {/* Intermediate step filmstrip scrubber when evolution has multiple steps */}
      {imgSteps.length >= 2 && (
        <div ref={timelineRef} className="ba-timeline">
          {imgSteps.map((st, idx) => {
            const isSelected =
              selectedAfterIdx === null
                ? idx === imgSteps.length - 1
                : idx === selectedAfterIdx;
            return (
              <button
                key={`${st.index}_${idx}`}
                type="button"
                className={`ba-step-pill ${isSelected ? "active" : ""}`}
                onClick={() => setSelectedAfterIdx(idx === imgSteps.length - 1 ? null : idx)}
                title={`对比：初始 vs ${st.label}`}
              >
                <img src={st.imageUrl} alt={st.label} />
                <span>{idx === 0 ? "初始" : idx === imgSteps.length - 1 ? "最终" : `#${idx}`}</span>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
};
