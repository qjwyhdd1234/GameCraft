import React from "react";
import { AlertTriangle, Check, RotateCcw, ShieldAlert, Sparkles, Target, X } from "lucide-react";
import type { IntentResolution } from "../types";

export interface IntentResolutionBannerProps {
  resolution: IntentResolution | null | undefined;
  variant?: "chat" | "island";
  onUndo?: () => void;
  onOverrideProtection?: (targets: string[]) => void;
  onKeepProtected?: (targets: string[]) => void;
  onDismiss?: () => void;
}

export const IntentResolutionBanner: React.FC<IntentResolutionBannerProps> = ({
  resolution,
  variant = "chat",
  onUndo,
  onOverrideProtection,
  onKeepProtected,
  onDismiss,
}) => {
  if (!resolution || !resolution.strategy) return null;

  const strategy = resolution.strategy;
  const conflicts = resolution.constraintConflicts || [];
  const conflictTargets = conflicts.map((c) => c.target).filter(Boolean);
  const extracted = resolution.extractedConstraints || [];
  const isConflict = strategy === "confirm_constraint_conflict";
  const isHighRisk = strategy === "confirm_high_risk";
  const isClarify = strategy === "clarify_target";
  const isCreative = strategy === "execute_preview_with_assumption";
  const isLocalPreview = strategy === "execute_local_preview";

  const tone = isConflict
    ? {
        bg: "rgba(245, 158, 11, 0.12)",
        border: "rgba(245, 158, 11, 0.38)",
        accent: "#fbbf24",
        badgeBg: "rgba(245, 158, 11, 0.22)",
        label: "保护冲突",
        icon: <ShieldAlert size={13} />,
      }
    : isHighRisk
    ? {
        bg: "rgba(239, 68, 68, 0.11)",
        border: "rgba(239, 68, 68, 0.36)",
        accent: "#f87171",
        badgeBg: "rgba(239, 68, 68, 0.2)",
        label: "高风险确认",
        icon: <AlertTriangle size={13} />,
      }
    : isClarify
    ? {
        bg: "rgba(56, 189, 248, 0.10)",
        border: "rgba(56, 189, 248, 0.34)",
        accent: "#38bdf8",
        badgeBg: "rgba(56, 189, 248, 0.18)",
        label: "待指定目标",
        icon: <Target size={13} />,
      }
    : isCreative
    ? {
        bg: "rgba(139, 92, 246, 0.11)",
        border: "rgba(139, 92, 246, 0.34)",
        accent: "#a78bfa",
        badgeBg: "rgba(139, 92, 246, 0.2)",
        label: "首版假设 · 可撤销",
        icon: <Sparkles size={13} />,
      }
    : {
        bg: "rgba(34, 197, 94, 0.09)",
        border: "rgba(34, 197, 94, 0.3)",
        accent: "#4ade80",
        badgeBg: "rgba(34, 197, 94, 0.18)",
        label: isLocalPreview ? "本地预览 · 可撤销" : "检查点执行 · 可撤销",
        icon: <Check size={13} />,
      };

  const compact = variant === "island";

  return (
    <div
      data-testid={`intent-banner-${variant}`}
      data-strategy={strategy}
      style={{
        display: "flex",
        flexDirection: "column",
        gap: compact ? 6 : 7,
        padding: compact ? "8px 10px" : "8px 11px",
        marginBottom: compact ? 6 : 8,
        borderRadius: 10,
        background: tone.bg,
        border: `1px solid ${tone.border}`,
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
              padding: "2px 7px",
              borderRadius: 999,
              background: tone.badgeBg,
              color: tone.accent,
              fontWeight: 600,
              fontSize: 11,
              flexShrink: 0,
            }}
          >
            {tone.icon}
            {tone.label}
          </span>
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

      {resolution.spokenPlan && (
        <div style={{ color: "var(--ink-2, #d1d5db)", fontSize: compact ? 11 : 11.5 }}>
          {resolution.spokenPlan}
        </div>
      )}

      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
        {isConflict && (
          <>
            {onOverrideProtection && (
              <button
                type="button"
                data-testid="intent-btn-override"
                onClick={() => onOverrideProtection(conflictTargets)}
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 4,
                  padding: "3px 9px",
                  borderRadius: 6,
                  border: "1px solid rgba(245, 158, 11, 0.5)",
                  background: "rgba(245, 158, 11, 0.22)",
                  color: "#fef3c7",
                  fontSize: 11,
                  fontWeight: 600,
                  cursor: "pointer",
                }}
              >
                <Check size={11} /> 解除保护继续
              </button>
            )}
            {onKeepProtected && (
              <button
                type="button"
                data-testid="intent-btn-keep"
                onClick={() => onKeepProtected(conflictTargets)}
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
          </>
        )}

        {!isConflict && !isClarify && resolution.reversible && onUndo && (
          <button
            type="button"
            data-testid="intent-btn-undo"
            onClick={onUndo}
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
