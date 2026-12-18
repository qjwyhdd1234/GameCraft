import React, { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import {
  AlertTriangle,
  ArrowLeft,
  ArrowUp,
  Box,
  CheckCircle2,
  Columns2,
  Crosshair,
  Grid,
  Layers,
  Loader2,
  Pause,
  Play,
  RotateCcw,
  RotateCw,
  Send,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Square,
  X,
} from "lucide-react";
import { api, CancelableOp, isAbortError } from "../api";
import { BeforeAfterSlider } from "./BeforeAfterSlider";
import type { AttachedPickDraft, ModelInfo, QaModelReport, Snapshot, VisualEvolutionRecord } from "../types";

interface Props {
  projectId: string;
  models: ModelInfo[];
  externalModelPath?: string | null;
  modelReloadTick?: number;
  liveEvolution?: VisualEvolutionRecord | null;
  onBackToLibrary?: () => void;
  onAttachPick: (draft: AttachedPickDraft) => void;
  onQuickSendPick: (draft: AttachedPickDraft, prompt: string) => void;
  onSendPrompt?: (prompt: string) => void;
  onSnapshotCreated: (snap: Snapshot) => void;
  onToast: (msg: string) => void;
}

interface HitMeshState {
  meshName: string;
  localPoint: [number, number, number];
  localNormal: [number, number, number] | null;
  uv: [number, number];
  bounds: { min: number[]; max: number[]; size: number[] };
  materialName: string;
}

export const ModelViewer3D: React.FC<Props> = ({
  projectId,
  models,
  externalModelPath,
  modelReloadTick = 0,
  liveEvolution = null,
  onBackToLibrary,
  onAttachPick,
  onQuickSendPick,
  onSendPrompt,
  onSnapshotCreated,
  onToast,
}) => {
  const [selectedPath, setSelectedPath] = useState<string>("");
  const [loadingGlb, setLoadingGlb] = useState(false);
  const [wireframe, setWireframe] = useState(false);
  const [showGrid, setShowGrid] = useState(true);
  const [showDrawer, setShowDrawer] = useState(false);
  const [showTuner, setShowTuner] = useState(true);
  const [showEvoCompare, setShowEvoCompare] = useState(false);
  const [scaleUniform, setScaleUniform] = useState(1.0);
  const [scaleX, setScaleX] = useState(1.0);
  const [scaleY, setScaleY] = useState(1.0);
  const [scaleZ, setScaleZ] = useState(1.0);
  const [exposure3d, setExposure3d] = useState(1.08);
  const [baseDims, setBaseDims] = useState<[number, number, number]>([1, 1, 1]);
  const [animProgress, setAnimProgress] = useState(0);
  const [subParts, setSubParts] = useState<Array<{ name: string; material: string; size: number[] }>>([]);
  const [checkedParts, setCheckedParts] = useState<string[]>([]);
  const [hitState, setHitState] = useState<HitMeshState | null>(null);
  const [inlinePrompt, setInlinePrompt] = useState("");
  const [savingPick, setSavingPick] = useState(false);
  const [errMsg, setErrMsg] = useState("");
  const [animClips, setAnimClips] = useState<Array<{ name: string; duration: number }>>([]);
  const [activeClipIdx, setActiveClipIdx] = useState(0);
  const [animPlaying, setAnimPlaying] = useState(true);
  const [animSpeed, setAnimSpeed] = useState(1);
  const [autoTurntable, setAutoTurntable] = useState(false);
  const [qaChecking, setQaChecking] = useState(false);
  const [qaReport, setQaReport] = useState<QaModelReport | null>(null);
  const qaOpRef = useRef<CancelableOp | null>(null);
  const pickOpRef = useRef<CancelableOp | null>(null);
  const glbLoadCancelRef = useRef<(() => void) | null>(null);

  const mountRef = useRef<HTMLDivElement | null>(null);
  const rendererRef = useRef<THREE.WebGLRenderer | null>(null);
  const sceneRef = useRef<THREE.Scene | null>(null);
  const cameraRef = useRef<THREE.PerspectiveCamera | null>(null);
  const controlsRef = useRef<OrbitControls | null>(null);
  const gridRef = useRef<THREE.GridHelper | null>(null);
  const rootGroupRef = useRef<THREE.Group | null>(null);
  const mixerRef = useRef<THREE.AnimationMixer | null>(null);
  const rawClipsRef = useRef<THREE.AnimationClip[]>([]);
  const activeActionRef = useRef<THREE.AnimationAction | null>(null);
  const animPlayingRef = useRef(true);
  const animSpeedRef = useRef(1);
  const autoTurntableRef = useRef(false);
  const wireframeRef = useRef(wireframe);
  animPlayingRef.current = animPlaying;
  animSpeedRef.current = animSpeed;
  autoTurntableRef.current = autoTurntable;
  wireframeRef.current = wireframe;
  const modelMetricsRef = useRef<{ dist: number; targetY: number }>({ dist: 5, targetY: 1 });
  const meshesRef = useRef<THREE.Mesh[]>([]);
  const highlightedRef = useRef<THREE.Mesh | null>(null);
  const savedEmissiveRef = useRef<THREE.Color | null>(null);
  const pointerDownPos = useRef<{ x: number; y: number } | null>(null);
  const markDirtyRef = useRef<((frames?: number) => void) | null>(null);

  useEffect(() => {
    if (externalModelPath) {
      setSelectedPath(externalModelPath);
    } else if (!selectedPath && models.length > 0) {
      setSelectedPath(models[0].path);
    }
  }, [externalModelPath, models]);

  useEffect(() => {
    const container = mountRef.current;
    if (!container) return;

    const isLightTheme = () => document.documentElement.dataset.theme === "light";
    const scene = new THREE.Scene();
    scene.background = new THREE.Color(isLightTheme() ? 0xeceef2 : 0x14161a);
    sceneRef.current = scene;

    const camera = new THREE.PerspectiveCamera(
      42,
      Math.max(1, container.clientWidth) / Math.max(1, container.clientHeight),
      0.02,
      500
    );
    camera.position.set(4, 3, 5);
    cameraRef.current = camera;

    const renderer = new THREE.WebGLRenderer({ antialias: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(container.clientWidth || 720, container.clientHeight || 520);
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.08;
    container.innerHTML = "";
    container.appendChild(renderer.domElement);
    rendererRef.current = renderer;

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.07;
    controlsRef.current = controls;

    scene.add(new THREE.HemisphereLight(0xe0f2fe, 0x1a1d24, 1.45));
    const keyLight = new THREE.DirectionalLight(0xfffbeb, 2.15);
    keyLight.position.set(6, 11, 7);
    scene.add(keyLight);
    const rimLight = new THREE.DirectionalLight(0x38bdf8, 0.95);
    rimLight.position.set(-7, 5, -6);
    scene.add(rimLight);
    const fillLight = new THREE.DirectionalLight(0x93c5fd, 0.42);
    fillLight.position.set(-4, 2, 6);
    scene.add(fillLight);

    const grid = new THREE.GridHelper(18, 18, isLightTheme() ? 0xbec6d2 : 0x2c3240, isLightTheme() ? 0xd9dee6 : 0x1a1e26);
    scene.add(grid);
    gridRef.current = grid;

    let idleFramesLeft = 45;
    let raf = 0;
    let scheduleFrame: () => void = () => {};
    const markDirty = (frames = 25) => {
      idleFramesLeft = Math.max(idleFramesLeft, frames);
      scheduleFrame();
    };
    markDirtyRef.current = markDirty;
    controls.addEventListener("change", () => markDirty(30));

    const themeObs = new MutationObserver(() => {
      const light = isLightTheme();
      scene.background = new THREE.Color(light ? 0xeceef2 : 0x14161a);
      markDirty(5);
    });
    themeObs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });

    const rootGroup = new THREE.Group();
    scene.add(rootGroup);
    rootGroupRef.current = rootGroup;

    const disposeMaterial = (mat: any, disposedTex: Set<any>) => {
      if (!mat) return;
      for (const val of Object.values(mat)) {
        if (val && typeof val === "object" && (val as any).isTexture && !disposedTex.has(val)) {
          disposedTex.add(val);
          try {
            (val as any).dispose?.();
          } catch {}
        }
      }
      if (typeof mat.dispose === "function") mat.dispose();
    };
    const disposeTree = (root: THREE.Object3D) => {
      const disposedTex = new Set<any>();
      root.traverse((node: any) => {
        if (node.geometry && typeof node.geometry.dispose === "function") node.geometry.dispose();
        if (Array.isArray(node.material)) node.material.forEach((m: any) => disposeMaterial(m, disposedTex));
        else if (node.material) disposeMaterial(node.material, disposedTex);
      });
    };

    const clock = new THREE.Clock();
    const animate = () => {
      raf = 0;
      if (document.hidden) return;
      const dt = Math.min(0.1, clock.getDelta());
      let active = false;
      if (mixerRef.current && animPlayingRef.current) {
        mixerRef.current.update(dt * animSpeedRef.current);
        active = true;
      }
      if (rootGroupRef.current && autoTurntableRef.current) {
        rootGroupRef.current.rotation.y += dt * 0.85 * animSpeedRef.current;
        active = true;
      }
      const camMoved = controls.update();
      if (active || camMoved || idleFramesLeft > 0) {
        if (idleFramesLeft > 0) idleFramesLeft -= 1;
        renderer.render(scene, camera);
        raf = requestAnimationFrame(animate);
      }
    };
    scheduleFrame = () => {
      if (!raf && !document.hidden) {
        clock.getDelta();
        raf = requestAnimationFrame(animate);
      }
    };
    const onVisChange = () => {
      if (!document.hidden) markDirty(6);
    };
    document.addEventListener("visibilitychange", onVisChange);
    scheduleFrame();

    const ro = new ResizeObserver(() => {
      const w = container.clientWidth || 720;
      const h = container.clientHeight || 520;
      camera.aspect = w / Math.max(1, h);
      camera.updateProjectionMatrix();
      renderer.setSize(w, h);
      markDirty(6);
    });
    ro.observe(container);

    return () => {
      markDirtyRef.current = null;
      document.removeEventListener("visibilitychange", onVisChange);
      if (raf) cancelAnimationFrame(raf);
      themeObs.disconnect();
      ro.disconnect();
      if (mixerRef.current && rootGroupRef.current) {
        mixerRef.current.stopAllAction();
        mixerRef.current.uncacheRoot(rootGroupRef.current);
        mixerRef.current = null;
      }
      disposeTree(rootGroup);
      disposeTree(grid);
      controls.dispose();
      renderer.dispose();
      if (renderer.domElement.parentNode === container) {
        container.removeChild(renderer.domElement);
      }
    };
  }, []);

  useEffect(() => {
    if (gridRef.current) gridRef.current.visible = showGrid;
    markDirtyRef.current?.(6);
  }, [showGrid]);

  useEffect(() => {
    for (const mesh of meshesRef.current) {
      const mats = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
      for (const m of mats) {
        if (m && "wireframe" in m) (m as any).wireframe = wireframe;
      }
    }
    markDirtyRef.current?.(6);
  }, [wireframe]);

  useEffect(() => {
    if (rootGroupRef.current) {
      rootGroupRef.current.scale.set(
        scaleUniform * scaleX,
        scaleUniform * scaleY,
        scaleUniform * scaleZ
      );
    }
    markDirtyRef.current?.(6);
  }, [scaleUniform, scaleX, scaleY, scaleZ]);

  useEffect(() => {
    if (rendererRef.current) {
      rendererRef.current.toneMappingExposure = exposure3d;
    }
    markDirtyRef.current?.(6);
  }, [exposure3d]);

  const setViewPreset = (preset: "iso" | "front" | "top" | "side") => {
    const cam = cameraRef.current;
    const ctrl = controlsRef.current;
    if (!cam || !ctrl) return;
    const { dist, targetY } = modelMetricsRef.current;
    ctrl.target.set(0, targetY, 0);
    if (preset === "iso") cam.position.set(dist * 0.85, targetY + dist * 0.55, dist * 0.95);
    else if (preset === "front") cam.position.set(0, targetY, dist * 1.25);
    else if (preset === "top") cam.position.set(0.01, targetY + dist * 1.45, 0.01);
    else cam.position.set(dist * 1.25, targetY, 0);
    ctrl.update();
    markDirtyRef.current?.(16);
  };

  const clearHighlight = () => {
    const prev = highlightedRef.current;
    if (prev && savedEmissiveRef.current) {
      const mat = prev.material as any;
      if (mat?.emissive) mat.emissive.copy(savedEmissiveRef.current);
    }
    highlightedRef.current = null;
    savedEmissiveRef.current = null;
    markDirtyRef.current?.(4);
  };

  const highlightMesh = (mesh: THREE.Mesh) => {
    clearHighlight();
    const mat = mesh.material as any;
    if (mat?.emissive) {
      savedEmissiveRef.current = mat.emissive.clone();
      mat.emissive.setHex(0x9f1239);
      highlightedRef.current = mesh;
      markDirtyRef.current?.(6);
    }
  };

  useEffect(() => {
    if (!selectedPath || !rootGroupRef.current || !cameraRef.current || !controlsRef.current) return;
    let cancelled = false;
    setLoadingGlb(true);
    setHitState(null);
    setCheckedParts([]);
    setInlinePrompt("");
    setErrMsg("");
    setScaleUniform(1);
    setScaleX(1);
    setScaleY(1);
    setScaleZ(1);
    setAnimProgress(0);
    clearHighlight();

    const disposeMat = (m: any, disposedTex: Set<any>) => {
      if (!m) return;
      for (const val of Object.values(m)) {
        if (val && typeof val === "object" && (val as any).isTexture && !disposedTex.has(val)) {
          disposedTex.add(val);
          try {
            (val as any).dispose?.();
          } catch {}
        }
      }
      if (typeof m.dispose === "function") m.dispose();
    };
    const disposeObj = (obj: THREE.Object3D) => {
      const disposedTex = new Set<any>();
      obj.traverse((n: any) => {
        if (n.geometry && typeof n.geometry.dispose === "function") n.geometry.dispose();
        if (Array.isArray(n.material)) n.material.forEach((m: any) => disposeMat(m, disposedTex));
        else if (n.material) disposeMat(n.material, disposedTex);
      });
    };

    const rootGroup = rootGroupRef.current;
    if (mixerRef.current) {
      mixerRef.current.stopAllAction();
      for (const ch of rootGroup.children) mixerRef.current.uncacheRoot(ch);
      mixerRef.current = null;
    }
    while (rootGroup.children.length > 0) {
      const ch = rootGroup.children[0];
      rootGroup.remove(ch);
      disposeObj(ch);
    }
    rootGroup.rotation.y = 0;
    rawClipsRef.current = [];
    activeActionRef.current = null;
    setAnimClips([]);
    setActiveClipIdx(0);
    meshesRef.current = [];

    const loader = new GLTFLoader();
    const baseUrl = api.rawFileUrl(selectedPath, projectId);
    const url = modelReloadTick > 0 ? `${baseUrl}${baseUrl.includes("?") ? "&" : "?"}rev=${modelReloadTick}` : baseUrl;
    loader.load(
      url,
      (gltf) => {
        const obj = gltf.scene;
        if (cancelled) {
          disposeObj(obj);
          return;
        }
        const box = new THREE.Box3().setFromObject(obj);
        const center = box.getCenter(new THREE.Vector3());
        const size = box.getSize(new THREE.Vector3());
        setBaseDims([
          Number(size.x.toFixed(2)),
          Number(size.y.toFixed(2)),
          Number(size.z.toFixed(2)),
        ]);
        obj.position.sub(center);
        obj.position.y += size.y * 0.5;
        rootGroup.add(obj);

        const foundMeshes: THREE.Mesh[] = [];
        const partsSummary: Array<{ name: string; material: string; size: number[] }> = [];
        obj.traverse((node: any) => {
          if (node.isMesh) {
            if (node.material && !Array.isArray(node.material)) {
              const origMat = node.material;
              node.material = origMat.clone();
              origMat.dispose();
              if ("wireframe" in node.material) node.material.wireframe = wireframeRef.current;
            }
            foundMeshes.push(node);
            const mb = new THREE.Box3().setFromObject(node);
            const ms = mb.getSize(new THREE.Vector3());
            partsSummary.push({
              name: node.name || `Mesh_${foundMeshes.length}`,
              material: (Array.isArray(node.material) ? node.material[0]?.name : (node.material as any)?.name) || "Default",
              size: [Number(ms.x.toFixed(3)), Number(ms.y.toFixed(3)), Number(ms.z.toFixed(3))],
            });
          }
        });
        meshesRef.current = foundMeshes;
        setSubParts(partsSummary);

        const clips = Array.isArray(gltf.animations) ? gltf.animations : [];
        rawClipsRef.current = clips;
        setAnimClips(clips.map((c, idx) => ({ name: c.name || `Action_${idx + 1}`, duration: Number(c.duration.toFixed(2)) })));
        if (clips.length > 0) {
          const mixer = new THREE.AnimationMixer(obj);
          mixerRef.current = mixer;
          const act = mixer.clipAction(clips[0]);
          act.play();
          activeActionRef.current = act;
          setAnimPlaying(true);
        }

        const maxDim = Math.max(size.x, size.y, size.z, 1);
        modelMetricsRef.current = { dist: maxDim * 1.85, targetY: size.y * 0.45 };
        setViewPreset("iso");
        markDirtyRef.current?.(20);
        setLoadingGlb(false);
      },
      undefined,
      (err: any) => {
        if (cancelled) return;
        setErrMsg(`加载 GLB 失败：${err?.message || String(err)}`);
        setLoadingGlb(false);
      }
    );
    glbLoadCancelRef.current = () => {
      cancelled = true;
      setLoadingGlb(false);
      onToast("已取消加载 3D 模型");
    };
    return () => {
      cancelled = true;
      glbLoadCancelRef.current = null;
    };
  }, [selectedPath, projectId, modelReloadTick]);

  useEffect(
    () => () => {
      qaOpRef.current?.cancel();
      pickOpRef.current?.cancel();
    },
    []
  );

  useEffect(() => {
    qaOpRef.current?.cancel();
    qaOpRef.current = null;
    setQaChecking(false);
    setQaReport(null);
  }, [selectedPath]);

  const handleStopModelPreflight = () => {
    qaOpRef.current?.cancel();
    qaOpRef.current = null;
    setQaChecking(false);
    onToast("已手动停止 3D 模型安检");
  };

  const handleModelPreflight = async () => {
    if (!selectedPath) return;
    qaOpRef.current?.cancel();
    const op = new CancelableOp("3D模型安检");
    qaOpRef.current = op;
    setQaChecking(true);
    setErrMsg("");
    try {
      const rep = await api.qaCheckModel({ project_id: projectId, path: selectedPath }, op.control);
      if (op.cancelled) return;
      setQaReport(rep);
      onToast(rep.summary);
    } catch (e: any) {
      if (op.cancelled || isAbortError(e)) return;
      setErrMsg(e?.message || "3D 模型入库安检失败");
    } finally {
      if (qaOpRef.current === op) qaOpRef.current = null;
      if (!op.cancelled) setQaChecking(false);
    }
  };

  const handleCanvasPointerDown = (e: React.PointerEvent) => {
    pointerDownPos.current = { x: e.clientX, y: e.clientY };
  };

  const handleCanvasPointerUp = (e: React.PointerEvent) => {
    if (!pointerDownPos.current || !rendererRef.current || !cameraRef.current) return;
    const dx = Math.abs(e.clientX - pointerDownPos.current.x);
    const dy = Math.abs(e.clientY - pointerDownPos.current.y);
    pointerDownPos.current = null;
    if (dx > 5 || dy > 5) return;

    const rect = rendererRef.current.domElement.getBoundingClientRect();
    const u = (e.clientX - rect.left) / rect.width;
    const v = (e.clientY - rect.top) / rect.height;
    const ndc = new THREE.Vector2(u * 2 - 1, -(v * 2 - 1));

    const raycaster = new THREE.Raycaster();
    raycaster.setFromCamera(ndc, cameraRef.current);
    const hits = raycaster.intersectObjects(meshesRef.current, false);
    if (hits.length === 0) return;

    const hit = hits[0];
    const mesh = hit.object as THREE.Mesh;
    highlightMesh(mesh);
    const mb = new THREE.Box3().setFromObject(mesh);
    const sz = mb.getSize(new THREE.Vector3());
    setHitState({
      meshName: mesh.name || "UnnamedMesh",
      localPoint: [Number(hit.point.x.toFixed(4)), Number(hit.point.y.toFixed(4)), Number(hit.point.z.toFixed(4))],
      localNormal: hit.face
        ? [Number(hit.face.normal.x.toFixed(4)), Number(hit.face.normal.y.toFixed(4)), Number(hit.face.normal.z.toFixed(4))]
        : null,
      uv: [u, v],
      bounds: {
        min: [Number(mb.min.x.toFixed(3)), Number(mb.min.y.toFixed(3)), Number(mb.min.z.toFixed(3))],
        max: [Number(mb.max.x.toFixed(3)), Number(mb.max.y.toFixed(3)), Number(mb.max.z.toFixed(3))],
        size: [Number(sz.x.toFixed(3)), Number(sz.y.toFixed(3)), Number(sz.z.toFixed(3))],
      },
      materialName: (mesh.material as any)?.name || "Default",
    });
    setShowDrawer(true);
  };

  const commitPick = async (sendPrompt?: string) => {
    if (!selectedPath || !hitState || !rendererRef.current || !sceneRef.current || !cameraRef.current) return;
    pickOpRef.current?.cancel();
    const op = new CancelableOp("保存3D部件锚点");
    pickOpRef.current = op;
    setSavingPick(true);
    setErrMsg("");
    try {
      rendererRef.current.render(sceneRef.current, cameraRef.current);
      const dataUrl = rendererRef.current.domElement.toDataURL("image/png");
      const cam = cameraRef.current;
      const res = await api.pickModel3D(
        {
          project_id: projectId,
          model_rel_path: selectedPath,
          screenshot_data_url: dataUrl,
          u: hitState.uv[0],
          v: hitState.uv[1],
          hit_mesh_name: hitState.meshName,
          local_point: hitState.localPoint,
          local_normal: hitState.localNormal,
          hit_bbox: hitState.bounds,
          all_parts: subParts,
          camera_state: { pos: cam.position.toArray(), fov: cam.fov },
        },
        op.control
      );
      if (op.cancelled) return;
      onSnapshotCreated(res.snapshot);
      const draft: AttachedPickDraft = {
        pick: res.pick,
        focusedPartPaths: checkedParts.length > 0 ? checkedParts : [hitState.meshName],
      };
      if (sendPrompt && sendPrompt.trim()) {
        onQuickSendPick(draft, sendPrompt.trim());
        setInlinePrompt("");
      } else {
        onAttachPick(draft);
        onToast(`已锁定 3D 部件 ${hitState.meshName} 并挂载到对话`);
      }
    } catch (e: any) {
      if (op.cancelled || isAbortError(e)) return;
      setErrMsg(e?.message || "保存 3D 部件锚点失败");
    } finally {
      if (pickOpRef.current === op) pickOpRef.current = null;
      if (!op.cancelled) setSavingPick(false);
    }
  };

  const modelName = selectedPath.split("/").slice(-1)[0] || "未选择 3D 模型";

  return (
    <div className="spatial-root" style={{ position: "relative" }}>
      {errMsg && (
        <div style={{ padding: "7px 12px", background: "rgba(244,63,94,0.14)", color: "#fda4af", fontSize: 12 }}>
          {errMsg}
        </div>
      )}

      {/* 100% Full-Bleed Three.js Viewport */}
      <div style={{ flex: 1, position: "relative", minHeight: 0, background: "var(--bg-stage)" }}>
        <div
          ref={mountRef}
          style={{ width: "100%", height: "100%", cursor: "crosshair" }}
          onPointerDown={handleCanvasPointerDown}
          onPointerUp={handleCanvasPointerUp}
        />

        {/* Floating Top-Left Back & Model Pill */}
        <div className="floating-top-left">
          {onBackToLibrary && (
            <button className="btn btn-sm" onClick={onBackToLibrary}>
              <ArrowLeft size={12} /> 返回素材库
            </button>
          )}
          <div className="status-pill" style={{ cursor: "default", maxWidth: 280 }}>
            <Box size={12} color="var(--cyan)" />
            <span className="label mono">{modelName}</span>
          </div>
        </div>

        {/* Floating Top-Right Controls: Live Tuner + Sub-Parts + Evolution Compare */}
        <div className="floating-top-right" style={{ display: "flex", alignItems: "center", gap: 6 }}>
          {liveEvolution?.inProgress && liveEvolution.kind === "model" && (
            <div className="ba-live-pill" style={{ position: "static" }}>
              <Loader2 size={10} className="spin" /> AI 建模演进中 · 第 {liveEvolution.steps.length} 步
            </div>
          )}
          {liveEvolution && liveEvolution.beforeUrl && liveEvolution.afterUrl && (
            <button
              className={`btn btn-sm ${showEvoCompare ? "btn-primary" : ""}`}
              onClick={() => setShowEvoCompare((v) => !v)}
              title="横拉对比初始与最终建模渲染图"
            >
              <Columns2 size={12} /> 初始/最终对比
            </button>
          )}
          <button
            className={`btn btn-sm ${showTuner ? "btn-primary" : ""}`}
            onClick={() => {
              setShowTuner((v) => !v);
              setShowDrawer(false);
            }}
            title="展开/收起模型比例、曝光与逐帧动画实时微调栏"
          >
            <SlidersHorizontal size={12} /> 实时微调
          </button>
          <button
            className={`btn btn-sm ${showDrawer ? "btn-primary" : ""}`}
            onClick={() => {
              setShowDrawer((v) => !v);
              setShowTuner(false);
            }}
          >
            <Layers size={12} /> 子部件 ({subParts.length})
          </button>
        </div>

        {/* Inline Before / After Split-Curtain Compare Overlay for 3D Modeling Evolution */}
        {showEvoCompare && liveEvolution && liveEvolution.beforeUrl && liveEvolution.afterUrl && (
          <div className="m3d-evo-overlay" onMouseDown={(e) => e.stopPropagation()}>
            <div className="m3d-evo-head">
              <span style={{ fontWeight: 650, fontSize: 12.5 }}>
                3D 建模演进对比 · {liveEvolution.title}
              </span>
              <button className="btn btn-ghost btn-icon sm" onClick={() => setShowEvoCompare(false)}>
                <X size={13} />
              </button>
            </div>
            <div style={{ flex: 1, minHeight: 0, display: "flex" }}>
              <BeforeAfterSlider
                beforeUrl={liveEvolution.beforeUrl}
                afterUrl={liveEvolution.afterUrl}
                beforeLabel={liveEvolution.beforeLabel || "初版 V1"}
                afterLabel={liveEvolution.afterLabel || "最终精修版"}
                steps={liveEvolution.steps || []}
                liveBadge={liveEvolution.inProgress ? `实时演进 · ${liveEvolution.steps.length} 步` : ""}
              />
            </div>
          </div>
        )}

        {/* Inline Live Proportion, Exposure & Frame Scrubber Panel (Built right into 3D Viewer!) */}
        {showTuner && !showDrawer && (
          <div className="inspector-drawer m3d-tuner-drawer" style={{ top: 48 }} onMouseDown={(e) => e.stopPropagation()}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", paddingBottom: 4, borderBottom: "1px solid var(--border)" }}>
              <span style={{ fontSize: 12, fontWeight: 650 }}>比例与动作实时微调</span>
              <button className="btn btn-ghost btn-icon sm" onClick={() => setShowTuner(false)}>
                <X size={13} />
              </button>
            </div>
            <div className="qpt-obj-meta mono" style={{ padding: "2px 0" }}>
              当前尺寸 {(baseDims[0] * scaleUniform * scaleX).toFixed(2)} × {(baseDims[1] * scaleUniform * scaleY).toFixed(2)} × {(baseDims[2] * scaleUniform * scaleZ).toFixed(2)}
            </div>
            <div className="qpt-param-list" style={{ gap: 6 }}>
              {([
                ["整体比例", scaleUniform, setScaleUniform, 0.3, 2.5, 0.05],
                ["宽 X", scaleX, setScaleX, 0.4, 2.2, 0.05],
                ["高 Y", scaleY, setScaleY, 0.4, 2.2, 0.05],
                ["厚 Z", scaleZ, setScaleZ, 0.4, 2.2, 0.05],
              ] as const).map(([lbl, val, setter, lo, hi, st]) => (
                <div key={lbl} className="qpt-param-row">
                  <div className="qpt-param-top">
                    <span className="qpt-param-key">{lbl}</span>
                    <span className="mono" style={{ fontSize: 11 }}>{val.toFixed(2)}×</span>
                  </div>
                  <div className="qpt-slider-line">
                    <input
                      type="range"
                      min={lo}
                      max={hi}
                      step={st}
                      value={val}
                      onChange={(e) => setter(parseFloat(e.target.value))}
                    />
                  </div>
                </div>
              ))}
              <div className="qpt-param-row">
                <div className="qpt-param-top">
                  <span className="qpt-param-key">棚拍曝光</span>
                  <span className="mono" style={{ fontSize: 11 }}>{exposure3d.toFixed(2)}</span>
                </div>
                <div className="qpt-slider-line">
                  <input
                    type="range"
                    min={0.5}
                    max={2.2}
                    step={0.05}
                    value={exposure3d}
                    onChange={(e) => setExposure3d(parseFloat(e.target.value))}
                  />
                </div>
              </div>
              {animClips.length > 0 && (
                <div className="qpt-param-row">
                  <div className="qpt-param-top">
                    <span className="qpt-param-key">逐帧拖审动画</span>
                    <span className="mono" style={{ fontSize: 10.5 }}>{Math.round(animProgress * 100)}%</span>
                  </div>
                  <div className="qpt-slider-line">
                    <input
                      type="range"
                      min={0}
                      max={1}
                      step={0.01}
                      value={animProgress}
                      onChange={(e) => {
                        const frac = parseFloat(e.target.value);
                        setAnimPlaying(false);
                        setAnimProgress(frac);
                        const mixer = mixerRef.current;
                        const act = activeActionRef.current;
                        const clip = act?.getClip();
                        if (mixer && act && clip && clip.duration > 0) {
                          act.paused = false;
                          mixer.setTime(frac * clip.duration);
                          markDirtyRef.current?.(4);
                        }
                      }}
                    />
                  </div>
                </div>
              )}
              <div style={{ display: "flex", gap: 6, marginTop: 2 }}>
                <button
                  type="button"
                  className="btn btn-sm"
                  style={{ flex: 1, justifyContent: "center" }}
                  onClick={() => {
                    setScaleUniform(1);
                    setScaleX(1);
                    setScaleY(1);
                    setScaleZ(1);
                    setExposure3d(1.08);
                  }}
                >
                  <RotateCcw size={11} /> 重置
                </button>
                {onSendPrompt && selectedPath && (
                  <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    style={{ flex: 1.4, justifyContent: "center" }}
                    onClick={() => {
                      const dw = (baseDims[0] * scaleUniform * scaleX).toFixed(2);
                      const dh = (baseDims[1] * scaleUniform * scaleY).toFixed(2);
                      const dd = (baseDims[2] * scaleUniform * scaleZ).toFixed(2);
                      onSendPrompt(
                        `请把 3D 模型 \`${selectedPath}\` 按我在 3D 视口实时微调好的比例落盘重写并重新导出：整体 \`${scaleUniform.toFixed(2)}×\`，分轴 \`X=${scaleX.toFixed(2)}, Y=${scaleY.toFixed(2)}, Z=${scaleZ.toFixed(2)}\`（目标尺寸约 \`${dw} × ${dh} × ${dd}\`）。`
                      );
                      onToast("已将微调比例发给 AI 落盘");
                    }}
                  >
                    <Send size={11} /> 落盘给 AI
                  </button>
                )}
              </div>
            </div>
          </div>
        )}

        {loadingGlb && (
          <div style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center", background: "rgba(9,10,13,0.65)", gap: 10, fontWeight: 600 }}>
            <Loader2 size={16} className="spin" />
            <span>正在加载 3D 网格…</span>
            <button
              type="button"
              className="btn btn-danger-ghost btn-sm"
              onClick={() => glbLoadCancelRef.current?.()}
            >
              <Square size={10} fill="currentColor" /> 取消加载
            </button>
          </div>
        )}

        {/* Bottom Center Camera HUD */}
        <div className="floating-hud">
          <button className="hud-btn" onClick={() => setViewPreset("iso")} title="等轴测默认视角">
            <RotateCcw size={12} /> 透视
          </button>
          <button className="hud-btn" onClick={() => setViewPreset("front")}>正面</button>
          <button className="hud-btn" onClick={() => setViewPreset("top")}>顶视</button>
          <button className="hud-btn" onClick={() => setViewPreset("side")}>侧面</button>
          <div className="divider-v" />
          <button className={`hud-btn ${wireframe ? "active" : ""}`} onClick={() => setWireframe((w) => !w)}>线框</button>
          <button className={`hud-btn ${showGrid ? "active" : ""}`} onClick={() => setShowGrid((g) => !g)}>
            <Grid size={12} /> 网格
          </button>
          <button
            className={`hud-btn ${autoTurntable ? "active" : ""}`}
            onClick={() => setAutoTurntable((v) => !v)}
            title="开启 360° 连续转台预览静态或动态造型"
          >
            <RotateCw size={12} /> 360°旋转
          </button>
          <div className="divider-v" />
          {qaChecking ? (
            <button
              className="hud-btn stop-active"
              onClick={handleStopModelPreflight}
              title="点击手动停止 3D 模型安检"
            >
              <Square size={10} fill="currentColor" /> 停止安检
            </button>
          ) : (
            <button
              className={`hud-btn ${qaReport ? (qaReport.passed ? "active" : "") : ""}`}
              disabled={!selectedPath}
              onClick={handleModelPreflight}
              title="检查面数预算、封闭体流形、材质槽、骨骼权重与贴图尺寸"
            >
              <ShieldCheck size={12} />
              入库安检
            </button>
          )}
          {animClips.length > 0 && (
            <>
              <div className="divider-v" />
              <button
                className={`hud-btn ${animPlaying ? "active" : ""}`}
                onClick={() => setAnimPlaying((p) => !p)}
                title="播放 / 暂停模型骨骼动画"
              >
                {animPlaying ? <Pause size={12} /> : <Play size={12} />}
                {animPlaying ? "暂停动画" : "播放动画"}
              </button>
              {animClips.length > 1 && (
                <select
                  className="input"
                  style={{ height: 22, fontSize: 10.5, padding: "0 6px", maxWidth: 115 }}
                  value={activeClipIdx}
                  onChange={(e) => {
                    const idx = Number(e.target.value);
                    setActiveClipIdx(idx);
                    const mixer = mixerRef.current;
                    const clip = rawClipsRef.current[idx];
                    if (mixer && clip) {
                      activeActionRef.current?.stop();
                      const act = mixer.clipAction(clip);
                      act.reset().play();
                      activeActionRef.current = act;
                      setAnimPlaying(true);
                      markDirtyRef.current?.(8);
                    }
                  }}
                >
                  {animClips.map((c, idx) => (
                    <option key={`${c.name}_${idx}`} value={idx}>
                      {c.name} ({c.duration}s)
                    </option>
                  ))}
                </select>
              )}
              <button
                className="hud-btn"
                onClick={() => setAnimSpeed((s) => (s === 1 ? 0.5 : s === 0.5 ? 2 : 1))}
                title="切换播放速度"
              >
                {animSpeed}x
              </button>
            </>
          )}
        </div>

        {/* Floating Single-Model Preflight Result Card */}
        {qaReport && (
          <div className={`model-qa-card ${qaReport.passed ? "pass" : "fail"}`}>
            <div className="model-qa-head">
              <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0 }}>
                {qaReport.passed ? (
                  <CheckCircle2 size={14} color="var(--green)" />
                ) : (
                  <AlertTriangle size={14} color="var(--pin)" />
                )}
                <span style={{ fontWeight: 650, fontSize: 12 }}>
                  {qaReport.passed ? "入库预检通过" : `阻断 ${qaReport.errorCount || 1} 项`}
                </span>
              </div>
              <button className="btn btn-ghost btn-icon sm" onClick={() => setQaReport(null)}>
                <X size={12} />
              </button>
            </div>
            {qaReport.metrics && (
              <div className="model-qa-metrics mono">
                <span>面数 {(qaReport.metrics.triangles || 0).toLocaleString()}/{(qaReport.metrics.triangleLimit || 20000).toLocaleString()}</span>
                <span>{qaReport.metrics.watertight ? "封闭体 ✓" : `开放边 ${qaReport.metrics.openBoundaryEdges || 0}`}</span>
                <span>材质槽 {qaReport.metrics.maxMaterialsPerMesh ?? 0}</span>
                {qaReport.metrics.maxTextureSide ? <span>贴图 {qaReport.metrics.maxTextureSide}px</span> : null}
              </div>
            )}
            {(qaReport.issues || []).length > 0 && (
              <div className="model-qa-issues">
                {qaReport.issues.slice(0, 5).map((iss, idx) => (
                  <div key={idx} className={`qa-finding-item ${iss.severity === "error" ? "error" : "warn"}`}>
                    <span className={`qa-sev-badge ${iss.severity === "error" ? "error" : "warn"}`}>
                      {iss.severity === "error" ? "阻断" : "建议"}
                    </span>
                    <span className="qa-finding-msg" title={iss.hint || iss.message}>{iss.message}</span>
                  </div>
                ))}
              </div>
            )}
            {qaReport.fixPrompt && onSendPrompt && (
              <button
                className="btn btn-primary btn-sm"
                style={{ width: "100%", justifyContent: "center", marginTop: 6 }}
                onClick={() => {
                  onSendPrompt(qaReport.fixPrompt);
                  setQaReport(null);
                }}
              >
                <Sparkles size={11} /> 一键让 AI 修复模型问题
              </button>
            )}
          </div>
        )}

        {/* Floating Slide-Over Sub-Mesh Quick-Edit Drawer (Only when clicked or toggled) */}
        {showDrawer && (
          <div className="inspector-drawer" style={{ top: 48 }}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", paddingBottom: 4, borderBottom: "1px solid var(--border)" }}>
              <span style={{ fontSize: 12, fontWeight: 650 }}>3D 子部件精修</span>
              <button className="btn btn-ghost btn-icon sm" onClick={() => setShowDrawer(false)}>
                <X size={13} />
              </button>
            </div>

            {hitState ? (
              <div className="inspector-card">
                <div className="inspector-title">命中网格 · {hitState.materialName}</div>
                <div style={{ fontWeight: 650, color: "var(--ink)", fontSize: 12.5, marginBottom: 7 }}>{hitState.meshName}</div>
                <div className="xyz-grid" style={{ marginBottom: 8 }}>
                  <div className="xyz-cell"><span className="xyz-axis x">X</span><span>{hitState.localPoint[0]}</span></div>
                  <div className="xyz-cell"><span className="xyz-axis y">Y</span><span>{hitState.localPoint[1]}</span></div>
                  <div className="xyz-cell"><span className="xyz-axis z">Z</span><span>{hitState.localPoint[2]}</span></div>
                </div>
                <div className="pin-inline-form" style={{ marginBottom: 7 }}>
                  <input
                    className="input"
                    placeholder="直接修改该子部件… Enter"
                    value={inlinePrompt}
                    autoFocus
                    onChange={(e) => setInlinePrompt(e.target.value)}
                    onKeyDown={(e) => {
                      if ((e.nativeEvent as any).isComposing) return;
                      if (e.key === "Enter" && inlinePrompt.trim()) {
                        e.preventDefault();
                        commitPick(inlinePrompt);
                      }
                    }}
                  />
                  {savingPick ? (
                    <button
                      className="btn btn-danger-ghost btn-icon"
                      onClick={() => {
                        pickOpRef.current?.cancel();
                        pickOpRef.current = null;
                        setSavingPick(false);
                        onToast("已手动停止保存 3D 锚点");
                      }}
                      title="停止保存"
                    >
                      <Square size={11} fill="currentColor" />
                    </button>
                  ) : (
                    <button
                      className="btn btn-pin btn-icon"
                      disabled={!inlinePrompt.trim()}
                      onClick={() => commitPick(inlinePrompt)}
                      title="直接发送给 AI 精修此部件"
                    >
                      <ArrowUp size={13} />
                    </button>
                  )}
                </div>
                <button className="btn btn-sm" style={{ width: "100%" }} onClick={() => commitPick()} disabled={savingPick}>
                  <Send size={12} /> 仅挂载到对话
                </button>
              </div>
            ) : (
              <div style={{ fontSize: 11.5, color: "var(--ink-3)", padding: "4px 2px", lineHeight: 1.55 }}>
                <Crosshair size={12} color="var(--cyan)" style={{ verticalAlign: -2, marginRight: 4 }} />
                直接轻点画面中的模型表面，即可高亮子网格、读取局部坐标并下达修改指令。
              </div>
            )}

            <div className="inspector-card">
              <div className="inspector-title">全部子部件 ({subParts.length})</div>
              <div className="part-list">
                {subParts.map((sp, i) => {
                  const checked = checkedParts.includes(sp.name);
                  return (
                    <div
                      key={`${sp.name}_${i}`}
                      className={`part-row ${checked || hitState?.meshName === sp.name ? "selected" : ""}`}
                      onClick={() => {
                        const mesh = meshesRef.current.find((m) => (m.name || "") === sp.name) || meshesRef.current[i];
                        if (mesh) highlightMesh(mesh);
                        setCheckedParts((prev) =>
                          prev.includes(sp.name) ? prev.filter((x) => x !== sp.name) : [...prev, sp.name]
                        );
                      }}
                    >
                      <input type="checkbox" checked={checked} readOnly />
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <div style={{ fontWeight: 500, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                          {sp.name}
                        </div>
                        <div style={{ fontSize: 10.5, color: "var(--ink-3)" }}>
                          {sp.material} · {sp.size.join("×")} m
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
