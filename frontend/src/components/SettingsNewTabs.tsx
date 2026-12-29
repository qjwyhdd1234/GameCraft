import React, { useEffect, useRef, useState } from "react";
import {
  Activity,
  Box,
  ChevronDown,
  ChevronRight,
  Cpu,
  Download,
  Eye,
  KeyRound,
  Layers,
  Loader2,
  Mic,
  Plug,
  Radio,
  RefreshCw,
  Save,
  ScanEye,
  ShieldCheck,
  Sparkles,
  Square,
  Trash2,
  Video,
  Volume2,
  Wrench,
} from "lucide-react";
import { api } from "../api";
import { DEFAULT_JARVIS_VOICE_ID, JARVIS_TTS_PRESETS, speakWithJarvisVoice } from "../utils/jarvisAudio";
import type {
  AppConfig,
  EngineConfig,
  McpGatewayStatus,
  StudioCompanionStatus,
  VoiceLiveStatus,
} from "../types";

function Switch({ checked, onChange }: { checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      className={`switch ${checked ? "on" : ""}`}
      onClick={(e) => {
        e.stopPropagation();
        onChange(!checked);
      }}
    />
  );
}

const LIVE_MODEL_LABELS: Record<string, string> = {
  "gemini-4-live": "Gemini 4 Live · 免费层主力（无 RPM/RPD 封顶）",
  "gemini-live-1": "Gemini Live 1 (GA) · 70+ 语言 / 131K 上下文",
  "gemini-live-duplex-1": "Gemini Live Duplex 1 · 全双工视听（热窗防撞限）",
  "gemini-3.8-live": "Gemini 3.8 Live · 稳定兜底",
  "gemini-3.1-flash-live-preview": "Gemini 3.1 Flash Live (Preview)",
  "gemini-2.5-flash-native-audio-latest": "Gemini 2.5 Flash Native Audio",
};

/* =========================================================================
 * TAB: Voice Live & Multi-Key Pool
 * ========================================================================= */
export const VoicePoolTab: React.FC<{
  config: AppConfig;
  geminiKeysText: string;
  setGeminiKeysText: (v: string) => void;
  onSaveEngine: (patch: Partial<EngineConfig>) => Promise<void>;
  setStatusMsg: (msg: { ok: boolean; text: string } | null) => void;
}> = ({ config, geminiKeysText, setGeminiKeysText, onSaveEngine, setStatusMsg }) => {
  const [status, setStatus] = useState<VoiceLiveStatus | null>(null);
  const [loading, setLoading] = useState(false);
  const [savingKeys, setSavingKeys] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [previewingTts, setPreviewingTts] = useState(false);
  const stopPreviewRef = useRef<(() => void) | null>(null);

  useEffect(() => () => {
    stopPreviewRef.current?.();
    stopPreviewRef.current = null;
  }, []);

  const refresh = async () => {
    setLoading(true);
    try {
      const res = await api.getVoiceLiveStatus();
      setStatus(res);
    } catch {
      setStatus(null);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    refresh();
  }, []);

  const patchVoice = async (patch: Record<string, any>, toast?: string) => {
    try {
      const res = await api.updateVoiceLiveConfig(patch);
      setStatus(res);
      if (toast) setStatusMsg({ ok: true, text: toast });
    } catch (e: any) {
      setStatusMsg({ ok: false, text: `语音配置更新失败：${e?.message || String(e)}` });
    }
  };

  const handleSaveKeyPool = async () => {
    const keys = geminiKeysText
      .split(/\r?\n|,/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (keys.length === 0) {
      setStatusMsg({ ok: false, text: "请至少粘贴 1 个有效的 Gemini API Key（每行一个）" });
      return;
    }
    setSavingKeys(true);
    try {
      await onSaveEngine({ geminiApiKeys: keys });
      setGeminiKeysText("");
      await refresh();
      setStatusMsg({ ok: true, text: `已更新多账号 Key 池（共 ${keys.length} 把 Key），429 自动轮换已生效` });
    } catch (e: any) {
      setStatusMsg({ ok: false, text: `保存 Key 池失败：${e?.message || String(e)}` });
    } finally {
      setSavingKeys(false);
    }
  };

  const handleDownloadModels = async () => {
    setDownloading(true);
    try {
      await api.downloadVoiceModels();
      setStatusMsg({ ok: true, text: "已启动本地语音 ONNX 模型下载（SenseVoice + Silero VAD + 声纹）" });
      setTimeout(refresh, 1500);
    } catch (e: any) {
      setStatusMsg({ ok: false, text: `模型下载触发失败：${e?.message || String(e)}` });
    } finally {
      setDownloading(false);
    }
  };

  const handleClearVoiceprint = async () => {
    try {
      await api.clearVoiceprint();
      await refresh();
      setStatusMsg({ ok: true, text: "已清除已录入的声纹档案" });
    } catch (e: any) {
      setStatusMsg({ ok: false, text: `清除声纹失败：${e?.message || String(e)}` });
    }
  };

  const settings = status?.settings;
  const keyCount = status?.keyCount ?? config.engine.geminiApiKeys.length ?? 0;
  const activeKeyIdx = status?.activeKeyIndex ?? (keyCount > 0 ? 1 : 0);
  const availModels = status?.availableLiveModels?.length
    ? status.availableLiveModels
    : ["gemini-4-live", "gemini-live-1", "gemini-live-duplex-1", "gemini-3.8-live"];
  const models = status?.models;

  return (
    <>
      <div className="settings-stat-grid">
        <div className="settings-stat-card">
          <div className="settings-stat-label">
            <KeyRound size={12} /> 多账号 Key 池
          </div>
          <div className="settings-stat-value">
            {keyCount > 0 ? `Key #${activeKeyIdx} / 共 ${keyCount} 把` : "未配置 Key"}
          </div>
          <div className="settings-stat-meta">
            {keyCount > 1 ? "遇 429 自动切换并冷却 75s" : "建议填入多账号 Key 防免费层撞限"}
          </div>
        </div>

        <div className="settings-stat-card">
          <div className="settings-stat-label">
            <Radio size={12} /> 当前激活 Live 模型
          </div>
          <div className="settings-stat-value mono">{status?.activeLiveModel || settings?.liveModel || "gemini-4-live"}</div>
          <div className="settings-stat-meta">
            引擎：{settings?.engine === "gemini_live" ? "Gemini Live 原生双工" : "本地零费混合模式"}
          </div>
        </div>

        <div className="settings-stat-card">
          <div className="settings-stat-label">
            <ShieldCheck size={12} /> 声纹与本地 ONNX
          </div>
          <div className="settings-stat-value">
            {status?.voiceprintEnrolled ? "声纹锁已录入" : "未录声纹"}
          </div>
          <div className="settings-stat-meta">
            {models?.allReady ? "SenseVoice / VAD / 3D-Speaker 就绪" : models?.downloading ? `下载中 ${Math.min(100, Math.round((models.downloadProgress || 0) <= 1 ? (models.downloadProgress || 0) * 100 : (models.downloadProgress || 0)))}%` : "本地模型未完全下载"}
          </div>
        </div>
      </div>

      {status?.fallbackNotice && (
        <div
          className="setting-row"
          style={{ borderColor: "rgba(251, 191, 36, 0.35)", background: "rgba(251, 191, 36, 0.07)" }}
        >
          <div style={{ fontSize: 11.5, color: "#fbbf24" }}>
            自动降级提示：{status.fallbackNotice}
          </div>
        </div>
      )}

      <div className="settings-group">
        <div className="settings-group-header">
          <div className="settings-group-title">
            <KeyRound size={13} /> 多账号 Gemini API Key 自动轮换池
          </div>
          <button type="button" className="btn btn-ghost btn-sm" onClick={refresh} disabled={loading}>
            <RefreshCw size={11} className={loading ? "spin" : ""} /> 刷新状态
          </button>
        </div>
        <div className="settings-group-card">
          <div className="setting-row" style={{ flexDirection: "column", alignItems: "stretch", gap: 9 }}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
              <div>
                <div className="setting-row-title">
                  批量填入不同 Google 账号 / 独立 Project 的 Gemini API Keys
                </div>
                <div className="setting-row-desc">
                  每行一个 Key（或逗号分隔）。触发 429 限流时自动切到下一把 Key 并对该 (Key, 模型) 冷却 75s，且自动沿 Duplex-1 → Live-1 → 4-Live → 本地混合链降级。留空不会覆盖已保存密钥。
                </div>
              </div>
              <span className="model-badge-mini">{keyCount} KEYS</span>
            </div>
            <textarea
              className="textarea mono"
              rows={3}
              placeholder={"AIzaSy...（账号 1 / Project A）\nAIzaSy...（账号 2 / Project B）\nAIzaSy...（账号 3 / Project C）"}
              value={geminiKeysText}
              onChange={(e) => setGeminiKeysText(e.target.value)}
            />
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
              <span style={{ fontSize: 11, color: "var(--ink-3)" }}>
                与「模型与通道」中的 Gemini 直连密钥池完全共享，一次填入全局生效
              </span>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={handleSaveKeyPool}
                disabled={savingKeys || !geminiKeysText.trim()}
              >
                {savingKeys ? <Loader2 size={12} className="spin" /> : <Save size={12} />}
                立即更新 Key 池
              </button>
            </div>
          </div>
        </div>
      </div>

      <div className="settings-group">
        <div className="settings-group-header">
          <div className="settings-group-title">
            <Mic size={13} /> 实时语音引擎与 Live 模型策略
          </div>
          <span className="settings-group-sub">修改即刻热生效，无需重启</span>
        </div>
        <div className="settings-group-card">
          <div className="setting-row">
            <div>
              <div className="setting-row-title">实时语音驱动引擎</div>
              <div className="setting-row-desc">
                本地零费混合：本机 ONNX 听写+声纹+意图门禁，零额度消耗；Gemini Live：云端原生端到端语音双工
              </div>
            </div>
            <div className="seg-pill">
              <button
                type="button"
                className={(settings?.engine || "local_hybrid") === "local_hybrid" ? "active" : ""}
                onClick={() => patchVoice({ engine: "local_hybrid" }, "已切换为本地零费混合模式")}
              >
                本地零费混合
              </button>
              <button
                type="button"
                className={settings?.engine === "gemini_live" ? "active" : ""}
                onClick={() => patchVoice({ engine: "gemini_live" }, "已切换为 Gemini Live 原生双工")}
              >
                Gemini Live
              </button>
            </div>
          </div>

          <div className="setting-row">
            <div>
              <div className="setting-row-title">首选 Gemini Live 模型</div>
              <div className="setting-row-desc">
                免费层级日常建议选 gemini-4-live；选 Live-1 / Duplex-1 时系统会自动启用 55s 热窗与多 Key 防撞限
              </div>
            </div>
            <select
              className="select mono"
              style={{ minWidth: 260, height: 30, fontSize: 11.5 }}
              value={settings?.liveModel || "gemini-4-live"}
              onChange={(e) => patchVoice({ liveModel: e.target.value }, `Live 模型已设为 ${e.target.value}`)}
            >
              {availModels.map((m) => (
                <option key={m} value={m}>
                  {LIVE_MODEL_LABELS[m] || m}
                </option>
              ))}
            </select>
          </div>

          <div className="setting-row">
            <div>
              <div className="setting-row-title">AI 语音回复播报 (TTS) 与音色</div>
              <div className="setting-row-desc">开启后操作完成与共创对话自动用全息管家神经人声播报</div>
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              {(() => {
                const ttsPresets = status?.ttsPresets?.length ? status.ttsPresets : JARVIS_TTS_PRESETS;
                const activeTtsVoice = settings?.ttsVoice || DEFAULT_JARVIS_VOICE_ID;
                const activePreset = ttsPresets.find((p) => p.id === activeTtsVoice);
                const hasCurrentPreset = Boolean(activePreset);
                const handlePreview = () => {
                  if (previewingTts) {
                    stopPreviewRef.current?.();
                    stopPreviewRef.current = null;
                    setPreviewingTts(false);
                    return;
                  }
                  setPreviewingTts(true);
                  stopPreviewRef.current = speakWithJarvisVoice({
                    text: "先生，GameCraft 全息语音核心已就绪，随时听候指令。",
                    voice: activeTtsVoice,
                    holoDsp: activePreset?.holoDsp,
                    muted: false,
                    onDone: () => {
                      stopPreviewRef.current = null;
                      setPreviewingTts(false);
                    },
                  });
                };
                return (
                  <>
                    <select
                      className="select"
                      style={{ height: 28, fontSize: 11.5, maxWidth: 240 }}
                      value={activeTtsVoice}
                      onChange={(e) => {
                        const nextId = e.target.value;
                        const picked = ttsPresets.find((p) => p.id === nextId);
                        patchVoice({ ttsVoice: nextId }, `播报音色已切换为 ${picked?.label || nextId}`);
                      }}
                    >
                      {!hasCurrentPreset && (
                        <option value={activeTtsVoice}>{activeTtsVoice}（自定义）</option>
                      )}
                      {ttsPresets.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.label}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      className="btn ghost"
                      style={{ height: 28, padding: "0 10px", fontSize: 11.5, display: "inline-flex", alignItems: "center", gap: 4 }}
                      onClick={handlePreview}
                      title={previewingTts ? "停止试听" : "试听当前音色"}
                    >
                      {previewingTts ? <Square size={11} /> : <Volume2 size={12} />}
                      {previewingTts ? "停止" : "试听"}
                    </button>
                  </>
                );
              })()}
              <Switch
                checked={settings?.ttsEnabled !== false}
                onChange={(v) => patchVoice({ ttsEnabled: v }, v ? "已开启语音播报" : "已关闭语音播报")}
              />
            </div>
          </div>

          <div className="setting-row">
            <div>
              <div className="setting-row-title">全息语音开场引导（J.A.R.V.I.S. 交互教程）</div>
              <div className="setting-row-desc">随时重新体验全息球体启动引导、更换唤醒代号与录制专属声纹</div>
            </div>
            <button
              type="button"
              className="btn ghost"
              style={{ height: 28, padding: "0 12px", fontSize: 11.5, display: "inline-flex", alignItems: "center", gap: 5 }}
              onClick={() => window.dispatchEvent(new CustomEvent("gamecraft:replay-onboarding"))}
            >
              <Sparkles size={12} /> 重播全息引导
            </button>
          </div>
        </div>
      </div>

      <div className="settings-group">
        <div className="settings-group-header">
          <div className="settings-group-title">
            <Sparkles size={13} /> 意图门禁、3D 视觉喂图与声纹锁
          </div>
        </div>
        <div className="settings-group-card">
          <div className="setting-row">
            <div>
              <div className="setting-row-title">零费意图门禁（Gemini Decision-2）</div>
              <div className="setting-row-desc">
                常开麦时自动区分“自言自语 / 旁人聊天”与“对 AI 下达指令”，仅在真正叫你干活时才唤醒云端模型
              </div>
            </div>
            <Switch
              checked={settings?.useDecisionGate !== false}
              onChange={(v) => patchVoice({ useDecisionGate: v }, v ? "已开启意图门禁" : "已关闭意图门禁")}
            />
          </div>

          <div className="setting-row">
            <div>
              <div className="setting-row-title">语音对话按需附带 3D 视口关键帧（640px 省流）</div>
              <div className="setting-row-desc">
                说“看下这个模型 / 改一下这里”时自动抓取最新 1 帧 640px 3D 实机画面喂给 Live 模型，不连续烧视频额度
              </div>
            </div>
            <Switch
              checked={settings?.visionFeedEnabled !== false}
              onChange={(v) => patchVoice({ visionFeedEnabled: v }, v ? "已开启按需 3D 视觉喂图" : "已关闭视觉喂图")}
            />
          </div>

          <div className="setting-row">
            <div>
              <div className="setting-row-title">声纹识别相似度阈值</div>
              <div className="setting-row-desc">
                越高越严格（抗旁人误触发）；环境嘈杂或换麦克风时可适当调低至 0.62 左右
              </div>
            </div>
            <div className="settings-slider-wrap">
              <input
                type="range"
                min={0.5}
                max={0.9}
                step={0.02}
                value={settings?.voiceprintThreshold ?? 0.68}
                onChange={(e) => patchVoice({ voiceprintThreshold: Number(e.target.value) })}
              />
              <span className="settings-slider-val mono">
                {(settings?.voiceprintThreshold ?? 0.68).toFixed(2)}
              </span>
            </div>
          </div>

          <div className="setting-row">
            <div>
              <div className="setting-row-title">本地语音 ONNX 模型包与声纹管理</div>
              <div className="setting-row-desc">
                包含 SenseVoice 语音识别、Silero VAD 端点检测与 3D-Speaker 声纹提取，全本地 CPU 推理零费用
              </div>
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <button
                type="button"
                className="btn btn-sm"
                onClick={handleDownloadModels}
                disabled={downloading || models?.downloading}
              >
                {downloading || models?.downloading ? <Loader2 size={12} className="spin" /> : <Download size={12} />}
                {models?.allReady ? "校验模型包" : "下载本地模型"}
              </button>
              {status?.voiceprintEnrolled && (
                <button type="button" className="btn btn-danger-ghost btn-sm" onClick={handleClearVoiceprint}>
                  <Trash2 size={12} /> 清除声纹
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </>
  );
};

/* =========================================================================
 * TAB: Real-Time 3D Viewport & Vision
 * ========================================================================= */
export const ViewportVisionTab: React.FC<{
  autoCapture: boolean;
  setAutoCapture: (v: boolean) => void;
  autoDecompose: boolean;
  setAutoDecompose: (v: boolean) => void;
  setStatusMsg: (msg: { ok: boolean; text: string } | null) => void;
}> = ({ autoCapture, setAutoCapture, autoDecompose, setAutoDecompose, setStatusMsg }) => {
  const [vpStatus, setVpStatus] = useState<Record<string, any> | null>(null);
  const [samStatus, setSamStatus] = useState<Record<string, any> | null>(null);
  const [loading, setLoading] = useState(false);
  const [calibrating, setCalibrating] = useState(false);

  const refresh = async () => {
    setLoading(true);
    try {
      const [vp, sam] = await Promise.all([
        api.getViewportStreamStatus().catch(() => null),
        api.getSamStatus().catch(() => null),
      ]);
      setVpStatus(vp);
      setSamStatus(sam);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    refresh();
  }, []);

  const updateVp = async (patch: {
    fps?: number;
    quality?: number;
    maxWidth?: number;
    cropMode?: "auto" | "full" | "custom";
    smartThrottle?: boolean;
  }) => {
    try {
      const res = await api.updateViewportStreamConfig(patch);
      setVpStatus(res);
      setStatusMsg({ ok: true, text: "已应用 3D 实时视口流参数" });
    } catch (e: any) {
      setStatusMsg({ ok: false, text: `视口参数更新失败：${e?.message || String(e)}` });
    }
  };

  const handleCalibrate = async () => {
    setCalibrating(true);
    try {
      const res = await api.calibrateViewportStream();
      setVpStatus(res);
      setStatusMsg({ ok: true, text: "已完成 Studio 3D 视口裁切区域自动校准" });
    } catch (e: any) {
      setStatusMsg({ ok: false, text: `校准失败：${e?.message || String(e)}` });
    } finally {
      setCalibrating(false);
    }
  };

  const fps = Number(vpStatus?.targetFps ?? vpStatus?.fps ?? 30);
  const quality = Number(vpStatus?.quality ?? 82);
  const maxWidth = Number(vpStatus?.maxWidth ?? 1280);
  const cropMode = (vpStatus?.cropMode || "auto") as "auto" | "full" | "custom";
  const smartThrottle = vpStatus?.smartThrottle !== false;

  return (
    <>
      <div className="settings-stat-grid">
        <div className="settings-stat-card">
          <div className="settings-stat-label">
            <Video size={12} /> 实时视口流（WGC）
          </div>
          <div className="settings-stat-value">
            {vpStatus?.streaming ? `推流中 · ${vpStatus?.actualFps ?? fps} FPS` : vpStatus?.windowFound ? "已锁定 Studio 窗口" : "待连接 Studio"}
          </div>
          <div className="settings-stat-meta">
            {vpStatus?.windowTitle || "打开 Roblox Studio 后自动后台捕获"}
          </div>
        </div>

        <div className="settings-stat-card">
          <div className="settings-stat-label">
            <ScanEye size={12} /> MobileSAM 荧光圈选
          </div>
          <div className="settings-stat-value">
            {samStatus?.available ? "本地 ONNX 加速就绪" : "启发式轮廓兜底"}
          </div>
          <div className="settings-stat-meta">
            {samStatus?.device || samStatus?.provider || "支持点击对象精准贴边抠图"}
          </div>
        </div>

        <div className="settings-stat-card">
          <div className="settings-stat-label">
            <Activity size={12} /> 当前输出规格
          </div>
          <div className="settings-stat-value mono">
            {maxWidth}px · Q{quality}
          </div>
          <div className="settings-stat-meta">
            裁切：{cropMode === "auto" ? "智能去除 Studio 边栏" : cropMode === "full" ? "完整窗口" : "自定义"}
          </div>
        </div>
      </div>

      <div className="settings-group">
        <div className="settings-group-header">
          <div className="settings-group-title">
            <Video size={13} /> 实时 3D 视口推流参数
          </div>
          <div style={{ display: "flex", gap: 6 }}>
            <button type="button" className="btn btn-sm" onClick={handleCalibrate} disabled={calibrating}>
              {calibrating ? <Loader2 size={11} className="spin" /> : <ScanEye size={11} />}
              校准 Studio 视口
            </button>
            <button type="button" className="btn btn-ghost btn-sm" onClick={refresh} disabled={loading}>
              <RefreshCw size={11} className={loading ? "spin" : ""} /> 刷新
            </button>
          </div>
        </div>
        <div className="settings-group-card">
          <div className="setting-row">
            <div>
              <div className="setting-row-title">目标推流帧率（FPS）</div>
              <div className="setting-row-desc">高帧率拖动旋转 3D 镜头更跟手；轻薄本或省电时可选 30 FPS</div>
            </div>
            <div className="seg-pill">
              {[15, 30, 45, 60].map((v) => (
                <button key={v} type="button" className={fps === v ? "active" : ""} onClick={() => updateVp({ fps: v })}>
                  {v} FPS
                </button>
              ))}
            </div>
          </div>

          <div className="setting-row">
            <div>
              <div className="setting-row-title">推流画质（JPEG 质量）</div>
              <div className="setting-row-desc">默认 82% 兼顾建模细节与低延迟，查看微细纹理可拉到 90%</div>
            </div>
            <div className="settings-slider-wrap">
              <input
                type="range"
                min={50}
                max={95}
                step={1}
                value={quality}
                onChange={(e) => updateVp({ quality: Number(e.target.value) })}
              />
              <span className="settings-slider-val mono">{quality}%</span>
            </div>
          </div>

          <div className="setting-row">
            <div>
              <div className="setting-row-title">最大输出宽度</div>
              <div className="setting-row-desc">控制画面最大横向像素，高分辨率显示器建议 1280px 或 1600px</div>
            </div>
            <div className="seg-pill">
              {[960, 1280, 1600, 1920].map((w) => (
                <button key={w} type="button" className={maxWidth === w ? "active" : ""} onClick={() => updateVp({ maxWidth: w })}>
                  {w}px
                </button>
              ))}
            </div>
          </div>

          <div className="setting-row">
            <div>
              <div className="setting-row-title">Studio 画面自动裁切模式</div>
              <div className="setting-row-desc">智能裁切会自动剔除 Studio 顶部工具栏与两侧属性栏，只保留纯净 3D 画面</div>
            </div>
            <div className="seg-pill">
              <button type="button" className={cropMode === "auto" ? "active" : ""} onClick={() => updateVp({ cropMode: "auto" })}>
                智能去边栏
              </button>
              <button type="button" className={cropMode === "full" ? "active" : ""} onClick={() => updateVp({ cropMode: "full" })}>
                完整窗口
              </button>
            </div>
          </div>

          <div className="setting-row">
            <div>
              <div className="setting-row-title">智能闲置降频（省 CPU / GPU）</div>
              <div className="setting-row-desc">画面静止且未操作镜头时自动降帧，一旦移动镜头或 AI 修改场景瞬间恢复满帧</div>
            </div>
            <Switch checked={smartThrottle} onChange={(v) => updateVp({ smartThrottle: v })} />
          </div>
        </div>
      </div>

      <div className="settings-group">
        <div className="settings-group-header">
          <div className="settings-group-title">
            <Eye size={13} /> 空间实机抓拍与视觉辅助
          </div>
        </div>
        <div className="settings-group-card">
          <div className="setting-row">
            <div>
              <div className="setting-row-title">修改场景后自动同机位抓拍实机图</div>
              <div className="setting-row-desc">仅在 Agent 模式生效，优先按锁定对比机位抓拍并附在回复下方</div>
            </div>
            <Switch checked={autoCapture} onChange={setAutoCapture} />
          </div>

          <div className="setting-row">
            <div>
              <div className="setting-row-title">地形图 / 建模图 / 效果图点开自动拆解热区</div>
              <div className="setting-row-desc">支持 Antigravity CLI、Codex CLI、视觉 API 及本地视觉引擎，UI/贴图按需点击拆解</div>
            </div>
            <Switch checked={autoDecompose} onChange={setAutoDecompose} />
          </div>
        </div>
      </div>
    </>
  );
};

/* =========================================================================
 * TAB: 3D Engines, Plugins & Toolchain
 * ========================================================================= */
export const ToolchainTab: React.FC<{
  companionSt: StudioCompanionStatus | null;
  companionBusy: boolean;
  showCompanionCode: boolean;
  setShowCompanionCode: React.Dispatch<React.SetStateAction<boolean>>;
  onInstallCompanion: () => void;
  onUninstallCompanion: () => void;
  onCancelCompanion: () => void;
  agyBin: string;
  setAgyBin: (v: string) => void;
  codexBin: string;
  setCodexBin: (v: string) => void;
  geminiCliBin: string;
  setGeminiCliBin: (v: string) => void;
  showAdvancedCli: boolean;
  setShowAdvancedCli: React.Dispatch<React.SetStateAction<boolean>>;
  setStatusMsg: (msg: { ok: boolean; text: string } | null) => void;
}> = ({
  companionSt,
  companionBusy,
  showCompanionCode,
  setShowCompanionCode,
  onInstallCompanion,
  onUninstallCompanion,
  onCancelCompanion,
  agyBin,
  setAgyBin,
  codexBin,
  setCodexBin,
  geminiCliBin,
  setGeminiCliBin,
  showAdvancedCli,
  setShowAdvancedCli,
  setStatusMsg,
}) => {
  const [tc, setTc] = useState<Record<string, any> | null>(null);
  const [mcpSt, setMcpSt] = useState<McpGatewayStatus | null>(null);
  const [loading, setLoading] = useState(false);
  const [mcpBusy, setMcpBusy] = useState(false);

  const refresh = async () => {
    setLoading(true);
    try {
      const [t, m] = await Promise.all([
        api.getToolchainStatus().catch(() => null),
        api.getMcpGatewayStatus().catch(() => null),
      ]);
      setTc(t);
      setMcpSt(m);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    refresh();
  }, []);

  const toggleMcp = async () => {
    setMcpBusy(true);
    try {
      const next = mcpSt?.running ? await api.stopMcpGateway() : await api.startMcpGateway({ withTunnel: true });
      setMcpSt(next);
      setStatusMsg({ ok: true, text: next.running ? "MCP 远程网关已启动" : "MCP 远程网关已停止" });
    } catch (e: any) {
      setStatusMsg({ ok: false, text: `MCP 网关操作失败：${e?.message || String(e)}` });
    } finally {
      setMcpBusy(false);
    }
  };

  const updateMcpOpt = async (patch: Record<string, any>) => {
    try {
      const next = await api.updateMcpGatewaySettings(patch);
      setMcpSt(next);
      setStatusMsg({ ok: true, text: "MCP 网关配置已保存" });
    } catch (e: any) {
      setStatusMsg({ ok: false, text: `MCP 配置保存失败：${e?.message || String(e)}` });
    }
  };

  const sculta = tc?.sculta;
  const blender = tc?.blender;
  const studio = tc?.studio;
  const sam = tc?.sam;

  return (
    <>
      <div className="settings-group">
        <div className="settings-group-header">
          <div className="settings-group-title">
            <Box size={13} /> 3D 建模与引擎环境一站检测
          </div>
          <button type="button" className="btn btn-sm" onClick={refresh} disabled={loading}>
            <RefreshCw size={11} className={loading ? "spin" : ""} /> 重新检测
          </button>
        </div>

        <div className="settings-tool-grid">
          <div className="settings-tool-card">
            <div className="settings-tool-head">
              <div className="settings-tool-name">
                <span className={`ready-dot ${sculta?.installed ? "on" : ""}`} />
                Sculta 3D（原 Forma）
              </div>
              <span className="model-badge-mini">
                {sculta?.installed ? sculta?.version || sculta?.kind?.toUpperCase() || "READY" : "未安装"}
              </span>
            </div>
            <div className="settings-tool-path mono" title={sculta?.path || sculta?.hint}>
              {sculta?.installed ? sculta.path : `安装：${sculta?.hint || "npm install -g sculta-3d"}`}
            </div>
          </div>

          <div className="settings-tool-card">
            <div className="settings-tool-head">
              <div className="settings-tool-name">
                <span className={`ready-dot ${blender?.installed ? "on" : ""}`} />
                Blender 角色与烘焙引擎
              </div>
              <span className="model-badge-mini">
                {blender?.installed ? blender?.version || "READY" : "未检测到"}
              </span>
            </div>
            <div className="settings-tool-path mono" title={blender?.path || blender?.hint}>
              {blender?.installed ? blender.path : blender?.hint || "安装 Blender 4.2/5.x"}
            </div>
          </div>

          <div className="settings-tool-card">
            <div className="settings-tool-head">
              <div className="settings-tool-name">
                <span className={`ready-dot ${studio?.connected ? "on" : ""}`} />
                Roblox Studio MCP & Open Cloud
              </div>
              <span className="model-badge-mini">{studio?.connected ? "已连接" : "未打开"}</span>
            </div>
            <div className="settings-tool-path">
              {studio?.connected
                ? `已连接 · 零 Key Open Cloud 资产上传就绪`
                : "打开 Roblox Studio 并启用内置 MCP 插件即可自动连接"}
            </div>
          </div>

          <div className="settings-tool-card">
            <div className="settings-tool-head">
              <div className="settings-tool-name">
                <span className={`ready-dot ${sam?.available ? "on" : ""}`} />
                MobileSAM 本地轮廓分割
              </div>
              <span className="model-badge-mini">{sam?.available ? "ONNX READY" : "兜底模式"}</span>
            </div>
            <div className="settings-tool-path mono">
              {sam?.available ? `推理后端：${sam?.provider || "CPU / ONNX"}` : "未检测到 MobileSAM 模型，使用轻量边缘轮廓"}
            </div>
          </div>
        </div>
      </div>

      <div className="settings-group">
        <div className="settings-group-header">
          <div className="settings-group-title">
            <Layers size={13} /> Roblox Studio 轻量开源辅助插件
          </div>
        </div>
        <div className="settings-group-card">
          <div className="setting-row" style={{ flexDirection: "column", alignItems: "stretch", gap: 8 }}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
              <div style={{ minWidth: 0 }}>
                <div className="setting-row-title" style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                  <span>GameCraftCompanion.lua</span>
                  <span className={`model-badge-mini ${companionSt?.installed ? "on" : ""}`}>
                    {companionSt?.installed
                      ? `已安装 v${companionSt.installedVersion || companionSt.latestVersion}`
                      : "未安装（可选）"}
                  </span>
                  {companionSt?.activity?.humanBusy && (
                    <span className="update-badge-inline">检测到你正在手操 Studio</span>
                  )}
                </div>
                <div className="setting-row-desc">
                  单文件开源 Luau 插件：补齐「用户手操礼让心跳」「视口手机刘海安全区参考线」与「多屏/联机速览」
                </div>
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
                {companionBusy ? (
                  <button type="button" className="btn btn-danger-ghost btn-sm" onClick={onCancelCompanion}>
                    <Square size={10} fill="currentColor" /> 停止
                  </button>
                ) : (
                  <>
                    <button type="button" className="btn btn-primary btn-sm" onClick={onInstallCompanion}>
                      <Plug size={12} />
                      {companionSt?.installed ? "重新安装/更新" : "一键安装插件"}
                    </button>
                    {companionSt?.installed && (
                      <button type="button" className="btn btn-danger-ghost btn-sm" onClick={onUninstallCompanion}>
                        卸载
                      </button>
                    )}
                  </>
                )}
              </div>
            </div>
            {companionSt?.pluginPath && (
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <span className="mono" style={{ fontSize: 10.5, color: "var(--ink-3)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  路径：{companionSt.pluginPath}
                </span>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  style={{ padding: "2px 6px", fontSize: 11, flexShrink: 0 }}
                  onClick={() => setShowCompanionCode((v) => !v)}
                >
                  {showCompanionCode ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
                  查看开源源码
                </button>
              </div>
            )}
            {showCompanionCode && companionSt?.sourcePreview && (
              <pre className="wf-memory-pre" style={{ maxHeight: 150, fontSize: 10.5 }}>
                {companionSt.sourcePreview}
              </pre>
            )}
          </div>
        </div>
      </div>

      <div className="settings-group">
        <div className="settings-group-header">
          <div className="settings-group-title">
            <Wrench size={13} /> MCP 网关与外部客户端桥接
          </div>
        </div>
        <div className="settings-group-card">
          <div className="setting-row">
            <div style={{ minWidth: 0 }}>
              <div className="setting-row-title" style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <span>本地 MCP 网关服务</span>
                <span className={`model-badge-mini ${mcpSt?.running ? "on" : ""}`}>
                  {mcpSt?.running ? `运行中 :${mcpSt.port}` : "已停止"}
                </span>
              </div>
              <div className="setting-row-desc mono" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {mcpSt?.publicEndpointUrl || mcpSt?.localEndpointUrl || "允许外部 Gemini / Claude / Cursor 客户端直连本机 GameCraft 工具"}
              </div>
            </div>
            <button type="button" className={`btn btn-sm ${mcpSt?.running ? "btn-danger-ghost" : "btn-primary"}`} onClick={toggleMcp} disabled={mcpBusy}>
              {mcpBusy ? <Loader2 size={12} className="spin" /> : null}
              {mcpSt?.running ? "停止网关" : "启动网关"}
            </button>
          </div>

          <div className="setting-row">
            <div>
              <div className="setting-row-title">写入操作权限策略</div>
              <div className="setting-row-desc">控制外部 MCP 客户端修改项目文件或场景时是否弹出审批确认</div>
            </div>
            <div className="seg-pill">
              <button
                type="button"
                className={(mcpSt?.permissionMode || "confirm_write") === "confirm_write" ? "active" : ""}
                onClick={() => updateMcpOpt({ permissionMode: "confirm_write" })}
              >
                写入需确认
              </button>
              <button
                type="button"
                className={mcpSt?.permissionMode === "auto" ? "active" : ""}
                onClick={() => updateMcpOpt({ permissionMode: "auto" })}
              >
                全自动放行
              </button>
            </div>
          </div>

          <div className="setting-row">
            <div>
              <div className="setting-row-title">自动监听下载目录中的 3D 模型与贴图</div>
              <div className="setting-row-desc">从浏览器下载 GLB / FBX / PNG 素材后自动提示导入当前项目</div>
            </div>
            <Switch
              checked={mcpSt?.autoWatchDownloads !== false}
              onChange={(v) => updateMcpOpt({ autoWatchDownloads: v })}
            />
          </div>
        </div>
      </div>

      <div className="settings-group">
        <div className="settings-group-header">
          <div className="settings-group-title">
            <Cpu size={13} /> 高级 · CLI 可执行路径覆盖
          </div>
        </div>
        <div className={`acc-card ${showAdvancedCli ? "open" : ""}`}>
          <div className="acc-head" onClick={() => setShowAdvancedCli((v) => !v)}>
            {showAdvancedCli ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
            <span style={{ fontWeight: 550, fontSize: 12, color: "var(--ink-2)", flex: 1 }}>
              手动指定 Antigravity / Codex / Gemini CLI 路径（默认留空自动探测）
            </span>
            <span className="model-badge-mini">
              {[tc?.clis?.antigravity?.installed, tc?.clis?.codex?.installed, tc?.clis?.gemini?.installed].filter(Boolean).length}/3 已探测
            </span>
          </div>
          {showAdvancedCli && (
            <div className="acc-body">
              <div className="field">
                <label>Antigravity CLI (agy.EXE) {tc?.clis?.antigravity?.path ? `· 已探测：${tc.clis.antigravity.path}` : ""}</label>
                <input className="input mono" placeholder="留空自动探测" value={agyBin} onChange={(e) => setAgyBin(e.target.value)} />
              </div>
              <div className="field">
                <label>Codex CLI (codex.exe) {tc?.clis?.codex?.path ? `· 已探测：${tc.clis.codex.path}` : ""}</label>
                <input className="input mono" placeholder="留空自动探测" value={codexBin} onChange={(e) => setCodexBin(e.target.value)} />
              </div>
              <div className="field">
                <label>Gemini CLI (gemini) {tc?.clis?.gemini?.path ? `· 已探测：${tc.clis.gemini.path}` : ""}</label>
                <input className="input mono" placeholder="留空自动探测" value={geminiCliBin} onChange={(e) => setGeminiCliBin(e.target.value)} />
              </div>
            </div>
          )}
        </div>
      </div>
    </>
  );
};
