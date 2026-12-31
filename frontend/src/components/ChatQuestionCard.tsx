import React, { useEffect, useMemo, useState } from "react";
import { Check, ChevronDown, ChevronRight, Loader2, X } from "lucide-react";
import type { QuestionCard, QuestionCardOption } from "../types";

export interface ChatQuestionCardProps {
  card: QuestionCard;
  aside: boolean;
  disabled?: boolean;
  submittingOptionId?: string | null;
  composerText?: string;
  isMac?: boolean;
  onSelectSingle: (option: QuestionCardOption) => void;
  onSubmitMulti: (options: QuestionCardOption[]) => void;
  onToggleAside: (aside: boolean) => void;
}

export const ChatQuestionCard: React.FC<ChatQuestionCardProps> = ({
  card,
  aside,
  disabled = false,
  submittingOptionId = null,
  composerText = "",
  isMac = false,
  onSelectSingle,
  onSubmitMulti,
  onToggleAside,
}) => {
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [showDetails, setShowDetails] = useState(false);

  useEffect(() => {
    setSelectedIds([]);
    setShowDetails(false);
  }, [card.id]);

  const options = Array.isArray(card.options) ? card.options : [];
  const locked = Boolean(disabled || submittingOptionId);
  const hasComposerExtra = Boolean(composerText.trim());
  const isMultiStep = typeof card.of === "number" && card.of > 1;
  const totalSteps = isMultiStep ? Math.max(1, card.of!) : 1;
  const currentStep = isMultiStep
    ? Math.min(totalSteps, Math.max(1, card.step ?? 1))
    : 1;
  const hasDetails = Boolean(card.details && card.details.trim());
  const shortcutHint = isMac ? "⌘⏎" : "Ctrl⏎";

  const selectedOptions = useMemo(() => {
    const idSet = new Set(selectedIds);
    return options.filter((opt) => idSet.has(opt.id));
  }, [options, selectedIds]);

  const toggleOption = (optId: string) => {
    if (locked) return;
    setSelectedIds((prev) =>
      prev.includes(optId) ? prev.filter((id) => id !== optId) : [...prev, optId]
    );
  };

  if (aside) {
    return (
      <div
        className="gc-qcard-aside"
        data-testid="qcard-aside"
        role="region"
        aria-label={`已暂存选项：${card.question}`}
      >
        <span className="gc-qcard-aside-label" title={card.question}>
          ✦ 待选：{card.question}
        </span>
        <button
          type="button"
          className="gc-qcard-aside-btn"
          data-testid="qcard-expand-btn"
          onClick={() => onToggleAside(false)}
        >
          展开选项
        </button>
      </div>
    );
  }

  return (
    <section
      className={`gc-qcard ${card.multiSelect ? "is-multi" : "is-single"}`}
      data-testid="chat-question-card"
      aria-label={card.question}
      aria-busy={Boolean(submittingOptionId)}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.preventDefault();
          onToggleAside(true);
        }
      }}
    >
      <div className="gc-qcard-head">
        <div className="gc-qcard-head-left">
          {isMultiStep ? (
            <>
              <span className="gc-qcard-step-label" data-testid="qcard-step-label">
                第 {currentStep} / {totalSteps} 题
              </span>
              <div className="gc-qcard-dashes" aria-hidden="true">
                {Array.from({ length: totalSteps }).map((_, idx) => {
                  const stepNo = idx + 1;
                  const stateCls =
                    stepNo < currentStep
                      ? "is-done"
                      : stepNo === currentStep
                        ? "is-current"
                        : "is-todo";
                  return <span key={stepNo} className={`gc-qcard-dash ${stateCls}`} />;
                })}
              </div>
            </>
          ) : (
            <span className="gc-qcard-single-tag">✦ 创意选择</span>
          )}
        </div>
        <div className="gc-qcard-head-right">
          {hasDetails && (
            <button
              type="button"
              className="gc-qcard-details-toggle"
              data-testid="qcard-details-toggle"
              aria-expanded={showDetails}
              onClick={() => setShowDetails((v) => !v)}
            >
              <span>补充说明</span>
              {showDetails ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
            </button>
          )}
          <button
            type="button"
            className="gc-qcard-close-btn"
            data-testid="qcard-aside-btn"
            title="暂存选项 (Esc)"
            aria-label="暂存选项卡片"
            onClick={() => onToggleAside(true)}
          >
            <X size={13} />
          </button>
        </div>
      </div>

      {card.recap && (
        <div className="gc-qcard-recap" data-testid="qcard-recap">
          {card.recap}
        </div>
      )}

      <div className="gc-qcard-question" data-testid="qcard-question">
        {card.question}
      </div>

      {hasDetails && showDetails && (
        <div className="gc-qcard-details" data-testid="qcard-details">
          {card.details}
        </div>
      )}

      <div
        className="gc-qcard-options"
        role={card.multiSelect ? "group" : "listbox"}
        aria-label={card.question}
      >
        {options.map((opt) => {
          const isSubmitting = submittingOptionId === opt.id;
          const isChecked = card.multiSelect ? selectedIds.includes(opt.id) : false;
          const showShortcut =
            !card.multiSelect &&
            Boolean(opt.recommended) &&
            !hasComposerExtra &&
            !locked;

          return (
            <button
              key={opt.id}
              type="button"
              role={card.multiSelect ? undefined : "option"}
              aria-selected={card.multiSelect ? undefined : isSubmitting}
              aria-pressed={card.multiSelect ? isChecked : undefined}
              disabled={locked}
              data-testid={`qcard-option-${opt.id}`}
              className={[
                "gc-qcard-option",
                opt.recommended ? "is-recommended" : "",
                isChecked ? "is-selected" : "",
                isSubmitting ? "is-submitting" : "",
              ]
                .filter(Boolean)
                .join(" ")}
              onClick={() => {
                if (card.multiSelect) {
                  toggleOption(opt.id);
                } else {
                  onSelectSingle(opt);
                }
              }}
            >
              {card.multiSelect && (
                <span className={`gc-qcard-check ${isChecked ? "is-checked" : ""}`} aria-hidden="true">
                  {isChecked && <Check size={11} strokeWidth={3} />}
                </span>
              )}
              <span className="gc-qcard-option-body">
                <span className="gc-qcard-option-top">
                  <span className="gc-qcard-option-label">{opt.label}</span>
                  {opt.recommended && (
                    <span className="gc-qcard-rec-badge">推荐</span>
                  )}
                  <span className="gc-qcard-option-right">
                    {isSubmitting && (
                      <Loader2 size={12} className="spin" aria-label="正在提交" />
                    )}
                    {showShortcut && (
                      <kbd className="gc-qcard-kbd" data-testid="qcard-shortcut-hint">
                        {shortcutHint}
                      </kbd>
                    )}
                  </span>
                </span>
                {opt.description && (
                  <span className="gc-qcard-option-desc">{opt.description}</span>
                )}
              </span>
            </button>
          );
        })}
      </div>

      {card.multiSelect && (
        <div className="gc-qcard-footer">
          <span className="gc-qcard-count" data-testid="qcard-selected-count">
            已选 {selectedOptions.length} 项
          </span>
          <div className="gc-qcard-footer-actions">
            <button
              type="button"
              className="btn btn-ghost btn-sm gc-qcard-clear-btn"
              data-testid="qcard-clear-btn"
              disabled={selectedOptions.length === 0 || locked}
              onClick={() => setSelectedIds([])}
            >
              清空
            </button>
            <button
              type="button"
              className="btn btn-primary btn-sm gc-qcard-confirm-btn"
              data-testid="qcard-confirm-btn"
              disabled={selectedOptions.length === 0 || locked}
              onClick={() => onSubmitMulti(selectedOptions)}
            >
              {submittingOptionId === "__multi__" && (
                <Loader2 size={12} className="spin" aria-hidden="true" />
              )}
              <span>{hasComposerExtra ? "确认选择并附带补充" : "确认选择"}</span>
            </button>
          </div>
        </div>
      )}
    </section>
  );
};

export const QuestionCardHistoryTag: React.FC<{ card: QuestionCard; chosenText?: string }> = ({ card, chosenText = "" }) => {
  const options = Array.isArray(card.options) ? card.options : [];
  if (!card.question && options.length === 0) return null;
  const chosenClean = (chosenText || "").trim();
  const isChosen = (label: string) => {
    if (!chosenClean || !label) return false;
    const normLabel = label.trim();
    if (!normLabel) return false;
    if (chosenClean === normLabel || chosenClean.startsWith(normLabel + "\n")) return true;
    return chosenClean.includes(normLabel);
  };
  return (
    <div
      className="gc-qcard-history-tag"
      data-testid="qcard-history-tag"
      aria-label={`历史选项：${card.question}`}
    >
      <span className="gc-qcard-history-q">✦ {card.question}</span>
      {options.length > 0 && (
        <span className="gc-qcard-history-opts">
          {options.map((opt) => {
            const chosen = isChosen(opt.label);
            return (
              <span
                key={opt.id || opt.label}
                className={`gc-qcard-history-pill${chosen ? " is-chosen" : ""}`}
                data-chosen={chosen ? "true" : undefined}
              >
                {chosen && <Check size={10} style={{ marginRight: 3, flexShrink: 0 }} aria-hidden="true" />}
                {opt.label}
              </span>
            );
          })}
        </span>
      )}
    </div>
  );
};
