import React from "react";

interface Props {
  size?: number;
  className?: string;
}

/**
 * GameCraft Set 1A — Minimal Monochrome Top-Left Brand Mark
 * Isometric hexagon ribbon forming an uppercase "G" (30-degree voxel geometry,
 * 1:1 visual DNA with the desktop hero voxel icon & hidden system tray icon).
 */
export const GameCraftMark: React.FC<Props> = ({ size = 17, className }) => (
  <svg
    width={size}
    height={size}
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="2.25"
    strokeLinecap="round"
    strokeLinejoin="round"
    className={className}
    aria-hidden="true"
  >
    <path d="M19.1 7.2 L12 3.1 L4.3 7.55 V16.45 L12 20.9 L19.7 16.45 V10.9 L15.2 13.5" />
  </svg>
);
