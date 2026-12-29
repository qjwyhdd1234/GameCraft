import React, { useEffect, useRef, useState } from "react";
import * as THREE from "three";

export type JarvisOrbMode = "booting" | "idle" | "speaking" | "listening" | "awake" | "processing";

export interface JarvisHoloOrbProps {
  mode?: JarvisOrbMode;
  energy?: number; // 0..1 live audio energy (TTS speech or mic level)
  size?: number; // default 168; scales cleanly from 28px badge to 260px cinema hero
  interactive?: boolean;
  onClick?: () => void;
  className?: string;
  title?: string;
  ariaLabel?: string;
}

interface ModeProfile {
  spin: number;
  shellSpeed: number;
  pulseSpeed: number;
  coreIntensity: number;
  waveAmp: number;
  flareStrength: number;
  shockInterval: number;
  ringOuterDur: number;
  ringMidDur: number;
  ringInnerDur: number;
}

const MODE_PROFILES: Record<JarvisOrbMode, ModeProfile> = {
  booting: {
    spin: 1.55,
    shellSpeed: 1.85,
    pulseSpeed: 1.7,
    coreIntensity: 1.25,
    waveAmp: 0.11,
    flareStrength: 0.82,
    shockInterval: 0.95,
    ringOuterDur: 9,
    ringMidDur: 6,
    ringInnerDur: 4.2,
  },
  idle: {
    spin: 0.34,
    shellSpeed: 0.42,
    pulseSpeed: 0.55,
    coreIntensity: 0.88,
    waveAmp: 0.025,
    flareStrength: 0.34,
    shockInterval: 4.5,
    ringOuterDur: 34,
    ringMidDur: 24,
    ringInnerDur: 16,
  },
  speaking: {
    spin: 0.78,
    shellSpeed: 1.15,
    pulseSpeed: 1.45,
    coreIntensity: 1.32,
    waveAmp: 0.16,
    flareStrength: 0.76,
    shockInterval: 1.25,
    ringOuterDur: 15,
    ringMidDur: 10.5,
    ringInnerDur: 7.4,
  },
  listening: {
    spin: 0.56,
    shellSpeed: 0.78,
    pulseSpeed: 0.95,
    coreIntensity: 1.08,
    waveAmp: 0.11,
    flareStrength: 0.52,
    shockInterval: 1.85,
    ringOuterDur: 20,
    ringMidDur: 13.5,
    ringInnerDur: 9.2,
  },
  awake: {
    spin: 1.18,
    shellSpeed: 1.52,
    pulseSpeed: 1.65,
    coreIntensity: 1.42,
    waveAmp: 0.15,
    flareStrength: 0.92,
    shockInterval: 0.9,
    ringOuterDur: 11,
    ringMidDur: 7.5,
    ringInnerDur: 5.2,
  },
  processing: {
    spin: 1.35,
    shellSpeed: 1.62,
    pulseSpeed: 1.55,
    coreIntensity: 1.16,
    waveAmp: 0.1,
    flareStrength: 0.65,
    shockInterval: 1.3,
    ringOuterDur: 10,
    ringMidDur: 6.8,
    ringInnerDur: 4.8,
  },
};

const DEFAULT_ARIA_LABELS: Record<JarvisOrbMode, string> = {
  booting: "J.A.R.V.I.S. 正在点火校准全息矩阵",
  idle: "J.A.R.V.I.S. 全息核心待命中",
  speaking: "J.A.R.V.I.S. 正在语音播报",
  listening: "J.A.R.V.I.S. 正在实时倾听",
  awake: "J.A.R.V.I.S. 全息核心已唤醒",
  processing: "J.A.R.V.I.S. 正在解析指令",
};

const STYLE_TAG_ID = "jarvis-holo-orb-cinema-keyframes";

const HOLO_CSS = `
@keyframes jarvisCinemaRingCW {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
@keyframes jarvisCinemaRingCCW {
  from { transform: rotate(360deg); }
  to { transform: rotate(0deg); }
}
@keyframes jarvisCinemaBootLock {
  0% { opacity: 0; transform: scale(0.76) rotate(-28deg); }
  62% { opacity: 0.96; transform: scale(1.03) rotate(4deg); }
  100% { opacity: 1; transform: scale(1) rotate(0deg); }
}
@keyframes jarvisCinemaBaseBreath {
  0%, 100% { opacity: 0.45; transform: scaleX(0.95); }
  50% { opacity: 0.85; transform: scaleX(1.06); }
}
.jarvis-orb-wrap {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  border: 0;
  padding: 0;
  margin: 0;
  background: transparent;
  overflow: visible;
  user-select: none;
  -webkit-tap-highlight-color: transparent;
}
.jarvis-orb-wrap.is-interactive {
  cursor: pointer;
}
.jarvis-orb-wrap.is-interactive:focus-visible {
  outline: 2px solid rgba(255, 186, 73, 0.85);
  outline-offset: 6px;
  border-radius: 999px;
}
.jarvis-orb-svg {
  position: absolute;
  inset: -4%;
  width: 108%;
  height: 108%;
  pointer-events: none;
  overflow: visible;
  z-index: 3;
}
.jarvis-orb-svg-lock {
  transform-origin: 100px 100px;
}
.jarvis-orb-wrap[data-mode="booting"] .jarvis-orb-svg-lock {
  animation: jarvisCinemaBootLock 920ms cubic-bezier(0.22, 1, 0.36, 1) forwards;
}
.jarvis-orb-ring-cw {
  transform-origin: 100px 100px;
  animation: jarvisCinemaRingCW var(--j-dur, 24s) linear infinite;
}
.jarvis-orb-ring-ccw {
  transform-origin: 100px 100px;
  animation: jarvisCinemaRingCCW var(--j-dur, 18s) linear infinite;
}
.jarvis-orb-projector-base {
  position: absolute;
  left: 12%;
  right: 12%;
  bottom: -10%;
  height: 18%;
  border-radius: 999px;
  pointer-events: none;
  z-index: 0;
  background: radial-gradient(
    ellipse at 50% 50%,
    rgba(255, 168, 42, 0.42) 0%,
    rgba(255, 98, 0, 0.16) 48%,
    rgba(255, 72, 0, 0) 76%
  );
  filter: blur(8px);
  animation: jarvisCinemaBaseBreath 3.4s ease-in-out infinite;
}
@media (prefers-reduced-motion: reduce) {
  .jarvis-orb-ring-cw,
  .jarvis-orb-ring-ccw,
  .jarvis-orb-svg-lock,
  .jarvis-orb-projector-base {
    animation: none !important;
  }
}
`;

function ensureStylesInjected(): void {
  if (typeof document === "undefined") return;
  if (document.getElementById(STYLE_TAG_ID)) return;
  const style = document.createElement("style");
  style.id = STYLE_TAG_ID;
  style.textContent = HOLO_CSS;
  document.head.appendChild(style);
}

// Deterministic PRNG so the sculpted J.A.R.V.I.S. holographic lattice is crisp and balanced every launch.
function mulberry32(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// ============================================================================
// GLSL Shaders — Animal Logic / Avengers: Age of Ultron J.A.R.V.I.S. Aesthetic
// ============================================================================

// 1. Incandescent Volumetric Plasma Core
const CORE_VERT = /* glsl */ `
  uniform float uTime;
  uniform float uEnergy;
  uniform float uReveal;
  varying vec3 vNormal;
  varying vec3 vViewDir;
  varying vec3 vLocalPos;

  void main() {
    float wave =
      sin(position.x * 6.5 + uTime * 2.4) *
      cos(position.y * 6.5 - uTime * 2.0) *
      sin(position.z * 6.5 + uTime * 1.7);
    float radialBoost = 1.0 + wave * (0.022 + uEnergy * 0.085) + uEnergy * 0.075;
    vec3 displaced = position * radialBoost * mix(0.25, 1.0, uReveal);
    vLocalPos = displaced;
    vec4 mvPos = modelViewMatrix * vec4(displaced, 1.0);
    vNormal = normalize(normalMatrix * normal);
    vViewDir = normalize(-mvPos.xyz);
    gl_Position = projectionMatrix * mvPos;
  }
`;

const CORE_FRAG = /* glsl */ `
  uniform float uTime;
  uniform float uEnergy;
  uniform float uIntensity;
  varying vec3 vNormal;
  varying vec3 vViewDir;
  varying vec3 vLocalPos;

  float plasmaNoise(vec3 p) {
    float n = 0.0;
    n += sin(p.x * 7.2 + uTime * 1.9) * cos(p.y * 6.8 - uTime * 1.5);
    n += 0.55 * sin(p.y * 13.4 + p.z * 11.2 - uTime * 2.8);
    n += 0.35 * cos(p.z * 19.0 - p.x * 16.0 + uTime * 3.4);
    return n * 0.5 + 0.5;
  }

  void main() {
    float ndv = abs(dot(normalize(vNormal), normalize(vViewDir)));
    float centerGlow = pow(ndv, 1.15);
    float rim = pow(1.0 - ndv, 2.35);
    float turb = plasmaNoise(vLocalPos * 2.2);

    vec3 deepEmber = vec3(0.95, 0.24, 0.0);
    vec3 vividAmber = vec3(1.0, 0.58, 0.05);
    vec3 moltenGold = vec3(1.0, 0.85, 0.38);
    vec3 whiteHot = vec3(1.0, 0.97, 0.86);

    vec3 col = mix(deepEmber, vividAmber, clamp(turb * 0.85 + 0.25, 0.0, 1.0));
    col = mix(col, moltenGold, clamp(centerGlow * 0.85 + uEnergy * 0.25, 0.0, 1.0));
    col = mix(col, whiteHot, pow(centerGlow, 2.6) * (0.65 + uEnergy * 0.45));
    col += vividAmber * rim * (0.95 + uEnergy * 0.75);

    float alpha = (centerGlow * 0.72 + rim * 0.58) * (0.62 + turb * 0.38) * uIntensity;
    gl_FragColor = vec4(col * (0.9 + uEnergy * 0.55), clamp(alpha, 0.0, 0.95));
  }
`;

// 2. Multi-Shell Spherical Data-Platter Arc Ribbons (Signature Age of Ultron J.A.R.V.I.S. Look)
const RIBBON_VERT = /* glsl */ `
  attribute float aSeed;
  attribute float aTrackKind;
  attribute float aShellFactor;

  uniform float uTime;
  uniform float uEnergy;
  uniform float uReveal;
  uniform float uWaveAmp;

  varying vec2 vUv;
  varying float vSeed;
  varying float vTrackKind;
  varying float vFresnel;
  varying float vDepth;

  void main() {
    vUv = uv;
    vSeed = aSeed;
    vTrackKind = aTrackKind;

    float shellReveal = smoothstep(aShellFactor * 0.35, aShellFactor * 0.35 + 0.65, uReveal);
    float ripple = sin(position.y * 5.2 + uTime * 4.2 + aSeed * 12.0) * uWaveAmp * (0.25 + uEnergy);
    float expand = (1.0 + uEnergy * (0.045 + aShellFactor * 0.075) + ripple) * mix(0.32, 1.0, shellReveal);
    vec3 pos = position * expand;

    vec4 mvPos = modelViewMatrix * vec4(pos, 1.0);
    vec3 n = normalize(normalMatrix * normalize(position));
    vec3 v = normalize(-mvPos.xyz);
    vFresnel = 1.0 - abs(dot(n, v));
    vDepth = clamp((-mvPos.z - 2.2) / 2.8, 0.0, 1.0);
    gl_Position = projectionMatrix * mvPos;
  }
`;

const RIBBON_FRAG = /* glsl */ `
  uniform float uTime;
  uniform float uEnergy;
  uniform float uPulseSpeed;
  uniform float uShellOpacity;

  varying vec2 vUv;
  varying float vSeed;
  varying float vTrackKind;
  varying float vFresnel;
  varying float vDepth;

  void main() {
    float dir = vSeed > 0.5 ? 1.0 : -1.0;
    float scroll = vUv.x * mix(7.0, 22.0, fract(vSeed * 13.7)) - uTime * uPulseSpeed * dir * (0.35 + fract(vSeed * 5.3) * 0.65);

    // Segmented data-platter / tape blocks
    float seg = fract(scroll);
    float gap = mix(0.14, 0.34, fract(vSeed * 29.1));
    float blockMask = smoothstep(gap, gap + 0.04, seg) * (1.0 - smoothstep(0.94, 0.985, seg));

    // Fine barcode sub-ticks inside thick data tracks
    float microTicks = smoothstep(0.32, 0.45, fract(scroll * 4.0 + vSeed * 3.0));
    float edgeRail = smoothstep(0.34, 0.47, abs(vUv.y - 0.5));
    float centerTrack = 1.0 - smoothstep(0.0, 0.22, abs(vUv.y - 0.5));

    // Smooth ends of each curved ribbon segment
    float endFade = smoothstep(0.0, 0.07, vUv.x) * (1.0 - smoothstep(0.93, 1.0, vUv.x));
    float vFade = 1.0 - smoothstep(0.42, 0.50, abs(vUv.y - 0.5));

    // Hot traveling synaptic data packet
    float packetPos = fract(vUv.x * 2.0 - uTime * (0.55 + uEnergy * 0.85) * dir + vSeed * 9.0);
    float packet = exp(-pow((packetPos - 0.5) * 9.0, 2.0));

    float pattern = 0.0;
    if (vTrackKind < 0.35) {
      // Razor-sharp bright filament track + intense traveling pulse
      pattern = centerTrack * (0.52 + 0.48 * blockMask) + packet * 0.95;
    } else if (vTrackKind < 0.72) {
      // Segmented Stark-tech data platter blocks with glowing edge rails
      pattern = blockMask * (0.45 + 0.35 * microTicks) + edgeRail * 0.58 + packet * 0.72;
    } else {
      // Translucent fiery amber telemetry band with fine scan notches
      pattern = (0.28 + 0.55 * blockMask * microTicks) + edgeRail * 0.42 + packet * 0.65;
    }

    vec3 deepOrange = vec3(0.95, 0.27, 0.0);
    vec3 starkAmber = vec3(1.0, 0.56, 0.05);
    vec3 brightGold = vec3(1.0, 0.84, 0.35);
    vec3 whiteGold = vec3(1.0, 0.97, 0.85);

    vec3 col = mix(deepOrange, starkAmber, clamp(0.35 + (1.0 - vFresnel) * 0.65, 0.0, 1.0));
    col = mix(col, brightGold, clamp(edgeRail * 0.6 + centerTrack * 0.45 + uEnergy * 0.3, 0.0, 1.0));
    col = mix(col, whiteGold, clamp(packet * (0.75 + uEnergy * 0.45), 0.0, 1.0));

    float frontBoost = mix(1.15, 0.48, vDepth);
    float alpha = pattern * endFade * vFade * uShellOpacity * frontBoost * (0.76 + uEnergy * 0.55);
    if (alpha < 0.01) discard;
    gl_FragColor = vec4(col * (0.95 + uEnergy * 0.42), clamp(alpha, 0.0, 0.95));
  }
`;

// 3. Angular 3D Circuit-Tree Neural Conduits
const CONDUIT_VERT = /* glsl */ `
  attribute float aProgress;
  attribute float aSeed;

  uniform float uTime;
  uniform float uEnergy;
  uniform float uReveal;

  varying float vProgress;
  varying float vSeed;

  void main() {
    vProgress = aProgress;
    vSeed = aSeed;
    float revealScale = mix(0.28, 1.0, smoothstep(0.05, 0.85, uReveal));
    vec3 pos = position * revealScale * (1.0 + uEnergy * 0.06 * aProgress);
    gl_Position = projectionMatrix * modelViewMatrix * vec4(pos, 1.0);
  }
`;

const CONDUIT_FRAG = /* glsl */ `
  uniform float uTime;
  uniform float uEnergy;
  uniform float uPulseSpeed;

  varying float vProgress;
  varying float vSeed;

  void main() {
    float wave = fract(vProgress * 1.4 - uTime * (0.38 * uPulseSpeed + uEnergy * 0.65) + vSeed * 7.0);
    float pulse = exp(-pow((wave - 0.5) * 8.5, 2.0));
    float secondPulse = exp(-pow((fract(wave + 0.5) - 0.5) * 11.0, 2.0)) * 0.55;

    vec3 baseCol = vec3(0.86, 0.30, 0.02);
    vec3 goldCol = vec3(1.0, 0.78, 0.26);
    vec3 hotCol = vec3(1.0, 0.96, 0.84);

    float p = clamp(pulse + secondPulse, 0.0, 1.0);
    vec3 col = mix(baseCol, goldCol, clamp(0.35 + p * 0.65, 0.0, 1.0));
    col = mix(col, hotCol, pow(p, 2.0) * (0.75 + uEnergy * 0.4));

    float alpha = (0.14 + p * (0.58 + uEnergy * 0.36)) * (1.0 - vProgress * 0.22);
    gl_FragColor = vec4(col, clamp(alpha, 0.0, 0.92));
  }
`;

// 4. 2,800-Particle Swirling Golden-Amber Micro-Data Cloud
const PARTICLE_VERT = /* glsl */ `
  attribute float aSize;
  attribute float aSeed;
  attribute float aLayer; // 0 = core plasma, 1 = orbital belts, 2 = outer sparks

  uniform float uTime;
  uniform float uEnergy;
  uniform float uReveal;
  uniform float uPixelRatio;
  uniform float uWaveAmp;

  varying float vSeed;
  varying float vLayer;
  varying float vTwinkle;

  void main() {
    vSeed = aSeed;
    vLayer = aLayer;

    float r = length(position);
    float theta = acos(clamp(position.y / max(r, 0.0001), -1.0, 1.0));
    float phi = atan(position.z, position.x);

    // Acoustic 3D spherical harmonic ripple when speaking/listening
    float harmonic =
      sin(theta * 4.0 + uTime * 5.2 + aSeed * 6.28) *
      cos(phi * 3.0 - uTime * 3.6);
    float radialDisp = harmonic * uWaveAmp * (0.28 + uEnergy * 1.15) * (0.4 + aLayer * 0.55);

    // Gentle orbital drift per particle
    float driftAngle = uTime * (0.14 + (1.0 - aLayer * 0.35) * 0.22) * (aSeed > 0.5 ? 1.0 : -1.0);
    float c = cos(driftAngle);
    float s = sin(driftAngle);
    vec3 p = vec3(position.x * c - position.z * s, position.y, position.x * s + position.z * c);

    float layerReveal = smoothstep(aLayer * 0.22, aLayer * 0.22 + 0.65, uReveal);
    p *= (1.0 + radialDisp + uEnergy * 0.055 * aLayer) * mix(0.25, 1.0, layerReveal);

    vTwinkle = 0.55 + 0.45 * sin(uTime * (2.5 + aSeed * 5.5) + aSeed * 41.0);
    vec4 mvPos = modelViewMatrix * vec4(p, 1.0);
    float distAtten = 28.0 / max(-mvPos.z, 0.6);
    gl_PointSize = clamp(aSize * distAtten * uPixelRatio * (0.82 + vTwinkle * 0.36 + uEnergy * 0.35), 1.2, 22.0);
    gl_Position = projectionMatrix * mvPos;
  }
`;

const PARTICLE_FRAG = /* glsl */ `
  uniform float uEnergy;

  varying float vSeed;
  varying float vLayer;
  varying float vTwinkle;

  void main() {
    vec2 uv = gl_PointCoord - 0.5;
    float d = length(uv) * 2.0;
    if (d > 1.0) discard;

    float core = exp(-d * d * 7.5);
    float halo = exp(-d * d * 2.2) * 0.48;
    float glow = core + halo;

    vec3 deepOrange = vec3(0.98, 0.34, 0.02);
    vec3 warmAmber = vec3(1.0, 0.68, 0.14);
    vec3 hotWhiteGold = vec3(1.0, 0.96, 0.82);

    vec3 col = mix(deepOrange, warmAmber, clamp(0.35 + vSeed * 0.65, 0.0, 1.0));
    col = mix(col, hotWhiteGold, clamp(core * (vLayer < 0.5 ? 0.95 : 0.55 + uEnergy * 0.4), 0.0, 1.0));

    float layerAlpha = vLayer < 0.5 ? 0.92 : (vLayer < 1.5 ? 0.78 : 0.52);
    float alpha = glow * layerAlpha * (0.58 + vTwinkle * 0.42) * (0.82 + uEnergy * 0.48);
    gl_FragColor = vec4(col, clamp(alpha, 0.0, 0.98));
  }
`;

// 5. 3D Audio-Reactive Exterior Equalizer Ring (96 radial bars around tilted equatorial disc)
const EQ_VERT = /* glsl */ `
  attribute float aAngle;
  attribute float aIsOuter;
  attribute float aSeed;

  uniform float uTime;
  uniform float uEnergy;
  uniform float uReveal;

  varying float vLevel;
  varying float vOuter;

  void main() {
    float waveA = abs(sin(aAngle * 6.0 + uTime * 4.8 + aSeed * 3.0));
    float waveB = abs(cos(aAngle * 13.0 - uTime * 7.4));
    float waveC = 0.5 + 0.5 * sin(aAngle * 3.0 - uTime * 2.3);
    float level = (waveA * 0.5 + waveB * 0.32 + waveC * 0.18);
    float amp = (0.018 + uEnergy * 0.22) * (0.35 + level * 0.95);

    vLevel = level;
    vOuter = aIsOuter;

    vec2 dir = normalize(position.xy);
    float baseR = length(position.xy);
    float targetR = (baseR + aIsOuter * amp) * mix(0.45, 1.0, smoothstep(0.25, 0.95, uReveal));
    vec3 pos = vec3(dir * targetR, position.z);
    gl_Position = projectionMatrix * modelViewMatrix * vec4(pos, 1.0);
  }
`;

const EQ_FRAG = /* glsl */ `
  uniform float uEnergy;

  varying float vLevel;
  varying float vOuter;

  void main() {
    vec3 orange = vec3(1.0, 0.42, 0.02);
    vec3 gold = vec3(1.0, 0.85, 0.36);
    vec3 whiteGold = vec3(1.0, 0.97, 0.86);

    vec3 col = mix(orange, gold, clamp(vLevel * 0.75 + vOuter * 0.25, 0.0, 1.0));
    col = mix(col, whiteGold, vOuter * uEnergy * vLevel * 0.85);
    float alpha = (0.28 + uEnergy * 0.62) * (0.45 + vLevel * 0.55) * mix(0.55, 1.0, vOuter);
    gl_FragColor = vec4(col, clamp(alpha, 0.0, 0.95));
  }
`;

// 6. Procedural Polar-Coordinate 3D Stark HUD Optical Discs
const HUD_DISC_VERT = /* glsl */ `
  varying vec2 vPos;
  void main() {
    vPos = position.xy;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

const HUD_DISC_FRAG = /* glsl */ `
  uniform float uTime;
  uniform float uEnergy;
  uniform float uInnerR;
  uniform float uOuterR;
  uniform float uVariant;
  uniform float uReveal;

  varying vec2 vPos;

  void main() {
    float r = length(vPos);
    float nr = (r - uInnerR) / max(uOuterR - uInnerR, 0.001);
    if (nr < 0.0 || nr > 1.0) discard;

    float ang = atan(vPos.y, vPos.x); // -PI..PI
    float normAng = (ang + 3.14159265) / 6.2831853; // 0..1
    float dir = uVariant > 0.5 ? 1.0 : -1.0;

    // Razor-sharp concentric hairline tracks
    float lineOuter = exp(-pow((nr - 0.88) * 58.0, 2.0));
    float lineMid = exp(-pow((nr - 0.52) * 64.0, 2.0));
    float lineInner = exp(-pow((nr - 0.16) * 58.0, 2.0));

    // 72 micro degree ticks
    float tickAng = fract((normAng + uTime * 0.015 * dir) * 72.0);
    float tick = smoothstep(0.18, 0.02, abs(tickAng - 0.5)) * smoothstep(0.52, 0.58, nr) * (1.0 - smoothstep(0.80, 0.86, nr));

    // Segmented caliper arcs (3 big Stark HUD arcs)
    float arcAng = fract((normAng - uTime * 0.045 * dir) * 3.0);
    float caliper = smoothstep(0.08, 0.11, arcAng) * (1.0 - smoothstep(0.58, 0.61, arcAng));
    float caliperBand = caliper * exp(-pow((nr - 0.34) * 20.0, 2.0));

    // Sweeping optical scanner highlight
    float sweep = pow(max(0.0, cos(ang - uTime * 1.4 * dir)), 14.0) * smoothstep(0.1, 0.9, nr);

    float intensity =
      lineOuter * 0.55 +
      lineMid * 0.35 * (0.4 + 0.6 * caliper) +
      lineInner * 0.45 +
      tick * 0.65 +
      caliperBand * (0.68 + uEnergy * 0.55) +
      sweep * (0.55 + uEnergy * 0.6);

    vec3 ember = vec3(0.98, 0.38, 0.02);
    vec3 gold = vec3(1.0, 0.82, 0.32);
    vec3 whiteGold = vec3(1.0, 0.96, 0.84);

    vec3 col = mix(ember, gold, clamp(lineOuter + caliperBand * 0.7 + tick * 0.4, 0.0, 1.0));
    col = mix(col, whiteGold, clamp(sweep * 0.85, 0.0, 1.0));

    float alpha = intensity * uReveal * (0.42 + uEnergy * 0.42);
    if (alpha < 0.01) discard;
    gl_FragColor = vec4(col, clamp(alpha, 0.0, 0.92));
  }
`;

// 7. Volumetric Atmospheric Glow + Cinema Anamorphic Gold Lens Flare
const AURA_VERT = /* glsl */ `
  varying vec2 vUv;
  void main() {
    vUv = uv * 2.0 - 1.0;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
  }
`;

const AURA_FRAG = /* glsl */ `
  uniform float uTime;
  uniform float uEnergy;
  uniform float uFlare;
  uniform float uReveal;

  varying vec2 vUv;

  void main() {
    float d = length(vUv);
    if (d > 1.0) discard;

    // Multi-stop volumetric amber halo
    float coreBloom = exp(-d * d * 5.2);
    float outerAura = exp(-d * d * 2.1) * 0.52;

    // Subtle Marvel cinema horizontal anamorphic orange-gold streak
    float streakX = exp(-abs(vUv.x) * 2.6);
    float streakY = exp(-abs(vUv.y) * 24.0);
    float streakWideY = exp(-abs(vUv.y) * 8.5) * 0.25;
    float anamorphic = (streakY + streakWideY) * streakX * uFlare * (0.42 + uEnergy * 0.85);

    // Subtle secondary tilted optical glint
    vec2 rotUv = vec2(vUv.x * 0.866 - vUv.y * 0.5, vUv.x * 0.5 + vUv.y * 0.866);
    float secGlint = exp(-abs(rotUv.y) * 28.0) * exp(-abs(rotUv.x) * 4.4) * uFlare * 0.35;

    float breath = 0.92 + 0.08 * sin(uTime * 2.2);

    vec3 deepAmber = vec3(0.94, 0.26, 0.0);
    vec3 warmGold = vec3(1.0, 0.64, 0.10);
    vec3 hotCore = vec3(1.0, 0.93, 0.72);

    vec3 col = deepAmber * outerAura + warmGold * (coreBloom * 0.85 + anamorphic + secGlint);
    col += hotCore * (pow(coreBloom, 2.4) * 0.55 + streakY * streakX * uFlare * 0.45);

    float edgeMask = 1.0 - smoothstep(0.75, 1.0, d);
    float alpha = (outerAura + coreBloom * 0.62 + anamorphic * 0.85 + secGlint) * edgeMask * breath * uReveal * (0.56 + uEnergy * 0.32);
    gl_FragColor = vec4(col, clamp(alpha, 0.0, 0.88));
  }
`;

// ============================================================================
// Procedural 3D Geometry Builders (Batched — Ultra-Low Draw Calls, 60fps)
// ============================================================================

function buildSphericalRibbonShell(opts: {
  radius: number;
  count: number;
  shellFactor: number;
  seedOffset: number;
  widthMin: number;
  widthMax: number;
  arcMin: number;
  arcMax: number;
}): THREE.BufferGeometry {
  const { radius, count, shellFactor, seedOffset, widthMin, widthMax, arcMin, arcMax } = opts;
  const rng = mulberry32(seedOffset);
  const segsPerRibbon = 18;

  const positions: number[] = [];
  const uvs: number[] = [];
  const seeds: number[] = [];
  const kinds: number[] = [];
  const shells: number[] = [];
  const indices: number[] = [];

  let vOffset = 0;

  for (let i = 0; i < count; i++) {
    // Distribute across latitudes with richer density near equatorial & mid-latitude belts
    const uLat = rng() * 2 - 1;
    const lat = Math.asin(Math.max(-0.92, Math.min(0.92, uLat * 0.92)));
    const startLon = rng() * Math.PI * 2;
    const arcLen = arcMin + rng() * (arcMax - arcMin);
    const halfBand = (widthMin + rng() * (widthMax - widthMin)) * 0.5;
    const rJitter = radius * (0.97 + rng() * 0.06);
    const seed = rng();
    const kind = rng();

    // Slight per-ribbon orbital inclination for rich overlapping Stark data platters
    const tiltX = (rng() - 0.5) * 0.42;
    const tiltZ = (rng() - 0.5) * 0.42;
    const cx = Math.cos(tiltX);
    const sx = Math.sin(tiltX);
    const cz = Math.cos(tiltZ);
    const sz = Math.sin(tiltZ);

    const projectPt = (lon: number, phiLat: number) => {
      const cosLat = Math.cos(phiLat);
      const x0 = rJitter * cosLat * Math.cos(lon);
      const y0 = rJitter * Math.sin(phiLat);
      const z0 = rJitter * cosLat * Math.sin(lon);
      // Rotate around X then Z
      const y1 = y0 * cx - z0 * sx;
      const z1 = y0 * sx + z0 * cx;
      const x2 = x0 * cz - y1 * sz;
      const y2 = x0 * sz + y1 * cz;
      return [x2, y2, z1] as const;
    };

    for (let s = 0; s <= segsPerRibbon; s++) {
      const u = s / segsPerRibbon;
      const lon = startLon + u * arcLen;
      const pTop = projectPt(lon, lat + halfBand);
      const pBot = projectPt(lon, lat - halfBand);

      positions.push(pTop[0], pTop[1], pTop[2], pBot[0], pBot[1], pBot[2]);
      uvs.push(u, 1, u, 0);
      seeds.push(seed, seed);
      kinds.push(kind, kind);
      shells.push(shellFactor, shellFactor);

      if (s < segsPerRibbon) {
        const a = vOffset + s * 2;
        const b = a + 1;
        const c = a + 2;
        const d = a + 3;
        indices.push(a, b, c, b, d, c);
      }
    }
    vOffset += (segsPerRibbon + 1) * 2;
  }

  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  geo.setAttribute("uv", new THREE.Float32BufferAttribute(uvs, 2));
  geo.setAttribute("aSeed", new THREE.Float32BufferAttribute(seeds, 1));
  geo.setAttribute("aTrackKind", new THREE.Float32BufferAttribute(kinds, 1));
  geo.setAttribute("aShellFactor", new THREE.Float32BufferAttribute(shells, 1));
  geo.setIndex(indices);
  return geo;
}

function buildAngularCircuitConduits(): THREE.BufferGeometry {
  const rng = mulberry32(42091);
  const positions: number[] = [];
  const progress: number[] = [];
  const seeds: number[] = [];

  const toCartesian = (r: number, lat: number, lon: number) => {
    const cl = Math.cos(lat);
    return [r * cl * Math.cos(lon), r * Math.sin(lat), r * cl * Math.sin(lon)] as const;
  };

  // 115 angular stepped circuit branches radiating from inner core to outer shells
  const branchCount = 115;
  for (let b = 0; b < branchCount; b++) {
    let r = 0.34 + rng() * 0.14;
    let lat = (rng() - 0.5) * Math.PI * 0.88;
    let lon = rng() * Math.PI * 2;
    const seed = rng();
    const steps = 4 + Math.floor(rng() * 3);

    for (let st = 0; st < steps; st++) {
      const p0 = toCartesian(r, lat, lon);
      const prog0 = st / steps;
      const moveType = st % 3;
      if (moveType === 0) {
        // Radial jump outward
        r = Math.min(1.14, r + 0.12 + rng() * 0.16);
      } else if (moveType === 1) {
        // Sharp longitudinal elbow
        lon += (rng() > 0.5 ? 1 : -1) * (0.18 + rng() * 0.36);
      } else {
        // Sharp latitudinal step
        lat = Math.max(-1.35, Math.min(1.35, lat + (rng() - 0.5) * 0.42));
      }
      const p1 = toCartesian(r, lat, lon);
      const prog1 = (st + 1) / steps;

      positions.push(p0[0], p0[1], p0[2], p1[0], p1[1], p1[2]);
      progress.push(prog0, prog1);
      seeds.push(seed, seed);
    }
  }

  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  geo.setAttribute("aProgress", new THREE.Float32BufferAttribute(progress, 1));
  geo.setAttribute("aSeed", new THREE.Float32BufferAttribute(seeds, 1));
  return geo;
}

function buildParticleCloud(totalCount = 2600): THREE.BufferGeometry {
  const rng = mulberry32(99173);
  const positions = new Float32Array(totalCount * 3);
  const sizes = new Float32Array(totalCount);
  const seeds = new Float32Array(totalCount);
  const layers = new Float32Array(totalCount);

  for (let i = 0; i < totalCount; i++) {
    let r = 0;
    let lat = 0;
    let lon = rng() * Math.PI * 2;
    let layer = 1;
    let sz = 1.0;

    if (i < 600) {
      // Layer 0: Dense blazing core plasma swarm
      layer = 0;
      r = 0.22 + Math.pow(rng(), 0.72) * 0.38;
      lat = Math.asin(rng() * 2 - 1);
      sz = 0.75 + rng() * 1.45;
    } else if (i < 2050) {
      // Layer 1: Clustered orbital data belts (resembling swirling Stark holographic data streams)
      layer = 1;
      const bandChoice = Math.floor(rng() * 6);
      const bandRadii = [0.60, 0.74, 0.88, 0.98, 1.08, 1.17];
      r = bandRadii[bandChoice] + (rng() - 0.5) * 0.055;
      // Concentrate gently toward band planes with organic spread
      const u = (rng() + rng() - 1.0) * 0.94;
      lat = Math.asin(Math.max(-0.95, Math.min(0.95, u)));
      sz = 0.55 + rng() * 1.3;
    } else {
      // Layer 2: Outer floating holographic ember stardust
      layer = 2;
      r = 1.14 + rng() * 0.36;
      lat = Math.asin(rng() * 2 - 1);
      sz = 0.45 + rng() * 1.05;
    }

    const cl = Math.cos(lat);
    positions[i * 3] = r * cl * Math.cos(lon);
    positions[i * 3 + 1] = r * Math.sin(lat);
    positions[i * 3 + 2] = r * cl * Math.sin(lon);
    sizes[i] = sz;
    seeds[i] = rng();
    layers[i] = layer;
  }

  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  geo.setAttribute("aSize", new THREE.BufferAttribute(sizes, 1));
  geo.setAttribute("aSeed", new THREE.BufferAttribute(seeds, 1));
  geo.setAttribute("aLayer", new THREE.BufferAttribute(layers, 1));
  return geo;
}

function buildAudioEqualizerRing(barCount = 96, baseRadius = 1.24): THREE.BufferGeometry {
  const rng = mulberry32(7731);
  const positions: number[] = [];
  const angles: number[] = [];
  const isOuter: number[] = [];
  const seeds: number[] = [];
  const indices: number[] = [];

  const halfThickness = 0.011;
  const baseLen = 0.048;

  for (let i = 0; i < barCount; i++) {
    const angle = (i / barCount) * Math.PI * 2;
    const ca = Math.cos(angle);
    const sa = Math.sin(angle);
    const tx = -sa * halfThickness;
    const ty = ca * halfThickness;
    const seed = rng();

    const rIn = baseRadius;
    const rOut = baseRadius + baseLen;

    const x0 = ca * rIn - tx;
    const y0 = sa * rIn - ty;
    const x1 = ca * rIn + tx;
    const y1 = sa * rIn + ty;
    const x2 = ca * rOut - tx;
    const y2 = sa * rOut - ty;
    const x3 = ca * rOut + tx;
    const y3 = sa * rOut + ty;

    const baseIdx = i * 4;
    positions.push(x0, y0, 0, x1, y1, 0, x2, y2, 0, x3, y3, 0);
    angles.push(angle, angle, angle, angle);
    isOuter.push(0, 0, 1, 1);
    seeds.push(seed, seed, seed, seed);
    indices.push(baseIdx, baseIdx + 1, baseIdx + 2, baseIdx + 1, baseIdx + 3, baseIdx + 2);
  }

  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  geo.setAttribute("aAngle", new THREE.Float32BufferAttribute(angles, 1));
  geo.setAttribute("aIsOuter", new THREE.Float32BufferAttribute(isOuter, 1));
  geo.setAttribute("aSeed", new THREE.Float32BufferAttribute(seeds, 1));
  geo.setIndex(indices);
  return geo;
}

// ============================================================================
// High-Craft Canvas2D Fallback (for tiny <=48px icons or non-WebGL environments)
// ============================================================================

interface FallbackRibbon {
  r: number;
  tilt: number;
  rotY: number;
  speed: number;
  arcStart: number;
  arcLen: number;
  width: number;
  hot: number;
}

const FALLBACK_RIBBONS: FallbackRibbon[] = (() => {
  const rng = mulberry32(31415);
  return Array.from({ length: 26 }, (_, i) => ({
    r: 0.44 + (i / 26) * 0.56,
    tilt: (rng() - 0.5) * 1.45,
    rotY: rng() * Math.PI * 2,
    speed: (rng() > 0.5 ? 1 : -1) * (0.45 + rng() * 1.15),
    arcStart: rng() * Math.PI * 2,
    arcLen: 0.55 + rng() * 1.65,
    width: 0.9 + rng() * 2.1,
    hot: rng(),
  }));
})();

const FALLBACK_SPARKS = (() => {
  const rng = mulberry32(27182);
  return Array.from({ length: 72 }, () => ({
    r: 0.16 + rng() * 0.88,
    a: rng() * Math.PI * 2,
    b: (rng() - 0.5) * Math.PI,
    sp: (rng() > 0.5 ? 1 : -1) * (0.25 + rng() * 0.85),
    sz: 0.7 + rng() * 1.6,
  }));
})();

function renderCanvas2DFallback(
  ctx: CanvasRenderingContext2D,
  size: number,
  t: number,
  energy: number,
  profile: ModeProfile
): void {
  ctx.clearRect(0, 0, size, size);
  const cx = size * 0.5;
  const cy = size * 0.5;
  const maxR = size * 0.42;

  ctx.save();
  ctx.globalCompositeOperation = "lighter";

  // Volumetric amber aura
  const aura = ctx.createRadialGradient(cx, cy, maxR * 0.05, cx, cy, maxR * 1.18);
  aura.addColorStop(0, `rgba(255, 246, 212, ${0.72 + energy * 0.22})`);
  aura.addColorStop(0.24, `rgba(255, 174, 42, ${0.52 + energy * 0.25})`);
  aura.addColorStop(0.58, `rgba(244, 92, 0, ${0.22 + energy * 0.16})`);
  aura.addColorStop(1, "rgba(220, 48, 0, 0)");
  ctx.fillStyle = aura;
  ctx.beginPath();
  ctx.arc(cx, cy, maxR * 1.18, 0, Math.PI * 2);
  ctx.fill();

  // Horizontal anamorphic gold glint
  if (typeof ctx.createLinearGradient === "function" && typeof ctx.fillRect === "function") {
    const streak = ctx.createLinearGradient(cx - maxR * 1.1, cy, cx + maxR * 1.1, cy);
    streak.addColorStop(0, "rgba(255, 110, 0, 0)");
    streak.addColorStop(0.5, `rgba(255, 216, 120, ${(0.28 + energy * 0.35) * profile.flareStrength})`);
    streak.addColorStop(1, "rgba(255, 110, 0, 0)");
    ctx.fillStyle = streak;
    ctx.fillRect(cx - maxR * 1.1, cy - Math.max(1, size * 0.012), maxR * 2.2, Math.max(2, size * 0.024));
  }

  // Layered tilted 3D-foreshortened amber data-platter arcs
  const canTransformEllipse =
    typeof ctx.translate === "function" &&
    typeof ctx.rotate === "function" &&
    typeof ctx.ellipse === "function";

  for (let i = 0; i < FALLBACK_RIBBONS.length; i++) {
    const rb = FALLBACK_RIBBONS[i];
    const rx = maxR * rb.r * (1 + energy * 0.07);
    const ry = rx * (0.28 + 0.52 * Math.abs(Math.sin(rb.tilt + t * 0.28 * profile.spin)));
    const a0 = rb.arcStart + t * rb.speed * profile.shellSpeed;
    const rot = rb.tilt + Math.sin(t * 0.35 + i) * 0.18;
    const hot = 0.5 + 0.5 * Math.sin(t * 3.5 + i * 1.7);

    ctx.save();
    ctx.lineWidth = Math.max(0.7, rb.width * (size / 140));
    ctx.strokeStyle =
      rb.hot > 0.72
        ? `rgba(255, 224, 132, ${0.42 + hot * 0.42 + energy * 0.16})`
        : `rgba(255, 128, 16, ${0.32 + hot * 0.36 + energy * 0.18})`;
    ctx.beginPath();
    if (canTransformEllipse) {
      ctx.translate(cx, cy);
      ctx.rotate(rot);
      ctx.ellipse(0, 0, rx, ry, 0, a0, a0 + rb.arcLen);
    } else {
      const cr = Math.cos(rot);
      const sr = Math.sin(rot);
      const steps = 12;
      for (let s = 0; s <= steps; s++) {
        const ang = a0 + (rb.arcLen * s) / steps;
        const lx = Math.cos(ang) * rx;
        const ly = Math.sin(ang) * ry;
        const px = cx + lx * cr - ly * sr;
        const py = cy + lx * sr + ly * cr;
        if (s === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      }
    }
    ctx.stroke();
    ctx.restore();
  }

  // Sparkling spherical golden micro-data particles
  for (let i = 0; i < FALLBACK_SPARKS.length; i++) {
    const sp = FALLBACK_SPARKS[i];
    const ang = sp.a + t * sp.sp * profile.spin;
    const px = cx + Math.cos(ang) * Math.cos(sp.b) * maxR * sp.r * (1 + energy * 0.08);
    const py = cy + Math.sin(sp.b + Math.sin(ang) * 0.15) * maxR * sp.r;
    const tw = 0.45 + 0.55 * Math.sin(t * 4.2 + i * 2.1);
    ctx.fillStyle = `rgba(255, 232, 160, ${tw * (0.65 + energy * 0.35)})`;
    ctx.beginPath();
    ctx.arc(px, py, Math.max(0.6, sp.sz * (size / 160)), 0, Math.PI * 2);
    ctx.fill();
  }

  ctx.restore();
}

// Precompute 36 fine radial telemetry ticks for the precision outer optical HUD SVG reticle.
const HUD_TICKS = Array.from({ length: 36 }, (_, i) => {
  const angle = (i * Math.PI * 2) / 36 - Math.PI / 2;
  const major = i % 3 === 0;
  const r1 = major ? 89.5 : 92.2;
  const r2 = 96.5;
  return {
    key: i,
    major,
    x1: (100 + Math.cos(angle) * r1).toFixed(2),
    y1: (100 + Math.sin(angle) * r1).toFixed(2),
    x2: (100 + Math.cos(angle) * r2).toFixed(2),
    y2: (100 + Math.sin(angle) * r2).toFixed(2),
  };
});

export const JarvisHoloOrb: React.FC<JarvisHoloOrbProps> = ({
  mode = "idle",
  energy = 0,
  size = 168,
  interactive,
  onClick,
  className = "",
  title,
  ariaLabel,
}) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const modeRef = useRef<JarvisOrbMode>(mode);
  const energyRef = useRef<number>(Math.max(0, Math.min(1, Number(energy) || 0)));
  const pointerRef = useRef<{ tx: number; ty: number }>({ tx: 0, ty: 0 });
  const [rendererKind, setRendererKind] = useState<"webgl" | "canvas2d">("canvas2d");

  modeRef.current = mode;
  energyRef.current = Math.max(0, Math.min(1, Number(energy) || 0));

  useEffect(() => {
    ensureStylesInjected();
  }, []);

  // Main 3D WebGL (Three.js + custom GLSL) engine with automatic Canvas2D fallback
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    const clampedSize = Math.max(24, Math.round(size));
    const dpr = Math.min(2, Math.max(1, typeof window !== "undefined" ? window.devicePixelRatio || 1 : 1));
    const reducedMotion =
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    // For tiny badge icons (<= 48px), Canvas2D avoids spawning extra WebGL contexts.
    const tryWebGL = clampedSize > 48;
    let renderer: THREE.WebGLRenderer | null = null;
    if (tryWebGL) {
      try {
        const gl =
          canvas.getContext("webgl2", {
            alpha: true,
            antialias: true,
            premultipliedAlpha: false,
            powerPreference: "high-performance",
          }) ||
          canvas.getContext("webgl", {
            alpha: true,
            antialias: true,
            premultipliedAlpha: false,
            powerPreference: "high-performance",
          });
        if (gl) {
          renderer = new THREE.WebGLRenderer({
            canvas,
            context: gl as WebGLRenderingContext,
            alpha: true,
            antialias: true,
            premultipliedAlpha: false,
            powerPreference: "high-performance",
          });
        }
      } catch {
        renderer = null;
      }
    }

    let rafId = 0;
    let disposed = false;

    if (renderer) {
      setRendererKind("webgl");
      renderer.setPixelRatio(dpr);
      renderer.setSize(clampedSize, clampedSize, false);
      renderer.setClearColor(0x000000, 0);

      const scene = new THREE.Scene();
      const camera = new THREE.PerspectiveCamera(36, 1, 0.1, 20);
      camera.position.set(0, 0, 5.15);

      const root = new THREE.Group();
      scene.add(root);

      const disposables: Array<{ dispose: () => void }> = [];
      const track = <T extends { dispose: () => void }>(obj: T): T => {
        disposables.push(obj);
        return obj;
      };

      // Shared uniform bag references
      const uTime = { value: 0 };
      const uEnergy = { value: 0 };
      const uReveal = { value: modeRef.current === "booting" ? 0.08 : 1.0 };
      const uPulseSpeed = { value: MODE_PROFILES[modeRef.current].pulseSpeed };
      const uWaveAmp = { value: MODE_PROFILES[modeRef.current].waveAmp };
      const uCoreIntensity = { value: MODE_PROFILES[modeRef.current].coreIntensity };
      const uFlare = { value: MODE_PROFILES[modeRef.current].flareStrength };

      // Layer 1: Volumetric Atmospheric Aura & Cinema Anamorphic Streak (behind sphere)
      const auraGeo = track(new THREE.PlaneGeometry(4.15, 4.15));
      const auraMat = track(
        new THREE.ShaderMaterial({
          vertexShader: AURA_VERT,
          fragmentShader: AURA_FRAG,
          uniforms: { uTime, uEnergy, uFlare, uReveal },
          transparent: true,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        })
      );
      const auraMesh = new THREE.Mesh(auraGeo, auraMat);
      auraMesh.position.z = -0.35;
      scene.add(auraMesh);

      // Layer 2: Molten Golden-Amber Volumetric Plasma Core
      const coreGeo = track(new THREE.IcosahedronGeometry(0.42, 5));
      const coreMat = track(
        new THREE.ShaderMaterial({
          vertexShader: CORE_VERT,
          fragmentShader: CORE_FRAG,
          uniforms: { uTime, uEnergy, uReveal, uIntensity: uCoreIntensity },
          transparent: true,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
          side: THREE.DoubleSide,
        })
      );
      const coreMesh = new THREE.Mesh(coreGeo, coreMat);
      root.add(coreMesh);

      // Layer 3: 5 Counter-Rotating 3D Spherical Data-Platter Ribbon Shells (Animal Logic J.A.R.V.I.S.)
      const shellConfigs = [
        { radius: 0.57, count: 40, shellFactor: 0.15, seedOffset: 1011, widthMin: 0.032, widthMax: 0.072, arcMin: 0.45, arcMax: 1.55, opacity: 0.86, spin: [0.46, 0.14, 0.09], tilt: [0.18, 0.0, -0.14] },
        { radius: 0.72, count: 54, shellFactor: 0.35, seedOffset: 2029, widthMin: 0.024, widthMax: 0.068, arcMin: 0.38, arcMax: 1.45, opacity: 0.82, spin: [-0.31, 0.18, -0.07], tilt: [0.48, 0.22, -0.36] },
        { radius: 0.87, count: 64, shellFactor: 0.55, seedOffset: 3041, widthMin: 0.022, widthMax: 0.062, arcMin: 0.35, arcMax: 1.65, opacity: 0.78, spin: [0.24, -0.15, 0.11], tilt: [-0.38, 0.45, 0.28] },
        { radius: 1.02, count: 48, shellFactor: 0.78, seedOffset: 4073, widthMin: 0.018, widthMax: 0.052, arcMin: 0.32, arcMax: 1.35, opacity: 0.68, spin: [-0.18, 0.11, 0.08], tilt: [0.64, -0.32, 0.42] },
        { radius: 1.15, count: 30, shellFactor: 0.96, seedOffset: 5119, widthMin: 0.014, widthMax: 0.044, arcMin: 0.42, arcMax: 1.85, opacity: 0.54, spin: [0.13, -0.09, -0.06], tilt: [-0.55, 0.16, -0.48] },
      ];

      const shellMeshes: Array<{ mesh: THREE.Mesh; spin: number[] }> = [];
      for (const cfg of shellConfigs) {
        const geo = track(buildSphericalRibbonShell(cfg));
        const mat = track(
          new THREE.ShaderMaterial({
            vertexShader: RIBBON_VERT,
            fragmentShader: RIBBON_FRAG,
            uniforms: {
              uTime,
              uEnergy,
              uReveal,
              uWaveAmp,
              uPulseSpeed,
              uShellOpacity: { value: cfg.opacity },
            },
            transparent: true,
            depthWrite: false,
            blending: THREE.AdditiveBlending,
            side: THREE.DoubleSide,
          })
        );
        const mesh = new THREE.Mesh(geo, mat);
        mesh.rotation.set(cfg.tilt[0], cfg.tilt[1], cfg.tilt[2]);
        root.add(mesh);
        shellMeshes.push({ mesh, spin: cfg.spin });
      }

      // Layer 4: Angular 3D Circuit-Tree Neural Conduits
      const conduitGeo = track(buildAngularCircuitConduits());
      const conduitMat = track(
        new THREE.ShaderMaterial({
          vertexShader: CONDUIT_VERT,
          fragmentShader: CONDUIT_FRAG,
          uniforms: { uTime, uEnergy, uReveal, uPulseSpeed },
          transparent: true,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        })
      );
      const conduitLines = new THREE.LineSegments(conduitGeo, conduitMat);
      root.add(conduitLines);

      // Layer 5: 2,600-Particle Swirling Golden-Amber Micro-Data Cloud
      const particleCount = clampedSize >= 140 ? 2600 : 1400;
      const particleGeo = track(buildParticleCloud(particleCount));
      const particleMat = track(
        new THREE.ShaderMaterial({
          vertexShader: PARTICLE_VERT,
          fragmentShader: PARTICLE_FRAG,
          uniforms: {
            uTime,
            uEnergy,
            uReveal,
            uWaveAmp,
            uPixelRatio: { value: dpr * Math.max(0.75, clampedSize / 190) },
          },
          transparent: true,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        })
      );
      const particles = new THREE.Points(particleGeo, particleMat);
      root.add(particles);

      // Layer 6A: 3D Audio-Reactive Exterior Equatorial Equalizer Ring (96 radial bars)
      const eqGeo = track(buildAudioEqualizerRing(96, 1.24));
      const eqMat = track(
        new THREE.ShaderMaterial({
          vertexShader: EQ_VERT,
          fragmentShader: EQ_FRAG,
          uniforms: { uTime, uEnergy, uReveal },
          transparent: true,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
          side: THREE.DoubleSide,
        })
      );
      const eqRing = new THREE.Mesh(eqGeo, eqMat);
      eqRing.rotation.set(1.18, 0.22, -0.18);
      root.add(eqRing);

      // Layer 6B: Dual Counter-Tilted 3D Procedural Polar HUD Telemetry Discs
      const hudDiscA = new THREE.Mesh(
        track(new THREE.RingGeometry(1.16, 1.46, 96, 1)),
        track(
          new THREE.ShaderMaterial({
            vertexShader: HUD_DISC_VERT,
            fragmentShader: HUD_DISC_FRAG,
            uniforms: {
              uTime,
              uEnergy,
              uReveal,
              uInnerR: { value: 1.16 },
              uOuterR: { value: 1.46 },
              uVariant: { value: 0.0 },
            },
            transparent: true,
            depthWrite: false,
            blending: THREE.AdditiveBlending,
            side: THREE.DoubleSide,
          })
        )
      );
      hudDiscA.rotation.set(1.12, 0.34, 0.1);
      root.add(hudDiscA);

      const hudDiscB = new THREE.Mesh(
        track(new THREE.RingGeometry(1.22, 1.48, 96, 1)),
        track(
          new THREE.ShaderMaterial({
            vertexShader: HUD_DISC_VERT,
            fragmentShader: HUD_DISC_FRAG,
            uniforms: {
              uTime,
              uEnergy,
              uReveal,
              uInnerR: { value: 1.22 },
              uOuterR: { value: 1.48 },
              uVariant: { value: 1.0 },
            },
            transparent: true,
            depthWrite: false,
            blending: THREE.AdditiveBlending,
            side: THREE.DoubleSide,
          })
        )
      );
      hudDiscB.rotation.set(-0.96, -0.44, 0.26);
      root.add(hudDiscB);

      // Layer 7: Expanding 3D Holographic Audio Shockwave Ring
      const shockMat = track(
        new THREE.MeshBasicMaterial({
          color: 0xffb347,
          transparent: true,
          opacity: 0,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
          side: THREE.DoubleSide,
        })
      );
      const shockGeo = track(new THREE.RingGeometry(0.95, 1.0, 72));
      const shockRing = new THREE.Mesh(shockGeo, shockMat);
      scene.add(shockRing);

      let shockProgress = 1.0;
      let shockTimer = 0;
      let prevRawEnergy = 0;
      let lastTs = typeof performance !== "undefined" ? performance.now() : 0;
      let elapsed = 0;
      let curX = 0;
      let curY = 0;

      const onContextLost = (ev: Event) => {
        ev.preventDefault();
        disposed = true;
        if (rafId) window.cancelAnimationFrame(rafId);
      };
      canvas.addEventListener("webglcontextlost", onContextLost, false);

      const tick = (now: number) => {
        if (disposed || !renderer) return;
        const dt = Math.min(0.05, Math.max(0.001, (now - lastTs) / 1000));
        lastTs = now;
        elapsed += dt;
        uTime.value = elapsed;

        const curMode = modeRef.current;
        const prof = MODE_PROFILES[curMode];
        const rawEnergy = energyRef.current;

        // Smooth audio envelope: fast attack on voice syllables, silky decay
        const targetEnergy =
          curMode === "booting"
            ? Math.max(rawEnergy, 0.42 + 0.16 * Math.sin(elapsed * 5.2))
            : curMode === "awake"
            ? Math.max(rawEnergy, 0.56 + 0.18 * Math.sin(elapsed * 6.4))
            : curMode === "processing"
            ? Math.max(rawEnergy, 0.34 + 0.12 * Math.sin(elapsed * 4.8))
            : rawEnergy;
        const lerpRate = targetEnergy > uEnergy.value ? 0.28 : 0.10;
        uEnergy.value += (targetEnergy - uEnergy.value) * lerpRate;

        // Smooth holographic boot reveal
        const targetReveal = 1.0;
        uReveal.value += (targetReveal - uReveal.value) * (curMode === "booting" ? Math.min(1, dt * 2.2) : Math.min(1, dt * 5.5));

        // Smooth mode uniform blending
        const blend = Math.min(1, dt * 4.5);
        uPulseSpeed.value += (prof.pulseSpeed - uPulseSpeed.value) * blend;
        uWaveAmp.value += (prof.waveAmp - uWaveAmp.value) * blend;
        uCoreIntensity.value += (prof.coreIntensity - uCoreIntensity.value) * blend;
        uFlare.value += (prof.flareStrength - uFlare.value) * blend;

        // Rotate nested data-platter shells & neural conduits in 3D space
        const speedMult = prof.shellSpeed * (1.0 + uEnergy.value * 0.72);
        for (let i = 0; i < shellMeshes.length; i++) {
          const item = shellMeshes[i];
          item.mesh.rotation.y += item.spin[0] * speedMult * dt;
          item.mesh.rotation.x += item.spin[1] * speedMult * dt;
          item.mesh.rotation.z += item.spin[2] * speedMult * dt;
        }
        coreMesh.rotation.y += 0.32 * prof.spin * dt;
        coreMesh.rotation.x -= 0.18 * prof.spin * dt;
        conduitLines.rotation.y -= 0.19 * speedMult * dt;
        conduitLines.rotation.z += 0.08 * speedMult * dt;
        particles.rotation.y += 0.11 * prof.spin * dt;
        eqRing.rotation.z += (0.28 + uEnergy.value * 0.75) * dt;
        hudDiscA.rotation.z += 0.16 * prof.spin * dt;
        hudDiscB.rotation.z -= 0.21 * prof.spin * dt;

        // Subtle interactive 3D holographic parallax tilt
        curX += (pointerRef.current.tx - curX) * Math.min(1, dt * 5.0);
        curY += (pointerRef.current.ty - curY) * Math.min(1, dt * 5.0);
        root.rotation.y = curX * 0.28 + Math.sin(elapsed * 0.35) * 0.06;
        root.rotation.x = curY * 0.24 + Math.cos(elapsed * 0.28) * 0.04;

        // Shockwave triggers on mode cadence or sudden voice peak
        shockTimer += dt;
        const energyJump = rawEnergy - prevRawEnergy > 0.22 && rawEnergy > 0.36;
        prevRawEnergy = rawEnergy;
        if (shockProgress >= 1.0 && (shockTimer >= prof.shockInterval || energyJump)) {
          shockProgress = 0.0;
          shockTimer = 0.0;
        }
        if (shockProgress < 1.0) {
          shockProgress = Math.min(1.0, shockProgress + dt * (curMode === "awake" ? 1.45 : 1.05));
          const s = 0.45 + shockProgress * 1.25;
          shockRing.scale.set(s, s, 1);
          shockMat.opacity = (1.0 - shockProgress) * (1.0 - shockProgress) * (0.48 + uEnergy.value * 0.38);
        } else {
          shockMat.opacity = 0;
        }

        renderer.render(scene, camera);

        if (!reducedMotion) {
          rafId = window.requestAnimationFrame(tick);
        }
      };

      // Render first frame immediately so there is never an empty blank canvas flash
      tick(lastTs + 16);

      return () => {
        disposed = true;
        if (rafId) window.cancelAnimationFrame(rafId);
        canvas.removeEventListener("webglcontextlost", onContextLost);
        for (const d of disposables) {
          try {
            d.dispose();
          } catch {}
        }
        try {
          renderer?.dispose();
        } catch {}
      };
    }

    // Fallback: Canvas2D multi-shell golden-amber hologram (tiny badges & jsdom/non-WebGL)
    setRendererKind("canvas2d");
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    canvas.width = Math.round(clampedSize * dpr);
    canvas.height = Math.round(clampedSize * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    let lastTs = typeof performance !== "undefined" ? performance.now() : 0;
    let t = 0;
    let smoothedE = 0;

    const tick2d = (now: number) => {
      if (disposed) return;
      const dt = Math.min(0.05, Math.max(0.001, (now - lastTs) / 1000));
      lastTs = now;
      t += dt;
      const prof = MODE_PROFILES[modeRef.current];
      const targetE = energyRef.current;
      smoothedE += (targetE - smoothedE) * (targetE > smoothedE ? 0.28 : 0.12);
      renderCanvas2DFallback(ctx, clampedSize, t, smoothedE, prof);
      if (!reducedMotion) {
        rafId = window.requestAnimationFrame(tick2d);
      }
    };

    tick2d(lastTs + 16);
    return () => {
      disposed = true;
      if (rafId) window.cancelAnimationFrame(rafId);
    };
  }, [size]);

  const clampedSize = Math.max(24, Math.round(size));
  const prof = MODE_PROFILES[mode];
  const isCompact = clampedSize <= 56;
  const showProjectorBase = clampedSize >= 150;
  const isClickable = interactive ?? Boolean(onClick);
  const label = ariaLabel || DEFAULT_ARIA_LABELS[mode];

  const handlePointerMove = (e: React.PointerEvent) => {
    const rect = e.currentTarget.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    pointerRef.current.tx = ((e.clientX - rect.left) / rect.width - 0.5) * 2;
    pointerRef.current.ty = ((e.clientY - rect.top) / rect.height - 0.5) * 2;
  };
  const handlePointerLeave = () => {
    pointerRef.current.tx = 0;
    pointerRef.current.ty = 0;
  };

  const innerContent = (
    <>
      {showProjectorBase && <span className="jarvis-orb-projector-base" aria-hidden="true" />}

      {/* 3D WebGL / Canvas2D Volumetric Hologram */}
      <canvas
        ref={canvasRef}
        width={clampedSize}
        height={clampedSize}
        aria-hidden="true"
        style={{
          position: "relative",
          zIndex: 2,
          width: `${clampedSize}px`,
          height: `${clampedSize}px`,
          display: "block",
          pointerEvents: "none",
        }}
      />

      {/* Razor-sharp outer Stark HUD optical reticle overlay */}
      <svg
        className="jarvis-orb-svg"
        viewBox="0 0 200 200"
        fill="none"
        aria-hidden="true"
        style={{ opacity: mode === "idle" ? 0.52 : 0.78 }}
      >
        <g className="jarvis-orb-svg-lock">
          {/* Outer precision telemetry ring */}
          <g
            className="jarvis-orb-ring-cw"
            style={{ "--j-dur": `${prof.ringOuterDur}s` } as React.CSSProperties}
          >
            <circle
              cx="100"
              cy="100"
              r="95"
              stroke="#ff9e2c"
              strokeOpacity="0.28"
              strokeWidth={isCompact ? "2.1" : "0.9"}
              strokeDasharray={isCompact ? "52 24 22 24" : "68 18 14 14 48 22 10 18"}
              strokeLinecap="round"
            />
            {!isCompact &&
              HUD_TICKS.map((tk) => (
                <line
                  key={tk.key}
                  x1={tk.x1}
                  y1={tk.y1}
                  x2={tk.x2}
                  y2={tk.y2}
                  stroke={tk.major ? "#ffd98e" : "#ff8c1a"}
                  strokeOpacity={tk.major ? "0.62" : "0.26"}
                  strokeWidth={tk.major ? "1.1" : "0.65"}
                  strokeLinecap="round"
                />
              ))}
          </g>

          {/* Mid counter-rotating Stark caliper arc ring */}
          <g
            className="jarvis-orb-ring-ccw"
            style={{ "--j-dur": `${prof.ringMidDur}s` } as React.CSSProperties}
          >
            <circle
              cx="100"
              cy="100"
              r="84"
              stroke="#ff6d00"
              strokeOpacity="0.34"
              strokeWidth={isCompact ? "1.8" : "1.15"}
              strokeDasharray="44 28 16 14 58 32"
              strokeLinecap="round"
            />
            <circle
              cx="100"
              cy="100"
              r="78"
              stroke="#ffb84d"
              strokeOpacity="0.2"
              strokeWidth="0.65"
              strokeDasharray="3 7"
            />
          </g>

          {/* Inner optical framing hairline */}
          <g
            className="jarvis-orb-ring-cw"
            style={{ "--j-dur": `${prof.ringInnerDur}s` } as React.CSSProperties}
          >
            <circle
              cx="100"
              cy="100"
              r="67"
              stroke="#ffd166"
              strokeOpacity="0.26"
              strokeWidth="0.8"
              strokeDasharray="24 22 8 18 32 24"
              strokeLinecap="round"
            />
          </g>
        </g>
      </svg>
    </>
  );

  const sharedStyle: React.CSSProperties = {
    width: `${clampedSize}px`,
    height: `${clampedSize}px`,
  };
  const sharedClass = `jarvis-orb-wrap ${isClickable ? "is-interactive" : ""} ${className}`.trim();

  if (isClickable) {
    return (
      <button
        type="button"
        className={sharedClass}
        style={sharedStyle}
        data-testid="jarvis-holo-orb"
        data-mode={mode}
        data-renderer={rendererKind}
        aria-label={label}
        title={title || label}
        onClick={onClick}
        onPointerMove={handlePointerMove}
        onPointerLeave={handlePointerLeave}
      >
        {innerContent}
      </button>
    );
  }

  return (
    <div
      className={sharedClass}
      style={sharedStyle}
      data-testid="jarvis-holo-orb"
      data-mode={mode}
      data-renderer={rendererKind}
      role="img"
      aria-label={label}
      title={title}
      onPointerMove={handlePointerMove}
      onPointerLeave={handlePointerLeave}
    >
      {innerContent}
    </div>
  );
};

export default JarvisHoloOrb;
