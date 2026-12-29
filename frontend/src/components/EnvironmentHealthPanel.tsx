import React, { useEffect, useRef, useState } from "react";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Cpu,
  Download,
  FileCode2,
  Gamepad2,
  Loader2,
  Plug,
  RefreshCw,
  ShieldAlert,
  Terminal,
} from "lucide-react";
import { getAuthHeaders } from "../api";
import "./Stage4Panels.css";

export type HealthCheckStatus = "ok" | "warn" | "missing";

export interface EnvironmentHealthCheck {
  id: string;
  category: string;
  label: string;
  status: HealthCheckStatus;
  summary: string;
  fixHint?: string;
}

export interface EnvironmentHealthResponse {
  ok: boolean;
  generatedAt?: string;
  platform?: string;
  readinessPct: number;
  summary: {
    ok: number;
    warn: number;
    missing: number;
    total: number;
  };
  checks: EnvironmentHealthCheck[];
  error?: string;
  detail?: string;
}

export interface GodotProjectMeta {
  name?: string;
  mainScene?: string;
  features?: string[];
  autoload?: Record<string, string> | string[] | Array<{ name?: string; path?: string }>;
  autoloads?: Record<string, string> | string[] | Array<{ name?: string; path?: string }>;
  inputActions?: string[] | Array<{ name?: string }>;
}

export interface GodotCliInfo {
  installed: boolean;
  version?: string | null;
  major?: number | null;
  isGodot4?: boolean;
  binaryName?: string | null;
}

export interface GodotMcpBridgeInfo {
  configured: boolean;
  servers: Array<any>;
}

export interface GodotInspectResponse {
  ok: boolean;
  projectId?: string;
  isGodotProject: boolean;
  project?: GodotProjectMeta;
  scenes: string[];
  scripts: string[];
  cli: GodotCliInfo;
  mcpBridge: GodotMcpBridgeInfo;
  error?: string;
  detail?: string;
}

export interface GodotVerifyResponse {
  ok: boolean;
  cliAvailable: boolean;
  cliRan: boolean;
  staticLint: {
    ok: boolean;
    errors: Array<any>;
    warnings: Array<any>;
  };
  diagnostics: Array<any>;
  note?: string;
  error?: string;
  detail?: string;
}

type PanelSubView = "health" | "godot";

interface Props {
  projectId: string;
  refreshTick: number;
  onToast: (msg: string) => void;
}

function parseDownloadFilename(contentDisposition: string | null, projectId: string): string {
  if (contentDisposition) {
    const utf8Match = contentDisposition.match(/filename\*=UTF-8''([^;]+)/i);
    if (utf8Match && utf8Match[1]) {
      try {
        return decodeURIComponent(utf8Match[1].trim().replace(/^["']|["']$/g, ""));
      } catch {
        return utf8Match[1].trim().replace(/^["']|["']$/g, "");
      }
    }
    const plainMatch = contentDisposition.match(/filename=([^;]+)/i);
    if (plainMatch && plainMatch[1]) {
      const cleaned = plainMatch[1].trim().replace(/^["']|["']$/g, "");
      if (cleaned) return cleaned;
    }
  }
  const suffix = projectId ? projectId.replace(/[^a-zA-Z0-9_-]/g, "_") : "workspace";
  return `gamecraft-diagnostics-${suffix}.zip`;
}

function readinessTone(pct: number, missing: number): "ok" | "warn" | "missing" {
  if (missing > 0 && pct < 60) return "missing";
  if (pct >= 80 && missing === 0) return "ok";
  return "warn";
}

function extractServerName(srv: any, index: number): string {
  if (typeof srv === "string") return srv;
  if (srv && typeof srv === "object") {
    return String(srv.serverId || srv.id || srv.name || `mcp-${index + 1}`);
  }
  return `mcp-${index + 1}`;
}

function normalizeAutoloadEntries(
  autoloads: GodotProjectMeta["autoloads"]
): Array<{ name: string; path?: string }> {
  if (!autoloads) return [];
  if (Array.isArray(autoloads)) {
    return autoloads.map((item, idx) => {
      if (typeof item === "string") return { name: item };
      return {
        name: String(item?.name || `autoload_${idx + 1}`),
        path: item?.path ? String(item.path) : undefined,
      };
    });
  }
  if (typeof autoloads === "object") {
    return Object.entries(autoloads).map(([name, path]) => ({
      name,
      path: typeof path === "string" ? path : undefined,
    }));
  }
  return [];
}

function normalizeIssue(
  item: any,
  defaultSeverity: "error" | "warn" | "info"
): { severity: "error" | "warn" | "info"; code?: string; loc?: string; message: string } {
  if (typeof item === "string") {
    return { severity: defaultSeverity, message: item };
  }
  if (!item || typeof item !== "object") {
    return { severity: defaultSeverity, message: String(item ?? "") };
  }
  const file = item.file || item.path || "";
  const line = typeof item.line === "number" ? `:${item.line}` : "";
  const loc = file ? `${file}${line}` : undefined;
  const rawSev = String(item.severity || defaultSeverity).toLowerCase();
  const severity: "error" | "warn" | "info" =
    rawSev === "warn" || rawSev === "warning"
      ? "warn"
      : rawSev === "info"
        ? "info"
        : defaultSeverity;
  const code = item.code ? String(item.code) : undefined;
  const message = String(item.message || item.summary || item.detail || JSON.stringify(item));
  return { severity, code, loc, message };
}

export const EnvironmentHealthPanel: React.FC<Props> = ({
  projectId,
  refreshTick,
  onToast,
}) => {
  const [expanded, setExpanded] = useState(false);
  const [subView, setSubView] = useState<PanelSubView>("health");

  // Environment health state
  const [health, setHealth] = useState<EnvironmentHealthResponse | null>(null);
  const [healthLoading, setHealthLoading] = useState(false);
  const [healthError, setHealthError] = useState("");
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState("");
  const healthSeqRef = useRef(0);

  // Godot 4 state
  const [godot, setGodot] = useState<GodotInspectResponse | null>(null);
  const [godotLoading, setGodotLoading] = useState(false);
  const [godotError, setGodotError] = useState("");
  const [verifying, setVerifying] = useState(false);
  const [verifyResult, setVerifyResult] = useState<GodotVerifyResponse | null>(null);
  const [verifyError, setVerifyError] = useState("");
  const godotSeqRef = useRef(0);

  const loadHealth = async () => {
    const seq = ++healthSeqRef.current;
    setHealthLoading(true);
    setHealthError("");
    try {
      const url = `/api/stage4/health/environment?project_id=${encodeURIComponent(projectId || "")}`;
      const res = await fetch(url, { headers: getAuthHeaders() });
      let data: EnvironmentHealthResponse | null = null;
      try {
        data = (await res.json()) as EnvironmentHealthResponse;
      } catch {
        data = null;
      }
      if (healthSeqRef.current !== seq) return;
      if (!res.ok || !data || data.ok === false) {
        setHealth(null);
        setHealthError(
          data?.detail || data?.error || `环境体检加载失败（HTTP ${res.status}）`
        );
        return;
      }
      setHealth(data);
    } catch (err: any) {
      if (healthSeqRef.current !== seq) return;
      setHealth(null);
      setHealthError(err?.message || "网络异常，环境体检加载失败");
    } finally {
      if (healthSeqRef.current === seq) setHealthLoading(false);
    }
  };

  const loadGodot = async () => {
    const seq = ++godotSeqRef.current;
    setGodotLoading(true);
    setGodotError("");
    try {
      const url = `/api/stage4/godot/inspect?project_id=${encodeURIComponent(projectId || "")}`;
      const res = await fetch(url, { headers: getAuthHeaders() });
      let data: GodotInspectResponse | null = null;
      try {
        data = (await res.json()) as GodotInspectResponse;
      } catch {
        data = null;
      }
      if (godotSeqRef.current !== seq) return;
      if (!res.ok || !data || data.ok === false) {
        setGodot(null);
        setGodotError(
          data?.detail || data?.error || `Godot 4 工程检视失败（HTTP ${res.status}）`
        );
        return;
      }
      setGodot(data);
    } catch (err: any) {
      if (godotSeqRef.current !== seq) return;
      setGodot(null);
      setGodotError(err?.message || "网络异常，Godot 4 工程检视失败");
    } finally {
      if (godotSeqRef.current === seq) setGodotLoading(false);
    }
  };

  // Collapsed state MUST fire zero network requests.
  useEffect(() => {
    if (!expanded) return;
    if (subView === "health") {
      void loadHealth();
    } else {
      void loadGodot();
    }
    return () => {
      if (subView === "health") healthSeqRef.current += 1;
      else godotSeqRef.current += 1;
    };
  }, [expanded, subView, projectId, refreshTick]);

  // Clear stale verification results when switching projects
  useEffect(() => {
    setVerifyResult(null);
    setVerifyError("");
  }, [projectId]);

  const handleExportDiagnostics = async () => {
    setExporting(true);
    setExportError("");
    let objectUrl = "";
    try {
      const res = await fetch("/api/stage4/diagnostics/export", {
        method: "POST",
        headers: getAuthHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ project_id: projectId }),
      });
      if (!res.ok) {
        let msg = `导出脱敏诊断包失败（HTTP ${res.status}）`;
        try {
          const errData = await res.json();
          if (errData?.detail || errData?.error) {
            msg = String(errData.detail || errData.error);
          }
        } catch {
          // ignore non-JSON error body
        }
        setExportError(msg);
        onToast(`诊断导出失败：${msg}`);
        return;
      }
      const blob = await res.blob();
      const filename = parseDownloadFilename(
        res.headers.get("Content-Disposition") || res.headers.get("content-disposition"),
        projectId
      );
      objectUrl = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = objectUrl;
      a.download = filename;
      a.style.display = "none";
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      onToast(`已导出脱敏诊断包：${filename}`);
    } catch (err: any) {
      const msg = err?.message || "导出脱敏诊断包失败";
      setExportError(msg);
      onToast(`诊断导出失败：${msg}`);
    } finally {
      if (objectUrl) {
        URL.revokeObjectURL(objectUrl);
      }
      setExporting(false);
    }
  };

  const handleVerifyGodot = async () => {
    setVerifying(true);
    setVerifyError("");
    try {
      const res = await fetch("/api/stage4/godot/verify", {
        method: "POST",
        headers: getAuthHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ project_id: projectId }),
      });
      let data: GodotVerifyResponse | null = null;
      try {
        data = (await res.json()) as GodotVerifyResponse;
      } catch {
        data = null;
      }
      if (!res.ok || !data) {
        const msg =
          data?.detail || data?.error || `Godot 工程校验失败（HTTP ${res.status}）`;
        setVerifyResult(null);
        setVerifyError(msg);
        onToast(`校验失败：${msg}`);
        return;
      }
      setVerifyResult(data);
      const errCount = data.staticLint?.errors?.length || 0;
      if (data.ok && errCount === 0) {
        onToast(
          data.cliRan
            ? "Godot 4 工程校验通过（静态检查 + CLI 实跑）"
            : "Godot 4 静态检查通过（本机未实跑 CLI）"
        );
      } else {
        onToast(`Godot 4 校验发现 ${errCount} 项错误`);
      }
    } catch (err: any) {
      const msg = err?.message || "校验请求失败";
      setVerifyResult(null);
      setVerifyError(msg);
      onToast(`校验失败：${msg}`);
    } finally {
      setVerifying(false);
    }
  };

  const pct = typeof health?.readinessPct === "number" ? Math.round(health.readinessPct) : 0;
  const clampedPct = Math.max(0, Math.min(100, pct));
  const tone = health ? readinessTone(pct, health.summary?.missing || 0) : "warn";
  const autoloadEntries = normalizeAutoloadEntries(godot?.project?.autoloads ?? godot?.project?.autoload);
  const inputActionCount = Array.isArray(godot?.project?.inputActions)
    ? godot!.project!.inputActions!.length
    : 0;
  const bridgeServers = Array.isArray(godot?.mcpBridge?.servers)
    ? godot!.mcpBridge!.servers
    : [];

  const lintErrors = Array.isArray(verifyResult?.staticLint?.errors)
    ? verifyResult!.staticLint.errors.map((x) => normalizeIssue(x, "error"))
    : [];
  const lintWarnings = Array.isArray(verifyResult?.staticLint?.warnings)
    ? verifyResult!.staticLint.warnings.map((x) => normalizeIssue(x, "warn"))
    : [];
  const verifyDiagnostics = Array.isArray(verifyResult?.diagnostics)
    ? verifyResult!.diagnostics.map((x) => normalizeIssue(x, "info"))
    : [];

  return (
    <div className="wf-card s4-panel-card" data-testid="env-health-panel">
      <button
        type="button"
        className="s4-toggle-btn"
        aria-expanded={expanded}
        onClick={() => setExpanded((v) => !v)}
        data-testid="env-health-toggle-btn"
      >
        {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        <Activity size={13} color="var(--accent)" />
        <span>环境体检与 Godot 4 / 诊断导出</span>
        <span className="s4-toggle-meta">
          {health && (
            <span className={`s4-badge mono ${tone}`} data-testid="env-health-header-pct">
              {pct}%
            </span>
          )}
          {!expanded && <span>点击展开</span>}
        </span>
      </button>

      {expanded && (
        <div className="s4-panel-body" data-testid="env-health-body">
          <div className="s4-toolbar">
            <div className="s4-tabs" role="tablist" aria-label="环境体检与 Godot 4 视图">
              <button
                type="button"
                role="tab"
                aria-selected={subView === "health"}
                className={`s4-tab${subView === "health" ? " active" : ""}`}
                onClick={() => setSubView("health")}
                data-testid="s4-tab-health"
              >
                <Activity size={11} />
                环境体检
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={subView === "godot"}
                className={`s4-tab${subView === "godot" ? " active" : ""}`}
                onClick={() => setSubView("godot")}
                data-testid="s4-tab-godot"
              >
                <Gamepad2 size={11} />
                Godot 4 检视
              </button>
            </div>
            <div className="s4-toolbar-actions">
              <button
                type="button"
                className="btn btn-ghost btn-icon sm"
                onClick={() => (subView === "health" ? void loadHealth() : void loadGodot())}
                disabled={subView === "health" ? healthLoading : godotLoading}
                title={subView === "health" ? "刷新环境体检" : "刷新 Godot 4 检视"}
                aria-label={subView === "health" ? "刷新环境体检" : "刷新 Godot 4 检视"}
                data-testid="s4-refresh-btn"
              >
                <RefreshCw
                  size={12}
                  className={(subView === "health" ? healthLoading : godotLoading) ? "spin" : ""}
                />
              </button>
            </div>
          </div>

          {subView === "health" ? (
            <div style={{ display: "flex", flexDirection: "column", gap: 9 }} data-testid="s4-health-view">
              {healthError && (
                <div className="s4-alert" role="alert" data-testid="s4-health-error">
                  <AlertTriangle size={12} style={{ flexShrink: 0, marginTop: 1 }} />
                  <span>{healthError}</span>
                </div>
              )}

              {exportError && (
                <div className="s4-alert" role="alert" data-testid="s4-export-error">
                  <AlertTriangle size={12} style={{ flexShrink: 0, marginTop: 1 }} />
                  <span>{exportError}</span>
                </div>
              )}

              {healthLoading && !health ? (
                <div className="s4-empty">
                  <Loader2 size={12} className="spin" /> 正在检测本机开发环境…
                </div>
              ) : health ? (
                <>
                  <div className="s4-box" data-testid="s4-readiness-box">
                    <div className="s4-readiness-top">
                      <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
                        <span style={{ fontSize: 10.5, color: "var(--ink-3)", fontWeight: 560 }}>
                          环境就绪度
                        </span>
                        <span
                          className={`s4-readiness-pct mono ${tone}`}
                          data-testid="s4-readiness-pct"
                        >
                          {pct}%
                        </span>
                      </div>
                      <button
                        type="button"
                        className="btn btn-primary btn-sm s4-export-btn"
                        onClick={handleExportDiagnostics}
                        disabled={exporting}
                        data-testid="s4-export-diagnostics-btn"
                      >
                        {exporting ? (
                          <Loader2 size={12} className="spin" />
                        ) : (
                          <Download size={12} />
                        )}
                        {exporting ? "导出中…" : "导出脱敏诊断包 (.zip)"}
                      </button>
                    </div>

                    <div
                      className="s4-bar-track"
                      role="progressbar"
                      aria-label="环境就绪度"
                      aria-valuenow={clampedPct}
                      aria-valuemin={0}
                      aria-valuemax={100}
                    >
                      <div
                        className={`s4-bar-fill ${tone}`}
                        style={{ width: `${clampedPct}%` }}
                      />
                    </div>

                    <div className="s4-counts-row" data-testid="s4-health-counts">
                      <span className="s4-badge ok mono">正常 {health.summary?.ok ?? 0}</span>
                      <span className="s4-badge warn mono">提醒 {health.summary?.warn ?? 0}</span>
                      <span className="s4-badge missing mono">缺失 {health.summary?.missing ?? 0}</span>
                      <span className="s4-badge mono">共 {health.summary?.total ?? health.checks.length} 项</span>
                    </div>

                    {(health.platform || health.generatedAt) && (
                      <div className="s4-meta-line mono">
                        <span>{health.platform ? `平台：${health.platform}` : ""}</span>
                        <span>{health.generatedAt ? health.generatedAt.slice(0, 19).replace("T", " ") : ""}</span>
                      </div>
                    )}
                  </div>

                  <div className="s4-check-list" data-testid="s4-health-checks">
                    {(health.checks || []).map((item) => (
                      <div
                        key={item.id}
                        className="s4-check-card"
                        data-testid={`s4-check-${item.id}`}
                      >
                        <div className="s4-check-head">
                          <span
                            className={`s4-status-dot ${item.status}`}
                            aria-label={
                              item.status === "ok"
                                ? "正常"
                                : item.status === "warn"
                                  ? "提醒"
                                  : "缺失"
                            }
                          />
                          <span className="s4-check-label">{item.label}</span>
                          {item.category && <span className="s4-badge">{item.category}</span>}
                          <span className={`s4-badge ${item.status}`} style={{ marginLeft: "auto" }}>
                            {item.status === "ok"
                              ? "正常"
                              : item.status === "warn"
                                ? "提醒"
                                : "缺失"}
                          </span>
                        </div>
                        <div className="s4-check-summary">{item.summary}</div>
                        {item.fixHint && (
                          <div className="s4-check-hint" data-testid={`s4-fixhint-${item.id}`}>
                            修复建议：{item.fixHint}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                </>
              ) : (
                <div className="s4-empty">
                  <span>暂无体检数据，可点击右上角刷新重新检测。</span>
                  <button
                    type="button"
                    className="btn btn-primary btn-xs s4-export-btn"
                    style={{ marginLeft: "auto" }}
                    onClick={handleExportDiagnostics}
                    disabled={exporting}
                    data-testid="s4-export-diagnostics-btn"
                  >
                    {exporting ? <Loader2 size={10} className="spin" /> : <Download size={10} />}
                    导出脱敏诊断包 (.zip)
                  </button>
                </div>
              )}
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 9 }} data-testid="s4-godot-view">
              {godotError && (
                <div className="s4-alert" role="alert" data-testid="s4-godot-error">
                  <AlertTriangle size={12} style={{ flexShrink: 0, marginTop: 1 }} />
                  <span>{godotError}</span>
                </div>
              )}

              {godotLoading && !godot ? (
                <div className="s4-empty">
                  <Loader2 size={12} className="spin" /> 正在检视 Godot 4 工程与桥接状态…
                </div>
              ) : godot ? (
                <>
                  {/* 本机 CLI 与外部 MCP 混合桥接状态 */}
                  <div className="s4-box" data-testid="s4-godot-cli-box">
                    <div className="s4-section-title">
                      <Terminal size={12} color="var(--accent)" />
                      <span>Godot 4 本机 CLI</span>
                      {godot.cli?.installed ? (
                        <span className={`s4-badge ${godot.cli.isGodot4 === false ? "warn" : "ok"}`}>
                          {godot.cli.isGodot4 === false ? "非 Godot 4 版本" : "已安装"}
                        </span>
                      ) : (
                        <span className="s4-badge warn">未安装</span>
                      )}
                    </div>
                    <div style={{ fontSize: 11, color: "var(--ink-2)", lineHeight: 1.45 }}>
                      {godot.cli?.installed ? (
                        <span className="mono">
                          版本：{godot.cli.version || "已检测到"}
                          {godot.cli.binaryName ? ` · ${godot.cli.binaryName}` : ""}
                        </span>
                      ) : (
                        <span>
                          未检测到本机 Godot CLI。仍可运行静态 <code className="mono">res://</code> 断链检查；安装 Godot 4 后可实跑命令行校验。
                        </span>
                      )}
                    </div>
                  </div>

                  <div className="s4-box" data-testid="s4-godot-mcp-box">
                    <div className="s4-section-title">
                      <Plug size={12} color="var(--accent)" />
                      <span>外部 Godot MCP 混合桥接</span>
                      <span className={`s4-badge ${godot.mcpBridge?.configured ? "ok" : ""}`}>
                        {godot.mcpBridge?.configured ? "已配置" : "未配置"}
                      </span>
                    </div>
                    {godot.mcpBridge?.configured && bridgeServers.length > 0 ? (
                      <div className="s4-pill-list">
                        {bridgeServers.map((srv, idx) => (
                          <span key={idx} className="s4-badge accent mono">
                            <Cpu size={9} /> {extractServerName(srv, idx)}
                          </span>
                        ))}
                      </div>
                    ) : (
                      <div style={{ fontSize: 11, color: "var(--ink-2)", lineHeight: 1.45 }}>
                        尚未配置外部 Godot MCP 桥接。可在顶栏「外部 MCP」一键套用 <strong style={{ color: "var(--ink)" }}>Godot 4 MCP</strong> 预设，实时连接编辑器场景树。
                      </div>
                    )}
                  </div>

                  {/* Godot 工程详情或非 Godot 工程引导 */}
                  {godot.isGodotProject ? (
                    <>
                      <div className="s4-box" data-testid="s4-godot-project-meta">
                        <div className="s4-section-title">
                          <Gamepad2 size={12} color="var(--green)" />
                          <span>工程元数据</span>
                          <span className="s4-badge ok">Godot 工程</span>
                        </div>
                        <div className="s4-kv-grid">
                          <div className="s4-kv">
                            <span className="s4-kv-label">工程名</span>
                            <span className="s4-kv-val">{godot.project?.name || "未命名工程"}</span>
                          </div>
                          <div className="s4-kv">
                            <span className="s4-kv-label">主场景</span>
                            <span className="s4-kv-val mono">
                              {godot.project?.mainScene || "未设置"}
                            </span>
                          </div>
                        </div>
                        {Array.isArray(godot.project?.features) && godot.project!.features!.length > 0 && (
                          <div className="s4-pill-list">
                            {godot.project!.features!.map((feat) => (
                              <span key={feat} className="s4-badge mono">{feat}</span>
                            ))}
                          </div>
                        )}
                        {(autoloadEntries.length > 0 || inputActionCount > 0) && (
                          <div className="s4-meta-line">
                            <span>
                              {autoloadEntries.length > 0
                                ? `Autoload: ${autoloadEntries.map((a) => a.name).join(", ")}`
                                : ""}
                            </span>
                            <span>
                              {inputActionCount > 0 ? `输入动作：${inputActionCount}` : ""}
                            </span>
                          </div>
                        )}
                      </div>

                      <div className="s4-box" data-testid="s4-godot-files-box">
                        <div className="s4-section-title">
                          <FileCode2 size={12} color="var(--ink-2)" />
                          <span>场景 ({godot.scenes?.length || 0})</span>
                        </div>
                        {(godot.scenes?.length || 0) === 0 ? (
                          <div style={{ fontSize: 11, color: "var(--ink-3)" }}>未发现 .tscn / .scn 场景文件。</div>
                        ) : (
                          <div className="s4-file-list">
                            {godot.scenes.map((sc) => (
                              <div key={sc} className="s4-file-item mono" title={sc}>
                                {sc}
                              </div>
                            ))}
                          </div>
                        )}

                        <div className="s4-section-title" style={{ marginTop: 4 }}>
                          <FileCode2 size={12} color="var(--ink-2)" />
                          <span>脚本 ({godot.scripts?.length || 0})</span>
                        </div>
                        {(godot.scripts?.length || 0) === 0 ? (
                          <div style={{ fontSize: 11, color: "var(--ink-3)" }}>未发现 .gd / .cs 脚本文件。</div>
                        ) : (
                          <div className="s4-file-list">
                            {godot.scripts.map((sc) => (
                              <div key={sc} className="s4-file-item mono" title={sc}>
                                {sc}
                              </div>
                            ))}
                          </div>
                        )}
                      </div>

                      <div className="s4-actions-row">
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          onClick={handleVerifyGodot}
                          disabled={verifying}
                          data-testid="s4-godot-verify-btn"
                        >
                          {verifying ? (
                            <Loader2 size={12} className="spin" />
                          ) : (
                            <CheckCircle2 size={12} />
                          )}
                          {verifying ? "校验中…" : "校验 Godot 工程"}
                        </button>
                      </div>

                      {verifyError && (
                        <div className="s4-alert" role="alert" data-testid="s4-godot-verify-error">
                          <AlertTriangle size={12} style={{ flexShrink: 0, marginTop: 1 }} />
                          <span>{verifyError}</span>
                        </div>
                      )}

                      {verifyResult && (
                        <div className="s4-box" data-testid="s4-godot-verify-result">
                          <div className="s4-section-title">
                            {verifyResult.ok && lintErrors.length === 0 ? (
                              <CheckCircle2 size={12} color="var(--green)" />
                            ) : (
                              <ShieldAlert size={12} color="var(--pin)" />
                            )}
                            <span>校验结果</span>
                            <span
                              className={`s4-badge ${
                                verifyResult.staticLint?.ok && lintErrors.length === 0 ? "ok" : "danger"
                              }`}
                            >
                              静态检查：{verifyResult.staticLint?.ok && lintErrors.length === 0 ? "通过" : `${lintErrors.length} 错误`}
                            </span>
                            {lintWarnings.length > 0 && (
                              <span className="s4-badge warn">{lintWarnings.length} 警告</span>
                            )}
                            <span
                              className={`s4-badge ${verifyResult.cliRan ? "ok" : "warn"}`}
                              data-testid="s4-godot-cli-ran-badge"
                            >
                              {verifyResult.cliRan
                                ? "CLI 已实跑"
                                : verifyResult.cliAvailable
                                  ? "CLI 未运行"
                                  : "未装 CLI（仅静态检查）"}
                            </span>
                          </div>

                          {!verifyResult.cliAvailable && (
                            <div className="s4-alert warn">
                              <AlertTriangle size={12} style={{ flexShrink: 0, marginTop: 1 }} />
                              <span>本机未安装 Godot CLI，本次仅执行静态 <code className="mono">res://</code> 断链与语法检查，未进行引擎命令行实跑。</span>
                            </div>
                          )}

                          {verifyResult.note && (
                            <div className="s4-hint-note">{verifyResult.note}</div>
                          )}

                          {(lintErrors.length > 0 || lintWarnings.length > 0 || verifyDiagnostics.length > 0) ? (
                            <div className="s4-issue-list" data-testid="s4-godot-verify-issues">
                              {[...lintErrors, ...lintWarnings, ...verifyDiagnostics].map((iss, idx) => (
                                <div
                                  key={`${iss.severity}-${idx}`}
                                  className={`s4-issue-item${
                                    iss.severity === "warn"
                                      ? " warn"
                                      : iss.severity === "info"
                                        ? " info"
                                        : ""
                                  }`}
                                >
                                  {(iss.code || iss.loc) && (
                                    <div className="s4-issue-head mono">
                                      {iss.code && <span>[{iss.code}]</span>}
                                      {iss.loc && <span>{iss.loc}</span>}
                                    </div>
                                  )}
                                  <div>{iss.message}</div>
                                </div>
                              ))}
                            </div>
                          ) : (
                            <div style={{ fontSize: 11, color: "var(--green)" }}>
                              未发现 <code className="mono">res://</code> 断链或静态错误。
                            </div>
                          )}
                        </div>
                      )}
                    </>
                  ) : (
                    <div className="s4-empty" data-testid="s4-godot-empty">
                      <Gamepad2 size={14} style={{ flexShrink: 0 }} />
                      <span>
                        当前工程未检测到 <code className="mono">project.godot</code>，并非 Godot 4 工程。打开或新建包含 <code className="mono">project.godot</code> 的项目后，可在此查看场景/脚本清单并执行 <code className="mono">res://</code> 断链校验。
                      </span>
                    </div>
                  )}
                </>
              ) : (
                <div className="s4-empty">暂无 Godot 4 检视数据，点击右上角刷新重试。</div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
