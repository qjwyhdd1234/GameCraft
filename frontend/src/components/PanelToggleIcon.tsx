import React from "react";

interface PanelToggleIconProps {
  side: "left" | "right";
  filled: boolean;
  size?: number;
}

/**
 * Antigravity / VS Code style static split-panel toggle icon:
 * - Closed: crisp hollow outline only
 * - Open: solid filled inner panel compartment (no grey button box behind it)
 */
export const PanelToggleIcon: React.FC<PanelToggleIconProps> = ({ side, filled, size = 15 }) => (
  <svg
    width={size}
    height={size}
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="1.9"
    strokeLinecap="round"
    strokeLinejoin="round"
    aria-hidden="true"
  >
    <rect x="3" y="3" width="18" height="18" rx="3" />
    {side === "left" ? (
      <>
        <path d="M9.5 3v18" />
        {filled && (
          <path
            d="M6 3h3.5v18H6a3 3 0 0 1-3-3V6a3 3 0 0 1 3-3Z"
            fill="currentColor"
            stroke="none"
          />
        )}
      </>
    ) : (
      <>
        <path d="M14.5 3v18" />
        {filled && (
          <path
            d="M14.5 3H18a3 3 0 0 1 3 3v12a3 3 0 0 1-3 3h-3.5V3Z"
            fill="currentColor"
            stroke="none"
          />
        )}
      </>
    )}
  </svg>
);
