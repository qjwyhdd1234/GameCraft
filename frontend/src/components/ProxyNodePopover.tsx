import React, { useEffect, useMemo, useRef, useState } from "react";
import { Check, Globe, Loader2, RefreshCw, Search, Settings, Square, Zap } from "lucide-react";
import { api, CancelableOp, isAbortError } from "../api";
import type { NetworkConfig, NetworkProxyStatus, ProxyNodesResponse } from "../types";

interface Props {
  proxyStatus: NetworkProxyStatus | null;
  open: boolean;
  placement?: "bottom" | "top" | "island";
  hideTrigger?: boolean;
  onToggle: () => void;
  onClose: () => void;
  onRefreshStatus: () => Promise<void> | void;
  onSaveNetwork: (patch: Partial<NetworkConfig>) => Promise<void>;
  onOpenSettings: () => void;
  onToast: (msg: string) => void;
}

function delayTone(ms: number): "good" | "mid" | "bad" | "none" {
  if (!ms) return "none";
  if (ms < 0) return "bad";
  if (ms <= 180) return "good";
  if (ms <= 420) return "mid";
  return "bad";
}

export const ProxyNodePopover: React.FC<Props> = ({
  proxyStatus,
  open,
  placement = "bottom",
  hideTrigger = false,
  onToggle,
  onClose,
  onRefreshStatus,
  onSaveNetwork,
  onOpenSettings,
  onToast,
}) => {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const [data, setData] = useState<ProxyNodesResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [selectedGroup, setSelectedGroup] = useState("");
  const [search, setSearch] = useState("");
  const [switchingNode, setSwitchingNode] = useState("");
  const [testingDelay, setTestingDelay] = useState(false);
  const [liveDelays, setLiveDelays] = useState<Record<string, number>>({});
  const delayOpRef = useRef<CancelableOp | null>(null);

  useEffect(() => () => delayOpRef.current?.cancel(), []);

  const loadNodes = async () => {
    setLoading(true);
    try {
      const res = await api.getProxyNodes();
      setData(res);
      setSelectedGroup((cur) => {
        if (cur && (res.groups || []).some((g) => g.name === cur)) return cur;
        return res.activeGroup || res.groups?.[0]?.name || "";
      });
    } catch {
      setData(null);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (open) {
      loadNodes();
    }
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        onClose();
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [open, onClose]);

  const activeGroupObj = useMemo(
    () => (data?.groups || []).find((g) => g.name === selectedGroup) || data?.groups?.[0] || null,
    [data, selectedGroup]
  );

  const visibleNodes = useMemo(() => {
    const list = activeGroupObj?.nodes || [];
    const q = search.trim().toLowerCase();
    if (!q) return list;
    return list.filter((n) => n.name.toLowerCase().includes(q) || n.type.toLowerCase().includes(q));
  }, [activeGroupObj, search]);

  const handleSelectNode = async (groupName: string, nodeName: string) => {
    setSwitchingNode(nodeName);
    try {
      await api.selectProxyNode(groupName, nodeName);
      // Ensure proxyMode isn't stuck on direct when user explicitly picks a node
      if (proxyStatus?.mode === "direct") {
        await onSaveNetwork({ proxyMode: "system", clashGroup: groupName });
      }
      setData((prev) =>
        prev
          ? {
              ...prev,
              activeGroup: groupName,
              activeNode: nodeName,
              groups: prev.groups.map((g) => (g.name === groupName ? { ...g, now: nodeName } : g)),
            }
          : prev
      );
      await onRefreshStatus();
      onToast(`已切换「${groupName}」代理节点 → ${nodeName}`);
    } catch (e: any) {
      onToast(`切换节点失败：${e?.message || String(e)}`);
    } finally {
      setSwitchingNode("");
    }
  };

  const handleStopDelayTest = () => {
    delayOpRef.current?.cancel();
    delayOpRef.current = null;
    setTestingDelay(false);
    onToast("已手动停止代理节点测速");
  };

  const handleTestDelay = async () => {
    if (!activeGroupObj) return;
    delayOpRef.current?.cancel();
    const op = new CancelableOp("代理节点测速");
    delayOpRef.current = op;
    setTestingDelay(true);
    try {
      const res = await api.testProxyDelays(activeGroupObj.name, undefined, op.control);
      if (op.cancelled) return;
      if (res.ok && res.delays) {
        setLiveDelays((prev) => ({ ...prev, ...res.delays }));
        onToast(`已完成「${activeGroupObj.name}」延迟测速`);
      }
    } catch (e: any) {
      if (op.cancelled || isAbortError(e)) return;
      onToast(`测速失败：${e?.message || String(e)}`);
    } finally {
      if (delayOpRef.current === op) delayOpRef.current = null;
      if (!op.cancelled) setTestingDelay(false);
    }
  };

  const mode = proxyStatus?.mode || "system";
  const isDirect = mode === "direct";
  const hasEffective = Boolean(proxyStatus?.effectiveProxy) && !isDirect;
  const activeNodeName = proxyStatus?.activeNode || data?.activeNode || "";
  const activeDelay = (activeNodeName ? liveDelays[activeNodeName] : 0) || proxyStatus?.activeDelayMs || 0;
  const portSuffix = proxyStatus?.effectiveProxy?.match(/:(\d+)$/)?.[1] || "";

  const pillLabel = isDirect
    ? "直连"
    : activeNodeName
      ? activeNodeName
      : hasEffective
        ? `自动代理${portSuffix ? ` · ${portSuffix}` : ""}`
        : "未连代理";

  const isTop = placement === "top";
  const isIsland = placement === "island";

  return (
    <div className="popover-wrap" ref={wrapRef}>
      {!hideTrigger && (
        <button
          type="button"
          className={`${isTop ? "tb-dot-btn" : "sb-item"} ${hasEffective ? "online" : ""}`}
          onClick={onToggle}
          title={
            hasEffective
              ? `${pillLabel}${activeDelay > 0 ? ` · ${activeDelay}ms` : ""} (${proxyStatus?.effectiveProxy}) · 点击切换代理节点`
              : "点击查看代理状态或选择节点"
          }
        >
          <span className={`sb-dot ${hasEffective ? "online" : ""}`} />
          {!isTop && <Globe size={11} />}
          <span className="sb-proxy-name">{isTop ? (isDirect ? "直连" : "代理") : pillLabel}</span>
          {!isTop && hasEffective && activeDelay > 0 && (
            <span className={`proxy-delay-mini ${delayTone(activeDelay)}`}>{activeDelay}ms</span>
          )}
        </button>
      )}

      {open && (
        <div
          className={`proxy-popover ${isTop ? "down" : ""} ${isIsland ? "island-center" : ""}`}
          onMouseDown={(e) => e.stopPropagation()}
        >
          <div className="proxy-pop-head">
            <div style={{ minWidth: 0 }}>
              <div style={{ fontSize: 12.5, fontWeight: 650, color: "var(--ink)", display: "flex", alignItems: "center", gap: 6 }}>
                <span>代理节点</span>
                {hasEffective && (
                  <span className="update-badge-inline">
                    {proxyStatus?.source === "local_client_auto" ? "免开系统代理" : "已自动接管"}
                  </span>
                )}
              </div>
              <div className="mono" style={{ fontSize: 10.5, color: "var(--ink-3)", marginTop: 1 }}>
                {hasEffective
                  ? `${proxyStatus?.clientName || "本地代理"} · ${proxyStatus?.effectiveProxy}`
                  : isDirect
                    ? "当前直连模式"
                    : "未检测到运行中的本地代理端口"}
              </div>
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 4, flexShrink: 0 }}>
              {data?.connected && (
                testingDelay ? (
                  <button
                    type="button"
                    className="btn btn-danger-ghost btn-sm"
                    style={{ height: 24, padding: "0 8px", fontSize: 11 }}
                    onClick={handleStopDelayTest}
                    title="立即停止延迟测速"
                  >
                    <Square size={9} fill="currentColor" />
                    停止
                  </button>
                ) : (
                  <button
                    type="button"
                    className="btn btn-sm"
                    style={{ height: 24, padding: "0 8px", fontSize: 11 }}
                    onClick={handleTestDelay}
                    title="测试当前策略组节点延迟"
                  >
                    <Zap size={11} color="var(--amber)" />
                    测速
                  </button>
                )
              )}
              <button
                type="button"
                className="btn btn-ghost btn-icon sm"
                onClick={() => {
                  onRefreshStatus();
                  loadNodes();
                }}
                title="刷新代理与节点列表"
              >
                <RefreshCw size={12} className={loading ? "spin" : ""} />
              </button>
              <button
                type="button"
                className="btn btn-ghost btn-icon sm"
                onClick={() => {
                  onClose();
                  onOpenSettings();
                }}
                title="代理高级设置"
              >
                <Settings size={12} />
              </button>
            </div>
          </div>

          {/* Quick Mode Switcher */}
          <div className="proxy-pop-bar">
            <div className="seg-pill" style={{ flex: 1 }}>
              <button
                type="button"
                style={{ flex: 1, justifyContent: "center" }}
                className={mode === "system" ? "active" : ""}
                onClick={async () => {
                  await onSaveNetwork({ proxyMode: "system" });
                  await onRefreshStatus();
                  onToast("已切换为自动代理（免开系统代理）");
                }}
              >
                自动代理
              </button>
              <button
                type="button"
                style={{ flex: 1, justifyContent: "center" }}
                className={mode === "direct" ? "active" : ""}
                onClick={async () => {
                  await onSaveNetwork({ proxyMode: "direct" });
                  await onRefreshStatus();
                  onToast("已切换为直连模式");
                }}
              >
                直连
              </button>
            </div>
          </div>

          {/* Dedicated Per-Node Listeners (if user configured custom Clash listeners e.g. 7896) */}
          {(data?.listeners || proxyStatus?.listeners || []).length > 0 && (
            <div className="proxy-listeners-row">
              <span style={{ fontSize: 10.5, color: "var(--ink-3)", flexShrink: 0 }}>专属端口:</span>
              {(data?.listeners || proxyStatus?.listeners || []).map((ln) => {
                const isUsing = mode === "manual" && proxyStatus?.effectiveProxy === ln.proxyUrl;
                return (
                  <button
                    key={`${ln.port}_${ln.name}`}
                    type="button"
                    className={`pick-mini ${isUsing ? "use active" : ""}`}
                    onClick={async () => {
                      await onSaveNetwork({ proxyMode: "manual", proxyUrl: ln.proxyUrl });
                      await onRefreshStatus();
                      onToast(`已独占绑定端口 ${ln.port} (${ln.proxy || ln.name})`);
                    }}
                    title={`仅 GameCraft 走 ${ln.proxyUrl} (${ln.proxy || ln.name})，不影响其他软件`}
                  >
                    {ln.proxy || ln.name || `:${ln.port}`} · {ln.port}
                  </button>
                );
              })}
            </div>
          )}

          {loading && !data ? (
            <div style={{ padding: 24, textAlign: "center", color: "var(--ink-3)", fontSize: 12 }}>
              <Loader2 size={15} className="spin" style={{ verticalAlign: -3, marginRight: 6 }} />
              正在连接本地代理控制器…
            </div>
          ) : data?.connected && data.groups.length > 0 ? (
            <>
              {/* Strategy Group Tabs (AI / Google / Main first) */}
              <div className="proxy-group-strip">
                {data.groups.map((g) => (
                  <button
                    key={g.name}
                    type="button"
                    className={`proxy-group-tab ${activeGroupObj?.name === g.name ? "active" : ""}`}
                    onClick={() => setSelectedGroup(g.name)}
                    title={`${g.name} · 当前：${g.now}`}
                  >
                    {g.name}
                  </button>
                ))}
              </div>

              {/* Search Filter */}
              <div className="proxy-search-wrap">
                <Search size={12} color="var(--ink-3)" />
                <input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder={`筛选「${activeGroupObj?.name || ""}」内 ${activeGroupObj?.count || 0} 个节点…`}
                />
              </div>

              {/* Scrollable Node List */}
              <div className="proxy-node-list">
                {visibleNodes.length === 0 ? (
                  <div style={{ padding: 16, textAlign: "center", fontSize: 11.5, color: "var(--ink-3)" }}>
                    无匹配节点
                  </div>
                ) : (
                  visibleNodes.map((n) => {
                    const isCurrent = activeGroupObj?.now === n.name;
                    const delay = liveDelays[n.name] ?? n.delayMs;
                    const tone = delayTone(delay);
                    return (
                      <button
                        key={n.name}
                        type="button"
                        className={`proxy-node-row ${isCurrent ? "active" : ""}`}
                        disabled={Boolean(switchingNode)}
                        onClick={() => activeGroupObj && handleSelectNode(activeGroupObj.name, n.name)}
                      >
                        <span className="proxy-node-check">
                          {switchingNode === n.name ? (
                            <Loader2 size={12} className="spin" color="var(--accent)" />
                          ) : isCurrent ? (
                            <Check size={12} color="var(--green)" />
                          ) : null}
                        </span>
                        <span className="proxy-node-label" title={n.name}>
                          {n.name}
                        </span>
                        {n.type && !n.isMeta && <span className="proxy-node-type">{n.type}</span>}
                        {delay !== 0 && (
                          <span className={`proxy-delay-tag ${tone}`}>
                            {delay < 0 ? "超时" : `${delay}ms`}
                          </span>
                        )}
                      </button>
                    );
                  })
                )}
              </div>
            </>
          ) : (
            <div style={{ padding: "14px 12px", fontSize: 11.5, color: "var(--ink-2)", lineHeight: 1.6 }}>
              {hasEffective ? (
                <>
                  已自动接入本地代理 <code className="mono">{proxyStatus?.effectiveProxy}</code>（无需开启系统代理）。
                  <div style={{ color: "var(--ink-3)", marginTop: 4 }}>
                    若需在软件内直接切换节点，请使用 Clash Verge Rev / ClashX / Mihomo，或在设置中填写外部控制端口。
                  </div>
                </>
              ) : (
                <>
                  未检测到运行中的本地代理客户端。打开 <strong>Clash Verge / ClashX / v2rayN</strong> 后（无需打开系统代理开关），点击右上角刷新即可自动接管并选节点。
                </>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
