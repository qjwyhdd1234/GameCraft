import { createStandbyListener, DEFAULT_WAKE_WORDS, formatMicError, matchClientSleepWord, playSiriChime, StandbyHandle } from "./siriWakeUtils";
import { connectJarvisHoloChain, isHoloDspVoice } from "../utils/jarvisAudio";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, withWsAuthToken } from "../api";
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
  connectedModel: string;
  voiceNotice: string;
  responseMs: number | null;
  waitingForReply: boolean;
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
  onboarding?: boolean;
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
  const startStandbyRef = useRef<(opts?: { silent?: boolean }) => Promise<void>>(async () => {});
  const liveStatusRef = useRef(liveStatus);
  liveStatusRef.current = liveStatus;
  const [connecting, setConnecting] = useState(false);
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
  const [connectedModel, setConnectedModel] = useState("");
  const [voiceNotice, setVoiceNotice] = useState("");
  const [responseMs, setResponseMs] = useState<number | null>(null);
  const [waitingForReply, setWaitingForReply] = useState(false);
  const turnStart = useRef<number | null>(null);
  const standbyId = useRef(0);
  const pttDown = useRef(false);
  const beginTurn = useCallback(() => {
    turnStart.current = performance.now();
    setWaitingForReply(true);
    setResponseMs(null);
  }, []);
  const finishTurn = useCallback(() => {
    if (turnStart.current !== null) {
      setResponseMs(Math.round(performance.now() - turnStart.current));
      turnStart.current = null;
    }
    setWaitingForReply(false);
  }, []);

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
  const aiChunkBufRef = useRef<string>("");
  const aiChunkTimerRef = useRef<number | null>(null);
  const connectTimerRef = useRef<number | null>(null);
  const captureWatchdogRef = useRef<number | null>(null);
  const clearStartTimers = useCallback(() => {
    if (connectTimerRef.current !== null) {
      window.clearTimeout(connectTimerRef.current);
      connectTimerRef.current = null;
    }
    if (captureWatchdogRef.current !== null) {
      window.clearTimeout(captureWatchdogRef.current);
      captureWatchdogRef.current = null;
    }
  }, []);
  const clearAiChunkBuf = useCallback(() => {
    if (aiChunkTimerRef.current !== null) { window.clearTimeout(aiChunkTimerRef.current); aiChunkTimerRef.current = null; }
    aiChunkBufRef.current = "";
  }, []);
  const flushAiChunkBuf = useCallback(() => {
    if (aiChunkTimerRef.current !== null) { window.clearTimeout(aiChunkTimerRef.current); aiChunkTimerRef.current = null; }
    const pending = aiChunkBufRef.current;
    if (!pending) return;
    aiChunkBufRef.current = "";
    setAiTranscript((prev) => prev + pending);
  }, []);
  const ttsEnabledRef = useRef<boolean>(false);
  const autoStartedRef = useRef<boolean>(false);
  const manualStoppedRef = useRef<boolean>(false);
  const liveInputBufRef = useRef<string>("");
  ttsEnabledRef.current = Boolean(liveStatus?.settings?.ttsEnabled);

  const [recordingProfile, setRecordingProfile] = useState(false);
  const micReserved = !!opts.onboarding || recordingProfile;
  suppressedRef.current = Boolean(liveStatus?.yieldedToExternal || micReserved);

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
    async (b64: string, holoDsp?: boolean) => {
      try {
        stopPlayback();
        const ctx = ensurePlayCtx();
        const bytes = base64ToUint8(b64);
        const ab = new ArrayBuffer(bytes.byteLength);
        new Uint8Array(ab).set(bytes);
        const audioBuf = await ctx.decodeAudioData(ab);
        const src = ctx.createBufferSource();
        src.buffer = audioBuf;
        const useHolo = typeof holoDsp === "boolean"
          ? holoDsp
          : isHoloDspVoice(liveStatusRef.current?.settings?.ttsVoice);
        const chain = connectJarvisHoloChain(ctx, src, { enabled: useHolo });
        activeSourcesRef.current.add(src);
        aiSpeakingRef.current = true;
        setAiSpeaking(true);
        src.onended = () => {
          try { chain.disconnect(); } catch {}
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
    standbyId.current += 1;
    standbyRef.current = false;
    setStandby(false);
    try { standbyHandleRef.current?.stop(); } catch {}
    standbyHandleRef.current = null;
  }, []);

  const stopActiveOnly = useCallback(() => {
    sessionGenRef.current += 1;
    clearStartTimers();
    clearAiChunkBuf();
    stopPlayback();
    if (playCtxRef.current) {
      try {
        playCtxRef.current.close().catch(() => {});
      } catch {}
      playCtxRef.current = null;
    }
    try {
      if (procRef.current) procRef.current.onaudioprocess = null;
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
    turnStart.current = null;
    setWaitingForReply(false);
    setConnectedModel("");
    setVoiceNotice("");
    liveInputBufRef.current = "";
    pttDown.current = false;
    setGateState("idle");
    setHotRemainingSec(0);
    setPttHeld(false);
    aiTurnDoneRef.current = false;
    aiStreamingRef.current = false;
    setAiStreaming(false);
  }, [clearAiChunkBuf, clearStartTimers, stopPlayback]);

  const stop = useCallback(() => {
    manualStoppedRef.current = true;
    pendingWakeCmdRef.current = "";
    setLastTranscript(null);
    setAiTranscript("");
    stopStandbyOnly();
    stopActiveOnly();
  }, [stopStandbyOnly, stopActiveOnly]);

  useEffect(() => {
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
      if (sleepTimerRef.current !== null) window.clearTimeout(sleepTimerRef.current);
      stopStandbyOnly();
      stopActiveOnly();
    };
  }, [stopActiveOnly, stopStandbyOnly]);

  useEffect(() => {
    if (!micReserved) return;
    pendingWakeCmdRef.current = "";
    autoStartedRef.current = false;
    stopStandbyOnly();
    stopActiveOnly();
  }, [micReserved, stopActiveOnly, stopStandbyOnly]);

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
    if (active || connecting) {
      pendingWakeCmdRef.current = "";
      autoStartedRef.current = false;
      stopActiveOnly();
      stopStandbyOnly();
      setGateState("yielded");
      onToast(`外部语音（${extName}）已连入，GameCraft 内置麦已自动退让（断开后自动恢复待机）`);
    } else if (standby) {
      stopStandbyOnly();
      setGateState("yielded");
      onToast(`外部语音（${extName}）已连入，内置唤醒待机已自动让麦`);
    }
  }, [liveStatus?.yieldedToExternal, liveStatus?.externalClientName, active, connecting, standby, stopActiveOnly, stopStandbyOnly, onToast]);

  const start = useCallback(async () => {
    if (activeRef.current || connectingRef.current) return;
    if (micReserved) return;
    if (suppressedRef.current) {
      onToastRef.current("当前有外部语音软件在线，内置麦已自动退让（断开外部语音即可启用内置麦）");
      return;
    }
    const handoff = standbyHandleRef.current?.take();
    stopStandbyOnly();
    manualStoppedRef.current = false;
    connectingRef.current = true;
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
      const stream = handoff?.stream ?? await navigator.mediaDevices.getUserMedia({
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
      if (handoff) {
        audioCtxRef.current = handoff.ctx;
        procRef.current = handoff.proc;
      }

      const proto = window.location.protocol === "https:" ? "wss" : "ws";
      const ws = new WebSocket(withWsAuthToken(`${proto}://${window.location.host}/ws/voice-live`));
      ws.binaryType = "arraybuffer";
      wsRef.current = ws;

      const captureError = (reason: string) => {
        if (sessionGenRef.current !== gen || unmountedRef.current || wsRef.current !== ws) return;
        stop();
        setError(reason);
        onToastRef.current(reason);
      };
      clearStartTimers();
      connectTimerRef.current = window.setTimeout(() => {
        connectTimerRef.current = null;
        if (ws.readyState === WebSocket.CONNECTING) captureError("语音服务连接超时，请点击麦克风重新开启。");
      }, 5000);
      ws.onopen = () => {
        if (connectTimerRef.current !== null) {
          window.clearTimeout(connectTimerRef.current);
          connectTimerRef.current = null;
        }
        if (unmountedRef.current || gen !== sessionGenRef.current || wsRef.current !== ws) { try { ws.close(); } catch {} return; }
        setConnecting(false);
        activeRef.current = true;
        connectingRef.current = false;
        setActive(true);
        setGateState(liveStatusRef.current?.settings?.engine === "gemini_live" ? "connecting" : "guarding");
        let ctx: AudioContext;
        try {
          ctx = handoff?.ctx ?? new AudioContext();
          audioCtxRef.current = ctx;
          if (ctx.state === "suspended" || String(ctx.state) === "interrupted") {
            void ctx.resume().catch(() => captureError("音频采集暂停，请点击麦克风重新开启。"));
          }
        } catch {
          captureError("无法启动音频采集，请检查麦克风权限。");
          return;
        }
        let captured = false;
        captureWatchdogRef.current = window.setTimeout(() => {
          captureWatchdogRef.current = null;
          if (!captured) captureError("未收到麦克风音频，请检查输入设备和麦克风权限。");
        }, 3500);
        for (const track of stream.getTracks()) {
          track.onended = () => captureError("麦克风已断开，请重新选择输入设备。");
        }
        const proc = handoff?.proc ?? ctx.createScriptProcessor(2048, 1, 1);
        procRef.current = proc;

        let accum: number[] = [];
        const targetSamples = 1600; // 100ms @ 16kHz

        const sendPcm = (pcm16: Int16Array) => {
          for (let i = 0; i < pcm16.length; i++) accum.push(pcm16[i]);
          while (accum.length >= targetSamples && ws.readyState === WebSocket.OPEN) {
            ws.send(new Int16Array(accum.splice(0, targetSamples)).buffer);
          }
        };
        proc.onaudioprocess = (ev) => {
          if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
          captured = true;
          if (suppressedRef.current) return;
          if (liveStatusRef.current?.settings?.listenMode === "push_to_talk" && !pttDown.current) return;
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

          try { sendPcm(downsampleTo16kInt16(input, ctx.sampleRate)); }
          catch { captureError("麦克风数据发送失败，请重新开启语音。"); }
        };

        if (!handoff) {
          const source = ctx.createMediaStreamSource(stream);
          const gain = ctx.createGain();
          gain.gain.value = 0;
          source.connect(proc);
          proc.connect(gain);
          gain.connect(ctx.destination);
        }
        const pendingCmd = pendingWakeCmdRef.current.trim();
        pendingWakeCmdRef.current = "";
        if (pendingCmd) beginTurn();
        // Standby already consumed the wake word. Send the remainder exactly once,
        // before the first audio frame, including when a session starts by tapping.
        ws.send(JSON.stringify({ type: "voice_awake", text: pendingCmd }));
        if (pttDown.current) ws.send(JSON.stringify({ type: "ptt_start" }));
        if (handoff && !suppressedRef.current && liveStatusRef.current?.settings?.listenMode !== "push_to_talk") {
          for (const part of handoff.pending) sendPcm(part);
          handoff.pending.length = 0;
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
            liveInputBufRef.current = "";
            aiTurnDoneRef.current = true;
            aiStreamingRef.current = false;
            setAiStreaming(false);
            finishTurn();
            if (msg.reason === "bystander_voiceprint_detected") {
              stopPlayback();
              setAiTranscript("");
              setLastTranscript(null);
              setError("声纹未匹配，已停止实时对话。请在灵动岛重录声纹。");
            }
            setConnectedModel("");
            setGateState("guarding");
            setHotRemainingSec(0);
          } else if (msg.type === "vad") {
            setVadSpeaking(Boolean(msg.speaking));
            if (msg.speaking) {
              setError("");
              setAiTranscript("");
              setLastTranscript(null);
            } else if (!msg.discarded) beginTurn();
            else { finishTurn(); setError("语音太短，没听清，请再说一次。"); }
          } else if (msg.type === "recognized" && msg.text) {
            setLastTranscript({ speaker: "owner", at: Date.now() / 1000, text: String(msg.text) });
          } else if (msg.type === "transcript") {
            const incoming = String(msg.text || "");
            const startOfLiveInput = msg.liveInput && (!msg.append || !liveInputBufRef.current);
            liveInputBufRef.current = (msg.append && (msg as any).liveInput ? liveInputBufRef.current + incoming : incoming).slice(-60);
            // Only the backend executes actions. Partial cloud transcripts and
            // bystander speech must not issue duplicate or unconfirmed UI commands.
            if (msg.decision === "ignore" || msg.speaker === "other") {
              finishTurn();
              if (msg.speaker === "other") {
                setLastTranscript(null);
                setError("声纹未匹配，未执行指令。请在灵动岛重录声纹。");
              } else if (msg.gateSource !== "wake_standby") {
                setLastTranscript({ ...msg, text: incoming + " · 未识别为指令" });
              }
              return;
            }
            setError("");
            if (msg.decision === "suggest") finishTurn();
            else if (turnStart.current === null) beginTurn();
            if (msg.liveInput && matchClientSleepWord(liveInputBufRef.current)) {
              if (liveStatusRef.current?.settings?.wakeWordEnabled !== false) {
                void enterSleepRef.current("voice_sleep_word");
              } else {
                stop();
                onToastRef.current("已退出实时语音对话");
              }
              return;
            }
            if (startOfLiveInput) {
              setAiTranscript("");
              setLastTranscript(msg);
            } else if (msg.append && msg.liveInput) {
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
          } else if (msg.type === "tool_executed") {
            const summary = String(msg.result?.spokenSummary || "").trim();
            if (summary && !aiStreamingRef.current) { clearAiChunkBuf(); finishTurn(); setError(""); setAiTranscript(summary); }
          } else if (msg.type === "ai_transcript") {
            const chunk = String(msg.text || "");
            if (chunk) {
              finishTurn(); liveInputBufRef.current = ""; aiStreamingRef.current = true; setAiStreaming(true); setError("");
              if (!msg.append || aiTurnDoneRef.current) { clearAiChunkBuf(); aiTurnDoneRef.current = false; setAiTranscript(chunk); }
              else {
                aiChunkBufRef.current += chunk;
                if (aiChunkBufRef.current.length >= 10 || /[，。！？；：、\n,.!?;:]$/.test(aiChunkBufRef.current)) flushAiChunkBuf();
                else if (aiChunkTimerRef.current === null) aiChunkTimerRef.current = window.setTimeout(flushAiChunkBuf, 160);
              }
            }
          } else if (msg.type === "ai_transcript_done") {
            flushAiChunkBuf();
            finishTurn();
            liveInputBufRef.current = "";
            aiTurnDoneRef.current = true;
            aiStreamingRef.current = false;
            setAiStreaming(false);
          } else if (msg.type === "reply") {
            clearAiChunkBuf();
            finishTurn();
            aiStreamingRef.current = false;
            setAiStreaming(false);
            if (msg.result?.voiceStop) { stop(); return; }
            if (msg.spokenSummary) {
              setError("");
              aiTurnDoneRef.current = true;
              setAiTranscript(String(msg.spokenSummary));
            }
          } else if (msg.type === "tts_audio" && msg.data) {
            if (ttsEnabledRef.current) {
              playMp3Base64(String(msg.data), typeof msg.holoDsp === "boolean" ? msg.holoDsp : undefined);
            }
          } else if (msg.type === "pcm24_audio" && msg.data) {
            setHotRemainingSec(20);
            if (ttsEnabledRef.current) playPcm24Base64(String(msg.data));
          } else if (msg.type === "interrupted") {
            clearAiChunkBuf();
            liveInputBufRef.current = "";
            aiTurnDoneRef.current = true;
            aiStreamingRef.current = false;
            setAiStreaming(false);
            finishTurn();
            stopPlayback();
          } else if (msg.type === "gemini_live_connected") {
            setConnectedModel(String(msg.model || ""));
            setGateState("hot_duplex");
            setVoiceNotice("");
            setError("");
            if (msg.fusionHot) {
              setGateState("hot_duplex");
              setHotRemainingSec(20);
            } else {
              onToastRef.current(`Gemini Live 全双工已就绪（${msg.model || "gemini-4-live"}），直接开口即可`);
            }
          } else if (msg.type === "wake_triggered") {
            if (liveStatusRef.current?.settings?.wakeChimeEnabled !== false) playSiriChime("wake");
          } else if (msg.type === "sleep_triggered") {
            if (liveStatusRef.current?.settings?.wakeWordEnabled !== false) {
              enterSleepRef.current(String(msg.reason || "voice_sleep_word")).catch(() => {});
            } else {
              stop();
              onToastRef.current("已退出实时语音对话");
            }
          } else if (msg.type === "live_fallback" && msg.message) {
            if (msg.model === "local_hybrid") {
              setConnectedModel("");
              setGateState("guarding");
            }
            setVoiceNotice(String(msg.message));
            onToastRef.current(String(msg.message));
          } else if (msg.type === "asr_empty") {
            turnStart.current = null;
            setWaitingForReply(false);
            setVadSpeaking(false);
            setError(String(msg.error || "没听清，请再说一次。"));
            onToastRef.current(String(msg.error || "没听清，请再说一次。"));
          } else if (msg.type === "error" && (msg.message || msg.error)) {
            const em = String(msg.message || msg.error);
            finishTurn();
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
        msg = "系统已禁止麦克风访问，请在系统隐私设置里允许 GameCraft 使用麦克风。";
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
  }, [micReserved, beginTurn, finishTurn, playMp3Base64, playPcm24Base64, stop, stopActiveOnly, stopPlayback]);

  const wakeNow = useCallback(async (initialCmd?: string) => {
    if (suppressedRef.current) return;
    manualStoppedRef.current = false;
    if (liveStatusRef.current?.settings?.wakeChimeEnabled !== false) playSiriChime("wake");
    pendingWakeCmdRef.current = (initialCmd || "").trim();
    await start();
  }, [start]);

  const startStandby = useCallback(async (opts?: { silent?: boolean }) => {
    const silent = Boolean(opts?.silent);
    if (unmountedRef.current || standbyRef.current || activeRef.current || connectingRef.current || suppressedRef.current) return;
    if (!silent) manualStoppedRef.current = false;
    if (!silent) setError("");
    const generation = ++standbyId.current;
    try {
      standbyRef.current = true; setStandby(true); setGateState("guarding");
      const h = await createStandbyListener({
        localModelReady: liveStatusRef.current?.models?.senseVoiceReady,
        getWakeWords: () => liveStatusRef.current?.settings?.wakeWords || DEFAULT_WAKE_WORDS,
        downsample: downsampleTo16kInt16,
        onLevel: (lvl) => { if (generation === standbyId.current) setMicLevel(lvl); },
        onError: (message) => {
          if (generation !== standbyId.current) return;
          if (!silent || !/权限|permission|denied|notallowed/i.test(message)) {
            setError(message);
          }
        },
        onWake: (rem) => {
          if (generation === standbyId.current && !manualStoppedRef.current && !suppressedRef.current) void wakeNow(rem);
        },
      });
      if (generation !== standbyId.current) { h.stop(); return; }
      if (unmountedRef.current || !standbyRef.current || activeRef.current || connectingRef.current || liveStatusRef.current?.yieldedToExternal) {
        h.stop();
        if (standbyRef.current) { standbyRef.current = false; setStandby(false); }
        return;
      }
      standbyHandleRef.current = h;
    } catch (e: any) {
      if (generation !== standbyId.current) return;
      manualStoppedRef.current = true;
      const msg = formatMicError(e);
      if (!silent || !/权限|permission|denied|notallowed/i.test(msg)) {
        setError(msg);
        onToastRef.current(`开启待机监听失败：${msg}`);
      }
      stopStandbyOnly();
    }
  }, [stopStandbyOnly, wakeNow]);
  startStandbyRef.current = startStandby;

  const enterSleep = useCallback(async (reason?: string) => {
    if (liveStatusRef.current?.settings?.wakeChimeEnabled !== false) playSiriChime("sleep");
    setLastTranscript(null);
    setAiTranscript("");
    stopActiveOnly();
    if (reason === "voice_sleep_word") onToastRef.current("已退出对话，回到唤醒词待机");
    if (sleepTimerRef.current !== null) { window.clearTimeout(sleepTimerRef.current); sleepTimerRef.current = null; }
    if (liveStatusRef.current?.settings?.wakeWordEnabled !== false && !manualStoppedRef.current && !liveStatusRef.current?.yieldedToExternal) {
      sleepTimerRef.current = window.setTimeout(() => {
        sleepTimerRef.current = null;
        if (!manualStoppedRef.current && liveStatusRef.current?.settings?.wakeWordEnabled !== false) void startStandbyRef.current();
      }, 160);
    }
  }, [stopActiveOnly]);
  enterSleepRef.current = enterSleep;

  useEffect(() => {
    if (liveStatus?.settings?.wakeWordEnabled === false || !active || connecting || vadSpeaking || aiStreaming || aiSpeaking) return;
    if (waitingForReply || gateState === "connecting" || pttHeld) return;
    const t = window.setTimeout(() => { enterSleep("auto_idle").catch(() => {}); }, 20000);
    return () => window.clearTimeout(t);
  }, [liveStatus?.settings?.wakeWordEnabled, active, connecting, vadSpeaking, aiStreaming, aiSpeaking, enterSleep, waitingForReply, gateState, pttHeld, aiTranscript, lastTranscript]);

  useEffect(() => {
    if (!waitingForReply) return;
    const timer = window.setTimeout(() => {
      turnStart.current = null;
      setWaitingForReply(false);
      setVoiceNotice("尚未收到回复，请检查连接或任务进度。");
    }, 25000);
    return () => clearTimeout(timer);
  }, [waitingForReply]);

  // A switch is a reconnect, not an explicit stop. Wait for settings saved
  // by the server; a failed save must leave the current session intact.
  const settings = liveStatus?.settings;
  const warming = useRef(false);
  useEffect(() => {
    if (warming.current || (!standby && (!active || settings?.engine === "gemini_live"))) return;
    warming.current = true;
    void api.prepareVoice().then(result => {
      warming.current = result.ok;
    }).catch(() => { warming.current = false; });
  }, [standby, active, settings?.engine]);
  const connectionKey = settings && JSON.stringify([settings.engine, settings.liveModel,
    settings.listenMode, settings.wakeWordEnabled, settings.hasGeminiKey]);
  const previousKey = useRef(connectionKey);
  useEffect(() => {
    if (!connectionKey) return;
    const previous = previousKey.current;
    previousKey.current = connectionKey;
    if (!previous || previous === connectionKey || manualStoppedRef.current || suppressedRef.current) return;
    if (activeRef.current || connectingRef.current) {
      stopActiveOnly();
      void start();
    } else if (standbyRef.current && settings?.wakeWordEnabled === false) {
      stopStandbyOnly();
      void start();
    }
  }, [connectionKey, settings?.wakeWordEnabled, start, stopActiveOnly, stopStandbyOnly]);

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
    if (manualStoppedRef.current || !liveStatus || suppressedRef.current || active || connecting || standby) return;
    if (autoStartedRef.current) return;
    if (liveStatus.settings?.wakeWordEnabled !== false) {
      autoStartedRef.current = true;
      // Never trigger an unprompted microphone permission prompt on fresh startup (D10).
      // Only auto-start standby silently if the browser reports permission is already granted.
      const perms = typeof navigator !== "undefined" ? (navigator as any).permissions : undefined;
      if (perms && typeof perms.query === "function") {
        perms
          .query({ name: "microphone" as PermissionName })
          .then((status: PermissionStatus) => {
            if (
              status.state === "granted" &&
              !unmountedRef.current &&
              !manualStoppedRef.current &&
              !suppressedRef.current &&
              !activeRef.current &&
              !connectingRef.current &&
              !standbyRef.current
            ) {
              void startStandbyRef.current({ silent: true });
            }
          })
          .catch(() => {
            // Stay silent until user explicitly activates mic.
          });
      }
      return;
    }
    if (!liveStatus.settings?.hasGeminiKey) return;
    autoStartedRef.current = true;
    const perms = typeof navigator !== "undefined" ? (navigator as any).permissions : undefined;
    if (perms && typeof perms.query === "function") {
      perms
        .query({ name: "microphone" as PermissionName })
        .then((status: PermissionStatus) => {
          if (status.state === "granted" && !unmountedRef.current && !manualStoppedRef.current && !suppressedRef.current) {
            void start();
          }
        })
        .catch(() => {});
    }
  }, [micReserved, liveStatus?.settings?.hasGeminiKey, liveStatus?.settings?.wakeWordEnabled, liveStatus?.yieldedToExternal, active, connecting, standby, start]);

  // Global Alt+Space hotkey (Push-To-Talk when in push_to_talk mode, quick toggle when inactive)
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(e.altKey && e.code === "Space") || e.repeat) return;
      e.preventDefault();
      const mode = liveStatus?.settings?.listenMode || "always_on";
      if (mode === "push_to_talk") {
        pttDown.current = true;
        setPttHeld(true);
        if (!active) {
          void start();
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
      if (!pttDown.current) return;
      pttDown.current = false;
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
    if (enrollingSec > 0 || suppressedRef.current) return;
    if (!liveStatus?.models?.speakerModelReady) {
      onToast("请先点击「下载本地语音模型」下载 3D-Speaker 声纹模型（28MB）");
      return;
    }
    suppressedRef.current = true;
    setRecordingProfile(true);
    stopStandbyOnly();
    stopActiveOnly();
    let recStream: MediaStream | null = null;
    let recCtx: AudioContext | null = null;
    try {
      recStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      });
      recCtx = new AudioContext();
      if (recCtx.state === "suspended") await recCtx.resume();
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
        if (unmountedRef.current) return;
        setEnrollingSec(s);
        await new Promise((r) => setTimeout(r, 1000));
      }
      if (unmountedRef.current) return;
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
      if (unmountedRef.current) return;
      if (res.ok) {
        onToast(res.spokenSummary || "主人声纹已锁定！旁人与手机外放将自动忽略");
        onStatusRefresh();
      } else {
        onToast(`声纹录入失败：${res.error || "请重试"}`);
      }
    } catch (e: any) {
      if (!unmountedRef.current) {
        setEnrollingSec(0);
        onToast(`无法录音录入声纹：${e?.message || String(e)}`);
      }
    } finally {
      try {
        recCtx?.close();
      } catch {}
      if (!unmountedRef.current) setRecordingProfile(false);
      recStream?.getTracks().forEach((t) => {
        try {
          t.stop();
        } catch {}
      });
    }
  }, [enrollingSec, liveStatus?.models?.speakerModelReady, onStatusRefresh, onToast, stopActiveOnly, stopStandbyOnly]);

  const bargeIn = useCallback(() => {
    aiStreamingRef.current = false;
    setAiStreaming(false);
    stopPlayback();
    try { if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) wsRef.current.send(JSON.stringify({ type: "barge_in" })); } catch {}
  }, [stopPlayback]);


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
    connectedModel,
    voiceNotice,
    responseMs,
    waitingForReply,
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
