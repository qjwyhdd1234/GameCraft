import React, { useEffect, useRef, useState } from "react";
import {
  Check,
  CheckCircle2,
  Copy,
  Globe,
  KeyRound,
  Loader2,
  Play,
  RefreshCw,
  Shield,
  ShieldAlert,
  Square,
  X,
} from "lucide-react";
import { api } from "../api";
import type { McpGatewayStatus } from "../types";

interface Props {
  status: McpGatewayStatus | null;
  open: boolean;
  onToggle: () => void;
  onClose: () => void;
  onStatusChange: (next: McpGatewayStatus) => void;
  onToast: (msg: string) => void;
}

export const McpGatewayPopover: React.FC<Props> = ({
  status,
  open,
  onToggle,
  onClose,
  onStatusChange,
  onToast,
}) => {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [showNamedCfg, setShowNamedCfg] = useState(false);
  const [namedOrigin, setNamedOrigin] = useState("");
  const [namedToken, setNamedToken] = useState("");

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
  const pendingCount = status?.pendingApprovals?.length || 0;
  const activeUrl = status?.publicEndpointUrl || status?.localEndpointUrl || "";

  const handleCopyUrl = () => {
    if (!activeUrl) return;
    navigator.clipboard?.writeText(activeUrl).catch(() => {});
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
    onToast(
      tunnelReady
        ? "已复制公网 MCP 接入网址，粘贴到 Gemini 网页端自定义 MCP 即可连接"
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
        onToast("安全隧道已就绪且 MCP 地址已自动复制！去左侧 Chrome Gemini 的 MCP 设置里粘贴即可");
      } else {
        onToast(`内置 MCP 已在本机 127.0.0.1:${next.port} 启动（如需给 Gemini 网页连入请点「拉起安全隧道」）`);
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
      onToast("已关闭内置 MCP 网关与安全隧道");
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
      onToast("已保存固定域名隧道配置（重启隧道后生效）");
    } catch (e: any) {
      onToast(`保存失败：${e?.message || String(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const pillLabel =
    pendingCount > 0
      ? `MCP 待审批 (${pendingCount})`
      : tunnelReady
      ? "MCP · 隧道就绪"
      : running
      ? `MCP :${status?.port}`
      : "内置 MCP";

  return (
    <div className="sb-pop-anchor" ref={wrapRef} style={{ position: "relative" }}>
      <button
        type="button"
        className={`sb-item ${tunnelReady ? "online" : ""} ${pendingCount > 0 ? "warn" : ""}`}
        onClick={onToggle}
        title="造梦工坊内置 MCP 网关（供 Gemini 网页端直连本机，彻底取代 Gemini-Bridge）"
      >
        <span
          className={`sb-dot ${pendingCount > 0 ? "warn" : tunnelReady ? "online" : running ? "online" : ""}`}
        />
        <Globe size={11} />
        <span>{pillLabel}</span>
      </button>

      {open && (
        <div
          className="popover-panel mcp-gw-pop"
          style={{
            position: "fixed",
            bottom: 30,
            left: 16,
            width: 390,
            maxHeight: "74vh",
            overflowY: "auto",
            zIndex: 90,
          }}
        >
          <div className="pop-head">
            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <Globe size={13} color="var(--accent)" />
              <strong>造梦工坊内置 MCP 网关</strong>
              <span className="pill-mini mono">:{status?.port || 47891}</span>
            </div>
            <button type="button" className="btn btn-ghost btn-icon sm" onClick={onClose}>
              <X size={13} />
            </button>
          </div>

          <div className="mcp-gw-sub">
            独立回环端口隔离运行，主程序管理接口零公网暴露；Gemini 网页调用工具后实时刷新右侧画布并记账同步至统一对话。
          </div>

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

          {/* Start / Stop Controls */}
          <div style={{ display: "flex", gap: 6, marginTop: 8 }}>
            {!running || !tunnelReady ? (
              <button
                type="button"
                className="btn btn-primary btn-sm"
                style={{ flex: 1.5, justifyContent: "center" }}
                disabled={busy}
                onClick={() => handleStart(true)}
              >
                {busy ? <Loader2 size={12} className="spin" /> : <Play size={11} />}
                {running ? "拉起安全隧道" : "一键启动 MCP + 隧道"}
              </button>
            ) : (
              <button
                type="button"
                className="btn btn-danger-ghost btn-sm"
                style={{ flex: 1, justifyContent: "center" }}
                disabled={busy}
                onClick={handleStop}
              >
                <Square size={10} fill="currentColor" /> 停止网关与隧道
              </button>
            )}
            {!running && (
              <button
                type="button"
                className="btn btn-sm"
                disabled={busy}
                onClick={() => handleStart(false)}
                title="仅在本机 127.0.0.1 启动 MCP（不建公网隧道）"
              >
                仅本机
              </button>
            )}
            {running && !tunnelReady && (
              <button type="button" className="btn btn-danger-ghost btn-sm" disabled={busy} onClick={handleStop}>
                停止
              </button>
            )}
          </div>

          {status?.error && (
            <div className="mcp-gw-err">{status.error}</div>
          )}

          {/* Endpoint Copy Box */}
          {activeUrl && (
            <div className="mcp-url-box">
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 4 }}>
                <span style={{ fontSize: 11, color: "var(--ink-2)" }}>
                  {tunnelReady ? "Gemini 网页端接入地址（HTTPS 安全隧道）" : "本机 MCP 地址（未开公网隧道）"}
                </span>
                <button
                  type="button"
                  className="btn btn-ghost btn-xs"
                  onClick={async () => {
                    const next = await api.rotateMcpSecret();
                    onStatusChange(next);
                    onToast("已轮换 256 位私密密钥，旧地址立即失效");
                  }}
                  title="轮换 256 位私密路径密钥"
                >
                  <KeyRound size={10} /> 换密钥
                </button>
              </div>
              <div style={{ display: "flex", gap: 5, alignItems: "center" }}>
                <input
                  className="input mono"
                  readOnly
                  value={activeUrl}
                  style={{ flex: 1, fontSize: 11, height: 26 }}
                  onFocus={(e) => e.currentTarget.select()}
                />
                <button type="button" className="btn btn-primary btn-sm" onClick={handleCopyUrl}>
                  {copied ? <Check size={11} /> : <Copy size={11} />}
                  {copied ? "已复制" : "复制"}
                </button>
              </div>
            </div>
          )}

          {/* Auth Mode & Write Permission Mode */}
          <div className="mcp-gw-grid">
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
                    onToast("已切为 256 位私密网址模式（推荐·免弹窗）并已复制地址");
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
                    onToast("已切为标准 OAuth 2.1 配对模式");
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
          </div>

          {/* Optional Fixed Named Tunnel Config */}
          <div style={{ marginTop: 8 }}>
            <button
              type="button"
              className="btn btn-ghost btn-xs"
              onClick={() => setShowNamedCfg((v) => !v)}
            >
              {showNamedCfg ? "收起固定域名 Named Tunnel 配置" : "配置固定域名（避免临时隧道重启换链接）"}
            </button>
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
                  <span className="mono" style={{ fontSize: 10.5 }}>{c.tool.replace(/^dreamcraft_/, "")}</span>
                  <span className="mcp-recent-sum">{c.summary}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
