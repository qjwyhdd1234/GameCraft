/**
 * Monotonic client-side performance trace for Group D (D01, D08).
 *
 * Uses `performance.now()` exclusively within the same page session so client
 * milestones are never subtracted from wall-clock or server-clock timestamps.
 * Exposes a read-only diagnostic hook on `window.__gamecraftPerfTrace`.
 */

export interface PerfTurnTrace {
  requestId: string;
  sessionId?: string;
  projectId?: string;
  sendClickedMs: number;
  sendingPaintedMs: number | null;
  sendingPaintSkipped: boolean;
  sendingPaintSkipReason?: "completed_before_paint" | "response_before_paint";
  hostAckMs: number | null;
  firstModelTextMs: number | null;
  firstVisibleStreamTextMs: number | null;
  firstToolResultMs: number | null;
  firstVisibleFrameMs: number | null;
  steerQueuedMs: number | null;
  steerAppliedMs: number | null;
  doneMs: number | null;
  frameCount: number;
  visibleFrameCount: number;
  droppedFrameCount: number;
}

export interface PerfIntervalSummary {
  count: number;
  missing?: number;
  skipped?: number;
  p50Ms: number | null;
  p95Ms: number | null;
  minMs: number | null;
  maxMs: number | null;
}

export interface PerfTraceSnapshot {
  turns: ReadonlyArray<Readonly<PerfTurnTrace>>;
  latest: Readonly<PerfTurnTrace> | null;
  intervals: {
    sendToPaint: PerfIntervalSummary;
    sendToHostAck: PerfIntervalSummary;
    sendToFirstText: PerfIntervalSummary;
    sendToFirstVisibleStreamText: PerfIntervalSummary;
    sendToFirstTool: PerfIntervalSummary;
    sendToFirstVisibleFrame: PerfIntervalSummary;
    steerQueuedToApplied: PerfIntervalSummary;
    sendToDone: PerfIntervalSummary;
  };
}

const MAX_TRACES = 50;
const tracesById = new Map<string, PerfTurnTrace>();
const traceOrder: string[] = [];

function nowMono(): number {
  return typeof performance !== "undefined" && typeof performance.now === "function"
    ? performance.now()
    : 0;
}

function roundMs(value: number): number {
  return Math.round(value * 100) / 100;
}

function percentile(sorted: number[], p: number): number | null {
  if (!sorted.length) return null;
  const idx = Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1));
  return roundMs(sorted[idx]);
}

function summarize(values: number[]): PerfIntervalSummary {
  const valid = values.filter((v) => Number.isFinite(v) && v >= 0).sort((a, b) => a - b);
  if (!valid.length) {
    return { count: 0, p50Ms: null, p95Ms: null, minMs: null, maxMs: null };
  }
  return {
    count: valid.length,
    p50Ms: percentile(valid, 50),
    p95Ms: percentile(valid, 95),
    minMs: roundMs(valid[0]),
    maxMs: roundMs(valid[valid.length - 1]),
  };
}

function getOrCreate(requestId: string, atMs = nowMono(), meta?: { sessionId?: string; projectId?: string }): PerfTurnTrace {
  let trace = tracesById.get(requestId);
  if (!trace) {
    trace = {
      requestId,
      sessionId: meta?.sessionId,
      projectId: meta?.projectId,
      sendClickedMs: roundMs(atMs),
      sendingPaintedMs: null,
      sendingPaintSkipped: false,
      hostAckMs: null,
      firstModelTextMs: null,
      firstVisibleStreamTextMs: null,
      firstToolResultMs: null,
      firstVisibleFrameMs: null,
      steerQueuedMs: null,
      steerAppliedMs: null,
      doneMs: null,
      frameCount: 0,
      visibleFrameCount: 0,
      droppedFrameCount: 0,
    };
    tracesById.set(requestId, trace);
    traceOrder.push(requestId);
    while (traceOrder.length > MAX_TRACES) {
      const oldest = traceOrder.shift();
      if (oldest) tracesById.delete(oldest);
    }
  }
  return trace;
}

export function markTurnStart(requestId: string, meta?: { sessionId?: string; projectId?: string }, atMs = nowMono()): void {
  if (!requestId) return;
  const trace = getOrCreate(requestId, atMs, meta);
  trace.sendClickedMs = roundMs(atMs);
  if (meta?.sessionId) trace.sessionId = meta.sessionId;
  if (meta?.projectId) trace.projectId = meta.projectId;
}

export function markSendingPainted(requestId: string, atMs = nowMono()): void {
  if (!requestId) return;
  const trace = tracesById.get(requestId);
  if (!trace || trace.sendingPaintedMs !== null || trace.sendingPaintSkipped) return;
  const paintedMs = roundMs(atMs);
  // Do not backfill or record a fake sending-state paint if the turn already finished.
  if (trace.doneMs !== null && paintedMs >= trace.doneMs) {
    trace.sendingPaintSkipped = true;
    trace.sendingPaintSkipReason = "completed_before_paint";
    return;
  }
  if (trace.doneMs !== null && trace.doneMs < paintedMs) {
    trace.sendingPaintSkipped = true;
    trace.sendingPaintSkipReason = "response_before_paint";
    return;
  }
  trace.sendingPaintedMs = paintedMs;
}

export function markHostAck(requestId: string, atMs = nowMono()): void {
  if (!requestId) return;
  const trace = tracesById.get(requestId);
  if (trace && trace.hostAckMs === null) {
    trace.hostAckMs = roundMs(atMs);
  }
}

export function markFirstModelText(requestId: string, atMs = nowMono()): void {
  if (!requestId) return;
  const trace = tracesById.get(requestId);
  if (trace && trace.firstModelTextMs === null) {
    trace.firstModelTextMs = roundMs(atMs);
  }
}

/** Viewport observation only. Never infer a rendered answer from transport timing. */
export function markVisibleStreamText(requestId: string, atMs = nowMono()): void {
  const trace = tracesById.get(requestId);
  if (trace && trace.firstVisibleStreamTextMs === null && trace.doneMs === null) {
    trace.firstVisibleStreamTextMs = roundMs(atMs);
  }
}

export function markFirstToolResult(requestId: string, atMs = nowMono()): void {
  if (!requestId) return;
  const trace = tracesById.get(requestId);
  if (trace && trace.firstToolResultMs === null) {
    trace.firstToolResultMs = roundMs(atMs);
  }
}

export function markFrameReceived(requestId: string, dropped = false): void {
  if (!requestId) return;
  const trace = tracesById.get(requestId);
  if (!trace) return;
  trace.frameCount += 1;
  if (dropped) trace.droppedFrameCount += 1;
}

export function markFirstVisibleFrame(requestId: string, atMs = nowMono()): void {
  if (!requestId) return;
  const trace = tracesById.get(requestId);
  if (!trace) return;
  trace.visibleFrameCount += 1;
  if (trace.firstVisibleFrameMs === null) {
    trace.firstVisibleFrameMs = roundMs(atMs);
  }
}

export function markSteerQueued(requestId: string, atMs = nowMono()): void {
  if (!requestId) return;
  const trace = tracesById.get(requestId);
  if (trace) {
    trace.steerQueuedMs = roundMs(atMs);
  }
}

export function markSteerApplied(requestId: string, atMs = nowMono()): void {
  if (!requestId) return;
  const trace = tracesById.get(requestId);
  if (trace) {
    trace.steerAppliedMs = roundMs(atMs);
  }
}

export function markTurnDone(requestId: string, atMs = nowMono()): void {
  if (!requestId) return;
  const trace = tracesById.get(requestId);
  if (trace && trace.doneMs === null) {
    trace.doneMs = roundMs(atMs);
    if (trace.sendingPaintedMs === null) {
      trace.sendingPaintSkipped = true;
      trace.sendingPaintSkipReason = "completed_before_paint";
    } else if (trace.doneMs < trace.sendingPaintedMs) {
      trace.sendingPaintSkipped = true;
      trace.sendingPaintSkipReason = "response_before_paint";
      trace.sendingPaintedMs = null;
    }
  }
}

export function resetPerfTrace(): void {
  tracesById.clear();
  traceOrder.length = 0;
}

export function getPerfSnapshot(): PerfTraceSnapshot {
  const turns = traceOrder
    .map((id) => tracesById.get(id))
    .filter((t): t is PerfTurnTrace => Boolean(t))
    .map((t) => Object.freeze({ ...t }));

  const diff = (fn: (t: PerfTurnTrace) => number | null): number[] => {
    const out: number[] = [];
    for (const t of turns) {
      const end = fn(t);
      if (end !== null && Number.isFinite(end)) {
        out.push(end - t.sendClickedMs);
      }
    }
    return out;
  };

  const steerDiffs: number[] = [];
  for (const t of turns) {
    if (t.steerQueuedMs !== null && t.steerAppliedMs !== null && t.steerAppliedMs >= t.steerQueuedMs) {
      steerDiffs.push(t.steerAppliedMs - t.steerQueuedMs);
    }
  }

  const paintValues: number[] = [];
  let paintSkipped = 0;
  let paintMissing = 0;
  for (const t of turns) {
    if (t.sendingPaintSkipped) {
      paintSkipped += 1;
    } else if (t.sendingPaintedMs !== null && Number.isFinite(t.sendingPaintedMs)) {
      if (t.doneMs !== null && t.doneMs < t.sendingPaintedMs) {
        paintSkipped += 1;
      } else {
        paintValues.push(t.sendingPaintedMs - t.sendClickedMs);
      }
    } else {
      paintMissing += 1;
    }
  }

  return Object.freeze({
    turns: Object.freeze(turns),
    latest: turns.length ? turns[turns.length - 1] : null,
    intervals: Object.freeze({
      sendToPaint: { ...summarize(paintValues), missing: paintMissing, skipped: paintSkipped },
      sendToHostAck: summarize(diff((t) => t.hostAckMs)),
      sendToFirstText: summarize(diff((t) => t.firstModelTextMs)),
      sendToFirstVisibleStreamText: summarize(diff((t) => t.firstVisibleStreamTextMs)),
      sendToFirstTool: summarize(diff((t) => t.firstToolResultMs)),
      sendToFirstVisibleFrame: summarize(diff((t) => t.firstVisibleFrameMs)),
      steerQueuedToApplied: summarize(steerDiffs),
      sendToDone: summarize(diff((t) => t.doneMs)),
    }),
  });
}

export interface ReadOnlyPerfHook {
  readonly getSnapshot: () => PerfTraceSnapshot;
  readonly getLatest: () => Readonly<PerfTurnTrace> | null;
  readonly getHistory: () => ReadonlyArray<Readonly<PerfTurnTrace>>;
  readonly getSummary: () => PerfTraceSnapshot["intervals"];
}

export function installPerfTraceHook(): void {
  if (typeof window === "undefined") return;
  const hook: ReadOnlyPerfHook = Object.freeze({
    getSnapshot: () => getPerfSnapshot(),
    getLatest: () => getPerfSnapshot().latest,
    getHistory: () => getPerfSnapshot().turns,
    getSummary: () => getPerfSnapshot().intervals,
  });
  try {
    Object.defineProperty(window, "__gamecraftPerfTrace", {
      value: hook,
      configurable: true,
      writable: false,
      enumerable: false,
    });
  } catch {
    (window as unknown as Record<string, unknown>).__gamecraftPerfTrace = hook;
  }
}

installPerfTraceHook();
