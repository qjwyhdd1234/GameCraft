"""3D model spatial grounding for GLB meshes (Three.js interactive viewer) & Blender 2D renders."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import struct
from typing import Any
import uuid

from ..config import SNAPSHOTS_DIR
from .spatial_studio import render_pick_visuals
from .visual_parser import segment_object_at_point


def _point_in_polygon(u: float, v: float, poly: list[list[float]]) -> bool:
    inside = False
    n = len(poly)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = float(poly[i][0]), float(poly[i][1])
        xj, yj = float(poly[j][0]), float(poly[j][1])
        if ((yi > v) != (yj > v)) and (u < (xj - xi) * (v - yi) / ((yj - yi) or 1e-9) + xi):
            inside = not inside
        j = i
    return inside


def _polygon_area(poly: list[list[float]]) -> float:
    n = len(poly)
    if n < 3:
        return 0.0
    acc = 0.0
    for i in range(n):
        x1, y1 = float(poly[i][0]), float(poly[i][1])
        x2, y2 = float(poly[(i + 1) % n][0]), float(poly[(i + 1) % n][1])
        acc += x1 * y2 - x2 * y1
    return abs(acc) * 0.5


def inspect_glb_hierarchy(glb_path: Path) -> dict[str, Any]:
    """Parse glTF 2.0 binary (.glb) JSON chunk without loading binary buffers into RAM."""
    if not glb_path.is_file():
        raise FileNotFoundError(f"GLB file not found: {glb_path}")
    with glb_path.open("rb") as fh:
        header = fh.read(20)
        if len(header) < 20 or header[:4] != b"glTF":
            raise ValueError(f"Not a valid binary glTF (.glb) file: {glb_path.name}")
        _magic, version, _total_len = struct.unpack_from("<4sII", header, 0)
        chunk_len, chunk_type = struct.unpack_from("<I4s", header, 12)
        if chunk_type != b"JSON" or chunk_len <= 0 or chunk_len > 32 * 1024 * 1024:
            raise ValueError("Missing or invalid JSON chunk in GLB header.")
        json_bytes = fh.read(chunk_len)
    doc = json.loads(json_bytes.decode("utf-8", errors="replace"))

    materials = [m.get("name") or f"Material_{i}" for i, m in enumerate(doc.get("materials") or [])]
    meshes = doc.get("meshes") or []
    nodes = doc.get("nodes") or []
    accessors = doc.get("accessors") or []

    parts: list[dict[str, Any]] = []
    for idx, node in enumerate(nodes):
        mesh_idx = node.get("mesh")
        if mesh_idx is None or not (0 <= mesh_idx < len(meshes)):
            continue
        mesh = meshes[mesh_idx]
        prim_mats: list[str] = []
        tri_est = 0
        min_v: list[float] | None = None
        max_v: list[float] | None = None
        for prim in mesh.get("primitives") or []:
            mat_idx = prim.get("material")
            if isinstance(mat_idx, int) and 0 <= mat_idx < len(materials):
                if materials[mat_idx] not in prim_mats:
                    prim_mats.append(materials[mat_idx])
            ind_idx = prim.get("indices")
            if isinstance(ind_idx, int) and 0 <= ind_idx < len(accessors):
                tri_est += int(accessors[ind_idx].get("count", 0)) // 3
            pos_idx = (prim.get("attributes") or {}).get("POSITION")
            if isinstance(pos_idx, int) and 0 <= pos_idx < len(accessors):
                acc = accessors[pos_idx]
                lo, hi = acc.get("min"), acc.get("max")
                if isinstance(lo, list) and len(lo) == 3 and isinstance(hi, list) and len(hi) == 3:
                    if min_v is None:
                        min_v = [float(x) for x in lo]
                        max_v = [float(x) for x in hi]
                    else:
                        min_v = [min(min_v[i], float(lo[i])) for i in range(3)]
                        max_v = [max(max_v[i], float(hi[i])) for i in range(3)]
        size = [round(max_v[i] - min_v[i], 4) for i in range(3)] if (min_v and max_v) else None
        center = [round((max_v[i] + min_v[i]) * 0.5, 4) for i in range(3)] if (min_v and max_v) else None
        parts.append(
            {
                "index": idx,
                "name": node.get("name") or mesh.get("name") or f"Mesh_{idx}",
                "meshName": mesh.get("name") or f"Mesh_{mesh_idx}",
                "materials": prim_mats,
                "triangles": tri_est,
                "localCenter": center,
                "localSize": size,
                "translation": node.get("translation"),
            }
        )

    return {
        "file": str(glb_path),
        "name": glb_path.name,
        "gltfVersion": version,
        "bytes": glb_path.stat().st_size,
        "materialCount": len(materials),
        "materials": materials,
        "partCount": len(parts),
        "parts": parts,
    }


def save_threejs_model_pick(
    project_id: str,
    *,
    model_rel_path: str,
    screenshot_data_url: str,
    u: float,
    v: float,
    hit_mesh_name: str,
    local_point: list[float],
    local_normal: list[float] | None,
    hit_bbox: dict[str, Any] | None,
    all_parts: list[dict[str, Any]],
    camera_state: dict[str, Any] | None = None,
    box: list[float] | None = None,
) -> dict[str, Any]:
    """Persist a live Three.js viewport screenshot & 3D sub-mesh click anchor."""
    raw_b64 = screenshot_data_url.split(",", 1)[1] if "," in screenshot_data_url else screenshot_data_url
    png_bytes = base64.b64decode(raw_b64)
    snap_id = f"snap3d_{uuid.uuid4().hex[:10]}"
    snap_dir = SNAPSHOTS_DIR / project_id
    snap_dir.mkdir(parents=True, exist_ok=True)
    img_path = snap_dir / f"{snap_id}.png"
    img_path.write_bytes(png_bytes)

    annotated_path, crop_path = render_pick_visuals(
        img_path, u, v, box, snap_dir / "picks", label=hit_mesh_name
    )

    anchor = {
        "kind": "model_3d",
        "modelPath": model_rel_path,
        "uv": [round(float(u), 4), round(float(v), 4)],
        "box": [round(float(x), 4) for x in box] if box else None,
        "hitMesh": {
            "name": hit_mesh_name,
            "localPosition": [round(float(x), 4) for x in local_point],
            "localNormal": [round(float(x), 4) for x in local_normal] if local_normal else None,
            "bounds": hit_bbox,
        },
        "containedParts": all_parts,
        "camera": camera_state,
    }
    return {
        "snapshot_id": snap_id,
        "image_path": str(img_path),
        "annotated_path": str(annotated_path),
        "crop_path": str(crop_path),
        "anchor": anchor,
    }


def ground_2d_render_pick(
    snapshot: dict[str, Any],
    *,
    u: float,
    v: float,
    box: list[float] | None = None,
) -> dict[str, Any]:
    """Resolve click on a 2D render / concept art / isolated model view with pixel-hugging contours."""
    img_path = Path(snapshot["image_path"])
    out_dir = SNAPSHOTS_DIR / snapshot["project_id"] / "picks"
    meta = snapshot.get("meta") or {}
    objects = meta.get("objects") or []
    regions = snapshot.get("regions") or []
    isolation = meta.get("isolation") if isinstance(meta.get("isolation"), dict) else None

    # 1. Match exact pre-computed contour regions first (prefer smallest polygon containing click)
    matched_reg: dict[str, Any] | None = None
    best_reg_area = 9e9
    for reg in regions:
        polys = reg.get("polygons")
        if isinstance(polys, list) and polys:
            for p in polys:
                if _point_in_polygon(u, v, p):
                    a = _polygon_area(p)
                    if a < best_reg_area:
                        best_reg_area = a
                        matched_reg = reg
        elif isinstance(reg.get("box"), list) and len(reg["box"]) == 4:
            rb = reg["box"]
            if rb[0] <= u <= rb[2] and rb[1] <= v <= rb[3]:
                a = max(1e-6, (rb[2] - rb[0]) * (rb[3] - rb[1]))
                if a < best_reg_area:
                    best_reg_area = a
                    matched_reg = reg

    # 2. Match projected objects (especially real Roblox sub-parts inside isolated model renders)
    matched: list[dict[str, Any]] = []
    for obj in objects:
        ob = obj.get("box")
        if not isinstance(ob, list) or len(ob) != 4:
            continue
        if box and len(box) == 4:
            bx1, by1, bx2, by2 = min(box[0], box[2]), min(box[1], box[3]), max(box[0], box[2]), max(box[1], box[3])
            if not (ob[2] < bx1 or ob[0] > bx2 or ob[3] < by1 or ob[1] > by2):
                matched.append(obj)
        else:
            if ob[0] <= u <= ob[2] and ob[1] <= v <= ob[3]:
                matched.append(obj)

    matched.sort(key=lambda o: (o["box"][2] - o["box"][0]) * (o["box"][3] - o["box"][1]))
    primary_obj = matched[0] if matched else None

    # 3. Always run fresh MobileSAM point/box contour segmentation so clicking any unselected part
    # immediately hugs that exact clicked part, and drag-box hugs the object inside the box.
    silhouette: dict[str, Any] | None = None
    try:
        silhouette = segment_object_at_point(img_path, u, v, box=box)
        if silhouette and matched_reg and matched_reg.get("label"):
            silhouette.setdefault("label", matched_reg["label"])
    except Exception:
        silhouette = None

    if (not silhouette or not silhouette.get("polygons")) and matched_reg and isinstance(matched_reg.get("polygons"), list) and matched_reg["polygons"]:
        silhouette = {
            "polygons": matched_reg["polygons"],
            "box": matched_reg.get("box"),
            "centroid": matched_reg.get("centroid") or [round(float(u), 4), round(float(v), 4)],
            "label": matched_reg.get("label") or "",
            "engine": matched_reg.get("source") or "mobilesam_onnx",
        }

    # 4. Build unified primary anchor (mapping isolated sub-parts straight back to real Roblox Studio paths!)
    primary: dict[str, Any] | None = None
    if primary_obj:
        real_full = str(primary_obj.get("realFullName") or primary_obj.get("fullName") or primary_obj.get("name") or "")
        primary = {
            "hitInstance": {
                "name": primary_obj.get("name") or "",
                "fullName": real_full,
                "className": primary_obj.get("className") or "BasePart",
            },
            "ownerModel": {
                "name": (isolation or {}).get("targetName") or primary_obj.get("name") or "",
                "fullName": (isolation or {}).get("targetFullName") or real_full,
                "className": (isolation or {}).get("className") or "Model",
                "worldSize": (isolation or {}).get("sizeStuds") or primary_obj.get("worldSize"),
            },
            "worldPosition": primary_obj.get("worldPos"),
            "material": primary_obj.get("material"),
        }
    elif matched_reg:
        real_full = str(matched_reg.get("fullName") or (isolation or {}).get("targetFullName") or matched_reg.get("label") or "")
        primary = {
            "hitInstance": {
                "name": matched_reg.get("label") or "",
                "fullName": real_full,
                "className": matched_reg.get("category") or "Region",
            },
            "ownerModel": {
                "name": (isolation or {}).get("targetName") or matched_reg.get("label") or "",
                "fullName": real_full,
                "className": (isolation or {}).get("className") or matched_reg.get("category") or "Region",
            },
        }
    elif isolation:
        primary = {
            "hitInstance": {
                "name": isolation.get("targetName") or "",
                "fullName": isolation.get("targetFullName") or "",
                "className": isolation.get("className") or "Model",
            },
            "ownerModel": {
                "name": isolation.get("targetName") or "",
                "fullName": isolation.get("targetFullName") or "",
                "className": isolation.get("className") or "Model",
                "worldSize": isolation.get("sizeStuds"),
            },
        }

    lbl = ((primary or {}).get("hitInstance") or {}).get("name") or (matched_reg or {}).get("label") or ""
    annotated_path, crop_path = render_pick_visuals(
        img_path,
        u,
        v,
        box or (silhouette.get("box") if silhouette else None),
        out_dir,
        label=lbl,
        polygons=silhouette.get("polygons") if silhouette else None,
    )

    contained = []
    if isolation and isinstance(isolation.get("partSummaries"), list):
        contained = isolation["partSummaries"][:50]
    else:
        for o in objects[:40]:
            contained.append(
                {
                    "name": o.get("name") or "",
                    "fullName": o.get("realFullName") or o.get("fullName") or o.get("name") or "",
                    "className": o.get("className") or "BasePart",
                    "material": o.get("material") or "",
                    "size": o.get("worldSize") or o.get("size"),
                }
            )

    anchor = {
        "kind": "roblox_studio" if isolation else (snapshot.get("source") or "render_2d"),
        "snapshotId": snapshot["id"],
        "uv": [round(float(u), 4), round(float(v), 4)],
        "box": [round(float(x), 4) for x in box] if box else (silhouette.get("box") if silhouette else None),
        "silhouette": silhouette,
        "isolatedFrom": (isolation or {}).get("targetFullName") if isolation else None,
        "primary": primary,
        "uniqueTargets": matched[:12],
        "containedParts": contained,
        "nearbyObjects": [o for o in objects if o is not primary_obj][:12],
    }
    return {
        "annotated_path": str(annotated_path),
        "crop_path": str(crop_path),
        "anchor": anchor,
    }
