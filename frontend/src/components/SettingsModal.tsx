import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowDownToLine,
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  Cpu,
  ExternalLink,
  FolderGit2,
  FolderPlus,
  Globe,
  Keyboard,
  Loader2,
  Mic,
  Palette,
  Plug,
  Plus,
  RefreshCw,
  RotateCw,
  Save,
  Search,
  SlidersHorizontal,
  Square,
  Trash2,
  Video,
  Wrench,
  X,
} from "lucide-react";
import { api, CancelableOp, isAbortError } from "../api";
import { useDialogFocusTrap } from "../hooks/useDialogFocusTrap";
import { PopoverMenu } from "./PopoverMenu";
import { ToolchainTab, ViewportVisionTab, VoicePoolTab } from "./SettingsNewTabs";
import type {
  AppConfig,
  CcSwitchStatus,
  CustomProvider,
  CustomRule,
  EffortLevel,
  EngineConfig,
  KnowledgeBundle,
  ModelCatalogGroup,
  NetworkConfig,
  NetworkProxyStatus,
  StudioCompanionStatus,
  UpdaterConfig,
  UpdaterState,
} from "../types";
import { getAllEffortOptions, resolveModelEffortSpec } from "./VendorIcon";

type SettingsTab =
  | "models"
  | "voice"
  | "knowledge"
  | "viewport"
  | "toolchain"
  | "workflow"
  | "workspaces"
  | "system"
  | "shortcuts";

type LegacyInitialTab = SettingsTab | "general";

const SEARCH_INDEX: Array<{ tab: SettingsTab; title: string; desc: string; keywords: string }> = [
  { tab: "models", title: "三角色独立配模型", desc: "总控 / 后台并行 Worker / 独立视觉验收官混搭模型", keywords: "模型 路由 worker critic 验收 总控 role" },
  { tab: "models", title: "CC Switch 自动同步 & 自定义 API 通道", desc: "DeepSeek / OpenRouter / Claude / Ollama / 自定义端点测速", keywords: "cc switch api key deepseek claude openai custom 通道 测速" },
  { tab: "voice", title: "多账号 Gemini API Key 轮换池", desc: "多 Key 自动切换、429 冷却 75s、防撞限降级链", keywords: "key api 轮换 多账号 免费 限流 429 gemini live" },
  { tab: "voice", title: "实时语音引擎与 Live 模型", desc: "本地零费混合 / Gemini 4 Live / Live 1 / Duplex 1 / TTS 音色", keywords: "语音 voice live duplex tts 播报 音色" },
  { tab: "voice", title: "意图门禁、3D 视觉喂图与声纹锁", desc: "Decision-2 门禁、640px 关键帧、声纹阈值、ONNX 模型下载", keywords: "声纹 voiceprint onnx 门禁 视觉 喂图" },
  { tab: "knowledge", title: "AI 经验库与永久规矩", desc: "12 域建模/地图/玩法经验、个人记忆与自定义规矩", keywords: "经验 规矩 skills 记忆 modeling map rules" },
  { tab: "viewport", title: "实时 3D 视口推流参数（WGC）", desc: "15-60 FPS 帧率、JPEG 画质、最大宽度、自动去边栏裁切、闲置降频", keywords: "视口 3d fps 帧率 画质 裁切 wgc viewport 校准" },
  { tab: "viewport", title: "MobileSAM 轮廓与自动抓拍", desc: "本地 ONNX 荧光圈选、改场景自动同机位抓拍、点开自动拆解热区", keywords: "sam mobilesam 抓拍 热区 轮廓 视觉" },
  { tab: "toolchain", title: "Sculta 3D / Blender / Studio Open Cloud 检测", desc: "一键检测 3D 引擎版本、路径与 Roblox Studio MCP 连接状态", keywords: "sculta forma blender studio open cloud 工具链 检测" },
  { tab: "toolchain", title: "GameCraftCompanion 辅助插件与 MCP 网关", desc: "开源 Luau 辅助插件安装、MCP 远程网关启停与写入确认策略", keywords: "插件 companion lua mcp 网关 隧道 cli 路径" },
  { tab: "workflow", title: "推理强度、运作模式与硬验收门禁", desc: "Low-XHigh 思考强度、自动/快速/持续模式、代码门禁、冷眼视觉评审", keywords: "推理 effort 模式 门禁 返工 评审 critic 存档 压缩 记忆" },
  { tab: "workspaces", title: "工作区项目目录管理", desc: "导入本地游戏目录、快速切换当前激活项目", keywords: "项目 工作区 workspace 目录 切换" },
  { tab: "system", title: "护眼外观主题与布局密度", desc: "跟随系统 / 柔和浅色 / 静谧深色主题与舒适/紧凑界面密度", keywords: "主题 外观 护眼 深色 浅色 theme 密度" },
  { tab: "system", title: "网络代理（免开系统代理）", desc: "Clash / Mihomo / v2rayN 自动探测、节点状态与手动代理", keywords: "代理 proxy clash mihomo v2rayn 网络" },
  { tab: "system", title: "软件自动更新（GitCode）", desc: "检查新版本、一键下载安装更新与仓库配置", keywords: "更新 update gitcode 版本" },
  { tab: "shortcuts", title: "桌面与 3D 视口快捷键", desc: "命令面板、侧栏、空间画布、3D 镜头旋转/平移/聚焦快捷键", keywords: "快捷键 shortcut 键盘" },
];

interface Props {
  config: AppConfig;
  modelCatalog?: ModelCatalogGroup[];
  initialTab?: LegacyInitialTab;
  updaterState?: UpdaterState | null;
  onUpdaterStateChange?: (st: UpdaterState) => void;
  onSaveEngine: (patch: Partial<EngineConfig>) => Promise<void>;
  onSaveUpdater?: (patch: Partial<UpdaterConfig>) => Promise<void>;
  onSaveNetwork?: (patch: Partial<NetworkConfig>) => Promise<void>;
  onSaveTheme?: (theme: "system" | "light" | "dark") => Promise<void>;
  onAddProject: (root: string, name: string, kind?: string) => Promise<void>;
  onSwitchProject: (projectId: string) => Promise<void>;
  onClose: () => void;
}

const PROVIDER_PRESETS: Array<Omit<CustomProvider, "id" | "enabled">> = [
  { name: "DeepSeek", protocol: "openai", baseUrl: "https://api.deepseek.com/v1", apiKey: "", models: ["deepseek-chat", "deepseek-reasoner"] },
  { name: "OpenRouter", protocol: "openai", baseUrl: "https://openrouter.ai/api/v1", apiKey: "", models: ["anthropic/claude-sonnet-4", "google/gemini-3.8-flash", "openai/gpt-4.1"] },
  { name: "Anthropic Claude", protocol: "anthropic", baseUrl: "https://api.anthropic.com", apiKey: "", models: ["claude-sonnet-4-5", "claude-opus-4-1"] },
  { name: "通义千问 Qwen", protocol: "openai", baseUrl: "https://dashscope.aliyuncs.com/compatible-mode/v1", apiKey: "", models: ["qwen-max", "qwen-vl-max", "qwen3-coder-plus"] },
  { name: "SiliconFlow", protocol: "openai", baseUrl: "https://api.siliconflow.cn/v1", apiKey: "", models: ["deepseek-ai/DeepSeek-V3", "deepseek-ai/DeepSeek-R1"] },
  { name: "Ollama 本地", protocol: "openai", baseUrl: "http://127.0.0.1:11434/v1", apiKey: "ollama", models: ["qwen2.5-coder:14b", "llama3.2-vision"] },
  { name: "CC-Switch 桥接", protocol: "openai", baseUrl: "http://127.0.0.1:4000/v1", apiKey: "local-bridge", models: ["claude-sonnet-4-5", "gpt-5", "gemini-3.8-flash"] },
  { name: "自定义端点", protocol: "openai", baseUrl: "", apiKey: "", models: [] },
];

const PROTOCOL_OPTIONS: Array<{ value: CustomProvider["protocol"]; label: string }> = [
  { value: "openai", label: "OpenAI 兼容" },
  { value: "openai_responses", label: "OpenAI Responses" },
  { value: "anthropic", label: "Anthropic 原生" },
  { value: "gemini", label: "Gemini 原生" },
];

const ALL_EFFORT_OPTIONS = getAllEffortOptions();

const SHORTCUTS = [
  { label: "打开全局命令与模型面板", kbd: "Ctrl + K" },
  { label: "收起 / 展开左侧历史会话栏", kbd: "Ctrl + B" },
  { label: "最大化 / 还原右侧空间画布", kbd: "Ctrl + \\" },
  { label: "新建对话线程", kbd: "Ctrl + N" },
  { label: "发送消息 / 换行", kbd: "Enter / Shift+Enter" },
  { label: "剪贴板直接粘贴参考图", kbd: "Ctrl + V" },
  { label: "引用项目代码 / 运行斜杠命令", kbd: "@ / /" },
  { label: "实时 3D 视口：左键 3D 拾取对象", kbd: "左键点击" },
  { label: "实时 3D 视口：右键环绕旋转镜头", kbd: "右键拖拽" },
  { label: "实时 3D 视口：中键平移 / 滚轮缩放", kbd: "中键 / 滚轮" },
  { label: "实机画布抓手平移 / 缩放", kbd: "Space+拖拽 / 滚轮" },
  { label: "关闭当前弹窗或浮层", kbd: "Esc" },
];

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

export const SettingsModal: React.FC<Props> = ({
  config,
  modelCatalog = [],
  initialTab = "models",
  updaterState,
  onUpdaterStateChange,
  onSaveEngine,
  onSaveUpdater,
  onSaveNetwork,
  onSaveTheme,
  onAddProject,
  onSwitchProject,
  onClose,
}) => {
  const [tab, setTab] = useState<SettingsTab>(() => (initialTab === "general" ? "workflow" : initialTab));
  const [closing, setClosing] = useState(false);
  const closeTimerRef = useRef<number | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [expandedId, setExpandedId] = useState<string>("");
  const [showPresetMenu, setShowPresetMenu] = useState(false);

  const searchHits = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return [];
    return SEARCH_INDEX.filter(
      (item) =>
        item.title.toLowerCase().includes(q) ||
        item.desc.toLowerCase().includes(q) ||
        item.keywords.toLowerCase().includes(q)
    );
  }, [searchQuery]);

  const [customProviders, setCustomProviders] = useState<CustomProvider[]>(
    () => (config.engine.customProviders || []).map((p) => ({ ...p, models: [...(p.models || [])] }))
  );
  const [modelsDrafts, setModelsDrafts] = useState<Record<string, string>>(() => {
    const out: Record<string, string> = {};
    for (const p of config.engine.customProviders || []) {
      out[p.id] = (p.models || []).join(", ");
    }
    return out;
  });
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const [probingId, setProbingId] = useState("");
  const [probeFeedback, setProbeFeedback] = useState<Record<string, { ok: boolean; text: string }>>({});

  const [geminiKeysText, setGeminiKeysText] = useState("");
  const [geminiModel, setGeminiModel] = useState(config.engine.geminiModel || "gemini-3.8-flash");
  const [openaiBaseUrl, setOpenaiBaseUrl] = useState(config.engine.openaiBaseUrl || "https://api.openai.com/v1");
  const [openaiApiKey, setOpenaiApiKey] = useState("");
  const [openaiModel, setOpenaiModel] = useState(config.engine.openaiModel || "gpt-4.1");

  const [effort, setEffort] = useState<EffortLevel>((config.engine.effort as EffortLevel) || "high");
  const [nativeToolsEnabled, setNativeToolsEnabled] = useState(config.engine.nativeToolsEnabled === true);
  const activeEffortSpec = useMemo(
    () => resolveModelEffortSpec(modelCatalog, config.engine.provider || "", config.engine.model || ""),
    [modelCatalog, config.engine.provider, config.engine.model]
  );
  const effortMenuOptions =
    activeEffortSpec.supportsEffort && activeEffortSpec.options.length > 0
      ? activeEffortSpec.options
      : ALL_EFFORT_OPTIONS;
  const displayedEffort: EffortLevel = effortMenuOptions.some((o) => o.value === effort)
    ? effort
    : activeEffortSpec.fixedEffort || activeEffortSpec.defaultEffort || effortMenuOptions[0]?.value || "high";
  const [autoCapture, setAutoCapture] = useState(Boolean(config.engine.autoCaptureAfterEdit));
  const [autoSaveStudio, setAutoSaveStudio] = useState(config.engine.autoSaveStudioAfterEdit !== false);
  const [autoDecompose, setAutoDecompose] = useState(Boolean(config.engine.autoDecomposeSnapshot));
  const [autoSyncCcSwitch, setAutoSyncCcSwitch] = useState(config.engine.autoSyncCcSwitch !== false);
  const [autoInjectExperience, setAutoInjectExperience] = useState(config.engine.autoInjectExperience !== false);
  const wfInit = config.engine.workflow || {};
  const [wfDefaultSpeed, setWfDefaultSpeed] = useState<"auto" | "fast" | "continuous">(
    wfInit.defaultSpeed === "fast" || wfInit.defaultSpeed === "continuous" ? wfInit.defaultSpeed : "auto"
  );
  const [wfHardGate, setWfHardGate] = useState(wfInit.hardFinishGate !== false);
  const [wfMaxRetries, setWfMaxRetries] = useState(wfInit.maxGateRetries ?? 2);
  const [wfAutoCheckpoint, setWfAutoCheckpoint] = useState(wfInit.autoCheckpoint !== false);
  const [wfVisualCritic, setWfVisualCritic] = useState<"off" | "auto" | "always">(wfInit.visualCritic || "auto");
  const [wfCompactThreshold, setWfCompactThreshold] = useState(wfInit.autoCompactMessages ?? 16);
  const rmInit = config.engine.roleModels || {};
  const [workerRoleVal, setWorkerRoleVal] = useState<string>(
    rmInit.worker?.provider ? `${rmInit.worker.provider}::${rmInit.worker.model || ""}` : ""
  );
  const [criticRoleVal, setCriticRoleVal] = useState<string>(() => {
    const cp = rmInit.critic?.provider || wfInit.criticProvider || "";
    const cm = rmInit.critic?.model || wfInit.criticModel || "";
    return cp ? `${cp}::${cm}` : "";
  });
  const [catalogGroups, setCatalogGroups] = useState<ModelCatalogGroup[]>([]);
  const [companionSt, setCompanionSt] = useState<StudioCompanionStatus | null>(null);
  const [companionBusy, setCompanionBusy] = useState(false);
  const [showCompanionCode, setShowCompanionCode] = useState(false);
  const companionOpRef = useRef<CancelableOp | null>(null);
  const [ccStatus, setCcStatus] = useState<CcSwitchStatus | null>(null);
  const [knowledge, setKnowledge] = useState<KnowledgeBundle | null>(null);
  const [knowledgeSubTab, setKnowledgeSubTab] = useState<
    | "rules"
    | "modeling"
    | "scene_prop"
    | "map"
    | "gameplay"
    | "ui_ux"
    | "anim_vfx"
    | "debug_opt"
    | "design_orch"
    | "audio_cam"
    | "verification"
    | "user"
  >("rules");
  const [customRules, setCustomRules] = useState<CustomRule[]>([]);
  const [newRuleTitle, setNewRuleTitle] = useState("");
  const [newRuleScope, setNewRuleScope] = useState<CustomRule["scope"]>("always");
  const [newRuleContent, setNewRuleContent] = useState("");
  const [savingRule, setSavingRule] = useState(false);
  const [modelingExpDraft, setModelingExpDraft] = useState("");
  const [scenePropExpDraft, setScenePropExpDraft] = useState("");
  const [mapExpDraft, setMapExpDraft] = useState("");
  const [gameplayExpDraft, setGameplayExpDraft] = useState("");
  const [uiUxExpDraft, setUiUxExpDraft] = useState("");
  const [animVfxExpDraft, setAnimVfxExpDraft] = useState("");
  const [debugOptExpDraft, setDebugOptExpDraft] = useState("");
  const [designOrchExpDraft, setDesignOrchExpDraft] = useState("");
  const [audioCamExpDraft, setAudioCamExpDraft] = useState("");
  const [verificationRulesDraft, setVerificationRulesDraft] = useState("");
  const [userMemDraft, setUserMemDraft] = useState("");
  const [savingKnowledge, setSavingKnowledge] = useState(false);
  const [loadingCc, setLoadingCc] = useState(false);
  const [importingCc, setImportingCc] = useState(false);
  const [agyBin, setAgyBin] = useState(config.engine.agyBin || "");
  const [codexBin, setCodexBin] = useState(config.engine.codexBin || "");
  const [geminiCliBin, setGeminiCliBin] = useState(config.engine.geminiCliBin || "");
  const [showAdvancedCli, setShowAdvancedCli] = useState(false);

  const updInit = config.updater || {};
  const [updAutoCheck, setUpdAutoCheck] = useState(updInit.autoCheck !== false);
  const [updRepoUrl, setUpdRepoUrl] = useState(updInit.repoUrl || "");
  const [updBranch, setUpdBranch] = useState(updInit.branch || "main");
  const [updToken, setUpdToken] = useState(updInit.token || "");
  const [showUpdaterConfig, setShowUpdaterConfig] = useState(false);
  const [localUpdState, setLocalUpdState] = useState<UpdaterState | null>(updaterState || null);
  const [checkingUpdate, setCheckingUpdate] = useState(false);
  const [applyingUpdate, setApplyingUpdate] = useState(false);
  const checkUpdOpRef = useRef<CancelableOp | null>(null);
  const probeOpRef = useRef<CancelableOp | null>(null);

  useEffect(
    () => () => {
      checkUpdOpRef.current?.cancel();
      probeOpRef.current?.cancel();
      companionOpRef.current?.cancel();
    },
    []
  );

  useEffect(() => {
    api.getModelsCatalog().then((r) => setCatalogGroups(r.groups || [])).catch(() => {});
  }, []);

  const netInit = config.network || {};
  const [proxyMode, setProxyMode] = useState<"system" | "manual" | "direct">(
    netInit.proxyMode === "manual" || netInit.proxyMode === "direct" ? netInit.proxyMode : "system"
  );
  const [proxyUrl, setProxyUrl] = useState(netInit.proxyUrl || "");
  const [clashControllerUrl, setClashControllerUrl] = useState(netInit.clashControllerUrl || "");
  const [clashSecret, setClashSecret] = useState(netInit.clashSecret || "");
  const [showClashAdv, setShowClashAdv] = useState(false);
  const [proxyStatus, setProxyStatus] = useState<NetworkProxyStatus | null>(null);
  const [loadingProxy, setLoadingProxy] = useState(false);

  const refreshProxyStatus = async () => {
    setLoadingProxy(true);
    try {
      const st = await api.getNetworkProxy();
      setProxyStatus(st);
    } catch {
      setProxyStatus(null);
    } finally {
      setLoadingProxy(false);
    }
  };

  useEffect(() => {
    if (updaterState) setLocalUpdState(updaterState);
  }, [updaterState]);

  useEffect(() => {
    if (tab === "system") {
      api.getUpdaterStatus().then((st) => {
        setLocalUpdState(st);
        onUpdaterStateChange?.(st);
      }).catch(() => {});
      refreshProxyStatus();
    }
    if (tab === "toolchain") {
      api.getStudioCompanionStatus().then(setCompanionSt).catch(() => {});
    }
  }, [tab]);

  const handleInstallCompanion = async () => {
    companionOpRef.current?.cancel();
    const op = new CancelableOp("安装 Studio 辅助插件");
    companionOpRef.current = op;
    setCompanionBusy(true);
    try {
      const st = await api.installStudioCompanion(op.control);
      if (!op.cancelled) {
        setCompanionSt(st);
        setStatusMsg({ ok: true, text: st.message || "已安装 Roblox Studio 辅助插件" });
      }
    } catch (e: any) {
      if (!op.cancelled && !isAbortError(e)) {
        setStatusMsg({ ok: false, text: `安装插件失败：${e?.message || String(e)}` });
      }
    } finally {
      if (companionOpRef.current === op) companionOpRef.current = null;
      if (!op.cancelled) setCompanionBusy(false);
    }
  };

  const handleUninstallCompanion = async () => {
    companionOpRef.current?.cancel();
    const op = new CancelableOp("卸载 Studio 辅助插件");
    companionOpRef.current = op;
    setCompanionBusy(true);
    try {
      const st = await api.uninstallStudioCompanion(op.control);
      if (!op.cancelled) {
        setCompanionSt(st);
        setStatusMsg({ ok: true, text: st.message || "已卸载辅助插件" });
      }
    } catch (e: any) {
      if (!op.cancelled && !isAbortError(e)) {
        setStatusMsg({ ok: false, text: `卸载插件失败：${e?.message || String(e)}` });
      }
    } finally {
      if (companionOpRef.current === op) companionOpRef.current = null;
      if (!op.cancelled) setCompanionBusy(false);
    }
  };

  useEffect(() => {
    if (!localUpdState || (localUpdState.status !== "downloading" && localUpdState.status !== "applying")) return;
    const id = window.setInterval(() => {
      api.getUpdaterStatus().then((st) => {
        setLocalUpdState(st);
        onUpdaterStateChange?.(st);
        if (st.status !== "downloading" && st.status !== "applying") {
          setApplyingUpdate(false);
        }
      }).catch(() => {});
    }, 650);
    return () => window.clearInterval(id);
  }, [localUpdState?.status]);

  const handleStopCheckUpdate = () => {
    checkUpdOpRef.current?.cancel();
    checkUpdOpRef.current = null;
    setCheckingUpdate(false);
    setStatusMsg({ ok: true, text: "已手动停止检查更新" });
  };

  const handleCheckUpdateNow = async () => {
    checkUpdOpRef.current?.cancel();
    const op = new CancelableOp("检查更新");
    checkUpdOpRef.current = op;
    setCheckingUpdate(true);
    setStatusMsg(null);
    try {
      if (onSaveUpdater) {
        await onSaveUpdater({
          autoCheck: updAutoCheck,
          repoUrl: updRepoUrl.trim(),
          branch: updBranch.trim() || "main",
          token: updToken.trim(),
        });
      }
      if (op.cancelled) return;
      const st = await api.checkUpdates(
        {
          repo_url: updRepoUrl.trim() || undefined,
          token: updToken.trim() || undefined,
          branch: updBranch.trim() || "main",
        },
        op.control
      );
      if (op.cancelled) return;
      setLocalUpdState(st);
      onUpdaterStateChange?.(st);
    } catch (e: any) {
      if (op.cancelled || isAbortError(e)) return;
      setStatusMsg({ ok: false, text: `检查更新失败：${e?.message || String(e)}` });
    } finally {
      if (checkUpdOpRef.current === op) checkUpdOpRef.current = null;
      if (!op.cancelled) setCheckingUpdate(false);
    }
  };

  const handleCancelApplyUpdate = async () => {
    try {
      const st = await api.cancelUpdate();
      setApplyingUpdate(false);
      setLocalUpdState(st);
      onUpdaterStateChange?.(st);
      setStatusMsg({ ok: true, text: "已手动取消更新下载" });
    } catch (e: any) {
      setStatusMsg({ ok: false, text: `取消更新失败：${e?.message || String(e)}` });
    }
  };

  const handleApplyUpdateNow = async () => {
    setApplyingUpdate(true);
    try {
      const st = await api.applyUpdate();
      setLocalUpdState(st);
      onUpdaterStateChange?.(st);
      if (st.status !== "downloading" && st.status !== "applying") {
        setApplyingUpdate(false);
      }
    } catch (e: any) {
      setApplyingUpdate(false);
      setStatusMsg({ ok: false, text: `下载更新失败：${e?.message || String(e)}` });
    }
  };

  const handleRestartForUpdate = async () => {
    try {
      const res = await api.restartForUpdate();
      if (!res.ok) {
        setStatusMsg({ ok: false, text: res.error || "重启更新失败" });
      } else {
        setStatusMsg({ ok: true, text: res.message || "正在重启并应用更新…" });
      }
    } catch (e: any) {
      setStatusMsg({ ok: false, text: `重启更新失败：${e?.message || String(e)}` });
    }
  };

  const [newProjRoot, setNewProjRoot] = useState("");
  const [newProjName, setNewProjName] = useState("");
  const [newProjKind, setNewProjKind] = useState<"roblox" | "web" | "mini_wx" | "mini_tt">("roblox");
  const [saving, setSaving] = useState(false);
  const [statusMsg, setStatusMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const refreshCcSwitch = async () => {
    setLoadingCc(true);
    try {
      const st = await api.getCcSwitchStatus();
      setCcStatus(st);
    } catch {
      setCcStatus(null);
    } finally {
      setLoadingCc(false);
    }
  };

  useEffect(() => {
    refreshCcSwitch();
    api.getKnowledge().then((kb) => {
      setKnowledge(kb);
      setModelingExpDraft(kb.modelingExperience || "");
      setScenePropExpDraft(kb.scenePropExperience || "");
      setMapExpDraft(kb.mapExperience || "");
      setGameplayExpDraft(kb.gameplayExperience || "");
      setUiUxExpDraft(kb.uiUxExperience || "");
      setAnimVfxExpDraft(kb.animationVfxExperience || "");
      setDebugOptExpDraft(kb.debugOptExperience || "");
      setDesignOrchExpDraft(kb.designOrchestrationExperience || "");
      setAudioCamExpDraft(kb.audioCameraFeelExperience || "");
      setVerificationRulesDraft(kb.verificationRules || "");
      setUserMemDraft(kb.userMemory || "");
    }).catch(() => {});
    api.listRules().then((r) => setCustomRules(r.rules || [])).catch(() => {});
  }, []);

  const requestClose = () => {
    if (closeTimerRef.current !== null) return;
    setClosing(true);
    closeTimerRef.current = window.setTimeout(() => {
      closeTimerRef.current = null;
      onCloseRef.current();
    }, 120);
  };

  useEffect(
    () => () => {
      if (closeTimerRef.current !== null) {
        window.clearTimeout(closeTimerRef.current);
        closeTimerRef.current = null;
      }
    },
    []
  );

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (showPresetMenu) {
          setShowPresetMenu(false);
          return;
        }
        requestClose();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [showPresetMenu]);

  const toggleExpand = (id: string) => setExpandedId((cur) => (cur === id ? "" : id));

  const addPreset = (preset: Omit<CustomProvider, "id" | "enabled">) => {
    const id = `cp_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 5)}`;
    setCustomProviders((prev) => [{ id, enabled: true, ...preset, models: [...preset.models] }, ...prev]);
    setModelsDrafts((prev) => ({ ...prev, [id]: preset.models.join(", ") }));
    setExpandedId(id);
    setShowPresetMenu(false);
  };

  const updateCP = (id: string, patch: Partial<CustomProvider>) => {
    setCustomProviders((prev) => prev.map((p) => (p.id === id ? { ...p, ...patch } : p)));
  };

  const removeCP = (id: string) => {
    setCustomProviders((prev) => prev.filter((p) => p.id !== id));
    if (expandedId === id) setExpandedId("");
  };

  const handleStopProbe = (id: string) => {
    probeOpRef.current?.cancel();
    probeOpRef.current = null;
    setProbingId((cur) => (cur === id ? "" : cur));
    setProbeFeedback((prev) => ({ ...prev, [id]: { ok: false, text: "已手动停止测速" } }));
  };

  const handleProbe = async (id: string, protocol: string, baseUrl: string, apiKey: string, onModels?: (ms: string[]) => void) => {
    probeOpRef.current?.cancel();
    const op = new CancelableOp("探测模型通道");
    probeOpRef.current = op;
    setProbingId(id);
    try {
      const res = await api.probeProvider({ protocol, base_url: baseUrl, api_key: apiKey }, op.control);
      if (op.cancelled) return;
      if (res.ok) {
        const fetched = (res.models || []).map((m) => m.id).filter(Boolean).slice(0, 16);
        if (fetched.length > 0 && onModels) onModels(fetched);
        setProbeFeedback((prev) => ({ ...prev, [id]: { ok: true, text: `连通 ${res.latencyMs}ms · 发现 ${res.models.length} 个模型` } }));
      } else {
        setProbeFeedback((prev) => ({ ...prev, [id]: { ok: false, text: res.error || "连接失败" } }));
      }
    } catch (e: any) {
      if (op.cancelled || isAbortError(e)) return;
      setProbeFeedback((prev) => ({ ...prev, [id]: { ok: false, text: e?.message || String(e) } }));
    } finally {
      if (probeOpRef.current === op) probeOpRef.current = null;
      if (!op.cancelled) setProbingId((cur) => (cur === id ? "" : cur));
    }
  };

  const handleProbeCc = async (ccId: string) => {
    probeOpRef.current?.cancel();
    const op = new CancelableOp("探测 CC Switch 通道");
    probeOpRef.current = op;
    setProbingId(ccId);
    try {
      const res = await api.probeCcSwitch(ccId, op.control);
      if (op.cancelled) return;
      if (res.ok) {
        setProbeFeedback((prev) => ({ ...prev, [ccId]: { ok: true, text: `连通 ${res.latencyMs}ms · ${res.models.length} 模型` } }));
      } else {
        setProbeFeedback((prev) => ({ ...prev, [ccId]: { ok: false, text: res.error || "连接失败" } }));
      }
    } catch (e: any) {
      if (op.cancelled || isAbortError(e)) return;
      setProbeFeedback((prev) => ({ ...prev, [ccId]: { ok: false, text: e?.message || String(e) } }));
    } finally {
      if (probeOpRef.current === op) probeOpRef.current = null;
      if (!op.cancelled) setProbingId((cur) => (cur === ccId ? "" : cur));
    }
  };

  const handleImportCcSwitch = async () => {
    setImportingCc(true);
    setStatusMsg(null);
    try {
      const res = await api.importCcSwitch();
      if (res.config?.engine?.customProviders) {
        setCustomProviders(res.config.engine.customProviders.map((p) => ({ ...p, models: [...(p.models || [])] })));
      }
      await onSaveEngine({ autoSyncCcSwitch });
      setStatusMsg({ ok: true, text: `已复制 ${res.imported} 个 CC Switch 通道到自定义列表` });
    } catch (e: any) {
      setStatusMsg({ ok: false, text: `导入失败：${e?.message || String(e)}` });
    } finally {
      setImportingCc(false);
    }
  };

  const handleSaveKnowledge = async () => {
    setSavingKnowledge(true);
    setStatusMsg(null);
    try {
      const updated = await api.saveKnowledge({
        modelingExperience: modelingExpDraft,
        scenePropExperience: scenePropExpDraft,
        mapExperience: mapExpDraft,
        gameplayExperience: gameplayExpDraft,
        uiUxExperience: uiUxExpDraft,
        animationVfxExperience: animVfxExpDraft,
        debugOptExperience: debugOptExpDraft,
        designOrchestrationExperience: designOrchExpDraft,
        audioCameraFeelExperience: audioCamExpDraft,
        verificationRules: verificationRulesDraft,
        userMemory: userMemDraft,
      });
      setKnowledge(updated);
      await onSaveEngine({ autoInjectExperience });
      setStatusMsg({ ok: true, text: "已保存永久经验库，所有模型与 CC Switch 通道下次对话即时生效" });
    } catch (e: any) {
      setStatusMsg({ ok: false, text: `经验库保存失败：${e?.message || String(e)}` });
    } finally {
      setSavingKnowledge(false);
    }
  };

  const handleSave = async () => {
    setSaving(true);
    setStatusMsg(null);
    try {
      const patch: Partial<EngineConfig> = {
        effort,
        nativeToolsEnabled,
        geminiModel,
        openaiBaseUrl,
        openaiModel,
        agyBin,
        codexBin,
        geminiCliBin,
        autoCaptureAfterEdit: autoCapture,
        autoSaveStudioAfterEdit: autoSaveStudio,
        autoDecomposeSnapshot: autoDecompose,
        autoSyncCcSwitch,
        autoInjectExperience,
        customProviders,
        roleModels: (() => {
          const splitSlot = (raw: string) => {
            if (!raw) return { provider: "", model: "", effort: "" };
            const idx = raw.indexOf("::");
            return idx >= 0
              ? { provider: raw.slice(0, idx), model: raw.slice(idx + 2), effort: "" }
              : { provider: raw, model: "", effort: "" };
          };
          return {
            lead: { provider: "", model: "", effort: "" },
            worker: splitSlot(workerRoleVal),
            critic: splitSlot(criticRoleVal),
          };
        })(),
        workflow: {
          defaultSpeed: wfDefaultSpeed,
          hardFinishGate: wfHardGate,
          maxGateRetries: wfMaxRetries,
          autoCheckpoint: wfAutoCheckpoint,
          visualCritic: wfVisualCritic,
          criticProvider: criticRoleVal.includes("::") ? criticRoleVal.slice(0, criticRoleVal.indexOf("::")) : "",
          criticModel: criticRoleVal.includes("::") ? criticRoleVal.slice(criticRoleVal.indexOf("::") + 2) : "",
          autoCompactMessages: wfCompactThreshold,
        },
      };
      const keys = geminiKeysText
        .split(/\r?\n|,/)
        .map((s) => s.trim())
        .filter(Boolean);
      if (keys.length > 0) patch.geminiApiKeys = keys;
      if (openaiApiKey.trim()) patch.openaiApiKey = openaiApiKey.trim();
      await onSaveEngine(patch);
      if (onSaveUpdater) {
        await onSaveUpdater({
          autoCheck: updAutoCheck,
          repoUrl: updRepoUrl.trim(),
          branch: updBranch.trim() || "main",
          token: updToken.trim(),
        });
      }
      if (onSaveNetwork) {
        await onSaveNetwork({
          proxyMode,
          proxyUrl: proxyUrl.trim(),
          clashControllerUrl: clashControllerUrl.trim(),
          clashSecret: clashSecret.trim(),
        });
        refreshProxyStatus();
      }
      setStatusMsg({ ok: true, text: "已保存设置" });
    } catch (e: any) {
      setStatusMsg({ ok: false, text: `保存失败：${e?.message || String(e)}` });
    } finally {
      setSaving(false);
    }
  };

  const handleRegisterProject = async () => {
    if (!newProjRoot.trim()) return;
    setSaving(true);
    setStatusMsg(null);
    try {
      await onAddProject(newProjRoot.trim(), newProjName.trim(), newProjKind);
      setNewProjRoot("");
      setNewProjName("");
      setStatusMsg({ ok: true, text: "已导入并切换到新项目" });
    } catch (e: any) {
      setStatusMsg({ ok: false, text: `导入失败：${e?.message || String(e)}` });
    } finally {
      setSaving(false);
    }
  };

  const TAB_META: Record<SettingsTab, { title: string; sub: string }> = {
    models: { title: "模型与通道", sub: "统一管理本机 CLI、三角色独立路由、CC Switch 与第三方 API" },
    voice: { title: "语音与多 Key 池", sub: "多账号 Gemini API Key 自动轮换、Live 模型策略、意图门禁与声纹锁" },
    knowledge: {
      title: "AI 经验库（永久植入）",
      sub: `双机建模 + 地图实战经验已永久生效 · 自动索引本机 ${knowledge?.localSkillsCount ?? 0} 个专业 Skills`,
    },
    viewport: { title: "3D 视口与视觉", sub: "WGC 实时 3D 推流帧率/画质、自动去边栏裁切、MobileSAM 与抓拍钩子" },
    toolchain: { title: "3D 引擎与工具链", sub: "Sculta 3D / Blender / Roblox Open Cloud 状态、Studio 辅助插件与 MCP 网关" },
    workflow: { title: "工作流与自动化", sub: "推理思考强度、运作模式、代码硬验收门禁、冷眼评审与长记忆压缩" },
    workspaces: { title: "工作区项目", sub: `已管理 ${config.projects.length} 个本地游戏项目目录` },
    system: { title: "外观、网络与更新", sub: "护眼主题配色、免开系统代理自动接入与 GitCode 一键热更新" },
    shortcuts: { title: "快捷键", sub: "桌面工作台与实时 3D 视口高频键盘操作一览" },
  };

  const dialogRef = useRef<HTMLDivElement | null>(null);
  useDialogFocusTrap(dialogRef, true, requestClose);

  return (
    <div className={`modal-backdrop gc-settings-backdrop ${closing ? "closing" : ""}`} onClick={requestClose}>
      <div
        ref={dialogRef}
        className="settings-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="工作台设置"
        tabIndex={-1}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Left Navigation Rail (Grouped Pro Workbench) */}
        <nav className="settings-nav">
          <div className="settings-nav-title">
            <span>工作台设置</span>
            <span className="model-badge-mini">v{localUpdState?.currentVersion || "0.10"}</span>
          </div>

          <div className="settings-nav-search">
            <Search size={12} className="search-ico" />
            <input
              placeholder="搜索设置项…"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
            />
            {searchQuery && (
              <button type="button" className="search-clear" onClick={() => setSearchQuery("")} title="清空搜索">
                <X size={11} />
              </button>
            )}
          </div>

          <div className="settings-nav-group">核心 AI</div>
          <button
            className={`settings-nav-item ${!searchQuery && tab === "models" ? "active" : ""}`}
            onClick={() => { setSearchQuery(""); setTab("models"); }}
          >
            <Cpu size={14} /> 模型与通道
          </button>
          <button
            className={`settings-nav-item ${!searchQuery && tab === "voice" ? "active" : ""}`}
            onClick={() => { setSearchQuery(""); setTab("voice"); }}
          >
            <Mic size={14} /> 语音与多 Key 池
            {config.engine.geminiApiKeys.length > 0 && (
              <span className="settings-nav-badge ok">{config.engine.geminiApiKeys.length}K</span>
            )}
          </button>
          <button
            className={`settings-nav-item ${!searchQuery && tab === "knowledge" ? "active" : ""}`}
            onClick={() => { setSearchQuery(""); setTab("knowledge"); }}
          >
            <BookOpen size={14} /> AI 经验库
          </button>

          <div className="settings-nav-group">视口与工具链</div>
          <button
            className={`settings-nav-item ${!searchQuery && tab === "viewport" ? "active" : ""}`}
            onClick={() => { setSearchQuery(""); setTab("viewport"); }}
          >
            <Video size={14} /> 3D 视口与视觉
          </button>
          <button
            className={`settings-nav-item ${!searchQuery && tab === "toolchain" ? "active" : ""}`}
            onClick={() => { setSearchQuery(""); setTab("toolchain"); }}
          >
            <Wrench size={14} /> 3D 引擎与工具链
          </button>

          <div className="settings-nav-group">工作流与项目</div>
          <button
            className={`settings-nav-item ${!searchQuery && tab === "workflow" ? "active" : ""}`}
            onClick={() => { setSearchQuery(""); setTab("workflow"); }}
          >
            <SlidersHorizontal size={14} /> 工作流与自动化
          </button>
          <button
            className={`settings-nav-item ${!searchQuery && tab === "workspaces" ? "active" : ""}`}
            onClick={() => { setSearchQuery(""); setTab("workspaces"); }}
          >
            <FolderGit2 size={14} /> 工作区项目
            <span className="settings-nav-badge">{config.projects.length}</span>
          </button>

          <div className="settings-nav-group">外观与系统</div>
          <button
            className={`settings-nav-item ${!searchQuery && tab === "system" ? "active" : ""}`}
            onClick={() => { setSearchQuery(""); setTab("system"); }}
          >
            <Palette size={14} /> 外观、网络与更新
            {localUpdState?.checkResult?.hasUpdate && <span className="settings-nav-badge ok">NEW</span>}
          </button>
          <button
            className={`settings-nav-item ${!searchQuery && tab === "shortcuts" ? "active" : ""}`}
            onClick={() => { setSearchQuery(""); setTab("shortcuts"); }}
          >
            <Keyboard size={14} /> 快捷键
          </button>
        </nav>

        {/* Right Detail Pane */}
        <div className="settings-main">
          <div className="settings-head">
            <div>
              <div style={{ fontSize: 14, fontWeight: 680, color: "var(--ink)" }}>
                {searchQuery.trim() ? `搜索结果：“${searchQuery.trim()}”` : TAB_META[tab].title}
              </div>
              <div style={{ fontSize: 11.5, color: "var(--ink-3)" }}>
                {searchQuery.trim() ? `找到 ${searchHits.length} 个匹配设置项，点击直达对应分区` : TAB_META[tab].sub}
              </div>
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
              {!searchQuery.trim() && tab === "models" && (
                <div className="popover-wrap">
                  <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    onClick={() => setShowPresetMenu((v) => !v)}
                  >
                    <Plus size={12} /> 添加通道
                  </button>
                  {showPresetMenu && (
                    <div className="popover-menu down right" style={{ width: 210 }}>
                      {PROVIDER_PRESETS.map((pr) => (
                        <button
                          key={pr.name}
                          type="button"
                          className="popover-item"
                          onClick={() => addPreset(pr)}
                        >
                          <span style={{ flex: 1, fontWeight: 500 }}>{pr.name}</span>
                          <span className="model-badge-mini">{pr.protocol.toUpperCase()}</span>
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              )}
              <button className="btn btn-ghost btn-icon sm" onClick={requestClose} title="关闭 (Esc)">
                <X size={15} />
              </button>
            </div>
          </div>

          <div className="settings-body">
            {/* Search Results Overlay View */}
            {searchQuery.trim() ? (
              <div key="search-results" className="settings-tab-stage">
              {searchHits.length > 0 ? (
                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  {searchHits.map((hit) => (
                    <button
                      key={`${hit.tab}_${hit.title}`}
                      type="button"
                      className="settings-search-hit"
                      onClick={() => {
                        setTab(hit.tab);
                        setSearchQuery("");
                      }}
                    >
                      <div style={{ minWidth: 0 }}>
                        <div className="setting-row-title">{hit.title}</div>
                        <div className="setting-row-desc">{hit.desc}</div>
                      </div>
                      <span className="model-badge-mini" style={{ flexShrink: 0 }}>
                        {TAB_META[hit.tab].title} →
                      </span>
                    </button>
                  ))}
                </div>
              ) : (
                <div className="setting-row" style={{ justifyContent: "center", padding: "28px 16px", color: "var(--ink-3)" }}>
                  没有找到匹配“{searchQuery.trim()}”的设置项，试试搜索：key、帧率、代理、sculta、门禁、主题
                </div>
              )}
              </div>
            ) : (
            <div key={tab} className="settings-tab-stage">
            {/* TAB: Models & Providers */}
            {tab === "models" && (
              <>
                <div className="settings-group">
                  <div className="settings-group-header">
                    <div className="settings-group-title"><Cpu size={13} /> 本机 CLI 与三角色独立路由</div>
                  </div>
                  <div className="settings-group-card">
                {/* Built-in Local CLIs summary */}
                <div className="setting-row">
                  <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <span className="ready-dot on" />
                    <div>
                      <div className="setting-row-title">Antigravity CLI & Codex CLI</div>
                      <div className="setting-row-desc">已自动复用本机登录与模型列表（20+ 模型，含 Gemini 4 / Claude 5.5 / GPT-6.2）</div>
                    </div>
                  </div>
                  <span className="model-badge-mini">BUILT-IN</span>
                </div>

                {/* 3-Role Independent Model Routing (Lead / Worker / Critic) */}
                <div className="setting-row" style={{ flexDirection: "column", alignItems: "stretch", gap: 9 }}>
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                    <div>
                      <div className="setting-row-title">三角色独立配模型（总控 / 后台执行 / 独立验收官）</div>
                      <div className="setting-row-desc">可跨 CLI、API 与 CC Switch 自由混搭：例如强模型做总控、高速低价模型跑后台 Worker、异构模型做冷眼验收</div>
                    </div>
                    <span className="model-badge-mini">MULTI-ROLE</span>
                  </div>
                  <div className="role-model-grid">
                    <div className="role-model-row">
                      <span className="role-model-lbl">总控 / 主对话</span>
                      <span className="mono role-model-fixed" title="与聊天栏模型选择器实时同步">
                        {config.engine.provider} · {config.engine.model || "默认"}（同步聊天栏）
                      </span>
                    </div>
                    <div className="role-model-row">
                      <span className="role-model-lbl">后台并行 Worker</span>
                      <select
                        className="input mono role-model-select"
                        value={workerRoleVal}
                        onChange={(e) => setWorkerRoleVal(e.target.value)}
                      >
                        <option value="">跟随总控主模型（默认）</option>
                        {catalogGroups.map((g) => (
                          <optgroup key={`wk_${g.provider}`} label={`${g.name} [${g.badge}]`}>
                            {(g.models || []).map((m) => (
                              <option key={`wk_${g.provider}::${m.id}`} value={`${g.provider}::${m.id}`}>
                                {g.name} · {m.label}
                              </option>
                            ))}
                          </optgroup>
                        ))}
                      </select>
                    </div>
                    <div className="role-model-row">
                      <span className="role-model-lbl">独立视觉验收官</span>
                      <select
                        className="input mono role-model-select"
                        value={criticRoleVal}
                        onChange={(e) => setCriticRoleVal(e.target.value)}
                      >
                        <option value="">自动挑选异构多模态通道（默认）</option>
                        {catalogGroups.map((g) => (
                          <optgroup key={`cr_${g.provider}`} label={`${g.name} [${g.badge}]`}>
                            {(g.models || []).map((m) => (
                              <option key={`cr_${g.provider}::${m.id}`} value={`${g.provider}::${m.id}`}>
                                {g.name} · {m.label}
                              </option>
                            ))}
                          </optgroup>
                        ))}
                      </select>
                    </div>
                  </div>
                </div>
                  </div>
                </div>

                <div className="settings-group">
                  <div className="settings-group-header">
                    <div className="settings-group-title"><Plug size={13} /> 外部 API 通道与 CC Switch 自动同步</div>
                    <span className="settings-group-sub">点击展开配置或一键测速</span>
                  </div>
                {/* Auto-Synced CC Switch Local Database Accordion */}
                <div className={`acc-card ${expandedId === "cc_switch_sync" ? "open" : ""}`}>
                  <div className="acc-head" onClick={() => toggleExpand("cc_switch_sync")}>
                    {expandedId === "cc_switch_sync" ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                    <span className={`ready-dot ${autoSyncCcSwitch && (ccStatus?.count || 0) > 0 ? "on" : ""}`} />
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ fontWeight: 550, fontSize: 12.5 }}>
                        CC Switch 自动同步
                        <span style={{ marginLeft: 6, fontSize: 11, fontWeight: 400, color: "var(--ink-3)" }}>
                          {ccStatus?.found
                            ? `已实时发现 ${ccStatus.count} 个 API 通道`
                            : "未检测到 ~/.cc-switch/cc-switch.db"}
                        </span>
                      </div>
                    </div>
                    <span className="model-badge-mini">AUTO SYNC</span>
                    <Switch
                      checked={autoSyncCcSwitch}
                      onChange={(v) => {
                        setAutoSyncCcSwitch(v);
                        onSaveEngine({ autoSyncCcSwitch: v }).catch(() => {});
                      }}
                    />
                  </div>
                  {expandedId === "cc_switch_sync" && (
                    <div className="acc-body">
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                        <span className="mono" style={{ fontSize: 10.5, color: "var(--ink-3)", overflow: "hidden", textOverflow: "ellipsis" }}>
                          {ccStatus?.dbPath || "C:\\Users\\...\\.cc-switch\\cc-switch.db"}（只读实时读取，在 CC Switch 新增或改 Key 后刷新即生效）
                        </span>
                        <div style={{ display: "flex", gap: 6 }}>
                          <button type="button" className="btn btn-sm" onClick={refreshCcSwitch} disabled={loadingCc}>
                            <RefreshCw size={11} className={loadingCc ? "spin" : ""} /> 刷新读取
                          </button>
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            onClick={handleImportCcSwitch}
                            disabled={importingCc || !ccStatus?.count}
                            title="将 CC Switch 里的全部 API 复制到下方自定义通道列表中以便单独编辑"
                          >
                            {importingCc ? <Loader2 size={11} className="spin" /> : <Plus size={11} />}
                            固化导入到自定义通道
                          </button>
                        </div>
                      </div>

                      {ccStatus && ccStatus.providers.length > 0 && (
                        <div style={{ display: "flex", flexDirection: "column", gap: 4, maxHeight: 220, overflowY: "auto", marginTop: 4 }}>
                          {ccStatus.providers.map((cp) => {
                            const fb = probeFeedback[cp.id];
                            return (
                              <div
                                key={cp.id}
                                style={{
                                  display: "flex",
                                  alignItems: "center",
                                  gap: 8,
                                  padding: "6px 8px",
                                  borderRadius: 6,
                                  background: "var(--bg-app)",
                                  border: "1px solid var(--border)",
                                  fontSize: 11.5,
                                }}
                              >
                                <span className="ready-dot on" />
                                <div style={{ flex: 1, minWidth: 0 }}>
                                  <div style={{ fontWeight: 550, color: "var(--ink)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                                    {cp.name}
                                    <span className="mono" style={{ marginLeft: 6, fontSize: 10, color: "var(--ink-3)", fontWeight: 400 }}>
                                      {cp.keyHint}
                                    </span>
                                  </div>
                                  <div className="mono" style={{ fontSize: 10, color: "var(--ink-3)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                                    {cp.baseUrl} · {cp.models.join(", ")}
                                  </div>
                                  {fb && (
                                    <div style={{ fontSize: 10, color: fb.ok ? "var(--green)" : "#fda4af", marginTop: 1 }}>
                                      {fb.text}
                                    </div>
                                  )}
                                </div>
                                <span className="model-badge-mini">{cp.protocol === "openai_responses" ? "RESP" : cp.protocol.toUpperCase()}</span>
                                {probingId === cp.id ? (
                                  <button
                                    type="button"
                                    className="btn btn-danger-ghost btn-sm"
                                    style={{ height: 22, padding: "0 7px", fontSize: 10.5 }}
                                    onClick={() => handleStopProbe(cp.id)}
                                  >
                                    <Square size={9} fill="currentColor" />
                                    停止
                                  </button>
                                ) : (
                                  <button
                                    type="button"
                                    className="btn btn-ghost btn-sm"
                                    style={{ height: 22, padding: "0 7px", fontSize: 10.5 }}
                                    onClick={() => handleProbeCc(cp.id)}
                                  >
                                    <Plug size={11} color="var(--cyan)" />
                                    测速
                                  </button>
                                )}
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  )}
                </div>

                {/* Built-in Gemini API Accordion */}
                <div className={`acc-card ${expandedId === "builtin_gemini" ? "open" : ""}`}>
                  <div className="acc-head" onClick={() => toggleExpand("builtin_gemini")}>
                    {expandedId === "builtin_gemini" ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                    <span className={`ready-dot ${config.engine.geminiApiKeys.length > 0 ? "on" : ""}`} />
                    <span style={{ fontWeight: 550, fontSize: 12.5, flex: 1 }}>Gemini API 直连（多 Key 容灾池）</span>
                    <span style={{ fontSize: 11, color: "var(--ink-3)" }}>{config.engine.geminiApiKeys.length} Key</span>
                    <span className="model-badge-mini">GEMINI</span>
                  </div>
                  {expandedId === "builtin_gemini" && (
                    <div className="acc-body">
                      <div className="field">
                        <label>API Keys（每行一个，429 自动切换；留空保持已保存密钥）</label>
                        <textarea
                          className="textarea mono"
                          rows={2}
                          placeholder="AIzaSy..."
                          value={geminiKeysText}
                          onChange={(e) => setGeminiKeysText(e.target.value)}
                        />
                      </div>
                      <div className="field">
                        <label>默认模型名</label>
                        <input className="input mono" value={geminiModel} onChange={(e) => setGeminiModel(e.target.value)} />
                        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 6 }}>
                          {["gemini-3.8-flash", "gemini-3.8-pro"].map((preset) => (
                            <button
                              key={preset}
                              type="button"
                              className="btn sm ghost"
                              style={{ fontSize: 11, padding: "2px 8px" }}
                              onClick={() => setGeminiModel(preset)}
                            >
                              {preset}{preset === "gemini-3.8-flash" ? "（推荐）" : ""}
                            </button>
                          ))}
                        </div>
                      </div>
                    </div>
                  )}
                </div>

                {/* Built-in OpenAI-Compat Accordion */}
                <div className={`acc-card ${expandedId === "builtin_openai" ? "open" : ""}`}>
                  <div className="acc-head" onClick={() => toggleExpand("builtin_openai")}>
                    {expandedId === "builtin_openai" ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                    <span className={`ready-dot ${config.engine.openaiApiKey ? "on" : ""}`} />
                    <span style={{ fontWeight: 550, fontSize: 12.5, flex: 1 }}>OpenAI 兼容接口（默认槽位）</span>
                    <span className="mono" style={{ fontSize: 11, color: "var(--ink-3)" }}>{openaiModel}</span>
                    <span className="model-badge-mini">OPENAI</span>
                  </div>
                  {expandedId === "builtin_openai" && (
                    <div className="acc-body">
                      <div style={{ display: "grid", gridTemplateColumns: "1.3fr 1fr", gap: 8 }}>
                        <div className="field">
                          <label>Base URL</label>
                          <input className="input mono" value={openaiBaseUrl} onChange={(e) => setOpenaiBaseUrl(e.target.value)} />
                        </div>
                        <div className="field">
                          <label>API Key（留空保持不变）</label>
                          <input className="input mono" type="password" placeholder="sk-..." value={openaiApiKey} onChange={(e) => setOpenaiApiKey(e.target.value)} />
                        </div>
                      </div>
                      <div className="field">
                        <label>默认模型名</label>
                        <input className="input mono" value={openaiModel} onChange={(e) => setOpenaiModel(e.target.value)} />
                      </div>
                    </div>
                  )}
                </div>

                {/* Custom External Providers Accordion */}
                {customProviders.map((cp) => {
                  const open = expandedId === cp.id;
                  const fb = probeFeedback[cp.id];
                  const isReady = Boolean(cp.apiKey || cp.baseUrl.includes("127.0.0.1") || cp.baseUrl.includes("localhost"));
                  return (
                    <div key={cp.id} className={`acc-card ${open ? "open" : ""}`}>
                      <div className="acc-head" onClick={() => toggleExpand(cp.id)}>
                        {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                        <span className={`ready-dot ${cp.enabled && isReady ? "on" : ""}`} />
                        <span style={{ fontWeight: 550, fontSize: 12.5, flex: 1, opacity: cp.enabled ? 1 : 0.45 }}>
                          {cp.name || "未命名通道"}
                        </span>
                        <span style={{ fontSize: 11, color: "var(--ink-3)" }}>{cp.models.length} 模型</span>
                        <span className="model-badge-mini">{cp.protocol.toUpperCase()}</span>
                        <Switch checked={cp.enabled} onChange={(v) => updateCP(cp.id, { enabled: v })} />
                      </div>

                      {open && (
                        <div className="acc-body">
                          <div style={{ display: "grid", gridTemplateColumns: "1fr auto", gap: 8, alignItems: "end" }}>
                            <div className="field">
                              <label>通道名称</label>
                              <input className="input" value={cp.name} onChange={(e) => updateCP(cp.id, { name: e.target.value })} />
                            </div>
                            <div className="field">
                              <label>协议类型</label>
                              <PopoverMenu
                                value={cp.protocol}
                                options={PROTOCOL_OPTIONS}
                                onChange={(v) => updateCP(cp.id, { protocol: v })}
                                bordered
                              />
                            </div>
                          </div>

                          <div style={{ display: "grid", gridTemplateColumns: "1.2fr 1fr", gap: 8 }}>
                            <div className="field">
                              <label>Base URL</label>
                              <input className="input mono" value={cp.baseUrl} onChange={(e) => updateCP(cp.id, { baseUrl: e.target.value })} placeholder="https://api.deepseek.com/v1" />
                            </div>
                            <div className="field">
                              <label>API Key（支持逗号分隔多 Key）</label>
                              <input className="input mono" type="password" value={cp.apiKey} onChange={(e) => updateCP(cp.id, { apiKey: e.target.value })} placeholder="sk-..." />
                            </div>
                          </div>

                          <div className="field">
                            <label>可用模型列表（逗号分隔，或点下方自动拉取）</label>
                            <input
                              className="input mono"
                              value={modelsDrafts[cp.id] ?? cp.models.join(", ")}
                              onChange={(e) => {
                                const raw = e.target.value;
                                setModelsDrafts((prev) => ({ ...prev, [cp.id]: raw }));
                                updateCP(cp.id, {
                                  models: raw.split(",").map((s) => s.trim()).filter(Boolean),
                                });
                              }}
                              onBlur={() => {
                                setModelsDrafts((prev) => ({ ...prev, [cp.id]: cp.models.join(", ") }));
                              }}
                            />
                          </div>

                          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, marginTop: 2 }}>
                            <div style={{ fontSize: 11, color: fb ? (fb.ok ? "var(--green)" : "var(--pin)") : "var(--ink-3)" }}>
                              {fb ? fb.text : "可先测试连通并自动拉取 /models"}
                            </div>
                            <div style={{ display: "flex", gap: 6 }}>
                              {probingId === cp.id ? (
                                <button
                                  type="button"
                                  className="btn btn-danger-ghost btn-sm"
                                  onClick={() => handleStopProbe(cp.id)}
                                >
                                  <Square size={10} fill="currentColor" /> 停止探测
                                </button>
                              ) : (
                                <button
                                  type="button"
                                  className="btn btn-sm"
                                  onClick={() =>
                                    handleProbe(cp.id, cp.protocol, cp.baseUrl, cp.apiKey, (ms) => {
                                      updateCP(cp.id, { models: ms });
                                      setModelsDrafts((prev) => ({ ...prev, [cp.id]: ms.join(", ") }));
                                    })
                                  }
                                >
                                  <Plug size={12} color="var(--cyan)" />
                                  测试并拉取
                                </button>
                              )}
                              <button type="button" className="btn btn-danger-ghost btn-sm" onClick={() => removeCP(cp.id)}>
                                <Trash2 size={12} /> 删除
                              </button>
                            </div>
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })}
                </div>
              </>
            )}

            {/* TAB: Voice Live & Multi-Key Pool */}
            {tab === "voice" && (
              <VoicePoolTab
                config={config}
                geminiKeysText={geminiKeysText}
                setGeminiKeysText={setGeminiKeysText}
                onSaveEngine={onSaveEngine}
                setStatusMsg={setStatusMsg}
              />
            )}

            {/* TAB: Real-Time 3D Viewport & Vision */}
            {tab === "viewport" && (
              <ViewportVisionTab
                autoCapture={autoCapture}
                setAutoCapture={setAutoCapture}
                autoDecompose={autoDecompose}
                setAutoDecompose={setAutoDecompose}
                setStatusMsg={setStatusMsg}
              />
            )}

            {/* TAB: 3D Engines, Plugins & Toolchain */}
            {tab === "toolchain" && (
              <ToolchainTab
                companionSt={companionSt}
                companionBusy={companionBusy}
                showCompanionCode={showCompanionCode}
                setShowCompanionCode={setShowCompanionCode}
                onInstallCompanion={handleInstallCompanion}
                onUninstallCompanion={handleUninstallCompanion}
                onCancelCompanion={() => {
                  companionOpRef.current?.cancel();
                  companionOpRef.current = null;
                  setCompanionBusy(false);
                }}
                agyBin={agyBin}
                setAgyBin={setAgyBin}
                codexBin={codexBin}
                setCodexBin={setCodexBin}
                geminiCliBin={geminiCliBin}
                setGeminiCliBin={setGeminiCliBin}
                showAdvancedCli={showAdvancedCli}
                setShowAdvancedCli={setShowAdvancedCli}
                setStatusMsg={setStatusMsg}
              />
            )}

            {/* TAB: Appearance, Network & Updates (Split from General) */}
            {tab === "system" && (
              <>
                {onSaveTheme && (
                  <div className="settings-group">
                    <div className="settings-group-header">
                      <div className="settings-group-title"><Palette size={13} /> 外观与护眼配色</div>
                    </div>
                    <div className="settings-group-card">
                      <div className="setting-row">
                        <div>
                          <div className="setting-row-title">界面外观主题（护眼配色）</div>
                          <div className="setting-row-desc">默认跟随 Windows 系统浅色/深色主题自动切换，也可手动固定</div>
                        </div>
                        <div className="seg-pill">
                          {(
                            [
                              ["system", "跟随系统"],
                              ["light", "柔和浅色"],
                              ["dark", "静谧深色"],
                            ] as const
                          ).map(([val, lbl]) => (
                            <button
                              key={val}
                              type="button"
                              className={(config.ui?.theme || "system") === val ? "active" : ""}
                              onClick={() => onSaveTheme(val)}
                            >
                              {lbl}
                            </button>
                          ))}
                        </div>
                      </div>
                    </div>
                  </div>
                )}

                <div className="settings-group">
                  <div className="settings-group-header">
                    <div className="settings-group-title"><Globe size={13} /> 软件更新与网络代理</div>
                  </div>
                  <div className="settings-group-card">
                <div className="setting-row" style={{ flexDirection: "column", alignItems: "stretch", gap: 10 }}>
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
                    <div>
                      <div className="setting-row-title" style={{ display: "flex", alignItems: "center", gap: 6 }}>
                        <span>软件自动更新（GitCode）</span>
                        <span className="model-badge-mini">v{localUpdState?.currentVersion || "1.0.0"}</span>
                        {localUpdState?.checkResult?.hasUpdate && (
                          <span className="update-badge-inline">新版本 v{localUpdState.checkResult.latestVersion}</span>
                        )}
                      </div>
                      <div className="setting-row-desc">
                        {localUpdState?.message
                          ? localUpdState.message
                          : localUpdState?.resolvedRepoUrl
                            ? `更新源：${localUpdState.resolvedRepoUrl}`
                            : "配置 GitCode 仓库地址后即可一键检查、下载并自动升级"}
                      </div>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
                      {checkingUpdate ? (
                        <button
                          type="button"
                          className="btn btn-danger-ghost btn-sm"
                          onClick={handleStopCheckUpdate}
                        >
                          <Square size={10} fill="currentColor" />
                          停止检查
                        </button>
                      ) : (
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={localUpdState?.status === "downloading" || localUpdState?.status === "applying"}
                          onClick={handleCheckUpdateNow}
                        >
                          <RefreshCw size={12} />
                          检查更新
                        </button>
                      )}
                      {localUpdState?.status === "downloading" || localUpdState?.status === "applying" ? (
                        <button
                          type="button"
                          className="btn btn-danger-ghost btn-sm"
                          onClick={handleCancelApplyUpdate}
                          title="立即取消正在进行的更新下载"
                        >
                          <Square size={10} fill="currentColor" /> 取消下载
                        </button>
                      ) : localUpdState?.canRestart ? (
                        <button type="button" className="btn btn-primary btn-sm" onClick={handleRestartForUpdate}>
                          <RotateCw size={12} /> 立即重启生效
                        </button>
                      ) : localUpdState?.checkResult?.hasUpdate ? (
                        localUpdState.checkResult.applyMode === "browser" ? (
                          <a
                            className="btn btn-primary btn-sm"
                            href={localUpdState.checkResult.releaseUrl || localUpdState.checkResult.downloadUrl}
                            target="_blank"
                            rel="noreferrer"
                          >
                            <ExternalLink size={12} /> 前往下载
                          </a>
                        ) : (
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            disabled={applyingUpdate}
                            onClick={handleApplyUpdateNow}
                          >
                            {applyingUpdate ? (
                              <Loader2 size={12} className="spin" />
                            ) : (
                              <ArrowDownToLine size={12} />
                            )}
                            一键下载更新
                          </button>
                        )
                      ) : null}
                    </div>
                  </div>

                  {(localUpdState?.status === "downloading" || localUpdState?.status === "applying") && (
                    <div className="update-progress-wrap">
                      <div className="update-progress-bar">
                        <div className="update-progress-fill" style={{ width: `${Math.max(4, localUpdState.progressPct || 0)}%` }} />
                      </div>
                      <span className="mono" style={{ fontSize: 11, color: "var(--ink-2)" }}>
                        {localUpdState.progressPct}%
                      </span>
                    </div>
                  )}

                  {localUpdState?.checkResult?.hasUpdate && localUpdState.checkResult.releaseNotes && (
                    <div className="update-notes-box">{localUpdState.checkResult.releaseNotes}</div>
                  )}

                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      style={{ padding: "2px 6px", fontSize: 11.5 }}
                      onClick={() => setShowUpdaterConfig((v) => !v)}
                    >
                      {showUpdaterConfig ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                      配置 GitCode 仓库与私有令牌
                    </button>
                    <label style={{ display: "inline-flex", alignItems: "center", gap: 8, fontSize: 11.5, color: "var(--ink-2)" }}>
                      <span>启动时自动检查</span>
                      <Switch checked={updAutoCheck} onChange={setUpdAutoCheck} />
                    </label>
                  </div>

                  {showUpdaterConfig && (
                    <div style={{ display: "flex", flexDirection: "column", gap: 8, paddingTop: 4 }}>
                      <div className="field-row">
                        <div className="field" style={{ flex: 2 }}>
                          <label>GitCode 仓库地址（留空自动读取 Git 远程）</label>
                          <input
                            className="input mono"
                            placeholder="https://gitcode.com/你的用户名/GameCraft"
                            value={updRepoUrl}
                            onChange={(e) => setUpdRepoUrl(e.target.value)}
                          />
                        </div>
                        <div className="field" style={{ flex: 1 }}>
                          <label>分支</label>
                          <input
                            className="input mono"
                            placeholder="main"
                            value={updBranch}
                            onChange={(e) => setUpdBranch(e.target.value)}
                          />
                        </div>
                      </div>
                      <div className="field">
                        <label>GitCode 访问令牌（公开仓库可留空，私有仓库必填）</label>
                        <input
                          className="input mono"
                          type="password"
                          placeholder="留空用于公开仓库"
                          value={updToken}
                          onChange={(e) => setUpdToken(e.target.value)}
                        />
                      </div>
                    </div>
                  )}
                </div>

                {/* Zero-SysProxy Auto Proxy & In-App Clash/Mihomo Node Selector */}
                <div className="setting-row" style={{ flexDirection: "column", alignItems: "stretch", gap: 8 }}>
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
                    <div>
                      <div className="setting-row-title" style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                        <span>网络代理（免开系统代理 · 自动接入）</span>
                        {proxyStatus?.effectiveProxy ? (
                          <span className="update-badge-inline mono">
                            {proxyStatus.clientName ? `${proxyStatus.clientName} · ` : ""}
                            {proxyStatus.effectiveProxy}
                          </span>
                        ) : (
                          <span className="model-badge-mini">直连</span>
                        )}
                      </div>
                      <div className="setting-row-desc">
                        {proxyStatus?.controllerConnected && proxyStatus?.activeNode
                          ? `当前节点：${proxyStatus.activeGroup} → ${proxyStatus.activeNode}（可在左下角状态栏随时一键切换与测速）`
                          : "无需开启系统代理开关，自动识别 Clash Verge / ClashX / Mihomo / v2rayN 本地端口并放行 127.0.0.1"}
                      </div>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
                      <div className="seg-pill">
                        {(
                          [
                            ["system", "自动代理"],
                            ["manual", "手动"],
                            ["direct", "直连"],
                          ] as const
                        ).map(([val, lbl]) => (
                          <button
                            key={val}
                            type="button"
                            className={proxyMode === val ? "active" : ""}
                            onClick={() => setProxyMode(val)}
                          >
                            {lbl}
                          </button>
                        ))}
                      </div>
                      <button
                        type="button"
                        className="btn btn-ghost btn-icon sm"
                        onClick={refreshProxyStatus}
                        title="重新探测本地代理与节点"
                      >
                        <RefreshCw size={12} className={loadingProxy ? "spin" : ""} />
                      </button>
                    </div>
                  </div>

                  {proxyMode === "manual" && (
                    <div className="field">
                      <label>代理地址（支持 http:// 与 socks5://）</label>
                      <input
                        className="input mono"
                        placeholder="http://127.0.0.1:7897"
                        value={proxyUrl}
                        onChange={(e) => setProxyUrl(e.target.value)}
                      />
                    </div>
                  )}

                  <div>
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      style={{ padding: "2px 6px", fontSize: 11.5 }}
                      onClick={() => setShowClashAdv((v) => !v)}
                    >
                      {showClashAdv ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                      自定义 Clash / Mihomo 控制端口与密钥（默认自动探测，无需填写）
                    </button>
                  </div>

                  {showClashAdv && (
                    <div className="field-row">
                      <div className="field" style={{ flex: 1 }}>
                        <label>外部控制地址（留空自动探测 Pipe/Socket/9097）</label>
                        <input
                          className="input mono"
                          placeholder="127.0.0.1:9097"
                          value={clashControllerUrl}
                          onChange={(e) => setClashControllerUrl(e.target.value)}
                        />
                      </div>
                      <div className="field" style={{ flex: 1 }}>
                        <label>API Secret（留空自动读取配置）</label>
                        <input
                          className="input mono"
                          type="password"
                          placeholder="自动读取"
                          value={clashSecret}
                          onChange={(e) => setClashSecret(e.target.value)}
                        />
                      </div>
                    </div>
                  )}
                </div>
                  </div>
                </div>
              </>
            )}

            {/* TAB: Workflow & Automation (Split from General) */}
            {tab === "workflow" && (
              <>
                <div className="settings-group">
                  <div className="settings-group-header">
                    <div className="settings-group-title"><SlidersHorizontal size={13} /> 推理强度与默认运作流</div>
                  </div>
                  <div className="settings-group-card">
                    <div className="setting-row">
                      <div>
                        <div className="setting-row-title">默认推理思考强度</div>
                        <div className="setting-row-desc">作用于 Antigravity CLI 与 Codex CLI，也可在输入框随时临时切换</div>
                      </div>
                      <PopoverMenu
                        value={displayedEffort}
                        options={effortMenuOptions}
                        onChange={setEffort}
                        bordered
                        align="right"
                      />
                    </div>

                    <div className="setting-row">
                      <div>
                        <div className="setting-row-title">API 原生工具与流式回复（试用）</div>
                        <div className="setting-row-desc">限支持的 API 通道。CLI、附图和工作台快照继续使用兼容模式。关闭后下一轮生效。</div>
                      </div>
                      <input type="checkbox" aria-label="API 原生工具与流式回复" checked={nativeToolsEnabled}
                        onChange={e => setNativeToolsEnabled(e.target.checked)} />
                    </div>
                    <div className="setting-row">
                      <div>
                        <div className="setting-row-title">默认运作模式</div>
                        <div className="setting-row-desc">自动：按任务智能分流；快速：单轮极速省额度；持续：分阶段 + 存档点 + 独立评审</div>
                      </div>
                      <div className="seg-pill">
                        <button type="button" className={wfDefaultSpeed === "auto" ? "active" : ""} onClick={() => setWfDefaultSpeed("auto")}>
                          自动
                        </button>
                        <button type="button" className={wfDefaultSpeed === "fast" ? "active" : ""} onClick={() => setWfDefaultSpeed("fast")}>
                          快速
                        </button>
                        <button type="button" className={wfDefaultSpeed === "continuous" ? "active" : ""} onClick={() => setWfDefaultSpeed("continuous")}>
                          持续
                        </button>
                      </div>
                    </div>
                  </div>
                </div>

                <div className="settings-group">
                  <div className="settings-group-header">
                    <div className="settings-group-title"><Check size={13} /> 质量验收门禁与冷眼评审</div>
                  </div>
                  <div className="settings-group-card">
                    <div className="setting-row">
                      <div>
                        <div className="setting-row-title">代码级硬验收门禁</div>
                        <div className="setting-row-desc">改完场景/动作/玩法脚本却缺实机证据或 Playtest 报错时自动拦截并返工</div>
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                        <select
                          className="select"
                          style={{ height: 26, fontSize: 11 }}
                          value={wfMaxRetries}
                          onChange={(e) => setWfMaxRetries(Number(e.target.value))}
                          title="最大自动返工轮次"
                        >
                          <option value={1}>最多返工 1 轮</option>
                          <option value={2}>最多返工 2 轮</option>
                          <option value={0}>仅拦截不返工</option>
                        </select>
                        <Switch checked={wfHardGate} onChange={setWfHardGate} />
                      </div>
                    </div>

                    <div className="setting-row">
                      <div>
                        <div className="setting-row-title">独立冷眼视觉评审</div>
                        <div className="setting-row-desc">零上下文偏见对照效果图打分挑刺，低于 7.5 分自动精修 1 轮</div>
                      </div>
                      <div className="seg-pill">
                        <button type="button" className={wfVisualCritic === "auto" ? "active" : ""} onClick={() => setWfVisualCritic("auto")}>
                          自动
                        </button>
                        <button type="button" className={wfVisualCritic === "always" ? "active" : ""} onClick={() => setWfVisualCritic("always")}>
                          始终
                        </button>
                        <button type="button" className={wfVisualCritic === "off" ? "active" : ""} onClick={() => setWfVisualCritic("off")}>
                          关闭
                        </button>
                      </div>
                    </div>
                  </div>
                </div>

                <div className="settings-group">
                  <div className="settings-group-header">
                    <div className="settings-group-title"><Save size={13} /> 场景安全存档与长对话记忆</div>
                  </div>
                  <div className="settings-group-card">
                    <div className="setting-row">
                      <div>
                        <div className="setting-row-title">修改 Studio 后自动保存场景 (save_place)</div>
                        <div className="setting-row-desc">每轮 Studio 场景修改完成后自动写盘保存，避免进度丢失</div>
                      </div>
                      <Switch checked={autoSaveStudio} onChange={setAutoSaveStudio} />
                    </div>

                    <div className="setting-row">
                      <div>
                        <div className="setting-row-title">持续模式各阶段前自动创建安全存档点</div>
                        <div className="setting-row-desc">自动快照 Git 改动、脏文件与 Studio 场景文件，改飞随时一键回滚</div>
                      </div>
                      <Switch checked={wfAutoCheckpoint} onChange={setWfAutoCheckpoint} />
                    </div>

                    <div className="setting-row">
                      <div>
                        <div className="setting-row-title">长对话自动压缩记忆阈值</div>
                        <div className="setting-row-desc">达到条数或当前输入较长时整理早期消息。可能额外调用模型生成摘要，原始对话仍保留。</div>
                      </div>
                      <select
                        className="select"
                        style={{ height: 26, fontSize: 11 }}
                        value={wfCompactThreshold}
                        onChange={(e) => setWfCompactThreshold(Number(e.target.value))}
                      >
                        <option value={12}>12 条自动压缩</option>
                        <option value={16}>16 条自动压缩</option>
                        <option value={24}>24 条自动压缩</option>
                        <option value={40}>40 条自动压缩</option>
                      </select>
                    </div>
                  </div>
                </div>
              </>
            )}

            {/* TAB 3: Workspaces */}
            {tab === "workspaces" && (
              <>
                <div style={{ display: "flex", gap: 7 }}>
                  <input
                    className="input"
                    style={{ flex: 2 }}
                    placeholder="导入新项目目录（如 ~/AI Games/my-game）"
                    value={newProjRoot}
                    onChange={(e) => setNewProjRoot(e.target.value)}
                  />
                  <input
                    className="input"
                    style={{ flex: 1 }}
                    placeholder="别名（可选）"
                    value={newProjName}
                    onChange={(e) => setNewProjName(e.target.value)}
                  />
                  <select
                    className="input"
                    style={{ flex: 1, minWidth: 120 }}
                    aria-label="项目平台类型"
                    value={newProjKind}
                    onChange={(e) => setNewProjKind(e.target.value as "roblox" | "web" | "mini_wx" | "mini_tt")}
                  >
                    <option value="roblox">Roblox Studio</option>
                    <option value="web">Web 游戏</option>
                    <option value="mini_wx">微信小游戏</option>
                    <option value="mini_tt">抖音小游戏</option>
                  </select>
                  <button className="btn btn-primary" onClick={handleRegisterProject} disabled={saving || !newProjRoot.trim()}>
                    <FolderPlus size={13} /> 导入
                  </button>
                </div>

                <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  {config.projects.map((p) => {
                    const active = p.id === config.activeProjectId;
                    return (
                      <div key={p.id} className="setting-row">
                        <div style={{ minWidth: 0, flex: 1 }}>
                          <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                            <span className="setting-row-title">{p.name}</span>
                            <span className="model-badge-mini">{p.kind.toUpperCase()}</span>
                          </div>
                          <div className="setting-row-desc mono" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                            {p.root}
                          </div>
                        </div>
                        {active ? (
                          <span style={{ fontSize: 11.5, color: "var(--green)", fontWeight: 600, display: "inline-flex", alignItems: "center", gap: 4 }}>
                            <Check size={13} /> 当前项目
                          </span>
                        ) : (
                          <button className="btn btn-sm" onClick={() => onSwitchProject(p.id)}>
                            切换
                          </button>
                        )}
                      </div>
                    );
                  })}
                </div>
              </>
            )}

            {/* TAB 1.5: Permanent AI Experience & Local Skills Injection */}
            {tab === "knowledge" && (
              <>
                <div className="setting-row">
                  <div>
                    <div className="setting-row-title">全模型自动植入建模/地图经验 & 本地 Skills</div>
                    <div className="setting-row-desc">
                      开启后，无论选 Antigravity、Codex、CC Switch 还是自定义 API，都会自动携带你的双机建模经验、地图经验、项目进度与按需匹配的本地 {knowledge?.localSkillsCount ?? 0} 个 Skills
                    </div>
                  </div>
                  <Switch
                    checked={autoInjectExperience}
                    onChange={(v) => {
                      setAutoInjectExperience(v);
                      onSaveEngine({ autoInjectExperience: v }).catch(() => {});
                    }}
                  />
                </div>

                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  <div className="settings-knowledge-pills">
                    <button
                      type="button"
                      className={`btn btn-sm ${knowledgeSubTab === "rules" ? "btn-primary" : ""}`}
                      onClick={() => setKnowledgeSubTab("rules")}
                    >
                      规矩 ({customRules.filter((r) => r.enabled).length}/{customRules.length})
                    </button>
                    <button
                      type="button"
                      className={`btn btn-sm ${knowledgeSubTab === "modeling" ? "btn-primary" : ""}`}
                      onClick={() => setKnowledgeSubTab("modeling")}
                    >
                      角色与服饰精雕
                    </button>
                    <button
                      type="button"
                      className={`btn btn-sm ${knowledgeSubTab === "scene_prop" ? "btn-primary" : ""}`}
                      onClick={() => setKnowledgeSubTab("scene_prop")}
                    >
                      场景部件/植被
                    </button>
                    <button
                      type="button"
                      className={`btn btn-sm ${knowledgeSubTab === "map" ? "btn-primary" : ""}`}
                      onClick={() => setKnowledgeSubTab("map")}
                    >
                      地图与关卡
                    </button>
                    <button
                      type="button"
                      className={`btn btn-sm ${knowledgeSubTab === "gameplay" ? "btn-primary" : ""}`}
                      onClick={() => setKnowledgeSubTab("gameplay")}
                    >
                      玩法与安全
                    </button>
                    <button
                      type="button"
                      className={`btn btn-sm ${knowledgeSubTab === "ui_ux" ? "btn-primary" : ""}`}
                      onClick={() => setKnowledgeSubTab("ui_ux")}
                    >
                      UI/多屏交互
                    </button>
                    <button
                      type="button"
                      className={`btn btn-sm ${knowledgeSubTab === "anim_vfx" ? "btn-primary" : ""}`}
                      onClick={() => setKnowledgeSubTab("anim_vfx")}
                    >
                      骨骼动作/VFX
                    </button>
                    <button
                      type="button"
                      className={`btn btn-sm ${knowledgeSubTab === "debug_opt" ? "btn-primary" : ""}`}
                      onClick={() => setKnowledgeSubTab("debug_opt")}
                    >
                      排错/性能
                    </button>
                    <button
                      type="button"
                      className={`btn btn-sm ${knowledgeSubTab === "design_orch" ? "btn-primary" : ""}`}
                      onClick={() => setKnowledgeSubTab("design_orch")}
                    >
                      总控/归档
                    </button>
                    <button
                      type="button"
                      className={`btn btn-sm ${knowledgeSubTab === "audio_cam" ? "btn-primary" : ""}`}
                      onClick={() => setKnowledgeSubTab("audio_cam")}
                    >
                      音频/相机/手感
                    </button>
                    <button
                      type="button"
                      className={`btn btn-sm ${knowledgeSubTab === "verification" ? "btn-primary" : ""}`}
                      onClick={() => setKnowledgeSubTab("verification")}
                    >
                      验收总规
                    </button>
                    <button
                      type="button"
                      className={`btn btn-sm ${knowledgeSubTab === "user" ? "btn-primary" : ""}`}
                      onClick={() => setKnowledgeSubTab("user")}
                    >
                      个人记忆
                    </button>
                  </div>
                  {knowledgeSubTab !== "rules" && (
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      disabled={savingKnowledge}
                      onClick={handleSaveKnowledge}
                    >
                      {savingKnowledge ? <Loader2 size={12} className="spin" /> : <Save size={12} />}
                      保存经验库
                    </button>
                  )}
                </div>

                {knowledgeSubTab === "rules" ? (
                  <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                    <div className="setting-row" style={{ flexDirection: "column", alignItems: "stretch", gap: 7 }}>
                      <div style={{ display: "flex", gap: 6 }}>
                        <input
                          className="input"
                          style={{ flex: 2 }}
                          placeholder="新增规矩标题（如：禁止动主岛地形）"
                          value={newRuleTitle}
                          onChange={(e) => setNewRuleTitle(e.target.value)}
                        />
                        <select
                          className="select"
                          style={{ height: 30, fontSize: 11.5 }}
                          value={newRuleScope}
                          onChange={(e) => setNewRuleScope(e.target.value as CustomRule["scope"])}
                        >
                          <option value="always">全局生效</option>
                          <option value="micro_fast">极速微操</option>
                          <option value="character_outfit">🎭 角色与服饰精雕</option>
                          <option value="scene_prop_foliage">🏛️ 场景部件与植被</option>
                          <option value="map_level">🗺️ 地图与关卡</option>
                          <option value="gameplay_system">⚙️ 核心玩法与系统</option>
                          <option value="ui_hud">📱 UI 与多屏交互</option>
                          <option value="animation_vfx">🎞️ 骨骼动作与特效</option>
                          <option value="debug_qa_opt">🩺 排查修复与性能</option>
                          <option value="design_orchestration">📐 总控规划与归档</option>
                        </select>
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          disabled={savingRule || !newRuleTitle.trim() || !newRuleContent.trim()}
                          onClick={async () => {
                            setSavingRule(true);
                            try {
                              const res = await api.createRule({
                                title: newRuleTitle.trim(),
                                content: newRuleContent.trim(),
                                scope: newRuleScope,
                                enabled: true,
                              });
                              setCustomRules(res.rules || []);
                              setNewRuleTitle("");
                              setNewRuleContent("");
                              setStatusMsg({ ok: true, text: `已添加规矩「${res.rule.title}」，立即生效` });
                            } catch (err: any) {
                              setStatusMsg({ ok: false, text: `添加失败：${err?.message || String(err)}` });
                            } finally {
                              setSavingRule(false);
                            }
                          }}
                        >
                          {savingRule ? <Loader2 size={12} className="spin" /> : <Plus size={12} />}
                          添加规矩
                        </button>
                      </div>
                      <textarea
                        className="textarea"
                        rows={2}
                        style={{ fontSize: 11.5 }}
                        placeholder="写明 AI 必须遵守的具体约束，后续每次对话会自动按作用域注入…"
                        value={newRuleContent}
                        onChange={(e) => setNewRuleContent(e.target.value)}
                      />
                    </div>

                    <div className="rules-list">
                      {customRules.map((r) => {
                        const scopeLbl: Record<string, string> = {
                          always: "全局",
                          micro_fast: "极速微操",
                          character_outfit: "🎭 角色服饰",
                          scene_prop_foliage: "🏛️ 场景建模",
                          map_level: "🗺️ 地图关卡",
                          gameplay_system: "⚙️ 玩法系统",
                          ui_hud: "📱 UI 交互",
                          animation_vfx: "🎞️ 动作特效",
                          debug_qa_opt: "🩺 排错性能",
                          design_orchestration: "📐 总控规划",
                          modeling: "建模",
                          map: "地图",
                          scripting: "脚本",
                        };
                        return (
                          <div key={r.id} className={`rule-card ${r.enabled ? "" : "off"}`}>
                            <div className="rule-card-head">
                              <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0 }}>
                                <span style={{ fontSize: 12, fontWeight: 600, color: "var(--ink)" }}>{r.title}</span>
                                <span className="model-badge-mini">{scopeLbl[r.scope] || r.scope}</span>
                                {r.builtin && <span className="model-badge-mini">内置</span>}
                              </div>
                              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                                <Switch
                                  checked={r.enabled}
                                  onChange={async (v) => {
                                    try {
                                      const res = await api.updateRule(r.id, { enabled: v });
                                      setCustomRules(res.rules || []);
                                    } catch {}
                                  }}
                                />
                                {!r.builtin && (
                                  <button
                                    type="button"
                                    className="btn btn-ghost btn-icon sm"
                                    title="删除规矩"
                                    onClick={async () => {
                                      try {
                                        const res = await api.deleteRule(r.id);
                                        setCustomRules(res.rules || []);
                                      } catch {}
                                    }}
                                  >
                                    <Trash2 size={12} color="var(--pin)" />
                                  </button>
                                )}
                              </div>
                            </div>
                            <div className="rule-card-body">{r.content}</div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                ) : (
                  <textarea
                    className="textarea mono"
                    rows={14}
                    style={{ fontSize: 11.5, lineHeight: 1.55 }}
                    value={
                      knowledgeSubTab === "modeling"
                        ? modelingExpDraft
                        : knowledgeSubTab === "scene_prop"
                        ? scenePropExpDraft
                        : knowledgeSubTab === "map"
                        ? mapExpDraft
                        : knowledgeSubTab === "gameplay"
                        ? gameplayExpDraft
                        : knowledgeSubTab === "ui_ux"
                        ? uiUxExpDraft
                        : knowledgeSubTab === "anim_vfx"
                        ? animVfxExpDraft
                        : knowledgeSubTab === "debug_opt"
                        ? debugOptExpDraft
                        : knowledgeSubTab === "design_orch"
                        ? designOrchExpDraft
                        : knowledgeSubTab === "audio_cam"
                        ? audioCamExpDraft
                        : knowledgeSubTab === "verification"
                        ? verificationRulesDraft
                        : userMemDraft
                    }
                    onChange={(e) => {
                      if (knowledgeSubTab === "modeling") setModelingExpDraft(e.target.value);
                      else if (knowledgeSubTab === "scene_prop") setScenePropExpDraft(e.target.value);
                      else if (knowledgeSubTab === "map") setMapExpDraft(e.target.value);
                      else if (knowledgeSubTab === "gameplay") setGameplayExpDraft(e.target.value);
                      else if (knowledgeSubTab === "ui_ux") setUiUxExpDraft(e.target.value);
                      else if (knowledgeSubTab === "anim_vfx") setAnimVfxExpDraft(e.target.value);
                      else if (knowledgeSubTab === "debug_opt") setDebugOptExpDraft(e.target.value);
                      else if (knowledgeSubTab === "design_orch") setDesignOrchExpDraft(e.target.value);
                      else if (knowledgeSubTab === "audio_cam") setAudioCamExpDraft(e.target.value);
                      else if (knowledgeSubTab === "verification") setVerificationRulesDraft(e.target.value);
                      else setUserMemDraft(e.target.value);
                    }}
                  />
                )}
              </>
            )}

            {/* TAB 4: Keyboard Shortcuts */}
            {tab === "shortcuts" && (
              <div className="settings-shortcuts-grid">
                {SHORTCUTS.map((s) => (
                  <div key={s.label} className="shortcut-row">
                    <span style={{ color: "var(--ink)" }}>{s.label}</span>
                    <span className="kbd">{s.kbd}</span>
                  </div>
                ))}
              </div>
            )}
            </div>
            )}
          </div>

          <div className="settings-foot">
            <div
              key={statusMsg?.text || "idle"}
              className="settings-status-toast"
              style={{ fontSize: 11.5, color: statusMsg ? (statusMsg.ok ? "var(--green)" : "#fda4af") : "var(--ink-3)" }}
            >
              {statusMsg ? statusMsg.text : "修改后点击右侧「保存设置」即时生效"}
            </div>
            <div style={{ display: "flex", gap: 7 }}>
              <button className="btn btn-sm" onClick={requestClose}>关闭</button>
              <button className="btn btn-primary btn-sm" onClick={handleSave} disabled={saving}>
                <Save size={12} /> 保存设置
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
