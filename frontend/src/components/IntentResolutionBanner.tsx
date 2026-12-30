import React from "react";
import { AlertTriangle, Check, RotateCcw, ShieldAlert, Sparkles, Target, X } from "lucide-react";
import {
  canUndoReceipt,
  executionStatusLabel,
  goalCoverageDisplayLabel,
  mutationStatusLabel,
  statusLabel,
} from "../runtimeChat";
import type { IntentResolution, OperationReceipt } from "../types";

export function canUndoIntentResolution(resolution: Partial<IntentResolution> | null | undefined): boolean {
  return canUndoReceipt(resolution?.operationReceipt);
}

export interface IntentResolutionBannerProps {
  resolution: Partial<IntentResolution> | null | undefined;
  variant?: "chat" | "island";
  onUndo?: (receipt: OperationReceipt) => void;
  onConfirmPending?: (
    pendingOperationId: string,
    decision: "confirm" | "preserve" | "cancel",
    targets: string[]
  ) => void;
  onOverrideProtection?: (targets: string[]) => void;
  onKeepProtected?: (targets: string[]) => void;
  onDismiss?: () => void;
}

export const IntentResolutionBanner: React.FC<IntentResolutionBannerProps> = ({
  resolution,
  variant = "chat",
  onUndo,
  onConfirmPending,
  onOverrideProtection,
  onKeepProtected,
  onDismiss,
}) => {
  if (!resolution?.strategy && !resolution?.operationReceipt) return null;

  const strategy = resolution.strategy || "runtime";
  const receipt = resolution.operationReceipt ?? null;
  const receiptStatus = String(receipt?.status || "");
  const pendingOpId = String(
    resolution.pendingOperationId ||
      receipt?.pendingOperationId ||
      (typeof receipt?.pendingApproval?.id === "string" ? receipt.pendingApproval.id : "") ||
      ""
  ).trim();
  const conflicts = resolution.constraintConflicts || [];
  const conflictTargets = conflicts.map((c) => c.target).filter(Boolean);
  const extracted = resolution.extractedConstraints || [];
  const isConflict = strategy === "confirm_constraint_conflict" && !resolution.confirmedByUser;
  const isHighRisk = strategy === "confirm_high_risk" && !resolution.confirmedByUser;
  const approvalState =
    receipt?.pendingApproval && typeof receipt.pendingApproval.state === "string"
      ? receipt.pendingApproval.state
      : "pending";
  const isPendingApproval =
    Boolean(pendingOpId) &&
    approvalState === "pending" &&
    (strategy === "awaiting_approval" || receiptStatus === "awaiting_approval" || Boolean(receipt?.pendingApproval));
  const isClarify = strategy === "clarify_target";
  const isCreative = strategy === "execute_preview_with_assumption";
  const isLocalPreview = strategy === "execute_local_preview";
  const isWaitingState =
    receiptStatus === "waiting_user" ||
    receiptStatus === "awaiting_confirmation" ||
    receiptStatus === "awaiting_approval" ||
    receiptStatus === "needs_clarification";
  const isGatedPending =
    (isConflict || isHighRisk || isPendingApproval) &&
    (!receiptStatus || receiptStatus === "awaiting_confirmation" || receiptStatus === "awaiting_approval");
  const recovery = receipt?.conflictDiagnostics;
  // The banner is a turn-level action. Only the receipt card can select an unaffected sibling.
  const showUndo = !recovery && Boolean(onUndo) && canUndoIntentResolution(resolution);

  const runtime = strategy === "runtime" || receipt?.undoKind === "runtime";
  const statusOpts = {
    goalCoverage: receipt?.goalCoverage,
    mutationStatus: receipt?.mutationStatus,
    mutated: receipt?.mutated,
    allGoalsVerified: receipt?.allGoalsVerified,
  };
  const isUndone =
    receiptStatus === "undone" ||
    receipt?.mutationStatus === "undone" ||
    receipt?.goalCoverage === "undone";
  const inProgress = ["queued", "running", "executing", "already_running"].includes(receiptStatus);
  const uncertain = Boolean(recovery) || receiptStatus === "unknown" || receipt?.mutationStatus === "unknown" ||
    receiptStatus === "partial" || receiptStatus === "interrupted" ||
    (["committed", "completed"].includes(receiptStatus) && (receipt?.goalCoverage === "incomplete" || receipt?.mutationStatus === "partial"));
  const mutLabel = mutationStatusLabel(receipt?.mutationStatus);
  const covLabel = goalCoverageDisplayLabel(receipt?.goalCoverage);
  const verifiedTargets = Array.isArray(receipt?.verifiedTargets) ? receipt!.verifiedTargets.filter(Boolean) : [];
  const verifiedSummary =
    typeof receipt?.verifiedCount === "number" && receipt.verifiedCount > 0 && !isUndone
      ? `已核验 ${receipt.verifiedCount} 项修改${verifiedTargets.length ? `：${verifiedTargets.join("、")}` : ""}`
      : "";
  const hostLine = (
    receipt?.hostSummary ||
    receipt?.hostReceipt?.summary ||
    verifiedSummary ||
    receipt?.summary ||
    receipt?.reason ||
    ""
  ).trim();
  const tone = isUndone
    ? {
        bg: "var(--ag-soft-surface, rgba(148, 163, 184, 0.10))",
        border: "var(--border-strong, rgba(148, 163, 184, 0.30))",
        accent: "var(--ink-2)",
        badgeBg: "var(--ag-soft-surface-hover, rgba(148, 163, 184, 0.18))",
        label: statusLabel("undone", statusOpts),
        icon: <RotateCcw size={13} />,
      }
    : uncertain
    ? {
        bg: "rgba(245, 158, 11, 0.12)",
        border: "rgba(245, 158, 11, 0.38)",
        accent: "var(--amber)",
        badgeBg: "rgba(245, 158, 11, 0.15)",
        label: recovery ? (recovery.userDecision === "keep_current" ? "已保留当前版本"
          : recovery.userDecision === "applied" ? "已局部恢复" : "撤回遇到冲突") : executionStatusLabel(receiptStatus, statusOpts),
        icon: <AlertTriangle size={13} />,
      }
    : receiptStatus === "cancelled"
    ? {
        bg: "var(--ag-soft-surface, rgba(148, 163, 184, 0.10))",
        border: "var(--border-strong, rgba(148, 163, 184, 0.30))",
        accent: "var(--ink-2)",
        badgeBg: "var(--ag-soft-surface-hover, rgba(148, 163, 184, 0.18))",
        label: receipt?.mutated ? "已取消 · 已有修改" : "已取消",
        icon: <X size={13} />,
      }
    : receiptStatus === "failed" || receiptStatus === "blocked"
    ? {
        bg: "var(--ag-err-bg, rgba(239, 68, 68, 0.10))",
        border: "var(--ag-err-bd, rgba(239, 68, 68, 0.32))",
        accent: "var(--ag-err-ink, #f87171)",
        badgeBg: "var(--ag-err-bg, rgba(239, 68, 68, 0.18))",
        label: executionStatusLabel(receiptStatus, statusOpts) +
          (receipt?.mutated ? (receiptStatus === "blocked" ? " · 后续步骤受阻" : " · 执行失败") : ""),
        icon: <AlertTriangle size={13} />,
      }
    : isConflict
    ? {
        bg: "var(--ag-warn-bg, rgba(245, 158, 11, 0.12))",
        border: "var(--ag-warn-bd, rgba(245, 158, 11, 0.38))",
        accent: "var(--ag-warn-ink, #fbbf24)",
        badgeBg: "var(--ag-warn-bg, rgba(245, 158, 11, 0.22))",
        label: "保护冲突",
        icon: <ShieldAlert size={13} />,
      }
    : isHighRisk
    ? {
        bg: "var(--ag-err-bg, rgba(239, 68, 68, 0.11))",
        border: "var(--ag-err-bd, rgba(239, 68, 68, 0.36))",
        accent: "var(--ag-err-ink, #f87171)",
        badgeBg: "var(--ag-err-bg, rgba(239, 68, 68, 0.2))",
        label: "高风险确认",
        icon: <AlertTriangle size={13} />,
      }
    : isClarify
    ? {
        bg: "var(--cyan-soft, rgba(56, 189, 248, 0.10))",
        border: "color-mix(in srgb, var(--cyan) 34%, transparent)",
        accent: "var(--cyan, #38bdf8)",
        badgeBg: "var(--cyan-soft, rgba(56, 189, 248, 0.18))",
        label: "待指定目标",
        icon: <Target size={13} />,
      }
    : isWaitingState || inProgress
    ? {
        bg: "var(--cyan-soft, rgba(56, 189, 248, 0.10))",
        border: "color-mix(in srgb, var(--cyan) 34%, transparent)",
        accent: "var(--cyan, #38bdf8)",
        badgeBg: "var(--cyan-soft, rgba(56, 189, 248, 0.18))",
        label: showUndo ? `${executionStatusLabel(receiptStatus, statusOpts)} · 可撤回` : executionStatusLabel(receiptStatus, statusOpts),
        icon: <Target size={13} />,
      }
    : isCreative
    ? {
        bg: "color-mix(in srgb, var(--purple) 11%, transparent)",
        border: "color-mix(in srgb, var(--purple) 34%, transparent)",
        accent: "var(--purple, #a78bfa)",
        badgeBg: "color-mix(in srgb, var(--purple) 18%, transparent)",
        label: showUndo ? "首版假设 · 可撤销" : "首版假设",
        icon: <Sparkles size={13} />,
      }
    : {
        bg: "var(--green-soft, rgba(34, 197, 94, 0.09))",
        border: "color-mix(in srgb, var(--green) 32%, transparent)",
        accent: "var(--ag-diff-add-ink, var(--green))",
        badgeBg: "var(--green-soft, rgba(34, 197, 94, 0.18))",
        label: runtime ? executionStatusLabel(receiptStatus || "执行中", statusOpts) : isLocalPreview
          ? showUndo ? "本地预览 · 可撤销" : "本地预览"
          : showUndo ? "检查点执行 · 可撤销" : "检查点执行",
        icon: inProgress ? null : <Check size={13} />,
      };

  const compact = variant === "island";

  const handleConfirm = (decision: "confirm" | "preserve" | "cancel") => {
    if (pendingOpId && onConfirmPending) {
      onConfirmPending(pendingOpId, decision, conflictTargets);
      return;
    }
    if (decision === "confirm" && onOverrideProtection) {
      onOverrideProtection(conflictTargets);
    } else if (decision === "preserve" && onKeepProtected) {
      onKeepProtected(conflictTargets);
    } else if (decision === "cancel" && onDismiss) {
      onDismiss();
    }
  };

  return (
    <div
      data-testid={`intent-banner-${variant}`}
      data-strategy={strategy}
      data-receipt-status={receiptStatus || "none"}
      style={{
        display: "flex",
        flexDirection: "column",
        gap: compact ? 6 : 7,
        padding: compact ? "8px 10px" : "5px 2px",
        marginBottom: compact ? 6 : 8,
        borderRadius: 10,
        background: compact ? tone.bg : "transparent",
        border: compact ? "1px solid " + tone.border : "none",
        color: "var(--ink, #e5e7eb)",
        fontSize: compact ? 11.5 : 12,
        lineHeight: 1.45,
      }}
    >
      <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 8 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", minWidth: 0 }}>
          <span
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 4,
              padding: compact ? "2px 7px" : 0,
              borderRadius: 999,
              background: compact ? tone.badgeBg : "transparent",
              color: compact ? tone.accent : "var(--ink-2)",
              fontWeight: 600,
              fontSize: 11,
              flexShrink: compact ? 0 : 1,
            }}
          >
            {tone.icon}
            {tone.label}
          </span>
          {mutLabel && (
            <span
              style={{
                fontSize: 10.5,
                padding: "1px 6px",
                borderRadius: 999,
                border: "1px solid var(--border-strong)",
                color: "var(--ink-2)",
              }}
            >
              {mutLabel}
            </span>
          )}
          {covLabel && (
            <span
              style={{
                fontSize: 10.5,
                padding: "1px 6px",
                borderRadius: 999,
                border: "1px solid var(--border-strong)",
                color: "var(--ink-3)",
              }}
            >
              {covLabel}
            </span>
          )}
          {conflictTargets.length > 0 && (
            <span style={{ fontSize: 11, color: tone.accent, fontWeight: 500 }}>
              受保护对象：{conflictTargets.join("、")}
            </span>
          )}
          {!isConflict && extracted.length > 0 && (
            <span style={{ fontSize: 11, color: "var(--ink-3, #9ca3af)" }}>
              已锁定保留：{extracted.map((c) => c.target).filter(Boolean).slice(0, 3).join("、")}
            </span>
          )}
        </div>
        {onDismiss && (
          <button
            type="button"
            aria-label="关闭意图提示"
            onClick={onDismiss}
            style={{
              border: "none",
              background: "transparent",
              color: "var(--ink-3, #9ca3af)",
              cursor: "pointer",
              padding: 2,
              display: "inline-flex",
              alignItems: "center",
              flexShrink: 0,
            }}
          >
            <X size={12} />
          </button>
        )}
      </div>

      {runtime && hostLine && <div>{hostLine}</div>}
      {!runtime && resolution.spokenPlan && (
        <div style={{ color: "var(--ink-2, #d1d5db)", fontSize: compact ? 11 : 11.5 }}>
          {resolution.spokenPlan}
        </div>
      )}

      {isGatedPending && !pendingOpId && !onOverrideProtection && !onKeepProtected && (
        <div style={{ color: "var(--ink-3, #9ca3af)", fontSize: 11 }}>
          待确认计划标识缺失，请重新发起请求。
        </div>
      )}

      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
        {isGatedPending && isConflict && (
          <>
            {((pendingOpId && onConfirmPending) || onOverrideProtection) && (
              <button
                type="button"
                data-testid="intent-btn-override"
                onClick={() => handleConfirm("confirm")}
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 4,
                  padding: "3px 9px",
                  borderRadius: 6,
                  border: "1px solid var(--ag-warn-bd, rgba(245, 158, 11, 0.5))",
                  background: "var(--ag-warn-bg, rgba(245, 158, 11, 0.22))",
                  color: "var(--ag-warn-ink, var(--ink))",
                  fontSize: 11,
                  fontWeight: 600,
                  cursor: "pointer",
                }}
              >
                <Check size={11} /> 解除保护继续
              </button>
            )}
            {((pendingOpId && onConfirmPending) || onKeepProtected) && (
              <button
                type="button"
                data-testid="intent-btn-keep"
                onClick={() => handleConfirm("preserve")}
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 4,
                  padding: "3px 9px",
                  borderRadius: 6,
                  border: "1px solid rgba(255, 255, 255, 0.16)",
                  background: "rgba(255, 255, 255, 0.06)",
                  color: "var(--ink, #e5e7eb)",
                  fontSize: 11,
                  fontWeight: 500,
                  cursor: "pointer",
                }}
              >
                保留对象只改其他
              </button>
            )}
            {((pendingOpId && onConfirmPending) || onDismiss) && (
              <button
                type="button"
                data-testid="intent-btn-cancel"
                onClick={() => handleConfirm("cancel")}
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 4,
                  padding: "3px 9px",
                  borderRadius: 6,
                  border: "1px solid rgba(255, 255, 255, 0.14)",
                  background: "transparent",
                  color: "var(--ink-3, #9ca3af)",
                  fontSize: 11,
                  fontWeight: 500,
                  cursor: "pointer",
                }}
              >
                取消
              </button>
            )}
          </>
        )}

        {isGatedPending && isHighRisk && (
          <>
            {pendingOpId && onConfirmPending && (
              <button
                type="button"
                data-testid="intent-btn-confirm-high-risk"
                onClick={() => handleConfirm("confirm")}
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 4,
                  padding: "3px 9px",
                  borderRadius: 6,
                  border: "1px solid rgba(239, 68, 68, 0.55)",
                  background: "rgba(239, 68, 68, 0.24)",
                  color: compact ? "#fee2e2" : "var(--ink)",
                  fontSize: 11,
                  fontWeight: 600,
                  cursor: "pointer",
                }}
              >
                <Check size={11} /> 确认继续执行
              </button>
            )}
            {((pendingOpId && onConfirmPending) || onDismiss) && (
              <button
                type="button"
                data-testid="intent-btn-cancel"
                onClick={() => handleConfirm("cancel")}
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 4,
                  padding: "3px 9px",
                  borderRadius: 6,
                  border: "1px solid rgba(255, 255, 255, 0.14)",
                  background: "transparent",
                  color: "var(--ink-3, #9ca3af)",
                  fontSize: 11,
                  fontWeight: 500,
                  cursor: "pointer",
                }}
              >
                取消
              </button>
            )}
          </>
        )}

        {isGatedPending && !isConflict && isPendingApproval && !isHighRisk && (
          <>
            {pendingOpId && onConfirmPending && (
              <button
                type="button"
                data-testid="intent-btn-approve"
                onClick={() => handleConfirm("confirm")}
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 4,
                  padding: "3px 9px",
                  borderRadius: 6,
                  border: "1px solid rgba(56, 189, 248, 0.5)",
                  background: "rgba(56, 189, 248, 0.2)",
                  color: compact ? "#e0f2fe" : "var(--ink)",
                  fontSize: 11,
                  fontWeight: 600,
                  cursor: "pointer",
                }}
              >
                <Check size={11} /> 批准执行
              </button>
            )}
            {pendingOpId && onConfirmPending && (
              <button
                type="button"
                data-testid="intent-btn-cancel"
                onClick={() => handleConfirm("cancel")}
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 4,
                  padding: "3px 9px",
                  borderRadius: 6,
                  border: "1px solid rgba(255, 255, 255, 0.14)",
                  background: "transparent",
                  color: "var(--ink-3, #9ca3af)",
                  fontSize: 11,
                  fontWeight: 500,
                  cursor: "pointer",
                }}
              >
                取消
              </button>
            )}
          </>
        )}

        {showUndo && receipt && (
          <button
            type="button"
            data-testid="intent-btn-undo"
            onClick={() => onUndo?.(receipt)}
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 4,
              padding: "3px 9px",
              borderRadius: 6,
              border: "1px solid rgba(255, 255, 255, 0.18)",
              background: "rgba(255, 255, 255, 0.07)",
              color: "var(--ink, #e5e7eb)",
              fontSize: 11,
              fontWeight: 500,
              cursor: "pointer",
            }}
          >
            <RotateCcw size={11} /> 一键撤回
          </button>
        )}
      </div>
    </div>
  );
};
