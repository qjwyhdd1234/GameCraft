import React, { useId } from "react";
import type { GameEngine } from "../types";

export interface EngineBrandMeta {
  accent: string;
  accentSoft: string;
  accentGlow: string;
  tag: string;
}

export const ENGINE_BRAND_META: Record<GameEngine, EngineBrandMeta> = {
  roblox: {
    accent: "#1f9dff",
    accentSoft: "rgba(31, 157, 255, 0.14)",
    accentGlow: "rgba(31, 157, 255, 0.34)",
    tag: "3D 联机",
  },
  web: {
    accent: "#f16529",
    accentSoft: "rgba(241, 101, 41, 0.14)",
    accentGlow: "rgba(241, 101, 41, 0.32)",
    tag: "HTML5 · 3D",
  },
  mini_wx: {
    accent: "#07c160",
    accentSoft: "rgba(7, 193, 96, 0.14)",
    accentGlow: "rgba(7, 193, 96, 0.32)",
    tag: "微信生态",
  },
  mini_tt: {
    accent: "#fe2c55",
    accentSoft: "rgba(254, 44, 85, 0.14)",
    accentGlow: "rgba(37, 244, 238, 0.30)",
    tag: "抖音生态",
  },
  godot: {
    accent: "#478cbf",
    accentSoft: "rgba(71, 140, 191, 0.15)",
    accentGlow: "rgba(71, 140, 191, 0.34)",
    tag: "开源 2D/3D",
  },
};

interface Props {
  kind: GameEngine;
  size?: number;
  className?: string;
}

/**
 * Authentic vector brand icons for each supported game platform / engine.
 */
export const EngineBrandIcon: React.FC<Props> = ({ kind, size = 26, className }) => {
  const uid = useId().replace(/:/g, "");

  if (kind === "roblox") {
    // Official Roblox Studio iconic tilted rounded square with hollow tilted square cutout
    const gradId = `gc-rbx-${uid}`;
    return (
      <svg
        width={size}
        height={size}
        viewBox="0 0 32 32"
        fill="none"
        className={className}
        aria-hidden="true"
      >
        <defs>
          <linearGradient id={gradId} x1="5" y1="4" x2="27" y2="28" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#35c3ff" />
            <stop offset="52%" stopColor="#1288ff" />
            <stop offset="100%" stopColor="#0b5fe0" />
          </linearGradient>
        </defs>
        <path
          fillRule="evenodd"
          clipRule="evenodd"
          d="M9.65 3.45L28.55 8.52C29.46 8.76 30 9.7 29.76 10.61L24.69 29.51C24.45 30.42 23.51 30.96 22.6 30.72L3.7 25.65C2.79 25.41 2.25 24.47 2.49 23.56L7.56 4.66C7.8 3.75 8.74 3.21 9.65 3.45ZM14.52 13.06L12.97 18.85L18.76 20.4L20.31 14.61L14.52 13.06Z"
          fill={`url(#${gradId})`}
        />
      </svg>
    );
  }

  if (kind === "web") {
    // Official HTML5 Shield emblem
    return (
      <svg
        width={size}
        height={size}
        viewBox="0 0 32 32"
        fill="none"
        className={className}
        aria-hidden="true"
      >
        <path d="M5.2 3.5H26.8L24.85 25.55L16 28.5L7.15 25.55L5.2 3.5Z" fill="#E34F26" />
        <path d="M16 5.3V26.62L23.15 24.24L24.82 5.3H16Z" fill="#EF652A" />
        <path
          d="M16 13.45H12.38L12.13 10.62H16V7.88H9.15L9.22 8.62L9.89 16.2H16V13.45ZM16 20.62L15.98 20.63L12.94 19.81L12.74 17.63H10.01L10.39 21.92L15.98 23.47L16 23.46V20.62Z"
          fill="#EBEBEB"
        />
        <path
          d="M16 13.45V16.2H19.36L19.04 19.8L16 20.62V23.46L21.59 21.92L21.63 21.45L22.27 14.21L22.34 13.45H16ZM16 7.88V10.62H22.59L22.65 10.01L22.77 8.62L22.84 7.88H16Z"
          fill="#FFFFFF"
        />
      </svg>
    );
  }

  if (kind === "mini_wx") {
    // Official WeChat green overlapping speech bubbles logo
    const gradId = `gc-wx-${uid}`;
    return (
      <svg
        width={size}
        height={size}
        viewBox="0 0 32 32"
        fill="none"
        className={className}
        aria-hidden="true"
      >
        <defs>
          <linearGradient id={gradId} x1="4" y1="3" x2="28" y2="29" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#1ad16f" />
            <stop offset="100%" stopColor="#07b558" />
          </linearGradient>
        </defs>
        <rect x="2" y="2" width="28" height="28" rx="8" fill={`url(#${gradId})`} />
        {/* Large rear chat bubble */}
        <path
          d="M13.2 8.2C8.78 8.2 5.2 11.22 5.2 14.95C5.2 17.07 6.37 18.96 8.2 20.19L7.48 22.35L9.96 21.1C10.97 21.42 12.06 21.6 13.2 21.6C13.48 21.6 13.75 21.58 14.02 21.56C13.84 20.97 13.74 20.35 13.74 19.7C13.74 16.05 17.16 13.1 21.38 13.1C21.58 13.1 21.77 13.11 21.97 13.13C21.18 10.28 17.56 8.2 13.2 8.2Z"
          fill="#FFFFFF"
        />
        <circle cx="10.4" cy="13.5" r="1.15" fill="#07C160" />
        <circle cx="15.8" cy="13.5" r="1.15" fill="#07C160" />
        {/* Front smaller chat bubble */}
        <path
          d="M21.38 14.3C17.86 14.3 15 16.72 15 19.7C15 22.68 17.86 25.1 21.38 25.1C22.25 25.1 23.08 24.95 23.84 24.69L25.78 25.7L25.22 23.95C26.75 22.95 27.76 21.43 27.76 19.7C27.76 16.72 24.9 14.3 21.38 14.3Z"
          fill="#FFFFFF"
        />
        <circle cx="19.2" cy="18.9" r="0.98" fill="#07C160" />
        <circle cx="23.5" cy="18.9" r="0.98" fill="#07C160" />
      </svg>
    );
  }

  if (kind === "mini_tt") {
    // Official Douyin / TikTok chromatic cyan + red + white eighth-note mark
    const notePath =
      "M19.8 7.4C20.65 9.15 22.35 10.35 24.35 10.55V13.75C22.58 13.65 20.98 13.02 19.75 12.02V18.85C19.75 22.32 16.92 25.1 13.42 25.1C9.92 25.1 7.1 22.28 7.1 18.8C7.1 15.32 9.92 12.5 13.42 12.5C13.84 12.5 14.24 12.55 14.64 12.63V15.92C14.26 15.77 13.85 15.68 13.42 15.68C11.7 15.68 10.3 17.08 10.3 18.8C10.3 20.52 11.7 21.92 13.42 21.92C15.16 21.92 16.58 20.56 16.58 18.8V7.4H19.8Z";
    return (
      <svg
        width={size}
        height={size}
        viewBox="0 0 32 32"
        fill="none"
        className={className}
        aria-hidden="true"
      >
        <rect x="2" y="2" width="28" height="28" rx="8" fill="#111117" />
        <g transform="translate(-1.05 -0.85)">
          <path d={notePath} fill="#25F4EE" />
        </g>
        <g transform="translate(1.05 0.95)">
          <path d={notePath} fill="#FE2C55" />
        </g>
        <path d={notePath} fill="#FFFFFF" />
      </svg>
    );
  }

  // Official Godot Engine iconic blue robot head emblem
  const gradId = `gc-godot-${uid}`;
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      className={className}
      aria-hidden="true"
    >
      <defs>
        <linearGradient id={gradId} x1="6" y1="4" x2="26" y2="29" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#5aa4da" />
          <stop offset="100%" stopColor="#3c7eb3" />
        </linearGradient>
      </defs>
      {/* Main robot cranium + top notches + side ears */}
      <path
        d="M13.6 4.4H18.4L19 7.5C20.2 7.8 21.3 8.3 22.25 9L24.75 7.25L27.5 10.7L25.4 12.95C25.85 13.9 26.15 14.95 26.25 16.05H28.3V19.65H26.2C25.7 24.45 21.35 27.6 16 27.6C10.65 27.6 6.3 24.45 5.8 19.65H3.7V16.05H5.75C5.85 14.95 6.15 13.9 6.6 12.95L4.5 10.7L7.25 7.25L9.75 9C10.7 8.3 11.8 7.8 13 7.5L13.6 4.4Z"
        fill={`url(#${gradId})`}
      />
      {/* White circular eyes */}
      <circle cx="11.3" cy="16.9" r="3.1" fill="#FFFFFF" />
      <circle cx="20.7" cy="16.9" r="3.1" fill="#FFFFFF" />
      {/* Blue pupils */}
      <circle cx="11.75" cy="17.0" r="1.5" fill="#2d638f" />
      <circle cx="20.25" cy="17.0" r="1.5" fill="#2d638f" />
      {/* Iconic center nose */}
      <rect x="14.95" y="16.1" width="2.1" height="3.9" rx="1.05" fill="#FFFFFF" />
      {/* Iconic white toothed smile strip */}
      <path
        d="M7.5 21.5H10.5V23.2H13.2V21.5H18.8V23.2H21.5V21.5H24.5V23.1C23.15 25.1 20.1 26.35 16 26.35C11.9 26.35 8.85 25.1 7.5 23.1V21.5Z"
        fill="#FFFFFF"
      />
    </svg>
  );
};
