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

  it("shows undo for mutated awaiting_confirmation/waiting_user runtime receipts and hides it when unmutated", () => {
    const onUndo = vi.fn();
    const mutatedWaiting: IntentResolution = {
      ok: true,
      strategy: "runtime",
      riskLevel: "low",
      uncertainty: "clear",
      errorClass: "deterministic_engineering",
      reversible: true,
      undoMechanism: "runtime",
      spokenPlan: "",
      operationReceipt: {
        operationId: "op_rt_w",
        turnId: "run_w",
        projectId: "proj_a",
        sessionId: "sess_1",
        status: "awaiting_confirmation",
        mutated: true,
        undoKind: "runtime",
        undoToken: "run_w",
        hostSummary: "已回读核对 a.txt。",
        mutationStatus: "partial",
      },
    };

    expect(canUndoIntentResolution(mutatedWaiting)).toBe(true);
    const { rerender } = render(
      <IntentResolutionBanner resolution={mutatedWaiting} variant="chat" onUndo={onUndo} />,
    );
    expect(screen.getByText(/部分已核验/)).toBeTruthy();
    fireEvent.click(screen.getByTestId("intent-btn-undo"));
    expect(onUndo).toHaveBeenCalledTimes(1);

    rerender(
      <IntentResolutionBanner
        resolution={{
          ...mutatedWaiting,
          operationReceipt: {
            ...mutatedWaiting.operationReceipt!,
            mutated: false,
          },
        }}
        variant="chat"
        onUndo={onUndo}
      />,
    );
    expect(screen.queryByTestId("intent-btn-undo")).toBeNull();
  });

  it("renders approval buttons for awaiting_approval bound to a pendingOperationId", () => {
    const onConfirmPending = vi.fn();
    const resolution: IntentResolution = {
      ok: true,
      strategy: "awaiting_approval",
      riskLevel: "high",
      uncertainty: "clear",
      errorClass: "deterministic_engineering",
      reversible: true,
      undoMechanism: "runtime",
      spokenPlan: "",
      operationReceipt: {
        operationId: "op_ap",
        turnId: "run_ap",
        projectId: "proj_a",
        sessionId: "sess_1",
        status: "awaiting_approval",
        mutated: false,
        pendingApproval: { id: "ap_42", state: "pending" },
        hostSummary: "待批准删除 old.txt",
      },
    };

    render(
      <IntentResolutionBanner
        resolution={resolution}
        variant="chat"
        onConfirmPending={onConfirmPending}
      />,
    );

    expect(screen.queryByTestId("intent-btn-undo")).toBeNull();
    expect(screen.getByText(/待审批/)).toBeTruthy();
    fireEvent.click(screen.getByTestId("intent-btn-approve"));
    expect(onConfirmPending).toHaveBeenCalledWith("ap_42", "confirm", []);
    fireEvent.click(screen.getByTestId("intent-btn-cancel"));
    expect(onConfirmPending).toHaveBeenCalledWith("ap_42", "cancel", []);
  });

  it("shows a compact change label for unlisted goals and 已撤回 without undo for undone receipts", () => {
    const unlisted: IntentResolution = {
      ok: true,
      strategy: "runtime",
      riskLevel: "low",
      uncertainty: "clear",
      errorClass: "deterministic_engineering",
      reversible: true,
      undoMechanism: "runtime",
      spokenPlan: "",
      operationReceipt: {
        operationId: "op_ul_b",
        turnId: "run_ul_b",
        projectId: "proj_a",
        sessionId: "sess_1",
        status: "completed",
        mutated: true,
        undoKind: "runtime",
        undoToken: "run_ul_b",
        goalCoverage: "unlisted",
        allGoalsVerified: false,
        verifiedCount: 1,
        verifiedTargets: ["a.txt"],
      },
    };
    const { rerender } = render(
      <IntentResolutionBanner resolution={unlisted} variant="chat" onUndo={vi.fn()} />,
    );
    expect(screen.getByText("已完成修改")).toBeTruthy();
    expect(screen.queryByText("任务完成")).toBeNull();
    expect(screen.getByText(/已核验 1 项修改：a.txt/)).toBeTruthy();

    rerender(
      <IntentResolutionBanner
        resolution={{
          ...unlisted,
          operationReceipt: {
            ...unlisted.operationReceipt!,
            status: "undone",
            mutated: false,
            mutationStatus: "undone",
            goalCoverage: "undone",
            allGoalsVerified: false,
            undoable: false,
            undoKind: "none",
            undoToken: null,
          },
        }}
        variant="chat"
        onUndo={vi.fn()}
      />,
    );
    expect(screen.getByText("已撤回")).toBeTruthy();
    expect(screen.queryByTestId("intent-btn-undo")).toBeNull();
  });
});
