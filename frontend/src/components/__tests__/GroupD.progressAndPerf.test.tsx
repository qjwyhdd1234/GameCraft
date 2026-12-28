import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ChatPane } from "../ChatPane";
import {
  getPerfSnapshot,
  installPerfTraceHook,
  markFirstModelText,
  markFirstToolResult,
  markFirstVisibleFrame,
  markHostAck,
  markSendingPainted,
  markSteerApplied,
  markSteerQueued,
  markTurnDone,
  markTurnStart,
  resetPerfTrace,
} from "../../perfTrace";
import type { LiveSteerEntry, TurnPhase } from "../../types";

function renderChatPaneWithPhase(overrides: {
  sending?: boolean;
  turnPhase?: TurnPhase;
  turnMeta?: { lastTool?: string; lastOutcome?: string; stopping?: boolean } | null;
  liveStatus?: string;
  liveSteers?: Array<string | LiveSteerEntry>;
  onStop?: () => void;
  onSend?: (text: string) => void;
  onSteerLive?: (text: string) => void;
}) {
  return render(
    <ChatPane
      projectId="proj-d"
      widthPercent={50}
      activeSession={{
        id: "sess-d",
        project_id: "proj-d",
        title: "Group D Test",
        provider: "cli_agy",
        created_at: "2026-12-27T08:00:00Z",
        updated_at: "2026-12-27T08:00:00Z",
      }}
      messages={[]}
      modelCatalog={[]}
      provider="cli_agy"
      model="gemini-helium-high"
      effort="high"
      mode="agent"
      speed="auto"
      workflowDomain="auto"
      attachedPicks={[]}
      mentionedFiles={[]}
      sending={overrides.sending ?? true}
      liveStatus={overrides.liveStatus ?? ""}
      liveText=""
      liveTools={[]}
      liveSteers={overrides.liveSteers ?? []}
      turnPhase={overrides.turnPhase ?? "sending"}
      turnMeta={overrides.turnMeta ?? null}
      onSelectModel={vi.fn()}
      onRefreshCatalog={vi.fn()}
      onManageProviders={vi.fn()}
      onChangeEffort={vi.fn()}
      onChangeMode={vi.fn()}
      onChangeSpeed={vi.fn()}
      onChangeWorkflowDomain={vi.fn()}
      onRemovePick={vi.fn()}
      onAddMentionFile={vi.fn()}
      onRemoveMentionFile={vi.fn()}
      onUploadImage={vi.fn()}
      onOpenSnapshot={vi.fn()}
      onQuickAction={vi.fn()}
      onSend={overrides.onSend ?? vi.fn()}
      onSteerLive={overrides.onSteerLive ?? vi.fn()}
      onStop={overrides.onStop ?? vi.fn()}
      onToast={vi.fn()}
    />
  );
}

describe("Group D: Conversation-only output, steering distinction & monotonic perf trace (D01, D08)", () => {
  beforeEach(() => {
    resetPerfTrace();
    installPerfTraceHook();
  });

  afterEach(() => {
    cleanup();
  });

  it.each(["sending", "accepted", "waiting_model", "tool_running", "rendering"] as const)(
    "keeps %s bookkeeping outside the conversation even before the first word", (turnPhase) => {
      const {container} = renderChatPaneWithPhase({ turnPhase, liveStatus: "第 3 次决策 · 正在接收并校验模型输出" });
      expect(screen.queryByTestId("composer-progress-bar")).toBeNull();
      expect(container.textContent).not.toMatch(/模型处理中|任务已接收|正在发送|次决策|模型输出|正在执行工具|渲染确认中/);
      expect(container.querySelector(".thinking-skeleton, .dc-live-head")).toBeNull();
      expect(screen.getByRole("button", {name:"停止执行"})).toBeTruthy();
    }
  );

  it("distinguishes steer_queued (已收到调整) from steer_applied (已应用调整)", () => {
    renderChatPaneWithPhase({
      turnPhase: "tool_running",
      turnMeta: { lastTool: "model.patch", lastOutcome: "底盘完成" },
      liveSteers: [
        { id: "s1", text: "上层屋顶改成蓝色", state: "queued", queuedAtMs: 10 },
        { id: "s2", text: "底座尺寸保持不变", state: "applied", queuedAtMs: 12, appliedAtMs: 40 },
      ],
    });
    expect(screen.getByTestId("progress-steer-queued").textContent).toContain("已收到调整：上层屋顶改成蓝色");
    expect(screen.getByTestId("progress-steer-applied").textContent).toContain("已应用调整：底座尺寸保持不变");
    expect(screen.queryByText(/底盘完成/)).toBeNull();
  });

  it("disables composer stop button while stopping (idempotent hard stop)", () => {
    const onStop = vi.fn();
    renderChatPaneWithPhase({
      turnPhase: "stopping",
      turnMeta: { stopping: true },
      onStop,
    });
    const stopBtn = screen.getByRole("button", {name:"正在停止"}) as HTMLButtonElement;
    expect(stopBtn.disabled).toBe(true);
    expect(screen.queryByTestId("composer-progress-bar")).toBeNull();
    fireEvent.click(stopBtn);
    fireEvent.click(stopBtn);
    expect(onStop).not.toHaveBeenCalled();
  });

  it("sends natural-language stop-word phrases verbatim without intercepting them", () => {
    const onSend = vi.fn();
    const onStop = vi.fn();
    renderChatPaneWithPhase({ sending: false, turnPhase: "idle", onSend, onStop });
    const textarea = screen.getByPlaceholderText(/发消息/) as HTMLTextAreaElement;

    fireEvent.change(textarea, { target: { value: "不要停止，把停止按钮改小一点" } });
    fireEvent.keyDown(textarea, { key: "Enter", shiftKey: false });
    expect(onSend).toHaveBeenCalledWith("不要停止，把停止按钮改小一点");
    expect(onStop).not.toHaveBeenCalled();
  });

  it("records monotonic milestones and exposes read-only window.__gamecraftPerfTrace p95 summary", () => {
    for (let i = 0; i < 20; i++) {
      const id = `req-${i}`;
      const base = i * 1000;
      markTurnStart(id, { sessionId: "s1", projectId: "p1" }, base);
      markSendingPainted(id, base + 5 + (i % 4));
      markHostAck(id, base + 20 + i);
      markFirstModelText(id, base + 80 + i * 2);
      markFirstToolResult(id, base + 150 + i * 3);
      markFirstVisibleFrame(id, base + 220 + i * 4);
      markSteerQueued(id, base + 250);
      markSteerApplied(id, base + 280 + i);
      markTurnDone(id, base + 400 + i * 5);
    }

    const snap = getPerfSnapshot();
    expect(snap.turns).toHaveLength(20);
    expect(snap.intervals.sendToPaint.count).toBe(20);
    expect(snap.intervals.sendToHostAck.p95Ms).toBeGreaterThanOrEqual(snap.intervals.sendToPaint.p95Ms!);
    expect(snap.intervals.sendToFirstVisibleFrame.p95Ms).toBeGreaterThanOrEqual(snap.intervals.sendToHostAck.p95Ms!);
    expect(snap.intervals.steerQueuedToApplied.count).toBe(20);

    const hook = (window as any).__gamecraftPerfTrace;
    expect(hook).toBeTruthy();
    expect(hook.getLatest()?.requestId).toBe("req-19");
    expect(hook.getSummary().sendToHostAck.count).toBe(20);
    expect(Object.isFrozen(hook)).toBe(true);
  });

  it("never echoes stale host status after acknowledgement", () => {
    const {container} = renderChatPaneWithPhase({ turnPhase:"accepted", liveStatus:"正在等待后台接收…" });
    expect(container.textContent).not.toMatch(/任务已接收|等待后台接收|等待模型/);
  });

  it("records sendingPaintSkipped=true instead of fake paint timestamp when response finishes before paint", () => {
    // Case 1: turn finishes before markSendingPainted ever fires
    markTurnStart("fast-1", { sessionId: "s1", projectId: "p1" }, 100);
    markTurnDone("fast-1", 112);
    markSendingPainted("fast-1", 130);

    // Case 2: doneMs < sendingPaintedMs
    markTurnStart("fast-2", { sessionId: "s1", projectId: "p1" }, 200);
    markSendingPainted("fast-2", 240);
    markTurnDone("fast-2", 215);

    const snap = getPerfSnapshot();
    const t1 = snap.turns.find((t) => t.requestId === "fast-1");
    const t2 = snap.turns.find((t) => t.requestId === "fast-2");
    expect(t1).toMatchObject({ sendingPaintedMs: null, sendingPaintSkipped: true });
    expect(t2).toMatchObject({ sendingPaintedMs: null, sendingPaintSkipped: true, sendingPaintSkipReason: "response_before_paint" });
    expect(snap.intervals.sendToPaint.count).toBe(0);
    expect(snap.intervals.sendToPaint.skipped).toBe(2);
  });
});
