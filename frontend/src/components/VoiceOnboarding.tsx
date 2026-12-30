import React, { useCallback, useEffect, useRef, useState } from "react";
import { getAuthHeaders } from "../api";
import { useDialogFocusTrap } from "../hooks/useDialogFocusTrap";
import {
  AudioWaveform,
  Check,
  ChevronRight,
  Cpu,
  Gamepad2,
  Loader2,
  Mic,
  ShieldCheck,
  SkipForward,
  Sparkles,
  Volume2,
  VolumeX,
} from "lucide-react";
import { concatInt16, OnboardingMicHandle, startOnboardingMic } from "../hooks/onboardingMic";
import { formatMicError, WAKE_WORD_PRESETS, WakePresetId } from "../hooks/siriWakeUtils";
import type { VoiceTtsPreset } from "../types";
import {
  DEFAULT_JARVIS_VOICE_ID,
  JARVIS_TTS_PRESETS,
  playJarvisChime,
  prefetchJarvisTts,
  speakWithJarvisVoice,
} from "../utils/jarvisAudio";
import { JarvisHoloOrb, type JarvisOrbMode } from "./JarvisHoloOrb";
import { VOICE_ONBOARDING_CSS } from "./VoiceOnboarding.styles";

interface FleetExecutor {
  id: string; kind: string; name: string; role: string; available: boolean; version?: string;
}
interface FleetDiscovery {
  executors: FleetExecutor[];
  authorization: { authorized: boolean; policy: string; allowedExecutors: string[] };
}
interface Props {
  voiceActive: boolean;
  onToggleVoice: () => void;
  onQuickThemeToggle: () => void;
  onOpenEvolutionConsole: () => void;
  onToast: (msg: string) => void;
  onComplete: () => void;
}
type Phase =
  | "models_gate"
  | "prelude"
  | "ext_intro"
  | "pick_name"
  | "confirm_name"
  | "enroll_voiceprint"
  | "test_wake"
  | "fleet_auth"
  | "ready";

const PRELUDE_DURATION_MS = 950;
const FIRST_PROMPT_DELAY_MS = 260;
const VOICE_PREVIEW_LINE = "全息语音核心在线，随时听候您的指令。";
const PICK_NAME_PROMPT =
  "先生，全息语音核心已在线。开始之前，请为我指定一个唤醒代号——您可以称呼我贾维、史蒂夫、GameCraft，或者任何您偏好的名字。";
const ENROLL_PHRASES = ["今天我想测试一下语音助手的声音", "请听我说话，帮我打开工作台"];

export const VoiceOnboarding: React.FC<Props> = ({
  onQuickThemeToggle, onOpenEvolutionConsole, onToast, onComplete,
}) => {
  const [phase, setPhase] = useState<Phase>("models_gate");
  const [muted, setMuted] = useState(false);
  const [exiting, setExiting] = useState(false);

  // Voice timbre presets & preview state
  const [ttsPresets, setTtsPresets] = useState<VoiceTtsPreset[]>(JARVIS_TTS_PRESETS);
  const [selectedVoice, setSelectedVoice] = useState<string>(DEFAULT_JARVIS_VOICE_ID);
  const [previewingVoice, setPreviewingVoice] = useState(false);
  const [speechEnergy, setSpeechEnergy] = useState(0);

  // Model gate
  const [dlProgress, setDlProgress] = useState(0);
  const [dlStage, setDlStage] = useState("正在检查本地语音模型…");
  const [dlError, setDlError] = useState("");

  // Wake word & voiceprint state
  const [selectedPreset, setSelectedPreset] = useState<WakePresetId | "custom">("jarvi");
  const [customName, setCustomName] = useState("");
  const [displayName, setDisplayName] = useState("贾维");
  const [enrollRound, setEnrollRound] = useState<1 | 2>(1);
  const [voiceprintDone, setVoiceprintDone] = useState(false);
  const [siriFlash, setSiriFlash] = useState(false);

  // Mic & live recognition state
  const [micLevel, setMicLevel] = useState(0);
  const [speaking, setSpeaking] = useState(false);
  const [listening, setListening] = useState(false);
  const [transcript, setTranscript] = useState("");
  const [hintMsg, setHintMsg] = useState("");
  const [micError, setMicError] = useState("");
  const [extTakeover, setExtTakeover] = useState<string>("");

  // Fleet auth
  const [fleet, setFleet] = useState<FleetDiscovery | null>(null);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [policy, setPolicy] = useState<"tiered" | "confirm_all" | "auto_light">("tiered");
  const [authorizing, setAuthorizing] = useState(false);

  const micRef = useRef<OnboardingMicHandle | null>(null);
  const phaseRef = useRef<Phase>(phase);
  const displayNameRef = useRef(displayName);
  const enrollRoundRef = useRef<1 | 2>(enrollRound);
  const selectedVoiceRef = useRef(selectedVoice);
  const mutedRef = useRef(muted);
  const enrollClipsRef = useRef<Int16Array[]>([]);
  const busyRef = useRef(false);
  const prompting = useRef(false);
  const cancelSpeechRef = useRef<(() => void) | null>(null);
  const cancelPreviewRef = useRef<(() => void) | null>(null);
  const preludeTimerRef = useRef<number | null>(null);
  const preludeChimeRef = useRef(false);
  const firstPromptPendingRef = useRef(false);
  const finishTimerRef = useRef<number | null>(null);
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const [reading, setReading] = useState(false);
  const [resolving, setResolving] = useState(false);

  phaseRef.current = phase;
  displayNameRef.current = displayName;
  enrollRoundRef.current = enrollRound;
  selectedVoiceRef.current = selectedVoice;
  mutedRef.current = muted;

  const stopActiveSpeech = useCallback(() => {
    if (cancelSpeechRef.current) {
      cancelSpeechRef.current();
      cancelSpeechRef.current = null;
    }
    if (cancelPreviewRef.current) {
      cancelPreviewRef.current();
      cancelPreviewRef.current = null;
    }
    prompting.current = false;
    setReading(false);
    setPreviewingVoice(false);
    setSpeechEnergy(0);
  }, []);

  const auditionVoice = useCallback((voiceId: string) => {
    stopActiveSpeech();
    micRef.current?.pause();
    const preset = ttsPresets.find((p) => p.id === voiceId);
    setPreviewingVoice(true);
    cancelPreviewRef.current = speakWithJarvisVoice({
      text: VOICE_PREVIEW_LINE,
      voice: voiceId,
      holoDsp: preset?.holoDsp,
      muted: false,
      onStart: () => setPreviewingVoice(true),
      onEnergy: (lv) => setSpeechEnergy(lv),
      onDone: () => {
        cancelPreviewRef.current = null;
        setPreviewingVoice(false);
        setSpeechEnergy(0);
        if (phaseRef.current !== "models_gate" && phaseRef.current !== "prelude") {
          micRef.current?.resume();
        }
      },
    });
  }, [stopActiveSpeech, ttsPresets]);

  const handleVoiceChange = useCallback(async (nextVoice: string) => {
    setSelectedVoice(nextVoice);
    selectedVoiceRef.current = nextVoice;
    try {
      await fetch("/api/voice-live/config", {
        method: "POST",
        headers: getAuthHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ ttsVoice: nextVoice }),
      });
    } catch {}
    if (!mutedRef.current) {
      auditionVoice(nextVoice);
    }
  }, [auditionVoice]);

  const handleTogglePreview = useCallback(() => {
    if (previewingVoice) {
      stopActiveSpeech();
      micRef.current?.resume();
      return;
    }
    auditionVoice(selectedVoiceRef.current);
  }, [auditionVoice, previewingVoice, stopActiveSpeech]);

  const saveWakeConfig = useCallback(async (preset: WakePresetId | "custom", name: string) => {
    const words = preset === "custom"
      ? [name, `嘿${name}`, `你好${name}`]
      : WAKE_WORD_PRESETS[preset].words;
    try {
      const saved = await fetch("/api/voice-live/config", {
        method: "POST",
        headers: getAuthHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          wakePreset: preset,
          wakeWords: words,
          wakeWordEnabled: true,
        }),
      });
      if (!saved.ok || !(await saved.json()).ok) throw Error();
      return true;
    } catch {
      setHintMsg("唤醒词保存失败，请重试。");
      return false;
    }
  }, []);

  const handleFinish = useCallback(() => {
    if (preludeTimerRef.current !== null) {
      window.clearTimeout(preludeTimerRef.current);
      preludeTimerRef.current = null;
    }
    stopActiveSpeech();
    try { window.speechSynthesis?.cancel(); } catch {}
    phaseRef.current = "models_gate";
    micRef.current?.stop();
    micRef.current = null;
    try { localStorage.setItem("gamecraft_onboarding_done_v1", "1"); } catch {}
    setExiting(true);
    if (finishTimerRef.current !== null) window.clearTimeout(finishTimerRef.current);
    finishTimerRef.current = window.setTimeout(() => {
      finishTimerRef.current = null;
      onComplete();
    }, 300);
  }, [onComplete, stopActiveSpeech]);

  useEffect(() => () => {
    if (preludeTimerRef.current !== null) window.clearTimeout(preludeTimerRef.current);
    if (finishTimerRef.current !== null) window.clearTimeout(finishTimerRef.current);
    stopActiveSpeech();
  }, [stopActiveSpeech]);

  const handleAuthorize = useCallback(async () => {
    setAuthorizing(true);
    try {
      const resp = await fetch("/api/fleet/authorize", {
        method: "POST",
        headers: getAuthHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ authorized: true, policy, allowedExecutors: selectedIds }),
      });
      const res = await resp.json().catch(() => ({}));
      if (!resp.ok || !res?.authorized) {
        const detail = res?.detail || res?.error || `HTTP ${resp.status}`;
        onToast(`授权失败：${detail}`);
        return;
      }
      playJarvisChime("confirm");
      onToast("本机自进化引擎已授权就绪");
      setPhase("ready");
    } catch (err) {
      onToast(`授权失败: ${String(err)}`);
    } finally {
      setAuthorizing(false);
    }
  }, [policy, selectedIds, onToast]);

  // Step 0: Check bundled/downloaded local voice models & hydrate TTS presets
  useEffect(() => {
    if (phase !== "models_gate") return;
    let alive = true;
    let kicked = false;
    const poll = async () => {
      try {
        const resp = await fetch("/api/voice-live/status", { headers: getAuthHeaders() });
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const st = await resp.json();
        if (!alive) return;
        if (Array.isArray(st?.ttsPresets) && st.ttsPresets.length > 0) {
          setTtsPresets(st.ttsPresets);
        }
        if (st?.settings?.ttsVoice) {
          setSelectedVoice(String(st.settings.ttsVoice));
          selectedVoiceRef.current = String(st.settings.ttsVoice);
        }
        const m = st?.models || {};
        if (m.allReady) {
          setDlProgress(100);
          firstPromptPendingRef.current = true;
          setPhase("prelude");
          return;
        }
        setDlProgress(Number(m.downloadProgress || 0));
        setDlStage(m.downloadStage || "正在准备本地语音模型（~190MB）…");
        setDlError(m.downloadError || "");
        if (!m.downloading && !m.downloadError && !kicked) {
          kicked = true;
          await fetch("/api/voice-live/models/download", { method: "POST", headers: getAuthHeaders() });
        }
      } catch {
        if (alive) {
          firstPromptPendingRef.current = true;
          setPhase("prelude");
        }
      }
    };
    void poll();
    const iv = window.setInterval(() => void poll(), 1200);
    return () => { alive = false; window.clearInterval(iv); };
  }, [phase]);

  // Smooth holographic prelude (~950ms): ignite orb, chime softly, prefetch opening TTS
  useEffect(() => {
    if (phase !== "prelude") return;
    if (!preludeChimeRef.current) {
      preludeChimeRef.current = true;
      if (!mutedRef.current) {
        try { playJarvisChime("ignite"); } catch {}
      }
    }
    try { prefetchJarvisTts(PICK_NAME_PROMPT, selectedVoiceRef.current); } catch {}
    preludeTimerRef.current = window.setTimeout(() => {
      preludeTimerRef.current = null;
      if (phaseRef.current === "prelude") setPhase("pick_name");
    }, PRELUDE_DURATION_MS);
    return () => {
      if (preludeTimerRef.current !== null) {
        window.clearTimeout(preludeTimerRef.current);
        preludeTimerRef.current = null;
      }
    };
  }, [phase]);

  // Auto-yield onboarding mic whenever an external voice assistant takes over
  useEffect(() => {
    let alive = true;
    const checkExt = async () => {
      try {
        const resp = await fetch("/api/voice-live/status", { headers: getAuthHeaders() });
        if (!resp.ok) return;
        const st = await resp.json();
        if (!alive) return;
        if (st?.yieldedToExternal) {
          setExtTakeover(String(st.externalClientName || "外部语音助手"));
          if (preludeTimerRef.current !== null) {
            window.clearTimeout(preludeTimerRef.current);
            preludeTimerRef.current = null;
          }
          stopActiveSpeech();
          micRef.current?.pause();
          if (["models_gate", "prelude", "pick_name", "confirm_name", "enroll_voiceprint", "test_wake"].includes(phaseRef.current)) {
            setPhase("ext_intro");
          }
        } else {
          setExtTakeover((prev) => { if (prev) micRef.current?.resume(); return ""; });
        }
      } catch {}
    };
    void checkExt();
    const iv = window.setInterval(() => void checkExt(), 1500);
    return () => { alive = false; window.clearInterval(iv); };
  }, [stopActiveSpeech]);

  // Auto-scan local fleet when reaching fleet_auth
  useEffect(() => {
    if (phase !== "fleet_auth") return;
    fetch("/api/fleet/discover?force=true", { headers: getAuthHeaders() })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then((d: FleetDiscovery) => {
        setFleet(d);
        const avail = (d.executors || []).filter((e) => e.available).map((e) => e.id);
        setSelectedIds(d.authorization?.allowedExecutors?.length ? d.authorization.allowedExecutors : avail);
      })
      .catch(() => {});
  }, [phase]);

  // Poll fleet auth so external voice calling evolve(action="authorize") auto-advances to ready
  useEffect(() => {
    if (phase !== "fleet_auth") return;
    const iv = window.setInterval(async () => {
      try {
        const resp = await fetch("/api/fleet/discover?force=false", { headers: getAuthHeaders() });
        if (!resp.ok) return;
        const d: FleetDiscovery = await resp.json();
        if (d?.authorization?.authorized) {
          setFleet(d);
          onToast("已通过外部语音完成自进化授权");
          setPhase("ready");
        }
      } catch {}
    }, 1500);
    return () => window.clearInterval(iv);
  }, [phase, onToast]);

  // Listen for external voice control_ui commands (ui.onboarding_step / next / finish)
  useEffect(() => {
    const onCmd = (ev: Event) => {
      const det = (ev as CustomEvent<{ cmd?: string; step?: string }>).detail || {};
      if (det.cmd === "finish") { handleFinish(); return; }
      if (det.cmd === "step" && det.step) {
        const valid: Phase[] = ["ext_intro", "pick_name", "test_wake", "fleet_auth", "ready"];
        if (valid.includes(det.step as Phase)) setPhase(det.step as Phase);
        return;
      }
      if (det.cmd === "next") {
        const cur = phaseRef.current;
        if (cur === "prelude" || cur === "ext_intro" || cur === "pick_name" || cur === "test_wake") setPhase("fleet_auth");
        else if (cur === "fleet_auth") setPhase("ready");
        else if (cur === "ready") handleFinish();
      }
    };
    window.addEventListener("gamecraft:onboarding-cmd", onCmd);
    return () => window.removeEventListener("gamecraft:onboarding-cmd", onCmd);
  }, [handleFinish]);

  // Publish live onboarding state + suggested script for external voice hosting
  useEffect(() => {
    const availCnt = (fleet?.executors || []).filter((e) => e.available).length;
    const scripts: Record<Phase, string> = {
      models_gate: "正在检查 GameCraft 本地语音组件。",
      prelude: "全息语音核心正在点火校准。",
      ext_intro: "欢迎来到 GameCraft。现在由我直接主持引导：您可以随时让我开发 3D 游戏、调光控镜、操控界面和样式外挂，或在安全快照下自进化升级软件。准备好后请告诉我进入下一步扫描本机工具。",
      pick_name: "正在设置内置唤醒词。",
      confirm_name: "正在确认自定义唤醒词。",
      enroll_voiceprint: "正在录入主人声纹。",
      test_wake: "正在测试语音唤醒。",
      fleet_auth: `本机已探测到 ${availCnt} 个可用执行工具。若您同意，我可在安全快照保护下协助自进化升级，说「同意」即可授权。`,
      ready: "全部就绪。随时可以开始创作您的游戏，告诉我「进入工作台」即可关闭引导。",
    };
    void fetch("/api/voice-agent/onboarding-state", {
      method: "POST",
      headers: getAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        active: true,
        step: phase,
        hostedByExternal: Boolean(extTakeover),
        suggestedScript: scripts[phase] || "",
        availableActions: phase === "fleet_auth"
          ? ["evolve:authorize", "ui.onboarding_next", "ui.onboarding_finish"]
          : ["ui.onboarding_next", "ui.onboarding_step", "ui.onboarding_finish"],
      }),
    }).catch(() => {});
  }, [phase, extTakeover, fleet]);

  useEffect(() => () => {
    void fetch("/api/voice-agent/onboarding-state", {
      method: "POST",
      headers: getAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ active: false }),
    }).catch(() => {});
  }, []);

  const startVoiceprintFor = useCallback(async (preset: WakePresetId | "custom", name: string) => {
    setSelectedPreset(preset);
    setDisplayName(name);
    if (!await saveWakeConfig(preset, name)) return;
    enrollClipsRef.current = [];
    setEnrollRound(1);
    setVoiceprintDone(false);
    setHintMsg("");
    setPhase("enroll_voiceprint");
  }, [saveWakeConfig]);

  const handleClipReady = useCallback(async (pcm: Int16Array) => {
    const p = phaseRef.current;
    if (p === "models_gate" || p === "prelude" || busyRef.current) return;
    busyRef.current = true;
    setResolving(true);
    try {
      const qs = new URLSearchParams({ phase: p, expected_name: displayNameRef.current });
      const res = await fetch(`/api/voice-live/onboarding-listen?${qs.toString()}`, {
        method: "POST",
        headers: getAuthHeaders({ "Content-Type": "application/octet-stream" }),
        body: new Blob([pcm.buffer as ArrayBuffer]),
      }).then((r) => r.json());
      if (phaseRef.current !== p || !micRef.current) return;
      const txt = String(res?.transcript || "").trim();
      setTranscript(txt);
      if (!res?.ok || !txt) {
        setHintMsg(res?.error || "未能听清，请靠近麦克风再试一次。");
        return;
      }
      setHintMsg("");

      if (p === "pick_name") {
        if (res?.matchedPreset) {
          const pid = res.matchedPreset as WakePresetId;
          const short = WAKE_WORD_PRESETS[pid].short;
          setHintMsg(`已选定「${short}」`);
          await startVoiceprintFor(pid, short);
        } else if (res?.extractedWakeWord) {
          setCustomName(res.extractedWakeWord);
          setSelectedPreset("custom");
          setHintMsg("");
          setPhase("confirm_name");
        } else if (res?.rejectReason) {
          setHintMsg(res.rejectReason);
        }
      } else if (p === "confirm_name") {
        if (res?.isConfirm) {
          const nm = (customName || displayNameRef.current).trim();
          if (nm) await startVoiceprintFor("custom", nm);
        } else if (res?.isRetry) {
          setCustomName("");
          setPhase("pick_name");
        }
      } else if (p === "enroll_voiceprint") {
        if (voiceprintDone) return;
        if (pcm.length < 20000 || txt.replace(/\s/g, "").length < 5) {
          setHintMsg("请完整读出屏幕上的整句话，本步骤仅用于采集声纹。");
          return;
        }
        enrollClipsRef.current.push(pcm);
        if (enrollRoundRef.current === 1) {
          setEnrollRound(2);
          setHintMsg("第一句已采集，请继续朗读第二句。");
        } else {
          setHintMsg("正在生成专属声纹特征…");
          const merged = concatInt16(enrollClipsRef.current);
          const er = await fetch("/api/voice-live/voiceprint/enroll", {
            method: "POST",
            headers: getAuthHeaders({ "Content-Type": "application/octet-stream" }),
            body: new Blob([merged.buffer as ArrayBuffer]),
          }).then((r) => r.json());
          if (phaseRef.current !== p || !micRef.current) return;
          if (er?.ok) {
            setVoiceprintDone(true);
            setHintMsg("声纹已安全保存于本机，即将进入唤醒测试。");
            playJarvisChime("confirm");
            window.setTimeout(() => { if (phaseRef.current === p && micRef.current) setPhase("test_wake"); }, 700);
          } else {
            setHintMsg(er?.error || "录音时长偏短，请重新朗读。");
            enrollClipsRef.current = [];
            setEnrollRound(1);
          }
        }
      } else if (p === "test_wake") {
        if (res?.wakeMatched) {
          playJarvisChime("wake");
          setSiriFlash(true);
          setHintMsg(`唤醒成功，「${displayNameRef.current}」已随时待命。`);
          window.setTimeout(() => {
            setSiriFlash(false);
            if (phaseRef.current === p && micRef.current) setPhase("fleet_auth");
          }, 950);
        } else if (res?.isNext) setPhase("fleet_auth");
        else setHintMsg(`暂未匹配唤醒词，请再试「${displayNameRef.current}」，或重新更换代号。`);
      } else if (p === "fleet_auth") {
        if (res?.isConfirm) await handleAuthorize();
        else if (res?.isNext) setPhase("ready");
      } else if (p === "ready") {
        if (res?.isConfirm || res?.isNext) handleFinish();
      }
    } catch {
      setHintMsg("本地语音服务暂未响应，请重试。");
    } finally { busyRef.current = false; setResolving(false); }
  }, [customName, handleAuthorize, handleFinish, voiceprintDone, startVoiceprintFor]);

  const handleClipRef = useRef(handleClipReady);
  handleClipRef.current = handleClipReady;

  // Mount local VAD mic once prelude is complete
  useEffect(() => {
    if (phase === "models_gate" || phase === "prelude" || extTakeover) return;
    let cancelled = false;
    (async () => {
      try {
        const handle = await startOnboardingMic({
          onLevel: (lv) => !cancelled && setMicLevel(lv),
          onSpeakingChange: (sp) => !cancelled && setSpeaking(sp),
          onClipReady: (pcm) => { if (!cancelled) void handleClipRef.current(pcm); },
          onError: (m) => !cancelled && setMicError(m),
        });
        if (cancelled) { handle.stop(); return; }
        micRef.current = handle;
        if (prompting.current) handle.pause();
        setListening(true);
        setMicError("");
      } catch (e) {
        if (!cancelled) { setListening(false); setMicError(formatMicError(e)); }
      }
    })();
    return () => {
      cancelled = true;
      micRef.current?.stop();
      micRef.current = null;
      setListening(false);
    };
  }, [phase === "models_gate" || phase === "prelude", extTakeover]);

  // Speak phase prompt using J.A.R.V.I.S. neural voice & pause mic during TTS
  useEffect(() => {
    if (phase === "models_gate" || phase === "prelude" || phase === "ext_intro" || extTakeover) return;
    let prompt = "";
    if (phase === "pick_name") {
      prompt = PICK_NAME_PROMPT;
    } else if (phase === "confirm_name") {
      prompt = `收到，确认将唤醒代号设为「${customName}」吗？如有误字可直接修正，确认请说「对」，随后跟读两句即可建立声纹。`;
    } else if (phase === "enroll_voiceprint") {
      prompt = `请用自然语速跟读：${ENROLL_PHRASES[enrollRound - 1]}`;
    } else if (phase === "test_wake") {
      prompt = `请尝试轻声呼叫「嘿，${displayName}」，测试唤醒响应。`;
    } else if (phase === "fleet_auth") {
      prompt = "本机可用执行工具已扫描完毕。是否在安全快照保护下授权我进行自进化维护？说「同意」或点击确认即可。";
    } else if (phase === "ready") {
      prompt = `一切就绪，先生。此后随时呼唤「${displayName}」，我将即刻响应。`;
    }
    if (!prompt) return;

    const shouldDelay = phase === "pick_name" && firstPromptPendingRef.current;
    firstPromptPendingRef.current = false;
    const delayMs = !muted && shouldDelay ? FIRST_PROMPT_DELAY_MS : 0;

    let cancelled = false;
    let delayTimer = 0;

    const startPrompt = () => {
      if (cancelled) return;
      prompting.current = !muted;
      setReading(!muted);
      if (!muted) micRef.current?.pause();
      const preset = ttsPresets.find((p) => p.id === selectedVoiceRef.current);
      cancelSpeechRef.current = speakWithJarvisVoice({
        text: prompt,
        voice: selectedVoiceRef.current,
        holoDsp: preset?.holoDsp,
        muted,
        onStart: () => {
          if (!cancelled && !muted) setReading(true);
        },
        onEnergy: (lv) => {
          if (!cancelled) setSpeechEnergy(lv);
        },
        onDone: () => {
          cancelSpeechRef.current = null;
          if (cancelled) return;
          prompting.current = false;
          setReading(false);
          setSpeechEnergy(0);
          micRef.current?.resume();
        },
      });
    };

    if (delayMs > 0) {
      delayTimer = window.setTimeout(startPrompt, delayMs);
    } else {
      startPrompt();
    }

    return () => {
      cancelled = true;
      if (delayTimer) window.clearTimeout(delayTimer);
      prompting.current = false;
      setReading(false);
      setSpeechEnergy(0);
      if (cancelSpeechRef.current) {
        cancelSpeechRef.current();
        cancelSpeechRef.current = null;
      }
    };
  }, [phase, enrollRound, muted, extTakeover]);

  const stepIndex = phase === "models_gate" || phase === "prelude" ? 0
    : (phase === "pick_name" || phase === "confirm_name" || phase === "enroll_voiceprint") ? 1
    : phase === "test_wake" ? 2 : phase === "fleet_auth" ? 3 : 4;
  const availableExecutors = (fleet?.executors || []).filter((e) => e.available);
  const toggleExecutor = (id: string) =>
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));

  const orbMode: JarvisOrbMode =
    phase === "models_gate" || phase === "prelude" ? "booting"
    : siriFlash || voiceprintDone ? "awake"
    : resolving ? "processing"
    : reading || previewingVoice ? "speaking"
    : speaking ? "listening"
    : "idle";

  const orbEnergy =
    reading || previewingVoice ? speechEnergy
    : speaking ? micLevel
    : phase === "prelude" ? 0.35
    : 0;

  const activePreset = ttsPresets.find((p) => p.id === selectedVoice);
  const hasSelectedVoice = Boolean(activePreset);

  useDialogFocusTrap(dialogRef, true, handleFinish);

  if (phase === "prelude") {
    return (
      <div
        ref={dialogRef}
        className={`mc-onb-overlay ${exiting ? "is-exiting" : ""}`}
        role="dialog"
        aria-modal="true"
        aria-label="GameCraft 语音引导"
        tabIndex={-1}
      >
        <style>{VOICE_ONBOARDING_CSS}</style>
        <div className="mc-onb-prelude" role="status" aria-live="polite">
          <JarvisHoloOrb
            mode="booting"
            size={232}
            energy={orbEnergy}
            ariaLabel="全息语音核心正在点火启动"
          />
          <div className="mc-onb-prelude-eyebrow">GAMECRAFT ACOUSTIC CORE</div>
          <div className="mc-onb-prelude-caption">全息语音核心正在点火校准…</div>
        </div>
        <button type="button" className="mc-onb-btn ghost mc-onb-prelude-skip" onClick={handleFinish}>
          <SkipForward size={13} />
          <span>稍后再说</span>
        </button>
      </div>
    );
  }

  return (
    <div
      ref={dialogRef}
      className={`mc-onb-overlay ${exiting ? "is-exiting" : ""}`}
      role="dialog"
      aria-modal="true"
      aria-label="GameCraft 语音引导"
      tabIndex={-1}
    >
      <style>{VOICE_ONBOARDING_CSS}</style>
      <div className="mc-onb-card">
        <div className="mc-onb-steps" aria-label={`引导进度 ${stepIndex} / 4`}>
          {[1, 2, 3, 4].map((idx) => (
            <div key={idx} className={`mc-onb-step-dot ${stepIndex > idx ? "is-done" : stepIndex === idx ? "is-cur" : ""}`} />
          ))}
        </div>

        <div className="mc-onb-header">
          <div className="mc-onb-orb-slot">
            <JarvisHoloOrb
              mode={orbMode}
              size={118}
              energy={orbEnergy}
              interactive={phase !== "models_gate"}
              onClick={() => {
                if (phase !== "models_gate") setMuted((m) => !m);
              }}
              title={muted ? "点击恢复语音播报" : "点击静音引导播报"}
              ariaLabel="GameCraft 全息语音核心"
            />
          </div>
          <div className="mc-onb-header-meta">
            <div className="mc-onb-eyebrow">
              <Sparkles size={11} />
              <span>{phase === "models_gate" ? "SYSTEM INITIALIZATION" : "VOICE INTERFACE"}</span>
            </div>
            <div className="mc-onb-title">
              {phase === "models_gate" && "正在初始化本地语音引擎"}
              {phase === "ext_intro" && `由「${extTakeover || "外部语音助手"}」接管引导`}
              {phase === "pick_name" && "全息语音核心已在线"}
              {phase === "confirm_name" && `确认唤醒代号「${customName || "自定义"}」`}
              {phase === "enroll_voiceprint" && `为「${displayName}」建立专属声纹`}
              {phase === "test_wake" && `测试呼唤「嘿，${displayName}」`}
              {phase === "fleet_auth" && "本机执行工具扫描与自进化授权"}
              {phase === "ready" && `全部就绪 · 「${displayName}」随时待命`}
            </div>
            <div className="mc-onb-subtitle">
              {phase === "models_gate"
                ? "离线语音模型就绪后，将自动点亮全息语音核心"
                : reading || previewingVoice
                  ? "正在播报，播完即可自然开口；随时可静音跳过"
                  : resolving
                    ? "正在本机进行语音识别…"
                    : listening
                      ? (speaking ? "正在聆听您的指令…" : "麦克风已就绪，可直接开口说话")
                      : "可点击下方选项，或通过麦克风自然对话"}
            </div>
          </div>
          <div className="mc-onb-header-actions">
            <button
              type="button"
              className="mc-onb-btn icon-only"
              onClick={() => {
                if (!muted) stopActiveSpeech();
                setMuted((m) => !m);
              }}
              title={muted ? "开启引导播报音" : "静音引导播报音"}
              aria-label={muted ? "开启引导播报音" : "静音引导播报音"}
            >
              {muted ? <VolumeX size={15} /> : <Volume2 size={15} />}
            </button>
          </div>
        </div>

        {phase !== "models_gate" && (
          <div className="mc-onb-toolbar">
            <div className="mc-onb-voice-label">
              <AudioWaveform size={13} />
              <span>播报音色</span>
            </div>
            <div className="mc-onb-voice-pill">
              <select
                className="mc-onb-voice-select"
                aria-label="选择语音音色"
                value={selectedVoice}
                onChange={(e) => void handleVoiceChange(e.target.value)}
              >
                {!hasSelectedVoice && (
                  <option value={selectedVoice}>{selectedVoice}（自定义）</option>
                )}
                {ttsPresets.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.label}
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="mc-onb-btn compact"
                onClick={handleTogglePreview}
                title={previewingVoice ? "停止试听" : "试听当前音色"}
              >
                {previewingVoice ? <AudioWaveform size={12} /> : <Volume2 size={12} />}
                <span>{previewingVoice ? "停止" : "试听"}</span>
              </button>
            </div>
          </div>
        )}

        {extTakeover && (
          <div className="mc-onb-banner">
            <span className="mc-onb-banner-text">
              <Mic size={14} />
              <span>已由外部语音助手「{extTakeover}」接管，内置引导麦克风已自动让位。</span>
            </span>
            <button type="button" className="mc-onb-btn primary compact" onClick={handleFinish}>
              进入工作台
            </button>
          </div>
        )}

        <div key={phase} className="mc-onb-phase">
          {phase === "models_gate" && (
            <div>
              <div style={{ fontSize: 13.5, color: "rgba(241,245,249,.9)" }}>{dlStage}</div>
              <div className="mc-onb-progress"><div style={{ width: `${Math.max(8, dlProgress)}%` }} /></div>
              <div style={{ fontSize: 12, color: "rgba(148,163,184,.78)" }}>
                包含 SenseVoice 中英双语识别 + Silero VAD + 3D-Speaker 声纹模型（全部本地运行）
              </div>
              {dlError && (
                <div className="mc-onb-err">
                  模型下载失败：{dlError}
                  <div style={{ marginTop: 8, display: "flex", gap: 8 }}>
                    <button type="button" className="mc-onb-btn" onClick={() => { setDlError(""); void fetch("/api/voice-live/models/download", { method: "POST", headers: getAuthHeaders() }); }}>
                      重试下载
                    </button>
                    <button type="button" className="mc-onb-btn" onClick={() => { firstPromptPendingRef.current = true; setPhase("prelude"); }}>
                      先进入引导
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}

          {phase === "ext_intro" && (
            <div>
              <div style={{ fontSize: 13.5, lineHeight: 1.65, color: "rgba(241,245,249,.9)", marginBottom: 14 }}>
                已跳过内置唤醒词与声纹设置，接下来将由外部语音助手全程主持并协助操作：
              </div>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10, marginBottom: 14 }}>
                <div className="mc-onb-preset mc-onb-preset-static">
                  <div style={{ display: "inline-flex", alignItems: "center", gap: 6, fontWeight: 600, fontSize: 13.5 }}>
                    <Gamepad2 size={14} className="mc-onb-accent" />
                    <span>3D 游戏开发与控镜</span>
                  </div>
                  <div style={{ fontSize: 12, color: "rgba(203,213,225,.72)", marginTop: 5 }}>实时看画面、调光照、派发建模与代码任务</div>
                </div>
                <div className="mc-onb-preset mc-onb-preset-static">
                  <div style={{ display: "inline-flex", alignItems: "center", gap: 6, fontWeight: 600, fontSize: 13.5 }}>
                    <Cpu size={14} className="mc-onb-accent" />
                    <span>自进化与界面调控</span>
                  </div>
                  <div style={{ fontSize: 12, color: "rgba(203,213,225,.72)", marginTop: 5 }}>安全快照下升级软件本身、热注样式外挂</div>
                </div>
              </div>
              <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                <button type="button" className="mc-onb-btn primary" onClick={() => setPhase("fleet_auth")}>
                  <span>下一步：扫描本机工具并授权</span>
                  <ChevronRight size={14} />
                </button>
                <button type="button" className="mc-onb-btn" onClick={handleFinish}>直接进入工作台</button>
              </div>
            </div>
          )}

          {phase === "pick_name" && (
            <div>
              <div style={{ fontSize: 13.5, lineHeight: 1.62, color: "rgba(226,232,240,.9)" }}>
                请先为我指定一个唤醒代号。您可以直接呼唤以下任一预设，或说出您偏好的自定义名称：
              </div>
              <div className="mc-onb-presets">
                {(["jarvi", "steve", "gamecraft"] as WakePresetId[]).map((pid) => (
                  <button
                    type="button"
                    key={pid}
                    className={`mc-onb-preset ${selectedPreset === pid ? "is-active" : ""}`}
                    onClick={() => void startVoiceprintFor(pid, WAKE_WORD_PRESETS[pid].short)}
                  >
                    <div style={{ fontWeight: 700, fontSize: 14.5 }}>{WAKE_WORD_PRESETS[pid].label}</div>
                    <div style={{ fontSize: 11.5, color: "rgba(203,213,225,.66)", marginTop: 4 }}>
                      {pid === "jarvi" ? "沉稳管家 · 亦可称「甲鱼」" : pid === "steve" ? "方块世界伙伴" : "品牌原声唤醒"}
                    </div>
                  </button>
                ))}
              </div>
              <div style={{ display: "flex", gap: 8, marginTop: 6 }}>
                <input
                  className="mc-onb-input"
                  style={{ fontSize: 14, padding: "8px 12px" }}
                  placeholder="也可在此输入自定义唤醒代号…"
                  value={customName}
                  onChange={(e) => setCustomName(e.target.value)}
                />
                <button
                  type="button"
                  className="mc-onb-btn primary"
                  style={{ whiteSpace: "nowrap" }}
                  disabled={customName.trim().length < 2}
                  onClick={() => { setSelectedPreset("custom"); setPhase("confirm_name"); }}
                >
                  <span>确认代号</span>
                  <ChevronRight size={14} />
                </button>
              </div>
            </div>
          )}

          {phase === "confirm_name" && (
            <div>
              <div style={{ fontSize: 13, color: "rgba(203,213,225,.82)", marginBottom: 8 }}>
                如识别有误字可直接修正；确认请说「对」或点击下方按钮：
              </div>
              <input className="mc-onb-input" value={customName} onChange={(e) => setCustomName(e.target.value)} />
              <div style={{ display: "flex", gap: 10, marginTop: 14, flexWrap: "wrap" }}>
                <button
                  type="button"
                  className="mc-onb-btn primary"
                  disabled={customName.trim().length < 2}
                  onClick={() => void startVoiceprintFor("custom", customName.trim())}
                >
                  <Check size={14} />
                  <span>确认「{customName.trim() || "..."}」并录入声纹</span>
                </button>
                <button type="button" className="mc-onb-btn" onClick={() => { setCustomName(""); setPhase("pick_name"); }}>
                  重新选择
                </button>
              </div>
            </div>
          )}

          {phase === "enroll_voiceprint" && (
            <div style={{ padding: "4px 0" }}>
              <div style={{ fontSize: 14, marginBottom: 12, color: "rgba(241,245,249,.94)" }}>
                {voiceprintDone
                  ? "专属声纹已安全锁定于本机。"
                  : `请以自然语速朗读第 ${enrollRound} 句：「${ENROLL_PHRASES[enrollRound - 1]}」`}
              </div>
              <div style={{ display: "flex", gap: 10, marginBottom: 14 }}>
                <div
                  className="mc-onb-preset mc-onb-preset-static"
                  style={{
                    flex: 1,
                    display: "flex",
                    alignItems: "center",
                    gap: 8,
                    borderColor: enrollRound === 2 || voiceprintDone ? "rgba(251,191,36,.72)" : "rgba(245,158,11,.55)",
                  }}
                >
                  {enrollRound === 2 || voiceprintDone ? <Check size={14} className="mc-onb-accent" /> : <Mic size={14} className="mc-onb-accent" />}
                  <span>第 1 句 · {enrollRound === 2 || voiceprintDone ? "已采集" : "录音中…"}</span>
                </div>
                <div
                  className="mc-onb-preset mc-onb-preset-static"
                  style={{
                    flex: 1,
                    display: "flex",
                    alignItems: "center",
                    gap: 8,
                    borderColor: voiceprintDone
                      ? "rgba(251,191,36,.72)"
                      : enrollRound === 2
                        ? "rgba(245,158,11,.55)"
                        : "rgba(255,255,255,.11)",
                  }}
                >
                  {voiceprintDone ? <Check size={14} className="mc-onb-accent" /> : enrollRound === 2 ? <Mic size={14} className="mc-onb-accent" /> : <Loader2 size={14} style={{ opacity: 0.55 }} />}
                  <span>第 2 句 · {voiceprintDone ? "已采集" : enrollRound === 2 ? "请朗读" : "等待中"}</span>
                </div>
              </div>
              <button type="button" className="mc-onb-btn" onClick={() => setPhase("test_wake")}>
                <span>跳过声纹，直接测试唤醒</span>
                <ChevronRight size={14} />
              </button>
            </div>
          )}

          {phase === "test_wake" && (
            <div style={{ padding: "4px 0" }}>
              <div style={{ fontSize: 14, lineHeight: 1.65, marginBottom: 14 }}>
                请尝试轻声呼唤 <strong className="mc-onb-accent">「嘿，{displayName}」</strong>
                {selectedPreset === "steve" ? " 或 Hey Steve" : selectedPreset === "jarvi" ? " 或 Hey Jarvi" : ""}。
              </div>
              <div style={{ display: "flex", gap: 10 }}>
                <button type="button" className="mc-onb-btn" onClick={() => setPhase("fleet_auth")}>
                  <span>跳过测试，进入下一步</span>
                  <ChevronRight size={14} />
                </button>
                <button type="button" className="mc-onb-btn" onClick={() => setPhase("pick_name")}>重新更换代号</button>
              </div>
            </div>
          )}

          {phase === "fleet_auth" && (
            <div>
              <div style={{ fontSize: 13.5, color: "rgba(226,232,240,.88)", marginBottom: 10, display: "flex", alignItems: "center", gap: 6 }}>
                <ShieldCheck size={15} className="mc-onb-accent" />
                <span>已探测到 <strong>{availableExecutors.length}</strong> 个本机可用工具，说「同意」或点击确认即可授权自进化：</span>
              </div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 12 }}>
                {(fleet?.executors || []).map((ex) => (
                  <button
                    type="button"
                    key={ex.id}
                    className={`mc-onb-btn compact ${selectedIds.includes(ex.id) ? "primary" : ""}`}
                    style={{ opacity: ex.available ? 1 : 0.38 }}
                    disabled={!ex.available}
                    onClick={() => toggleExecutor(ex.id)}
                  >
                    {ex.available ? <Check size={12} /> : null}
                    <span>{ex.name}</span>
                  </button>
                ))}
              </div>
              <div style={{ display: "flex", gap: 8, marginBottom: 14, flexWrap: "wrap" }}>
                {(["tiered", "confirm_all", "auto_light"] as const).map((p) => (
                  <button type="button" key={p} className={`mc-onb-btn compact ${policy === p ? "primary" : ""}`} onClick={() => setPolicy(p)}>
                    {p === "tiered" ? "分级授权（推荐）" : p === "confirm_all" ? "每次确认" : "轻量自动"}
                  </button>
                ))}
              </div>
              <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                <button type="button" className="mc-onb-btn primary" disabled={authorizing} onClick={() => void handleAuthorize()}>
                  <ShieldCheck size={14} />
                  <span>{authorizing ? "授权中…" : "同意授权并继续"}</span>
                </button>
                <button type="button" className="mc-onb-btn" onClick={() => setPhase("ready")}>暂不授权，跳过</button>
              </div>
            </div>
          )}

          {phase === "ready" && (
            <div>
              <div style={{ fontSize: 14, lineHeight: 1.65, marginBottom: 14 }}>
                唤醒代号已设为 <strong className="mc-onb-accent">{displayName}</strong>
                {voiceprintDone ? "（已绑定本机声纹）" : ""}。说一声「进入工作台」或点击下方按钮即可开始创作。
              </div>
              <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                <button type="button" className="mc-onb-btn primary" onClick={handleFinish}>
                  <span>进入工作台</span>
                  <ChevronRight size={14} />
                </button>
                <button type="button" className="mc-onb-btn" onClick={onQuickThemeToggle}>切换明暗主题</button>
                <button type="button" className="mc-onb-btn" onClick={() => { handleFinish(); onOpenEvolutionConsole(); }}>
                  打开进化控制台
                </button>
              </div>
            </div>
          )}
        </div>

        {phase !== "models_gate" && (
          <div className="mc-onb-transcript">
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontSize: 11.5, color: "rgba(253,230,138,.72)" }}>
                {hintMsg || (transcript ? "刚才听到：" : "本地 SenseVoice 实时聆听中…")}
              </div>
              <div style={{ fontSize: 13.5, fontWeight: 500, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis", marginTop: 2 }}>
                {transcript || "可直接开口说话，无需按键"}
              </div>
            </div>
            <div className="mc-onb-bars" aria-hidden="true">
              {[0.5, 0.85, 1, 0.8, 0.55].map((m, i) => {
                const level = reading || previewingVoice
                  ? Math.max(0.28, speechEnergy)
                  : speaking
                    ? Math.max(0.25, micLevel)
                    : 0.14;
                return <span key={i} style={{ height: `${Math.max(4, Math.round(level * 20 * m))}px` }} />;
              })}
            </div>
          </div>
        )}

        {micError && (
          <div className="mc-onb-err">
            {micError}
            <div style={{ marginTop: 6 }}>
              <button type="button" className="mc-onb-btn compact" onClick={() => void fetch("/api/system/open-mic-settings", { method: "POST", headers: getAuthHeaders() })}>
                打开系统麦克风设置
              </button>
            </div>
          </div>
        )}

        <div className="mc-onb-footer">
          <div className="mc-onb-footer-hint">
            <ShieldCheck size={12} />
            <span>语音与声纹均在本机处理，随时可在设置中修改</span>
          </div>
          <button type="button" className="mc-onb-btn ghost compact" onClick={handleFinish}>
            <SkipForward size={13} />
            <span>稍后再说</span>
          </button>
        </div>
      </div>
    </div>
  );
};
