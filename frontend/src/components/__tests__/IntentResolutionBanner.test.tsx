import React from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { IntentResolutionBanner } from "../IntentResolutionBanner";
import type { IntentResolution } from "../../types";

describe("IntentResolutionBanner", () => {
  it("renders creative assumption banner with one-click undo and triggers onUndo", () => {
    const onUndo = vi.fn();
    const onDismiss = vi.fn();
    const resolution: IntentResolution = {
      ok: true,
      strategy: "execute_preview_with_assumption",
      riskLevel: "low",
      uncertainty: "creative_open",
      errorClass: "creative_preview",
      reversible: true,
      undoMechanism: "snapshot_undo",
      extractedConstraints: [{ target: "房子", kind: "preserve", raw: "不要动房子" }],
      constraintConflicts: [],
      spokenPlan: "先按幽蓝月光魔法森林做一版可撤销预览，不满意随时撤回或微调。",
    };

    render(
      <IntentResolutionBanner
        resolution={resolution}
        variant="chat"
        onUndo={onUndo}
        onDismiss={onDismiss}
      />,
    );

    expect(screen.getByTestId("intent-banner-chat")).toBeTruthy();
    expect(screen.getByText(/首版假设 · 可撤销/)).toBeTruthy();
    expect(screen.getByText(/已锁定保留：房子/)).toBeTruthy();
    expect(screen.getByText(/幽蓝月光魔法森林/)).toBeTruthy();

    fireEvent.click(screen.getByTestId("intent-btn-undo"));
    expect(onUndo).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByLabelText("关闭意图提示"));
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });

  it("renders constraint conflict actions and passes conflict targets on click", () => {
    const onOverride = vi.fn();
    const onKeep = vi.fn();
    const resolution: IntentResolution = {
      ok: true,
      strategy: "confirm_constraint_conflict",
      riskLevel: "high",
      uncertainty: "clear",
      errorClass: "deterministic_engineering",
      reversible: true,
      undoMechanism: "snapshot_undo",
      constraintConflicts: [
        { target: "主城堡", source: "mustPreserve", reason: "命中 M4 必保对象" },
      ],
      spokenPlan: "这个操作会改动受保护的对象（主城堡），按保护规则不会直接执行。",
    };

    render(
      <IntentResolutionBanner
        resolution={resolution}
        variant="chat"
        onOverrideProtection={onOverride}
        onKeepProtected={onKeep}
      />,
    );

    expect(screen.getByText(/保护冲突/)).toBeTruthy();
    expect(screen.getByText(/受保护对象：主城堡/)).toBeTruthy();
    expect(screen.queryByTestId("intent-btn-undo")).toBeNull();

    fireEvent.click(screen.getByTestId("intent-btn-override"));
    expect(onOverride).toHaveBeenCalledWith(["主城堡"]);

    fireEvent.click(screen.getByTestId("intent-btn-keep"));
    expect(onKeep).toHaveBeenCalledWith(["主城堡"]);
  });

  it("renders island variant compactly and returns null when resolution is empty", () => {
    const { container, rerender } = render(<IntentResolutionBanner resolution={null} variant="island" />);
    expect(container.firstChild).toBeNull();

    rerender(
      <IntentResolutionBanner
        variant="island"
        resolution={{
          ok: true,
          strategy: "execute_local_preview",
          riskLevel: "low",
          uncertainty: "clear",
          errorClass: "deterministic_engineering",
          reversible: true,
          undoMechanism: "local_undo",
          spokenPlan: "已执行本地视图预览。",
        }}
      />,
    );
    expect(screen.getByTestId("intent-banner-island")).toBeTruthy();
    expect(screen.getByText(/本地预览 · 可撤销/)).toBeTruthy();
  });
});
