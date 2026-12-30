import React, { useEffect, useRef, useState } from "react";
import { Check, ExternalLink, Loader2, RefreshCw, UserRound } from "lucide-react";
import { api } from "../api";
import type { CockpitAccountsResponse } from "../types";

interface Props {
  status: CockpitAccountsResponse | null;
  open: boolean;
  placement?: "footer" | "island";
  hideTrigger?: boolean;
  onToggle: () => void;
  onClose: () => void;
  onStatusChange: (next: CockpitAccountsResponse) => void;
  onAfterSwitch: () => void;
  onToast: (msg: string) => void;
}

function shortEmailLabel(email: string): string {
  const s = (email || "").trim();
  if (!s) return "";
  const user = s.includes("@") ? s.split("@")[0] : s;
  return user.length > 14 ? `${user.slice(0, 12)}…` : user;
}

export const CockpitAccountPopover: React.FC<Props> = ({
  status,
  open,
  placement = "footer",
  hideTrigger = false,
  onToggle,
  onClose,
  onStatusChange,
  onAfterSwitch,
  onToast,
}) => {
  const isIsland = placement === "island";
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const [loading, setLoading] = useState(false);
  const [switchingId, setSwitchingId] = useState("");
  const [launching, setLaunching] = useState(false);
  const [runtimeTarget, setRuntimeTarget] = useState<"antigravity" | "antigravity_ide">("antigravity");

  const refreshAccounts = async () => {
    setLoading(true);
    try {
      const res = await api.getCockpitAccounts();
      onStatusChange(res);
    } catch {
      // keep previous status
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (open) {
      void refreshAccounts();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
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

  const handleSwitch = async (accountId: string, email: string) => {
    if (switchingId) return;
    setSwitchingId(accountId);
    try {
      const res = await api.switchCockpitAccount({
        accountId,
        runtimeTarget,
        launchOnSwitch: false,
      });
      onStatusChange(res);
      onAfterSwitch();
      onToast(`已切换 Antigravity 账号 → ${res.switchedEmail || email}`);
    } catch (err: any) {
      onToast(`切号失败：${err?.message || String(err)}`);
    } finally {
      setSwitchingId("");
    }
  };

  const handleLaunchCockpit = async () => {
    setLaunching(true);
    try {
      await api.launchCockpitApp();
      onToast("正在启动 Cockpit Tools，稍候自动刷新账号列表…");
      setTimeout(() => {
        void refreshAccounts();
      }, 2200);
    } catch (err: any) {
      onToast(err?.message || "启动 Cockpit Tools 失败");
    } finally {
      setLaunching(false);
    }
  };

  const running = Boolean(status?.running);
  const accounts = status?.accounts || [];
  const curEmail = status?.currentEmail || "";
  const pillLabel = running
    ? shortEmailLabel(curEmail) || `AGY (${accounts.length})`
    : "AGY 切号";

  return (
    <div className="popover-wrap" ref={wrapRef}>
      {!hideTrigger && (
        <button
          type="button"
          className={`sb-item ${running ? "online" : ""}`}
          onClick={onToggle}
          title={
            running
              ? `Antigravity 当前账号：${curEmail || "未知"}（via Cockpit Tools v${status?.version || ""}，点击切换账号）`
              : "点击通过 Cockpit Tools 一键切换 Antigravity 账号"
          }
        >
          <span className={`sb-dot ${running ? "online" : ""}`} />
          <UserRound size={11} />
          <span className="sb-proxy-name">{pillLabel}</span>
        </button>
      )}

      {open && (
        <div
          className={`proxy-popover ${isIsland ? "island-center" : ""}`}
          style={{ width: 340 }}
          onMouseDown={(e) => e.stopPropagation()}
        >
          <div className="proxy-pop-head">
            <div style={{ minWidth: 0 }}>
              <div style={{ fontSize: 12.5, fontWeight: 650, color: "var(--ink)", display: "flex", alignItems: "center", gap: 6 }}>
                <span>Antigravity 账号切换</span>
                {running && (
                  <span className="update-badge-inline">
                    Cockpit{status?.version ? ` v${status.version}` : ""}
                  </span>
                )}
              </div>
              <div className="mono" style={{ fontSize: 10.5, color: "var(--ink-3)", marginTop: 1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {running
                  ? curEmail || `已连接 ws://127.0.0.1:${status?.wsPort || 19528}`
                  : status?.error || "Cockpit Tools 未运行"}
              </div>
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 4, flexShrink: 0 }}>
              <button
                type="button"
                className="btn btn-ghost btn-icon sm"
                onClick={() => void refreshAccounts()}
                title="刷新账号列表"
              >
                <RefreshCw size={12} className={loading ? "spin" : ""} />
              </button>
            </div>
          </div>

          {running ? (
            <>
              <div style={{ display: "flex", alignItems: "center", gap: 6, padding: "6px 10px 4px", borderBottom: "1px solid var(--border)" }}>
                <span style={{ fontSize: 10.5, color: "var(--ink-3)", flexShrink: 0 }}>切换目标</span>
                <button
                  type="button"
                  className={`btn btn-xs ${runtimeTarget === "antigravity" ? "btn-primary" : "btn-ghost"}`}
                  style={{ height: 22, padding: "0 8px", fontSize: 10.5 }}
                  onClick={() => setRuntimeTarget("antigravity")}
                  title="切换 Antigravity 2.0 / agy CLI 账号（后台静默切号，不强弹窗口）"
                >
                  Antigravity / CLI
                </button>
                <button
                  type="button"
                  className={`btn btn-xs ${runtimeTarget === "antigravity_ide" ? "btn-primary" : "btn-ghost"}`}
                  style={{ height: 22, padding: "0 8px", fontSize: 10.5 }}
                  onClick={() => setRuntimeTarget("antigravity_ide")}
                  title="切换 Antigravity IDE 编辑器账号"
                >
                  Antigravity IDE
                </button>
              </div>

              <div className="proxy-node-list" style={{ maxHeight: 260, padding: "6px" }}>
                {accounts.length === 0 ? (
                  <div style={{ padding: "14px 8px", textAlign: "center", fontSize: 11.5, color: "var(--ink-3)" }}>
                    Cockpit Tools 中暂无 Antigravity 账号，请先在 Cockpit Tools 添加账号。
                  </div>
                ) : (
                  accounts.map((acc) => {
                    const isBusy = switchingId === acc.id;
                    return (
                      <button
                        key={acc.id}
                        type="button"
                        className={`proxy-node-row ${acc.isCurrent ? "active" : ""}`}
                        disabled={Boolean(switchingId) || acc.disabled}
                        onClick={() => void handleSwitch(acc.id, acc.email)}
                        style={{
                          opacity: acc.disabled ? 0.5 : 1,
                          justifyContent: "space-between",
                        }}
                        title={
                          acc.disabled
                            ? "该账号已在 Cockpit Tools 中禁用"
                            : acc.isCurrent
                              ? `当前已激活：${acc.email}（点击可重新同步切号）`
                              : `点击切换到 ${acc.email}`
                        }
                      >
                        <div style={{ display: "flex", alignItems: "center", gap: 7, minWidth: 0 }}>
                          {isBusy ? (
                            <Loader2 size={12} className="spin" color="var(--accent)" />
                          ) : acc.isCurrent ? (
                            <Check size={12} color="var(--green)" />
                          ) : (
                            <span style={{ width: 12, display: "inline-block" }} />
                          )}
                          <div style={{ minWidth: 0, textAlign: "left" }}>
                            <div className="mono" style={{ fontSize: 11.5, color: "var(--ink)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                              {acc.email}
                            </div>
                            {acc.name && acc.name !== acc.email && (
                              <div style={{ fontSize: 10, color: "var(--ink-3)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                                {acc.name}
                              </div>
                            )}
                          </div>
                        </div>
                        <div style={{ display: "flex", alignItems: "center", gap: 4, flexShrink: 0 }}>
                          {acc.tierLabel && (
                            <span
                              className="mono"
                              style={{
                                fontSize: 9.5,
                                padding: "1px 5px",
                                borderRadius: 4,
                                background: "var(--bg-elevated)",
                                color: acc.tierLabel === "ULTRA" ? "var(--amber)" : "var(--accent)",
                                fontWeight: 650,
                              }}
                            >
                              {acc.tierLabel}
                            </span>
                          )}
                          {acc.disabled && (
                            <span style={{ fontSize: 9.5, color: "#e11d48" }}>已禁用</span>
                          )}
                        </div>
                      </button>
                    );
                  })
                )}
              </div>
            </>
          ) : (
            <div style={{ padding: "14px 12px", display: "flex", flexDirection: "column", gap: 8, alignItems: "center" }}>
              <div style={{ fontSize: 11.5, color: "var(--ink-2)", textAlign: "center", lineHeight: 1.5 }}>
                未连接到 Cockpit Tools 本地服务（`127.0.0.1:{status?.wsPort || 19528}`）。打开 Cockpit Tools 后即可在 GameCraft 内一键切换 Antigravity 账号。
              </div>
              {status?.installed && (
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  disabled={launching}
                  onClick={() => void handleLaunchCockpit()}
                >
                  {launching ? <Loader2 size={12} className="spin" /> : <ExternalLink size={12} />}
                  启动 Cockpit Tools
                </button>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
