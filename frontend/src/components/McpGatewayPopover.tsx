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
  Play,
  RefreshCw,
  Shield,
  ShieldAlert,
  Sparkles,
  Square,
  Terminal,
  X,
} from "lucide-react";
import { api } from "../api";
import type { McpGatewayStatus, VoiceAgentStatus, VoiceSafetyPolicy } from "../types";

interface Props {
  status: McpGatewayStatus | null;
  voiceStatus?: VoiceAgentStatus | null;
  initialTab?: "gemini" | "voice";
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
  const [activeTab, setActiveTab] = useState<"gemini" | "voice">(initialTab);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [copiedVoiceKey, setCopiedVoiceKey] = useState<string>("");
  const [voiceDemoBusy, setVoiceDemoBusy] = useState(false);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [showNamedCfg, setShowNamedCfg] = useState(false);
  const [namedOrigin, setNamedOrigin] = useState("");
  const [namedToken, setNamedToken] = useState("");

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
                  width: 392,
                  maxWidth: "92vw",
                  maxHeight: "76vh",
                  overflowY: "auto",
                  zIndex: 120,
                }
              : isTop
              ? {
                  position: "fixed",
                  top: 46,
                  right: 16,
                  width: 376,
                  maxHeight: "76vh",
                  overflowY: "auto",
                  zIndex: 120,
                }
              : {
                  position: "fixed",
                  bottom: 30,
                  left: 16,
                  width: 376,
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
              ) : (
                <Globe size={13} color={tunnelReady ? "var(--green)" : "var(--accent)"} />
              )}
              <strong>{activeTab === "voice" ? "AI 语音直控接口" : "内置 MCP 连接"}</strong>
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

          <div className="mcp-seg-tabs" role="tablist">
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
          </div>

          {activeTab === "voice" ? (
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
