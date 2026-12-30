import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import {
  AgentModelUpdates,
  AgentTurnActivity,
  AgentTurnHistory,
  summarizeToolDiffStats,
} from "../AgentTimeline";
import { createInitialModelTurnLiveState, reduceModelRuntimeEvent } from "../../runtimeChat";
import type { ChatMessage, LiveToolItem, ToolEventItem } from "../../types";

describe("summarizeToolDiffStats", () => {
  it("returns zeroes for missing or empty arrays", () => {
    expect(summarizeToolDiffStats()).toEqual({ added: 0, removed: 0 });
    expect(summarizeToolDiffStats([])).toEqual({ added: 0, removed: 0 });
  });

  it("sums linesAdded/linesRemoved and diffStats cleanly while ignoring invalid values", () => {
    const events: ToolEventItem[] = [
      { tool: "edit_file", ok: true, linesAdded: 12, linesRemoved: 3 },
      { tool: "project.patch", ok: true, diffStats: { added: 6, removed: 1 } },
      { tool: "read_file", ok: true, linesAdded: -5, linesRemoved: Number.NaN },
      { tool: "write_file", ok: true, linesAdded: 2.4, diffStats: { added: 99, removed: 4 } },
    ];
    expect(summarizeToolDiffStats(events)).toEqual({ added: 20, removed: 8 });
  });
});

describe("AgentTurnActivity", () => {
  afterEach(cleanup);

  it("returns null when idle with empty label", () => {
    const { container } = render(
      <AgentTurnActivity label="" state={null} actions={[]} model="gpt-5.4" />
    );
    expect(container.firstChild).toBeNull();
  });

  it("renders stopping status without button interaction", () => {
    render(
      <AgentTurnActivity label="正在停止" state={null} actions={[]} model="gpt-5.4" />
    );
    const el = screen.getByTestId("turn-activity");
    expect(el.tagName).toBe("DIV");
    expect(el.getAttribute("role")).toBe("status");
    expect(el.textContent).toBe("正在停止");
  });

  it("preserves exact button text, renders markdown commentary, and hides web internal ids", () => {
    const onClickFileLink = vi.fn();
    const state = reduceModelRuntimeEvent(createInitialModelTurnLiveState(), {
      type: "assistant_commentary",
      source: "model",
      step: 1,
      afterTools: 0,
      text: "先检查 **入口逻辑**、`moveSpeed` 和 `src/player.js`。",
    });
    const actions: LiveToolItem[] = [
      {
        id: "t1",
        tool: "web.build",
        status: "ok",
        detail: "web_build · web_9988",
        summary: "完成，undoToken=SECRET_XYZ",
        target: "src/player.js",
        linesAdded: 8,
        linesRemoved: 2,
      },
      { id: "t2", tool: "web_observe_frame", status: "running" },
    ];

    render(
      <AgentTurnActivity
        label="正在执行"
        state={state}
        actions={actions}
        model="claude-sonnet-4"
        onClickFileLink={onClickFileLink}
      />
    );

    const btn = screen.getByTestId("turn-activity");
    expect(btn.tagName).toBe("BUTTON");
    expect(btn.textContent).toBe("正在执行");
    expect(btn.getAttribute("aria-expanded")).toBe("false");

    fireEvent.click(btn);
    expect(btn.getAttribute("aria-expanded")).toBe("true");
    const panel = screen.getByTestId("activity-steps");
    expect(panel.textContent).toContain("claude-sonnet-4");
    expect(panel.textContent).toContain("构建游戏");
    expect(panel.textContent).toContain("查看游戏画面");
    expect(panel.textContent).not.toMatch(/web[._]|user_preview|SECRET_XYZ/);
    expect(panel.querySelector("strong")?.textContent).toBe("入口逻辑");
    expect(panel.querySelector("code")?.textContent).toBe("moveSpeed");
    expect(panel.textContent).toContain("player.js");
    expect(panel.textContent).not.toContain("**");
    expect(panel.textContent).toContain("+8");
    expect(panel.textContent).toContain("-2");

    const fileChips = screen.getAllByRole("button", { name: "player.js" });
    fireEvent.click(fileChips[fileChips.length - 1]);
    expect(onClickFileLink).toHaveBeenCalledWith("src/player.js");
  });

  it("shows empty hint when opened with no public steps", () => {
    render(
      <AgentTurnActivity label="正在思考" state={createInitialModelTurnLiveState()} actions={[]} model="" />
    );
    expect(screen.getByTestId("turn-activity").textContent).toBe("正在思考");
    fireEvent.click(screen.getByTestId("turn-activity"));
    expect(screen.getByTestId("activity-steps").textContent).toContain("尚无公开步骤");
  });
});

describe("AgentModelUpdates", () => {
  afterEach(cleanup);

  it("renders commentary as markdown and groups completed actions semantically", () => {
    const onClickFileLink = vi.fn();
    const actions: LiveToolItem[] = [
      { id: "a", tool: "project.read", status: "ok", target: "src/a.js", duration_sec: 0.4 },
      { id: "b", tool: "project.read", status: "ok", target: "src/b.js", duration_sec: 0.6 },
    ];
    const { container } = render(
      <AgentModelUpdates
        live={false}
        notes={[
          { step: 1, text: "已确认 **关键参数** `jumpForce`，位于 `src/game.js`。" },
          { step: 2, afterTools: 2, text: "准备继续修改。" },
        ]}
        actions={actions}
        onClickFileLink={onClickFileLink}
      />
    );

    const root = screen.getByTestId("model-updates");
    expect(root.getAttribute("aria-live")).toBe("off");
    expect(root.getAttribute("aria-relevant")).toBe("additions");
    expect(root.querySelector("strong")?.textContent).toBe("关键参数");
    expect(root.querySelector("code")?.textContent).toBe("jumpForce");
    expect(root.textContent).toContain("game.js");
    expect(root.textContent).not.toContain("**");

    const groupSummary = container.querySelector(".gc-inline-actions summary");
    expect(groupSummary?.textContent).toContain("读取了 2 个文件");
    expect(groupSummary?.textContent).toContain("1.0s");

    fireEvent.click(groupSummary!);
    fireEvent.click(screen.getByRole("button", { name: "a.js" }));
    expect(onClickFileLink).toHaveBeenCalledWith("src/a.js");
  });

  it("suppresses running tool groups while live because AgentTurnActivity owns them", () => {
    const { container } = render(
      <AgentModelUpdates
        live={true}
        notes={[{ step: 1, text: "先读取文件。" }]}
        actions={[{ id: "r1", tool: "project.read", status: "running" }]}
      />
    );
    expect(screen.getByTestId("model-updates").getAttribute("aria-live")).toBe("polite");
    expect(container.querySelectorAll(".gc-inline-actions")).toHaveLength(0);
    expect(screen.getByText("先读取文件。")).toBeTruthy();
  });
});

describe("AgentTurnHistory", () => {
  afterEach(cleanup);

  function msg(partial: Partial<ChatMessage>): ChatMessage {
    return {
      id: "m1",
      role: "assistant",
      session_id: "s1",
      content: "已完成修改。",
      created_at: "",
      tool_events: [],
      pick_ids: [],
      ...partial,
    };
  }

  it("returns null when message has neither commentary nor tool events", () => {
    const { container } = render(<AgentTurnHistory message={msg({})} />);
    expect(container.firstChild).toBeNull();
  });

  it("renders AgentModelUpdates directly when commentary exists without content or tools", () => {
    render(
      <AgentTurnHistory
        message={msg({
          content: "   ",
          meta: { modelCommentary: [{ step: 1, text: "正在**核对**状态。" }] },
        })}
      />
    );
    const updates = screen.getByTestId("model-updates");
    expect(updates.querySelector("strong")?.textContent).toBe("核对");
  });

  it("keeps single-tool history caption consistent with live view", () => {
    render(
      <AgentTurnHistory
        message={msg({ tool_events: [{ tool: "project.read", ok: true, detail: "读取项目文件" }] })}
      />
    );
    expect(screen.getByText("已读取项目文件")).toBeTruthy();
  });

  it("renders 1-line summary with breakdown, diff totals, duration, sync prefix, and auto-collapses >8 steps", () => {
    const onClickFileLink = vi.fn();
    const events: ToolEventItem[] = [
      { tool: "read_file", ok: true, target: "src/1.js", duration_sec: 0.2 },
      { tool: "read_file", ok: true, target: "src/2.js", duration_sec: 0.2 },
      { tool: "edit_file", ok: true, target: "src/3.js", linesAdded: 10, linesRemoved: 2, summary: "已更新逻辑" },
      { tool: "edit_file", ok: true, target: "src/4.js", diffStats: { added: 8, removed: 2 } },
      { tool: "read_file", ok: true, target: "src/5.js" },
      { tool: "read_file", ok: true, target: "src/6.js" },
      { tool: "read_file", ok: true, target: "src/7.js" },
      { tool: "read_file", ok: true, target: "src/8.js" },
      { tool: "read_file", ok: true, target: "src/9.js" },
      { tool: "read_file", ok: true, target: "src/10.js" },
    ];
    const { container } = render(
      <AgentTurnHistory
        sync={true}
        onClickFileLink={onClickFileLink}
        message={msg({
          tool_events: events,
          meta: { metrics: { durationSec: 12.4 } },
        })}
      />
    );

    const summary = container.querySelector(".gc-turn-history > summary")!;
    expect(summary.querySelector(".ag-tl-verb")).toBeNull();
    expect(summary.textContent).toContain("Gemini 网页同步 · 已完成 10 步");
    expect(summary.textContent).toContain("读取 8 · 修改 2");
    expect(summary.textContent).toContain("+18");
    expect(summary.textContent).toContain("-4");
    expect(summary.textContent).toContain("12s");

    fireEvent.click(summary);
    // Step rail should never render single-character verb chips or status dots
    expect(container.querySelectorAll(".ag-tl-verb")).toHaveLength(0);
    expect(container.querySelectorAll(".ag-tl-dot")).toHaveLength(0);
    // Older 2 steps collapsed by default
    expect(screen.queryByRole("button", { name: "1.js" })).toBeNull();
    expect(screen.getByRole("button", { name: "10.js" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "展开更早的 2 步（共 10 步）" }));
    expect(screen.getByRole("button", { name: "1.js" })).toBeTruthy();

    // Clicking file target triggers onClickFileLink without opening output summary
    fireEvent.click(screen.getByRole("button", { name: "3.js" }));
    expect(onClickFileLink).toHaveBeenCalledWith("src/3.js");
    expect(container.querySelector(".ag-tl-raw-box")).toBeNull();

    // Clicking the step row opens the output summary drawer
    fireEvent.click(screen.getByRole("button", { name: "3.js" }).closest(".ag-tl-step-row")!);
    expect(container.querySelector(".ag-tl-raw-pre")?.textContent).toContain("已更新逻辑");
  });

  it("highlights failures clearly in history summary", () => {
    const { container } = render(
      <AgentTurnHistory
        message={msg({
          tool_events: [
            { tool: "read_file", ok: true },
            { tool: "edit_file", ok: false, summary: "权限不足" },
          ],
        })}
      />
    );
    expect(container.querySelector(".gc-turn-history > summary")?.textContent).toContain("2 步，1 步未通过");
  });

  it("maps Stage 2-5 tools cleanly, supports Godot/audio file links, exec stream copy, reconnecting dot, and duration tooltip", () => {
    const onClickFileLink = vi.fn();
    const liveState = {
      ...createInitialModelTurnLiveState(),
      connectionState: "reconnecting" as const,
    };
    const actions: LiveToolItem[] = [
      { id: "s1", tool: "sprite.render_spec", status: "ok", target: "assets/knight.png" },
      { id: "s2", tool: "sfx.generate", status: "ok", target: "assets/jump.wav" },
      { id: "s3", tool: "godot.patch_scene", status: "ok", target: "scenes/main.tscn" },
      { id: "s4", tool: "exec.run", status: "running", streamOutput: "line 1\nline 2\n" },
    ];
    const { container } = render(
      <AgentTurnActivity
        label="正在思考"
        state={liveState}
        actions={actions}
        model="gemini-3.8-flash"
        onClickFileLink={onClickFileLink}
      />
    );
    expect(container.querySelector(".ag-tl-pulse-dot.is-reconnecting")).toBeTruthy();
    const btn = screen.getByTestId("turn-activity");
    expect(btn.textContent).toContain("重连中");
    fireEvent.click(btn);
    const panel = screen.getByTestId("activity-steps");
    expect(panel.querySelectorAll(".ag-tl-verb")).toHaveLength(0);
    expect(panel.querySelectorAll(".ag-tl-dot")).toHaveLength(0);
    expect(panel.textContent).toContain("生成 2D 像素精灵");
    expect(panel.textContent).toContain("合成程序化音效");
    expect(panel.textContent).toContain("修改 Godot 场景");
    expect(panel.textContent).toContain("沙箱执行命令");
    expect(screen.getByTestId("exec-output-preview").textContent).toContain("line 2");
    expect(screen.getByTestId("exec-output-copy")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "main.tscn" }));
    expect(onClickFileLink).toHaveBeenCalledWith("scenes/main.tscn");
    fireEvent.click(screen.getByRole("button", { name: "jump.wav" }));
    expect(onClickFileLink).toHaveBeenCalledWith("assets/jump.wav");

    cleanup();
    const hist = render(
      <AgentTurnHistory
        message={msg({
          tool_events: [{ tool: "progress.plan", ok: true }, { tool: "operation.undo", ok: true }],
          meta: {
            metrics: {
              durationSec: 42.3,
              firstUserVisibleSec: 3.2,
              cacheHitPct: 68,
              modelRequests: 4,
            } as any,
          },
        })}
      />
    );
    const dur = hist.container.querySelector(".ag-tl-summary-dur");
    expect(dur?.getAttribute("title")).toContain("首字 3.2s");
    expect(dur?.getAttribute("title")).toContain("缓存命中 68%");
    expect(dur?.getAttribute("title")).toContain("模型往返 4 次");
  });
});
