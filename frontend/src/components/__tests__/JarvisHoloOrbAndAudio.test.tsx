// @vitest-environment jsdom
import React from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { JarvisHoloOrb, type JarvisOrbMode } from "../JarvisHoloOrb";
import {
  DEFAULT_JARVIS_VOICE_ID,
  JARVIS_TTS_PRESETS,
  connectJarvisHoloChain,
  isHoloDspVoice,
  playJarvisChime,
  prefetchJarvisTts,
  speakWithJarvisVoice,
} from "../../utils/jarvisAudio";

function createMockAudioContext() {
  const makeParam = (initial = 0) => ({
    value: initial,
    setValueAtTime: vi.fn(),
    linearRampToValueAtTime: vi.fn(),
    exponentialRampToValueAtTime: vi.fn(),
  });
  const makeNode = (kind: string) => ({
    kind,
    connect: vi.fn(),
    disconnect: vi.fn(),
  });

  const nodes: Array<Record<string, any>> = [];
  const track = <T extends Record<string, any>>(node: T): T => {
    nodes.push(node);
    return node;
  };

  const ctx = {
    state: "running",
    currentTime: 1.5,
    destination: makeNode("destination"),
    resume: vi.fn().mockResolvedValue(undefined),
    createBiquadFilter: vi.fn(() =>
      track({
        ...makeNode("biquad"),
        type: "lowpass",
        frequency: makeParam(350),
        gain: makeParam(0),
        Q: makeParam(1),
      }),
    ),
    createGain: vi.fn(() =>
      track({
        ...makeNode("gain"),
        gain: makeParam(1),
      }),
    ),
    createDelay: vi.fn(() =>
      track({
        ...makeNode("delay"),
        delayTime: makeParam(0),
      }),
    ),
    createDynamicsCompressor: vi.fn(() =>
      track({
        ...makeNode("compressor"),
        threshold: makeParam(-24),
        knee: makeParam(30),
        ratio: makeParam(12),
        attack: makeParam(0.003),
        release: makeParam(0.25),
      }),
    ),
    createOscillator: vi.fn(() =>
      track({
        ...makeNode("osc"),
        type: "sine",
        frequency: makeParam(440),
        start: vi.fn(),
        stop: vi.fn(),
      }),
    ),
    createAnalyser: vi.fn(() =>
      track({
        ...makeNode("analyser"),
        fftSize: 256,
        smoothingTimeConstant: 0.78,
        frequencyBinCount: 128,
        getByteFrequencyData: vi.fn((arr: Uint8Array) => {
          arr.fill(120);
        }),
      }),
    ),
    createBufferSource: vi.fn(() =>
      track({
        ...makeNode("source"),
        buffer: null,
        onended: null as null | (() => void),
        start: vi.fn(),
        stop: vi.fn(),
      }),
    ),
    decodeAudioData: vi.fn(async () => ({ duration: 0.4 })),
    _nodes: nodes,
  };

  return ctx;
}

describe("JarvisHoloOrb", () => {
  beforeEach(() => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("renders canvas and SVG holographic HUD rings with default idle mode", () => {
    render(<JarvisHoloOrb />);
    const orb = screen.getByTestId("jarvis-holo-orb");
    expect(orb.getAttribute("data-mode")).toBe("idle");
    expect(orb.tagName).toBe("DIV");
    expect(orb.querySelector("canvas")).not.toBeNull();
    const svg = orb.querySelector("svg");
    expect(svg).not.toBeNull();
    expect(svg?.querySelectorAll("circle").length).toBeGreaterThanOrEqual(4);
    expect(svg?.querySelectorAll("line").length).toBe(36);
  });

  it.each<JarvisOrbMode>(["booting", "idle", "speaking", "listening", "awake", "processing"])(
    "supports %s mode and exposes data-mode",
    (mode) => {
      render(<JarvisHoloOrb mode={mode} energy={0.6} />);
      const orb = screen.getByTestId("jarvis-holo-orb");
      expect(orb.getAttribute("data-mode")).toBe(mode);
    },
  );

  it("scales cleanly from 28px badge to 220px hero and handles interactive onClick", () => {
    const onClick = vi.fn();
    const { rerender } = render(
      <JarvisHoloOrb size={28} interactive onClick={onClick} ariaLabel="唤醒贾维斯" />,
    );
    const badge = screen.getByTestId("jarvis-holo-orb");
    expect(badge.tagName).toBe("BUTTON");
    expect(badge.style.width).toBe("28px");
    expect(badge.style.height).toBe("28px");
    expect(badge.getAttribute("aria-label")).toBe("唤醒贾维斯");
    fireEvent.click(badge);
    expect(onClick).toHaveBeenCalledOnce();

    rerender(<JarvisHoloOrb size={220} mode="awake" />);
    const hero = screen.getByTestId("jarvis-holo-orb");
    expect(hero.style.width).toBe("220px");
    expect(hero.style.height).toBe("220px");
    expect(hero.querySelectorAll("svg line").length).toBe(36);
  });

  it("renders frames with a mocked 2D canvas context and cleans up animation frame on unmount", () => {
    const mockCtx = {
      setTransform: vi.fn(),
      clearRect: vi.fn(),
      save: vi.fn(),
      restore: vi.fn(),
      beginPath: vi.fn(),
      arc: vi.fn(),
      moveTo: vi.fn(),
      lineTo: vi.fn(),
      fill: vi.fn(),
      stroke: vi.fn(),
      createRadialGradient: vi.fn(() => ({ addColorStop: vi.fn() })),
      globalCompositeOperation: "source-over",
      globalAlpha: 1,
      fillStyle: "",
      strokeStyle: "",
      lineWidth: 1,
    };
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(mockCtx as any);
    const rafSpy = vi.spyOn(window, "requestAnimationFrame").mockReturnValue(42);
    const cafSpy = vi.spyOn(window, "cancelAnimationFrame").mockImplementation(() => {});

    const { unmount } = render(<JarvisHoloOrb mode="speaking" energy={0.85} size={156} />);
    expect(mockCtx.createRadialGradient).toHaveBeenCalled();
    expect(mockCtx.stroke).toHaveBeenCalled();
    expect(rafSpy).toHaveBeenCalled();

    unmount();
    expect(cafSpy).toHaveBeenCalledWith(42);
  });
});

describe("jarvisAudio", () => {
  const originalFetch = globalThis.fetch;
  let originalAudioCtx: any;
  let originalSpeechSynth: any;
  let originalUtterance: any;
  let activeMockCtx: ReturnType<typeof createMockAudioContext> | null = null;

  beforeEach(() => {
    vi.useFakeTimers();
    originalAudioCtx = (window as any).AudioContext;
    originalSpeechSynth = window.speechSynthesis;
    originalUtterance = (globalThis as any).SpeechSynthesisUtterance;
    activeMockCtx = null;
    document.head.innerHTML = "";
    const meta = document.createElement("meta");
    meta.name = "gc-auth-token";
    meta.content = "test-secret-token";
    document.head.appendChild(meta);
  });

  afterEach(() => {
    if (activeMockCtx) {
      activeMockCtx.state = "closed";
      activeMockCtx = null;
    }
    vi.useRealTimers();
    vi.restoreAllMocks();
    globalThis.fetch = originalFetch;
    (window as any).AudioContext = originalAudioCtx;
    Object.defineProperty(window, "speechSynthesis", {
      value: originalSpeechSynth,
      configurable: true,
    });
    (globalThis as any).SpeechSynthesisUtterance = originalUtterance;
  });

  it("exports the exact 5 TTS presets and classifies holo DSP voices accurately", () => {
    expect(DEFAULT_JARVIS_VOICE_ID).toBe("jarvis_cn");
    expect(JARVIS_TTS_PRESETS.map((p) => p.id)).toEqual([
      "jarvis_cn",
      "jarvis_deep",
      "jarvis_en",
      "butler_warm",
      "zh-CN-XiaoxiaoNeural",
    ]);

    expect(isHoloDspVoice("jarvis_cn")).toBe(true);
    expect(isHoloDspVoice("jarvis_deep")).toBe(true);
    expect(isHoloDspVoice("jarvis_en")).toBe(true);
    expect(isHoloDspVoice("butler_warm")).toBe(false);
    expect(isHoloDspVoice("zh-CN-XiaoxiaoNeural")).toBe(false);
  });

  it("wires the holographic EQ + micro-slapback + compressor chain when enabled and bypasses when disabled", () => {
    const ctx = createMockAudioContext();
    const source = { connect: vi.fn(), disconnect: vi.fn() };
    const analyser = ctx.createAnalyser();

    const chain = connectJarvisHoloChain(ctx as any, source as any, {
      enabled: true,
      analyser: analyser as any,
    });
    expect(ctx.createBiquadFilter).toHaveBeenCalledTimes(5);
    expect(ctx.createDelay).toHaveBeenCalledTimes(1);
    expect(ctx.createDynamicsCompressor).toHaveBeenCalledTimes(1);
    expect(analyser.connect).toHaveBeenCalledWith(ctx.destination);
    chain.disconnect();
    expect(source.disconnect).toHaveBeenCalled();

    const directSource = { connect: vi.fn(), disconnect: vi.fn() };
    const bypass = connectJarvisHoloChain(ctx as any, directSource as any, { enabled: false });
    expect(directSource.connect).toHaveBeenCalledWith(ctx.destination);
    bypass.disconnect();
  });

  it("plays all chime kinds cleanly without throwing", () => {
    const ctx = createMockAudioContext();
    activeMockCtx = ctx;
    (window as any).AudioContext = vi.fn(function () {
      return ctx;
    });
    expect(() => playJarvisChime("ignite")).not.toThrow();
    expect(() => playJarvisChime("wake")).not.toThrow();
    expect(() => playJarvisChime("confirm")).not.toThrow();
    expect(() => playJarvisChime("sleep")).not.toThrow();
    expect(ctx.createOscillator).toHaveBeenCalled();
  });

  it("handles muted=true immediately without fetching", () => {
    const fetchMock = vi.fn();
    globalThis.fetch = fetchMock as any;
    const onDone = vi.fn();

    speakWithJarvisVoice({ text: "测试静音", muted: true, onDone });
    expect(fetchMock).not.toHaveBeenCalled();
    vi.advanceTimersByTime(10);
    expect(onDone).toHaveBeenCalledOnce();
  });

  it("sends auth headers to /api/voice-live/tts and plays returned audio", async () => {
    const ctx = createMockAudioContext();
    activeMockCtx = ctx;
    (window as any).AudioContext = vi.fn(function () {
      return ctx;
    });

    const b64 = btoa("fake-mp3-bytes");
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      headers: { get: () => "application/json" },
      json: async () => ({ ok: true, mime: "audio/mpeg", data: b64 }),
    });
    globalThis.fetch = fetchMock as any;

    const onStart = vi.fn();
    const onEnergy = vi.fn();
    const onDone = vi.fn();

    speakWithJarvisVoice({
      text: "全息系统已上线",
      voice: "jarvis_cn",
      onStart,
      onEnergy,
      onDone,
    });

    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();

    expect(fetchMock).toHaveBeenCalledWith(
      "/api/voice-live/tts",
      expect.objectContaining({
        method: "POST",
        headers: expect.objectContaining({
          "Content-Type": "application/json",
          "X-GameCraft-Token": "test-secret-token",
        }),
      }),
    );

    await vi.waitFor(() => {
      expect(onStart).toHaveBeenCalledOnce();
    });
    const sourceNode = ctx._nodes.find((n) => n.kind === "source");
    expect(sourceNode).toBeDefined();
    sourceNode?.onended?.();
    vi.advanceTimersByTime(220);
    expect(onDone).toHaveBeenCalledOnce();
    expect(onEnergy).toHaveBeenCalledWith(0);
  });

  it("cancels cleanly, aborts fetch, resets energy, and never fires onDone", async () => {
    let capturedSignal: AbortSignal | undefined;
    const fetchMock = vi.fn((_url: string, init?: RequestInit) => {
      capturedSignal = init?.signal as AbortSignal;
      return new Promise(() => {});
    });
    globalThis.fetch = fetchMock as any;

    const onEnergy = vi.fn();
    const onDone = vi.fn();

    const cancel = speakWithJarvisVoice({
      text: "这条播报应该被立刻取消",
      voice: "jarvis_deep",
      onEnergy,
      onDone,
    });

    cancel();
    expect(capturedSignal?.aborted).toBe(true);
    expect(onEnergy).toHaveBeenCalledWith(0);

    vi.advanceTimersByTime(5000);
    await Promise.resolve();
    expect(onDone).not.toHaveBeenCalled();
  });

  it("falls back safely to speechSynthesis when /api/voice-live/tts returns { ok: false }", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      headers: { get: () => "application/json" },
      json: async () => ({ ok: false }),
    });
    globalThis.fetch = fetchMock as any;

    let spokenUtterance: any = null;
    const synthMock = {
      speak: vi.fn((u: any) => {
        spokenUtterance = u;
      }),
      cancel: vi.fn(),
      getVoices: vi.fn(() => [{ name: "Daniel", lang: "en-GB" }]),
    };
    Object.defineProperty(window, "speechSynthesis", {
      value: synthMock,
      configurable: true,
    });
    (globalThis as any).SpeechSynthesisUtterance = class {
      text: string;
      lang = "";
      pitch = 1;
      rate = 1;
      voice: any = null;
      onstart: any = null;
      onend: any = null;
      onerror: any = null;
      constructor(text: string) {
        this.text = text;
      }
    };

    const onStart = vi.fn();
    const onDone = vi.fn();

    speakWithJarvisVoice({
      text: "Falling back to local voice",
      voice: "jarvis_en",
      onStart,
      onDone,
    });

    await vi.waitFor(() => {
      expect(synthMock.speak).toHaveBeenCalledOnce();
    });
    expect(onStart).toHaveBeenCalledOnce();
    expect(spokenUtterance.pitch).toBeCloseTo(0.86);
    expect(spokenUtterance.rate).toBeCloseTo(0.98);
    expect(spokenUtterance.voice?.name).toBe("Daniel");

    spokenUtterance.onend();
    vi.advanceTimersByTime(220);
    expect(onDone).toHaveBeenCalledOnce();
  });

  it("prefetches and caches TTS payloads across calls", async () => {
    const b64 = btoa("cached-audio-payload");
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      headers: { get: () => "application/json" },
      json: async () => ({ ok: true, data: b64 }),
    });
    globalThis.fetch = fetchMock as any;

    prefetchJarvisTts("预热指令", "jarvis_cn");
    await Promise.resolve();
    await Promise.resolve();

    const fetchCountAfterPrefetch = fetchMock.mock.calls.length;
    expect(fetchCountAfterPrefetch).toBe(1);

    const cancel = speakWithJarvisVoice({
      text: "预热指令",
      voice: "jarvis_cn",
      onDone: vi.fn(),
    });
    await Promise.resolve();
    expect(fetchMock.mock.calls.length).toBe(1);
    cancel();
  });
});
