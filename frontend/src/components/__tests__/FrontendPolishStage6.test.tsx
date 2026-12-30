import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ChatPane } from "../ChatPane";
import { DynamicIsland } from "../DynamicIsland";
import { JarvisMiniMorphOrb } from "../JarvisMiniMorphOrb";
import { CodexModelReasoningPicker } from "../CodexModelReasoningPicker";
import type { ChatMessage, ModelCatalogGroup } from "../../types";

afterEach(cleanup);

function renderChat(
  messages: ChatMessage[],
  extra?: Partial<React.ComponentProps<typeof ChatPane>>
) {
  return render(
    <ChatPane
      projectId="proj_ui"
      platformLabel="MyGame"
      widthPercent={55}
      activeSession={{
        id: "sess_ui",
        project_id: "proj_ui",
        title: "Polish",
        provider: "cli_agy",
        created_at: "2026-12-30T00:00:00Z",
        updated_at: "2026-12-30T00:00:00Z",
      }}
      messages={messages}
      modelCatalog={[]}
      provider="cli_agy"
      model="gemini-4-neon-medium"
      effort="medium"
      mode="agent"
      speed="auto"
      attachedPicks={[]}
      mentionedFiles={[]}
      sending={false}
      liveStatus=""
      liveText=""
      liveTools={[]}
      onSelectModel={vi.fn()}
      onRefreshCatalog={vi.fn()}
      onManageProviders={vi.fn()}
      onManageProjects={vi.fn()}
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
      {...extra}
    />
  );
}

describe("Stage 6 frontend polish upgrades", () => {
  it("renders DynamicIsland with morphing J.A.R.V.I.S. holographic orb reflecting task states", () => {
    const baseProps = {
      open: false,
      onToggle: vi.fn(),
      onClose: vi.fn(),
      sending: false,
      workingCount: 0,
      needsYouCount: 0,
      workersTotal: 0,
      onStopAll: vi.fn(),
      studioConnected: true,
      studioLabel: "Studio 已连接",
      onRefreshStudio: vi.fn(),
      proxyStatus: null,
      onOpenProxy: vi.fn(),
      mcpStatus: null,
      onOpenMcp: vi.fn(),
      previewSnapshot: null,
      onOpenSnapshot: vi.fn(),
      onQuickCapture: vi.fn(),
      onQuickPlaytest: vi.fn(),
      usageSnap: null,
      onOpenUsage: vi.fn(),
      drawerTab: null,
      diffCount: 0,
      builds: { steps: [] },
      onToggleDrawer: vi.fn(),
      onOpenWorkers: vi.fn(),
      onOpenCommandPalette: vi.fn(),
      onOpenSettings: vi.fn(),
      leftViewMode: "unified" as const,
      onToggleWebCompanion: vi.fn(),
      themePref: "dark" as const,
      onChangeTheme: vi.fn(),
      updaterState: null,
      canHideToTray: false,
      onHideToTray: vi.fn(),
    };

    const { rerender } = render(<DynamicIsland {...baseProps} liveActivityState="idle" />);
    expect(screen.getByTestId("jarvis-island-orb").getAttribute("data-morph-state")).toBe("idle");

    rerender(<DynamicIsland {...baseProps} sending={true} liveActivityState="verifying" />);
    expect(screen.getByTestId("jarvis-island-orb").getAttribute("data-morph-state")).toBe("verifying");

    rerender(<DynamicIsland {...baseProps} sending={true} liveActivityState="building" />);
    expect(screen.getByTestId("jarvis-island-orb").getAttribute("data-morph-state")).toBe("building");

    rerender(<DynamicIsland {...baseProps} needsYouCount={1} liveActivityState="attention" />);
    expect(screen.getByTestId("jarvis-island-orb").getAttribute("data-morph-state")).toBe("attention");

    cleanup();
    const { container } = render(<JarvisMiniMorphOrb state="editing" energy={0.5} size={22} />);
    expect(container.querySelector("canvas")).toBeTruthy();
  });

  it("places folder selector inside composer footer, removes continuous mode, integrates resume into send button, puts changed/deliverable below reply, and shows PowerTools telemetry", () => {
    const onSend = vi.fn();
    const msg: ChatMessage = {
      id: "m_pt",
      session_id: "sess_ui",
      role: "assistant",
      content: "已经更新像素小骑士颜色并构建验证通过。",
      created_at: "2026-12-30T10:15:00Z",
      tool_events: [
        { tool: "project.read", ok: true, detail: "src/main.js" },
        { tool: "project.patch", ok: true, detail: "src/main.js", linesAdded: 5, linesRemoved: 1 },
      ],
      pick_ids: [],
      meta: {
        deliverable: {
          type: "sprite",
          name: "Knight",
          status: "ready",
          previewType: "image",
        },
        operationReceipt: {
          operationId: "op_c",
          turnId: "t_c",
          projectId: "proj_ui",
          sessionId: "sess_ui",
          status: "cancelled",
          mutationStatus: "verified",
          mutated: true,
        },
        metrics: {
          provider: "cli_agy",
          model: "gemini-4-neon-medium",
          totalTokens: 62049,
          uncachedInputTokens: 31440,
          cacheReadTokens: 30609,
          cacheHitPct: 49.3,
          outputTokens: 6725,
          durationSec: 77.3,
          firstUserVisibleSec: 11.7,
          costUsd: 0.042,
        } as any,
      },
    };

    const { container } = renderChat([msg], { onSend });

    // 1. Folder pill is inside .composer-shell .composer-bar (no external .gc-engine-bar above composer)
    expect(container.querySelector(".gc-engine-bar")).toBeNull();
    const composerShell = container.querySelector(".composer-shell")!;
    expect(composerShell.querySelector(".composer-folder-pill")?.textContent).toContain("MyGame");

    // 2. Continuous mode button is removed from advanced controls
    expect(screen.queryByRole("button", { name: "持续" })).toBeNull();

    // 3. Resume button is integrated right on the composer send button slot
    const resumeBtn = screen.getByTestId("composer-resume-btn");
    expect(resumeBtn.classList.contains("composer-send-btn")).toBe(true);
    expect(resumeBtn.getAttribute("aria-label")).toBe("继续上次任务");
    fireEvent.click(resumeBtn);
    expect(onSend).toHaveBeenCalledWith(expect.stringContaining("继续上次中断的任务"));

    // 4. Reply comes before deliverable and unified outcome-dock ("已更改" + receipt merged into 1 surface)
    const replyEl = screen.getByTestId("assistant-model-reply");
    const delivEl = screen.getByTestId("deliverable-card");
    const outcomeEl = screen.getByTestId("outcome-dock");
    expect(replyEl.compareDocumentPosition(delivEl) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(replyEl.compareDocumentPosition(outcomeEl) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(outcomeEl.getAttribute("data-unified")).toBe("true");
    expect(outcomeEl.textContent).toContain("1 个文件已更改");
    const filesCard = outcomeEl.querySelector(".dc-files-changed-card")!;
    const receiptRow = outcomeEl.querySelector(".gc-result")!;
    expect(filesCard.compareDocumentPosition(receiptRow) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    // 5. PowerTools-style compact inline telemetry opens on hover dwell (no <details> click-to-expand)
    expect(container.querySelector("details.gc-usage")).toBeNull();
    const summary = screen.getByTestId("pt-usage-summary");
    expect(summary.textContent).toContain("gemini-4-neon-medium");
    expect(summary.textContent).toContain("缓存 49.3%");
    expect(summary.textContent).toContain("tok/s");
    const card = screen.getByTestId("pt-stats-card");
    expect(card.textContent).toContain("缓存复用上下文");
    expect(card.textContent).toContain("未缓存输入");
  });

  it("reveals the floating PowerTools telemetry popover after brief hover dwell without clicking", () => {
    vi.useFakeTimers();
    try {
      const msg: ChatMessage = {
        id: "m_hover",
        session_id: "sess_ui",
        role: "assistant",
        content: "已完成优化。",
        created_at: "2026-12-30T11:20:00Z",
        tool_events: [],
        pick_ids: [],
        meta: {
          metrics: {
            provider: "cli_agy",
            model: "gemini-4-neon-medium",
            totalTokens: 15200,
            uncachedInputTokens: 6000,
            cacheReadTokens: 9200,
            cacheHitPct: 60.5,
            outputTokens: 1400,
            durationSec: 18.2,
          } as any,
        },
      };
      renderChat([msg]);
      const hoverWrap = screen.getByTestId("pt-usage-hover");
      const popover = screen.getByTestId("pt-usage-popover");
      expect(popover.getAttribute("data-open")).toBe("false");

      // Quick pass-through (< 260ms) does not open
      fireEvent.mouseEnter(hoverWrap);
      act(() => { vi.advanceTimersByTime(120); });
      expect(popover.getAttribute("data-open")).toBe("false");

      // Lingering >= 260ms opens floating popover cleanly
      act(() => { vi.advanceTimersByTime(180); });
      expect(popover.getAttribute("data-open")).toBe("true");

      // Leaving closes after grace delay (180ms)
      fireEvent.mouseLeave(hoverWrap);
      act(() => { vi.advanceTimersByTime(100); });
      expect(popover.getAttribute("data-open")).toBe("true");
      act(() => { vi.advanceTimersByTime(120); });
      expect(popover.getAttribute("data-open")).toBe("false");
    } finally {
      vi.useRealTimers();
    }
  });

  it("hides silent-resume user bubbles marked hiddenInChat and invokes onResumeTask without echoing prompt", () => {
    const onSend = vi.fn();
    const onResumeTask = vi.fn();
    const msgs: ChatMessage[] = [
      {
        id: "u_real",
        session_id: "sess_ui",
        role: "user",
        content: "做一个像素骑士",
        created_at: "2026-12-30T11:40:00Z",
        tool_events: [],
        pick_ids: [],
      },
      {
        id: "u_hidden",
        session_id: "sess_ui",
        role: "user",
        content: "请继续上次中断的任务，先核对当前状态，保留已经完成的改动，只处理尚未完成的部分。",
        created_at: "2026-12-30T11:41:00Z",
        tool_events: [],
        pick_ids: [],
        meta: { hiddenInChat: true },
      },
      {
        id: "a_partial",
        session_id: "sess_ui",
        role: "assistant",
        content: "已完成前半部分。",
        created_at: "2026-12-30T11:42:00Z",
        tool_events: [],
        pick_ids: [],
        meta: {
          operationReceipt: {
            operationId: "op_p",
            turnId: "t_p",
            projectId: "proj_ui",
            sessionId: "sess_ui",
            status: "partial",
            mutationStatus: "verified",
            mutated: true,
          },
        },
      },
    ];

    const { container } = renderChat(msgs, { onSend, onResumeTask });
    expect(container.textContent).toContain("做一个像素骑士");
    expect(container.textContent).not.toContain("请继续上次中断的任务");
    expect(container.querySelectorAll(".msg-block.user")).toHaveLength(1);

    fireEvent.click(screen.getByTestId("composer-resume-btn"));
    expect(onResumeTask).toHaveBeenCalledTimes(1);
    expect(onSend).not.toHaveBeenCalled();
  });

  it("drives continuous smooth gradient and responsive pointer dragging on reasoning joystick", () => {
    const onChangeEffort = vi.fn();
    const groups: ModelCatalogGroup[] = [
      {
        provider: "cli_codex",
        name: "Codex CLI",
        badge: "CLI",
        ready: true,
        supportsEffort: true,
        models: [{ id: "gpt-6.3-astra", label: "GPT-6.3 Astra", supportsEffort: true }],
      },
    ];
    const options = [
      { value: "low" as const, label: "低", sub: "快速" },
      { value: "medium" as const, label: "中", sub: "均衡" },
      { value: "high" as const, label: "高", sub: "深度" },
      { value: "xhigh" as const, label: "极高", sub: "极致" },
    ];

    render(
      <CodexModelReasoningPicker
        groups={groups}
        provider="cli_codex"
        model="gpt-6.3-astra"
        effort="low"
        effortOptions={options}
        onChangeEffort={onChangeEffort}
        onSelectModel={vi.fn()}
        onRefresh={vi.fn()}
        onManageProviders={vi.fn()}
      />
    );

    fireEvent.click(screen.getByRole("button", { name: "模型与思考程度" }));
    const dialog = screen.getByRole("dialog", { name: "模型与思考程度" });
    const gradLow = dialog.style.getPropertyValue("--gc-slider-grad");
    expect(gradLow).toContain("linear-gradient");

    const range = screen.getByRole("slider", { name: "推理强度" }) as HTMLInputElement;
    const wrap = range.parentElement as HTMLElement;
    vi.spyOn(wrap, "getBoundingClientRect").mockReturnValue({
      left: 0,
      top: 0,
      width: 232,
      height: 32,
      right: 232,
      bottom: 32,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });

    fireEvent.pointerDown(range, { pointerId: 1, button: 0, clientX: 160, pointerType: "mouse" });
    expect(wrap.classList.contains("is-dragging")).toBe(true);
    const gradDrag = dialog.style.getPropertyValue("--gc-slider-grad");
    expect(gradDrag).not.toBe(gradLow);
    fireEvent.pointerMove(range, { pointerId: 1, clientX: 220, pointerType: "mouse" });
    expect(onChangeEffort).toHaveBeenCalledWith("xhigh");
    fireEvent.pointerUp(range, { pointerId: 1, clientX: 220, pointerType: "mouse" });
    expect(wrap.classList.contains("is-dragging")).toBe(false);
  });
});
