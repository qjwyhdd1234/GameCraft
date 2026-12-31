import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { EngineChoiceDialog } from "../EngineChoiceDialog";
import { AgentTurnActivity } from "../AgentTimeline";
import { api, getSessionActiveRun, type ActiveRunSnapshot } from "../../api";
import {
  CHAT_RECONNECT_DELAYS_MS,
  CHAT_RECONNECT_GRACE_MS,
  EXEC_OUTPUT_MAX_CHARS,
  acceptStreamSeq,
  appendBoundedExecOutput,
  createReconnectGraceState,
  nextReconnectDelayMs,
  resolvePlatformViewportMeta,
  stepReconnectGrace,
} from "../../App";
import { createInitialModelTurnLiveState } from "../../runtimeChat";

describe("Godot 4 first-class engine entry", () => {
  afterEach(() => {
    cleanup();
  });

  it("renders Godot 4 alongside existing engines and confirms godot selection", () => {
    const onConfirm = vi.fn();
    const onClose = vi.fn();
    render(
      <EngineChoiceDialog
        project={{ name: "老工程", kind: "roblox" }}
        carryPrompt={false}
        busy={false}
        error=""
        onClose={onClose}
        onConfirm={onConfirm}
      />
    );

    expect(screen.getByText("Roblox Studio")).toBeTruthy();
    expect(screen.getByText("Web 网页游戏")).toBeTruthy();
    expect(screen.getByText("Godot 4")).toBeTruthy();

    // Web publish targets (WeChat / Douyin MiniGame) live cleanly inside the Web second-tier drawer
    fireEvent.click(screen.getByText("Web 网页游戏"));
    expect(screen.getByText("浏览器 H5")).toBeTruthy();
    expect(screen.getByText("微信小游戏")).toBeTruthy();
    expect(screen.getByText("抖音小游戏")).toBeTruthy();

    fireEvent.click(screen.getByText("Godot 4"));
    fireEvent.change(screen.getByLabelText("工程名称"), {
      target: { value: "  星海冒险  " },
    });
    expect(onConfirm).not.toHaveBeenCalled();

    fireEvent.click(screen.getByText("创建并开始对话"));
    expect(onConfirm).toHaveBeenCalledWith({
      kind: "godot",
      reuse: false,
      name: "星海冒险",
    });
  });

  it("resolves Godot 4 platform metadata without falling back to Roblox Studio", () => {
    const meta = resolvePlatformViewportMeta("godot");
    expect(meta.kind).toBe("godot");
    expect(meta.label).toBe("Godot 4");
    expect(meta.isRoblox).toBe(false);
    expect(meta.isWebLike).toBe(false);
    expect(meta.isMiniGame).toBe(false);
    expect(meta.supportsLocalWorkbench).toBe(true);
    expect(meta.supportsLiveStudio).toBe(false);
    expect(meta.spatialTabLabel).toBe("Godot");
    expect(meta.defaultCreatorTab).toBe("workbench");
  });
});

describe("getSessionActiveRun API client", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("requests /api/chat/sessions/<id>/active-run?after_seq=<n> and parses snapshot", async () => {
    const snapshot: ActiveRunSnapshot = {
      ok: true,
      sessionId: "sess/1 2",
      running: true,
      requestId: "req_abc",
      projectId: "proj_1",
      lastSeq: 12,
      terminal: false,
      events: [{ type: "token", delta: "hi", streamSeq: 12 }],
    };
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => snapshot,
    } as Response);

    const res = await getSessionActiveRun("sess/1 2", 7.9);
    expect(res).toEqual(snapshot);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(fetchSpy.mock.calls[0][0]).toBe(
      "/api/chat/sessions/sess%2F1%202/active-run?after_seq=7"
    );

    const clamped = await api.getSessionActiveRun("sess_clean", -5);
    expect(clamped.running).toBe(true);
    expect(fetchSpy.mock.calls[1][0]).toBe(
      "/api/chat/sessions/sess_clean/active-run?after_seq=0"
    );
  });
});

describe("Resilient WS streamSeq dedup, reconnect grace window & exec_output buffer", () => {
  afterEach(() => {
    cleanup();
  });

  it("accepts strictly increasing streamSeq values, drops duplicates/stale replays, and allows unsequenced events", () => {
    expect(acceptStreamSeq(0, 1)).toEqual({ accept: true, nextSeq: 1 });
    expect(acceptStreamSeq(1, 1)).toEqual({ accept: false, nextSeq: 1 });
    expect(acceptStreamSeq(5, 3)).toEqual({ accept: false, nextSeq: 5 });
    expect(acceptStreamSeq(5, 6)).toEqual({ accept: true, nextSeq: 6 });
    expect(acceptStreamSeq(5, undefined)).toEqual({ accept: true, nextSeq: 5 });
    expect(acceptStreamSeq(5, 0)).toEqual({ accept: true, nextSeq: 5 });
    expect(acceptStreamSeq(5, -2)).toEqual({ accept: true, nextSeq: 5 });
  });

  it("stays in retry mode across transient disconnects with bounded backoff and exhausts at 12s", () => {
    expect(CHAT_RECONNECT_GRACE_MS).toBe(12000);
    expect(CHAT_RECONNECT_DELAYS_MS).toEqual([400, 800, 1500, 2000, 2500]);

    let state = createReconnectGraceState(10);
    let now = 1000;
    const delays: number[] = [];

    for (let i = 0; i < 6; i++) {
      const step = stepReconnectGrace(state, now, CHAT_RECONNECT_GRACE_MS);
      expect(step.action).toBe("retry");
      if (step.action !== "retry") break;
      delays.push(step.delayMs);
      state = step.state;
      expect(state.active).toBe(true);
      expect(state.lastSeq).toBe(10);
      now += step.delayMs;
    }

    expect(delays).toEqual([400, 800, 1500, 2000, 2500, 2500]);
    expect(nextReconnectDelayMs(10, 11500, 12000)).toBe(500);
    expect(nextReconnectDelayMs(10, 12000, 12000)).toBeNull();

    const exhausted = stepReconnectGrace(state, 1000 + CHAT_RECONNECT_GRACE_MS, CHAT_RECONNECT_GRACE_MS);
    expect(exhausted.action).toBe("exhausted");
    expect(exhausted.state.active).toBe(false);
  });

  it("caps exec_output preview buffer to the trailing EXEC_OUTPUT_MAX_CHARS characters", () => {
    const first = appendBoundedExecOutput("", "a".repeat(1500));
    expect(first.length).toBe(1500);
    const second = appendBoundedExecOutput(first, "b".repeat(800));
    expect(second.length).toBe(EXEC_OUTPUT_MAX_CHARS);
    expect(second.startsWith("a".repeat(1200))).toBe(true);
    expect(second.endsWith("b".repeat(800))).toBe(true);
  });

  it("shows reconnecting indicator and bounded exec_output preview in AgentTurnActivity", () => {
    render(
      <AgentTurnActivity
        label="正在执行"
        state={{
          ...createInitialModelTurnLiveState(),
          connectionState: "reconnecting",
        }}
        actions={[
          {
            id: "cmd_1",
            tool: "gamecraft_run_command",
            detail: "godot4 --headless --quit",
            status: "running",
            streamOutput: "Godot Engine v4.3.stable\nOK\n",
          },
        ]}
        model="gpt-5.4"
      />
    );

    const btn = screen.getByTestId("turn-activity");
    expect(btn.textContent).toContain("重连中…");
    fireEvent.click(btn);
    expect(screen.getByTestId("exec-output-preview").textContent).toContain(
      "Godot Engine v4.3.stable"
    );
  });
});
