import React from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { IntentResolutionBanner, canUndoIntentResolution } from "../IntentResolutionBanner";
import type { IntentResolution, OperationReceipt } from "../../types";

const committedMutatedReceipt: OperationReceipt = {
  operationId: "op_1",
  turnId: "turn_1",
  projectId: "proj_a",
  sessionId: "sess_1",
  status: "committed",
  mutated: true,
  checkpointId: "cp-TURN-1",
  undoToken: "undo:op_1:turn_1:cp-TURN-1",
  undoKind: "checkpoint",
};

describe("IntentResolutionBanner", () => {
  it("renders creative assumption banner with one-click undo ONLY when receipt is committed & mutated", () => {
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
      operationReceipt: committedMutatedReceipt,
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
    expect(onUndo).toHaveBeenCalledWith(committedMutatedReceipt);

    fireEvent.click(screen.getByLabelText("关闭意图提示"));
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });

  it("NEVER shows undo for awaiting_confirmation, cancelled, failed, missing receipt, or mutated=false", () => {
    const base: IntentResolution = {
      ok: true,
      strategy: "execute_preview_with_assumption",
      riskLevel: "low",
      uncertainty: "creative_open",
      errorClass: "creative_preview",
      reversible: true,
      undoMechanism: "snapshot_undo",
      spokenPlan: "测试横幅。",
    };

    const cases: Array<IntentResolution> = [
      { ...base, operationReceipt: undefined },
      {
        ...base,
        strategy: "confirm_high_risk",
        riskLevel: "high",
        operationReceipt: {
          ...committedMutatedReceipt,
          status: "awaiting_confirmation",
          mutated: false,
          checkpointId: null,
          undoToken: null,
        },
      },
      {
        ...base,
        operationReceipt: {
          ...committedMutatedReceipt,
          status: "cancelled",
          mutated: false,
          checkpointId: null,
          undoToken: null,
        },
      },
      {
        ...base,
        operationReceipt: {
          ...committedMutatedReceipt,
          status: "failed",
          mutated: false,
          checkpointId: null,
          undoToken: null,
        },
      },
      {
        ...base,
        operationReceipt: {
          ...committedMutatedReceipt,
          status: "committed",
          mutated: false,
          checkpointId: null,
          undoToken: null,
        },
      },
      {
        ...base,
        operationReceipt: {
          ...committedMutatedReceipt,
          status: "committed",
          mutated: true,
          checkpointId: null,
          undoToken: null,
        },
      },
    ];

    const onUndo = vi.fn();
    for (const c of cases) {
      expect(canUndoIntentResolution(c)).toBe(false);
      const { unmount } = render(<IntentResolutionBanner resolution={c} variant="chat" onUndo={onUndo} />);
      expect(screen.queryByTestId("intent-btn-undo")).toBeNull();
      unmount();
    }
  });

  it("renders high-risk confirm and cancel buttons without undo", () => {
    const onConfirmPending = vi.fn();
    const onUndo = vi.fn();
    const resolution: IntentResolution = {
      ok: true,
      strategy: "confirm_high_risk",
      riskLevel: "high",
      uncertainty: "clear",
      errorClass: "deterministic_engineering",
      reversible: true,
      undoMechanism: "snapshot_undo",
      pendingOperationId: "pend_hr_1",
      spokenPlan: "这是大范围清空或删除操作，确认后我会先保存快照再执行。",
      operationReceipt: {
        operationId: "op_hr",
        turnId: "turn_hr",
        projectId: "proj_a",
        sessionId: "sess_1",
        status: "awaiting_confirmation",
        mutated: false,
        pendingOperationId: "pend_hr_1",
      },
    };

    render(
      <IntentResolutionBanner
        resolution={resolution}
        variant="chat"
        onUndo={onUndo}
        onConfirmPending={onConfirmPending}
      />,
    );

    expect(screen.queryByTestId("intent-btn-undo")).toBeNull();
    fireEvent.click(screen.getByTestId("intent-btn-confirm-high-risk"));
    expect(onConfirmPending).toHaveBeenCalledWith("pend_hr_1", "confirm", []);
    fireEvent.click(screen.getByTestId("intent-btn-cancel"));
    expect(onConfirmPending).toHaveBeenCalledWith("pend_hr_1", "cancel", []);
  });

  it("renders constraint conflict actions wired to onConfirmPending with pendingOperationId", () => {
    const onConfirmPending = vi.fn();
    const resolution: IntentResolution = {
      ok: true,
      strategy: "confirm_constraint_conflict",
      riskLevel: "high",
      uncertainty: "clear",
      errorClass: "deterministic_engineering",
      reversible: true,
      undoMechanism: "snapshot_undo",
      pendingOperationId: "pend_cc_1",
      constraintConflicts: [
        { target: "主城堡", source: "mustPreserve", reason: "命中 M4 必保对象" },
      ],
      spokenPlan: "这个操作会改动受保护的对象（主城堡），按保护规则不会直接执行。",
      operationReceipt: {
        operationId: "op_cc",
        turnId: "turn_cc",
        projectId: "proj_a",
        sessionId: "sess_1",
        status: "awaiting_confirmation",
        mutated: false,
        pendingOperationId: "pend_cc_1",
      },
    };

    render(
      <IntentResolutionBanner
        resolution={resolution}
        variant="chat"
        onConfirmPending={onConfirmPending}
      />,
    );

    expect(screen.getByText(/保护冲突/)).toBeTruthy();
    expect(screen.getByText(/受保护对象：主城堡/)).toBeTruthy();
    expect(screen.queryByTestId("intent-btn-undo")).toBeNull();

    fireEvent.click(screen.getByTestId("intent-btn-override"));
    expect(onConfirmPending).toHaveBeenCalledWith("pend_cc_1", "confirm", ["主城堡"]);

    fireEvent.click(screen.getByTestId("intent-btn-keep"));
    expect(onConfirmPending).toHaveBeenCalledWith("pend_cc_1", "preserve", ["主城堡"]);

    fireEvent.click(screen.getByTestId("intent-btn-cancel"));
    expect(onConfirmPending).toHaveBeenCalledWith("pend_cc_1", "cancel", ["主城堡"]);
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
          operationReceipt: {
            ...committedMutatedReceipt,
            checkpointId: null,
            undoKind: "workbench_undo",
            undoToken: "undo:wb:1",
          },
        }}
      />,
    );
    expect(screen.getByTestId("intent-banner-island")).toBeTruthy();
    expect(screen.getByText(/本地预览/)).toBeTruthy();
  });
});
