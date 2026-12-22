import React, { useCallback, useEffect, useRef, useState } from "react";
import { concatInt16, OnboardingMicHandle, startOnboardingMic } from "../hooks/onboardingMic";
import { formatMicError, playSiriChime, WAKE_WORD_PRESETS, WakePresetId } from "../hooks/siriWakeUtils";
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
type Phase = "models_gate" | "ext_intro" | "pick_name" | "confirm_name" | "enroll_voiceprint" | "test_wake" | "fleet_auth" | "ready";

function speakThen(text: string, muted: boolean, onDone: () => void) {
  let done = false;
  let timer = 0;
  const finish = () => {
    if (done) return;
    done = true;
    window.clearTimeout(timer);
    timer = window.setTimeout(onDone, muted ? 0 : 220);
  };
  if (muted || !window.speechSynthesis) finish();
  else {
    try {
      const u = new SpeechSynthesisUtterance(text);
      u.lang = "zh-CN";
      u.rate = 1.06;
      u.onend = u.onerror = finish;
      // Some WebViews never signal end or error. Do not leave the mic paused.
      timer = window.setTimeout(() => { window.speechSynthesis.cancel(); finish(); },
        Math.min(20000, Math.max(4500, text.length * 340)));
      window.speechSynthesis.speak(u);
    } catch { finish(); }
  }
  return () => {
    done = true;
    window.clearTimeout(timer);
    try { window.speechSynthesis?.cancel(); } catch {}
  };
}

const enrollPhrases = ["今天我想测试一下语音助手的声音", "请听我说话，帮我打开工作台"];

export const VoiceOnboarding: React.FC<Props> = ({
  onQuickThemeToggle, onOpenEvolutionConsole, onToast, onComplete,
}) => {
  const [phase, setPhase] = useState<Phase>("models_gate");
  const [muted, setMuted] = useState(false);
  const [exiting, setExiting] = useState(false);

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
  const enrollClipsRef = useRef<Int16Array[]>([]);
  const busyRef = useRef(false);
  const prompting = useRef(false);
  const [reading, setReading] = useState(false);
  const [resolving, setResolving] = useState(false);
  phaseRef.current = phase;
  displayNameRef.current = displayName;
  enrollRoundRef.current = enrollRound;

  const saveWakeConfig = useCallback(async (preset: WakePresetId | "custom", name: string) => {
    const words = preset === "custom"
      ? [name, `嘿${name}`, `你好${name}`]
      : WAKE_WORD_PRESETS[preset].words;
    try {
      const saved = await fetch("/api/voice-live/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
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
    try { window.speechSynthesis?.cancel(); } catch {}
    phaseRef.current = "models_gate";
    micRef.current?.stop();
    micRef.current = null;
    try { localStorage.setItem("gamecraft_onboarding_done_v1", "1"); } catch {}
    setExiting(true);
    window.setTimeout(() => onComplete(), 300);
  }, [onComplete]);

  const handleAuthorize = useCallback(async () => {
    setAuthorizing(true);
    try {
      const res = await fetch("/api/fleet/authorize", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ authorized: true, policy, allowedExecutors: selectedIds }),
      }).then((r) => r.json());
      if (res.authorized) {
        onToast("🧬 本机自进化引擎已授权就绪");
        setPhase("ready");
      }
    } catch (err) {
      onToast(`授权失败: ${String(err)}`);
    } finally {
      setAuthorizing(false);
    }
  }, [policy, selectedIds, onToast]);

  // Step 0: Check bundled/downloaded local voice models first; auto-download if missing
  useEffect(() => {
    if (phase !== "models_gate") return;
    let alive = true;
    let kicked = false;
    const poll = async () => {
      try {
        const st = await fetch("/api/voice-live/status").then((r) => r.json());
        if (!alive) return;
        const m = st?.models || {};
        if (m.allReady) {
          setDlProgress(100);
          setPhase("pick_name");
          return;
        }
        setDlProgress(Number(m.downloadProgress || 0));
        setDlStage(m.downloadStage || "正在准备本地语音模型（~190MB）…");
        setDlError(m.downloadError || "");
        if (!m.downloading && !m.downloadError && !kicked) {
          kicked = true;
          await fetch("/api/voice-live/models/download", { method: "POST" });
        }
      } catch {
        if (alive) setPhase("pick_name");
      }
    };
    void poll();
    const iv = window.setInterval(() => void poll(), 1200);
    return () => { alive = false; window.clearInterval(iv); };
  }, [phase]);

  // Auto-yield onboarding mic whenever an external voice assistant takes over
  useEffect(() => {
    let alive = true;
    const checkExt = async () => {
      try {
        const st = await fetch("/api/voice-live/status").then((r) => r.json());
        if (!alive) return;
        if (st?.yieldedToExternal) {
          setExtTakeover(String(st.externalClientName || "外部语音助手"));
          try { window.speechSynthesis?.cancel(); } catch {}
          micRef.current?.pause();
          if (["models_gate", "pick_name", "confirm_name", "enroll_voiceprint", "test_wake"].includes(phaseRef.current)) {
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
  }, []);

  // Auto-scan local fleet when reaching fleet_auth
  useEffect(() => {
    if (phase !== "fleet_auth") return;
    fetch("/api/fleet/discover?force=true").then((r) => r.json()).then((d: FleetDiscovery) => {
      setFleet(d);
      const avail = (d.executors || []).filter((e) => e.available).map((e) => e.id);
      setSelectedIds(d.authorization?.allowedExecutors?.length ? d.authorization.allowedExecutors : avail);
    }).catch(() => {});
  }, [phase]);

  // Poll fleet auth so external voice calling evolve(action="authorize") auto-advances to ready
  useEffect(() => {
    if (phase !== "fleet_auth") return;
    const iv = window.setInterval(async () => {
      try {
        const d: FleetDiscovery = await fetch("/api/fleet/discover?force=false").then((r) => r.json());
        if (d?.authorization?.authorized) { setFleet(d); onToast("🎙 已通过外部语音完成自进化授权"); setPhase("ready"); }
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
        if (cur === "ext_intro" || cur === "pick_name" || cur === "test_wake") setPhase("fleet_auth");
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
      ext_intro: "欢迎来到 GameCraft！现在由我直接主持引导：你可以随时让我开发 3D 游戏、调光控镜、操控界面和样式外挂，或者自进化改造软件。准备好就告诉我进入下一步扫描本机工具。",
      pick_name: "正在设置内置唤醒词。",
      confirm_name: "正在确认自定义唤醒词。",
      enroll_voiceprint: "正在录入主人声纹。",
      test_wake: "正在测试语音唤醒。",
      fleet_auth: `本机已扫到 ${availCnt} 个可用工具。只要你同意，我就能在安全快照保护下帮你自进化升级，说同意即可授权。`,
      ready: "全部就绪！随时可以开始打造你的游戏，告诉我进入工作台即可关闭引导。",
    };
    void fetch("/api/voice-agent/onboarding-state", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        active: true, step: phase, hostedByExternal: Boolean(extTakeover),
        suggestedScript: scripts[phase] || "",
        availableActions: phase === "fleet_auth"
          ? ["evolve:authorize", "ui.onboarding_next", "ui.onboarding_finish"]
          : ["ui.onboarding_next", "ui.onboarding_step", "ui.onboarding_finish"],
      }),
    }).catch(() => {});
  }, [phase, extTakeover, fleet]);

  useEffect(() => () => {
    void fetch("/api/voice-agent/onboarding-state", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ active: false }),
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
    if (p === "models_gate" || busyRef.current) return;
    busyRef.current = true;
    setResolving(true);
    try {
      const qs = new URLSearchParams({ phase: p, expected_name: displayNameRef.current });
      const res = await fetch(`/api/voice-live/onboarding-listen?${qs.toString()}`, {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: new Blob([pcm.buffer as ArrayBuffer]),
      }).then((r) => r.json());
      if (phaseRef.current !== p || !micRef.current) return;
      const txt = String(res?.transcript || "").trim();
      setTranscript(txt);
      if (!res?.ok || !txt) {
        setHintMsg(res?.error || "没听清，请靠近麦克风再说一次。");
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
          setHintMsg("请读完屏幕上的整句话。名字已经选好了，这一步只录声纹。");
          return;
        }
        enrollClipsRef.current.push(pcm);
        if (enrollRoundRef.current === 1) {
          setEnrollRound(2);
          setHintMsg("已收到第一句，请读下一句");
        } else {
          setHintMsg("正在生成主人专属声纹…");
          const merged = concatInt16(enrollClipsRef.current);
          const er = await fetch("/api/voice-live/voiceprint/enroll", {
            method: "POST",
            headers: { "Content-Type": "application/octet-stream" },
            body: new Blob([merged.buffer as ArrayBuffer]),
          }).then((r) => r.json());
          if (phaseRef.current !== p || !micRef.current) return;
          if (er?.ok) {
            setVoiceprintDone(true);
            setHintMsg("声纹已保存在本机，可以测试唤醒了");
            playSiriChime("wake");
            window.setTimeout(() => { if (phaseRef.current === p && micRef.current) setPhase("test_wake"); }, 700);
          } else {
            setHintMsg(er?.error || "录音偏短，请再喊一遍试试");
            enrollClipsRef.current = [];
            setEnrollRound(1);
          }
        }
      } else if (p === "test_wake") {
        if (res?.wakeMatched) {
          playSiriChime("wake");
          setSiriFlash(true);
          setHintMsg(`唤醒成功！「${displayNameRef.current}」随时待命`);
          window.setTimeout(() => {
            setSiriFlash(false);
            if (phaseRef.current === p && micRef.current) setPhase("fleet_auth");
          }, 950);
        } else if (res?.isNext) setPhase("fleet_auth");
        else setHintMsg("这次没匹配到唤醒词。请再试「" + displayNameRef.current + "」，也可以重新选名字。");
      } else if (p === "fleet_auth") {
        if (res?.isConfirm) await handleAuthorize();
        else if (res?.isNext) setPhase("ready");
      } else if (p === "ready") {
        if (res?.isConfirm || res?.isNext) handleFinish();
      }
    } catch {
      setHintMsg("本地语音服务没有响应，请重试。");
    } finally { busyRef.current = false; setResolving(false); }
  }, [customName, handleAuthorize, handleFinish, voiceprintDone, startVoiceprintFor]);

  const handleClipRef = useRef(handleClipReady);
  handleClipRef.current = handleClipReady;

  // Mount local VAD mic once models_gate is passed
  useEffect(() => {
    if (phase === "models_gate" || extTakeover) return;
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
  }, [phase === "models_gate", extTakeover]);

  // Speak phase prompt & pause mic during TTS so it never triggers itself
  useEffect(() => {
    if (phase === "models_gate" || phase === "ext_intro" || extTakeover) return;
    let prompt = "";
    if (phase === "pick_name") {
      prompt = "你好！我是你的 GameCraft 语音伙伴。开始前，先给我取个名字吧——你可以直接喊贾维、史蒂夫、GameCraft，或者直接说出你想叫我的名字。";
    } else if (phase === "confirm_name") {
      prompt = `好呀，以后我就叫${customName}，对吗？如果字不对可以直接改，确认的话说对，接着跟读两句话录入声纹。`;
    } else if (phase === "enroll_voiceprint") {
      prompt = "请跟读：" + enrollPhrases[enrollRound - 1];
    } else if (phase === "test_wake") {
      prompt = "请试着喊一声「嘿，" + displayName + "」。";
    } else if (phase === "fleet_auth") {
      prompt = "我已经扫描了你电脑上可用的本机工具。同意授权我在安全快照保护下帮你自进化升级吗？直接说同意或点确认就行。";
    } else if (phase === "ready") {
      prompt = `全部准备就绪！以后随时喊「${displayName}」我就会马上回应你。`;
    }
    if (!prompt) return;
    prompting.current = !muted;
    setReading(!muted);
    if (!muted) micRef.current?.pause();
    const cancelPrompt = speakThen(prompt, muted, () => {
      prompting.current = false;
      setReading(false);
      micRef.current?.resume();
    });
    return () => { prompting.current = false; cancelPrompt(); };
  }, [phase, enrollRound, muted, extTakeover]);

  const stepIndex = phase === "models_gate" ? 0
    : (phase === "pick_name" || phase === "confirm_name" || phase === "enroll_voiceprint") ? 1
    : phase === "test_wake" ? 2 : phase === "fleet_auth" ? 3 : 4;
  const availableExecutors = (fleet?.executors || []).filter((e) => e.available);
  const toggleExecutor = (id: string) =>
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));

  return (
    <div className={`mc-onb-overlay ${exiting ? "is-exiting" : ""}`}>
      <style>{VOICE_ONBOARDING_CSS}</style>
      <div className="mc-onb-card">
        <div className="mc-onb-steps">
          {[1, 2, 3, 4].map((idx) => (
            <div key={idx} className={`mc-onb-step-dot ${stepIndex > idx ? "is-done" : stepIndex === idx ? "is-cur" : ""}`} />
          ))}
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 16, marginBottom: 16 }}>
          <div className={`mc-onb-orb ${siriFlash ? "is-siri" : listening ? "is-listening" : ""}`} title="本地语音引导">
            {siriFlash ? "✨" : listening ? "🎙" : "🤖"}
          </div>
          <div style={{ flex: 1 }}>
            <div style={{ fontSize: 18, fontWeight: 700 }}>
              {phase === "models_gate" && "正在准备内置本地语音引擎"}
              {phase === "ext_intro" && `欢迎来到 GameCraft · 由「${extTakeover || "外部语音助手"}」主持引导`}
              {phase === "pick_name" && "你好，我是你的 GameCraft 语音伙伴"}
              {phase === "confirm_name" && `以后我就叫「${customName || "自定义"}」，对吗？`}
              {phase === "enroll_voiceprint" && `为「${displayName}」录入两句声纹`}
              {phase === "test_wake" && `试着喊一声「嘿，${displayName}」`}
              {phase === "fleet_auth" && "本机工具扫描 & 语音授权自进化"}
              {phase === "ready" && `全部就绪！「${displayName}」随时待命`}
            </div>
            <div style={{ fontSize: 12.5, opacity: 0.72, marginTop: 4 }}>
              {phase === "models_gate"
                ? "本地离线模型就绪后立即进入全程语音交互引导"
                : reading ? "正在播放引导，播完即可说话，也可以静音跳过提示" : resolving ? "正在本机识别…" : listening ? (speaking ? "正在听你说话…" : "麦克风已开启，直接开口说话即可交互") : "可点击下方选项或打开麦克风语音交互"}
            </div>
          </div>
          <button className="mc-onb-btn" onClick={() => setMuted((m) => !m)} title="切换引导播报音">
            {muted ? "🔇" : "🔊"}
          </button>
        </div>

        {extTakeover && (
          <div style={{ marginBottom: 14, padding: "10px 14px", borderRadius: 12, background: "rgba(56,189,248,0.16)", border: "1px solid rgba(56,189,248,0.5)", fontSize: 13, display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
            <span>🎙 已由外部语音助手「{extTakeover}」接管，内置引导麦克风已自动让位。</span>
            <button className="mc-onb-btn primary" onClick={handleFinish}>直接进工作台</button>
          </div>
        )}

        {phase === "models_gate" && (
          <div>
            <div style={{ fontSize: 13.5, opacity: 0.9 }}>{dlStage}</div>
            <div className="mc-onb-progress"><div style={{ width: `${Math.max(8, dlProgress)}%` }} /></div>
            <div style={{ fontSize: 12, opacity: 0.65 }}>包含 SenseVoice 中英双语识别 + Silero VAD + 3D-Speaker 声纹模型（全部本地运行）</div>
            {dlError && (
              <div className="mc-onb-err">
                模型下载失败：{dlError}
                <div style={{ marginTop: 8, display: "flex", gap: 8 }}>
                  <button className="mc-onb-btn" onClick={() => { setDlError(""); void fetch("/api/voice-live/models/download", { method: "POST" }); }}>重试下载</button>
                  <button className="mc-onb-btn" onClick={() => setPhase("pick_name")}>先进入引导</button>
                </div>
              </div>
            )}
          </div>
        )}

        {phase === "ext_intro" && (
          <div>
            <div style={{ fontSize: 13.5, lineHeight: 1.65, opacity: 0.92, marginBottom: 14 }}>
              已跳过内置唤醒词与声纹设置，接下来全程由你的外部语音助手带你上手并接管操作：
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10, marginBottom: 14 }}>
              <div className="mc-onb-preset"><strong>🎮 3D 游戏开发与控镜</strong><div style={{ fontSize: 12, opacity: 0.72, marginTop: 4 }}>实时看画面、调光照、派发建模与代码任务</div></div>
              <div className="mc-onb-preset"><strong>🧬 自进化与界面后门</strong><div style={{ fontSize: 12, opacity: 0.72, marginTop: 4 }}>安全快照下升级软件本身、热注样式外挂</div></div>
            </div>
            <div style={{ display: "flex", gap: 10 }}>
              <button className="mc-onb-btn primary" onClick={() => setPhase("fleet_auth")}>下一步：扫描本机工具并授权</button>
              <button className="mc-onb-btn" onClick={handleFinish}>直接进入工作台</button>
            </div>
          </div>
        )}

        {phase === "pick_name" && (
          <div>
            <div style={{ fontSize: 13.5, lineHeight: 1.6, opacity: 0.9 }}>
              先给我取个名字（唤醒词）吧！直接开口喊下面任一名字，或者直接说你想叫我的自定义名字（比如“叫你小蓝”）：
            </div>
            <div className="mc-onb-presets">
              {(["jarvi", "steve", "gamecraft"] as WakePresetId[]).map((pid) => (
                <button
                  key={pid}
                  className={`mc-onb-preset ${selectedPreset === pid ? "is-active" : ""}`}
                  onClick={() => void startVoiceprintFor(pid, WAKE_WORD_PRESETS[pid].short)}
                >
                  <div style={{ fontWeight: 700, fontSize: 14.5 }}>{WAKE_WORD_PRESETS[pid].label}</div>
                  <div style={{ fontSize: 11.5, opacity: 0.65, marginTop: 4 }}>
                    {pid === "jarvi" ? "也可以喊「甲鱼」" : pid === "steve" ? "方块世界伙伴" : "品牌原声唤醒"}
                  </div>
                </button>
              ))}
            </div>
            <div style={{ display: "flex", gap: 8, marginTop: 6 }}>
              <input
                className="mc-onb-input"
                style={{ fontSize: 14, padding: "8px 12px" }}
                placeholder="也可以直接在这里输入自定义唤醒词…"
                value={customName}
                onChange={(e) => setCustomName(e.target.value)}
              />
              <button
                className="mc-onb-btn primary"
                disabled={customName.trim().length < 2}
                onClick={() => { setSelectedPreset("custom"); setPhase("confirm_name"); }}
              >
                用这个名字
              </button>
            </div>
          </div>
        )}

        {phase === "confirm_name" && (
          <div>
            <div style={{ fontSize: 13, opacity: 0.8, marginBottom: 8 }}>如果识别有错字可以直接改，确认请说“对”或点下方按钮：</div>
            <input className="mc-onb-input" value={customName} onChange={(e) => setCustomName(e.target.value)} />
            <div style={{ display: "flex", gap: 10, marginTop: 14 }}>
              <button className="mc-onb-btn primary" disabled={customName.trim().length < 2} onClick={() => void startVoiceprintFor("custom", customName.trim())}>
                确认「{customName.trim() || "..."}」并跟读两句话录声纹
              </button>
              <button className="mc-onb-btn" onClick={() => { setCustomName(""); setPhase("pick_name"); }}>重说 / 换一个</button>
            </div>
          </div>
        )}

        {phase === "enroll_voiceprint" && (
          <div style={{ padding: "8px 0" }}>
            <div style={{ fontSize: 14, marginBottom: 12 }}>
              {voiceprintDone ? "✅ 主人声纹已锁定！" : `请用平时的语速读第 ${enrollRound} 句「${enrollPhrases[enrollRound - 1]}」`}
            </div>
            <div style={{ display: "flex", gap: 10, marginBottom: 14 }}>
              <div className="mc-onb-preset" style={{ flex: 1, borderColor: enrollRound === 2 || voiceprintDone ? "#34d399" : "#818cf8" }}>
                第 1 句 {enrollRound === 2 || voiceprintDone ? "✅" : "🎙 录音中…"}
              </div>
              <div className="mc-onb-preset" style={{ flex: 1, borderColor: voiceprintDone ? "#34d399" : enrollRound === 2 ? "#818cf8" : "rgba(255,255,255,.12)" }}>
                第 2 句 {voiceprintDone ? "✅" : enrollRound === 2 ? "🎙 请读第二句" : "⏳ 等待中"}
              </div>
            </div>
            <button className="mc-onb-btn" onClick={() => setPhase("test_wake")}>暂时跳过声纹，直接试喊唤醒</button>
          </div>
        )}

        {phase === "test_wake" && (
          <div style={{ padding: "8px 0" }}>
            <div style={{ fontSize: 14, lineHeight: 1.6, marginBottom: 14 }}>
              现在试着喊一声 <strong style={{ color: "#7dd3fc" }}>「嘿，{displayName}」</strong>{selectedPreset === "steve" ? " 或 Hey Steve" : selectedPreset === "jarvi" ? " 或 Hey Jarvi" : ""}。
            </div>
            <div style={{ display: "flex", gap: 10 }}>
              <button className="mc-onb-btn" onClick={() => setPhase("fleet_auth")}>跳过试喊，进入下一步</button>
              <button className="mc-onb-btn" onClick={() => setPhase("pick_name")}>重新改名字</button>
            </div>
          </div>
        )}

        {phase === "fleet_auth" && (
          <div>
            <div style={{ fontSize: 13.5, opacity: 0.88, marginBottom: 10 }}>
              已探测到 <strong>{availableExecutors.length}</strong> 个本机可用工具，说一声「同意」或点下方按钮即可授权自进化：
            </div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 12 }}>
              {(fleet?.executors || []).map((ex) => (
                <button
                  key={ex.id}
                  className={`mc-onb-btn ${selectedIds.includes(ex.id) ? "primary" : ""}`}
                  style={{ opacity: ex.available ? 1 : 0.4 }}
                  disabled={!ex.available}
                  onClick={() => toggleExecutor(ex.id)}
                >
                  {ex.available ? "✓ " : "✕ "}{ex.name}
                </button>
              ))}
            </div>
            <div style={{ display: "flex", gap: 8, marginBottom: 12 }}>
              {(["tiered", "confirm_all", "auto_light"] as const).map((p) => (
                <button key={p} className={`mc-onb-btn ${policy === p ? "primary" : ""}`} onClick={() => setPolicy(p)}>
                  {p === "tiered" ? "分级授权（推荐）" : p === "confirm_all" ? "每次确认" : "轻量自动"}
                </button>
              ))}
            </div>
            <div style={{ display: "flex", gap: 10 }}>
              <button className="mc-onb-btn primary" disabled={authorizing} onClick={() => void handleAuthorize()}>
                {authorizing ? "授权中…" : "同意授权并继续"}
              </button>
              <button className="mc-onb-btn" onClick={() => setPhase("ready")}>暂不授权，跳过</button>
            </div>
          </div>
        )}

        {phase === "ready" && (
          <div>
            <div style={{ fontSize: 14, lineHeight: 1.6, marginBottom: 14 }}>
              唤醒词已设为 <strong style={{ color: "#7dd3fc" }}>{displayName}</strong>{voiceprintDone ? "（已绑定主人声纹）" : ""}。说一声「进入工作台」或点击下方按钮开始创作！
            </div>
            <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
              <button className="mc-onb-btn primary" onClick={handleFinish}>进入工作台</button>
              <button className="mc-onb-btn" onClick={onQuickThemeToggle}>切换明暗主题</button>
              <button className="mc-onb-btn" onClick={() => { handleFinish(); onOpenEvolutionConsole(); }}>打开进化控制台</button>
            </div>
          </div>
        )}

        {phase !== "models_gate" && (
          <div className="mc-onb-transcript">
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontSize: 11.5, opacity: 0.6 }}>{hintMsg || (transcript ? "刚才听到：" : "本地 SenseVoice 实时聆听中…")}</div>
              <div style={{ fontSize: 13.5, fontWeight: 500, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
                {transcript || "可以直接说话，无需按键"}
              </div>
            </div>
            <div className="mc-onb-bars" aria-hidden="true">
              {[0.5, 0.85, 1, 0.8, 0.55].map((m, i) => (
                <span key={i} style={{ height: `${Math.max(4, Math.round((speaking ? Math.max(0.25, micLevel) : 0.12) * 18 * m))}px` }} />
              ))}
            </div>
          </div>
        )}

        {micError && (
          <div className="mc-onb-err">
            {micError}
            <div style={{ marginTop: 6 }}>
              <button className="mc-onb-btn" onClick={() => void fetch("/api/system/open-mic-settings", { method: "POST" })}>
                打开系统麦克风设置
              </button>
            </div>
          </div>
        )}

        <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 14 }}>
          <button className="mc-onb-btn" style={{ opacity: 0.65 }} onClick={handleFinish}>跳过引导</button>
        </div>
      </div>
    </div>
  );
};
