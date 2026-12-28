import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import {
  createInitialModelTurnLiveState,
  markCancelStopped,
  reduceModelRuntimeEvent,
  requestTurnCancel,
  sanitizeModelStreamDelta,
} from "../../runtimeChat";
import { ChatPane } from "../ChatPane";
import type { ModelRuntimeEvent } from "../../types";

function renderLiveChatPane(extra?: Partial<React.ComponentProps<typeof ChatPane>>) {
  return render(
    <ChatPane
      projectId="proj_stream"
      widthPercent={50}
      activeSession={{
        id: "sess_stream",
        project_id: "proj_stream",
        title: "Stream",
        provider: "openai",
        created_at: "2026-12-28T00:00:00Z",
        updated_at: "2026-12-28T00:00:00Z",
      }}
      messages={[]}
      modelCatalog={[]}
      provider="openai"
      model="gpt-5.4"
      effort="medium"
      mode="agent"
      speed="auto"
      attachedPicks={[]}
      mentionedFiles={[]}
      sending={true}
      liveStatus="处理中"
      liveText=""
      liveTools={[]}
      onSelectModel={vi.fn()}
      onRefreshCatalog={vi.fn()}
      onManageProviders={vi.fn()}
      onChangeEffort={vi.fn()}
      onChangeMode={vi.fn()}
      onChangeSpeed={vi.fn()}
      onRemovePick={vi.fn()}
      onAddMentionFile={vi.fn()}
      onRemoveMentionFile={vi.fn()}
      onUploadImage={vi.fn()}
      onOpenSnapshot={vi.fn()}
      onQuickAction={vi.fn()}
      onSend={vi.fn()}
      onStop={vi.fn()}
      onToast={vi.fn()}
      {...(extra || {})}
    />
  );
}

describe("Batch R5-UI: Standard model_* streaming event & cancel state machine", () => {
  afterEach(() => {
    cleanup();
  });

  it("handles all 10 model_* events, records firstUsefulAt once, and sanitizes raw thinking/secrets", () => {
    let state = createInitialModelTurnLiveState();
    const events: ModelRuntimeEvent[] = [
      {
        type: "model_session_started",
        providerId: "openai",
        modelId: "gpt-5.4",
        protocol: "openai_responses",
        reconnectable: true,
        ts: 100,
      },
      {
        type: "model_turn_started",
        turnId: "turn_1",
        providerId: "openai",
        modelId: "gpt-5.4",
        protocol: "openai_responses",
        cancelable: true,
        ts: 110,
      },
      {
        type: "model_text_delta",
        delta: "<think>secret chain</think>你好，undoToken=tok_123 ",
        ts: 250,
      },
      {
        type: "model_text_delta",
        text: "世界！",
        ts: 300,
      },
      {
        type: "model_status",
        status: "verifying",
        progress: "正在回读验证",
        ts: 320,
      },
      {
        type: "model_tool_call",
        toolName: "project.read",
        toolProgress: "读取 src/game.js",
        ts: 340,
      },
      {
        type: "model_tool_result",
        toolName: "project.read",
        verificationState: "verified",
        toolProgress: "读取完成",
        ts: 360,
      },
      {
        type: "model_usage",
        usage: { inputTokens: 120, outputTokens: 32 },
        ts: 370,
      },
      {
        type: "model_turn_completed",
        verificationState: "verified",
        ts: 400,
      },
    ];

    for (const ev of events) {
      state = reduceModelRuntimeEvent(state, ev as unknown as Record<string, unknown>, ev.ts);
    }

    expect(state.turnId).toBe("turn_1");
    expect(state.providerId).toBe("openai");
    expect(state.modelId).toBe("gpt-5.4");
    expect(state.protocol).toBe("openai_responses");
    expect(state.connectionState).toBe("connected");
    expect(state.reconnectable).toBe(true);
    expect(state.modelState).toBe("completed");
    expect(state.currentTool).toBeNull();
    expect(state.cancelable).toBe(false);
    expect(state.verificationState).toBe("verified");
    expect(state.firstUsefulAt).toBe(250);
    expect(state.streamedText).toContain("你好，");
    expect(state.streamedText).toContain("世界！");
    expect(state.streamedText).not.toContain("secret chain");
    expect(state.streamedText).not.toContain("tok_123");

    expect(sanitizeModelStreamDelta("<thinking>hidden</thinking>ok sk-1234567890abcdef")).toBe(
      "ok [REDACTED]"
    );
  });

  it("enforces cancel state machine requested -> stopping -> stopped | stop_failed and drops late deltas/tool calls", () => {
    let state = createInitialModelTurnLiveState();
    state = reduceModelRuntimeEvent(
      state,
      { type: "model_turn_started", turnId: "t_cancel", protocol: "anthropic_messages", modelId: "claude-sonnet" },
      10
    );
    state = reduceModelRuntimeEvent(state, { type: "model_text_delta", delta: "前段内容" }, 20);
    state = requestTurnCancel(state);
    expect(state.cancelState).toBe("requested");
    state = requestTurnCancel(state);
    expect(state.cancelState).toBe("stopping");

    // Late non-terminal delta and tool call after cancel requested/stopping MUST be ignored
    state = reduceModelRuntimeEvent(state, { type: "model_text_delta", delta: "迟到文本" }, 30);
    state = reduceModelRuntimeEvent(state, { type: "model_tool_call", toolName: "project.write" }, 35);
    expect(state.streamedText).toBe("前段内容");
    expect(state.currentTool).toBeNull();

    const failedStop = markCancelStopped(state, false, "TIMEOUT");
    expect(failedStop.cancelState).toBe("stop_failed");
    expect(failedStop.cancelable).toBe(true);

    const stopped = markCancelStopped(failedStop, true);
    expect(stopped.cancelState).toBe("stopped");
    expect(stopped.modelState).toBe("cancelled");
    expect(stopped.cancelable).toBe(false);

    // Terminal model_cancelled event also cleanly transitions
    const cancelledByEv = reduceModelRuntimeEvent(state, { type: "model_cancelled", reason: "用户取消" }, 50);
    expect(cancelledByEv.cancelState).toBe("stopped");
    expect(cancelledByEv.modelState).toBe("cancelled");
    expect(cancelledByEv.errorCategory).toBe("CANCELLED");

    // Even after stopped, late deltas are ignored
    const afterStopped = reduceModelRuntimeEvent(cancelledByEv, { type: "model_text_delta", delta: "更晚文本" }, 60);
    expect(afterStopped.streamedText).toBe("前段内容");
  });

  it("handles model_error cleanly and stays compatible with legacy WS events", () => {
    let s = createInitialModelTurnLiveState();
    s = reduceModelRuntimeEvent(s, { type: "request_ack", turnId: "leg_1" }, 1);
    s = reduceModelRuntimeEvent(s, { type: "tool_start", tool: "scene.inspect" }, 2);
    expect(s.modelState).toBe("tool_running");
    expect(s.currentTool).toBe("scene.inspect");
    s = reduceModelRuntimeEvent(s, { type: "tool_end", tool: "scene.inspect", verified: true }, 3);
    expect(s.currentTool).toBeNull();
    expect(s.verificationState).toBe("verified");
    s = reduceModelRuntimeEvent(
      s,
      { type: "model_error", errorCategory: "PROVIDER_TIMEOUT", message: "上游超时" },
      4
    );
    expect(s.modelState).toBe("error");
    expect(s.connectionState).toBe("disconnected");
    expect(s.errorCategory).toBe("PROVIDER_TIMEOUT");
  });

  it("renders live protocol, tool progress, safe streamed text, and stopping state inside ChatPane", () => {
    const onStop = vi.fn();
    const onCancelStateChange = vi.fn();
    const events: Record<string, unknown>[] = [
      {
        type: "model_turn_started",
        turnId: "t_ui_1",
        providerId: "gemini",
        modelId: "gemini-2.5-pro",
        protocol: "gemini_native",
      },
      {
        type: "model_text_delta",
        delta: "<think>不应显示</think>正在修改游戏参数。",
      },
      {
        type: "model_tool_call",
        toolName: "project.patch",
        toolProgress: "更新 src/game.js",
      },
      {
        type: "model_status",
        status: "verifying",
        verificationState: "checking",
      },
    ];

    renderLiveChatPane({
      modelRuntimeEvents: events,
      onStop,
      onCancelStateChange,
    });

    expect(screen.getByTestId("model-runtime-protocol").textContent).toContain("gemini_native");
    expect(screen.getByTestId("model-runtime-protocol").textContent).toContain("gemini-2.5-pro");
    expect(screen.getByTestId("model-runtime-tool").textContent).toContain("project.patch");
    expect(screen.getByTestId("model-runtime-progress").textContent).toContain("更新 src/game.js");
    expect(screen.getByTestId("model-runtime-verify").textContent).toContain("checking");
    expect(screen.getByTestId("model-streamed-text").textContent).toContain("正在修改游戏参数。");
    expect(screen.getByTestId("model-streamed-text").textContent).not.toContain("不应显示");

    const stopButtons = screen.getAllByRole("button", { name: /停止/ });
    expect(stopButtons.length).toBeGreaterThanOrEqual(1);
    fireEvent.click(stopButtons[0]);
    expect(onStop).toHaveBeenCalledTimes(1);
    expect(onCancelStateChange).toHaveBeenCalledWith(
      expect.objectContaining({ cancelState: "requested" })
    );
    expect(screen.getByTestId("model-runtime-cancel").textContent).toBe("正在停止...");
  });
});
