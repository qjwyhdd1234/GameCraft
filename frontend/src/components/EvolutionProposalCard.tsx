import React, { useState } from "react";

export interface EvolutionProposalItem {
  proposal_id: string;
  title: string;
  request: string;
  tier: "light" | "major";
  reason: string;
  spoken_summary: string;
  touched_files: string[];
  executor_id: string;
}

interface Props {
  proposal: EvolutionProposalItem;
  onConfirm: (id: string) => Promise<void>;
  onCancel: (id: string) => Promise<void>;
}

export const EvolutionProposalCard: React.FC<Props> = ({ proposal, onConfirm, onCancel }) => {
  const [busy, setBusy] = useState(false);

  const handleConfirm = async () => {
    setBusy(true);
    try {
      await onConfirm(proposal.proposal_id);
    } finally {
      setBusy(false);
    }
  };

  const handleCancel = async () => {
    setBusy(true);
    try {
      await onCancel(proposal.proposal_id);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="mc-evo-proposal-card"
      style={{
        position: "fixed",
        right: 20,
        bottom: 84,
        zIndex: 9990,
        width: 360,
        maxWidth: "calc(100vw - 32px)",
        borderRadius: 16,
        padding: "14px 16px",
        background: "var(--mc-ep-bg, rgba(18, 22, 34, 0.94))",
        border: "1px solid rgba(129, 140, 248, 0.35)",
        boxShadow: "0 18px 48px rgba(0, 0, 0, 0.48)",
        color: "var(--mc-ep-fg, #f1f5f9)",
        fontSize: 13,
      }}
    >
      <style>{`[data-theme="light"] .mc-evo-proposal-card { --mc-ep-bg: rgba(255,255,255,0.95); --mc-ep-fg: #0f172a; --mc-ep-muted: #475569; --mc-ep-sub: rgba(15,23,42,0.05); }`}</style>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 8 }}>
        <span style={{ fontWeight: 600, fontSize: 14 }}>🧬 GameCraft 自进化确认</span>
        <span
          style={{
            fontSize: 11,
            padding: "2px 8px",
            borderRadius: 999,
            background: proposal.tier === "major" ? "rgba(245, 158, 11, 0.2)" : "rgba(16, 185, 129, 0.2)",
            color: proposal.tier === "major" ? "#fbbf24" : "#34d399",
          }}
        >
          {proposal.tier === "major" ? "重大修改" : "轻量修改"} · {proposal.executor_id}
        </span>
      </div>
      <div style={{ fontWeight: 500, marginBottom: 6 }}>{proposal.title}</div>
      <div style={{ color: "#94a3b8", fontSize: 12, lineHeight: 1.5, marginBottom: 8 }}>{proposal.reason}</div>
      {proposal.touched_files.length > 0 && (
        <div style={{ fontSize: 11, color: "var(--mc-ep-muted, #cbd5e1)", background: "var(--mc-ep-sub, rgba(255,255,255,0.04))", borderRadius: 8, padding: "6px 8px", marginBottom: 10 }}>
          涉及文件：{proposal.touched_files.join("、")}
        </div>
      )}
      <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
        <button
          disabled={busy}
          onClick={handleCancel}
          style={{
            padding: "6px 12px", borderRadius: 8, border: "1px solid rgba(255,255,255,0.14)",
            background: "transparent", color: "var(--mc-ep-muted, #cbd5e1)", cursor: "pointer", fontSize: 12,
          }}
        >
          取消
        </button>
        <button
          disabled={busy}
          onClick={handleConfirm}
          style={{
            padding: "6px 14px", borderRadius: 8, border: "none",
            background: "#6366f1", color: "#fff", fontWeight: 600, cursor: "pointer", fontSize: 12,
          }}
        >
          {busy ? "启动中..." : "快照并执行"}
        </button>
      </div>
    </div>
  );
};
