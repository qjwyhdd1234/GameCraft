import React from "react";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const speakMock = vi.fn((_opts: { voice?: string; onDone: () => void; [k: string]: unknown }) => {
  return () => {};
});
const prefetchMock = vi.fn();
const chimeMock = vi.fn();

vi.mock("../JarvisHoloOrb", () => ({
  JarvisHoloOrb: ({
    mode,
    size,
    energy,
    ariaLabel,
  }: {
    mode?: string;
    size?: number;
    energy?: number;
    ariaLabel?: string;
  }) => (
    <div
      data-testid="jarvis-holo-orb"
      data-mode={mode || "idle"}
      data-size={String(size || 0)}
      data-energy={String(energy ?? 0)}
      aria-label={ariaLabel || "jarvis-orb"}
    />
  ),
}));

vi.mock("../../utils/jarvisAudio", () => ({
  DEFAULT_JARVIS_VOICE_ID: "jarvis_cn",
  JARVIS_TTS_PRESETS: [
    { id: "jarvis_cn", label: "贾维斯 · 全息沉稳男声", edgeVoice: "zh-CN-YunjianNeural", holoDsp: true },
    { id: "commander_cn", label: "指挥官 · 深沉磁性男声", edgeVoice: "zh-CN-YunzeNeural", holoDsp: true },
    { id: "oliver_uk", label: "英伦管家 · Oliver (UK)", edgeVoice: "en-GB-RyanNeural", holoDsp: true },
    { id: "yunxi_cn", label: "温润伙伴 · 云希男声", edgeVoice: "zh-CN-YunxiNeural", holoDsp: false },
    { id: "xiaoxiao_cn", label: "温柔女声 · 晓晓", edgeVoice: "zh-CN-XiaoxiaoNeural", holoDsp: false },
  ],
  isHoloDspVoice: (id?: string) => id === "jarvis_cn" || id === "commander_cn" || id === "oliver_uk",
  playJarvisChime: (...args: unknown[]) => chimeMock(...args),
  prefetchJarvisTts: (...args: unknown[]) => prefetchMock(...args),
  speakWithJarvisVoice: (opts: { onDone: () => void; [k: string]: unknown }) => speakMock(opts),
}));

vi.mock("../../hooks/onboardingMic", () => ({
  concatInt16: (chunks: Int16Array[]) => chunks[0] || new Int16Array(0),
  startOnboardingMic: vi.fn(async () => ({
    pause: vi.fn(),
    resume: vi.fn(),
    stop: vi.fn(),
  })),
}));

import { VoiceOnboarding } from "../VoiceOnboarding";

function mockFetchImpl(url: string, init?: RequestInit) {
  if (url.includes("/api/voice-live/status")) {
    return Promise.resolve({
      ok: true,
      json: async () => ({
        models: { allReady: true, downloading: false, downloadProgress: 100 },
        settings: { ttsVoice: "jarvis_cn", ttsEnabled: true },
        ttsPresets: [
          { id: "jarvis_cn", label: "贾维斯 · 全息沉稳男声", edgeVoice: "zh-CN-YunjianNeural", holoDsp: true },
          { id: "commander_cn", label: "指挥官 · 深沉磁性男声", edgeVoice: "zh-CN-YunzeNeural", holoDsp: true },
          { id: "oliver_uk", label: "英伦管家 · Oliver (UK)", edgeVoice: "en-GB-RyanNeural", holoDsp: true },
        ],
        yieldedToExternal: false,
      }),
    } as Response);
  }
  return Promise.resolve({
    ok: true,
    json: async () => ({ ok: true }),
  } as Response);
}

describe("VoiceOnboarding J.A.R.V.I.S. holographic overhaul", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    vi.stubGlobal("fetch", vi.fn(mockFetchImpl));
  });

  afterEach(() => {
    vi.useRealTimers();
    cleanup();
    vi.unstubAllGlobals();
  });

  it("enters through the holographic prelude phase before revealing pick_name with no ugly emojis", async () => {
    vi.useFakeTimers();
    const { container } = render(
      <VoiceOnboarding
        voiceActive={false}
        onToggleVoice={vi.fn()}
        onQuickThemeToggle={vi.fn()}
        onOpenEvolutionConsole={vi.fn()}
        onToast={vi.fn()}
        onComplete={vi.fn()}
      />
    );

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });

    const preludeOrb = screen.getByTestId("jarvis-holo-orb");
    expect(preludeOrb.getAttribute("data-mode")).toBe("booting");
    expect(preludeOrb.getAttribute("data-size")).toBe("232");
    expect(chimeMock).toHaveBeenCalledWith("ignite");
    expect(prefetchMock).toHaveBeenCalled();
    expect(container.textContent).not.toMatch(/[🤖🎙✨🔊🔇]/);

    // Advance past ~950ms holographic prelude
    await act(async () => {
      vi.advanceTimersByTime(1000);
      await Promise.resolve();
    });

    expect(screen.getByText("全息语音核心已在线")).toBeTruthy();
    const headerOrb = screen.getByTestId("jarvis-holo-orb");
    expect(headerOrb.getAttribute("data-size")).toBe("118");
    expect(container.textContent).not.toMatch(/[🤖🎙✨🔊🔇]/);

    // After gentle settle delay (~260ms), J.A.R.V.I.S. neural voice begins
    await act(async () => {
      vi.advanceTimersByTime(300);
      await Promise.resolve();
    });
    expect(speakMock).toHaveBeenCalled();
    expect(speakMock.mock.calls[0][0].voice).toBe("jarvis_cn");
  });

  it("renders J.A.R.V.I.S. voice timbre presets and persists changes to /api/voice-live/config", async () => {
    vi.useFakeTimers();
    render(
      <VoiceOnboarding
        voiceActive={false}
        onToggleVoice={vi.fn()}
        onQuickThemeToggle={vi.fn()}
        onOpenEvolutionConsole={vi.fn()}
        onToast={vi.fn()}
        onComplete={vi.fn()}
      />
    );

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    await act(async () => {
      vi.advanceTimersByTime(1000);
      await Promise.resolve();
    });

    const select = screen.getByLabelText("选择语音音色") as HTMLSelectElement;
    expect(select.value).toBe("jarvis_cn");
    expect(screen.getByText("贾维斯 · 全息沉稳男声")).toBeTruthy();
    expect(screen.getByText("英伦管家 · Oliver (UK)")).toBeTruthy();

    await act(async () => {
      fireEvent.change(select, { target: { value: "oliver_uk" } });
      await Promise.resolve();
    });

    const fetchMock = vi.mocked(fetch);
    const configCall = fetchMock.mock.calls.find(
      ([url, init]) => String(url).includes("/api/voice-live/config") && init?.method === "POST"
    );
    expect(configCall).toBeTruthy();
    expect(JSON.parse(String(configCall![1]?.body))).toEqual({ ttsVoice: "oliver_uk" });
  });

  it("exits cleanly on 稍后再说 and sets gamecraft_onboarding_done_v1", async () => {
    vi.useFakeTimers();
    const onComplete = vi.fn();
    render(
      <VoiceOnboarding
        voiceActive={false}
        onToggleVoice={vi.fn()}
        onQuickThemeToggle={vi.fn()}
        onOpenEvolutionConsole={vi.fn()}
        onToast={vi.fn()}
        onComplete={onComplete}
      />
    );

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    await act(async () => {
      vi.advanceTimersByTime(1000);
      await Promise.resolve();
    });

    const skipBtn = screen.getByRole("button", { name: /稍后再说/ });
    fireEvent.click(skipBtn);
    expect(localStorage.getItem("gamecraft_onboarding_done_v1")).toBe("1");
    await act(async () => {
      vi.advanceTimersByTime(350);
    });
    expect(onComplete).toHaveBeenCalledTimes(1);
  });
});
