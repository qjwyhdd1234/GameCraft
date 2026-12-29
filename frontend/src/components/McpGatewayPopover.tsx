import React, { useEffect, useRef, useState } from "react";
import {
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Copy,
  Globe,
  KeyRound,
  Loader2,
  Mic,
  Pencil,
  Play,
  Plug,
  Plus,
  RefreshCw,
  Search,
  Shield,
  ShieldAlert,
  Sparkles,
  Square,
  Terminal,
  Trash2,
  X,
} from "lucide-react";
import { api } from "../api";
import {
  stage2Api,
  type ExternalMcpProbeResponse,
  type ExternalMcpScope,
  type ExternalMcpServer,
  type ExternalMcpTransport,
  type ExternalMcpUpsertPayload,
} from "../apiStage2";
import type { McpGatewayStatus, VoiceAgentStatus, VoiceSafetyPolicy } from "../types";
import "./Stage2Ui.css";
import "./Stage4Panels.css";

interface KvPair {
  key: string;
  value: string;
}

interface ExternalFormState {
  isEdit: boolean;
  scope: ExternalMcpScope;
  serverId: string;
  transport: ExternalMcpTransport;
  enabled: boolean;
  allowWrites: boolean;
  timeoutSec: number;
  description: string;
  command: string;
  argsText: string;
  cwd: string;
  url: string;
  envPairs: KvPair[];
  headerPairs: KvPair[];
  preserveExistingSecrets: boolean;
  existingEnvKeys: string[];
  existingHeaderKeys: string[];
}

function emptyExternalForm(defaultScope: ExternalMcpScope): ExternalFormState {
  return {
    isEdit: false,
    scope: defaultScope,
    serverId: "",
    transport: "stdio",
    enabled: true,
    allowWrites: false,
    timeoutSec: 30,
    description: "",
    command: "",
    argsText: "",
    cwd: "",
    url: "",
    envPairs: [],
    headerPairs: [],
    preserveExistingSecrets: true,
    existingEnvKeys: [],
    existingHeaderKeys: [],
  };
}

function parseArgsText(raw: string): string[] {
  const trimmed = raw.trim();
  if (!trimmed) return [];
  if (trimmed.includes("\n")) {
    return trimmed
      .split("\n")
      .map((s) => s.trim())
      .filter(Boolean);
  }
  return trimmed.split(/\s+/).filter(Boolean);
}

function pairsToRecord(pairs: KvPair[]): Record<string, string> {
  const out: Record<string, string> = {};
  for (const p of pairs) {
    const k = p.key.trim();
    if (!k) continue;
    out[k] = p.value;
  }
  return out;
}

function scopeLabel(source: string): string {
  if (source === "project") return "工程级";
  if (source === "global") return "全局";
  return source === "ctx" ? "CTX" : source;
}

interface Props {
  status: McpGatewayStatus | null;
  voiceStatus?: VoiceAgentStatus | null;
  initialTab?: "gemini" | "voice" | "external";
  projectId?: string;
  open: boolean;
  placement?: "bottom" | "top" | "island";
  hideTrigger?: boolean;
  onToggle: () => void;
  onClose: () => void;
  onStatusChange: (next: McpGatewayStatus) => void;
  onVoiceStatusChange?: (next: VoiceAgentStatus) => void;
  onToast: (msg: string) => void;
}

export const McpGatewayPopover: React.FC<Props> = ({
  status,
  voiceStatus,
  initialTab = "gemini",
  projectId,
  open,
  placement = "bottom",
  hideTrigger = false,
  onToggle,
  onClose,
  onStatusChange,
  onVoiceStatusChange,
  onToast,
}) => {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const [activeTab, setActiveTab] = useState<"gemini" | "voice" | "external">(initialTab);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [copiedVoiceKey, setCopiedVoiceKey] = useState<string>("");
  const [voiceDemoBusy, setVoiceDemoBusy] = useState(false);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [showNamedCfg, setShowNamedCfg] = useState(false);
  const [namedOrigin, setNamedOrigin] = useState("");
  const [namedToken, setNamedToken] = useState("");

  // External MCP state
  const [extServers, setExtServers] = useState<ExternalMcpServer[]>([]);
  const [extLoading, setExtLoading] = useState(false);
  const [extError, setExtError] = useState("");
  const [extBusyId, setExtBusyId] = useState("");
  const [extWriteWarnId, setExtWriteWarnId] = useState<string | null>(null);
  const [extProbeMap, setExtProbeMap] = useState<Record<string, ExternalMcpProbeResponse>>({});
  const [extProbeLoadingId, setExtProbeLoadingId] = useState("");
  const [extForm, setExtForm] = useState<ExternalFormState | null>(null);
  const [extFormError, setExtFormError] = useState("");
  const [extSaving, setExtSaving] = useState(false);
  const extSeqRef = useRef(0);

  useEffect(() => {
    if (open) setActiveTab(initialTab);
  }, [open, initialTab]);

  const onVoiceStatusChangeRef = useRef(onVoiceStatusChange);
  onVoiceStatusChangeRef.current = onVoiceStatusChange;

  useEffect(() => {
    if (!open || activeTab !== "voice") return;
    api
      .getVoiceAgentStatus()
      .then((st) => onVoiceStatusChangeRef.current?.(st))
      .catch(() => {});
  }, [open, activeTab]);

  const loadExtServers = async () => {
    const seq = ++extSeqRef.current;
    setExtLoading(true);
    setExtError("");
    try {
      const res = await stage2Api.getMcpServers(projectId);
      if (extSeqRef.current !== seq) return;
      if (res && res.ok !== false) {
        setExtServers(Array.isArray(res.servers) ? res.servers : []);
      } else {
        setExtError(res?.error || "外部 MCP 列表暂不可用");
      }
    } catch (e: any) {
      if (extSeqRef.current !== seq) return;
      setExtError(e?.message ? `加载外部 MCP 失败：${e.message}` : "加载外部 MCP 失败");
    } finally {
      if (extSeqRef.current === seq) setExtLoading(false);
    }
  };

  useEffect(() => {
    if (!open || activeTab !== "external") return;
    loadExtServers();
    return () => {
      extSeqRef.current += 1;
    };
  }, [open, activeTab, projectId]);

  const buildTogglePayload = (
    srv: ExternalMcpServer,
    patch: { enabled?: boolean; allowWrites?: boolean }
  ): ExternalMcpUpsertPayload => {
    const scope: ExternalMcpScope = srv.source === "global" ? "global" : "project";
    const base: ExternalMcpUpsertPayload = {
      project_id: projectId,
      scope,
      serverId: srv.serverId,
      transport: srv.transport,
      enabled: patch.enabled ?? srv.enabled,
      allowWrites: patch.allowWrites ?? srv.allowWrites,
      timeoutSec: srv.timeoutSec,
      description: srv.description,
      preserveExistingSecrets: true,
    };
    if (srv.transport === "stdio") {
      base.command = srv.command || "";
      base.args = srv.args || [];
      if (srv.cwd) base.cwd = srv.cwd;
    } else {
      base.url = srv.url || "";
    }
    return base;
  };

  const handleExtToggleEnabled = async (srv: ExternalMcpServer) => {
    setExtBusyId(srv.serverId);
    try {
      const res = await stage2Api.upsertMcpServer(
        buildTogglePayload(srv, { enabled: !srv.enabled })
      );
      if (!res || res.ok === false) {
        onToast(`切换启用状态失败：${res?.error || "操作被拒绝"}`);
        return;
      }
      onToast(`${srv.serverId} 已${srv.enabled ? "停用" : "启用"}`);
      await loadExtServers();
    } catch (e: any) {
      onToast(`切换启用状态失败：${e?.message || String(e)}`);
    } finally {
      setExtBusyId("");
    }
  };

  const handleExtToggleWrites = async (srv: ExternalMcpServer) => {
    const nextAllow = !srv.allowWrites;
    setExtBusyId(srv.serverId);
    try {
      const res = await stage2Api.upsertMcpServer(
        buildTogglePayload(srv, { allowWrites: nextAllow })
      );
      if (!res || res.ok === false) {
        onToast(`切换写入权限失败：${res?.error || "操作被拒绝"}`);
        return;
      }
      if (nextAllow) {
        setExtWriteWarnId(srv.serverId);
        onToast(`已为 ${srv.serverId} 开启写入权限，请确认仅信任该外部服务`);
      } else {
        if (extWriteWarnId === srv.serverId) setExtWriteWarnId(null);
        onToast(`已将 ${srv.serverId} 设为只读模式`);
      }
      await loadExtServers();
    } catch (e: any) {
      onToast(`切换写入权限失败：${e?.message || String(e)}`);
    } finally {
      setExtBusyId("");
    }
  };

  const handleExtDelete = async (srv: ExternalMcpServer) => {
    const scope: ExternalMcpScope = srv.source === "global" ? "global" : "project";
    setExtBusyId(srv.serverId);
    try {
      const res = await stage2Api.deleteMcpServer(srv.serverId, scope, projectId);
      if (!res || res.ok === false) {
        onToast(`删除失败：${res?.error || res?.code || "删除未成功"}`);
        return;
      }
      setExtProbeMap((prev) => {
        const next = { ...prev };
        delete next[srv.serverId];
        return next;
      });
      onToast(`已删除外部 MCP：${srv.serverId}`);
      await loadExtServers();
    } catch (e: any) {
      onToast(`删除失败：${e?.message || String(e)}`);
    } finally {
      setExtBusyId("");
    }
  };

  const handleExtProbe = async (srv: ExternalMcpServer) => {
    setExtProbeLoadingId(srv.serverId);
    try {
      const res = await stage2Api.probeMcpServerTools(srv.serverId, {
        project_id: projectId,
        refresh: true,
      });
      setExtProbeMap((prev) => ({ ...prev, [srv.serverId]: res }));
      if (res?.ok) {
        onToast(`已探测到 ${res.tools?.length || 0} 个工具`);
      } else {
        onToast(`探测失败：${res?.error || "无法获取工具列表"}`);
      }
    } catch (e: any) {
      const errMsg = e?.message || String(e);
      setExtProbeMap((prev) => ({
        ...prev,
        [srv.serverId]: { ok: false, serverId: srv.serverId, error: errMsg },
      }));
      onToast(`探测失败：${errMsg}`);
    } finally {
      setExtProbeLoadingId("");
    }
  };

  const openExtEditForm = (srv: ExternalMcpServer) => {
    setExtFormError("");
    setExtForm({
      isEdit: true,
      scope: srv.source === "global" ? "global" : "project",
      serverId: srv.serverId,
      transport: srv.transport,
      enabled: srv.enabled,
      allowWrites: srv.allowWrites,
      timeoutSec: srv.timeoutSec || 30,
      description: srv.description || "",
      command: srv.command || "",
      argsText: (srv.args || []).join(" "),
      cwd: srv.cwd || "",
      url: srv.url || "",
      envPairs: (srv.envKeys || []).map((k) => ({ key: k, value: "" })),
      headerPairs: (srv.headerKeys || []).map((k) => ({ key: k, value: "" })),
      preserveExistingSecrets: true,
      existingEnvKeys: srv.envKeys || [],
      existingHeaderKeys: srv.headerKeys || [],
    });
  };

  const handleExtSaveForm = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!extForm) return;
    const serverId = extForm.serverId.trim();
    if (!serverId) {
      setExtFormError("请填写服务 ID");
      return;
    }
    if (extForm.transport === "stdio" && !extForm.command.trim()) {
      setExtFormError("stdio 服务必须填写启动命令 command");
      return;
    }
    if (extForm.transport === "http" && !extForm.url.trim()) {
      setExtFormError("HTTP 服务必须填写端点 URL");
      return;
    }
    const payload: ExternalMcpUpsertPayload = {
      project_id: extForm.scope === "project" ? projectId : undefined,
      scope: extForm.scope,
      serverId,
      transport: extForm.transport,
      enabled: extForm.enabled,
      allowWrites: extForm.allowWrites,
      timeoutSec: Number(extForm.timeoutSec) || 30,
      description: extForm.description.trim() || undefined,
      preserveExistingSecrets: extForm.isEdit ? extForm.preserveExistingSecrets : true,
    };
    if (extForm.transport === "stdio") {
      payload.command = extForm.command.trim();
      payload.args = parseArgsText(extForm.argsText);
      if (extForm.cwd.trim()) payload.cwd = extForm.cwd.trim();
      const envObj = pairsToRecord(extForm.envPairs);
      if (Object.keys(envObj).length > 0) payload.env = envObj;
    } else {
      payload.url = extForm.url.trim();
      const headersObj = pairsToRecord(extForm.headerPairs);
      if (Object.keys(headersObj).length > 0) payload.headers = headersObj;
    }
    setExtSaving(true);
    setExtFormError("");
    try {
      const res = await stage2Api.upsertMcpServer(payload);
      if (!res || res.ok === false) {
        setExtFormError(res?.error || res?.code || "保存配置失败");
        return;
      }
      setExtForm(null);
      onToast(`已保存外部 MCP：${serverId}`);
      await loadExtServers();
    } catch (err: any) {
      setExtFormError(err?.message || "保存配置失败");
    } finally {
      setExtSaving(false);
    }
  };

  useEffect(() => {
    if (status?.namedTunnelOrigin) setNamedOrigin(status.namedTunnelOrigin);
  }, [status?.namedTunnelOrigin]);

  useEffect(() => {
    if (!open) return;
    const onDocDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) onClose();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("mousedown", onDocDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDocDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open, onClose]);

  const running = Boolean(status?.running);
  const tunnelReady = Boolean(status?.tunnel?.running && status?.tunnel?.origin);
  const keepAlive = status?.keepTunnelAlive !== false;
  const hasHandshake = Boolean(
    (status?.recentHttp || []).some(
      (h) => h.method === "POST" && h.path === "/mcp" && (h.status === 200 || h.status === 202)
    )
  );
  const isConnected = Boolean(
    (status?.recentCalls?.length || 0) > 0 ||
      (status?.oauthTokensCount || 0) > 0 ||
      hasHandshake
  );
  const pendingCount = status?.pendingApprovals?.length || 0;
  const activeUrl = status?.publicEndpointUrl || status?.localEndpointUrl || "";

  const handleCopyUrl = () => {
    if (!activeUrl) return;
    navigator.clipboard?.writeText(activeUrl).catch(() => {});
    setCopied(true);
    setTimeout(() => setCopied(false), 1600);
    onToast(
      tunnelReady
        ? "已复制 MCP 地址！粘贴到 Gemini 网页的 MCP 连接器即可，以后开关 GameCraft 自动保活免重连"
        : "已复制本地回环 MCP 地址"
    );
  };

  const handleStart = async (withTunnel: boolean) => {
    setBusy(true);
    try {
      const next = await api.startMcpGateway({
        withTunnel,
        tunnelMode: withTunnel ? (status?.hasNamedTunnelToken ? "named" : "quick") : "none",
      });
      onStatusChange(next);
      if (withTunnel && next.publicEndpointUrl) {
        navigator.clipboard?.writeText(next.publicEndpointUrl).catch(() => {});
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1800);
        onToast("常驻 MCP 已开启并自动复制地址！粘进 Gemini 一次即可，以后重启自动保持连接");
      } else {
        onToast(`内置 MCP 已在本机 127.0.0.1:${next.port} 启动`);
      }
    } catch (e: any) {
      onToast(`启动内置 MCP 失败：${e?.message || String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleStop = async () => {
    setBusy(true);
    try {
      const next = await api.stopMcpGateway();
      onStatusChange(next);
      onToast("已彻底停止内置 MCP 网关与后台隧道");
    } catch (e: any) {
      onToast(`关闭失败：${e?.message || String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleApprove = async (id: string, approved: boolean) => {
    try {
      const res = await api.approveMcpRequest(id, approved);
      onStatusChange(res.gateway);
      onToast(approved ? "已放行该次 Gemini 网页操作" : "已拒绝该次操作");
    } catch (e: any) {
      onToast(`审批失败：${e?.message || String(e)}`);
    }
  };

  const copyVoiceSnippet = (key: string, text: string, okMsg: string) => {
    if (!text) return;
    navigator.clipboard?.writeText(text).catch(() => {});
    setCopiedVoiceKey(key);
    window.setTimeout(() => setCopiedVoiceKey(""), 1600);
    onToast(okMsg);
  };

  const handleSetVoicePolicy = async (pol: VoiceSafetyPolicy) => {
    try {
      const next = await api.setVoicePolicy(pol);
      onVoiceStatusChange?.(next);
      onToast(
        pol === "copilot_safe"
          ? "已切到「协作保护」：写入需语音/点击确认，且写前自动备份"
          : pol === "copilot_auto"
          ? "已切到「全速共驾」：自动执行并强制写前备份，喊撤回秒退"
          : "已切到「严格审批」：所有写入均需点击灵动岛放行"
      );
    } catch (e: any) {
      onToast(`切换策略失败：${e?.message || String(e)}`);
    }
  };

  const handleTryVoiceProposalDemo = async () => {
    setVoiceDemoBusy(true);
    try {
      await api.callVoiceTool(
        "gamecraft_voice_explore_intent",
        { utterance: "感觉当前画面有点干，想更有宫崎骏梦幻通透感" },
        "语音模拟演示"
      );
      const st = await api.getVoiceAgentStatus();
      onVoiceStatusChange?.(st);
      onClose();
      onToast("已在右侧底部弹出 A/B/C 透明玻璃方案台，点「实机试看」可秒切 Studio 光影");
    } catch (e: any) {
      onToast(`演示触发失败：${e?.message || String(e)}`);
    } finally {
      setVoiceDemoBusy(false);
    }
  };

  const handleSaveNamed = async () => {
    setBusy(true);
    try {
      const patch: Record<string, any> = {
        namedTunnelOrigin: namedOrigin.trim(),
        tunnelMode: namedOrigin.trim() ? "named" : "quick",
      };
      if (namedToken.trim()) patch.namedTunnelToken = namedToken.trim();
      const next = await api.updateMcpGatewaySettings(patch);
      onStatusChange(next);
      setNamedToken("");
      setShowNamedCfg(false);
      onToast("已保存固定域名隧道配置（重启隧道后生效，连重启电脑也不换地址）");
    } catch (e: any) {
      onToast(`保存失败：${e?.message || String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const pillLabel =
    pendingCount > 0
      ? `MCP 待审批 (${pendingCount})`
      : isConnected && tunnelReady
      ? "MCP · 已连接"
      : tunnelReady
      ? keepAlive
        ? "MCP · 常驻中"
        : "MCP · 就绪"
      : running
      ? `MCP :${status?.port}`
      : "内置 MCP";

  const isTop = placement === "top";
  const isIsland = placement === "island";
  return (
    <div className="sb-pop-anchor" ref={wrapRef} style={{ position: "relative" }}>
      {!hideTrigger && (
        <button
          type="button"
          className={`${isTop ? "tb-dot-btn" : "sb-item"} ${tunnelReady ? "online" : ""} ${pendingCount > 0 ? "warn" : ""}`}
          onClick={onToggle}
          title={`${pillLabel} · GameCraft 内置常驻 MCP（关闭 GameCraft 自动保活免重连）`}
        >
          <span
            className={`sb-dot ${pendingCount > 0 ? "warn" : tunnelReady ? "online" : running ? "online" : ""}`}
          />
          {!isTop && <Globe size={11} />}
          <span>{isTop ? (pendingCount > 0 ? `MCP (${pendingCount})` : "MCP") : pillLabel}</span>
        </button>
      )}

      {open && (
        <div
          className={`popover-panel mcp-gw-pop ${isIsland ? "island-center" : ""}`}
          style={
            isIsland
              ? {
                  position: "fixed",
                  top: 48,
                  left: "50%",
                  transform: "translateX(-50%)",
                  width: activeTab === "external" ? 428 : 392,
                  maxWidth: "94vw",
                  maxHeight: "76vh",
                  overflowY: "auto",
                  zIndex: 120,
                }
              : isTop
              ? {
                  position: "fixed",
                  top: 46,
                  right: 16,
                  width: activeTab === "external" ? 420 : 376,
                  maxWidth: "94vw",
                  maxHeight: "76vh",
                  overflowY: "auto",
                  zIndex: 120,
                }
              : {
                  position: "fixed",
                  bottom: 30,
                  left: 16,
                  width: activeTab === "external" ? 420 : 376,
                  maxWidth: "94vw",
                  maxHeight: "76vh",
                  overflowY: "auto",
                  zIndex: 90,
                }
          }
        >
          <div className="pop-head">
            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
              {activeTab === "voice" ? (
                <Mic size={13} color={voiceStatus?.externalVoiceActive ? "var(--green)" : "var(--accent)"} />
              ) : activeTab === "external" ? (
                <Plug size={13} color="var(--accent)" />
              ) : (
                <Globe size={13} color={tunnelReady ? "var(--green)" : "var(--accent)"} />
              )}
              <strong>
                {activeTab === "voice"
                  ? "AI 语音直控接口"
                  : activeTab === "external"
                  ? "外部 MCP 管理"
                  : "内置 MCP 连接"}
              </strong>
              {activeTab === "gemini" && tunnelReady && (
                <span
                  className="pill-mini"
                  style={{ color: "var(--green)", borderColor: "rgba(34,197,94,0.35)" }}
                >
                  {isConnected
                    ? keepAlive
                      ? "已连接 · 常驻"
                      : "已连接"
                    : keepAlive
                    ? "常驻保活"
                    : "在线"}
                </span>
              )}
              {activeTab === "voice" && (
                <span
                  className="pill-mini"
                  style={{
                    color: voiceStatus?.externalVoiceActive ? "var(--green)" : "var(--accent)",
                    borderColor: voiceStatus?.externalVoiceActive
                      ? "rgba(34,197,94,0.35)"
                      : "rgba(99,102,241,0.32)",
                  }}
                >
                  {voiceStatus?.externalVoiceActive
                    ? `协作中 · ${voiceStatus.primaryClientName}`
                    : "9 原语就绪"}
                </span>
              )}
            </div>
            <button type="button" className="btn btn-ghost btn-icon sm" onClick={onClose}>
              <X size={13} />
            </button>
          </div>

          <div className="mcp-seg-tabs mcp-seg-tabs-3" role="tablist">
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "gemini"}
              className={activeTab === "gemini" ? "active" : ""}
              onClick={() => setActiveTab("gemini")}
            >
              <Globe size={11} />
              <span>Gemini 网页 MCP</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "voice"}
              className={activeTab === "voice" ? "active" : ""}
              onClick={() => setActiveTab("voice")}
            >
              <Mic size={11} />
              <span>语音智能体直控</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "external"}
              className={activeTab === "external" ? "active" : ""}
              onClick={() => setActiveTab("external")}
            >
              <Plug size={11} />
              <span>外部 MCP</span>
            </button>
          </div>

          {activeTab === "external" ? (
            <div className="s2-mcp-pane" data-testid="mcp-external-pane">
              <div className="s2-mcp-toolbar">
                <span className="s2-mcp-toolbar-title">
                  已配置服务 ({extServers.length})
                </span>
                <div style={{ display: "flex", alignItems: "center", gap: 5 }}>
                  <button
                    type="button"
                    className="btn btn-primary btn-xs"
                    data-testid="mcp-ext-add-btn"
                    onClick={() => {
                      setExtFormError("");
                      setExtForm(emptyExternalForm(projectId ? "project" : "global"));
                    }}
                  >
                    <Plus size={10} /> 新增服务
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost btn-icon sm"
                    onClick={loadExtServers}
                    disabled={extLoading}
                    title="刷新外部 MCP 列表"
                  >
                    <RefreshCw size={11} className={extLoading ? "spin" : ""} />
                  </button>
                </div>
              </div>

              <div className="s4-mcp-presets" data-testid="mcp-ext-presets">
                <span className="s4-mcp-presets-label">快捷预设</span>
                <button
                  type="button"
                  className="s4-mcp-preset-btn"
                  data-testid="mcp-ext-preset-godot"
                  onClick={() => {
                    setExtFormError("");
                    setExtForm({
                      ...emptyExternalForm("project"),
                      serverId: "godot-mcp",
                      scope: "project",
                      transport: "stdio",
                      command: "npx",
                      argsText: "-y godot-mcp",
                      allowWrites: false,
                      description: "连接运行中的 Godot 4 编辑器实时场景树（默认只读，可与内置 Godot 4 底座互补）",
                    });
                  }}
                >
                  Godot 4 MCP
                </button>
                <button
                  type="button"
                  className="s4-mcp-preset-btn"
                  data-testid="mcp-ext-preset-image"
                  onClick={() => {
                    setExtFormError("");
                    setExtForm({
                      ...emptyExternalForm("project"),
                      serverId: "image-gen-mcp",
                      scope: "project",
                      transport: "http",
                      url: "http://127.0.0.1:8788/mcp",
                      allowWrites: false,
                      description: "外部 AI 生图（如 Nano Banana / ComfyUI MCP），落盘后自动衔接 sprite2d 后处理",
                    });
                  }}
                >
                  外部生图 MCP
                </button>
                <button
                  type="button"
                  className="s4-mcp-preset-btn clear"
                  data-testid="mcp-ext-preset-clear"
                  onClick={() => {
                    setExtFormError("");
                    setExtForm(emptyExternalForm(projectId ? "project" : "global"));
                  }}
                >
                  自定义清空
                </button>
              </div>

              {extForm && (
                <form
                  className="s2-mcp-form"
                  onSubmit={handleExtSaveForm}
                  data-testid="mcp-ext-form"
                >
                  <div className="s2-form-title">
                    {extForm.isEdit ? `编辑服务 · ${extForm.serverId}` : "新增外部 MCP 服务"}
                  </div>
                  <div className="s2-mcp-form-row">
                    <div className="s2-mcp-field">
                      <label htmlFor="ext-mcp-scope">作用域</label>
                      <select
                        id="ext-mcp-scope"
                        className="s2-status-select"
                        style={{ height: 26, width: "100%" }}
                        value={extForm.scope}
                        disabled={extForm.isEdit}
                        onChange={(e) =>
                          setExtForm({ ...extForm, scope: e.target.value as ExternalMcpScope })
                        }
                      >
                        <option value="project">工程级 (project)</option>
                        <option value="global">全局 (global)</option>
                      </select>
                    </div>
                    <div className="s2-mcp-field">
                      <label htmlFor="ext-mcp-transport">传输类型</label>
                      <select
                        id="ext-mcp-transport"
                        className="s2-status-select"
                        style={{ height: 26, width: "100%" }}
                        value={extForm.transport}
                        onChange={(e) =>
                          setExtForm({
                            ...extForm,
                            transport: e.target.value as ExternalMcpTransport,
                          })
                        }
                      >
                        <option value="stdio">stdio</option>
                        <option value="http">http</option>
                      </select>
                    </div>
                  </div>

                  <div className="s2-mcp-field">
                    <label htmlFor="ext-mcp-id">服务 ID</label>
                    <input
                      id="ext-mcp-id"
                      className="input mono"
                      style={{ height: 26, fontSize: 11 }}
                      placeholder="例如 blender-mcp / docs-search"
                      value={extForm.serverId}
                      disabled={extForm.isEdit}
                      onChange={(e) => setExtForm({ ...extForm, serverId: e.target.value })}
                    />
                  </div>

                  {extForm.transport === "stdio" ? (
                    <>
                      <div className="s2-mcp-field">
                        <label htmlFor="ext-mcp-cmd">启动命令 (command)</label>
                        <input
                          id="ext-mcp-cmd"
                          className="input mono"
                          style={{ height: 26, fontSize: 11 }}
                          placeholder="例如 npx 或 uvx"
                          value={extForm.command}
                          onChange={(e) => setExtForm({ ...extForm, command: e.target.value })}
                        />
                      </div>
                      <div className="s2-mcp-field">
                        <label htmlFor="ext-mcp-args">参数 (args，空格或换行分隔)</label>
                        <input
                          id="ext-mcp-args"
                          className="input mono"
                          style={{ height: 26, fontSize: 11 }}
                          placeholder="例如 -y @modelcontextprotocol/server-filesystem ."
                          value={extForm.argsText}
                          onChange={(e) => setExtForm({ ...extForm, argsText: e.target.value })}
                        />
                      </div>
                      <div className="s2-mcp-field">
                        <label htmlFor="ext-mcp-cwd">工作目录 cwd（可选）</label>
                        <input
                          id="ext-mcp-cwd"
                          className="input mono"
                          style={{ height: 26, fontSize: 11 }}
                          placeholder="留空默认工程根目录"
                          value={extForm.cwd}
                          onChange={(e) => setExtForm({ ...extForm, cwd: e.target.value })}
                        />
                      </div>
                      <div className="s2-mcp-field">
                        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                          <label>环境变量 env（仅写入，留空保留旧密钥）</label>
                          <button
                            type="button"
                            className="btn btn-ghost btn-xs"
                            onClick={() =>
                              setExtForm({
                                ...extForm,
                                envPairs: [...extForm.envPairs, { key: "", value: "" }],
                              })
                            }
                          >
                            <Plus size={9} /> 添加键
                          </button>
                        </div>
                        {extForm.envPairs.map((pair, idx) => (
                          <div key={idx} className="s2-mcp-kv-row">
                            <input
                              className="input mono"
                              style={{ height: 24, fontSize: 10.5 }}
                              placeholder="KEY"
                              value={pair.key}
                              onChange={(e) => {
                                const next = [...extForm.envPairs];
                                next[idx] = { ...next[idx], key: e.target.value };
                                setExtForm({ ...extForm, envPairs: next });
                              }}
                            />
                            <input
                              className="input mono"
                              type="password"
                              style={{ height: 24, fontSize: 10.5 }}
                              placeholder={
                                extForm.existingEnvKeys.includes(pair.key)
                                  ? "留空保持原值"
                                  : "VALUE"
                              }
                              value={pair.value}
                              onChange={(e) => {
                                const next = [...extForm.envPairs];
                                next[idx] = { ...next[idx], value: e.target.value };
                                setExtForm({ ...extForm, envPairs: next });
                              }}
                            />
                            <button
                              type="button"
                              className="btn btn-ghost btn-icon sm"
                              onClick={() =>
                                setExtForm({
                                  ...extForm,
                                  envPairs: extForm.envPairs.filter((_, i) => i !== idx),
                                })
                              }
                              title="移除该行"
                            >
                              <X size={10} />
                            </button>
                          </div>
                        ))}
                      </div>
                    </>
                  ) : (
                    <>
                      <div className="s2-mcp-field">
                        <label htmlFor="ext-mcp-url">端点 URL</label>
                        <input
                          id="ext-mcp-url"
                          className="input mono"
                          style={{ height: 26, fontSize: 11 }}
                          placeholder="https://example.com/mcp"
                          value={extForm.url}
                          onChange={(e) => setExtForm({ ...extForm, url: e.target.value })}
                        />
                      </div>
                      <div className="s2-mcp-field">
                        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                          <label>请求头 headers（仅写入，留空保留旧密钥）</label>
                          <button
                            type="button"
                            className="btn btn-ghost btn-xs"
                            onClick={() =>
                              setExtForm({
                                ...extForm,
                                headerPairs: [...extForm.headerPairs, { key: "", value: "" }],
                              })
                            }
                          >
                            <Plus size={9} /> 添加键
                          </button>
                        </div>
                        {extForm.headerPairs.map((pair, idx) => (
                          <div key={idx} className="s2-mcp-kv-row">
                            <input
                              className="input mono"
                              style={{ height: 24, fontSize: 10.5 }}
                              placeholder="Authorization"
                              value={pair.key}
                              onChange={(e) => {
                                const next = [...extForm.headerPairs];
                                next[idx] = { ...next[idx], key: e.target.value };
                                setExtForm({ ...extForm, headerPairs: next });
                              }}
                            />
                            <input
                              className="input mono"
                              type="password"
                              style={{ height: 24, fontSize: 10.5 }}
                              placeholder={
                                extForm.existingHeaderKeys.includes(pair.key)
                                  ? "留空保持原值"
                                  : "Bearer ..."
                              }
                              value={pair.value}
                              onChange={(e) => {
                                const next = [...extForm.headerPairs];
                                next[idx] = { ...next[idx], value: e.target.value };
                                setExtForm({ ...extForm, headerPairs: next });
                              }}
                            />
                            <button
                              type="button"
                              className="btn btn-ghost btn-icon sm"
                              onClick={() =>
                                setExtForm({
                                  ...extForm,
                                  headerPairs: extForm.headerPairs.filter((_, i) => i !== idx),
                                })
                              }
                              title="移除该行"
                            >
                              <X size={10} />
                            </button>
                          </div>
                        ))}
                      </div>
                    </>
                  )}

                  <div className="s2-mcp-form-row">
                    <div className="s2-mcp-field">
                      <label htmlFor="ext-mcp-timeout">超时 (秒)</label>
                      <input
                        id="ext-mcp-timeout"
                        type="number"
                        min={5}
                        max={300}
                        className="input mono"
                        style={{ height: 26, fontSize: 11 }}
                        value={extForm.timeoutSec}
                        onChange={(e) =>
                          setExtForm({ ...extForm, timeoutSec: Number(e.target.value) || 30 })
                        }
                      />
                    </div>
                    <div className="s2-mcp-field">
                      <label htmlFor="ext-mcp-desc">说明（可选）</label>
                      <input
                        id="ext-mcp-desc"
                        className="input"
                        style={{ height: 26, fontSize: 11 }}
                        placeholder="用途简介"
                        value={extForm.description}
                        onChange={(e) => setExtForm({ ...extForm, description: e.target.value })}
                      />
                    </div>
                  </div>

                  <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                    <label className="s2-mcp-check">
                      <input
                        type="checkbox"
                        checked={extForm.allowWrites}
                        onChange={(e) => setExtForm({ ...extForm, allowWrites: e.target.checked })}
                      />
                      <span>允许写入操作（allowWrites）</span>
                    </label>
                    {extForm.isEdit && (
                      <label className="s2-mcp-check">
                        <input
                          type="checkbox"
                          checked={extForm.preserveExistingSecrets}
                          onChange={(e) =>
                            setExtForm({ ...extForm, preserveExistingSecrets: e.target.checked })
                          }
                        />
                        <span>保留已有密钥（留空字段不覆盖）</span>
                      </label>
                    )}
                  </div>

                  {extForm.allowWrites && (
                    <div className="s2-mcp-warn">
                      <ShieldAlert size={12} style={{ flexShrink: 0, marginTop: 1 }} />
                      <span>安全提示：开启写入后该外部 MCP 服务可能修改文件或外部资源，请仅对可信服务开启。</span>
                    </div>
                  )}

                  {extFormError && <div className="s2-ledger-err">{extFormError}</div>}

                  <div className="s2-form-actions">
                    <button
                      type="button"
                      className="btn btn-ghost btn-xs"
                      onClick={() => setExtForm(null)}
                    >
                      取消
                    </button>
                    <button
                      type="submit"
                      className="btn btn-primary btn-xs"
                      disabled={extSaving}
                      data-testid="mcp-ext-save-btn"
                    >
                      {extSaving ? <Loader2 size={10} className="spin" /> : <Check size={10} />}
                      保存配置
                    </button>
                  </div>
                </form>
              )}

              {extError ? (
                <div className="s2-ledger-err" data-testid="mcp-ext-error">
                  <span>{extError}</span>
                  <button type="button" className="btn btn-ghost btn-xs" onClick={loadExtServers}>
                    重试
                  </button>
                </div>
              ) : extLoading && extServers.length === 0 ? (
                <div className="s2-ledger-empty">正在读取外部 MCP 配置…</div>
              ) : extServers.length === 0 ? (
                <div className="s2-ledger-empty">
                  暂未配置外部 MCP Server。点击「新增服务」接入 stdio 或 HTTP 工具服务。
                </div>
              ) : (
                <div className="s2-mcp-list" data-testid="mcp-ext-list">
                  {extServers.map((srv) => {
                    const isBusy = extBusyId === srv.serverId;
                    const isProbing = extProbeLoadingId === srv.serverId;
                    const probeRes = extProbeMap[srv.serverId];
                    const endpointText =
                      srv.transport === "stdio"
                        ? [srv.command, ...(srv.args || [])].filter(Boolean).join(" ")
                        : srv.url || "";
                    const keyNames = [...(srv.envKeys || []), ...(srv.headerKeys || [])];
                    return (
                      <div
                        key={`${srv.source}:${srv.serverId}`}
                        className={`s2-mcp-card${srv.enabled ? "" : " disabled"}`}
                        data-testid={`mcp-ext-card-${srv.serverId}`}
                      >
                        <div className="s2-mcp-card-head">
                          <span className="s2-mcp-id mono">{srv.serverId}</span>
                          <span className="s2-badge s2-mcp-badge-scope">
                            {scopeLabel(srv.source)}
                          </span>
                          <span className="s2-badge mono">
                            {srv.transport === "http" ? "HTTP" : "stdio"}
                          </span>
                          <span
                            className={`s2-badge ${
                              srv.allowWrites ? "s2-mcp-badge-write" : "s2-mcp-badge-ro"
                            }`}
                          >
                            {srv.allowWrites ? "允许写入" : "只读"}
                          </span>
                          {srv.hasSecrets && (
                            <span className="s2-badge s2-mcp-badge-secret">
                              <KeyRound size={9} /> 密钥已配置
                            </span>
                          )}
                        </div>

                        {endpointText && (
                          <div className="s2-mcp-endpoint mono">{endpointText}</div>
                        )}
                        {srv.description && (
                          <div className="s2-mcp-desc">{srv.description}</div>
                        )}
                        {keyNames.length > 0 && (
                          <div className="s2-mcp-desc mono">
                            键名：{keyNames.join(", ")}
                          </div>
                        )}

                        {(srv.allowWrites || extWriteWarnId === srv.serverId) && (
                          <div className="s2-mcp-warn" data-testid={`mcp-ext-warn-${srv.serverId}`}>
                            <ShieldAlert size={11} style={{ flexShrink: 0, marginTop: 1 }} />
                            <span>该服务已开启写入权限，调用工具可能修改本地或远端状态。</span>
                          </div>
                        )}

                        <div className="s2-mcp-card-actions">
                          <button
                            type="button"
                            className={`btn btn-xs ${srv.enabled ? "btn-primary" : "btn-ghost"}`}
                            disabled={isBusy}
                            onClick={() => handleExtToggleEnabled(srv)}
                            data-testid={`mcp-ext-toggle-enabled-${srv.serverId}`}
                          >
                            {srv.enabled ? "已启用" : "已停用"}
                          </button>
                          <button
                            type="button"
                            className="btn btn-xs"
                            disabled={isBusy}
                            onClick={() => handleExtToggleWrites(srv)}
                            data-testid={`mcp-ext-toggle-write-${srv.serverId}`}
                          >
                            {srv.allowWrites ? "切回只读" : "允许写入"}
                          </button>
                          <button
                            type="button"
                            className="btn btn-xs"
                            disabled={isProbing}
                            onClick={() => handleExtProbe(srv)}
                            data-testid={`mcp-ext-probe-${srv.serverId}`}
                          >
                            {isProbing ? (
                              <Loader2 size={10} className="spin" />
                            ) : (
                              <Search size={10} />
                            )}
                            探测工具
                          </button>
                          <button
                            type="button"
                            className="btn btn-ghost btn-xs"
                            disabled={isBusy}
                            onClick={() => openExtEditForm(srv)}
                            data-testid={`mcp-ext-edit-${srv.serverId}`}
                          >
                            <Pencil size={10} /> 编辑
                          </button>
                          <button
                            type="button"
                            className="btn btn-danger-ghost btn-xs"
                            disabled={isBusy}
                            onClick={() => handleExtDelete(srv)}
                            data-testid={`mcp-ext-delete-${srv.serverId}`}
                          >
                            <Trash2 size={10} /> 删除
                          </button>
                        </div>

                        {probeRes && (
                          <div
                            className="s2-mcp-tools-box"
                            data-testid={`mcp-ext-tools-${srv.serverId}`}
                          >
                            {!probeRes.ok ? (
                              <div className="s2-ledger-err" style={{ border: "none", padding: 4 }}>
                                探测失败：{probeRes.error || "未知错误"}
                              </div>
                            ) : !probeRes.tools || probeRes.tools.length === 0 ? (
                              <div className="s2-mcp-tool-desc">未发现可用工具。</div>
                            ) : (
                              probeRes.tools.map((tool) => {
                                const isReadOnly = tool.annotations?.readOnly !== false && !tool.annotations?.destructive;
                                return (
                                  <div key={tool.name} className="s2-mcp-tool-row">
                                    <div className="s2-mcp-tool-head">
                                      <span className="s2-mcp-tool-name mono">{tool.name}</span>
                                      <span
                                        className={`s2-badge ${
                                          isReadOnly ? "s2-mcp-badge-ro" : "s2-mcp-badge-write"
                                        }`}
                                      >
                                        {isReadOnly ? "只读" : "写入"}
                                      </span>
                                    </div>
                                    {tool.description && (
                                      <div className="s2-mcp-tool-desc">{tool.description}</div>
                                    )}
                                  </div>
                                );
                              })
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          ) : activeTab === "voice" ? (
            <div className="mcp-voice-pane">
              <div className="mcp-voice-status-box">
                <div className="mcp-voice-stat-row">
                  <span className={`sb-dot ${voiceStatus?.adapterKit?.mcpRunning !== false ? "online" : ""}`} />
                  <span style={{ fontWeight: 600 }}>本机免点屏直控快车道已就绪</span>
                  <span className="mono" style={{ marginLeft: "auto", fontSize: 10.5, opacity: 0.72 }}>
                    {voiceStatus?.adapterKit?.toolCount || 9} 工具 · &lt;2k tok
                  </span>
                </div>
                <div className="mcp-voice-sub">
                  支持 Freefall / Opensky / Skydive / 任意 MCP 或 WS 客户端直连。外接语音在线时，内置麦自动退让绝不冲突。
                </div>
                {voiceStatus?.externalVoiceActive && (
                  <div className="mcp-voice-active-strip">
                    <span className="vp-pulse-dot" />
                    <span>
                      当前在线：<strong>{voiceStatus.primaryClientName}</strong>
                    </span>
                    <button
                      type="button"
                      className="btn btn-danger-ghost btn-xs"
                      style={{ marginLeft: "auto" }}
                      onClick={() =>
                        api
                          .disconnectVoiceClient()
                          .then((st) => {
                            onVoiceStatusChange?.(st);
                            onToast("已断开外部语音接管");
                          })
                          .catch(() => {})
                      }
                    >
                      断开接管
                    </button>
                  </div>
                )}
              </div>

              <div className="mcp-voice-sec-label">
                <Shield size={11} /> 写入安全策略（全语音确认 + 自动检查点撤回）
              </div>
              <div className="mcp-voice-policy-seg">
                {(
                  [
                    ["copilot_safe", "协作保护", "读/预览自动；写前语音或点击确认"],
                    ["copilot_auto", "全速共驾", "自动执行，写前强制备份喊撤回秒退"],
                    ["strict_ask", "严格审批", "全部写入均须手动点击灵动岛放行"],
                  ] as const
                ).map(([pol, lbl, tip]) => (
                  <button
                    key={pol}
                    type="button"
                    className={(voiceStatus?.policy || "copilot_safe") === pol ? "active" : ""}
                    onClick={() => handleSetVoicePolicy(pol)}
                    title={tip}
                  >
                    <strong>{lbl}</strong>
                  </button>
                ))}
              </div>

              <div className="mcp-voice-sec-label" style={{ marginTop: 10 }}>
                <Copy size={11} /> 一键复制接入配置（10 秒连上开源语音软件）
              </div>
              <div className="mcp-voice-copy-grid">
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() =>
                    copyVoiceSnippet(
                      "http",
                      voiceStatus?.adapterKit?.httpMcpJson || "",
                      "已复制 Streamable HTTP Voice MCP 配置（粘进 Freefall / Opensky）"
                    )
                  }
                >
                  {copiedVoiceKey === "http" ? <Check size={12} color="var(--green)" /> : <Globe size={12} />}
                  <span>复制 HTTP MCP</span>
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() =>
                    copyVoiceSnippet(
                      "stdio",
                      voiceStatus?.adapterKit?.stdioMcpJson || "",
                      "已复制 Stdio 桥接配置（零明文密钥，Windows/macOS 通用）"
                    )
                  }
                >
                  {copiedVoiceKey === "stdio" ? <Check size={12} color="var(--green)" /> : <Terminal size={12} />}
                  <span>复制 Stdio 桥接</span>
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  style={{ gridColumn: "1 / -1", justifyContent: "center" }}
                  onClick={() =>
                    copyVoiceSnippet(
                      "prompt",
                      voiceStatus?.adapterKit?.antiClickPrompt || "",
                      "已复制「免点屏提示词补丁」，贴入语音软件系统提示词即可禁用瞎点鼠标"
                    )
                  }
                >
                  {copiedVoiceKey === "prompt" ? <Check size={12} color="var(--green)" /> : <Sparkles size={12} />}
                  <span>复制「免点屏系统提示词」补丁</span>
                </button>
              </div>

              <div className="mcp-voice-endpoints mono">
                <div>WS: {voiceStatus?.adapterKit?.wsUrl || "ws://127.0.0.1:47890/ws/voice-agent"}</div>
              </div>

              <button
                type="button"
                className="btn btn-primary btn-sm"
                style={{ width: "100%", justifyContent: "center", marginTop: 8 }}
                disabled={voiceDemoBusy}
                onClick={handleTryVoiceProposalDemo}
              >
                {voiceDemoBusy ? <Loader2 size={12} className="spin" /> : <Sparkles size={12} />}
                <span>一键试演：模糊口语 → 画布 A/B/C 实机方案台</span>
              </button>

              {voiceStatus?.recentCalls && voiceStatus.recentCalls.length > 0 && (
                <div className="mcp-recent-list" style={{ marginTop: 10 }}>
                  <div className="mcp-recent-head">
                    <span>近期语音直控调用</span>
                    <button
                      type="button"
                      className="btn btn-ghost btn-icon sm"
                      onClick={() => api.getVoiceAgentStatus().then((st) => onVoiceStatusChange?.(st)).catch(() => {})}
                      title="刷新语音调用记录"
                    >
                      <RefreshCw size={10} />
                    </button>
                  </div>
                  {voiceStatus.recentCalls.slice(-5).reverse().map((c) => (
                    <div key={c.id} className="mcp-recent-item">
                      <CheckCircle2 size={11} color={c.ok ? "var(--green)" : "var(--red)"} />
                      <span className="mono" style={{ fontSize: 10.5 }}>
                        {c.tool.replace(/^gamecraft_voice_/, "")}
                      </span>
                      <span className="mono" style={{ fontSize: 10, opacity: 0.65 }}>
                        {c.latencyMs}ms
                      </span>
                      <span className="mcp-recent-sum">{c.spokenSummary}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          ) : (
            <>

          {/* Pending In-App Approval Cards */}
          {pendingCount > 0 && (
            <div className="mcp-approval-list">
              {status!.pendingApprovals.map((ap) => (
                <div key={ap.id} className="mcp-approval-card">
                  <div className="mcp-approval-title">
                    <ShieldAlert size={13} color="var(--amber)" />
                    <span>{ap.title}</span>
                  </div>
                  <div className="mcp-approval-detail mono">{ap.detail}</div>
                  <div style={{ display: "flex", gap: 6, marginTop: 6 }}>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      style={{ flex: 1, justifyContent: "center" }}
                      onClick={() => handleApprove(ap.id, true)}
                    >
                      <Check size={11} /> 允许执行
                    </button>
                    <button
                      type="button"
                      className="btn btn-danger-ghost btn-sm"
                      style={{ flex: 1, justifyContent: "center" }}
                      onClick={() => handleApprove(ap.id, false)}
                    >
                      拒绝
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* Primary Simple Flow: 1-Click Start OR Instant Copy */}
          {!tunnelReady ? (
            <div style={{ marginTop: 8 }}>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                style={{ width: "100%", justifyContent: "center", height: 34, fontSize: 12.5 }}
                disabled={busy}
                onClick={() => handleStart(true)}
              >
                {busy ? <Loader2 size={13} className="spin" /> : <Play size={12} />}
                {running ? "拉起常驻隧道（自动复制地址）" : "一键开启常驻 MCP（自动复制地址）"}
              </button>
              <div className="mcp-gw-sub" style={{ marginTop: 7 }}>
                开启后会自动复制链接，粘进左侧 Gemini 连接器一次即可；之后<strong>开关或重启 GameCraft 都会自动保持连接</strong>，不用来回重连。
              </div>
            </div>
          ) : (
            <div className="mcp-url-box" style={{ marginTop: 8 }}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 5 }}>
                <span style={{ fontSize: 11, color: "var(--ink-2)", fontWeight: 500 }}>
                  {status?.tunnel?.mode === "named"
                    ? "永久固定地址（重启电脑也不变）"
                    : "常驻隧道地址（关闭 GameCraft 不断线）"}
                </span>
                <span style={{ fontSize: 10.5, color: "var(--green)" }}>
                  {isConnected
                    ? "Gemini 已配对"
                    : status?.tunnel?.adopted
                    ? "已自动续接"
                    : "已就绪"}
                </span>
              </div>
              <div style={{ display: "flex", gap: 5, alignItems: "center" }}>
                <input
                  className="input mono"
                  readOnly
                  value={activeUrl}
                  style={{ flex: 1, fontSize: 11, height: 28 }}
                  onFocus={(e) => e.currentTarget.select()}
                />
                <button type="button" className="btn btn-primary btn-sm" onClick={handleCopyUrl}>
                  {copied ? <Check size={11} /> : <Copy size={11} />}
                  {copied ? "已复制" : "复制"}
                </button>
              </div>
              <div className="mcp-gw-sub" style={{ marginTop: 6 }}>
                {isConnected
                  ? "Gemini 已完成配对握手！直接发任务或点顶栏「同步」即可调用工具干活。"
                  : (
                    <>已在 Gemini 里连过就无需重复填；新对话敲 <code>@</code> 选中 GameCraft 即可直接干活。</>
                  )}
              </div>
            </div>
          )}

          {status?.error && <div className="mcp-gw-err">{status.error}</div>}

          {/* Persistent Keep-Alive Switch (The Only Setting Most Users Ever Need) */}
          <div className="mcp-gw-row" style={{ marginTop: 10, paddingTop: 8, borderTop: "1px solid var(--border)" }}>
            <span title="关闭 GameCraft 时保留后台隧道与 OAuth 令牌，下次打开秒级自动重连且网址不变">
              关闭 GameCraft 后保持连接
            </span>
            <div className="seg-mini">
              <button
                type="button"
                className={keepAlive ? "active" : ""}
                onClick={async () => {
                  const next = await api.updateMcpGatewaySettings({ keepTunnelAlive: true, autoStart: true });
                  onStatusChange(next);
                  onToast("已开启常驻保活：关闭/重启 GameCraft 不断线、不换地址");
                }}
              >
                保持在线
              </button>
              <button
                type="button"
                className={!keepAlive ? "active" : ""}
                onClick={async () => {
                  const next = await api.updateMcpGatewaySettings({ keepTunnelAlive: false });
                  onStatusChange(next);
                  onToast("已设为随 GameCraft 关闭时一起断开");
                }}
              >
                随关断开
              </button>
            </div>
          </div>

          {/* Collapsible Advanced Settings (Keeps Default View Ultra-Clean) */}
          <div style={{ marginTop: 8 }}>
            <button
              type="button"
              className="btn btn-ghost btn-xs"
              style={{ paddingLeft: 2, color: "var(--ink-3)" }}
              onClick={() => setShowAdvanced((v) => !v)}
            >
              {showAdvanced ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
              高级设置（认证模式 / 权限 / 固定域名 / 断开）
            </button>

            {showAdvanced && (
              <div className="mcp-gw-grid" style={{ marginTop: 8 }}>
                <div className="mcp-gw-row">
                  <span>认证模式</span>
                  <div className="seg-mini">
                    <button
                      type="button"
                      className={status?.authMode !== "oauth" ? "active" : ""}
                      onClick={async () => {
                        const next = await api.updateMcpGatewaySettings({ authMode: "secret_url" });
                        onStatusChange(next);
                        if (next.publicEndpointUrl) {
                          navigator.clipboard?.writeText(next.publicEndpointUrl).catch(() => {});
                          setCopied(true);
                          window.setTimeout(() => setCopied(false), 1800);
                        }
                        onToast("已切为私密网址模式（推荐·免弹窗）并已复制地址");
                      }}
                    >
                      私密网址 · 推荐
                    </button>
                    <button
                      type="button"
                      className={status?.authMode === "oauth" ? "active" : ""}
                      onClick={async () => {
                        const next = await api.updateMcpGatewaySettings({ authMode: "oauth" });
                        onStatusChange(next);
                        onToast("已切为 OAuth 2.1 模式（令牌已持久化，重启不掉登录）");
                      }}
                    >
                      OAuth 2.1
                    </button>
                  </div>
                </div>

                <div className="mcp-gw-row">
                  <span>写入权限</span>
                  <div className="seg-mini">
                    <button
                      type="button"
                      className={status?.permissionMode !== "confirm_write" ? "active" : ""}
                      onClick={async () => {
                        const next = await api.updateMcpGatewaySettings({ permissionMode: "auto" });
                        onStatusChange(next);
                        onToast("MCP 写入已设为自动放行");
                      }}
                    >
                      自动放行
                    </button>
                    <button
                      type="button"
                      className={status?.permissionMode === "confirm_write" ? "active" : ""}
                      onClick={async () => {
                        const next = await api.updateMcpGatewaySettings({ permissionMode: "confirm_write" });
                        onStatusChange(next);
                        onToast("MCP 写入已设为逐次审批确认");
                      }}
                    >
                      <Shield size={10} /> 写入审批
                    </button>
                  </div>
                </div>

                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 2 }}>
                  <button
                    type="button"
                    className="btn btn-ghost btn-xs"
                    onClick={async () => {
                      const next = await api.rotateMcpSecret();
                      onStatusChange(next);
                      onToast("已轮换 256 位私密密钥，旧地址立即失效");
                    }}
                  >
                    <KeyRound size={10} /> 换密钥
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost btn-xs"
                    onClick={() => setShowNamedCfg((v) => !v)}
                  >
                    {showNamedCfg ? "收起固定域名" : "配置固定域名（重启电脑也不变）"}
                  </button>
                  {(running || tunnelReady) && (
                    <button
                      type="button"
                      className="btn btn-danger-ghost btn-xs"
                      style={{ marginLeft: "auto" }}
                      disabled={busy}
                      onClick={handleStop}
                    >
                      <Square size={9} fill="currentColor" /> 彻底断开
                    </button>
                  )}
                </div>

                {showNamedCfg && (
                  <div className="mcp-named-box">
                    <input
                      className="input mono"
                      placeholder="固定域名，例如 https://mcp.yourdomain.com"
                      value={namedOrigin}
                      onChange={(e) => setNamedOrigin(e.target.value)}
                      style={{ fontSize: 11, marginBottom: 5 }}
                    />
                    <input
                      className="input mono"
                      type="password"
                      placeholder={status?.hasNamedTunnelToken ? "已保存 Token（留空保持不变）" : "Cloudflare Tunnel Token"}
                      value={namedToken}
                      onChange={(e) => setNamedToken(e.target.value)}
                      style={{ fontSize: 11, marginBottom: 6 }}
                    />
                    <button type="button" className="btn btn-primary btn-xs" disabled={busy} onClick={handleSaveNamed}>
                      保存固定隧道配置
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Recent Live MCP Tool Calls */}
          {status?.recentCalls && status.recentCalls.length > 0 && (
            <div className="mcp-recent-list">
              <div className="mcp-recent-head">
                <span>近期 Gemini 网页调用记录</span>
                <button
                  type="button"
                  className="btn btn-ghost btn-icon sm"
                  onClick={() => api.getMcpGatewayStatus().then(onStatusChange).catch(() => {})}
                  title="刷新状态"
                >
                  <RefreshCw size={10} />
                </button>
              </div>
              {status.recentCalls.slice(-5).reverse().map((c) => (
                <div key={c.id} className="mcp-recent-item">
                  <CheckCircle2 size={11} color={c.ok ? "var(--green)" : "var(--red)"} />
                  <span className="mono" style={{ fontSize: 10.5 }}>{c.tool.replace(/^(?:gamecraft|dreamcraft)_/, "")}</span>
                  <span className="mcp-recent-sum">{c.summary}</span>
                </div>
              ))}
            </div>
          )}
            </>
          )}
        </div>
      )}
    </div>
  );
};
