import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Copy,
  Download,
  ExternalLink,
  Globe,
  ImagePlus,
  Loader2,
  Magnet,
  MessageSquare,
  PanelRightOpen,
  Play,
  RotateCw,
  Send,
  Sparkles,
  Unlink,
} from "lucide-react";
import { api } from "../api";
import {
  CANVAS_DRAG_ACTIVE_EVENT,
  POINTER_DRAG_CHAT_EVENT,
  POINTER_DROP_CHAT_EVENT,
  readNativeCanvasDrag,
  setActiveDragItem,
  type DreamcraftDragItem,
} from "../dragBridge";
import type { McpGatewayStatus, Session } from "../types";

interface Props {
  widthPercent: number;
  pinnedWidthPx?: number | null;
  rightCollapsed?: boolean;
  projectId: string;
  activeSession: Session | null;
  mcpStatus: McpGatewayStatus | null;
  overlayOpen: boolean;
  lastStagedText: string;
  onSwitchToUnified: () => void;
  onExpandRight?: () => void;
  onDropItemToGemini?: (item: DreamcraftDragItem) => void;
  onSyncTextToGemini: () => void;
  onCopyLastText: () => void;
  onOpenMcpPopover: () => void;
  onToast: (msg: string) => void;
}

const DEFAULT_GEMINI_URL = "https://gemini.google.com/app";

export const GeminiWebPane: React.FC<Props> = ({
  widthPercent,
  pinnedWidthPx = null,
  rightCollapsed = false,
  projectId,
  activeSession,
  mcpStatus,
  overlayOpen,
  lastStagedText,
  onSwitchToUnified,
  onExpandRight,
  onDropItemToGemini,
  onSyncTextToGemini,
  onCopyLastText,
  onOpenMcpPopover,
  onToast,
}) => {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const rafRef = useRef<number>(0);
  const autoLaunchedRef = useRef<boolean>(false);
  const syncInFlightRef = useRef<boolean>(false);
  const pendingSyncRef = useRef<{ forceLaunch?: boolean; forceHide?: boolean } | null>(null);
  const dropCbRef = useRef(onDropItemToGemini);
  dropCbRef.current = onDropItemToGemini;

  const [embedState, setEmbedState] = useState<{
    available: boolean;
    platformSupported: boolean;
    embedMode?: string;
    browserName: string;
    embedded: boolean;
    visible: boolean;
    attachedExisting: boolean;
    geminiTitle: string;
    existingCandidateTitle: string;
    proxyUsed?: string;
    lastError?: string;
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const [ingestBusy, setIngestBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [dragReadyItem, setDragReadyItem] = useState<DreamcraftDragItem | null>(null);
  const [dragOver, setDragOver] = useState(false);

  // Temporarily park native Chrome HWND whenever the user drags a Canvas/Filmstrip image so WebView2 catches the drop!
  useEffect(() => {
    const onActive = (e: Event) => {
      const item = (e as CustomEvent<DreamcraftDragItem | null>).detail || null;
      setDragReadyItem(item);
      if (!item) setDragOver(false);
    };
    const onPtrDrag = (e: Event) => {
      const item = (e as CustomEvent<DreamcraftDragItem | null>).detail || null;
      if (item) {
        setDragReadyItem(item);
        setDragOver(true);
      } else {
        setDragOver(false);
      }
    };
    const onPtrDrop = (e: Event) => {
      const item = (e as CustomEvent<DreamcraftDragItem>).detail;
      setDragReadyItem(null);
      setDragOver(false);
      if (item && dropCbRef.current) {
        dropCbRef.current(item);
      }
    };
    window.addEventListener(CANVAS_DRAG_ACTIVE_EVENT, onActive);
    window.addEventListener(POINTER_DRAG_CHAT_EVENT, onPtrDrag);
    window.addEventListener(POINTER_DROP_CHAT_EVENT, onPtrDrop);
    return () => {
      window.removeEventListener(CANVAS_DRAG_ACTIVE_EVENT, onActive);
      window.removeEventListener(POINTER_DRAG_CHAT_EVENT, onPtrDrag);
      window.removeEventListener(POINTER_DROP_CHAT_EVENT, onPtrDrop);
    };
  }, []);

  const hideNativeChrome = overlayOpen || Boolean(dragReadyItem);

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
      if (syncInFlightRef.current && !opts?.forceLaunch) {
        pendingSyncRef.current = {
          forceLaunch: Boolean(pendingSyncRef.current?.forceLaunch || opts?.forceLaunch),
          forceHide: opts?.forceHide ?? pendingSyncRef.current?.forceHide,
        };
        return;
      }
      syncInFlightRef.current = true;
      try {
        const hide = Boolean(opts?.forceHide || hideNativeChrome || document.hidden);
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
            embedMode: st.embedMode || prev?.embedMode,
            browserName: st.browserName || prev?.browserName || "Google Chrome",
            embedded: st.embedded,
            visible: st.visible,
            attachedExisting: st.attachedExisting,
            geminiTitle: st.geminiTitle,
            existingCandidateTitle: st.existingCandidateTitle,
            proxyUsed: st.proxyUsed ?? prev?.proxyUsed,
            lastError: st.lastError ?? prev?.lastError,
          }));
        } catch (err: any) {
          const msg = err?.message || "内嵌原生 Chrome 启动失败";
          setErrorMsg(msg);
          if (doLaunch) onToast(msg);
        } finally {
          if (doLaunch) setBusy(false);
        }
      } finally {
        syncInFlightRef.current = false;
        const queued = pendingSyncRef.current;
        if (queued) {
          pendingSyncRef.current = null;
          void pushBounds(queued);
        }
      }
    },
    [hideNativeChrome, getSlotRect, activeSession?.gemini_web_url, onToast]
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
  }, [pushBounds, widthPercent, rightCollapsed, hideNativeChrome]);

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
      const wasMacNative = embedState?.embedMode === "wkwebview";
      await api.detachGeminiEmbed(true);
      const st = await api.getGeminiEmbedStatus();
      setEmbedState(st);
      onToast(
        wasAttached
          ? "已分离并还原你的原浏览器窗口"
          : wasMacNative
            ? "已关闭内嵌的原生 Gemini 视图"
            : "已关闭内嵌的 Chrome Gemini 窗口"
      );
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

  const handleMacDock = async () => {
    setBusy(true);
    setErrorMsg("");
    try {
      const res = await api.openGeminiDock({
        url: activeSession?.gemini_web_url || DEFAULT_GEMINI_URL,
        ratio: 0.38,
      });
      onToast(
        res.launchedNew
          ? `已用 ${res.browserName} 左贴靠打开 Gemini，GameCraft 已对齐右侧`
          : `已重新左右对齐 ${res.browserName} Gemini（左）与 GameCraft（右）`
      );
    } catch (err: any) {
      const msg = err?.message || "启动 Chrome Gemini 并排失败";
      setErrorMsg(msg);
      onToast(msg);
    } finally {
      setBusy(false);
    }
  };

  const handleReload = async () => {
    try {
      await api.reloadGeminiEmbed();
      onToast("已刷新内嵌 Gemini 网页（并同步最新代理设置）");
    } catch (err: any) {
      onToast(err?.message || "刷新失败");
    }
  };

  const handleOpenExternalChrome = async () => {
    try {
      await api.openGeminiDock({ url: activeSession?.gemini_web_url || DEFAULT_GEMINI_URL });
      onToast("已在外部 Chrome 打开 Gemini 网页");
    } catch (err: any) {
      onToast(err?.message || "打开外部 Chrome 失败");
    }
  };

  const tunnelOk = Boolean(mcpStatus?.tunnel?.running && mcpStatus?.tunnel?.origin);
  const mcpConnected = Boolean(
    (mcpStatus?.recentCalls?.length || 0) > 0 ||
      (mcpStatus?.oauthTokensCount || 0) > 0 ||
      (mcpStatus?.recentHttp || []).some(
        (h) => h.method === "POST" && h.path === "/mcp" && (h.status === 200 || h.status === 202)
      )
  );
  const embedded = Boolean(embedState?.embedded);
  const platformEmbedSupported = embedState ? Boolean(embedState.platformSupported) : true;
  const hasExistingCand = Boolean(embedState?.existingCandidateTitle);
  const isMacNative = embedState?.embedMode === "wkwebview";

  const handleNativeDrop = (e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    const item = readNativeCanvasDrag(e) || dragReadyItem;
    setActiveDragItem(null);
    setDragReadyItem(null);
    setDragOver(false);
    if (item && onDropItemToGemini) {
      onDropItemToGemini(item);
    }
  };

  return (
    <section
      className={`chat-pane gemini-web-pane ${dragOver || dragReadyItem ? "is-drop-target" : ""} ${rightCollapsed && pinnedWidthPx == null ? "is-expanded-full" : ""}`}
      style={
        pinnedWidthPx != null
          ? { width: `${pinnedWidthPx}px`, flex: `0 0 ${pinnedWidthPx}px`, minWidth: 320 }
          : { width: `${widthPercent}%`, minWidth: 320 }
      }
      onTransitionEnd={(e) => {
        if (e.propertyName === "width") void pushBounds({ forceLaunch: false });
      }}
      onDragOver={(e) => {
        if (!dragReadyItem) return;
        e.preventDefault();
        if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
        if (!dragOver) setDragOver(true);
      }}
      onDragLeave={(e) => {
        if (e.currentTarget.contains(e.relatedTarget as Node | null)) return;
        setDragOver(false);
      }}
      onDrop={handleNativeDrop}
    >
      {/* Ultra-slim Chrome Embed Controls (return pill + Chrome attach/sync) */}
      <div className="chat-subbar gemini-web-bar compact">
        <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0, color: "var(--ink-3)", fontSize: 11.5 }}>
          <button
            type="button"
            className="btn btn-ghost btn-xs"
            style={{ color: "var(--ink-2)", paddingLeft: 5, paddingRight: 7 }}
            onClick={onSwitchToUnified}
            title="切回 GameCraft 标准对话（可在底部模型选择器随时切回）"
          >
            <MessageSquare size={10} /> 返回标准对话
          </button>
          <span style={{ opacity: 0.35 }}>·</span>
          <Sparkles size={11} />
          <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
            {embedded ? embedState?.geminiTitle || "原生 Chrome Gemini" : "Gemini 网页同窗"}
          </span>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 4, flexShrink: 0 }}>
          {embedded && isMacNative && (
            <button
              type="button"
              className="btn btn-ghost btn-icon sm"
              disabled={busy}
              onClick={handleReload}
              title="刷新内嵌 Gemini 网页（重新检测本机代理）"
            >
              <RotateCw size={10} />
            </button>
          )}
          {embedded ? (
            <button
              type="button"
              className="btn btn-ghost btn-xs"
              disabled={busy}
              onClick={handleDetach}
              title={
                embedState?.attachedExisting
                  ? "分离并还原你原来的浏览器窗口"
                  : isMacNative
                    ? "关闭当前内嵌的原生 Gemini 视图"
                    : "关闭当前内嵌的 Chrome Gemini 窗口"
              }
            >
              <Unlink size={10} /> 分离
            </button>
          ) : hasExistingCand ? (
            <button
              type="button"
              className="btn btn-sm"
              style={{ height: 22, padding: "0 8px", fontSize: 11 }}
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
            title={
              isMacNative
                ? "复制最新项目进度与 3D 锚点并聚焦左侧 Gemini（直接 ⌘V）"
                : "复制最新项目进度与 3D 锚点并聚焦左侧 Gemini（直接 Ctrl+V）"
            }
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
        </div>
      </div>

      {/* Pixel-Locked Single-Window Native Chrome Viewport Slot */}
      <div ref={hostRef} className="gemini-web-host">
        {dragReadyItem ? (
          <div className="gemini-web-placeholder gemini-drop-ready">
            <ImagePlus size={28} color="var(--accent)" />
            <div style={{ fontWeight: 650, fontSize: 14 }}>
              {dragOver
                ? `松开即可将「${dragReadyItem.name}」自动贴进 Gemini`
                : `拖到这里松开 · 直接放进 Gemini 对话`}
            </div>
            <div style={{ fontSize: 11.5, color: "var(--ink-3)", textAlign: "center", maxWidth: 300 }}>
              松手后会自动恢复内嵌 Gemini 窗口并把图片自动粘贴到输入框（同时保留在剪贴板）。
            </div>
          </div>
        ) : overlayOpen ? (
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
            <div style={{ fontWeight: 600, fontSize: 13 }}>
              {isMacNative ? "原生 Gemini 网页已无缝嵌合在本窗左侧" : "原生 Chrome Gemini 已无缝嵌合在本窗左侧"}
            </div>
            <div style={{ fontSize: 11.5, color: "var(--ink-3)", textAlign: "center", maxWidth: 300 }}>
              {isMacNative
                ? "与主窗口一体随动，零双标题栏与层级遮挡；支持 ⌘V 粘贴图文与下载自动入画布。"
                : "拖动中间分栏线或窗口标题栏会实时随动；发消息、登录与 MCP 完全走本机真浏览器。"}
            </div>
          </div>
        ) : !platformEmbedSupported ? (
          <div className="gemini-web-fallback" style={{ maxWidth: 340 }}>
            <Sparkles size={24} color="var(--accent)" />
            <div style={{ fontWeight: 600, fontSize: 14, textAlign: "center" }}>
              macOS 原生 Chrome 左右并排联控
            </div>
            <div style={{ fontSize: 12, color: "var(--ink-2)", textAlign: "center", lineHeight: 1.6 }}>
              macOS 系统隔离各应用窗口，点击下方按钮会用本机 <strong>Chrome --app</strong> 极简窗贴靠左侧并自动把 GameCraft 对齐右侧（发消息、登录、生图 100% 原生，如需单窗也可双击 <code>启动单窗一体版_Mac.command</code>）。
            </div>

            {errorMsg && <div className="mcp-gw-err" style={{ width: "100%" }}>{errorMsg}</div>}

            <div style={{ display: "flex", flexDirection: "column", gap: 8, width: "100%", marginTop: 4 }}>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                style={{ justifyContent: "center" }}
                disabled={busy}
                onClick={handleMacDock}
              >
                {busy ? <Loader2 size={12} className="spin" /> : <Play size={11} />}
                左贴靠打开 / 对齐 Chrome Gemini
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
        ) : (
          <div className="gemini-web-fallback" style={{ maxWidth: 340 }}>
            <Sparkles size={24} color="var(--accent)" />
            <div style={{ fontWeight: 600, fontSize: 14, textAlign: "center" }}>
              {isMacNative ? "macOS 单窗口原生内嵌 Gemini 网页" : "单窗口原生嵌合真 Chrome Gemini"}
            </div>
            <div style={{ fontSize: 12, color: "var(--ink-2)", textAlign: "center", lineHeight: 1.6 }}>
              {isMacNative ? (
                <>
                  直接在本窗口左侧嵌入 <strong>macOS 原生 WebKit</strong> 独立持久化视图：零双标题栏、零遮挡、自动继承本机代理、与右侧画布同窗一体。
                </>
              ) : (
                <>
                  直接把你本机的<strong>真 Chrome / Chromium</strong> 裁掉边框无缝嵌进当前窗口左侧：零 Electron 风控、发消息 100% 正常、与右侧画布同窗一体。
                </>
              )}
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
                {isMacNative ? "在本窗口启动原生内嵌 Gemini" : "在本窗口启动全新真 Chrome Gemini"}
              </button>

              {isMacNative && (
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  style={{ justifyContent: "center" }}
                  disabled={busy}
                  onClick={handleOpenExternalChrome}
                >
                  <ExternalLink size={11} /> 改在外部 Chrome 独立窗口打开
                </button>
              )}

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
