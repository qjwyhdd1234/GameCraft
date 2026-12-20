import React, { useState } from "react";
import {
  Check,
  ChevronDown,
  ChevronUp,
  Eye,
  ImagePlus,
  Loader2,
  Mic,
  RotateCcw,
  Sparkles,
  X,
} from "lucide-react";
import type { VoiceProposal, VoiceProposalOption } from "../types";

interface Props {
  proposal: VoiceProposal;
  studioConnected: boolean;
  onAction: (
    action: "preview" | "commit" | "revert" | "generate_images" | "dismiss",
    choice?: string,
    tweaks?: string
  ) => Promise<void>;
}

export const VoiceProposalDeck: React.FC<Props> = ({
  proposal,
  studioConnected,
  onAction,
}) => {
  const [minimized, setMinimized] = useState(false);
  const [busyKey, setBusyKey] = useState<string>("");
  const [tweakText, setTweakText] = useState<string>("");
  const [showCompare, setShowCompare] = useState(false);

  if (!proposal || proposal.status === "dismissed") return null;

  const isAtmo = proposal.scope === "atmosphere" || proposal.options.some((o) => o.canLivePreview);
  const hasCompare = Boolean(proposal.beforeFrameUrl && proposal.afterFrameUrl);
  const isCommitted = proposal.status === "committed";
  const forest = proposal.brainMode === "forest";
  const locked = ["running", "committed", "awaiting_approval", "cancelled", "undone", "partially_undone", "unverified"].includes(proposal.status);
  const stateText: Record<string, string> = {
    committed: "已执行", running: "执行中", awaiting_approval: "等待确认", cancelled: "已取消",
    failed: "未完成", unverified: "待核对", undone: "已撤销", partially_undone: "已部分撤销",
  };

  const run = async (
    keyTag: string,
    action: "preview" | "commit" | "revert" | "generate_images" | "dismiss",
    choice?: string
  ) => {
    setBusyKey(keyTag);
    try {
      await onAction(action, choice, tweakText.trim());
    } finally {
      setBusyKey("");
    }
  };

  if (minimized) {
    return (
      <div className="vp-deck-mini">
        <button
          type="button"
          className="vp-mini-pill"
          onClick={() => setMinimized(false)}
          title="展开语音意图方案台"
        >
          <span className="vp-pulse-dot" />
          <Mic size={12} />
          <span>语音方案台 · {proposal.options.length} 选 1</span>
          {proposal.previewingKey && <span className="vp-mini-tag">{forest ? "已选" : "预览"} {proposal.previewingKey}</span>}
          <ChevronUp size={13} />
        </button>
      </div>
    );
  }

  return (
    <div className="vp-deck" role="region" aria-label="语音共驾方案台">
      <div className="vp-head">
        <div className="vp-head-left">
          <span className="vp-badge">
            <span className="vp-pulse-dot" />
            <Mic size={11} />
            <span>{proposal.sourceClient || "语音共驾"}</span>
          </span>
          <span className="vp-utterance" title={proposal.utterance}>
            “{proposal.utterance}”
          </span>
          {proposal.domainLabel && <span className="vp-domain-chip">{proposal.domainLabel}</span>}
          {stateText[proposal.status] && <span className="vp-committed-chip">{stateText[proposal.status]}</span>}
        </div>

        <div className="vp-head-right">
          {hasCompare && (
            <button
              type="button"
              className={`vp-head-btn ${showCompare ? "active" : ""}`}
              onClick={() => setShowCompare((v) => !v)}
              title="查看实机修改前后对比"
            >
              <Eye size={11} />
              <span>{showCompare ? "收起对比" : "前后对比"}</span>
            </button>
          )}
          {((isAtmo && proposal.previewingKey) || (forest && isCommitted)) && (
            <button
              type="button"
              className="vp-head-btn"
              disabled={Boolean(busyKey)}
              onClick={() => run("revert", "revert")}
              title="恢复实机试看前原貌"
            >
              {busyKey === "revert" ? <Loader2 size={11} className="spin" /> : <RotateCcw size={11} />}
              <span>{forest ? "撤销本批" : "复原"}</span>
            </button>
          )}
          {!isAtmo && !forest && !locked && (
            <button
              type="button"
              className="vp-head-btn"
              disabled={Boolean(busyKey) || Boolean(proposal.imagesGenerating)}
              onClick={() => run("gen_img", "generate_images")}
              title="按需为三套方案并发生成概念预览小图"
            >
              {proposal.imagesGenerating || busyKey === "gen_img" ? (
                <Loader2 size={11} className="spin" />
              ) : (
                <ImagePlus size={11} />
              )}
              <span>{proposal.imagesGenerating ? "绘图中…" : "生图看看"}</span>
            </button>
          )}
          <button
            type="button"
            className="vp-icon-btn"
            onClick={() => setMinimized(true)}
            title="折叠为胶囊"
          >
            <ChevronDown size={13} />
          </button>
          <button
            type="button"
            className="vp-icon-btn"
            onClick={() => run("dismiss", "dismiss")}
            disabled={Boolean(busyKey) || proposal.status === "running"}
            title="关闭方案台"
          >
            <X size={13} />
          </button>
        </div>
      </div>

      {showCompare && hasCompare && (
        <div className="vp-compare-strip">
          <div className="vp-compare-col">
            <span className="vp-compare-lbl">修改前</span>
            <img src={proposal.beforeFrameUrl} alt="修改前" />
          </div>
          <div className="vp-compare-col">
            <span className="vp-compare-lbl">当前预览 ({proposal.previewingKey || "新"})</span>
            <img src={proposal.afterFrameUrl} alt="预览效果" />
          </div>
        </div>
      )}

      <div className="vp-cards">
        {proposal.options.slice(0, 3).map((opt: VoiceProposalOption) => {
          const isPrev = proposal.previewingKey === opt.key;
          const isSel = proposal.selectedKey === opt.key;
          const grad =
            opt.swatches && opt.swatches.length >= 2
              ? `linear-gradient(120deg, ${opt.swatches.join(", ")})`
              : "linear-gradient(120deg, #38bdf8, #818cf8, #34d399)";
          const chips = (opt.highlights && opt.highlights.length > 0 ? opt.highlights : opt.deltas) || [];

          return (
            <div
              key={opt.key}
              className={`vp-card ${isPrev ? "is-previewing" : ""} ${isSel ? "is-selected" : ""}`}
            >
              {opt.imageUrl ? (
                <div className="vp-card-thumb">
                  <img src={opt.imageUrl} alt={opt.title} />
                  <span className="vp-card-key">{opt.key}</span>
                </div>
              ) : (
                <div className="vp-card-ribbon" style={{ background: grad }}>
                  <span className="vp-card-key">{opt.key}</span>
                  {isPrev && <span className="vp-live-pill">{forest ? "已选择，尚未种植" : "实机预览中"}</span>}
                </div>
              )}

              <div className="vp-card-body">
                <div className="vp-card-title">{opt.title}</div>
                <div className="vp-card-tagline">{opt.tagline}</div>
                {chips.length > 0 && (
                  <div className="vp-card-chips">
                    {chips.slice(0, 3).map((c, i) => (
                      <span key={i} className="vp-chip">
                        {c}
                      </span>
                    ))}
                  </div>
                )}
              </div>

              <div className="vp-card-actions">
                {opt.canLivePreview && (
                  <button
                    type="button"
                    className={`vp-btn ${isPrev ? "is-live" : ""}`}
                    disabled={Boolean(busyKey) || locked}
                    onClick={() => run(`prev:${opt.key}`, "preview", opt.key)}
                    title={studioConnected ? "立刻在 Roblox Studio 实机试看该光影" : "记录预览方案（Studio 离线）"}
                  >
                    {busyKey === `prev:${opt.key}` ? (
                      <Loader2 size={11} className="spin" />
                    ) : (
                      <Eye size={11} />
                    )}
                    <span>{isPrev ? "预览中" : "实机试看"}</span>
                  </button>
                )}
                <button
                  type="button"
                  className="vp-btn vp-btn-primary"
                  disabled={Boolean(busyKey) || locked}
                  onClick={() => run(`commit:${opt.key}`, "commit", opt.key)}
                >
                  {busyKey === `commit:${opt.key}` ? (
                    <Loader2 size={11} className="spin" />
                  ) : isCommitted && isSel ? (
                    <Check size={11} />
                  ) : (
                    <Sparkles size={11} />
                  )}
                  <span>{locked ? (isSel ? stateText[proposal.status] : "未采用") : "就选这个"}</span>
                </button>
              </div>
            </div>
          );
        })}
      </div>

      <div className="vp-foot" role="status">
        {forest || locked || proposal.status === "failed" ? (
          <span>{proposal.outcome || proposal.spokenSummary}</span>
        ) : <><input
          className="vp-tweak-input"
          value={tweakText}
          onChange={(e) => setTweakText(e.target.value)}
          placeholder="可选微调（也可以直接动嘴说），例如：雾淡一半、蘑菇放小溪边…"
        />
        <span className="vp-foot-tip">可直接说“选 B”或点上方按钮</span></>}
      </div>
    </div>
  );
};
