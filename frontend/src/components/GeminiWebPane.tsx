import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Copy,
  Download,
  Globe,
  Loader2,
  Magnet,
  MessageSquare,
  Play,
  Send,
  Sparkles,
  Unlink,
} from "lucide-react";
import { api } from "../api";
import type { McpGatewayStatus, Session } from "../types";

interface Props {
  widthPercent: number;
  projectId: string;
  activeSession: Session | null;
  mcpStatus: McpGatewayStatus | null;
  overlayOpen: boolean;
  lastStagedText: string;
  onSwitchToUnified: () => void;
  onSyncTextToGemini: () => void;
  onCopyLastText: () => void;
  onOpenMcpPopover: () => void;
  onToast: (msg: string) => void;
}

const DEFAULT_GEMINI_URL = "https://gemini.google.com/app";

export const GeminiWebPane: React.FC<Props> = ({
  widthPercent,
  projectId,
  activeSession,
  mcpStatus,
  overlayOpen,
  lastStagedText,
  onSwitchToUnified,
  onSyncTextToGemini,
  onCopyLastText,
  onOpenMcpPopover,
  onToast,
}) => {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const rafRef = useRef<number>(0);
  const autoLaunchedRef = useRef<boolean>(false);

  const [embedState, setEmbedState] = useState<{
    available: boolean;
    platformSupported: boolean;
    browserName: string;
    embedded: boolean;
    visible: boolean;
    attachedExisting: boolean;
    geminiTitle: string;
    existingCandidateTitle: string;
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const [ingestBusy, setIngestBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");

  const getSlotRect = useCallback(() => {
    const el = hostRef.current;
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {
      x: Math.round(r.left),
      y: Math.round(r.top),
      width: Math.max(0, Math.round(r.width)),
      height: Math.max(0, Math.round(r.height)),
      dpr: window.devicePixelRatio || 1,
    };
  }, []);

  const pushBounds = useCallback(
    async (opts?: { forceLaunch?: boolean; forceHide?: boolean }) => {
      const hide = Boolean(opts?.forceHide || overlayOpen || document.hidden);
      if (hide) {
        try {
          const st = await api.syncGeminiEmbedBounds({ visible: false });
          setEmbedState((prev) => ({
            available: prev?.available ?? true,
            platformSupported: prev?.platformSupported ?? true,
            browserName: st.browserName || prev?.browserName || "Google Chrome",
            embedded: st.embedded,
            visible: false,
            attachedExisting: st.attachedExisting,
            geminiTitle: st.geminiTitle,
            existingCandidateTitle: st.existingCandidateTitle,
          }));
        } catch {}
        return;
      }

      const rect = getSlotRect();
      if (!rect || rect.width < 80 || rect.height < 80) {
        await api.syncGeminiEmbedBounds({ visible: false }).catch(() => {});
        return;
      }

      const doLaunch = Boolean(opts?.forceLaunch);
      if (doLaunch) {
        setBusy(true);
        setErrorMsg("");
      }
      try {
        const st = await api.syncGeminiEmbedBounds({
          visible: true,
          ...rect,
          url: activeSession?.gemini_web_url || DEFAULT_GEMINI_URL,
          autoLaunch: doLaunch,
        });
        setEmbedState((prev) => ({
          available: prev?.available ?? true,
          platformSupported: prev?.platformSupported ?? true,
          browserName: st.browserName || prev?.browserName || "Google Chrome",
          embedded: st.embedded,
          visible: st.visible,
          attachedExisting: st.attachedExisting,
          geminiTitle: st.geminiTitle,
          existingCandidateTitle: st.existingCandidateTitle,
        }));
      } catch (err: any) {
        const msg = err?.message || "内嵌原生 Chrome 启动失败";
        setErrorMsg(msg);
        if (doLaunch) onToast(msg);
      } finally {
        if (doLaunch) setBusy(false);
      }
    },
    [overlayOpen, getSlotRect, activeSession?.gemini_web_url, onToast]
  );

  // Initial status probe + automatic single-window embed on mount
  useEffect(() => {
    window.dreamcraftShell?.setGeminiBounds({ visible: false, x: 0, y: 0, width: 0, height: 0 });
    let cancelled = false;
    (async () => {
      try {
        const st = await api.getGeminiEmbedStatus();
        if (cancelled) return;
        setEmbedState(st);
        if (st.platformSupported && !overlayOpen && !document.hidden) {
          if (st.embedded) {
            await pushBounds({ forceLaunch: false });
          } else if (!autoLaunchedRef.current && !st.existingCandidateTitle) {
            // Auto-launch clean genuine Chrome --app directly inside this left slot
            autoLaunchedRef.current = true;
            await pushBounds({ forceLaunch: true });
          }
        }
      } catch {}
    })();
    return () => {
      cancelled = true;
      api.syncGeminiEmbedBounds({ visible: false }).catch(() => {});
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Keep embedded Chrome viewport pixel-locked whenever divider drags, window resizes, or overlays open/close
  useEffect(() => {
    const el = hostRef.current;
    if (!el) return;

    const scheduleSync = () => {
      if (rafRef.current) window.cancelAnimationFrame(rafRef.current);
      rafRef.current = window.requestAnimationFrame(() => {
        void pushBounds({ forceLaunch: false });
      });
    };

    scheduleSync();
    const ro = new ResizeObserver(scheduleSync);
    ro.observe(el);
    window.addEventListener("resize", scheduleSync);
    document.addEventListener("visibilitychange", scheduleSync);

    return () => {
      if (rafRef.current) window.cancelAnimationFrame(rafRef.current);
      ro.disconnect();
      window.removeEventListener("resize", scheduleSync);
      document.removeEventListener("visibilitychange", scheduleSync);
    };
  }, [pushBounds, widthPercent, overlayOpen]);

  const handleAttachExisting = async () => {
    const rect = getSlotRect() || { x: 0, y: 76, width: 520, height: 760, dpr: window.devicePixelRatio || 1 };
    setBusy(true);
    setErrorMsg("");
    try {
      const st = await api.attachExistingGemini(rect);
      setEmbedState((prev) => ({
        available: prev?.available ?? true,
        platformSupported: true,
        browserName: prev?.browserName || "Chromium",
        embedded: st.embedded,
        visible: true,
        attachedExisting: st.attachedExisting,
        geminiTitle: st.geminiTitle,
        existingCandidateTitle: st.existingCandidateTitle,
      }));
      onToast(`已将「${st.attachedTitle || "Gemini 浏览器"}」无缝嵌合进左侧窗口（点「分离」可随时还原）`);
    } catch (err: any) {
      const msg = err?.message || "吸附已有 Gemini 窗口失败";
      setErrorMsg(msg);
      onToast(msg);
    } finally {
      setBusy(false);
    }
  };

  const handleDetach = async () => {
    setBusy(true);
    try {
      const wasAttached = Boolean(embedState?.attachedExisting);
      await api.detachGeminiEmbed(true);
      const st = await api.getGeminiEmbedStatus();
      setEmbedState(st);
      onToast(wasAttached ? "已分离并还原你的原浏览器窗口" : "已关闭内嵌的 Chrome Gemini 窗口");
    } catch (err: any) {
      onToast(err?.message || "分离失败");
    } finally {
      setBusy(false);
    }
  };

  const handleIngestLatest = async () => {
    setIngestBusy(true);
    try {
      const res = await api.ingestLatestDownload({
        projectId,
        sessionId: activeSession?.id || "",
      });
      onToast(`已收入画布并加入参考图雷达：${res.relPath}`);
    } catch (err: any) {
      onToast(err?.message || "未在下载目录找到新图片");
    } finally {
      setIngestBusy(false);
    }
  };

  const tunnelOk = Boolean(mcpStatus?.tunnel?.running && mcpStatus?.tunnel?.origin);
  const hasCalls = Boolean((mcpStatus?.recentCalls?.length || 0) > 0);
  const embedded = Boolean(embedState?.embedded);
  const hasExistingCand = Boolean(embedState?.existingCandidateTitle);

  return (
    <section
      className="chat-pane gemini-web-pane"
      style={{ width: `${widthPercent}%`, minWidth: 320, maxWidth: "70%" }}
    >
      {/* Unified Left Mode Switcher + Single-Window Native Chrome Controls */}
      <div className="chat-subbar gemini-web-bar">
        <div className="left-mode-switch" role="tablist" aria-label="对话模式切换">
          <button
            type="button"
            className="lms-btn"
            onClick={onSwitchToUnified}
            title="切回造梦工坊统一对话（Agy / Gemini CLI / Codex / Claude）"
          >
            <MessageSquare size={12} /> 统一对话
          </button>
          <button type="button" className="lms-btn active" title="当前：单窗口原生 Chrome 无缝嵌入模式">
            <Sparkles size={12} /> Gemini 网页
          </button>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
          {embedded ? (
            <button
              type="button"
              className="btn btn-ghost btn-xs"
              disabled={busy}
              onClick={handleDetach}
              title={
                embedState?.attachedExisting
                  ? "分离并还原你原来的浏览器窗口"
                  : "关闭当前内嵌的 Chrome Gemini 窗口"
              }
            >
              <Unlink size={10} /> 分离
            </button>
          ) : hasExistingCand ? (
            <button
              type="button"
              className="btn btn-primary btn-xs"
              disabled={busy}
              onClick={handleAttachExisting}
              title={`将已登录的「${embedState?.existingCandidateTitle}」无缝嵌合到本窗口左侧`}
            >
              <Magnet size={10} /> 吸附已有
            </button>
          ) : null}

          <button
            type="button"
            className="btn btn-ghost btn-xs"
            onClick={onSyncTextToGemini}
            title="复制最新项目进度与 3D 锚点并聚焦左侧 Gemini（直接 Ctrl+V）"
          >
            <Send size={10} /> 同步
          </button>

          {lastStagedText && (
            <button
              type="button"
              className="btn btn-ghost btn-icon sm"
              onClick={onCopyLastText}
              title="补复制刚才的 3D 坐标提示词"
            >
              <Copy size={11} />
            </button>
          )}

          <button
            type="button"
            className="btn btn-ghost btn-icon sm"
            disabled={ingestBusy}
            onClick={handleIngestLatest}
            title="一键收入刚下载的 Gemini 效果图到右侧画布（已开启自动监听）"
          >
            {ingestBusy ? <Loader2 size={11} className="spin" /> : <Download size={11} />}
          </button>

          <button
            type="button"
            className={`btn btn-xs ${tunnelOk ? "" : "btn-ghost"}`}
            onClick={onOpenMcpPopover}
            title="管理造梦工坊内置 MCP 网关与安全隧道"
          >
            <Globe size={11} color={hasCalls ? "var(--green)" : tunnelOk ? "var(--cyan)" : undefined} />
            {hasCalls ? "MCP已连" : tunnelOk ? "隧道就绪" : "连MCP"}
          </button>
        </div>
      </div>

      {/* Pixel-Locked Single-Window Native Chrome Viewport Slot */}
      <div ref={hostRef} className="gemini-web-host">
        {overlayOpen ? (
          <div className="gemini-web-placeholder">
            <Sparkles size={22} color="var(--accent)" />
            <div style={{ fontWeight: 600, fontSize: 13 }}>弹窗打开中（已暂隐内嵌 Gemini 防遮挡）</div>
            <div style={{ fontSize: 11.5, color: "var(--ink-3)", textAlign: "center", maxWidth: 280 }}>
              关闭弹窗或侧栏后，原生 Chrome Gemini 会立即恢复原位且保留当前对话。
            </div>
          </div>
        ) : embedded ? (
          <div className="gemini-web-placeholder">
            <Loader2 size={20} className="spin" color="var(--accent)" />
            <div style={{ fontWeight: 600, fontSize: 13 }}>原生 Chrome Gemini 已无缝嵌合在本窗左侧</div>
            <div style={{ fontSize: 11.5, color: "var(--ink-3)", textAlign: "center", maxWidth: 300 }}>
              拖动中间分栏线或窗口标题栏会实时随动；发消息、登录与 MCP 完全走本机真浏览器。
            </div>
          </div>
        ) : (
          <div className="gemini-web-fallback" style={{ maxWidth: 340 }}>
            <Sparkles size={24} color="var(--accent)" />
            <div style={{ fontWeight: 600, fontSize: 14, textAlign: "center" }}>
              单窗口原生嵌合真 Chrome Gemini
            </div>
            <div style={{ fontSize: 12, color: "var(--ink-2)", textAlign: "center", lineHeight: 1.6 }}>
              直接把你本机的<strong>真 Chrome / Chromium</strong> 裁掉边框无缝嵌进当前窗口左侧：零 Electron 风控、发消息 100% 正常、与右侧画布同窗一体。
            </div>

            {errorMsg && <div className="mcp-gw-err" style={{ width: "100%" }}>{errorMsg}</div>}

            <div style={{ display: "flex", flexDirection: "column", gap: 8, width: "100%", marginTop: 4 }}>
              {hasExistingCand && (
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  style={{ justifyContent: "center" }}
                  disabled={busy}
                  onClick={handleAttachExisting}
                >
                  {busy ? <Loader2 size={12} className="spin" /> : <Magnet size={12} />}
                  吸附当前已登录的 Gemini 窗口（推荐）
                </button>
              )}
              {hasExistingCand && (
                <div style={{ fontSize: 10.5, color: "var(--ink-3)", textAlign: "center", marginTop: -4 }}>
                  已检测到：{embedState?.existingCandidateTitle}
                </div>
              )}

              <button
                type="button"
                className={`btn btn-sm ${hasExistingCand ? "" : "btn-primary"}`}
                style={{ justifyContent: "center" }}
                disabled={busy}
                onClick={() => void pushBounds({ forceLaunch: true })}
              >
                {busy ? <Loader2 size={12} className="spin" /> : <Play size={11} />}
                在本窗口启动全新真 Chrome Gemini
              </button>

              <button
                type="button"
                className="btn btn-ghost btn-sm"
                style={{ justifyContent: "center" }}
                onClick={onOpenMcpPopover}
              >
                <Globe size={12} /> {tunnelOk ? "查看 / 复制 MCP 接入地址" : "先配置并启动内置 MCP + 隧道"}
              </button>
            </div>
          </div>
        )}
      </div>
    </section>
  );
};
