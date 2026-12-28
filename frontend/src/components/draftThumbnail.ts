import * as THREE from "three";
import { makeGeom, type StagePart } from "./RenderStage3D";

export type GeometrySnapshot = {
  projectId: string;
  draftId: string;
  versionId: string;
  scaleXYZ?: number[];
  tintHex?: string;
  parts: StagePart[];
};

// All visible cards share a single, short-lived renderer. No animation loop per card.
let renderer: THREE.WebGLRenderer | undefined;
let release: number | undefined;
const vector = (v: unknown): v is [number, number, number] =>
  Array.isArray(v) && v.length === 3 && v.every(Number.isFinite);
const shapes = new Set(["block", "box", "wedge", "cylinder", "cone", "ball", "sphere"]);

export function renderDraftThumbnail(draft: GeometrySnapshot): string | null {
  if (!Array.isArray(draft.parts) || !draft.parts.length || draft.parts.length > 256 ||
      !draft.parts.every(p => p && shapes.has(p.shape || "block") && vector(p.pos) &&
        vector(p.size) && (!p.rot || vector(p.rot)))) return null;
  if (!renderer) {
    renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    renderer.setSize(400, 196, false);
  }
  window.clearTimeout(release);
  release = window.setTimeout(() => {
    renderer?.dispose();
    renderer?.forceContextLoss();
    renderer = undefined;
  }, 5000);

  const scene = new THREE.Scene(), model = new THREE.Group();
  const camera = new THREE.OrthographicCamera(-1, 1, 1, -1, .01, 20);
  const geometries = new Map<string, THREE.BufferGeometry>();
  const materials = new Map<string, THREE.Material>();
  try {
    for (const part of draft.parts) {
      const key = part.shape || "block";
      if (!geometries.has(key)) geometries.set(key, makeGeom(part));
      const color = draft.tintHex || part.color || "#94a3b8";
      const opacity = 1 - Math.max(0, Math.min(1, part.transparency || 0));
      const materialKey = color + "/" + opacity;
      if (!materials.has(materialKey)) materials.set(materialKey, new THREE.MeshStandardMaterial({
        color, roughness: 0.8, opacity, transparent: opacity < 1,
      }));
      const mesh = new THREE.Mesh(geometries.get(key), materials.get(materialKey));
      mesh.position.set(...part.pos);
      if (part.rot) mesh.rotation.set(...part.rot);
      mesh.scale.set(...part.size);
      model.add(mesh);
    }
    if (vector(draft.scaleXYZ)) model.scale.set(...draft.scaleXYZ);
    const bounds = new THREE.Box3().setFromObject(model);
    const size = bounds.getSize(new THREE.Vector3()).length();
    if (!Number.isFinite(size) || size <= 0) return null;
    model.position.copy(bounds.getCenter(new THREE.Vector3())).negate().divideScalar(size);
    model.scale.divideScalar(size);
    camera.position.set(2, 1.4, 3);
    camera.lookAt(0, 0, 0);
    camera.updateMatrixWorld();
    const box = new THREE.Box3().setFromObject(model).applyMatrix4(camera.matrixWorldInverse);
    const aspect = 400 / 196;
    const half = Math.max(box.max.y, box.max.x / aspect) * 1.09;
    camera.left = -half * aspect;
    camera.right = half * aspect;
    camera.top = half;
    camera.bottom = -half;
    camera.updateProjectionMatrix();
    const keyLight = new THREE.DirectionalLight(0xfff3df, 2.1);
    keyLight.position.set(-1, 3, 2);
    scene.add(model, keyLight, new THREE.HemisphereLight(0xf1f7ff, 0xa4b3cf, 1.65));
    renderer.render(scene, camera);
    return renderer.domElement.toDataURL("image/png");
  } finally {
    for (const geometry of geometries.values()) geometry.dispose();
    for (const material of materials.values()) material.dispose();
    renderer.renderLists.dispose();
  }
}
