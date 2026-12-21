import React, { useEffect, useRef, useState } from "react";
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

export const DEMO_TREE_PARTS: StagePart[] = [
  { name: "Trunk", shape: "cylinder", pos: [0, 2.2, 0], size: [1.1, 4.4, 1.1], color: "#5c4033" },
  { name: "CanopyLower", shape: "ball", pos: [0, 4.8, 0], size: [4.2, 3.0, 4.2], color: "#2d6a4f" },
  { name: "CanopyMid", shape: "ball", pos: [0.2, 6.4, -0.1], size: [3.2, 2.5, 3.2], color: "#40916c" },
  { name: "CanopyTop", shape: "ball", pos: [-0.1, 7.8, 0.1], size: [2.0, 1.8, 2.0], color: "#52b788" },
  { name: "GlowFruit_1", shape: "ball", pos: [1.5, 4.5, 0.9], size: [0.45, 0.45, 0.45], color: "#fde047" },
  { name: "GlowFruit_2", shape: "ball", pos: [-1.2, 5.6, 1.0], size: [0.42, 0.42, 0.42], color: "#7dd3fc" },
];

export const DEMO_LANTERN_PARTS: StagePart[] = [
  { name: "PostBase", shape: "cylinder", pos: [0, 0.25, 0], size: [1.1, 0.5, 1.1], color: "#334155" },
  { name: "PostShaft", shape: "cylinder", pos: [0, 2.6, 0], size: [0.32, 4.6, 0.32], color: "#1e293b" },
  { name: "LanternHousing", shape: "block", pos: [0, 5.1, 0], size: [0.95, 1.15, 0.95], color: "#0f172a" },
  { name: "LanternGlass", shape: "block", pos: [0, 5.1, 0], size: [0.76, 0.85, 0.76], color: "#fef08a", transparency: 0.25 },
  { name: "LanternCap", shape: "wedge", pos: [0, 5.85, 0], size: [1.1, 0.45, 1.1], color: "#1e293b" },
];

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

export const RenderStage3D: React.FC<{
  mode: "modeling" | "vfx" | "entity";
  title?: string;
  parts?: StagePart[];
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
  mode, title, parts, sockets = [], selectedPartName, onSelectPart, onTransformPart, onFrameCaptured, onRendered,
  scaleVec = [1, 1, 1], tintHex, vfx, entity, jumpTrigger = 0, stageCommand,
}) => {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const camRef = useRef<THREE.PerspectiveCamera | null>(null);
  const ctrlRef = useRef<OrbitControls | null>(null);
  const subjectRef = useRef<THREE.Group | null>(null);
  const [wireframe, setWireframe] = useState(false);
  const [showSockets, setShowSockets] = useState(true);
  const [gizmoMode, setGizmoMode] = useState<"translate" | "rotate" | "scale" | "off">("translate");
  const [walkTest, setWalkTest] = useState(true);
  const jumpStartRef = useRef<number>(0);
  const onFrameCapturedRef = useRef(onFrameCaptured);
  onFrameCapturedRef.current = onFrameCaptured;
  const onTransformPartRef = useRef(onTransformPart);
  onTransformPartRef.current = onTransformPart;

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
    const cam = camRef.current, ctrl = ctrlRef.current, group = subjectRef.current;
    if (!cam || !ctrl || !group) return;
    const box = new THREE.Box3().setFromObject(group);
    if (box.isEmpty()) {
      ctrl.target.set(0, 3.0, 0);
      cam.position.set(8.5, 6.2, 9.5);
      ctrl.update();
      return;
    }
    const center = box.getCenter(new THREE.Vector3());
    const size = box.getSize(new THREE.Vector3());
    const radius = Math.max(0.9, size.length() * 0.5);
    const fovRad = THREE.MathUtils.degToRad(cam.fov || 42);
    const dist = Math.max(3.2, (radius / Math.sin(fovRad / 2)) * 1.18);
    const dir = new THREE.Vector3(0.74, 0.52, 0.86).normalize();
    ctrl.target.copy(center);
    cam.position.copy(center).addScaledVector(dir, dist);
    ctrl.update();
  };

  useEffect(() => {
    if (jumpTrigger > 0) jumpStartRef.current = performance.now();
  }, [jumpTrigger]);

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

  const setView = (preset: "iso" | "front" | "side" | "top") => {
    const cam = camRef.current, ctrl = ctrlRef.current;
    if (!cam || !ctrl) return;
    const group = subjectRef.current;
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
    const el = hostRef.current;
    if (!el) return;
    const scene = new THREE.Scene();
    const bgHex = mode === "vfx"
      ? (vfx?.backdrop === "day" ? 0xcbd5e1 : vfx?.backdrop === "dusk" ? 0x1e1b4b : 0x070b14)
      : 0x0b101c;
    scene.background = new THREE.Color(bgHex);
    const w = Math.max(el.clientWidth, 320), h = Math.max(el.clientHeight, 260);
    const camera = new THREE.PerspectiveCamera(42, w / h, 0.1, 200);
    camera.position.set(8.5, 6.2, 9.5);
    camRef.current = camera;

    const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true, powerPreference: "high-performance" });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(w, h);
    el.innerHTML = "";
    el.appendChild(renderer.domElement);

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.target.set(0, 3.0, 0);
    controls.update();
    ctrlRef.current = controls;

    const amb = new THREE.AmbientLight(0xffffff, mode === "vfx" && vfx?.backdrop === "night" ? 0.25 : 0.72);
    const key = new THREE.DirectionalLight(0xfff7ed, mode === "vfx" && vfx?.backdrop === "night" ? 0.45 : 1.15);
    key.position.set(8, 14, 9);
    const rim = new THREE.DirectionalLight(0x60a5fa, 0.55);
    rim.position.set(-9, 7, -8);
    scene.add(amb, key, rim);

    const grid = new THREE.GridHelper(24, 24, 0x3b82f6, 0x1e293b);
    (grid.material as THREE.Material).transparent = true;
    (grid.material as THREE.Material).opacity = 0.45;
    scene.add(grid);

    const subjectGroup = new THREE.Group();
    subjectRef.current = subjectGroup;
    scene.add(subjectGroup);
    const activeParts = parts && parts.length > 0
      ? parts
      : mode === "entity" ? DEMO_CHARACTER_PARTS
      : mode === "vfx" ? (vfx?.showProp !== false ? DEMO_LANTERN_PARTS : [])
      : DEMO_TREE_PARTS;
    const meshes: THREE.Mesh[] = [];
    for (const p of activeParts) {
      const isSel = Boolean(selectedPartName && p.name === selectedPartName);
      const col = isSel && tintHex ? tintHex : (!selectedPartName && tintHex && mode === "modeling" ? tintHex : p.color);
      const tr = mode === "entity" && entity ? Math.max(p.transparency || 0, entity.transparency) : (p.transparency || 0);
      const mat = new THREE.MeshStandardMaterial({
        color: new THREE.Color(col || "#94a3b8"), roughness: 0.52, metalness: 0.14, wireframe,
        transparent: tr > 0.01, opacity: Math.max(0.08, 1 - tr),
        emissive: isSel ? new THREE.Color(0x38bdf8) : new THREE.Color(0x000000), emissiveIntensity: isSel ? 0.35 : 0,
      });
      const mesh = new THREE.Mesh(makeGeom(p), mat);
      mesh.name = p.name;
      mesh.position.set(p.pos[0], p.pos[1], p.pos[2]);
      if (p.rot) mesh.rotation.set(p.rot[0], p.rot[1], p.rot[2]);
      mesh.scale.set(p.size[0], p.size[1], p.size[2]);
      subjectGroup.add(mesh);
      meshes.push(mesh);
    }
    subjectGroup.scale.set(scaleVec[0], scaleVec[1], scaleVec[2]);

    if (mode === "modeling" && showSockets) {
      const sockList = sockets.length ? sockets : [{ name: "lantern_flame", offset: [0, 5.2, 0] as [number, number, number] }];
      for (const sk of sockList) {
        const sMesh = new THREE.Mesh(new THREE.SphereGeometry(0.24, 14, 12), new THREE.MeshBasicMaterial({ color: 0xf59e0b }));
        sMesh.position.set(sk.offset[0], sk.offset[1], sk.offset[2]);
        subjectGroup.add(sMesh);
      }
    }
    let vfxCore: THREE.Mesh | null = null;
    let vfxSparks: THREE.Points | null = null;
    let vfxSmoke: THREE.Points | null = null;
    let vfxLight: THREE.PointLight | null = null;
    const vfxAnchorY = vfx?.showProp !== false ? 5.15 : 2.6;
    if (mode === "vfx" && vfx) {
      if (vfx.layers.core.enabled) {
        vfxCore = new THREE.Mesh(
          new THREE.SphereGeometry(0.38 * vfx.layers.core.intensity, 18, 14),
          new THREE.MeshBasicMaterial({ color: new THREE.Color(vfx.layers.core.color), transparent: true, opacity: 0.92 })
        );
        vfxCore.position.set(0, vfxAnchorY, 0);
        scene.add(vfxCore);
      }
      if (vfx.layers.sparks.enabled) {
        const n = Math.max(18, Math.min(180, Math.round(vfx.layers.sparks.rate * 2.5)));
        const pos = new Float32Array(n * 3);
        for (let i = 0; i < n; i++) {
          pos[i * 3] = (Math.random() - 0.5) * 1.4;
          pos[i * 3 + 1] = vfxAnchorY + Math.random() * 2.8;
          pos[i * 3 + 2] = (Math.random() - 0.5) * 1.4;
        }
        const g = new THREE.BufferGeometry();
        g.setAttribute("position", new THREE.BufferAttribute(pos, 3));
        vfxSparks = new THREE.Points(g, new THREE.PointsMaterial({ color: new THREE.Color(vfx.layers.sparks.color), size: 0.14, transparent: true, opacity: 0.9 }));
        scene.add(vfxSparks);
      }
      if (vfx.layers.smoke.enabled) {
        const n = 42;
        const pos = new Float32Array(n * 3);
        for (let i = 0; i < n; i++) {
          pos[i * 3] = (Math.random() - 0.5) * 1.8;
          pos[i * 3 + 1] = vfxAnchorY + 0.6 + Math.random() * 3.6;
          pos[i * 3 + 2] = (Math.random() - 0.5) * 1.8;
        }
        const g = new THREE.BufferGeometry();
        g.setAttribute("position", new THREE.BufferAttribute(pos, 3));
        vfxSmoke = new THREE.Points(g, new THREE.PointsMaterial({ color: new THREE.Color(vfx.layers.smoke.color), size: 0.58, transparent: true, opacity: vfx.layers.smoke.opacity }));
        scene.add(vfxSmoke);
      }
      if (vfx.layers.light.enabled) {
        vfxLight = new THREE.PointLight(new THREE.Color(vfx.layers.light.color), 3.6, Math.max(4, vfx.layers.light.range));
        vfxLight.position.set(0, vfxAnchorY, 0);
        scene.add(vfxLight);
      }
    }

    if (mode === "entity" && entity) {
      const r = Math.max(1.2, Math.min(11, entity.lightRange > 0 ? entity.lightRange * 0.25 : entity.walkSpeed * 0.16));
      const ring = new THREE.Mesh(
        new THREE.RingGeometry(r - 0.09, r, 48),
        new THREE.MeshBasicMaterial({ color: 0x38bdf8, side: THREE.DoubleSide, transparent: true, opacity: 0.72 })
      );
      ring.rotation.x = -Math.PI / 2;
      ring.position.y = 0.04;
      scene.add(ring);

      const jh = Math.max(1, Math.min(12, entity.jumpHeight || (entity.jumpPower * 0.14)));
      const ruler = new THREE.Mesh(
        new THREE.BoxGeometry(0.08, jh, 0.08),
        new THREE.MeshBasicMaterial({ color: 0x10b981, transparent: true, opacity: 0.7 })
      );
      ruler.position.set(2.3, jh / 2, 0);
      scene.add(ruler);
    }

    let transformControls: TransformControls | null = null;
    let transformHelper: THREE.Object3D | null = null;
    if (mode === "modeling" && gizmoMode !== "off" && selectedPartName) {
      const selectedMesh = meshes.find((m) => m.name === selectedPartName);
      if (selectedMesh) {
        const tc = new TransformControls(camera, renderer.domElement);
        tc.setMode(gizmoMode);
        tc.setSize(0.85);
        tc.attach(selectedMesh);
        const helper = tc.getHelper();
        scene.add(helper);
        tc.addEventListener("dragging-changed", (ev: any) => {
          const dragging = Boolean(ev?.value);
          controls.enabled = !dragging;
          if (!dragging && onTransformPartRef.current) {
            const r2 = (n: number) => Number(n.toFixed(2));
            onTransformPartRef.current(selectedPartName, {
              pos: [r2(selectedMesh.position.x), r2(selectedMesh.position.y), r2(selectedMesh.position.z)],
              size: [
                Math.max(0.05, r2(Math.abs(selectedMesh.scale.x))),
                Math.max(0.05, r2(Math.abs(selectedMesh.scale.y))),
                Math.max(0.05, r2(Math.abs(selectedMesh.scale.z))),
              ],
              rot: [r2(selectedMesh.rotation.x), r2(selectedMesh.rotation.y), r2(selectedMesh.rotation.z)],
            });
          }
        });
        transformControls = tc;
        transformHelper = helper;
      }
    }

    const raycaster = new THREE.Raycaster();
    const onPointerDown = (ev: PointerEvent) => {
      if (!onSelectPart || !meshes.length) return;
      if (transformControls && (transformControls.dragging || transformControls.axis)) return;
      const rect = renderer.domElement.getBoundingClientRect();
      const ndc = new THREE.Vector2(((ev.clientX - rect.left) / rect.width) * 2 - 1, -((ev.clientY - rect.top) / rect.height) * 2 + 1);
      raycaster.setFromCamera(ndc, camera);
      const hits = raycaster.intersectObjects(meshes, false);
      if (hits.length > 0 && hits[0].object.name) onSelectPart(hits[0].object.name);
    };
    renderer.domElement.addEventListener("pointerdown", onPointerDown);

    const ro = new ResizeObserver(() => {
      const nw = Math.max(el.clientWidth, 240), nh = Math.max(el.clientHeight, 220);
      camera.aspect = nw / nh;
      camera.updateProjectionMatrix();
      renderer.setSize(nw, nh);
    });
    ro.observe(el);

    let raf = 0, lastT = performance.now();
    const tick = (now: number) => {
      raf = requestAnimationFrame(tick);
      const dt = Math.min(0.05, (now - lastT) / 1000);
      lastT = now;
      controls.update();
      if (mode === "vfx" && vfx && vfx.playing) {
        const sp = dt * (vfx.speed || 1);
        if (vfxCore) vfxCore.scale.setScalar(1 + Math.sin(now * 0.012 * (vfx.speed || 1)) * 0.12);
        if (vfxLight) vfxLight.intensity = 3.2 + Math.sin(now * 0.016) * 0.65;
        if (vfxSparks) {
          const arr = (vfxSparks.geometry.attributes.position as THREE.BufferAttribute).array as Float32Array;
          for (let i = 0; i < arr.length; i += 3) {
            arr[i + 1] += sp * 1.45;
            arr[i] += Math.sin(now * 0.004 + i) * sp * 0.25;
            if (arr[i + 1] > vfxAnchorY + 3.2) { arr[i + 1] = vfxAnchorY; arr[i] = (Math.random() - 0.5) * 1.1; }
          }
          vfxSparks.geometry.attributes.position.needsUpdate = true;
        }
        if (vfxSmoke) {
          const arr = (vfxSmoke.geometry.attributes.position as THREE.BufferAttribute).array as Float32Array;
          for (let i = 0; i < arr.length; i += 3) {
            arr[i + 1] += sp * 0.72;
            if (arr[i + 1] > vfxAnchorY + 4.4) arr[i + 1] = vfxAnchorY + 0.5;
          }
          vfxSmoke.geometry.attributes.position.needsUpdate = true;
        }
      }
      if (mode === "entity" && entity) {
        const elapsedJump = (now - jumpStartRef.current) / 1000;
        const jh = Math.max(1.2, Math.min(10, entity.jumpHeight || entity.jumpPower * 0.14));
        const jumpY = elapsedJump > 0 && elapsedJump < 0.75 ? Math.sin((elapsedJump / 0.75) * Math.PI) * (jh * 0.45) : 0;
        const bob = walkTest ? Math.abs(Math.sin(now * 0.001 * Math.max(2, entity.walkSpeed * 0.45))) * 0.18 : 0;
        subjectGroup.position.y = jumpY + bob;
        if (entity.autoRotate && walkTest) subjectGroup.rotation.y += dt * 0.35;
      }
      renderer.render(scene, camera);
      if (firstFrame && !renderer.getContext().isContextLost()) {
        firstFrame = false;
        onRendered?.(activeParts);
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
    const mountTime = performance.now();
    let lastCapture = 0;
    let firstFrame = true;
    raf = requestAnimationFrame(tick);
    return () => {
      cancelAnimationFrame(raf); ro.disconnect();
      renderer.domElement.removeEventListener("pointerdown", onPointerDown);
      if (transformControls) {
        transformControls.detach();
        if (transformHelper) scene.remove(transformHelper);
        transformControls.dispose();
      }
      scene.traverse((obj) => {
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
      controls.dispose(); renderer.dispose();
      if (renderer.domElement.parentNode) {
        renderer.domElement.parentNode.removeChild(renderer.domElement);
      }
    };
  }, [mode, parts, sockets, selectedPartName, scaleVec[0], scaleVec[1], scaleVec[2], tintHex, wireframe, showSockets, gizmoMode, walkTest, vfx, entity]);

  const modelingStats = React.useMemo(() => {
    if (mode !== "modeling") return null;
    const active = parts && parts.length > 0 ? parts : DEMO_TREE_PARTS;
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity, minZ = Infinity, maxZ = -Infinity;
    let tris = 0;
    for (const p of active) {
      const hx = Math.abs(p.size[0] || 0) * 0.5;
      const hy = Math.abs(p.size[1] || 0) * 0.5;
      const hz = Math.abs(p.size[2] || 0) * 0.5;
      minX = Math.min(minX, p.pos[0] - hx); maxX = Math.max(maxX, p.pos[0] + hx);
      minY = Math.min(minY, p.pos[1] - hy); maxY = Math.max(maxY, p.pos[1] + hy);
      minZ = Math.min(minZ, p.pos[2] - hz); maxZ = Math.max(maxZ, p.pos[2] + hz);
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
