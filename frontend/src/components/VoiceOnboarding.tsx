import React, { useCallback, useEffect, useState } from "react";

interface FleetExecutor {
  id: string;
  kind: string;
  name: string;
  role: string;
  available: boolean;
  version?: string;
}

interface FleetDiscovery {
  executors: FleetExecutor[];
  availableIds?: string[];
  authorization: {
    authorized: boolean;
    policy: string;
    allowedExecutors: string[];
  };
}

interface Props {
  voiceActive: boolean;
  onToggleVoice: () => void;
  onQuickThemeToggle: () => void;
  onOpenEvolutionConsole: () => void;
  onToast: (msg: string) => void;
  onComplete: () => void;
}

const STEP_SCRIPTS = [
  "欢迎来到工作台。我是你的语音总管，以后除了开发游戏，你随时可以动嘴让我操控界面，甚至让我按你的想法改造和升级这个软件本身。",
  "我刚刚扫描了你电脑上可用的本地模型与工具。只要你点头授权，我就会在安全快照保护下，调用这些本地引擎为你执行自进化升级。",
  "全部准备就绪！你现在可以直接开口让我切换色调、打开进化控制台，或者开始打造你的第一个项目。",
];

function speakGuide(text: string, muted: boolean) {
  if (muted || typeof window === "undefined" || !("speechSynthesis" in window)) return;
  try {
    window.speechSynthesis.cancel();
    const utter = new SpeechSynthesisUtterance(text);
    utter.lang = "zh-CN";
    utter.rate = 1.06;
    utter.pitch = 1.0;
    window.speechSynthesis.speak(utter);
  } catch {
    // ignore TTS errors on headless/unsupported engines
  }
}

export const VoiceOnboarding: React.FC<Props> = ({
  voiceActive,
  onToggleVoice,
  onQuickThemeToggle,
  onOpenEvolutionConsole,
  onToast,
  onComplete,
}) => {
  const [step, setStep] = useState<0 | 1 | 2>(0);
  const [muted, setMuted] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [authorizing, setAuthorizing] = useState(false);
  const [fleet, setFleet] = useState<FleetDiscovery | null>(null);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [policy, setPolicy] = useState<"tiered" | "confirm_all" | "auto_light">("tiered");
  const [exiting, setExiting] = useState(false);

  const scanFleet = useCallback(async (force = true) => {
    setScanning(true);
    try {
      const data: FleetDiscovery = await fetch(`/api/fleet/discover?force=${force ? "true" : "false"}`).then((r) => r.json());
      setFleet(data);
      const avail = (data.executors || []).filter((e) => e.available).map((e) => e.id);
      setSelectedIds((prev) => (prev.length > 0 ? prev : (data.authorization?.allowedExecutors?.length ? data.authorization.allowedExecutors : avail)));
      if (data.authorization?.policy === "confirm_all" || data.authorization?.policy === "auto_light" || data.authorization?.policy === "tiered") {
        setPolicy(data.authorization.policy);
      }
      return data;
    } catch {
      return null;
    } finally {
      setScanning(false);
    }
  }, []);

  // Speak step narration when step changes (unless user already opened live voice mic or muted)
  useEffect(() => {
    if (!voiceActive) {
      speakGuide(STEP_SCRIPTS[step], muted);
    }
    return () => {
      try { window.speechSynthesis?.cancel(); } catch {}
    };
  }, [step, muted, voiceActive]);

  // Auto-scan local fleet when entering Step 1 (index 1) + poll for voice-granted authorization
  useEffect(() => {
    if (step !== 1) return;
    scanFleet(true);
    const iv = window.setInterval(async () => {
      try {
        const d: FleetDiscovery = await fetch("/api/fleet/discover?force=false").then((r) => r.json());
        if (d.authorization?.authorized) {
          setFleet(d);
          onToast("🎙 已检测到语音授权成功，进入最后一步");
          setStep(2);
        }
      } catch {}
    }, 1800);
    return () => window.clearInterval(iv);
  }, [step, scanFleet, onToast]);

  const handleFinish = () => {
    try { window.speechSynthesis?.cancel(); } catch {}
    try { localStorage.setItem("mycraft_onboarding_done_v1", "1"); } catch {}
    setExiting(true);
    window.setTimeout(() => onComplete(), 340);
  };

  const handleAuthorize = async () => {
    setAuthorizing(true);
    try {
      const res = await fetch("/api/fleet/authorize", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ authorized: true, policy, allowedExecutors: selectedIds }),
      }).then((r) => r.json());
      if (res.authorized) {
        onToast("🧬 本机自进化引擎已授权就绪");
        setStep(2);
      }
    } catch (err) {
      onToast(`授权请求失败: ${String(err)}`);
    } finally {
      setAuthorizing(false);
    }
  };

  const toggleExecutor = (id: string) => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  const availableExecutors = (fleet?.executors || []).filter((e) => e.available);

  return (
    <div className={`mc-onb-overlay ${exiting ? "is-exiting" : ""}`}>
      <style>{`
        .mc-onb-overlay {
          position: fixed; inset: 0; z-index: 9995;
          display: flex; align-items: center; justify-content: center;
          background: rgba(10, 13, 20, 0.56);
          backdrop-filter: blur(26px) saturate(1.3);
          -webkit-backdrop-filter: blur(26px) saturate(1.3);
          animation: mcOnbFadeIn 380ms cubic-bezier(0.22, 1, 0.36, 1) forwards;
          transition: opacity 320ms ease, transform 320ms ease;
        }
        .mc-onb-overlay.is-exiting { opacity: 0; transform: scale(0.985); pointer-events: none; }
        @keyframes mcOnbFadeIn { from { opacity: 0; transform: scale(0.985); } to { opacity: 1; transform: scale(1); } }
        @keyframes mcOrbPulse {
          0%, 100% { transform: scale(1); box-shadow: 0 0 0 0 rgba(129, 140, 248, 0.45), 0 0 36px rgba(99, 102, 241, 0.45); }
          50% { transform: scale(1.06); box-shadow: 0 0 0 14px rgba(129, 140, 248, 0), 0 0 46px rgba(56, 189, 248, 0.65); }
        }
        .mc-onb-card {
          width: 600px; max-width: calc(100vw - 32px); max-height: 86vh; overflow-y: auto;
          border-radius: 22px; padding: 26px 28px 24px;
          background: rgba(18, 22, 34, 0.90); border: 1px solid rgba(255, 255, 255, 0.12);
          box-shadow: 0 30px 80px rgba(0, 0, 0, 0.55); color: #f1f5f9;
        }
        .mc-onb-orb {
          width: 62px; height: 62px; border-radius: 999px; flex-shrink: 0;
          background: radial-gradient(circle at 32% 30%, #93c5fd, #6366f1 55%, #312e81 100%);
          display: flex; align-items: center; justify-content: center; font-size: 24px;
          cursor: pointer; border: 1px solid rgba(255,255,255,0.28);
          animation: mcOrbPulse 2.4s ease-in-out infinite;
        }
        .mc-onb-orb.is-live { background: radial-gradient(circle at 32% 30%, #6ee7b7, #0ea5e9 55%, #4f46e5 100%); }
        .mc-onb-btn {
          padding: 8px 14px; border-radius: 10px; border: 1px solid rgba(255, 255, 255, 0.14);
          background: rgba(255, 255, 255, 0.06); color: #e2e8f0; font-size: 13px; cursor: pointer;
        }
        .mc-onb-primary {
          padding: 9px 18px; border-radius: 10px; border: 1px solid rgba(129, 140, 248, 0.65);
          background: linear-gradient(135deg, #6366f1, #4f46e5); color: #fff; font-size: 13px; font-weight: 600; cursor: pointer;
        }
        .mc-onb-primary:disabled { opacity: 0.55; cursor: not-allowed; }
      
        [data-theme="light"] .mc-onb-root { background: rgba(241, 245, 249, 0.62); color: #0f172a; }
        [data-theme="light"] .mc-onb-card { background: rgba(255, 255, 255, 0.92); border: 1px solid rgba(15, 23, 42, 0.12); box-shadow: 0 24px 64px rgba(15, 23, 42, 0.14); color: #0f172a; }
        [data-theme="light"] .mc-onb-btn { background: rgba(15, 23, 42, 0.05); border-color: rgba(15, 23, 42, 0.14); color: #1e293b; }
        [data-theme="light"] .mc-onb-card select { background: #f8fafc !important; color: #0f172a !important; border-color: rgba(15, 23, 42, 0.18) !important; }
      `}</style>

      <div className="mc-onb-card">
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 20 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
            <button
              className={`mc-onb-orb ${voiceActive ? "is-live" : ""}`}
              onClick={onToggleVoice}
              title={voiceActive ? "语音总管正在聆听（点击关闭）" : "点击唤醒实时语音总管"}
            >
              {voiceActive ? "🎙️" : "✨"}
            </button>
            <div>
              <div style={{ fontSize: 17, fontWeight: 700, letterSpacing: "0.02em" }}>
                {step === 0 ? "你好，我是你的语音总管" : step === 1 ? "探测本机模型与授权自进化" : "一切就绪，随时开口"}
              </div>
              <div style={{ fontSize: 12, color: "#94a3b8", marginTop: 3 }}>
                步骤 {step + 1} / 3 · {voiceActive ? "实时语音已开启，可以直接说话交互" : "可点击左侧光球随时语音对话"}
              </div>
            </div>
          </div>
          <div style={{ display: "flex", gap: 6 }}>
            <button className="mc-onb-btn" style={{ padding: "5px 10px", fontSize: 12 }} onClick={() => setMuted((m) => !m)}>
              {muted ? "🔇 静音" : "🔊 播报"}
            </button>
            <button className="mc-onb-btn" style={{ padding: "5px 10px", fontSize: 12 }} onClick={handleFinish}>
              跳过
            </button>
          </div>
        </div>

        {step === 0 && (
          <div>
            <div style={{ fontSize: 14, lineHeight: 1.75, color: "#cbd5e1", marginBottom: 18 }}>
              除了陪你写代码、搭世界，我还拥有这套软件的<strong>专属控制后门</strong>——动动嘴就能让我瞬间切换界面色调、排版、开关面板，甚至在你授权后，按你的想法<strong>亲自改造和升级这个软件本身</strong>。
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10, marginBottom: 22 }}>
              <div style={{ padding: 12, borderRadius: 12, background: "rgba(255,255,255,0.04)", border: "1px solid rgba(255,255,255,0.08)" }}>
                <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 4 }}>⚡ 毫秒级语音控界面</div>
                <div style={{ fontSize: 12, color: "#94a3b8", marginBottom: 8 }}>切深浅色、注入定制风格、开关任意窗口，免刷新瞬间生效。</div>
                <button className="mc-onb-btn" style={{ fontSize: 12, padding: "5px 10px" }} onClick={onQuickThemeToggle}>
                  点我试试瞬间切深/浅色
                </button>
              </div>
              <div style={{ padding: 12, borderRadius: 12, background: "rgba(255,255,255,0.04)", border: "1px solid rgba(255,255,255,0.08)" }}>
                <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 4 }}>🛡️ 改不死的时光机防线</div>
                <div style={{ fontSize: 12, color: "#94a3b8" }}>每次自进化前自动打快照，卡死自动回滚并报错，随时可一键撤回。</div>
              </div>
            </div>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <button className="mc-onb-btn" onClick={onToggleVoice}>
                {voiceActive ? "🎙️ 正在聆听..." : "🎙️ 唤醒实时语音"}
              </button>
              <button className="mc-onb-primary" onClick={() => setStep(1)}>
                下一步：扫描本机模型 →
              </button>
            </div>
          </div>
        )}

        {step === 1 && (
          <div>
            <div style={{ fontSize: 13, color: "#cbd5e1", lineHeight: 1.65, marginBottom: 12 }}>
              {scanning
                ? "正在扫描你电脑上已安装的本地模型与 CLI 执行引擎..."
                : `已在本机检测到 ${availableExecutors.length} 个可用执行引擎。勾选你允许语音总管调用的引擎，点击下方授权（或直接对语音助手说“我同意授权”）：`}
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 8, marginBottom: 14, maxHeight: 200, overflowY: "auto" }}>
              {availableExecutors.length === 0 && !scanning ? (
                <div style={{ padding: 14, borderRadius: 10, background: "rgba(255,255,255,0.04)", color: "#94a3b8", fontSize: 12 }}>
                  暂未检测到本机 CLI，你仍可使用界面控制与外挂样式功能，稍后可在 🧬 控制台重新扫描。
                </div>
              ) : (
                availableExecutors.map((ex) => {
                  const checked = selectedIds.includes(ex.id);
                  return (
                    <div
                      key={ex.id}
                      onClick={() => toggleExecutor(ex.id)}
                      style={{
                        display: "flex", justifyContent: "space-between", alignItems: "center",
                        padding: "10px 12px", borderRadius: 10, cursor: "pointer",
                        background: checked ? "rgba(99,102,241,0.16)" : "rgba(255,255,255,0.04)",
                        border: `1px solid ${checked ? "rgba(129,140,248,0.65)" : "rgba(255,255,255,0.08)"}`,
                      }}
                    >
                      <div>
                        <div style={{ fontWeight: 600, fontSize: 13 }}>{ex.name} <span style={{ fontSize: 11, color: "#94a3b8", fontWeight: 400 }}>({ex.id})</span></div>
                        <div style={{ fontSize: 11, color: "#94a3b8", marginTop: 2 }}>{ex.role}</div>
                      </div>
                      <span style={{ fontSize: 12, color: checked ? "#a5b4fc" : "#64748b", fontWeight: 600 }}>
                        {checked ? "✓ 已选" : "点击勾选"}
                      </span>
                    </div>
                  );
                })
              )}
            </div>

            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, marginBottom: 18, padding: "10px 12px", borderRadius: 10, background: "rgba(255,255,255,0.04)" }}>
              <span style={{ fontSize: 12, color: "#cbd5e1" }}>自进化确认策略</span>
              <select
                value={policy}
                onChange={(e) => setPolicy(e.target.value as "tiered" | "confirm_all" | "auto_light")}
                style={{ padding: "5px 8px", borderRadius: 8, background: "rgba(0,0,0,0.4)", color: "#f1f5f9", border: "1px solid rgba(255,255,255,0.14)", fontSize: 12 }}
              >
                <option value="tiered">分级授权（推荐：轻改直生效 / 重改先确认）</option>
                <option value="confirm_all">全部修改均需人工确认</option>
                <option value="auto_light">仅自动执行轻量样式修改</option>
              </select>
            </div>

            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <button className="mc-onb-btn" onClick={() => setStep(0)}>← 上一步</button>
              <div style={{ display: "flex", gap: 8 }}>
                <button className="mc-onb-btn" onClick={() => setStep(2)}>暂不授权</button>
                <button className="mc-onb-primary" disabled={authorizing} onClick={handleAuthorize}>
                  {authorizing ? "正在授权..." : "同意并授权启用自进化"}
                </button>
              </div>
            </div>
          </div>
        )}

        {step === 2 && (
          <div>
            <div style={{ fontSize: 14, color: "#cbd5e1", lineHeight: 1.7, marginBottom: 14 }}>
              太棒了！现在你可以随时通过顶部语音助手或右上角 <strong>🧬 自进化控制台</strong> 指挥一切。试试先说这几句：
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 8, marginBottom: 20 }}>
              <div style={{ padding: "10px 12px", borderRadius: 10, background: "rgba(255,255,255,0.04)", border: "1px solid rgba(255,255,255,0.08)", fontSize: 13 }}>
                🎙️ “把界面色调调成深色 / 浅色，或者加一套圆角风格外挂”
              </div>
              <div style={{ padding: "10px 12px", borderRadius: 10, background: "rgba(255,255,255,0.04)", border: "1px solid rgba(255,255,255,0.08)", fontSize: 13 }}>
                🎙️ “帮我给工作台加一个新功能，改完之前先打快照”
              </div>
              <div style={{ padding: "10px 12px", borderRadius: 10, background: "rgba(255,255,255,0.04)", border: "1px solid rgba(255,255,255,0.08)", fontSize: 13 }}>
                🎙️ “撤回刚才那次修改 / 检查地基有没有无损更新”
              </div>
            </div>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <button className="mc-onb-btn" onClick={() => { handleFinish(); onOpenEvolutionConsole(); }}>
                先逛逛 🧬 进化控制台
              </button>
              <button className="mc-onb-primary" onClick={handleFinish}>
                进入工作台 →
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
