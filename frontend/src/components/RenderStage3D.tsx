import React, { useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { TransformControls } from "three/examples/jsm/controls/TransformControls.js";

export interface StagePart {
  name: string;
  className?: string;
  shape?: "block" | "ball" | "sphere" | "cylinder" | "wedge" | "cone" | string;
  pos: [number, number, number];
  rot?: [number, number, number];
  size: [number, number, number];
  color: string;
  transparency?: number;
  material?: string;
}

export interface StageSocket {
  name: string;
  offset: [number, number, number];
}

export interface VfxStageState {
  playing: boolean;
  speed: number;
  backdrop: "night" | "dusk" | "day";
  showProp: boolean;
  layers: {
    core: { enabled: boolean; intensity: number; color: string };
    sparks: { enabled: boolean; rate: number; color: string };
    smoke: { enabled: boolean; opacity: number; color: string };
    light: { enabled: boolean; range: number; color: string };
  };
}

export interface EntityStageState {
  name: string;
  walkSpeed: number;
  jumpPower: number;
  jumpHeight: number;
  health: number;
  maxHealth: number;
  transparency: number;
  lightRange: number;
  autoRotate: boolean;
}

export const DEMO_CHARACTER_PARTS: StagePart[] = [
  { name: "LeftLeg", shape: "block", pos: [-0.45, 1.0, 0], size: [0.7, 2.0, 0.7], color: "#1d4ed8" },
  { name: "RightLeg", shape: "block", pos: [0.45, 1.0, 0], size: [0.7, 2.0, 0.7], color: "#1d4ed8" },
  { name: "Torso", shape: "block", pos: [0, 3.0, 0], size: [1.7, 2.0, 0.9], color: "#38bdf8" },
  { name: "LeftArm", shape: "block", pos: [-1.2, 3.0, 0], size: [0.6, 1.9, 0.6], color: "#f59e0b" },
  { name: "RightArm", shape: "block", pos: [1.2, 3.0, 0], size: [0.6, 1.9, 0.6], color: "#f59e0b" },
  { name: "Head", shape: "ball", pos: [0, 4.6, 0], size: [1.15, 1.15, 1.15], color: "#fde68a" },
];

function makeWedgeGeometry(): THREE.BufferGeometry {
  const LBF = [-0.5, -0.5, -0.5];
  const RBF = [0.5, -0.5, -0.5];
  const LBB = [-0.5, -0.5, 0.5];
  const RBB = [0.5, -0.5, 0.5];
  const LTB = [-0.5, 0.5, 0.5];
  const RTB = [0.5, 0.5, 0.5];
  const positions = new Float32Array([
    ...LBF, ...RBF, ...RBB,
    ...LBF, ...RBB, ...LBB,
    ...LBB, ...RBB, ...RTB,
    ...LBB, ...RTB, ...LTB,
    ...LBF, ...RTB, ...RBF,
    ...LBF, ...LTB, ...RTB,
    ...LBF, ...LBB, ...LTB,
    ...RBF, ...RTB, ...RBB,
  ]);
  const g = new THREE.BufferGeometry();
  g.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  g.computeVertexNormals();
  return g;
}

// A rotated wedge lacks two corners of its bounding box. Including those
// corners makes the reported dimensions of a faceted model too large.
export function partBounds(p: StagePart): [number, number, number, number, number, number] {
  const [x, y, z] = p.size.map(n => Math.abs(n) * 0.5);
  const m = new THREE.Matrix4().makeRotationFromEuler(new THREE.Euler(...(p.rot ?? [0, 0, 0]))).elements;
  const limits = (i: number): [number, number] => {
    const dx = Math.abs(m[i]) * x, dy = m[i+4] * y, dz = m[i+8] * z;
    if (p.shape === "wedge") {
      const yz = [-dy-dz, -dy+dz, dy+dz];
      return [p.pos[i] - dx + Math.min(...yz), p.pos[i] + dx + Math.max(...yz)];
    }
    const radius = p.shape === "ball" || p.shape === "sphere" ? Math.hypot(dx, dy, dz)
      : p.shape === "cylinder" ? Math.hypot(dx, dz) + Math.abs(dy)
      : dx + Math.abs(dy) + Math.abs(dz);
    return [p.pos[i] - radius, p.pos[i] + radius];
  };
  return [...limits(0), ...limits(1), ...limits(2)];
}

export function estimatePartTriangles(p: StagePart): number {
  if (p.shape === "ball" || p.shape === "sphere") return 22 * 16 * 2;
  if (p.shape === "cylinder") return 20 * 4;
  if (p.shape === "cone") return 20 * 2;
  if (p.shape === "wedge") return 8;
  return 12;
}

function makeGeom(p: StagePart): THREE.BufferGeometry {
  if (p.shape === "ball" || p.shape === "sphere") return new THREE.SphereGeometry(0.5, 22, 16);
  if (p.shape === "cylinder") return new THREE.CylinderGeometry(0.5, 0.5, 1, 20);
  if (p.shape === "cone") return new THREE.ConeGeometry(0.5, 1, 20);
  if (p.shape === "wedge") return makeWedgeGeometry();
  return new THREE.BoxGeometry(1, 1, 1);
}

function disposeObject3D(root: THREE.Object3D): void {
  root.traverse((obj) => {
    const mesh = obj as THREE.Mesh;
    if (mesh.geometry && typeof mesh.geometry.dispose === "function") {
      mesh.geometry.dispose();
    }
    const mats = Array.isArray(mesh.material) ? mesh.material : mesh.material ? [mesh.material] : [];
    for (const mat of mats) {
      if (!mat) continue;
      const m = mat as unknown as Record<string, unknown>;
      for (const key of ["map", "normalMap", "roughnessMap", "metalnessMap", "emissiveMap", "aoMap", "alphaMap"]) {
        const tex = m[key] as { dispose?: () => void } | undefined;
        if (tex && typeof tex.dispose === "function") tex.dispose();
      }
      if (typeof mat.dispose === "function") mat.dispose();
    }
  });
}

function resolveActiveParts(
  mode: "modeling" | "vfx" | "entity",
  parts: StagePart[] | undefined,
  vfxShowProp: boolean | undefined
): StagePart[] {
  if (mode === "vfx") return vfxShowProp ? parts ?? [] : [];
  if (parts && parts.length > 0) return parts;
  if (mode === "entity") return DEMO_CHARACTER_PARTS;
  return parts ?? [];
}

interface VfxSceneObjects {
  core: THREE.Mesh | null;
  sparks: THREE.Points | null;
  smoke: THREE.Points | null;
  light: THREE.PointLight | null;
  anchorY: number;
}

export const RenderStage3D: React.FC<{
  mode: "modeling" | "vfx" | "entity";
  title?: string;
  fitOnLoad?: number;
  active?: boolean;
  parts?: StagePart[];
  emptyMessage?: string;
  onRendered?: (parts: StagePart[]) => void;
  sockets?: StageSocket[];
  selectedPartName?: string;
  onSelectPart?: (name: string) => void;
  onTransformPart?: (name: string, patch: { pos: [number, number, number]; size: [number, number, number]; rot: [number, number, number] }) => void;
  onFrameCaptured?: (jpegDataUrl: string) => void;
  scaleVec?: [number, number, number];
  tintHex?: string;
  vfx?: VfxStageState;
  entity?: EntityStageState;
  jumpTrigger?: number;
  stageCommand?: { seq: number; action: string; payload: Record<string, any> } | null;
}> = ({
  mode, title, emptyMessage, fitOnLoad, active = true, parts, sockets = [], selectedPartName, onSelectPart, onTransformPart, onFrameCaptured, onRendered,
  scaleVec = [1, 1, 1], tintHex, vfx, entity, jumpTrigger = 0, stageCommand,
}) => {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const activeRef = useRef(active);
  activeRef.current = active;
  const sceneRef = useRef<THREE.Scene | null>(null);
  const camRef = useRef<THREE.PerspectiveCamera | null>(null);
  const rendererRef = useRef<THREE.WebGLRenderer | null>(null);
  const ctrlRef = useRef<OrbitControls | null>(null);
  const ambLightRef = useRef<THREE.AmbientLight | null>(null);
  const keyLightRef = useRef<THREE.DirectionalLight | null>(null);
  const subjectRef = useRef<THREE.Group | null>(null);
  const partMeshGroupRef = useRef<THREE.Group | null>(null);
  const socketGroupRef = useRef<THREE.Group | null>(null);
  const vfxGroupRef = useRef<THREE.Group | null>(null);
  const entityOverlayGroupRef = useRef<THREE.Group | null>(null);
  const gridRef = useRef<THREE.GridHelper | null>(null);

  const meshesRef = useRef<THREE.Mesh[]>([]);
  const meshMetaRef = useRef<Map<string, { color: string; transparency: number }>>(new Map());
  const transformControlsRef = useRef<TransformControls | null>(null);
  const transformHelperRef = useRef<THREE.Object3D | null>(null);
  const vfxObjectsRef = useRef<VfxSceneObjects>({ core: null, sparks: null, smoke: null, light: null, anchorY: 5.15 });
  const pendingFirstFrameRef = useRef<{ pending: boolean; parts: StagePart[] }>({ pending: false, parts: [] });

  const [wireframe, setWireframe] = useState(false);
  const [showSockets, setShowSockets] = useState(false);
  const [gizmoMode, setGizmoMode] = useState<"translate" | "rotate" | "scale" | "off">("translate");
  const [walkTest, setWalkTest] = useState(true);
  const [geometryRev, setGeometryRev] = useState(0);
  const jumpStartRef = useRef<number>(0);

  // Live prop/state refs consumed by Layer 1 event listeners and Layer 4 animation loop
  const modeRef = useRef(mode);
  modeRef.current = mode;
  const vfxRef = useRef(vfx);
  vfxRef.current = vfx;
  const entityRef = useRef(entity);
  entityRef.current = entity;
  const walkTestRef = useRef(walkTest);
  walkTestRef.current = walkTest;
  const selectedPartNameRef = useRef(selectedPartName);
  selectedPartNameRef.current = selectedPartName;
  const tintHexRef = useRef(tintHex);
  tintHexRef.current = tintHex;
  const wireframeRef = useRef(wireframe);
  wireframeRef.current = wireframe;
  const onFrameCapturedRef = useRef(onFrameCaptured);
  onFrameCapturedRef.current = onFrameCaptured;
  const onRenderedRef = useRef(onRendered);
  onRenderedRef.current = onRendered;
  const onSelectPartRef = useRef(onSelectPart);
  onSelectPartRef.current = onSelectPart;
  const onTransformPartRef = useRef(onTransformPart);
  onTransformPartRef.current = onTransformPart;

  const activeParts = useMemo(
    () => resolveActiveParts(mode, parts, vfx?.showProp),
    [mode, parts, vfx?.showProp]
  );

  // Parameter-only changes also need a fresh frame acknowledgement.
  useEffect(() => {
    pendingFirstFrameRef.current = { pending: true, parts: activeParts };
  }, [activeParts, vfx, entity, active]);

  const partGeometryKey = useMemo(
    () =>
      JSON.stringify({
        mode,
        entityTrans: mode === "entity" ? (entity?.transparency ?? 0) : 0,
        parts: activeParts.map((p) => [
          p.name,
          p.shape || "block",
          p.pos,
          p.rot || [0, 0, 0],
          p.size,
          p.color,
          p.transparency ?? 0,
        ]),
      }),
    [mode, activeParts, entity?.transparency]
  );

  const socketsKey = useMemo(
    () => JSON.stringify(sockets),
    [sockets]
  );

  const vfxLayersKey = useMemo(() => {
    if (mode !== "vfx" || !vfx) return "";
    return JSON.stringify({ showProp: vfx.showProp !== false, layers: vfx.layers });
  }, [mode, vfx?.showProp, vfx?.layers]);

  const entityOverlayKey = useMemo(() => {
    if (mode !== "entity" || !entity) return "";
    return JSON.stringify({
      lightRange: entity.lightRange,
      walkSpeed: entity.walkSpeed,
      jumpHeight: entity.jumpHeight,
      jumpPower: entity.jumpPower,
    });
  }, [mode, entity?.lightRange, entity?.walkSpeed, entity?.jumpHeight, entity?.jumpPower]);

  useEffect(() => {
    if (mode !== "modeling") return;
    const onKeyDown = (ev: KeyboardEvent) => {
      const tag = (ev.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || ev.metaKey || ev.ctrlKey || ev.altKey) return;
      const k = ev.key.toLowerCase();
      if (k === "w") setGizmoMode("translate");
      else if (k === "e") setGizmoMode("rotate");
      else if (k === "r") setGizmoMode("scale");
      else if (k === "escape") setGizmoMode("off");
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [mode]);

  const fitCamera = () => {
    const cam = camRef.current, ctrl = ctrlRef.current, group = partMeshGroupRef.current;
    if (!cam || !ctrl || !group) return;
    group.updateWorldMatrix(true, true);
    const box = new THREE.Box3().setFromObject(group, true);
    if (box.isEmpty()) {
      ctrl.target.set(0, 3.0, 0);
      cam.position.set(8.5, 6.2, 9.5);
      ctrl.update();
      return;
    }
    const center = box.getCenter(new THREE.Vector3());
    const dir = new THREE.Vector3(0.74, 0.52, -0.86).normalize();
    const right = new THREE.Vector3().crossVectors(cam.up, dir).normalize();
    const up = new THREE.Vector3().crossVectors(dir, right);
    const tan = Math.tan(THREE.MathUtils.degToRad(cam.fov / 2));
    // Fit mesh vertices to both axes, with room for the stage controls.
    let dist = 1;
    const v = new THREE.Vector3();
    for (const mesh of meshesRef.current) {
      const positions = mesh.geometry.getAttribute("position");
      for (let i = 0; i < positions.count; i++) {
        v.fromBufferAttribute(positions, i).applyMatrix4(mesh.matrixWorld).sub(center);
        const extent = Math.max(Math.abs(v.dot(up)) / 0.76, Math.abs(v.dot(right)) / (0.86 * cam.aspect));
        dist = Math.max(dist, v.dot(dir) + extent / tan);
      }
    }
    cam.far = Math.max(200, dist + box.getSize(v).length());
    cam.updateProjectionMatrix();
    ctrl.target.copy(center);
    cam.position.copy(center).addScaledVector(dir, dist);
    ctrl.update();
  };

  useEffect(() => {
    if (jumpTrigger > 0) jumpStartRef.current = performance.now();
  }, [jumpTrigger]);

  const setView = (preset: "iso" | "front" | "side" | "top") => {
    const cam = camRef.current, ctrl = ctrlRef.current;
    if (!cam || !ctrl) return;
    const group = partMeshGroupRef.current;
    const box = group ? new THREE.Box3().setFromObject(group) : null;
    const center = box && !box.isEmpty() ? box.getCenter(new THREE.Vector3()) : new THREE.Vector3(0, 3.0, 0);
    const size = box && !box.isEmpty() ? box.getSize(new THREE.Vector3()) : new THREE.Vector3(6, 6, 6);
    const dist = Math.max(7.5, size.length() * 1.45);
    ctrl.target.copy(center);
    if (preset === "iso") cam.position.set(center.x + dist * 0.65, center.y + dist * 0.45, center.z + dist * 0.72);
    if (preset === "front") cam.position.set(center.x, center.y + 0.3, center.z + dist);
    if (preset === "side") cam.position.set(center.x + dist, center.y + 0.3, center.z);
    if (preset === "top") cam.position.set(center.x, center.y + dist * 1.2, center.z + 0.01);
    ctrl.update();
  };

  useEffect(() => {
    if (!stageCommand) return;
    const { action, payload } = stageCommand;
    if (action === "camera") {
      const preset = payload.preset === "persp" ? "iso" : payload.preset;
      if (preset === "fit") fitCamera();
      else if (preset === "iso" || preset === "front" || preset === "side" || preset === "top") setView(preset);
    } else if (action === "wireframe") {
      setWireframe((prev) => (typeof payload.value === "boolean" ? payload.value : !prev));
    } else if (action === "sockets") {
      setShowSockets((prev) => (typeof payload.value === "boolean" ? payload.value : !prev));
    } else if (action === "gizmo") {
      const m = payload.mode;
      if (m === "translate" || m === "rotate" || m === "scale" || m === "off") setGizmoMode(m);
    } else if (action === "entity_jump") {
      jumpStartRef.current = performance.now();
    }
  }, [stageCommand]);

  // Helper: apply selection highlight, tint, and wireframe directly to existing mesh materials
  const applyInteractionMaterials = () => {
    const curMode = modeRef.current;
    const curSel = selectedPartNameRef.current;
    const curTint = tintHexRef.current;
    const curWire = wireframeRef.current;
    for (const mesh of meshesRef.current) {
      const mat = mesh.material as THREE.MeshStandardMaterial | undefined;
      if (!mat) continue;
      const meta = meshMetaRef.current.get(mesh.name);
      const isSel = Boolean(curSel && mesh.name === curSel);
      const col = isSel && curTint
        ? curTint
        : !curSel && curTint && curMode === "modeling"
          ? curTint
          : (meta?.color || "#94a3b8");
      mat.color.set(col);
      mat.wireframe = curWire;
      mat.emissive.setHex(isSel ? 0x38bdf8 : 0x000000);
      mat.emissiveIntensity = isSel ? 0.35 : 0;
    }
  };

  // =========================================================================
  // LAYER 1: Mount / Unmount — renderer, camera, scene, OrbitControls, lights
  // Created ONCE on mount and disposed ONLY on unmount.
  // =========================================================================
  useEffect(() => {
    const el = hostRef.current;
    if (!el) return;

    const scene = new THREE.Scene();
    scene.background = new THREE.Color(0x0b101c);
    sceneRef.current = scene;

    const w = Math.max(el.clientWidth, 320);
    const h = Math.max(el.clientHeight, 260);
    const camera = new THREE.PerspectiveCamera(42, w / h, 0.1, 200);
    camera.position.set(8.5, 6.2, 9.5);
    camRef.current = camera;

    const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true, powerPreference: "high-performance" });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(w, h);
    el.innerHTML = "";
    el.appendChild(renderer.domElement);
    rendererRef.current = renderer;

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.target.set(0, 3.0, 0);
    controls.update();
    ctrlRef.current = controls;

    const amb = new THREE.AmbientLight(0xffffff, 0.72);
    const key = new THREE.DirectionalLight(0xfff7ed, 1.15);
    key.position.set(8, 14, 9);
    const rim = new THREE.DirectionalLight(0x60a5fa, 0.55);
    rim.position.set(-9, 7, -8);
    scene.add(amb, key, rim);
    ambLightRef.current = amb;
    keyLightRef.current = key;

    const grid = new THREE.GridHelper(24, 24, 0x3b82f6, 0x1e293b);
    (grid.material as THREE.Material).transparent = true;
    (grid.material as THREE.Material).opacity = 0.45;
    scene.add(grid);
    gridRef.current = grid;

    const subjectGroup = new THREE.Group();
    const partMeshGroup = new THREE.Group();
    const socketGroup = new THREE.Group();
    subjectGroup.add(partMeshGroup, socketGroup);
    scene.add(subjectGroup);
    subjectRef.current = subjectGroup;
    partMeshGroupRef.current = partMeshGroup;
    socketGroupRef.current = socketGroup;

    const vfxGroup = new THREE.Group();
    scene.add(vfxGroup);
    vfxGroupRef.current = vfxGroup;

    const entityOverlayGroup = new THREE.Group();
    scene.add(entityOverlayGroup);
    entityOverlayGroupRef.current = entityOverlayGroup;

    const raycaster = new THREE.Raycaster();
    const onPointerDown = (ev: PointerEvent) => {
      const cb = onSelectPartRef.current;
      const meshes = meshesRef.current;
      if (!cb || !meshes.length) return;
      const tc = transformControlsRef.current;
      if (tc && (tc.dragging || tc.axis)) return;
      const rect = renderer.domElement.getBoundingClientRect();
      const ndc = new THREE.Vector2(
        ((ev.clientX - rect.left) / rect.width) * 2 - 1,
        -((ev.clientY - rect.top) / rect.height) * 2 + 1
      );
      raycaster.setFromCamera(ndc, camera);
      const hits = raycaster.intersectObjects(meshes, false);
      if (hits.length > 0 && hits[0].object.name) cb(hits[0].object.name);
    };
    renderer.domElement.addEventListener("pointerdown", onPointerDown);

    const ro = new ResizeObserver(() => {
      if (!el.clientWidth || !el.clientHeight) return;
      const nw = Math.max(el.clientWidth, 240);
      const nh = Math.max(el.clientHeight, 220);
      const oldAspect = camera.aspect;
      camera.aspect = nw / nh;
      if (modeRef.current === "modeling" && camera.aspect !== oldAspect) {
        const ratio = Math.min(1, oldAspect) / Math.min(1, camera.aspect);
        camera.position.sub(controls.target).multiplyScalar(ratio).add(controls.target);
      }
      camera.updateProjectionMatrix();
      renderer.setSize(nw, nh);
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
      renderer.domElement.removeEventListener("pointerdown", onPointerDown);

      if (transformControlsRef.current) {
        transformControlsRef.current.detach();
        if (transformHelperRef.current) scene.remove(transformHelperRef.current);
        transformControlsRef.current.dispose();
        transformControlsRef.current = null;
        transformHelperRef.current = null;
      }

      disposeObject3D(partMeshGroup);
      partMeshGroup.clear();
      disposeObject3D(socketGroup);
      socketGroup.clear();
      disposeObject3D(vfxGroup);
      vfxGroup.clear();
      disposeObject3D(entityOverlayGroup);
      entityOverlayGroup.clear();
      disposeObject3D(grid);

      meshesRef.current = [];
      meshMetaRef.current.clear();
      vfxObjectsRef.current = { core: null, sparks: null, smoke: null, light: null, anchorY: 5.15 };

      controls.dispose();
      renderer.dispose();
      if (renderer.domElement.parentNode) {
        renderer.domElement.parentNode.removeChild(renderer.domElement);
      }

      sceneRef.current = null;
      camRef.current = null;
      rendererRef.current = null;
      ctrlRef.current = null;
      ambLightRef.current = null;
      keyLightRef.current = null;
      subjectRef.current = null;
      partMeshGroupRef.current = null;
      socketGroupRef.current = null;
      vfxGroupRef.current = null;
      entityOverlayGroupRef.current = null;
      gridRef.current = null;
    };
  }, []);

  // =========================================================================
  // LAYER 2: Asset / Geometry — rebuild meshes/materials only when geometry
  // or mode/backdrop/vfx/entity definitions actually change. Never recreates
  // WebGLRenderer or resets camera position/target.
  // =========================================================================
  useEffect(() => {
    const scene = sceneRef.current;
    const amb = ambLightRef.current;
    const key = keyLightRef.current;
    const subjectGroup = subjectRef.current;
    if (!scene || !amb || !key) return;
    const bgHex = mode === "vfx"
      ? (vfx?.backdrop === "day" ? 0xcbd5e1 : vfx?.backdrop === "dusk" ? 0x1e1b4b : 0x070b14)
      : 0x0b101c;
    scene.background = new THREE.Color(bgHex);
    amb.intensity = mode === "modeling" ? 1.15 : mode === "vfx" && vfx?.backdrop === "night" ? 0.25 : 0.72;
    key.intensity = mode === "modeling" ? 1.55 : mode === "vfx" && vfx?.backdrop === "night" ? 0.45 : 1.15;
    if (subjectGroup && mode !== "entity") {
      subjectGroup.position.y = 0;
      subjectGroup.rotation.y = 0;
    }
  }, [mode, vfx?.backdrop]);

  useEffect(() => {
    const partMeshGroup = partMeshGroupRef.current;
    if (!partMeshGroup) return;

    // Detach transformControls before disposing old meshes
    if (transformControlsRef.current) {
      transformControlsRef.current.detach();
      if (transformHelperRef.current) transformHelperRef.current.visible = false;
    }

    disposeObject3D(partMeshGroup);
    partMeshGroup.clear();
    const meshes: THREE.Mesh[] = [];
    const metaMap = new Map<string, { color: string; transparency: number }>();

    for (const p of activeParts) {
      const tr = mode === "entity" && entity ? Math.max(p.transparency || 0, entity.transparency) : (p.transparency || 0);
      const baseColor = p.color || "#94a3b8";
      const mat = new THREE.MeshStandardMaterial({
        color: new THREE.Color(baseColor),
        roughness: 0.52,
        metalness: 0.14,
        wireframe: wireframeRef.current,
        transparent: tr > 0.01,
        opacity: Math.max(0.08, 1 - tr),
        emissive: new THREE.Color(0x000000),
        emissiveIntensity: 0,
      });
      const mesh = new THREE.Mesh(makeGeom(p), mat);
      mesh.name = p.name;
      mesh.position.set(p.pos[0], p.pos[1], p.pos[2]);
      if (p.rot) mesh.rotation.set(p.rot[0], p.rot[1], p.rot[2]);
      mesh.scale.set(p.size[0], p.size[1], p.size[2]);
      partMeshGroup.add(mesh);
      meshes.push(mesh);
      metaMap.set(p.name, { color: baseColor, transparency: tr });
    }

    meshesRef.current = meshes;
    meshMetaRef.current = metaMap;
    applyInteractionMaterials();
    setGeometryRev((r) => r + 1);
  }, [partGeometryKey]);

  useEffect(() => {
    const subjectGroup = subjectRef.current;
    if (!subjectGroup) return;
    subjectGroup.scale.set(scaleVec[0], scaleVec[1], scaleVec[2]);
  }, [scaleVec[0], scaleVec[1], scaleVec[2]]);

  useEffect(() => {
    const socketGroup = socketGroupRef.current;
    if (!socketGroup) return;
    disposeObject3D(socketGroup);
    socketGroup.clear();
    if (mode === "modeling") {
      for (const sk of sockets) {
        const sMesh = new THREE.Mesh(new THREE.SphereGeometry(0.24, 14, 12), new THREE.MeshBasicMaterial({ color: 0xf59e0b }));
        sMesh.name = `socket:${sk.name}`;
        sMesh.position.set(sk.offset[0], sk.offset[1], sk.offset[2]);
        socketGroup.add(sMesh);
      }
    }
  }, [mode, socketsKey]);

  // Keep user orbit and zoom on edits. Only reframe when loading a different asset.
  useEffect(() => {
    if (mode === "modeling" && fitOnLoad) fitCamera();
  }, [mode, fitOnLoad]);

  useEffect(() => {
    const vfxGroup = vfxGroupRef.current;
    if (!vfxGroup) return;
    disposeObject3D(vfxGroup);
    vfxGroup.clear();

    const anchorY = mode === "vfx" && activeParts.length
      ? Math.max(...activeParts.map(part => part.pos[1] + part.size[1] / 2)) : 2.6;
    let core: THREE.Mesh | null = null;
    let sparks: THREE.Points | null = null;
    let smoke: THREE.Points | null = null;
    let light: THREE.PointLight | null = null;

    if (mode === "vfx" && vfx) {
      if (vfx.layers.core.enabled) {
        core = new THREE.Mesh(
          new THREE.SphereGeometry(0.38 * vfx.layers.core.intensity, 18, 14),
          new THREE.MeshBasicMaterial({ color: new THREE.Color(vfx.layers.core.color), transparent: true, opacity: 0.92 })
        );
        core.position.set(0, anchorY, 0);
        vfxGroup.add(core);
      }
      if (vfx.layers.sparks.enabled) {
        const n = Math.max(18, Math.min(180, Math.round(vfx.layers.sparks.rate * 2.5)));
        const pos = new Float32Array(n * 3);
        for (let i = 0; i < n; i++) {
          pos[i * 3] = (Math.random() - 0.5) * 1.4;
          pos[i * 3 + 1] = anchorY + Math.random() * 2.8;
          pos[i * 3 + 2] = (Math.random() - 0.5) * 1.4;
        }
        const g = new THREE.BufferGeometry();
        g.setAttribute("position", new THREE.BufferAttribute(pos, 3));
        sparks = new THREE.Points(g, new THREE.PointsMaterial({ color: new THREE.Color(vfx.layers.sparks.color), size: 0.14, transparent: true, opacity: 0.9 }));
        vfxGroup.add(sparks);
      }
      if (vfx.layers.smoke.enabled) {
        const n = 42;
        const pos = new Float32Array(n * 3);
        for (let i = 0; i < n; i++) {
          pos[i * 3] = (Math.random() - 0.5) * 1.8;
          pos[i * 3 + 1] = anchorY + 0.6 + Math.random() * 3.6;
          pos[i * 3 + 2] = (Math.random() - 0.5) * 1.8;
        }
        const g = new THREE.BufferGeometry();
        g.setAttribute("position", new THREE.BufferAttribute(pos, 3));
        smoke = new THREE.Points(g, new THREE.PointsMaterial({ color: new THREE.Color(vfx.layers.smoke.color), size: 0.58, transparent: true, opacity: vfx.layers.smoke.opacity }));
        vfxGroup.add(smoke);
      }
      if (vfx.layers.light.enabled) {
        light = new THREE.PointLight(new THREE.Color(vfx.layers.light.color), 3.6, Math.max(4, vfx.layers.light.range));
        light.position.set(0, anchorY, 0);
        vfxGroup.add(light);
      }
    }
    vfxObjectsRef.current = { core, sparks, smoke, light, anchorY };
  }, [mode, vfxLayersKey, activeParts]);

  useEffect(() => {
    const entityOverlayGroup = entityOverlayGroupRef.current;
    if (!entityOverlayGroup) return;
    disposeObject3D(entityOverlayGroup);
    entityOverlayGroup.clear();

    if (mode === "entity" && entity) {
      const r = Math.max(1.2, Math.min(11, entity.lightRange > 0 ? entity.lightRange * 0.25 : entity.walkSpeed * 0.16));
      const ring = new THREE.Mesh(
        new THREE.RingGeometry(r - 0.09, r, 48),
        new THREE.MeshBasicMaterial({ color: 0x38bdf8, side: THREE.DoubleSide, transparent: true, opacity: 0.72 })
      );
      ring.rotation.x = -Math.PI / 2;
      ring.position.y = 0.04;
      entityOverlayGroup.add(ring);

      const jh = Math.max(1, Math.min(12, entity.jumpHeight || (entity.jumpPower * 0.14)));
      const ruler = new THREE.Mesh(
        new THREE.BoxGeometry(0.08, jh, 0.08),
        new THREE.MeshBasicMaterial({ color: 0x10b981, transparent: true, opacity: 0.7 })
      );
      ruler.position.set(2.3, jh / 2, 0);
      entityOverlayGroup.add(ruler);
    }
  }, [mode, entityOverlayKey]);

  // =========================================================================
  // LAYER 3: Interaction — selection highlight, tint, wireframe, socket
  // visibility, and TransformControls attachment updated in-place.
  // =========================================================================
  useEffect(() => {
    applyInteractionMaterials();
  }, [mode, selectedPartName, tintHex, wireframe, geometryRev]);

  useEffect(() => {
    const socketGroup = socketGroupRef.current;
    if (!socketGroup) return;
    socketGroup.visible = mode === "modeling" && showSockets;
  }, [mode, showSockets]);

  useEffect(() => {
    const scene = sceneRef.current;
    const camera = camRef.current;
    const renderer = rendererRef.current;
    const controls = ctrlRef.current;
    if (!scene || !camera || !renderer || !controls) return;

    const shouldAttach = mode === "modeling" && gizmoMode !== "off" && Boolean(selectedPartName);
    const selectedMesh = shouldAttach
      ? meshesRef.current.find((m) => m.name === selectedPartName) || null
      : null;

    if (!selectedMesh) {
      if (transformControlsRef.current) {
        transformControlsRef.current.detach();
        if (transformHelperRef.current) transformHelperRef.current.visible = false;
      }
      controls.enabled = true;
      return;
    }

    let tc = transformControlsRef.current;
    if (!tc) {
      tc = new TransformControls(camera, renderer.domElement);
      tc.setSize(0.85);
      const helper = tc.getHelper();
      scene.add(helper);
      tc.addEventListener("dragging-changed", (ev: any) => {
        const dragging = Boolean(ev?.value);
        if (ctrlRef.current) ctrlRef.current.enabled = !dragging;
        const activeName = selectedPartNameRef.current;
        const attachedObj = tc?.object as THREE.Mesh | undefined;
        if (!dragging && activeName && attachedObj && onTransformPartRef.current) {
          const r2 = (n: number) => Number(n.toFixed(2));
          onTransformPartRef.current(activeName, {
            pos: [r2(attachedObj.position.x), r2(attachedObj.position.y), r2(attachedObj.position.z)],
            size: [
              Math.max(0.05, r2(Math.abs(attachedObj.scale.x))),
              Math.max(0.05, r2(Math.abs(attachedObj.scale.y))),
              Math.max(0.05, r2(Math.abs(attachedObj.scale.z))),
            ],
            rot: [r2(attachedObj.rotation.x), r2(attachedObj.rotation.y), r2(attachedObj.rotation.z)],
          });
        }
      });
      transformControlsRef.current = tc;
      transformHelperRef.current = helper;
    }

    tc.setMode(gizmoMode as "translate" | "rotate" | "scale");
    tc.attach(selectedMesh);
    if (transformHelperRef.current) transformHelperRef.current.visible = true;
  }, [mode, gizmoMode, selectedPartName, geometryRev]);

  // =========================================================================
  // LAYER 4: Dynamic — animation, walkTest, VFX particles, and frame capture
  // Reads refs directly so toggling play/walkTest/selection never restarts.
  // =========================================================================
  useEffect(() => {
    let raf = 0;
    let lastT = performance.now();
    const mountTime = lastT;
    let lastCapture = 0;

    const tick = (now: number) => {
      raf = requestAnimationFrame(tick);
      if (!activeRef.current) return;
      const renderer = rendererRef.current;
      const scene = sceneRef.current;
      const camera = camRef.current;
      const controls = ctrlRef.current;
      const subjectGroup = subjectRef.current;
      if (!renderer || !scene || !camera || !controls || !subjectGroup) return;

      const dt = Math.min(0.05, (now - lastT) / 1000);
      lastT = now;
      controls.update();

      const curMode = modeRef.current;
      const curVfx = vfxRef.current;
      const curEntity = entityRef.current;
      const curWalk = walkTestRef.current;
      const vfxObjs = vfxObjectsRef.current;

      if (curMode === "vfx" && curVfx && curVfx.playing) {
        const speed = curVfx.speed || 1;
        const sp = dt * speed;
        const anchorY = vfxObjs.anchorY;
        if (vfxObjs.core) vfxObjs.core.scale.setScalar(1 + Math.sin(now * 0.012 * speed) * 0.12);
        if (vfxObjs.light) vfxObjs.light.intensity = 3.2 + Math.sin(now * 0.016) * 0.65;
        if (vfxObjs.sparks) {
          const arr = (vfxObjs.sparks.geometry.attributes.position as THREE.BufferAttribute).array as Float32Array;
          for (let i = 0; i < arr.length; i += 3) {
            arr[i + 1] += sp * 1.45;
            arr[i] += Math.sin(now * 0.004 + i) * sp * 0.25;
            if (arr[i + 1] > anchorY + 3.2) {
              arr[i + 1] = anchorY;
              arr[i] = (Math.random() - 0.5) * 1.1;
            }
          }
          vfxObjs.sparks.geometry.attributes.position.needsUpdate = true;
        }
        if (vfxObjs.smoke) {
          const arr = (vfxObjs.smoke.geometry.attributes.position as THREE.BufferAttribute).array as Float32Array;
          for (let i = 0; i < arr.length; i += 3) {
            arr[i + 1] += sp * 0.72;
            if (arr[i + 1] > anchorY + 4.4) arr[i + 1] = anchorY + 0.5;
          }
          vfxObjs.smoke.geometry.attributes.position.needsUpdate = true;
        }
      }

      if (curMode === "entity" && curEntity) {
        const elapsedJump = (now - jumpStartRef.current) / 1000;
        const jh = Math.max(1.2, Math.min(10, curEntity.jumpHeight || curEntity.jumpPower * 0.14));
        const jumpY = elapsedJump > 0 && elapsedJump < 0.75 ? Math.sin((elapsedJump / 0.75) * Math.PI) * (jh * 0.45) : 0;
        const bob = curWalk ? Math.abs(Math.sin(now * 0.001 * Math.max(2, curEntity.walkSpeed * 0.45))) * 0.18 : 0;
        subjectGroup.position.y = jumpY + bob;
        if (curEntity.autoRotate && curWalk) subjectGroup.rotation.y += dt * 0.35;
      }

      renderer.render(scene, camera);

      const pending = pendingFirstFrameRef.current;
      if (pending.pending && !renderer.getContext().isContextLost()) {
        pending.pending = false;
        onRenderedRef.current?.(pending.parts);
      }

      const cb = onFrameCapturedRef.current;
      if (cb && (now - lastCapture > 2500 || (lastCapture === 0 && now - mountTime > 250))) {
        lastCapture = now;
        try {
          const url = renderer.domElement.toDataURL("image/jpeg", 0.72);
          if (url && url.length > 100) cb(url);
        } catch {}
      }
    };

    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, []);

  const modelingStats = useMemo(() => {
    if (mode !== "modeling") return null;
    if (!parts?.length) return null;
    const active = parts;
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity, minZ = Infinity, maxZ = -Infinity;
    let tris = 0;
    for (const p of active) {
      const [x0, x1, y0, y1, z0, z1] = partBounds(p);
      minX = Math.min(minX, x0); maxX = Math.max(maxX, x1);
      minY = Math.min(minY, y0); maxY = Math.max(maxY, y1);
      minZ = Math.min(minZ, z0); maxZ = Math.max(maxZ, z1);
      tris += estimatePartTriangles(p);
    }
    const w = Number.isFinite(minX) ? Math.max(0, (maxX - minX) * scaleVec[0]) : 0;
    const h = Number.isFinite(minY) ? Math.max(0, (maxY - minY) * scaleVec[1]) : 0;
    const d = Number.isFinite(minZ) ? Math.max(0, (maxZ - minZ) * scaleVec[2]) : 0;
    return { count: active.length, w, h, d, tris };
  }, [mode, parts, scaleVec[0], scaleVec[1], scaleVec[2]]);

  const hpPct = entity && entity.maxHealth > 0 ? Math.max(0, Math.min(100, (entity.health / entity.maxHealth) * 100)) : 100;
  return (
    <div className="gc-stage-wrap">
      <div className="gc-stage-hud-top">
        <span className="gc-stage-badge">{title || (mode === "modeling" ? "3D 建模渲染舞台" : mode === "vfx" ? "3D 特效渲染舞台" : "3D 实体试测舞台")}</span>
        <div className="gc-stage-btns">
          <button type="button" onClick={() => setView("iso")}>透视</button>
          <button type="button" onClick={() => setView("front")}>前视</button>
          <button type="button" onClick={() => setView("side")}>侧视</button>
          <button type="button" onClick={() => setView("top")}>顶视</button>
          <button type="button" onClick={fitCamera} title="根据当前模型包围盒自动居中适配镜头">适配</button>
          {mode === "modeling" && (
            <>
              <button type="button" aria-pressed={gizmoMode === "translate"} onClick={() => setGizmoMode((m) => (m === "translate" ? "off" : "translate"))} title="移动操柄 (W)">移动</button>
              <button type="button" aria-pressed={gizmoMode === "rotate"} onClick={() => setGizmoMode((m) => (m === "rotate" ? "off" : "rotate"))} title="旋转操柄 (E)">旋转</button>
              <button type="button" aria-pressed={gizmoMode === "scale"} onClick={() => setGizmoMode((m) => (m === "scale" ? "off" : "scale"))} title="缩放操柄 (R)">缩放</button>
              <button type="button" aria-pressed={wireframe} onClick={() => setWireframe((v) => !v)}>线框</button>
              <button type="button" aria-pressed={showSockets} onClick={() => setShowSockets((v) => !v)}>挂点</button>
            </>
          )}
          {mode === "entity" && <button type="button" aria-pressed={walkTest} onClick={() => setWalkTest((v) => !v)}>{walkTest ? "暂停步伐" : "步伐试测"}</button>}
        </div>
      </div>
      {mode === "modeling" && !activeParts.length && (
        <div className="gc-empty-model" role="status">{emptyMessage || "在对话中描述模型，生成的部件会逐步出现在这里"}</div>
      )}
      {mode === "modeling" && modelingStats && (
        <div className="gc-stage-entity-hud" style={{ display: "flex", justifyContent: "space-between", gap: 8, fontSize: 11 }}>
          <span>{modelingStats.count} 部件 · 尺寸 {modelingStats.w.toFixed(1)}×{modelingStats.h.toFixed(1)}×{modelingStats.d.toFixed(1)}m · 约 {modelingStats.tris} 面</span>
          <span>{selectedPartName ? `已选：${selectedPartName}` : "点击部件或大纲精修"}</span>
        </div>
      )}
      {mode === "entity" && entity && (
        <div className="gc-stage-entity-hud">
          <div className="gc-stage-hp"><span>{entity.name} · HP {Math.round(entity.health)}/{Math.round(entity.maxHealth)}</span><div className="gc-stage-hp-bar"><i style={{ width: `${hpPct}%` }} /></div></div>
          <div className="gc-stage-stats">移速 {entity.walkSpeed} · 跳高 {(entity.jumpHeight || entity.jumpPower * 0.14).toFixed(1)} · 范围 {entity.lightRange || (entity.walkSpeed * 0.6).toFixed(1)}</div>
        </div>
      )}
      <div ref={hostRef} className="gc-stage-canvas" />
    </div>
  );
};
