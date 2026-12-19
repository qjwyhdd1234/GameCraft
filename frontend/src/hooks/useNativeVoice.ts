import { createStandbyListener, DEFAULT_WAKE_WORDS, formatMicError, matchClientSleepWord, playSiriChime, StandbyHandle } from "./siriWakeUtils";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import type { VoiceLiveStatus, VoiceLiveTranscript } from "../types";

function downsampleTo16kInt16(input: Float32Array, inRate: number): Int16Array {
  if (inRate === 16000) {
    const out = new Int16Array(input.length);
    for (let i = 0; i < input.length; i++) {
      const s = Math.max(-1, Math.min(1, input[i]));
      out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    return out;
  }
  const ratio = inRate / 16000;
  const newLen = Math.max(1, Math.floor(input.length / ratio));
  const out = new Int16Array(newLen);
  for (let i = 0; i < newLen; i++) {
    const start = Math.floor(i * ratio);
    const end = Math.min(input.length, Math.floor((i + 1) * ratio));
    let sum = 0;
    let cnt = 0;
    for (let j = start; j < end; j++) {
      sum += input[j];
      cnt++;
    }
    const sample = cnt > 0 ? sum / cnt : input[start] || 0;
    const s = Math.max(-1, Math.min(1, sample));
    out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  return out;
}

function bytesToBase64(bytes: Uint8Array): string {
  let bin = "";
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    bin += String.fromCharCode(...bytes.subarray(i, i + step));
  }
  return btoa(bin);
}

function base64ToUint8(b64: string): Uint8Array {
  const bin = atob(b64);
  const arr = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
  return arr;
}

export interface NativeVoiceController {
  active: boolean;
  connecting: boolean;
  micLevel: number;
  vadSpeaking: boolean;
  aiSpeaking: boolean;
  aiStreaming: boolean;
  gateState: "idle" | "guarding" | "hot_duplex" | string;
  hotRemainingSec: number;
  pttHeld: boolean;
  enrollingSec: number;
  lastTranscript: VoiceLiveTranscript | null;
  aiTranscript: string;
  error: string;
  start: () => Promise<void>;
  stop: () => void;
  toggle: () => Promise<void>;
  standby: boolean;
  siriAwake: boolean;
  startStandby: () => Promise<void>;
  wakeNow: (initialCmd?: string) => Promise<void>;
  enterSleep: (reason?: string) => Promise<void>;
  bargeIn: () => void;
  enrollVoiceprint5s: () => Promise<void>;
}

export function useNativeVoice(opts: {
  liveStatus: VoiceLiveStatus | null;
  onStatusRefresh: () => void;
  onToast: (msg: string) => void;
}): NativeVoiceController {
  const { liveStatus, onStatusRefresh, onToast } = opts;
  const onStatusRefreshRef = useRef(onStatusRefresh);
  onStatusRefreshRef.current = onStatusRefresh;
  const onToastRef = useRef(onToast);
  onToastRef.current = onToast;
  const lastMicEmitAtRef = useRef(0);
  const lastMicValRef = useRef(0);

  const [active, setActive] = useState(false);
  const [standby, setStandby] = useState(false);
  const standbyRef = useRef(false);
  const standbyHandleRef = useRef<StandbyHandle | null>(null);
  const pendingWakeCmdRef = useRef<string>("");
  const enterSleepRef = useRef<(reason?: string) => Promise<void>>(async () => {});
  const activeRef = useRef(false);
  const connectingRef = useRef(false);
  const sleepTimerRef = useRef<number | null>(null);
  const startStandbyRef = useRef<() => Promise<void>>(async () => {});
  const liveStatusRef = useRef(liveStatus);
  liveStatusRef.current = liveStatus;
  const [connecting, setConnecting] = useState(false);
  activeRef.current = active;
  connectingRef.current = connecting;
  const [micLevel, setMicLevel] = useState(0);
  const [vadSpeaking, setVadSpeaking] = useState(false);
  const [aiSpeaking, setAiSpeaking] = useState(false);
  const [aiStreaming, setAiStreaming] = useState(false);
  const [gateState, setGateState] = useState<string>("idle");
  const [hotRemainingSec, setHotRemainingSec] = useState<number>(0);
  const [pttHeld, setPttHeld] = useState(false);
  const [enrollingSec, setEnrollingSec] = useState(0);
  const [lastTranscript, setLastTranscript] = useState<VoiceLiveTranscript | null>(null);
  const [aiTranscript, setAiTranscript] = useState("");
  const [error, setError] = useState("");

  const wsRef = useRef<WebSocket | null>(null);
  const sessionGenRef = useRef<number>(0);
  const unmountedRef = useRef<boolean>(false);
  const streamRef = useRef<MediaStream | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const procRef = useRef<ScriptProcessorNode | null>(null);
  const playCtxRef = useRef<AudioContext | null>(null);
  const activeSourcesRef = useRef<Set<AudioBufferSourceNode>>(new Set());
  const nextPcmTimeRef = useRef<number>(0);
  const bargeFramesRef = useRef<number>(0);
  const aiSpeakingRef = useRef<boolean>(false);
  const aiStreamingRef = useRef<boolean>(false);
  const suppressedRef = useRef<boolean>(false);
  const aiTurnDoneRef = useRef<boolean>(false);
  const ttsEnabledRef = useRef<boolean>(false);
  const autoStartedRef = useRef<boolean>(false);
  const manualStoppedRef = useRef<boolean>(false);
  const lastThemeCmdAtRef = useRef<number>(0);
  const liveInputBufRef = useRef<string>("");
  ttsEnabledRef.current = Boolean(liveStatus?.settings?.ttsEnabled);

  suppressedRef.current = Boolean(liveStatus?.yieldedToExternal);

  const stopPlayback = useCallback(() => {
    activeSourcesRef.current.forEach((src) => {
      try {
        src.stop();
      } catch {}
    });
    activeSourcesRef.current.clear();
    nextPcmTimeRef.current = 0;
    aiSpeakingRef.current = false;
    setAiSpeaking(false);
  }, []);

  const ensurePlayCtx = useCallback(() => {
    if (!playCtxRef.current || playCtxRef.current.state === "closed") {
      playCtxRef.current = new AudioContext();
    }
    if (playCtxRef.current.state === "suspended") {
      playCtxRef.current.resume().catch(() => {});
    }
    return playCtxRef.current;
  }, []);

  const playMp3Base64 = useCallback(
    async (b64: string) => {
      try {
        stopPlayback();
        const ctx = ensurePlayCtx();
        const bytes = base64ToUint8(b64);
        const ab = new ArrayBuffer(bytes.byteLength);
        new Uint8Array(ab).set(bytes);
        const audioBuf = await ctx.decodeAudioData(ab);
        const src = ctx.createBufferSource();
        src.buffer = audioBuf;
        src.connect(ctx.destination);
        activeSourcesRef.current.add(src);
        aiSpeakingRef.current = true;
        setAiSpeaking(true);
        src.onended = () => {
          activeSourcesRef.current.delete(src);
          if (activeSourcesRef.current.size === 0) {
            aiSpeakingRef.current = false;
            setAiSpeaking(false);
          }
        };
        src.start();
      } catch {}
    },
    [ensurePlayCtx, stopPlayback]
  );

  const playPcm24Base64 = useCallback(
    (b64: string) => {
      try {
        const ctx = ensurePlayCtx();
        const bytes = base64ToUint8(b64);
        const i16 = new Int16Array(bytes.buffer, bytes.byteOffset, Math.floor(bytes.byteLength / 2));
        if (i16.length === 0) return;
        const f32 = new Float32Array(i16.length);
        for (let i = 0; i < i16.length; i++) f32[i] = i16[i] / 32768;
        const buf = ctx.createBuffer(1, f32.length, 24000);
        buf.copyToChannel(f32, 0);
        const src = ctx.createBufferSource();
        src.buffer = buf;
        src.connect(ctx.destination);
        const now = ctx.currentTime;
        const startAt = Math.max(now + 0.015, nextPcmTimeRef.current);
        nextPcmTimeRef.current = startAt + buf.duration;
        activeSourcesRef.current.add(src);
        aiSpeakingRef.current = true;
        setAiSpeaking(true);
        src.onended = () => {
          activeSourcesRef.current.delete(src);
          if (activeSourcesRef.current.size === 0) {
            aiSpeakingRef.current = false;
            setAiSpeaking(false);
          }
        };
        src.start(startAt);
      } catch {}
    },
    [ensurePlayCtx]
  );

  const stopStandbyOnly = useCallback(() => {
    if (sleepTimerRef.current !== null) { window.clearTimeout(sleepTimerRef.current); sleepTimerRef.current = null; }
    standbyRef.current = false;
    setStandby(false);
    try { standbyHandleRef.current?.stop(); } catch {}
    standbyHandleRef.current = null;
  }, []);

  const stopActiveOnly = useCallback(() => {
    sessionGenRef.current += 1;
    stopPlayback();
    try {
      procRef.current?.disconnect();
    } catch {}
    procRef.current = null;
    try {
      audioCtxRef.current?.close();
    } catch {}
    audioCtxRef.current = null;
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => {
        try {
          t.stop();
        } catch {}
      });
      streamRef.current = null;
    }
    if (wsRef.current) {
      const oldWs = wsRef.current;
      wsRef.current = null;
      try {
        oldWs.onopen = null; oldWs.onmessage = null; oldWs.onerror = null; oldWs.onclose = null;
        oldWs.close();
      } catch {}
    }
    activeRef.current = false;
    connectingRef.current = false;
    setActive(false);
    setConnecting(false);
    setMicLevel(0);
    setVadSpeaking(false);
    setGateState("idle");
    setHotRemainingSec(0);
    setPttHeld(false);
    aiTurnDoneRef.current = false;
    aiStreamingRef.current = false;
    setAiStreaming(false);
  }, [stopPlayback]);

  const stop = useCallback(() => {
    manualStoppedRef.current = true;
    stopStandbyOnly();
    stopActiveOnly();
  }, [stopStandbyOnly, stopActiveOnly]);

  // Smooth 1s UI countdown while in 20s Gemini 4 Live hot-duplex window
  useEffect(() => {
    if (gateState !== "hot_duplex" || hotRemainingSec <= 0) return;
    const t = window.setInterval(() => {
      setHotRemainingSec((s) => (s > 0 ? s - 1 : 0));
    }, 1000);
    return () => window.clearInterval(t);
  }, [gateState, hotRemainingSec > 0]);

  // Auto-yield built-in mic (both active duplex AND Siri standby!) whenever external voice connects
  useEffect(() => {
    if (!liveStatus?.yieldedToExternal) return;
    const extName = liveStatus.externalClientName || "外部总控";
    if (active) {
      stopActiveOnly();
      stopStandbyOnly();
      setGateState("yielded");
      onToast(`外部语音（${extName}）已连入，GameCraft 内置麦已自动退让（断开后自动恢复待机）`);
    } else if (standby) {
      stopStandbyOnly();
      setGateState("yielded");
      onToast(`外部语音（${extName}）已连入，内置唤醒待机已自动让麦`);
    }
  }, [liveStatus?.yieldedToExternal, liveStatus?.externalClientName, active, standby, stopActiveOnly, stopStandbyOnly, onToast]);

  const start = useCallback(async () => {
    if (activeRef.current || connectingRef.current) return;
    stopStandbyOnly();
    manualStoppedRef.current = false;
    connectingRef.current = true;
    if (suppressedRef.current) {
      onToastRef.current("当前有外部语音软件在线，内置麦已自动退让（断开外部语音即可启用内置麦）");
      return;
    }
    setError("");
    setLastTranscript(null);
    setAiTranscript("");
    aiTurnDoneRef.current = false;
    const gen = ++sessionGenRef.current;
    setConnecting(true);

    try {
      if (!navigator.mediaDevices?.getUserMedia) {
        throw new Error("当前环境不支持麦克风采集");
      }
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
          channelCount: 1,
        },
      });
      if (unmountedRef.current || gen !== sessionGenRef.current) {
        stream.getTracks().forEach((t) => { try { t.stop(); } catch {} });
        return;
      }
      streamRef.current = stream;

      const proto = window.location.protocol === "https:" ? "wss" : "ws";
      const ws = new WebSocket(`${proto}://${window.location.host}/ws/voice-live`);
      ws.binaryType = "arraybuffer";
      wsRef.current = ws;

      ws.onopen = () => {
        if (unmountedRef.current || gen !== sessionGenRef.current || wsRef.current !== ws) { try { ws.close(); } catch {} return; }
        setConnecting(false);
        activeRef.current = true;
      connectingRef.current = false;
      setActive(true);
        const ctx = new AudioContext();
        audioCtxRef.current = ctx;
        const source = ctx.createMediaStreamSource(stream);
        const proc = ctx.createScriptProcessor(2048, 1, 1);
        procRef.current = proc;

        let accum: number[] = [];
        const targetSamples = 1600; // 100ms @ 16kHz

        proc.onaudioprocess = (ev) => {
          if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
          if (suppressedRef.current) return;
          const input = ev.inputBuffer.getChannelData(0);
          // Energy meter for live Island waveform + instant client-side barge-in
          let sq = 0;
          for (let i = 0; i < input.length; i++) sq += input[i] * input[i];
          const rms = Math.sqrt(sq / Math.max(1, input.length));
          const rawNorm = Math.min(1, rms * 11);
          const norm = rawNorm < 0.025 ? 0 : Math.round(rawNorm * 20) / 20;
          const nowTs = performance.now();
          if (
            nowTs - lastMicEmitAtRef.current >= 100 &&
            Math.abs(norm - lastMicValRef.current) >= 0.045
          ) {
            lastMicEmitAtRef.current = nowTs;
            lastMicValRef.current = norm;
            setMicLevel(norm);
          }

          if ((aiSpeakingRef.current || aiStreamingRef.current) && rms > 0.048) {
            bargeFramesRef.current += 1;
            if (bargeFramesRef.current >= 2) {
              bargeFramesRef.current = 0;
              aiStreamingRef.current = false;
              setAiStreaming(false);
              stopPlayback();
              try {
                wsRef.current.send(JSON.stringify({ type: "barge_in" }));
              } catch {}
            }
          } else {
            bargeFramesRef.current = 0;
          }

          const pcm16 = downsampleTo16kInt16(input, ctx.sampleRate);
          for (let i = 0; i < pcm16.length; i++) accum.push(pcm16[i]);
          while (accum.length >= targetSamples) {
            const slice = new Int16Array(accum.slice(0, targetSamples));
            accum = accum.slice(targetSamples);
            try {
              wsRef.current.send(slice.buffer);
            } catch {}
          }
        };

        source.connect(proc);
        // Silent sink so ScriptProcessor ticks without echoing raw mic to speakers
        const gain = ctx.createGain();
        gain.gain.value = 0;
        proc.connect(gain);
        gain.connect(ctx.destination);
        const pendingCmd = pendingWakeCmdRef.current.trim();
        if (pendingCmd) {
          pendingWakeCmdRef.current = "";
          setTimeout(() => {
            try { if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "text_sim", text: pendingCmd })); } catch {}
          }, 180);
        }
        onStatusRefreshRef.current();
      };

      ws.onmessage = (ev) => {
        if (unmountedRef.current || gen !== sessionGenRef.current || wsRef.current !== ws) return;
        try {
          const msg = JSON.parse(String(ev.data || "{}"));
          if (msg.type === "ready" && msg.status?.gateState) {
            setGateState(String(msg.status.gateState));
            setHotRemainingSec(Number(msg.status.hotRemainingSec || 0));
          } else if (msg.type === "gate_state") {
            setGateState(String(msg.gateState || "guarding"));
            setHotRemainingSec(Number(msg.hotRemainingSec || 0));
          } else if (msg.type === "hot_window_closed") {
            setGateState("guarding");
            setHotRemainingSec(0);
          } else if (msg.type === "vad") {
            setVadSpeaking(Boolean(msg.speaking));
          } else if (msg.type === "transcript") {
            const incoming = String(msg.text || "");
            liveInputBufRef.current = (msg.append && (msg as any).liveInput ? liveInputBufRef.current + incoming : incoming).slice(-60);
            const probe = liveInputBufRef.current;
            const nowMs = Date.now();
            if (nowMs - lastThemeCmdAtRef.current > 2200) {
              const fire = (action: string, payload: Record<string, unknown>, cap: string) => {
                lastThemeCmdAtRef.current = nowMs;
                liveInputBufRef.current = "";
                fetch("/api/control/command", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action, payload, waitAck: false, source: "voice_fast" }) }).catch(() => {});
                setAiTranscript(cap);
              };
              const setTts = (en: boolean) => {
                lastThemeCmdAtRef.current = nowMs;
                liveInputBufRef.current = "";
                if (!en) stopPlayback();
                fetch("/api/voice/realtime/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ttsEnabled: en }) }).then(() => onStatusRefreshRef.current()).catch(() => {});
                setAiTranscript(en ? "已打开语音播报。" : "已切回仅文字静音模式。");
              };
              if (/(打开|开启|恢复).{0,4}(语音播报|播报|朗读|语音回复|声音)|^(开声|读出来|说话吧)$/.test(probe)) setTts(true);
              else if (/(关闭|关掉|停止).{0,4}(语音播报|播报|朗读|语音回复|声音)|^(静音|仅文字|只看文字|闭嘴|别说话|别读了)$/.test(probe)) setTts(false);
              else if (liveStatusRef.current?.settings?.wakeWordEnabled !== false && matchClientSleepWord(probe)) { lastThemeCmdAtRef.current = nowMs; liveInputBufRef.current = ""; setTimeout(() => { enterSleepRef.current("voice_sleep_word").catch(() => {}); }, 80); }
              else if (/(关闭|关掉|暂停|停止).{0,4}(语音|麦克风|监听|听写)|^(闭麦|先休息|暂停语音)$/.test(probe)) { lastThemeCmdAtRef.current = nowMs; liveInputBufRef.current = ""; if (liveStatusRef.current?.settings?.wakeWordEnabled !== false) { setTimeout(() => { enterSleepRef.current("voice_sleep_word").catch(() => {}); }, 80); } else { setAiTranscript("已声控关闭语音。"); setTimeout(() => { stop(); onToastRef.current("已声控关闭语音，点击灵动岛可随时开启"); }, 120); } }
              else if (/(浅色|亮色|白色|白天|日间)/.test(probe) && /(界面|主题|模式|背景|颜色|调成|切|换|变)/.test(probe)) fire("ui.set_theme", { theme: "light" }, "已切换为浅色主题。");
              else if (/(深色|暗色|黑色|夜间|黑夜)/.test(probe) && /(界面|主题|模式|背景|颜色|调成|切|换|变)/.test(probe)) fire("ui.set_theme", { theme: "dark" }, "已切换为深色主题。");
              else if (/(打开|开启|进入|看下|看看).{0,4}(设置|偏好|配置)/.test(probe)) fire("ui.toggle_panel", { panel: "settings", open: true }, "已打开设置。");
              else if (/(关闭|关掉|退出).{0,4}(设置|偏好|配置)/.test(probe)) fire("ui.toggle_panel", { panel: "settings", open: false }, "已关闭设置。");
              else if (/(打开|开启|进入|看下|看看).{0,4}(进化控制台|自进化|进化面板)/.test(probe)) fire("ui.toggle_panel", { panel: "evolution", open: true }, "已打开进化控制台。");
              else if (/(关闭|关掉|退出).{0,4}(进化控制台|自进化|进化面板)/.test(probe)) fire("ui.toggle_panel", { panel: "evolution", open: false }, "已关闭进化控制台。");
              else if (/(打开|展开|显示).{0,4}(侧边栏|历史列表|会话列表)/.test(probe)) fire("ui.toggle_panel", { panel: "sidebar", open: true }, "已展开侧边栏。");
              else if (/(关闭|关掉|收起|隐藏).{0,4}(侧边栏|历史列表|会话列表)/.test(probe)) fire("ui.toggle_panel", { panel: "sidebar", open: false }, "已收起侧边栏。");
              else if (/(收起|折叠|隐藏|关掉).{0,4}(右侧|右边|右栏|工作台)/.test(probe)) fire("ui.set_layout", { rightPaneCollapsed: true }, "已收起右侧工作台。");
              else if (/(展开|打开|显示).{0,4}(右侧|右边|右栏|工作台)/.test(probe)) fire("ui.set_layout", { rightPaneCollapsed: false }, "已展开右侧工作台。");
              else if (/(打开|切到|切换).{0,4}(网页伴侣|Gemini\s*网页)/i.test(probe)) fire("ui.set_left_view", { mode: "gemini_web" }, "已切到 Gemini 网页伴侣。");
              else if (/(关闭|关掉|退出).{0,4}(网页伴侣|Gemini\s*网页)|(回到|切回).{0,4}(统一对话|主对话)/i.test(probe)) fire("ui.set_left_view", { mode: "unified" }, "已切回统一对话。");
            }
            if (msg.append && (msg as any).liveInput) {
              setLastTranscript((prev) =>
                prev && (prev as any).liveInput
                  ? { ...prev, ...msg, text: `${prev.text || ""}${incoming}` }
                  : msg
              );
            } else {
              setLastTranscript(msg);
              if (msg.decision === "execute" && !(msg as any).liveInput) {
                aiTurnDoneRef.current = false;
                setAiTranscript("");
              }
            }
          } else if (msg.type === "ai_transcript") {
            const chunk = String(msg.text || "");
            if (chunk) {
              aiStreamingRef.current = true;
              setAiStreaming(true);
              setError("");
              if (!msg.append || aiTurnDoneRef.current) {
                aiTurnDoneRef.current = false;
                setAiTranscript(chunk);
              } else {
                setAiTranscript((prev) => prev + chunk);
              }
            }
          } else if (msg.type === "ai_transcript_done") {
            aiTurnDoneRef.current = true;
            aiStreamingRef.current = false;
            setAiStreaming(false);
          } else if (msg.type === "reply") {
            if (msg.spokenSummary) {
              setError("");
              aiTurnDoneRef.current = true;
              setAiTranscript(String(msg.spokenSummary));
            }
          } else if (msg.type === "tts_audio" && msg.data) {
            if (ttsEnabledRef.current) playMp3Base64(String(msg.data));
          } else if (msg.type === "pcm24_audio" && msg.data) {
            setHotRemainingSec(20);
            if (ttsEnabledRef.current) playPcm24Base64(String(msg.data));
          } else if (msg.type === "interrupted") {
            aiStreamingRef.current = false;
            setAiStreaming(false);
            stopPlayback();
          } else if (msg.type === "gemini_live_connected") {
            if (msg.fusionHot) {
              setGateState("hot_duplex");
              setHotRemainingSec(20);
            } else {
              onToastRef.current(`Gemini Live 全双工已就绪（${msg.model || "gemini-4-live"}），直接开口即可`);
            }
          } else if (msg.type === "wake_triggered") {
            if (liveStatusRef.current?.settings?.wakeChimeEnabled !== false) playSiriChime("wake");
          } else if (msg.type === "sleep_triggered") {
            if (liveStatusRef.current?.settings?.wakeWordEnabled !== false) enterSleepRef.current(String(msg.reason || "voice_sleep_word")).catch(() => {});
          } else if (msg.type === "live_fallback" && msg.message) {
            onToastRef.current(String(msg.message));
          } else if (msg.type === "asr_empty" && msg.error) {
            setError(String(msg.error));
            onToastRef.current(String(msg.error));
          } else if (msg.type === "error" && (msg.message || msg.error)) {
            const em = String(msg.message || msg.error);
            setError(em);
            onToastRef.current(`实时语音提示：${em}`);
          }
        } catch {}
      };

      ws.onerror = () => {
        if (unmountedRef.current || gen !== sessionGenRef.current || wsRef.current !== ws) return;
        setError("实时语音连接异常");
      };

      ws.onclose = () => {
        if (unmountedRef.current || gen !== sessionGenRef.current || wsRef.current !== ws) return;
        stopActiveOnly();
        setError("实时语音连接已断开");
        onStatusRefreshRef.current();
      };
    } catch (e: any) {
      if (unmountedRef.current || gen !== sessionGenRef.current) return;
      const raw = String(e?.message || e || "");
      const name = String(e?.name || "");
      const low = raw.toLowerCase();
      let msg = raw;
      if (low.includes("permission denied by system") || (name === "NotAllowedError" && low.includes("system"))) {
        msg = "系统已禁止麦克风访问（请在 Windows 设置 → 隐私和安全性 → 麦克风中开启）";
      } else if (name === "NotAllowedError" || name === "PermissionDeniedError" || low.includes("permission denied")) {
        msg = "麦克风权限被拒绝，请在系统隐私设置中允许应用访问麦克风";
      } else if (name === "NotFoundError" || name === "DevicesNotFoundError") {
        msg = "未检测到可用麦克风设备，请检查麦克风连接";
      } else if (name === "NotReadableError" || name === "TrackStartError") {
        msg = "麦克风正被其他程序占用，请关闭占用后重试";
      }
      setError(msg);
      onToastRef.current(`开启麦克风失败：${msg}`);
      stop();
    }
  }, [active, connecting, playMp3Base64, playPcm24Base64, stop, stopActiveOnly, stopPlayback]);

  const wakeNow = useCallback(async (initialCmd?: string) => {
    stopStandbyOnly(); manualStoppedRef.current = false;
    if (liveStatusRef.current?.settings?.wakeChimeEnabled !== false) playSiriChime("wake");
    pendingWakeCmdRef.current = (initialCmd || "").trim();
    setAiTranscript(pendingWakeCmdRef.current ? "" : "我在听，请说…");
    await start();
  }, [start, stopStandbyOnly]);

  const startStandby = useCallback(async () => {
    if (unmountedRef.current || standbyRef.current || activeRef.current || connectingRef.current || liveStatusRef.current?.yieldedToExternal) return;
    manualStoppedRef.current = false;
    setError("");
    try {
      standbyRef.current = true; setStandby(true); setGateState("guarding");
      const h = await createStandbyListener({
        getWakeWords: () => liveStatusRef.current?.settings?.wakeWords || DEFAULT_WAKE_WORDS,
        downsample: downsampleTo16kInt16,
        onLevel: (lvl) => setMicLevel(lvl),
        onWake: (rem) => { wakeNow(rem).catch(() => {}); },
      });
      if (unmountedRef.current || !standbyRef.current || activeRef.current || connectingRef.current || liveStatusRef.current?.yieldedToExternal) {
        h.stop();
        if (standbyRef.current) { standbyRef.current = false; setStandby(false); }
        return;
      }
      standbyHandleRef.current = h;
    } catch (e: any) {
      manualStoppedRef.current = true;
      const msg = formatMicError(e); setError(msg); onToastRef.current(`开启待机监听失败：${msg}`); stopStandbyOnly();
    }
  }, [stopStandbyOnly, wakeNow]);
  startStandbyRef.current = startStandby;

  const enterSleep = useCallback(async (_reason?: string) => {
    if (liveStatusRef.current?.settings?.wakeChimeEnabled !== false) playSiriChime("sleep");
    stopActiveOnly(); setAiTranscript("");
    if (sleepTimerRef.current !== null) { window.clearTimeout(sleepTimerRef.current); sleepTimerRef.current = null; }
    if (liveStatusRef.current?.settings?.wakeWordEnabled !== false && !manualStoppedRef.current && !liveStatusRef.current?.yieldedToExternal) {
      sleepTimerRef.current = window.setTimeout(() => {
        sleepTimerRef.current = null;
        startStandbyRef.current().catch(() => {});
      }, 160);
    }
  }, [stopActiveOnly]);
  enterSleepRef.current = enterSleep;

  useEffect(() => {
    if (liveStatus?.settings?.wakeWordEnabled === false || !active || connecting || vadSpeaking || aiStreaming || aiSpeaking) return;
    const t = window.setTimeout(() => { enterSleep("auto_idle").catch(() => {}); }, 15000);
    return () => window.clearTimeout(t);
  }, [liveStatus?.settings?.wakeWordEnabled, active, connecting, vadSpeaking, aiStreaming, aiSpeaking, enterSleep]);

  const toggle = useCallback(async () => {
    if (liveStatus?.settings?.wakeWordEnabled !== false) {
      if (active || connecting) await enterSleep("manual");
      else if (standby) await wakeNow();
      else { manualStoppedRef.current = false; await startStandby(); }
    } else {
      if (active || connecting) { manualStoppedRef.current = true; stop(); }
      else { manualStoppedRef.current = false; await start(); }
    }
  }, [liveStatus?.settings?.wakeWordEnabled, active, connecting, standby, enterSleep, wakeNow, startStandby, start, stop]);

  useEffect(() => {
    if (manualStoppedRef.current || !liveStatus || liveStatus.yieldedToExternal || active || connecting || standby) return;
    if (liveStatus.settings?.wakeWordEnabled !== false) {
      autoStartedRef.current = true;
      startStandbyRef.current().catch(() => {});
      return;
    }
    if (autoStartedRef.current || !liveStatus.settings?.hasGeminiKey) return;
    autoStartedRef.current = true;
    start().catch(() => {});
  }, [liveStatus?.settings?.hasGeminiKey, liveStatus?.settings?.wakeWordEnabled, liveStatus?.yieldedToExternal, active, connecting, standby, start]);

  // Global Alt+Space hotkey (Push-To-Talk when in push_to_talk mode, quick toggle when inactive)
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(e.altKey && e.code === "Space") || e.repeat) return;
      e.preventDefault();
      const mode = liveStatus?.settings?.listenMode || "always_on";
      if (mode === "push_to_talk") {
        if (!active) {
          start();
        } else if (wsRef.current?.readyState === WebSocket.OPEN) {
          setPttHeld(true);
          wsRef.current.send(JSON.stringify({ type: "ptt_start" }));
        }
      } else {
        toggle();
      }
    };
    const onKeyUp = (e: KeyboardEvent) => {
      if (e.code !== "Space" && e.key !== "Alt") return;
      if (!pttHeld) return;
      setPttHeld(false);
      if (wsRef.current?.readyState === WebSocket.OPEN) {
        wsRef.current.send(JSON.stringify({ type: "ptt_end" }));
      }
    };
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("keyup", onKeyUp);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("keyup", onKeyUp);
    };
  }, [active, liveStatus?.settings?.listenMode, pttHeld, start, toggle]);

  // 5-second Owner Voiceprint Enrollment directly from WebView2 microphone!
  const enrollVoiceprint5s = useCallback(async () => {
    if (enrollingSec > 0) return;
    if (!liveStatus?.models?.speakerModelReady) {
      onToast("请先点击「下载本地语音模型」下载 3D-Speaker 声纹模型（28MB）");
      return;
    }
    let recStream: MediaStream | null = null;
    let recCtx: AudioContext | null = null;
    try {
      recStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      });
      recCtx = new AudioContext();
      const src = recCtx.createMediaStreamSource(recStream);
      const proc = recCtx.createScriptProcessor(2048, 1, 1);
      const chunks: Int16Array[] = [];
      proc.onaudioprocess = (ev) => {
        chunks.push(downsampleTo16kInt16(ev.inputBuffer.getChannelData(0), recCtx!.sampleRate));
      };
      const gain = recCtx.createGain();
      gain.gain.value = 0;
      src.connect(proc);
      proc.connect(gain);
      gain.connect(recCtx.destination);

      onToast("请正常语速说 5 秒话（中英文皆可），正在录入你的专属声纹…");
      for (let s = 5; s >= 1; s--) {
        setEnrollingSec(s);
        await new Promise((r) => setTimeout(r, 1000));
      }
      setEnrollingSec(0);
      proc.disconnect();

      const totalLen = chunks.reduce((acc, c) => acc + c.length, 0);
      const merged = new Int16Array(totalLen);
      let off = 0;
      for (const c of chunks) {
        merged.set(c, off);
        off += c.length;
      }
      const b64 = bytesToBase64(new Uint8Array(merged.buffer));
      const res = await api.enrollVoiceprintPcm(b64);
      if (res.ok) {
        onToast(res.spokenSummary || "主人声纹已锁定！旁人与手机外放将自动忽略");
        onStatusRefresh();
      } else {
        onToast(`声纹录入失败：${res.error || "请重试"}`);
      }
    } catch (e: any) {
      setEnrollingSec(0);
      onToast(`无法录音录入声纹：${e?.message || String(e)}`);
    } finally {
      try {
        recCtx?.close();
      } catch {}
      recStream?.getTracks().forEach((t) => {
        try {
          t.stop();
        } catch {}
      });
    }
  }, [enrollingSec, liveStatus?.models?.speakerModelReady, onStatusRefresh, onToast]);

  const bargeIn = useCallback(() => {
    aiStreamingRef.current = false;
    setAiStreaming(false);
    stopPlayback();
    try { if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) wsRef.current.send(JSON.stringify({ type: "barge_in" })); } catch {}
  }, [stopPlayback]);

  useEffect(() => { unmountedRef.current = false; return () => { unmountedRef.current = true; stop(); }; }, [stop]);

  return {
    active,
    standby,
    siriAwake: Boolean(active && !standby),
    connecting,
    micLevel,
    vadSpeaking,
    aiSpeaking,
    aiStreaming,
    gateState,
    hotRemainingSec,
    pttHeld,
    enrollingSec,
    lastTranscript,
    aiTranscript,
    error,
    start,
    stop,
    toggle,
    startStandby,
    wakeNow,
    enterSleep,
    bargeIn,
    enrollVoiceprint5s,
  };
}
