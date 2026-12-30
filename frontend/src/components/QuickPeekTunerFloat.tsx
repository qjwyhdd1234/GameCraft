import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowDownToLine,
  Box,
  Camera,
  Check,
  CheckCircle2,
  Columns2,
  Crosshair,
  Eye,
  EyeOff,
  Film,
  LayoutGrid,
  Loader2,
  Play,
  RefreshCw,
  RotateCcw,
  Search,
  Send,
  SlidersHorizontal,
  Sun,
} from "lucide-react";
import { api } from "../api";
import { BeforeAfterSlider } from "./BeforeAfterSlider";
import type {
  Snapshot,
  StudioLightingState,
  StudioTunableObject,
  StudioTunableUi,
  TuningConfigFile,
  TuningParamItem,
  VisualEvolutionRecord,
} from "../types";

interface Props {
  projectId: string;
  studioConnected: boolean;
  snapshots: Snapshot[];
  activeSnapshot: Snapshot | null;
  focusedObjectPath?: string;
  liveEvolution?: VisualEvolutionRecord | null;
  onSwitchCanvasKind: (next: "design" | "asset" | "tuner") => void;
  onSnapshotCreated: (snap: Snapshot) => void;
  onSnapshotsAdded?: (snaps: Snapshot[], focusSnap: Snapshot) => void;
  onSendPrompt: (prompt: string) => void;
  onToast: (msg: string) => void;
}

type StageMode = "live" | "compare";
type TunerTab = "config" | "lighting" | "object" | "ui";

const CATEGORY_LABELS: Record<string, string> = {
  all: "全部",
  gameplay: "玩法",
  lighting: "光影",
  vfx_anim: "动效",
  model_scale: "比例",
  ui: "UI",
};

const TEST_KEYS = [
  { id: "", label: "无按键" },
  { id: "E", label: "按 E" },
  { id: "F", label: "按 F" },
  { id: "Space", label: "空格跳跃" },
  { id: "Q", label: "按 Q" },
  { id: "Click", label: "左键点击" },
];

export const QuickPeekTunerFloat: React.FC<Props> = ({
  projectId,
  studioConnected,
  snapshots,
  activeSnapshot,
  focusedObjectPath,
  liveEvolution,
  onSwitchCanvasKind,
  onSnapshotCreated,
  onSnapshotsAdded,
  onSendPrompt,
  onToast,
}) => {
  const [stageMode, setStageMode] = useState<StageMode>("live");
  const [tunerTab, setTunerTab] = useState<TunerTab>("config");
  const [autoSyncFrame, setAutoSyncFrame] = useState(true);

  // Config tuning state
  const [loadingOverview, setLoadingOverview] = useState(false);
  const [configs, setConfigs] = useState<TuningConfigFile[]>([]);
  const [selectedConfigPath, setSelectedConfigPath] = useState<string>("");
  const [configCategory, setConfigCategory] = useState<string>("all");
  const [configSearch, setConfigSearch] = useState("");
  const [timePresets, setTimePresets] = useState<Array<{ id: string; label: string; clockTime: number }>>([]);
  const [origValues, setOrigValues] = useState<Record<string, any>>({});
  const [savingParamId, setSavingParamId] = useState<string>("");

  // Single Live Studio Viewport + Motion/Playtest In-Place Playback + Manual Before/After Baseline
  const [liveFrameUrl, setLiveFrameUrl] = useState<string>("");
  const [liveFrameBadge, setLiveFrameBadge] = useState<string>("");
  const [isPlayingAnim, setIsPlayingAnim] = useState(false);
  const [manualBeforeUrl, setManualBeforeUrl] = useState<string>("");
  const [capturingFrame, setCapturingFrame] = useState(false);
  const [busyAction, setBusyAction] = useState<string>("");
  const [playtestKey, setPlaytestKey] = useState<string>("");
  const [playtestReport, setPlaytestReport] = useState<{ passed: boolean; errors: string[]; tail: string[] } | null>(null);

  // Saved & live evolution timelines for Before/After horizontal split compare
  const [evolutions, setEvolutions] = useState<VisualEvolutionRecord[]>([]);
  const [selectedEvoId, setSelectedEvoId] = useState<string>("__latest__");

  // Studio Lighting live state
  const [lighting, setLighting] = useState<StudioLightingState | null>(null);
  const [loadingLighting, setLoadingLighting] = useState(false);

  // Studio 3D Object live state
  const [objQuery, setObjQuery] = useState("");
  const [studioObjects, setStudioObjects] = useState<StudioTunableObject[]>([]);
  const [selectedObj, setSelectedObj] = useState<StudioTunableObject | null>(null);
  const [loadingObjects, setLoadingObjects] = useState(false);

  // Studio UI live state
  const [studioUis, setStudioUis] = useState<StudioTunableUi[]>([]);
  const [loadingUi, setLoadingUi] = useState(false);

  // Project-switch & async-race guard
  const activeProjectRef = useRef(projectId);
  activeProjectRef.current = projectId;
  const overviewSeqRef = useRef(0);
  const lightingSeqRef = useRef(0);
  const objectsSeqRef = useRef(0);
  const uiSeqRef = useRef(0);

  const refreshOverview = async () => {
    const pid = projectId;
    const seq = ++overviewSeqRef.current;
    setLoadingOverview(true);
    try {
      const [res, evoRes] = await Promise.all([
        api.getTuningOverview(pid),
        api.listEvolutions(pid, 12).catch(() => ({ ok: true, projectId: pid, evolutions: [] })),
      ]);
      if (seq !== overviewSeqRef.current || activeProjectRef.current !== pid) return;
      setConfigs(res.configs || []);
      setTimePresets(res.timePresets || []);
      setEvolutions(evoRes.evolutions || []);
      if (res.configs?.length && !res.configs.some((c) => c.path === selectedConfigPath)) {
        setSelectedConfigPath(res.configs[0].path);
      }
    } catch (e: any) {
      if (seq === overviewSeqRef.current && activeProjectRef.current === pid) {
        onToast(`加载调参配置失败：${e?.message || String(e)}`);
      }
    } finally {
      if (seq === overviewSeqRef.current) setLoadingOverview(false);
    }
  };

  const acceptNewLiveFrame = (url: string, badge: string, animated = false) => {
    setManualBeforeUrl((prev) => prev || liveFrameUrl || url);
    setLiveFrameUrl(url);
    setLiveFrameBadge(badge);
    setIsPlayingAnim(animated);
  };

  const refreshLiveFrame = async () => {
    if (!studioConnected) return;
    setCapturingFrame(true);
    try {
      const fr = await api.captureTuningQuickFrame(1080);
      if (fr.ok && fr.dataUrl) {
        acceptNewLiveFrame(fr.dataUrl, `实机 ${new Date().toLocaleTimeString()}`, false);
      }
    } catch (e: any) {
      onToast(`抓取实机帧失败：${e?.message || String(e)}`);
    } finally {
      setCapturingFrame(false);
    }
  };

  const refreshLighting = async () => {
    if (!studioConnected) return;
    const pid = projectId;
    const seq = ++lightingSeqRef.current;
    setLoadingLighting(true);
    try {
      const res = await api.getStudioLighting();
      if (seq !== lightingSeqRef.current || activeProjectRef.current !== pid) return;
      if (res?.ok) setLighting(res);
    } catch {
      // ignore
    } finally {
      if (seq === lightingSeqRef.current) setLoadingLighting(false);
    }
  };

  const refreshObjects = async (qStr = objQuery, targetPath = focusedObjectPath || selectedObj?.path || "") => {
    if (!studioConnected) return;
    const pid = projectId;
    const seq = ++objectsSeqRef.current;
    setLoadingObjects(true);
    try {
      const res = await api.listStudioTunableObjects(qStr, targetPath, 40);
      if (seq !== objectsSeqRef.current || activeProjectRef.current !== pid) return;
      if (res?.ok) {
        setStudioObjects(res.objects || []);
        if (res.focused) {
          setSelectedObj(res.focused);
        } else if (!selectedObj && res.objects?.length) {
          setSelectedObj(res.objects[0]);
        }
      }
    } catch {
      // ignore
    } finally {
      if (seq === objectsSeqRef.current) setLoadingObjects(false);
    }
  };

  const refreshUi = async () => {
    if (!studioConnected) return;
    const pid = projectId;
    const seq = ++uiSeqRef.current;
    setLoadingUi(true);
    try {
      const res = await api.getStudioUiTuning();
      if (seq !== uiSeqRef.current || activeProjectRef.current !== pid) return;
      if (res?.ok) setStudioUis(res.screenGuis || []);
    } catch {
      // ignore
    } finally {
      if (seq === uiSeqRef.current) setLoadingUi(false);
    }
  };

  useEffect(() => {
    refreshOverview();
    if (studioConnected) {
      refreshLighting();
      refreshObjects(objQuery, focusedObjectPath || "");
      refreshUi();
      if (!liveFrameUrl) {
        refreshLiveFrame();
      }
    }
  }, [projectId, studioConnected]);

  useEffect(() => {
    if (studioConnected && focusedObjectPath) {
      refreshObjects(objQuery, focusedObjectPath);
    }
  }, [focusedObjectPath]);

  // Auto-update live preview whenever AI streams a new live evolution step!
  useEffect(() => {
    if (!liveEvolution) return;
    const newest = liveEvolution.afterUrl;
    if (newest) {
      setLiveFrameUrl(newest);
      setLiveFrameBadge(
        liveEvolution.inProgress
          ? `AI 实时演进 · ${liveEvolution.steps.length} 步`
          : `已完成 · ${liveEvolution.steps.length} 步`
      );
      setIsPlayingAnim(newest.endsWith(".webp") || newest.endsWith(".gif"));
    }
    if (!liveEvolution.inProgress) {
      api.listEvolutions(projectId, 12).then((r) => setEvolutions(r.evolutions || [])).catch(() => {});
    }
  }, [liveEvolution?.runId, liveEvolution?.steps?.length, liveEvolution?.inProgress]);

  // Config param apply + revert
  const currentConfig = useMemo(
    () => configs.find((c) => c.path === selectedConfigPath) || configs[0] || null,
    [configs, selectedConfigPath]
  );

  const filteredParams = useMemo(() => {
    if (!currentConfig) return [];
    const q = configSearch.trim().toLowerCase();
    return currentConfig.params.filter((p) => {
      if (configCategory !== "all" && p.category !== configCategory) return false;
      if (q && !p.key.toLowerCase().includes(q) && !p.label.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [currentConfig, configCategory, configSearch]);

  const updateLocalParamValue = (paramId: string, newValue: any) => {
    // Capture true pre-edit baseline BEFORE mutating configs (fixes broken slider/number revert!)
    setOrigValues((prev) => {
      if (paramId in prev) return prev;
      for (const cfg of configs) {
        const hit = cfg.params.find((p) => p.id === paramId);
        if (hit) return { ...prev, [paramId]: hit.value };
      }
      return prev;
    });
    setConfigs((prev) =>
      prev.map((cfg) => ({
        ...cfg,
        params: cfg.params.map((p) => (p.id === paramId ? { ...p, value: newValue } : p)),
      }))
    );
  };

  const commitConfigParam = async (param: TuningParamItem, nextVal: any, opts?: { skipFrameSync?: boolean }) => {
    setOrigValues((prev) => (param.id in prev ? prev : { ...prev, [param.id]: param.value }));
    updateLocalParamValue(param.id, nextVal);
    setSavingParamId(param.id);
    try {
      const res = await api.applyTuningConfig({
        project_id: projectId,
        file: param.file,
        configName: param.configName,
        line: param.line,
        key: param.key,
        type: param.type,
        value: nextVal,
        sync_studio: studioConnected,
      });
      updateLocalParamValue(param.id, res.newValue);
      if (!opts?.skipFrameSync && studioConnected && autoSyncFrame && stageMode === "live") {
        refreshLiveFrame();
      }
    } catch (e: any) {
      onToast(`写回 ${param.key} 失败：${e?.message || String(e)}`);
    } finally {
      setSavingParamId("");
    }
  };

  const revertSingleParam = async (param: TuningParamItem) => {
    if (!(param.id in origValues)) return;
    await commitConfigParam(param, origValues[param.id]);
    setOrigValues((prev) => {
      const next = { ...prev };
      delete next[param.id];
      return next;
    });
  };

  const revertAllParams = async () => {
    const entries = Object.entries(origValues);
    if (!entries.length) return;
    for (const cfg of configs) {
      for (const p of cfg.params) {
        if (p.id in origValues) {
          await commitConfigParam(p, origValues[p.id], { skipFrameSync: true });
        }
      }
    }
    setOrigValues({});
    if (studioConnected && autoSyncFrame && stageMode === "live") {
      refreshLiveFrame();
    }
    onToast(`已撤回全部 ${entries.length} 项数值改动`);
  };

  const applyLightingPatch = async (patch: Record<string, any>, preset?: string) => {
    if (!studioConnected) {
      onToast("请先连接 Roblox Studio 再实时调光影");
      return;
    }
    if (lighting && !preset) setLighting({ ...lighting, ...patch });
    try {
      const res = await api.applyStudioLighting({
        preset,
        patch: preset ? undefined : patch,
        capture_frame: autoSyncFrame,
      });
      if (res.lighting?.ok) setLighting(res.lighting);
      if (res.frame?.ok && res.frame.dataUrl) {
        acceptNewLiveFrame(res.frame.dataUrl, `光影实时 ${new Date().toLocaleTimeString()}`, false);
      }
    } catch (e: any) {
      onToast(`光影同步失败：${e?.message || String(e)}`);
    }
  };

  const applyObjectPatch = async (patch: Record<string, any>) => {
    if (!studioConnected || !selectedObj) return;
    try {
      const res = await api.applyStudioObject({
        target_path: selectedObj.path,
        patch,
        capture_frame: autoSyncFrame,
      });
      if (res.object) {
        setSelectedObj(res.object);
        setStudioObjects((prev) => prev.map((o) => (o.path === res.object!.path ? res.object! : o)));
      }
      if (res.frame?.ok && res.frame.dataUrl) {
        acceptNewLiveFrame(res.frame.dataUrl, `模型实时 ${new Date().toLocaleTimeString()}`, false);
      }
    } catch (e: any) {
      onToast(`模型实时微调失败：${e?.message || String(e)}`);
    }
  };

  const applyUiPatch = async (name: string, patch: Record<string, any>) => {
    if (!studioConnected) return;
    try {
      const res = await api.applyStudioUiTuning({
        name,
        patch,
        capture_frame: autoSyncFrame,
      });
      if (res.screenGuis) setStudioUis(res.screenGuis);
      if (res.frame?.ok && res.frame.dataUrl) {
        acceptNewLiveFrame(res.frame.dataUrl, `UI 实时 ${new Date().toLocaleTimeString()}`, false);
      }
    } catch (e: any) {
      onToast(`UI 实时微调失败：${e?.message || String(e)}`);
    }
  };

  // In-place Live Studio Actions (all render right inside the single Live Studio stage!)
  const handleSaveCurrentToCanvas = async () => {
    if (!studioConnected) return;
    setBusyAction("save");
    try {
      const res = await api.captureStudio({
        project_id: projectId,
        title: "调参实机快照",
        camera_preset: "current",
        auto_decompose: false,
      });
      if (res.snapshot) {
        onSnapshotCreated(res.snapshot);
        onToast("已将当前调参实机画面保存到画布");
      }
    } catch (e: any) {
      onToast(`保存失败：${e?.message || String(e)}`);
    } finally {
      setBusyAction("");
    }
  };

  const handleMultiAngleQuick = async () => {
    if (!studioConnected) return;
    setBusyAction("multi4");
    try {
      const res = await api.captureStudio({
        project_id: projectId,
        title: "全板块四视角调参检验",
        camera_preset: "current",
        multi_angle: true,
        auto_decompose: false,
      });
      if (res.snapshot) {
        if (onSnapshotsAdded && res.views?.length) {
          onSnapshotsAdded([res.snapshot, ...res.views], res.snapshot);
        } else {
          onSnapshotCreated(res.snapshot);
        }
        acceptNewLiveFrame(`/api/snapshots/${res.snapshot.id}/image?t=${Date.now()}`, "全板块 4 视角联拍", false);
        setStageMode("live");
        onToast("已按统一复杂地形标准完成 4 视角联拍并推入画布");
      }
    } catch (e: any) {
      onToast(`四视角联拍失败：${e?.message || String(e)}`);
    } finally {
      setBusyAction("");
    }
  };

  const handleCaptureMotionInPlace = async () => {
    if (!studioConnected) return;
    setBusyAction("motion");
    try {
      const res = await api.captureMotion({
        project_id: projectId,
        title: "实机动效实时验证",
        frame_count: 6,
        interval_sec: 0.22,
        in_playtest: false,
      });
      if (res.anim) {
        onSnapshotCreated(res.anim);
        acceptNewLiveFrame(`/api/snapshots/${res.anim.id}/image?t=${Date.now()}`, "实机 6 帧动态循环", true);
        setStageMode("live");
        onToast("已录制 6 帧实机动效并在实机台原地循环播放");
      }
    } catch (e: any) {
      onToast(`实机动效录制失败：${e?.message || String(e)}`);
    } finally {
      setBusyAction("");
    }
  };

  const handleQuickPlaytest = async () => {
    if (!studioConnected) return;
    setBusyAction("playtest");
    setPlaytestReport(null);
    try {
      const keyActions = playtestKey
        ? playtestKey === "Click"
          ? [{ action: "click", button: "left" }]
          : [{ action: "press", key: playtestKey, duration: 0.25 }]
        : undefined;
      const res = await api.verifyGameplay({
        project_id: projectId,
        test_goal: playtestKey ? `Playtest 试跑并触发 ${playtestKey} 检验调参效果` : "Playtest 试跑检验当前玩法与调参效果",
        key_actions: keyActions,
        capture_motion: true,
        stop_after: true,
      });
      setPlaytestReport({
        passed: Boolean(res.passed),
        errors: res.errors || [],
        tail: (res.consoleTail || []).slice(-6),
      });
      if (res.anim) {
        onSnapshotCreated(res.anim);
        acceptNewLiveFrame(`/api/snapshots/${res.anim.id}/image?t=${Date.now()}`, "Playtest 实机动态回放", true);
        setStageMode("live");
      }
      onToast(res.passed ? "Playtest 实机试跑通过（0 报错）" : `Playtest 发现 ${res.errors.length} 项运行报错`);
    } catch (e: any) {
      onToast(`Playtest 试跑失败：${e?.message || String(e)}`);
    } finally {
      setBusyAction("");
    }
  };

  // Resolve Before/After pair (supports live AI evolution, saved AI evolutions, AND manual tuning baseline!)
  const allEvoOptions = useMemo(() => {
    const list: VisualEvolutionRecord[] = [];
    if (liveEvolution && (liveEvolution.beforeUrl || liveEvolution.steps.length > 0)) {
      list.push(liveEvolution);
    }
    for (const ev of evolutions) {
      if (!list.some((x) => x.runId === ev.runId)) list.push(ev);
    }
    if (manualBeforeUrl && liveFrameUrl && manualBeforeUrl !== liveFrameUrl) {
      list.push({
        runId: "__manual_tuning__",
        title: "本次手动调参前后对比",
        kind: "map",
        beforeUrl: manualBeforeUrl,
        afterUrl: liveFrameUrl,
        beforeLabel: "调参前初始实机",
        afterLabel: "调参后实时效果",
        steps: [
          { index: 0, phase: "before", kind: "map", label: "调参前", imageUrl: manualBeforeUrl },
          { index: 1, phase: "final", kind: "map", label: "调参后", imageUrl: liveFrameUrl },
        ],
      });
    }
    return list;
  }, [liveEvolution, evolutions, manualBeforeUrl, liveFrameUrl]);

  const activeEvo = useMemo(() => {
    if (selectedEvoId !== "__latest__") {
      const found = allEvoOptions.find((e) => e.runId === selectedEvoId);
      if (found) return found;
    }
    return allEvoOptions[0] || null;
  }, [allEvoOptions, selectedEvoId]);

  const fallbackLiveImg = useMemo(() => {
    if (liveFrameUrl) return liveFrameUrl;
    if (activeSnapshot) return `/api/snapshots/${activeSnapshot.id}/image`;
    if (snapshots[0]) return `/api/snapshots/${snapshots[0].id}/image`;
    return "";
  }, [liveFrameUrl, activeSnapshot, snapshots]);

  const modifiedCount = Object.keys(origValues).length;
  const hasComparePair = Boolean(activeEvo && activeEvo.beforeUrl && activeEvo.afterUrl);

  return (
    <div className="board-root qpt-embedded">
      {/* Native Single-Row Canvas Toolbar (设计 | 素材 & 3D | 实时调参) */}
      <div className="board-toolbar" style={{ flexWrap: "nowrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
          <div className="seg-pill">
            <button type="button" onClick={() => onSwitchCanvasKind("design")}>
              设计
            </button>
            <button type="button" onClick={() => onSwitchCanvasKind("asset")}>
              素材 & 3D
            </button>
            <button type="button" className="active" onClick={() => onSwitchCanvasKind("tuner")}>
              <SlidersHorizontal size={11} style={{ marginRight: 3 }} /> 实时调参
            </button>
          </div>
          <span className={`qpt-conn-pill ${studioConnected ? "on" : ""}`}>
            <span className="qpt-conn-dot" />
            {studioConnected ? "Studio 已联动" : "离线调参"}
          </span>
        </div>

        <div className="qpt-head-right">
          <button
            type="button"
            className={`qpt-mini-pill ${autoSyncFrame ? "active" : ""}`}
            onClick={() => setAutoSyncFrame((v) => !v)}
            title="开启后，松开光影/模型/UI 滑条会自动回传最新实机帧"
          >
            <RefreshCw size={10} /> 联动刷新
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-icon sm"
            onClick={() => {
              refreshOverview();
              if (studioConnected) {
                refreshLighting();
                refreshObjects();
                refreshUi();
                refreshLiveFrame();
              }
            }}
            title="刷新全部配置与实机画面"
          >
            <RefreshCw size={12} className={loadingOverview || capturingFrame ? "spin" : ""} />
          </button>
        </div>
      </div>

      {/* Main Split Body: Left = Single Live Studio Stage | Right = Context-Aware Live Sliders */}
      <div className="qpt-body">
        <section className="qpt-stage">
          {/* Clean 2-mode bar: Live Studio vs Before/After Horizontal Split Compare */}
          <div className="qpt-subtabs" style={{ justifyContent: "space-between" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 4 }}>
              <button
                type="button"
                className={stageMode === "live" ? "active" : ""}
                onClick={() => setStageMode("live")}
              >
                <Camera size={12} /> 实机画面
              </button>
              <button
                type="button"
                className={stageMode === "compare" ? "active" : ""}
                onClick={() => setStageMode("compare")}
                title="左右横拉对比初始与最终结果（含中间演进时间轴）"
              >
                <Columns2 size={12} /> 初始 / 最终横拉对比
                {hasComparePair && <em className="qpt-dot-badge">{activeEvo?.steps?.length || 2}</em>}
              </button>
            </div>

            {stageMode === "compare" && allEvoOptions.length > 1 && (
              <select
                className="qpt-select sm"
                value={selectedEvoId}
                onChange={(e) => setSelectedEvoId(e.target.value)}
                style={{ maxWidth: 190 }}
              >
                <option value="__latest__">最新：{allEvoOptions[0]?.title?.slice(0, 18)}</option>
                {allEvoOptions.map((ev) => (
                  <option key={ev.runId} value={ev.runId}>
                    {ev.title?.slice(0, 20)} ({ev.steps?.length || 2}步)
                  </option>
                ))}
              </select>
            )}
          </div>

          {stageMode === "live" ? (
            <div className="qpt-stage-content">
              <div className="qpt-live-viewport">
                {fallbackLiveImg ? (
                  <img src={fallbackLiveImg} alt="Studio Live Preview" className="qpt-live-img" />
                ) : (
                  <div className="qpt-empty-stage">
                    <Camera size={24} opacity={0.45} />
                    <span>{studioConnected ? "点击下方「刷新实机」立即预览当前画面" : "尚未连接 Roblox Studio，可先离线微调右侧配置表"}</span>
                  </div>
                )}
                {capturingFrame && (
                  <div className="qpt-busy-badge">
                    <Loader2 size={11} className="spin" /> 正在同步实机帧…
                  </div>
                )}
                {liveEvolution?.inProgress && !capturingFrame && (
                  <div className="ba-live-pill">
                    <Loader2 size={10} className="spin" /> AI 实时制作中 · 第 {liveEvolution.steps.length} 步
                  </div>
                )}
                {liveFrameBadge && !capturingFrame && (
                  <div className="qpt-time-badge mono">
                    {isPlayingAnim ? "▶ " : ""}
                    {liveFrameBadge}
                  </div>
                )}
              </div>

              {/* Playtest Console Status Banner (when user runs live Playtest test) */}
              {playtestReport && (
                <div className={`qpt-playtest-bar ${playtestReport.passed ? "ok" : "err"}`}>
                  {playtestReport.passed ? <CheckCircle2 size={12} /> : <AlertTriangle size={12} />}
                  <span>
                    {playtestReport.passed
                      ? "Playtest 实机运行通过（0 报错）"
                      : `Playtest 发现 ${playtestReport.errors.length} 项报错：${playtestReport.errors[0]?.slice(0, 70)}`}
                  </span>
                </div>
              )}

              {/* Direct Live Verification & Motion Controls */}
              <div className="qpt-action-bar">
                <button
                  type="button"
                  className="btn btn-primary sm"
                  disabled={!studioConnected || capturingFrame}
                  onClick={refreshLiveFrame}
                >
                  <RefreshCw size={11} className={capturingFrame ? "spin" : ""} /> 刷新实机
                </button>
                <button
                  type="button"
                  className="btn btn-ghost sm"
                  disabled={!studioConnected || !!busyAction}
                  onClick={handleCaptureMotionInPlace}
                  title="就地录制 6 帧实机动态效果并在上方直接循环播放"
                >
                  {busyAction === "motion" ? <Loader2 size={11} className="spin" /> : <Film size={11} />} 录 6 帧实机动效
                </button>
                <div className="qpt-playtest-group">
                  <select
                    className="qpt-select sm"
                    value={playtestKey}
                    onChange={(e) => setPlaytestKey(e.target.value)}
                    title="Playtest 试跑时可选模拟按键触发玩法"
                    style={{ width: 78 }}
                  >
                    {TEST_KEYS.map((k) => (
                      <option key={k.id} value={k.id}>{k.label}</option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className="btn btn-ghost sm"
                    disabled={!studioConnected || !!busyAction}
                    onClick={handleQuickPlaytest}
                    title="真实启动 Studio Playtest 运行当前参数并录制动态回放"
                  >
                    {busyAction === "playtest" ? <Loader2 size={11} className="spin" /> : <Play size={11} />} Playtest 试跑
                  </button>
                </div>
                <button
                  type="button"
                  className="btn btn-ghost sm"
                  disabled={!studioConnected || !!busyAction}
                  onClick={handleMultiAngleQuick}
                  title="按统一复杂地形标准抓拍全板块 4 视角总览图"
                >
                  {busyAction === "multi4" ? <Loader2 size={11} className="spin" /> : <LayoutGrid size={11} />} 四视角速览
                </button>
                <button
                  type="button"
                  className="btn btn-ghost sm"
                  disabled={!studioConnected || !!busyAction}
                  onClick={handleSaveCurrentToCanvas}
                >
                  {busyAction === "save" ? <Loader2 size={11} className="spin" /> : <Check size={11} />} 存画布
                </button>
              </div>
            </div>
          ) : (
            <div className="qpt-stage-content">
              {hasComparePair && activeEvo ? (
                <BeforeAfterSlider
                  beforeUrl={activeEvo.beforeUrl}
                  afterUrl={activeEvo.afterUrl}
                  beforeLabel={activeEvo.beforeLabel || "初始状态"}
                  afterLabel={activeEvo.afterLabel || "最终结果"}
                  steps={activeEvo.steps || []}
                  liveBadge={activeEvo.inProgress ? `AI 实时演进中 · ${activeEvo.steps.length} 步` : ""}
                />
              ) : (
                <div className="qpt-live-viewport">
                  <div className="qpt-empty-stage">
                    <Columns2 size={24} opacity={0.45} />
                    <span>拖动右侧任意滑条调整效果，或让 AI 改动地图/建模/特效后，这里会自动生成「初始 vs 最终」横拉对比！</span>
                  </div>
                </div>
              )}
            </div>
          )}
        </section>

        {/* RIGHT: 4 Real-Time Parameter Tabs (玩法数值 / 光影 / 模型 / UI) */}
        <section className="qpt-inspector">
          <div className="qpt-subtabs">
            <button type="button" className={tunerTab === "config" ? "active" : ""} onClick={() => setTunerTab("config")}>
              玩法数值 {modifiedCount > 0 && <em className="qpt-dot-badge">{modifiedCount}</em>}
            </button>
            <button type="button" className={tunerTab === "lighting" ? "active" : ""} onClick={() => setTunerTab("lighting")}>
              <Sun size={11} /> 光影
            </button>
            <button type="button" className={tunerTab === "object" ? "active" : ""} onClick={() => setTunerTab("object")}>
              <Box size={11} /> 模型
            </button>
            <button type="button" className={tunerTab === "ui" ? "active" : ""} onClick={() => setTunerTab("ui")}>
              UI
            </button>
          </div>

          {tunerTab === "config" && (
            <div className="qpt-inspector-body">
              <div className="qpt-filter-row">
                <select
                  className="qpt-select"
                  value={currentConfig?.path || ""}
                  onChange={(e) => setSelectedConfigPath(e.target.value)}
                >
                  {configs.length === 0 && <option value="">未扫到 *Config*.luau</option>}
                  {configs.map((c) => (
                    <option key={c.path} value={c.path}>
                      {c.name} ({c.paramCount}项)
                    </option>
                  ))}
                </select>
                {modifiedCount > 0 && (
                  <button type="button" className="btn btn-ghost sm" onClick={revertAllParams} title="撤回本次全部改动">
                    <RotateCcw size={11} /> 撤回({modifiedCount})
                  </button>
                )}
              </div>
              <div className="qpt-search-wrap">
                <Search size={11} />
                <input
                  type="text"
                  placeholder="筛选参数名或中文说明…"
                  value={configSearch}
                  onChange={(e) => setConfigSearch(e.target.value)}
                />
              </div>
              <div className="qpt-chip-row compact">
                {(["all", "gameplay", "lighting", "vfx_anim", "model_scale", "ui"] as const).map((cat) => (
                  <button
                    key={cat}
                    type="button"
                    className={`qpt-chip ${configCategory === cat ? "active" : ""}`}
                    onClick={() => setConfigCategory(cat)}
                  >
                    {CATEGORY_LABELS[cat]}
                  </button>
                ))}
              </div>

              <div className="qpt-param-list">
                {filteredParams.length === 0 && (
                  <div className="qpt-empty-list">
                    {configs.length === 0
                      ? "项目里暂无 *Config*.luau 配置文件，让 AI 创建数值系统时会自动接入 LiveTuning。"
                      : "当前筛选条件下没有匹配参数"}
                  </div>
                )}
                {filteredParams.map((p) => {
                  const isDirty = p.id in origValues;
                  return (
                    <div key={p.id} className={`qpt-param-row ${isDirty ? "dirty" : ""}`}>
                      <div className="qpt-param-top">
                        <div className="qpt-param-titles" title={`${p.key} (L${p.line}) ${p.comment || ""}`}>
                          <span className="qpt-param-key mono">{p.key}</span>
                          {p.label !== p.key && <span className="qpt-param-desc">{p.label}</span>}
                        </div>
                        <div className="qpt-param-acts">
                          {savingParamId === p.id && <Loader2 size={10} className="spin" />}
                          {isDirty && (
                            <button type="button" className="qpt-revert-btn" onClick={() => revertSingleParam(p)} title="还原该项">
                              <RotateCcw size={10} />
                            </button>
                          )}
                        </div>
                      </div>

                      {p.type === "number" && (
                        <div className="qpt-slider-line">
                          <input
                            type="range"
                            min={p.min ?? 0}
                            max={p.max ?? 100}
                            step={p.step ?? 0.1}
                            value={Number(p.value)}
                            onChange={(e) => updateLocalParamValue(p.id, parseFloat(e.target.value))}
                            onMouseUp={(e) => commitConfigParam(p, parseFloat((e.target as HTMLInputElement).value))}
                            onTouchEnd={(e) => commitConfigParam(p, parseFloat((e.target as HTMLInputElement).value))}
                          />
                          <input
                            type="number"
                            className="qpt-num-input mono"
                            step={p.step ?? 0.1}
                            value={Number(p.value)}
                            onChange={(e) => {
                              const n = parseFloat(e.target.value);
                              if (!Number.isNaN(n)) updateLocalParamValue(p.id, n);
                            }}
                            onBlur={(e) => {
                              const n = parseFloat(e.target.value);
                              if (!Number.isNaN(n)) commitConfigParam(p, n);
                            }}
                            onKeyDown={(e) => {
                              if (e.key === "Enter") {
                                const n = parseFloat((e.target as HTMLInputElement).value);
                                if (!Number.isNaN(n)) commitConfigParam(p, n);
                              }
                            }}
                          />
                        </div>
                      )}

                      {p.type === "boolean" && (
                        <div className="qpt-bool-line">
                          <button
                            type="button"
                            className={`qpt-switch ${p.value ? "on" : ""}`}
                            onClick={() => commitConfigParam(p, !p.value)}
                          >
                            <span>{p.value ? "true（开启）" : "false（关闭）"}</span>
                          </button>
                        </div>
                      )}

                      {p.type === "color" && (
                        <div className="qpt-color-line">
                          <input
                            type="color"
                            value={String(p.value)}
                            onChange={(e) => commitConfigParam(p, e.target.value)}
                          />
                          <span className="mono">{String(p.value)}</span>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {tunerTab === "lighting" && (
            <div className="qpt-inspector-body">
              {!studioConnected ? (
                <div className="qpt-empty-list">请先连接 Roblox Studio 再实时微调光影与大气。</div>
              ) : (
                <>
                  <div className="qpt-chip-row">
                    {timePresets.map((tp) => (
                      <button
                        key={tp.id}
                        type="button"
                        className="qpt-chip"
                        onClick={() => applyLightingPatch({}, tp.id)}
                      >
                        {tp.label}
                      </button>
                    ))}
                  </div>
                  {loadingLighting && !lighting ? (
                    <div className="qpt-empty-list"><Loader2 size={14} className="spin" /> 读取 Studio 光照参数…</div>
                  ) : lighting ? (
                    <div className="qpt-param-list">
                      {([
                        ["clockTime", "时间 ClockTime", 0, 24, 0.25],
                        ["brightness", "主光亮度 Brightness", 0, 5, 0.05],
                        ["exposure", "曝光补偿 Exposure", -1.5, 1.5, 0.05],
                        ["atmoDensity", "大气雾浓度 Density", 0, 0.85, 0.02],
                        ["atmoHaze", "薄雾 Haze", 0, 6, 0.1],
                        ["atmoGlare", "日光眩光 Glare", 0, 1.5, 0.05],
                        ["bloomIntensity", "泛光强度 Bloom", 0, 1.5, 0.05],
                        ["ccSaturation", "色彩饱和度 Saturation", -0.8, 0.8, 0.04],
                        ["ccContrast", "对比度 Contrast", -0.6, 0.6, 0.04],
                      ] as const).map(([field, lbl, lo, hi, st]) => (
                        <div key={field} className="qpt-param-row">
                          <div className="qpt-param-top">
                            <span className="qpt-param-key">{lbl}</span>
                            <span className="mono" style={{ fontSize: 11 }}>{Number((lighting as any)[field]).toFixed(2)}</span>
                          </div>
                          <div className="qpt-slider-line">
                            <input
                              type="range"
                              min={lo}
                              max={hi}
                              step={st}
                              value={Number((lighting as any)[field])}
                              onChange={(e) => setLighting({ ...lighting, [field]: parseFloat(e.target.value) })}
                              onMouseUp={(e) => applyLightingPatch({ [field]: parseFloat((e.target as HTMLInputElement).value) })}
                            />
                          </div>
                        </div>
                      ))}
                      <div className="qpt-param-row">
                        <div className="qpt-color-grid">
                          <label className="qpt-color-item">
                            <span>环境光 Ambient</span>
                            <input type="color" value={lighting.ambient} onChange={(e) => applyLightingPatch({ ambient: e.target.value })} />
                          </label>
                          <label className="qpt-color-item">
                            <span>室外环境 Outdoor</span>
                            <input type="color" value={lighting.outdoorAmbient} onChange={(e) => applyLightingPatch({ outdoorAmbient: e.target.value })} />
                          </label>
                          <label className="qpt-color-item">
                            <span>实时阴影</span>
                            <button
                              type="button"
                              className={`qpt-switch sm ${lighting.globalShadows ? "on" : ""}`}
                              onClick={() => applyLightingPatch({ globalShadows: !lighting.globalShadows })}
                            >
                              {lighting.globalShadows ? "开" : "关"}
                            </button>
                          </label>
                        </div>
                      </div>
                      <button
                        type="button"
                        className="btn btn-ghost sm"
                        style={{ marginTop: 4 }}
                        onClick={() => {
                          onSendPrompt(
                            `请把我刚在 Studio 里实时调好的光影参数固化写入 DayNightConfig：ClockTime=${lighting.clockTime}, Brightness=${lighting.brightness}, Exposure=${lighting.exposure}, Ambient=${lighting.ambient}, OutdoorAmbient=${lighting.outdoorAmbient}, Atmosphere(Density=${lighting.atmoDensity}, Haze=${lighting.atmoHaze}, Glare=${lighting.atmoGlare}), Bloom=${lighting.bloomIntensity}, Saturation=${lighting.ccSaturation}, Contrast=${lighting.ccContrast}。`
                          );
                          onToast("已将当前光影方案发给 AI 写入配置脚本");
                        }}
                      >
                        <Send size={11} /> 固化这套光影到 DayNightConfig
                      </button>
                    </div>
                  ) : null}
                </>
              )}
            </div>
          )}

          {tunerTab === "object" && (
            <div className="qpt-inspector-body">
              {!studioConnected ? (
                <div className="qpt-empty-list">请先连接 Roblox Studio 后实时微调场景模型。</div>
              ) : (
                <>
                  <div className="qpt-search-wrap">
                    <Search size={11} />
                    <input
                      type="text"
                      placeholder="搜索 Workspace 模型或部件名称…"
                      value={objQuery}
                      onChange={(e) => setObjQuery(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") refreshObjects(objQuery, "");
                      }}
                    />
                    <button type="button" className="qpt-ic-btn" onClick={() => refreshObjects(objQuery, "")} title="搜索">
                      <RefreshCw size={10} className={loadingObjects ? "spin" : ""} />
                    </button>
                  </div>
                  <select
                    className="qpt-select"
                    value={selectedObj?.path || ""}
                    onChange={(e) => {
                      const found = studioObjects.find((o) => o.path === e.target.value) || null;
                      setSelectedObj(found);
                    }}
                  >
                    {studioObjects.length === 0 && <option value="">未找到场景模型</option>}
                    {studioObjects.map((o) => (
                      <option key={o.path} value={o.path}>
                        {o.name} ({o.className} · {o.dist}s)
                      </option>
                    ))}
                  </select>

                  {selectedObj && (
                    <div className="qpt-param-list">
                      <div className="qpt-obj-meta mono">
                        {selectedObj.path} · 尺寸 {selectedObj.size.join("×")}
                      </div>
                      <div className="qpt-action-bar compact">
                        <button type="button" className="btn btn-ghost sm" onClick={() => applyObjectPatch({ focusCamera: true })}>
                          <Crosshair size={11} /> 聚焦镜头
                        </button>
                        <button type="button" className="btn btn-ghost sm" onClick={() => applyObjectPatch({ snapToGround: true })}>
                          <ArrowDownToLine size={11} /> 一键贴地
                        </button>
                      </div>

                      <div className="qpt-param-row">
                        <div className="qpt-param-top">
                          <span className="qpt-param-key">整体缩放 Scale</span>
                          <span className="mono">{selectedObj.scale.toFixed(2)}×</span>
                        </div>
                        <div className="qpt-slider-line">
                          <input
                            type="range"
                            min={0.2}
                            max={3.0}
                            step={0.05}
                            value={selectedObj.scale}
                            onChange={(e) => setSelectedObj({ ...selectedObj, scale: parseFloat(e.target.value) })}
                            onMouseUp={(e) => applyObjectPatch({ scale: parseFloat((e.target as HTMLInputElement).value) })}
                          />
                        </div>
                      </div>

                      <div className="qpt-param-row">
                        <div className="qpt-param-top">
                          <span className="qpt-param-key">水平旋转 Yaw</span>
                          <span className="mono">{selectedObj.rotDeg[1].toFixed(0)}°</span>
                        </div>
                        <div className="qpt-slider-line">
                          <input
                            type="range"
                            min={-180}
                            max={180}
                            step={5}
                            value={selectedObj.rotDeg[1]}
                            onChange={(e) =>
                              setSelectedObj({
                                ...selectedObj,
                                rotDeg: [selectedObj.rotDeg[0], parseFloat(e.target.value), selectedObj.rotDeg[2]],
                              })
                            }
                            onMouseUp={(e) => applyObjectPatch({ yawDeg: parseFloat((e.target as HTMLInputElement).value) })}
                          />
                        </div>
                      </div>

                      <div className="qpt-param-row">
                        <div className="qpt-param-top">
                          <span className="qpt-param-key">坐标微移 (X / Y / Z)</span>
                          <span className="mono" style={{ fontSize: 10 }}>{selectedObj.pos.map((n) => n.toFixed(1)).join(", ")}</span>
                        </div>
                        <div className="qpt-nudge-grid">
                          {([
                            ["X", [1, 0, 0]],
                            ["Y", [0, 1, 0]],
                            ["Z", [0, 0, 1]],
                          ] as const).map(([axis, vec]) => (
                            <div key={axis} className="qpt-nudge-row">
                              <span className="mono">{axis}</span>
                              {[-5, -1, 1, 5].map((d) => (
                                <button
                                  key={d}
                                  type="button"
                                  className="qpt-chip"
                                  onClick={() => applyObjectPatch({ deltaPos: [vec[0] * d, vec[1] * d, vec[2] * d] })}
                                >
                                  {d > 0 ? `+${d}` : d}
                                </button>
                              ))}
                            </div>
                          ))}
                        </div>
                      </div>

                      <div className="qpt-param-row">
                        <div className="qpt-param-top">
                          <span className="qpt-param-key">透明度 Transparency</span>
                          <span className="mono">{selectedObj.transparency.toFixed(2)}</span>
                        </div>
                        <div className="qpt-slider-line">
                          <input
                            type="range"
                            min={0}
                            max={1}
                            step={0.05}
                            value={selectedObj.transparency}
                            onChange={(e) => setSelectedObj({ ...selectedObj, transparency: parseFloat(e.target.value) })}
                            onMouseUp={(e) => applyObjectPatch({ transparency: parseFloat((e.target as HTMLInputElement).value) })}
                          />
                        </div>
                      </div>

                      <div className="qpt-param-row">
                        <div className="qpt-color-line">
                          <span>整体染色</span>
                          <input type="color" value={selectedObj.color} onChange={(e) => applyObjectPatch({ color: e.target.value })} />
                          <span className="mono">{selectedObj.color}</span>
                        </div>
                      </div>
                    </div>
                  )}
                </>
              )}
            </div>
          )}

          {tunerTab === "ui" && (
            <div className="qpt-inspector-body">
              {!studioConnected ? (
                <div className="qpt-empty-list">请先连接 Roblox Studio 后实时调试 StarterGui 界面。</div>
              ) : loadingUi && studioUis.length === 0 ? (
                <div className="qpt-empty-list"><Loader2 size={14} className="spin" /> 读取 StarterGui 列表…</div>
              ) : studioUis.length === 0 ? (
                <div className="qpt-empty-list">当前 Studio 的 StarterGui 中没有 ScreenGui。</div>
              ) : (
                <div className="qpt-param-list">
                  {studioUis.map((ui) => (
                    <div key={ui.name} className="qpt-param-row">
                      <div className="qpt-param-top">
                        <div className="qpt-param-titles">
                          <span className="qpt-param-key mono">{ui.name}</span>
                          <span className="qpt-param-desc">{ui.childCount} 节点 · 层级 {ui.displayOrder}</span>
                        </div>
                        <button
                          type="button"
                          className={`qpt-ic-btn ${ui.enabled ? "active" : ""}`}
                          onClick={() => applyUiPatch(ui.name, { enabled: !ui.enabled })}
                          title={ui.enabled ? "隐藏该界面" : "显示该界面"}
                        >
                          {ui.enabled ? <Eye size={12} /> : <EyeOff size={12} />}
                        </button>
                      </div>
                      <div className="qpt-slider-line">
                        <span style={{ fontSize: 10.5, color: "var(--ink-3)", width: 42 }}>缩放</span>
                        <input
                          type="range"
                          min={0.5}
                          max={1.8}
                          step={0.05}
                          value={ui.scale}
                          onChange={(e) =>
                            setStudioUis((prev) =>
                              prev.map((x) => (x.name === ui.name ? { ...x, scale: parseFloat(e.target.value) } : x))
                            )
                          }
                          onMouseUp={(e) => applyUiPatch(ui.name, { scale: parseFloat((e.target as HTMLInputElement).value) })}
                        />
                        <span className="mono" style={{ fontSize: 11, width: 34, textAlign: "right" }}>{ui.scale.toFixed(2)}×</span>
                      </div>
                      <div className="qpt-slider-line">
                        <span style={{ fontSize: 10.5, color: "var(--ink-3)", width: 42 }}>透明</span>
                        <input
                          type="range"
                          min={0}
                          max={1}
                          step={0.05}
                          value={ui.bgTransparency}
                          onChange={(e) =>
                            setStudioUis((prev) =>
                              prev.map((x) => (x.name === ui.name ? { ...x, bgTransparency: parseFloat(e.target.value) } : x))
                            )
                          }
                          onMouseUp={(e) => applyUiPatch(ui.name, { bgTransparency: parseFloat((e.target as HTMLInputElement).value) })}
                        />
                        <span className="mono" style={{ fontSize: 11, width: 34, textAlign: "right" }}>{ui.bgTransparency.toFixed(2)}</span>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
};
