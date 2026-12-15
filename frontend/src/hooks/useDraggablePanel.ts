import React, { useEffect, useRef, useState } from "react";

interface Offset {
  x: number;
  y: number;
}

interface UseDraggablePanelOptions {
  storageKey: string;
  containerRef?: React.RefObject<HTMLElement | null>;
  scale?: number;
}

/**
 * Makes any floating canvas toolbar/card smoothly draggable inside its viewport bounds,
 * persisting offset in localStorage and supporting double-click on the grip to reset.
 */
export function useDraggablePanel({ storageKey, containerRef, scale = 1 }: UseDraggablePanelOptions) {
  const [offset, setOffset] = useState<Offset>(() => {
    try {
      const raw = window.localStorage.getItem(`dc_panel_pos_${storageKey}`);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (typeof parsed?.x === "number" && typeof parsed?.y === "number") {
          return { x: parsed.x, y: parsed.y };
        }
      }
    } catch {}
    return { x: 0, y: 0 };
  });

  const [dragging, setDragging] = useState(false);
  const panelRef = useRef<HTMLDivElement | null>(null);
  const offsetRef = useRef(offset);
  offsetRef.current = offset;
  const scaleRef = useRef(scale);
  scaleRef.current = scale || 1;
  const activeEndRef = useRef<(() => void) | null>(null);
  const prevStorageKeyRef = useRef(storageKey);

  useEffect(() => {
    if (prevStorageKeyRef.current === storageKey) return;
    prevStorageKeyRef.current = storageKey;
    activeEndRef.current?.();
    let loaded: Offset = { x: 0, y: 0 };
    try {
      const raw = window.localStorage.getItem(`dc_panel_pos_${storageKey}`);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (typeof parsed?.x === "number" && typeof parsed?.y === "number") {
          loaded = { x: parsed.x, y: parsed.y };
        }
      }
    } catch {}
    offsetRef.current = loaded;
    setOffset(loaded);
  }, [storageKey]);

  useEffect(() => () => {
    activeEndRef.current?.();
  }, []);

  const saveOffset = (next: Offset) => {
    try {
      window.localStorage.setItem(`dc_panel_pos_${storageKey}`, JSON.stringify(next));
    } catch {}
  };

  const resetOffset = () => {
    const zero = { x: 0, y: 0 };
    offsetRef.current = zero;
    setOffset(zero);
    saveOffset(zero);
  };

  // Keep panel inside container on window resize
  useEffect(() => {
    const clampOnResize = () => {
      const el = panelRef.current;
      const box = containerRef?.current?.getBoundingClientRect();
      if (!el || !box) return;
      const cur = offsetRef.current;
      const r = el.getBoundingClientRect();
      const invScale = 1 / Math.max(0.2, scaleRef.current);
      let dxPx = 0;
      let dyPx = 0;
      if (r.left < box.left + 6) dxPx += box.left + 6 - r.left;
      if (r.right > box.right - 6) dxPx -= r.right - (box.right - 6);
      if (r.top < box.top + 6) dyPx += box.top + 6 - r.top;
      if (r.bottom > box.bottom - 6) dyPx -= r.bottom - (box.bottom - 6);
      const nx = cur.x + dxPx * invScale;
      const ny = cur.y + dyPx * invScale;
      if (Math.abs(nx - cur.x) > 1 || Math.abs(ny - cur.y) > 1) {
        const clamped = { x: Math.round(nx), y: Math.round(ny) };
        offsetRef.current = clamped;
        setOffset(clamped);
        saveOffset(clamped);
      }
    };
    window.addEventListener("resize", clampOnResize);
    return () => window.removeEventListener("resize", clampOnResize);
  }, [storageKey]);

  const onGripMouseDown = (e: React.MouseEvent) => {
    if (e.button !== 0) return;
    const tgt = e.target as HTMLElement | null;
    if (tgt && tgt.closest("button, input, textarea, select, a")) return;
    e.preventDefault();
    e.stopPropagation();

    const startX = e.clientX;
    const startY = e.clientY;
    const orig = { ...offsetRef.current };
    const invScale = 1 / Math.max(0.2, scaleRef.current);
    const el = panelRef.current;
    const panelRect = el?.getBoundingClientRect();
    const boxRect = containerRef?.current?.getBoundingClientRect();

    // Pre-compute allowable delta bounds around current position (screen pixels)
    let minDx = -9999;
    let maxDx = 9999;
    let minDy = -9999;
    let maxDy = 9999;
    if (panelRect && boxRect) {
      minDx = Math.min(0, boxRect.left + 6 - panelRect.left);
      maxDx = Math.max(0, boxRect.right - 6 - panelRect.right);
      minDy = Math.min(0, boxRect.top + 6 - panelRect.top);
      maxDy = Math.max(0, boxRect.bottom - 6 - panelRect.bottom);
    }

    // Terminate any stale drag before starting a fresh one
    activeEndRef.current?.();

    setDragging(true);
    let rafId: number | null = null;
    let latestDx = 0;
    let latestDy = 0;
    let ended = false;

    const flush = () => {
      rafId = null;
      const cdx = Math.max(minDx, Math.min(maxDx, latestDx)) * invScale;
      const cdy = Math.max(minDy, Math.min(maxDy, latestDy)) * invScale;
      const next = { x: Math.round(orig.x + cdx), y: Math.round(orig.y + cdy) };
      offsetRef.current = next;
      setOffset(next);
    };

    const onUp = () => {
      if (ended) return;
      ended = true;
      activeEndRef.current = null;
      if (rafId !== null) {
        cancelAnimationFrame(rafId);
        flush();
      }
      setDragging(false);
      saveOffset(offsetRef.current);
      window.removeEventListener("mousemove", onMove, true);
      window.removeEventListener("mouseup", onUp, true);
      window.removeEventListener("pointerup", onUp, true);
      window.removeEventListener("pointercancel", onUp, true);
      window.removeEventListener("blur", onUp);
      window.removeEventListener("contextmenu", onUp, true);
    };

    const onMove = (mv: MouseEvent) => {
      if (ended) return;
      // Guarantee hold-to-drag only: if left button is no longer pressed, release immediately
      if ((mv.buttons & 1) === 0) {
        onUp();
        return;
      }
      latestDx = mv.clientX - startX;
      latestDy = mv.clientY - startY;
      if (rafId === null) rafId = requestAnimationFrame(flush);
    };

    activeEndRef.current = onUp;
    // Use capture phase so stopPropagation() on the floating card can never swallow mouseup
    window.addEventListener("mousemove", onMove, true);
    window.addEventListener("mouseup", onUp, true);
    window.addEventListener("pointerup", onUp, true);
    window.addEventListener("pointercancel", onUp, true);
    window.addEventListener("blur", onUp);
    window.addEventListener("contextmenu", onUp, true);
  };

  return {
    panelRef,
    offset,
    dragging,
    resetOffset,
    gripProps: {
      onMouseDown: onGripMouseDown,
      onDoubleClick: (e: React.MouseEvent) => {
        const tgt = e.target as HTMLElement | null;
        if (tgt && tgt.closest("button, input, textarea, select, a")) return;
        e.stopPropagation();
        resetOffset();
      },
      title: "按住拖动工具条位置 · 双击复位默认位置",
    },
  };
}
