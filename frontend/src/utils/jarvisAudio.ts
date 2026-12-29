import { getAuthHeaders } from "../api";

export interface VoiceTtsPreset {
  id: string;
  label: string;
  edgeVoice: string;
  rate?: string;
  pitch?: string;
  holoDsp: boolean;
  liveVoice?: string;
  description?: string;
}

export const DEFAULT_JARVIS_VOICE_ID = "jarvis_cn";

export const JARVIS_TTS_PRESETS: VoiceTtsPreset[] = [
  {
    id: "jarvis_cn",
    label: "贾维斯 · 全息沉稳男声（推荐）",
    edgeVoice: "zh-CN-YunyangNeural",
    rate: "-2%",
    pitch: "-6Hz",
    holoDsp: true,
    liveVoice: "Charon",
    description: "沉稳理性的中文全息管家音色，默认开启 J.A.R.V.I.S. 声学矩阵",
  },
  {
    id: "jarvis_deep",
    label: "指挥官 · 深沉磁性男声",
    edgeVoice: "zh-CN-YunjianNeural",
    rate: "-3%",
    pitch: "-8Hz",
    holoDsp: true,
    liveVoice: "Fenrir",
    description: "更低沉厚重的指挥官声线，配合全息共鸣增强",
  },
  {
    id: "jarvis_en",
    label: "英伦管家 · Oliver (UK)",
    edgeVoice: "en-GB-OliverNeural",
    rate: "-2%",
    pitch: "-5Hz",
    holoDsp: true,
    liveVoice: "Charon",
    description: "纯正英伦绅士声线，还原电影原味全息助理质感",
  },
  {
    id: "butler_warm",
    label: "温润伙伴 · 云希男声",
    edgeVoice: "zh-CN-YunxiNeural",
    rate: "+0%",
    pitch: "-3Hz",
    holoDsp: false,
    liveVoice: "Puck",
    description: "自然亲切的年轻男声，无额外全息混响",
  },
  {
    id: "zh-CN-XiaoxiaoNeural",
    label: "温柔女声 · 晓晓",
    edgeVoice: "zh-CN-XiaoxiaoNeural",
    rate: "+0%",
    pitch: "+0Hz",
    holoDsp: false,
    liveVoice: "Aoede",
    description: "清澈温柔的标准中文女声",
  },
];

const MAX_TTS_CACHE_ENTRIES = 24;
const TTS_FETCH_TIMEOUT_MS = 5500;
const POST_SPEECH_TAIL_MS = 180;

const ttsCache = new Map<string, ArrayBuffer>();
const inflightTts = new Map<string, Promise<ArrayBuffer | null>>();

let sharedAudioCtx: AudioContext | null = null;

function resolvePreset(voiceId?: string): VoiceTtsPreset {
  const key = (voiceId || "").trim();
  if (!key) return JARVIS_TTS_PRESETS[0];
  return (
    JARVIS_TTS_PRESETS.find((p) => p.id === key || p.edgeVoice === key) || {
      id: key,
      label: key,
      edgeVoice: key,
      rate: "+0%",
      pitch: "+0Hz",
      holoDsp: false,
    }
  );
}

export function isHoloDspVoice(voiceId?: string): boolean {
  if (!voiceId || !voiceId.trim()) {
    return resolvePreset(DEFAULT_JARVIS_VOICE_ID).holoDsp;
  }
  return resolvePreset(voiceId).holoDsp;
}

function getAudioContextConstructor(): (new () => AudioContext) | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as {
    AudioContext?: new () => AudioContext;
    webkitAudioContext?: new () => AudioContext;
  };
  return w.AudioContext || w.webkitAudioContext || null;
}

function getSharedAudioContext(): AudioContext | null {
  if (sharedAudioCtx && sharedAudioCtx.state !== "closed") {
    return sharedAudioCtx;
  }
  const Ctor = getAudioContextConstructor();
  if (!Ctor) return null;
  try {
    sharedAudioCtx = new Ctor();
    return sharedAudioCtx;
  } catch {
    return null;
  }
}

function resumeAudioContextSafely(ctx: AudioContext): void {
  try {
    if (ctx.state === "suspended" && typeof ctx.resume === "function") {
      const p = ctx.resume();
      if (p && typeof p.catch === "function") p.catch(() => {});
    }
  } catch {
    // Ignore autoplay or mock errors cleanly.
  }
}

function safeDisconnect(node: AudioNode | null | undefined): void {
  if (!node) return;
  try {
    node.disconnect();
  } catch {
    // Already disconnected or unsupported.
  }
}

export function connectJarvisHoloChain(
  ctx: AudioContext,
  source: AudioNode,
  opts?: { enabled?: boolean; analyser?: AnalyserNode },
): { disconnect: () => void } {
  const enabled = opts?.enabled !== false;
  const analyser = opts?.analyser;
  const created: AudioNode[] = [];

  const disconnectAll = () => {
    for (const node of created) safeDisconnect(node);
    safeDisconnect(source);
    if (analyser) safeDisconnect(analyser);
  };

  if (!enabled) {
    try {
      if (analyser) {
        source.connect(analyser);
        analyser.connect(ctx.destination);
      } else {
        source.connect(ctx.destination);
      }
    } catch {
      try {
        source.connect(ctx.destination);
      } catch {
        // Ignore in minimal mock environments.
      }
    }
    return { disconnect: disconnectAll };
  }

  try {
    const highpass = ctx.createBiquadFilter();
    created.push(highpass);
    highpass.type = "highpass";
    highpass.frequency.value = 95;

    const chest = ctx.createBiquadFilter();
    created.push(chest);
    chest.type = "peaking";
    chest.frequency.value = 165;
    chest.gain.value = 2.4;
    chest.Q.value = 1.0;

    const presence = ctx.createBiquadFilter();
    created.push(presence);
    presence.type = "peaking";
    presence.frequency.value = 2850;
    presence.gain.value = 3.2;
    presence.Q.value = 1.4;

    const air = ctx.createBiquadFilter();
    created.push(air);
    air.type = "highshelf";
    air.frequency.value = 6200;
    air.gain.value = 1.8;

    const dryGain = ctx.createGain();
    created.push(dryGain);
    dryGain.gain.value = 0.92;

    const delay = ctx.createDelay(0.1);
    created.push(delay);
    delay.delayTime.value = 0.014;

    const slapBand = ctx.createBiquadFilter();
    created.push(slapBand);
    slapBand.type = "bandpass";
    slapBand.frequency.value = 1800;
    slapBand.Q.value = 1.6;

    const wetGain = ctx.createGain();
    created.push(wetGain);
    wetGain.gain.value = 0.095;

    const compressor = ctx.createDynamicsCompressor();
    created.push(compressor);
    compressor.threshold.value = -14;
    compressor.knee.value = 18;
    compressor.ratio.value = 3;
    compressor.attack.value = 0.008;
    compressor.release.value = 0.14;

    // Main EQ chain
    source.connect(highpass);
    highpass.connect(chest);
    chest.connect(presence);
    presence.connect(air);

    // Parallel dry path
    air.connect(dryGain);
    dryGain.connect(compressor);

    // Parallel holographic micro-slapback path
    air.connect(delay);
    delay.connect(slapBand);
    slapBand.connect(wetGain);
    wetGain.connect(compressor);

    if (analyser) {
      compressor.connect(analyser);
      analyser.connect(ctx.destination);
    } else {
      compressor.connect(ctx.destination);
    }

    return { disconnect: disconnectAll };
  } catch {
    for (const node of created) safeDisconnect(node);
    try {
      if (analyser) {
        source.connect(analyser);
        analyser.connect(ctx.destination);
      } else {
        source.connect(ctx.destination);
      }
    } catch {
      try {
        source.connect(ctx.destination);
      } catch {
        // Ignore in minimal mock environments.
      }
    }
    return { disconnect: disconnectAll };
  }
}

export function playJarvisChime(kind: "ignite" | "wake" | "confirm" | "sleep"): void {
  const ctx = getSharedAudioContext();
  if (!ctx) return;
  resumeAudioContextSafely(ctx);

  const now = typeof ctx.currentTime === "number" ? ctx.currentTime : 0;
  const cleanupNodes: AudioNode[] = [];
  const cleanupLater = (ms: number) => {
    setTimeout(() => {
      for (const n of cleanupNodes) safeDisconnect(n);
    }, ms);
  };

  try {
    if (kind === "ignite") {
      // Cinematic warm amber-core harmonic swell over ~0.55s
      const master = ctx.createGain();
      const filter = ctx.createBiquadFilter();
      const oscA = ctx.createOscillator();
      const oscB = ctx.createOscillator();
      cleanupNodes.push(master, filter, oscA, oscB);

      filter.type = "lowpass";
      filter.Q.value = 1.6;
      filter.frequency.setValueAtTime(320, now);
      filter.frequency.exponentialRampToValueAtTime(1400, now + 0.24);
      filter.frequency.exponentialRampToValueAtTime(620, now + 0.55);

      master.gain.setValueAtTime(0.0001, now);
      master.gain.linearRampToValueAtTime(0.09, now + 0.16);
      master.gain.exponentialRampToValueAtTime(0.0001, now + 0.56);

      oscA.type = "sine";
      oscA.frequency.setValueAtTime(196, now);
      oscA.frequency.exponentialRampToValueAtTime(293.66, now + 0.34);

      oscB.type = "triangle";
      oscB.frequency.setValueAtTime(295.5, now); // subtle warm detune
      oscB.frequency.exponentialRampToValueAtTime(440, now + 0.38);

      oscA.connect(filter);
      oscB.connect(filter);
      filter.connect(master);
      master.connect(ctx.destination);

      oscA.start(now);
      oscB.start(now);
      oscA.stop(now + 0.58);
      oscB.stop(now + 0.58);
      cleanupLater(720);
      return;
    }

    if (kind === "wake") {
      // Sleek Stark HUD dual-harmonic lock-on (260ms)
      const master = ctx.createGain();
      const oscA = ctx.createOscillator();
      const oscB = ctx.createOscillator();
      const shimmer = ctx.createOscillator();
      cleanupNodes.push(master, oscA, oscB, shimmer);

      master.gain.setValueAtTime(0.0001, now);
      master.gain.linearRampToValueAtTime(0.068, now + 0.025);
      master.gain.exponentialRampToValueAtTime(0.0001, now + 0.26);

      oscA.type = "sine";
      oscA.frequency.setValueAtTime(523.25, now);
      oscA.frequency.setValueAtTime(783.99, now + 0.08);

      oscB.type = "sine";
      oscB.frequency.setValueAtTime(783.99, now);
      oscB.frequency.exponentialRampToValueAtTime(1046.5, now + 0.14);

      shimmer.type = "triangle";
      shimmer.frequency.setValueAtTime(1046.5, now + 0.07);

      const shimmerGain = ctx.createGain();
      cleanupNodes.push(shimmerGain);
      shimmerGain.gain.setValueAtTime(0.0001, now);
      shimmerGain.gain.linearRampToValueAtTime(0.28, now + 0.09);
      shimmerGain.gain.exponentialRampToValueAtTime(0.0001, now + 0.26);

      oscA.connect(master);
      oscB.connect(master);
      shimmer.connect(shimmerGain);
      shimmerGain.connect(master);
      master.connect(ctx.destination);

      oscA.start(now);
      oscB.start(now);
      shimmer.start(now + 0.07);
      oscA.stop(now + 0.28);
      oscB.stop(now + 0.28);
      shimmer.stop(now + 0.28);
      cleanupLater(420);
      return;
    }

    if (kind === "confirm") {
      // Subtle warm pulse (659.25Hz -> 880Hz, 180ms)
      const master = ctx.createGain();
      const osc = ctx.createOscillator();
      cleanupNodes.push(master, osc);

      master.gain.setValueAtTime(0.0001, now);
      master.gain.linearRampToValueAtTime(0.06, now + 0.02);
      master.gain.exponentialRampToValueAtTime(0.0001, now + 0.18);

      osc.type = "sine";
      osc.frequency.setValueAtTime(659.25, now);
      osc.frequency.exponentialRampToValueAtTime(880, now + 0.09);

      osc.connect(master);
      master.connect(ctx.destination);
      osc.start(now);
      osc.stop(now + 0.2);
      cleanupLater(320);
      return;
    }

    // "sleep": smooth descending fade (659.25Hz -> 392Hz, 260ms)
    const master = ctx.createGain();
    const osc = ctx.createOscillator();
    cleanupNodes.push(master, osc);

    master.gain.setValueAtTime(0.0001, now);
    master.gain.linearRampToValueAtTime(0.055, now + 0.025);
    master.gain.exponentialRampToValueAtTime(0.0001, now + 0.26);

    osc.type = "sine";
    osc.frequency.setValueAtTime(659.25, now);
    osc.frequency.exponentialRampToValueAtTime(392, now + 0.24);

    osc.connect(master);
    master.connect(ctx.destination);
    osc.start(now);
    osc.stop(now + 0.28);
    cleanupLater(400);
  } catch {
    for (const n of cleanupNodes) safeDisconnect(n);
  }
}

function makeCacheKey(text: string, preset: VoiceTtsPreset): string {
  return `${preset.id}|${preset.edgeVoice}|${text}`;
}

function putInTtsCache(key: string, buffer: ArrayBuffer): void {
  if (ttsCache.has(key)) ttsCache.delete(key);
  ttsCache.set(key, buffer);
  while (ttsCache.size > MAX_TTS_CACHE_ENTRIES) {
    const oldestKey = ttsCache.keys().next().value;
    if (oldestKey === undefined) break;
    ttsCache.delete(oldestKey);
  }
}

function base64ToArrayBuffer(b64: string): ArrayBuffer | null {
  try {
    const clean = b64.includes(",") ? b64.slice(b64.indexOf(",") + 1) : b64;
    const binary = atob(clean.trim());
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) {
      bytes[i] = binary.charCodeAt(i);
    }
    return bytes.buffer;
  } catch {
    return null;
  }
}

function fetchTtsBuffer(
  text: string,
  preset: VoiceTtsPreset,
  externalController?: AbortController,
): Promise<ArrayBuffer | null> {
  const key = makeCacheKey(text, preset);
  const cached = ttsCache.get(key);
  if (cached) {
    // Refresh recency
    putInTtsCache(key, cached);
    return Promise.resolve(cached);
  }

  const existing = inflightTts.get(key);
  if (existing) {
    return existing;
  }

  const controller = externalController || new AbortController();
  const timeoutId = setTimeout(() => {
    controller.abort();
  }, TTS_FETCH_TIMEOUT_MS);

  const task = (async (): Promise<ArrayBuffer | null> => {
    try {
      const res = await fetch("/api/voice-live/tts", {
        method: "POST",
        headers: getAuthHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          text,
          voice: preset.id,
          edgeVoice: preset.edgeVoice,
          rate: preset.rate,
          pitch: preset.pitch,
        }),
        signal: controller.signal,
      });
      if (!res.ok) return null;

      const contentType = (res.headers?.get?.("content-type") || "").toLowerCase();
      if (contentType.startsWith("audio/")) {
        const arr = await res.arrayBuffer();
        if (arr.byteLength > 0) {
          putInTtsCache(key, arr);
          return arr;
        }
        return null;
      }

      const payload = (await res.json()) as {
        ok?: boolean;
        data?: string;
        audio?: string;
        audioBase64?: string;
      } | null;
      if (!payload || payload.ok === false) return null;

      const rawB64 = payload.data || payload.audioBase64 || payload.audio || "";
      if (!rawB64) return null;

      const arr = base64ToArrayBuffer(rawB64);
      if (arr && arr.byteLength > 0) {
        putInTtsCache(key, arr);
        return arr;
      }
      return null;
    } catch {
      return null;
    } finally {
      clearTimeout(timeoutId);
      inflightTts.delete(key);
    }
  })();

  inflightTts.set(key, task);
  return task;
}

export function prefetchJarvisTts(text: string, voice?: string): void {
  const clean = (text || "").trim();
  if (!clean) return;
  const preset = resolvePreset(voice);
  void fetchTtsBuffer(clean, preset);
}

function selectCalmMaleVoice(voices: SpeechSynthesisVoice[], isChinese: boolean): SpeechSynthesisVoice | null {
  if (!voices || voices.length === 0) return null;
  const preferredNames = isChinese
    ? ["Daniel", "Reed", "Eddy", "Yunyang", "Yunjian", "Yunxi", "Kangkang", "Sin-ji"]
    : ["Daniel", "Oliver", "Arthur", "Reed", "Eddy", "George", "Alex"];

  for (const name of preferredNames) {
    const found = voices.find((v) => v.name.toLowerCase().includes(name.toLowerCase()));
    if (found) return found;
  }

  const localeMatches = voices.filter((v) =>
    isChinese ? /^zh/i.test(v.lang) : /^en(-GB)?/i.test(v.lang),
  );
  const nonHighPitch = localeMatches.find(
    (v) => !/xiaoxiao|tingting|meijia|samantha|victoria|karen|moira|tessa/i.test(v.name),
  );
  return nonHighPitch || localeMatches[0] || voices[0] || null;
}

export function speakWithJarvisVoice(opts: {
  text: string;
  voice?: string;
  muted?: boolean;
  holoDsp?: boolean;
  onStart?: () => void;
  onEnergy?: (level: number) => void;
  onDone: () => void;
}): () => void {
  const cleanText = (opts.text || "").trim();
  let cancelled = false;
  let doneCalled = false;
  let started = false;

  let fetchController: AbortController | null = null;
  let activeSource: AudioBufferSourceNode | null = null;
  let activeChain: { disconnect: () => void } | null = null;
  let rafId = 0;
  let tailTimer: ReturnType<typeof setTimeout> | null = null;
  let safetyTimer: ReturnType<typeof setTimeout> | null = null;
  let pulseTimer: ReturnType<typeof setInterval> | null = null;

  const clearTimersAndRaf = () => {
    if (rafId && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(rafId);
      rafId = 0;
    }
    if (tailTimer !== null) {
      clearTimeout(tailTimer);
      tailTimer = null;
    }
    if (safetyTimer !== null) {
      clearTimeout(safetyTimer);
      safetyTimer = null;
    }
    if (pulseTimer !== null) {
      clearInterval(pulseTimer);
      pulseTimer = null;
    }
  };

  const stopWebAudio = () => {
    if (activeSource) {
      try {
        activeSource.onended = null;
        activeSource.stop();
      } catch {
        // Ignore if already stopped.
      }
      activeSource = null;
    }
    if (activeChain) {
      activeChain.disconnect();
      activeChain = null;
    }
  };

  const stopSpeechSynth = () => {
    try {
      if (typeof window !== "undefined" && window.speechSynthesis) {
        window.speechSynthesis.cancel();
      }
    } catch {
      // Ignore in unsupported environments.
    }
  };

  const emitStart = () => {
    if (cancelled || started) return;
    started = true;
    opts.onStart?.();
  };

  const finishAfterTail = (delayMs = POST_SPEECH_TAIL_MS) => {
    if (cancelled || doneCalled) return;
    clearTimersAndRaf();
    stopWebAudio();
    opts.onEnergy?.(0);
    if (delayMs <= 0) {
      doneCalled = true;
      opts.onDone();
      return;
    }
    tailTimer = setTimeout(() => {
      tailTimer = null;
      if (cancelled || doneCalled) return;
      doneCalled = true;
      opts.onDone();
    }, delayMs);
  };

  const cancel = () => {
    if (cancelled) return;
    cancelled = true;
    if (fetchController) {
      fetchController.abort();
      fetchController = null;
    }
    clearTimersAndRaf();
    stopWebAudio();
    stopSpeechSynth();
    opts.onEnergy?.(0);
  };

  if (opts.muted || !cleanText) {
    tailTimer = setTimeout(() => {
      tailTimer = null;
      if (cancelled || doneCalled) return;
      doneCalled = true;
      opts.onDone();
    }, 0);
    return cancel;
  }

  const preset = resolvePreset(opts.voice);
  const useHoloDsp = opts.holoDsp ?? preset.holoDsp;

  const startSimulatedEnergy = () => {
    let phase = 0;
    pulseTimer = setInterval(() => {
      if (cancelled) return;
      phase += 0.55;
      const lvl = 0.28 + Math.abs(Math.sin(phase)) * 0.42 + Math.abs(Math.sin(phase * 2.13)) * 0.2;
      opts.onEnergy?.(Math.min(0.92, lvl));
    }, 60);
  };

  const playSpeechSynthesisFallback = () => {
    if (cancelled || doneCalled) return;

    if (
      typeof window === "undefined" ||
      !window.speechSynthesis ||
      typeof SpeechSynthesisUtterance === "undefined"
    ) {
      emitStart();
      startSimulatedEnergy();
      const quickMs = Math.min(240, Math.max(80, cleanText.length * 10));
      safetyTimer = setTimeout(() => finishAfterTail(POST_SPEECH_TAIL_MS), quickMs);
      return;
    }

    try {
      stopSpeechSynth();
      const utterance = new SpeechSynthesisUtterance(cleanText);
      const isChinese = /[\u4e00-\u9fff]/.test(cleanText);
      utterance.lang = isChinese ? "zh-CN" : "en-GB";
      utterance.pitch = 0.86;
      utterance.rate = 0.98;

      const voices =
        typeof window.speechSynthesis.getVoices === "function"
          ? window.speechSynthesis.getVoices()
          : [];
      const chosen = selectCalmMaleVoice(voices, isChinese);
      if (chosen) utterance.voice = chosen;

      utterance.onstart = () => {
        if (cancelled) return;
        emitStart();
        if (pulseTimer === null) startSimulatedEnergy();
      };
      utterance.onend = () => finishAfterTail(POST_SPEECH_TAIL_MS);
      utterance.onerror = () => finishAfterTail(POST_SPEECH_TAIL_MS);

      const hardTimeoutMs = Math.min(25000, Math.max(4500, cleanText.length * 220 + 2500));
      safetyTimer = setTimeout(() => {
        stopSpeechSynth();
        finishAfterTail(POST_SPEECH_TAIL_MS);
      }, hardTimeoutMs);

      emitStart();
      startSimulatedEnergy();
      window.speechSynthesis.speak(utterance);
    } catch {
      finishAfterTail(POST_SPEECH_TAIL_MS);
    }
  };

  const playDecodedAudio = async (rawBuffer: ArrayBuffer): Promise<boolean> => {
    const ctx = getSharedAudioContext();
    if (!ctx || typeof ctx.decodeAudioData !== "function") return false;
    resumeAudioContextSafely(ctx);

    let decoded: AudioBuffer;
    try {
      decoded = await ctx.decodeAudioData(rawBuffer.slice(0));
    } catch {
      return false;
    }
    if (cancelled || doneCalled) return true;

    try {
      const source = ctx.createBufferSource();
      source.buffer = decoded;
      activeSource = source;

      let analyser: AnalyserNode | undefined;
      let freqData: Uint8Array<ArrayBuffer> | null = null;
      try {
        analyser = ctx.createAnalyser();
        analyser.fftSize = 256;
        analyser.smoothingTimeConstant = 0.78;
        const binCount = analyser.frequencyBinCount || 128;
        freqData = new Uint8Array(new ArrayBuffer(binCount));
      } catch {
        analyser = undefined;
        freqData = null;
      }

      activeChain = connectJarvisHoloChain(ctx, source, { enabled: useHoloDsp, analyser });

      source.onended = () => {
        finishAfterTail(POST_SPEECH_TAIL_MS);
      };

      const durationMs =
        typeof decoded.duration === "number" && Number.isFinite(decoded.duration)
          ? decoded.duration * 1000
          : 4000;
      safetyTimer = setTimeout(() => {
        finishAfterTail(POST_SPEECH_TAIL_MS);
      }, Math.min(35000, Math.max(4000, durationMs + 2500)));

      emitStart();
      source.start(0);

      if (analyser && freqData && typeof requestAnimationFrame === "function") {
        let phase = 0;
        const pumpEnergy = () => {
          if (cancelled || doneCalled) return;
          phase += 0.2;
          let level = 0;
          try {
            analyser!.getByteFrequencyData(freqData!);
            let sumSq = 0;
            const len = freqData!.length;
            const speechBins = Math.min(len, 48);
            for (let i = 1; i < speechBins; i++) {
              const v = freqData![i] / 255;
              sumSq += v * v;
            }
            level = speechBins > 1 ? Math.sqrt(sumSq / (speechBins - 1)) : 0;
          } catch {
            level = 0;
          }
          // Blend subtle floor modulation only when mock analyser returns zeros.
          const displayLevel =
            level > 0.01 ? Math.min(1, level * 1.45) : 0.22 + Math.abs(Math.sin(phase)) * 0.25;
          opts.onEnergy?.(displayLevel);
          rafId = requestAnimationFrame(pumpEnergy);
        };
        rafId = requestAnimationFrame(pumpEnergy);
      } else {
        startSimulatedEnergy();
      }
      return true;
    } catch {
      stopWebAudio();
      return false;
    }
  };

  fetchController = new AbortController();
  void fetchTtsBuffer(cleanText, preset, fetchController)
    .then(async (buffer) => {
      fetchController = null;
      if (cancelled || doneCalled) return;
      if (buffer) {
        const played = await playDecodedAudio(buffer);
        if (played || cancelled || doneCalled) return;
      }
      playSpeechSynthesisFallback();
    })
    .catch(() => {
      fetchController = null;
      if (cancelled || doneCalled) return;
      playSpeechSynthesisFallback();
    });

  return cancel;
}
