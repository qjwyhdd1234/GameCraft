"""Multi-platform game QA adapter layer & platform-agnostic 3D asset preflight.

Keeps API routes, orchestrator gates, agent tools, CLI commands, and UI panels
engine-neutral while each target game platform (Roblox first; Unity / Godot /
Unreal / Web pluggable later) supplies its own script checker, budgets, and
runtime security probe.
"""

from __future__ import annotations

import asyncio
import base64
from collections import defaultdict
import io
import json
import math
from pathlib import Path
import struct
from typing import Any

from PIL import Image, ImageDraw

from ..op_registry import raise_if_cancelled

# ---------------------------------------------------------------------------
# Per-Platform 3D Asset Budget Profiles
# ---------------------------------------------------------------------------

PLATFORM_MODEL_BUDGETS: dict[str, dict[str, Any]] = {
    "roblox": {
        "displayName": "Roblox",
        "maxTriangles": 20000,
        "warnTriangles": 10000,
        "maxMaterialsPerMesh": 1,
        "maxBoneWeights": 4,
        "maxTextureSide": 1024,
        "maxOriginDistance": 2.5,
        "requireWatertight": True,
    },
    "unity": {
        "displayName": "Unity",
        "maxTriangles": 65000,
        "warnTriangles": 30000,
        "maxMaterialsPerMesh": 4,
        "maxBoneWeights": 4,
        "maxTextureSide": 2048,
        "maxOriginDistance": 5.0,
        "requireWatertight": False,
    },
    "godot": {
        "displayName": "Godot",
        "maxTriangles": 65000,
        "warnTriangles": 30000,
        "maxMaterialsPerMesh": 4,
        "maxBoneWeights": 4,
        "maxTextureSide": 2048,
        "maxOriginDistance": 5.0,
        "requireWatertight": False,
    },
    "unreal": {
        "displayName": "Unreal Engine",
        "maxTriangles": 250000,
        "warnTriangles": 100000,
        "maxMaterialsPerMesh": 8,
        "maxBoneWeights": 8,
        "maxTextureSide": 4096,
        "maxOriginDistance": 10.0,
        "requireWatertight": False,
    },
    "web": {
        "displayName": "Web / Three.js",
        "maxTriangles": 30000,
        "warnTriangles": 15000,
        "maxMaterialsPerMesh": 4,
        "maxBoneWeights": 4,
        "maxTextureSide": 1024,
        "maxOriginDistance": 5.0,
        "requireWatertight": False,
    },
}

_GLTF_COMPONENT_FMT: dict[int, tuple[str, int]] = {
    5120: ("b", 1),  # BYTE
    5121: ("B", 1),  # UNSIGNED_BYTE
    5122: ("h", 2),  # SHORT
    5123: ("H", 2),  # UNSIGNED_SHORT
    5125: ("I", 4),  # UNSIGNED_INT
    5126: ("f", 4),  # FLOAT
}

_GLTF_TYPE_COMPONENTS: dict[str, int] = {
    "SCALAR": 1,
    "VEC2": 2,
    "VEC3": 3,
    "VEC4": 4,
    "MAT2": 4,
    "MAT3": 9,
    "MAT4": 16,
}

_SKIP_SCAN_DIRS = frozenset(
    {
        ".git",
        ".tmp",
        "node_modules",
        "dist",
        "build",
        "__pycache__",
        ".venv",
        "venv",
        "Packages",
    }
)


def normalize_platform_id(kind: str | None) -> str:
    raw = str(kind or "roblox").strip().lower()
    if "roblox" in raw:
        return "roblox"
    if "unity" in raw:
        return "unity"
    if "godot" in raw:
        return "godot"
    if "unreal" in raw or raw == "ue":
        return "unreal"
    if raw in ("web", "three", "threejs", "html5"):
        return "web"
    return raw or "roblox"


def get_platform_budget(platform: str | None) -> dict[str, Any]:
    pid = normalize_platform_id(platform)
    return dict(PLATFORM_MODEL_BUDGETS.get(pid, PLATFORM_MODEL_BUDGETS["roblox"]))


# ---------------------------------------------------------------------------
# Pure-Python GLB / glTF 2.0 Preflight Validator
# ---------------------------------------------------------------------------


def _load_gltf_and_buffers(model_path: Path) -> tuple[dict[str, Any], list[bytes]]:
    suffix = model_path.suffix.lower()
    raw = model_path.read_bytes()
    if suffix == ".glb":
        if len(raw) < 20:
            raise ValueError("GLB 文件过小，缺少有效文件头")
        magic, version, total_len = struct.unpack_from("<4sII", raw, 0)
        if magic != b"glTF":
            raise ValueError(f"非法 GLB 魔数: {magic!r}")
        if version != 2:
            raise ValueError(f"不支持的 glTF 版本: {version}")
        if total_len > len(raw):
            raise ValueError(f"GLB 文件被截断 (header={total_len}B, actual={len(raw)}B)")
        offset = 12
        gltf_json: dict[str, Any] | None = None
        bin_chunk = b""
        while offset + 8 <= total_len:
            chunk_len, chunk_type = struct.unpack_from("<II", raw, offset)
            offset += 8
            if offset + chunk_len > len(raw):
                raise ValueError("GLB chunk 长度越界")
            chunk_data = raw[offset : offset + chunk_len]
            offset += chunk_len
            if chunk_type == 0x4E4F534A:  # JSON
                gltf_json = json.loads(chunk_data.decode("utf-8"))
            elif chunk_type == 0x004E4942:  # BIN
                bin_chunk = chunk_data
        if not isinstance(gltf_json, dict):
            raise ValueError("GLB 缺少 JSON chunk")
        buffers = _resolve_buffers(gltf_json, model_path.parent, bin_chunk)
        return gltf_json, buffers

    if suffix == ".gltf":
        gltf_json = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(gltf_json, dict):
            raise ValueError("glTF JSON 根节点必须是对象")
        buffers = _resolve_buffers(gltf_json, model_path.parent, None)
        return gltf_json, buffers

    raise ValueError(f"不支持的 3D 模型格式: {suffix}（当前支持 .glb / .gltf）")


def _resolve_buffers(gltf: dict[str, Any], base_dir: Path, bin_chunk: bytes | None) -> list[bytes]:
    out: list[bytes] = []
    base_res = base_dir.resolve()
    for idx, buf in enumerate(gltf.get("buffers") or []):
        uri = buf.get("uri")
        if not uri:
            out.append(bin_chunk if (idx == 0 and bin_chunk is not None) else b"")
            continue
        if isinstance(uri, str) and uri.startswith("data:"):
            _, _, payload = uri.partition(",")
            out.append(base64.b64decode(payload))
            continue
        if isinstance(uri, str):
            cand = (base_dir / uri).resolve()
            if cand != base_res and base_res not in cand.parents:
                out.append(b"")
            elif cand.is_file():
                out.append(cand.read_bytes())
            else:
                out.append(b"")
        else:
            out.append(b"")
    if not out and bin_chunk is not None:
        out.append(bin_chunk)
    return out


def _read_accessor(
    gltf: dict[str, Any],
    buffers: list[bytes],
    accessor_index: int,
    *,
    max_items: int | None = None,
) -> list[tuple[Any, ...]]:
    accessors = gltf.get("accessors") or []
    views = gltf.get("bufferViews") or []
    if accessor_index < 0 or accessor_index >= len(accessors):
        return []
    acc = accessors[accessor_index]
    bv_idx = acc.get("bufferView")
    if bv_idx is None or bv_idx < 0 or bv_idx >= len(views):
        return []
    bv = views[bv_idx]
    buf_idx = int(bv.get("buffer", 0))
    if buf_idx < 0 or buf_idx >= len(buffers):
        return []
    data = buffers[buf_idx]
    comp_type = int(acc.get("componentType", 0))
    acc_type = str(acc.get("type") or "")
    if comp_type not in _GLTF_COMPONENT_FMT or acc_type not in _GLTF_TYPE_COMPONENTS:
        return []
    fmt_char, comp_bytes = _GLTF_COMPONENT_FMT[comp_type]
    n_comp = _GLTF_TYPE_COMPONENTS[acc_type]
    count = int(acc.get("count", 0))
    if max_items is not None:
        count = min(count, max_items)
    elem_size = comp_bytes * n_comp
    stride = int(bv.get("byteStride") or elem_size)
    if stride < elem_size:
        stride = elem_size
    base_offset = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    if base_offset < 0 or count <= 0:
        return []
    pack_fmt = "<" + (fmt_char * n_comp)
    unpack_from = struct.unpack_from
    rows: list[tuple[Any, ...]] = []
    limit_offset = len(data) - elem_size
    for i in range(count):
        off = base_offset + i * stride
        if off > limit_offset:
            break
        rows.append(unpack_from(pack_fmt, data, off))
    return rows


def _extract_triangles_from_indices(mode: int, idx_list: list[int]) -> list[tuple[int, int, int]]:
    tris: list[tuple[int, int, int]] = []
    n = len(idx_list)
    if mode == 4:  # TRIANGLES
        for i in range(0, n - 2, 3):
            tris.append((idx_list[i], idx_list[i + 1], idx_list[i + 2]))
    elif mode == 5:  # TRIANGLE_STRIP
        for i in range(n - 2):
            a, b, c = idx_list[i], idx_list[i + 1], idx_list[i + 2]
            tris.append((a, b, c) if (i % 2 == 0) else (b, a, c))
    elif mode == 6:  # TRIANGLE_FAN
        for i in range(1, n - 1):
            tris.append((idx_list[0], idx_list[i], idx_list[i + 1]))
    return tris


def _inspect_textures(
    gltf: dict[str, Any],
    buffers: list[bytes],
    base_dir: Path,
) -> list[dict[str, Any]]:
    images = gltf.get("images") or []
    views = gltf.get("bufferViews") or []
    base_res = base_dir.resolve()
    results: list[dict[str, Any]] = []
    for idx, img in enumerate(images):
        name = str(img.get("name") or img.get("uri") or f"image_{idx}")
        raw_bytes: bytes | None = None
        bv_idx = img.get("bufferView")
        uri = img.get("uri")
        if bv_idx is not None and 0 <= int(bv_idx) < len(views):
            bv = views[int(bv_idx)]
            b_idx = int(bv.get("buffer", 0))
            if 0 <= b_idx < len(buffers):
                off = int(bv.get("byteOffset", 0))
                ln = int(bv.get("byteLength", 0))
                raw_bytes = buffers[b_idx][off : off + ln]
        elif isinstance(uri, str) and uri.startswith("data:"):
            _, _, payload = uri.partition(",")
            try:
                raw_bytes = base64.b64decode(payload)
            except Exception:
                raw_bytes = None
        elif isinstance(uri, str) and uri.strip():
            cand = (base_dir / uri).resolve()
            if (cand == base_res or base_res in cand.parents) and cand.is_file():
                try:
                    raw_bytes = cand.read_bytes()
                except OSError:
                    raw_bytes = None

        entry: dict[str, Any] = {
            "index": idx,
            "name": name[:80],
            "mimeType": str(img.get("mimeType") or ""),
            "width": 0,
            "height": 0,
            "bytes": len(raw_bytes) if raw_bytes else 0,
        }
        if raw_bytes:
            try:
                with Image.open(io.BytesIO(raw_bytes)) as pil_img:
                    entry["width"], entry["height"] = pil_img.size
                    entry["format"] = str(pil_img.format or "")
            except Exception:
                entry["decodeError"] = True
        results.append(entry)
    return results


def check_model_preflight(
    model_path: Path,
    *,
    platform: str = "roblox",
    max_triangles: int | None = None,
    max_texture_side: int | None = None,
    display_path: str = "",
) -> dict[str, Any]:
    """Validate a single .glb / .gltf file against target platform budgets."""
    pid = normalize_platform_id(platform)
    budget = get_platform_budget(pid)
    tri_limit = int(max_triangles or budget["maxTriangles"])
    tri_warn = int(min(tri_limit, budget["warnTriangles"]))
    tex_limit = int(max_texture_side or budget["maxTextureSide"])
    mat_limit = int(budget["maxMaterialsPerMesh"])
    weight_limit = int(budget["maxBoneWeights"])
    origin_limit = float(budget["maxOriginDistance"])
    req_watertight = bool(budget["requireWatertight"])

    rel_label = display_path or model_path.name
    if not model_path.is_file():
        return {
            "ok": False,
            "passed": False,
            "platform": pid,
            "path": rel_label,
            "metrics": {},
            "issues": [{"severity": "error", "code": "file_not_found", "message": f"模型文件不存在: {rel_label}"}],
            "summary": f"模型文件不存在: {rel_label}",
            "fixPrompt": "",
        }

    try:
        gltf, buffers = _load_gltf_and_buffers(model_path)
    except Exception as exc:
        return {
            "ok": True,
            "passed": False,
            "platform": pid,
            "path": rel_label,
            "metrics": {"fileSizeKB": round(model_path.stat().st_size / 1024.0, 1)},
            "issues": [
                {
                    "severity": "error",
                    "code": "invalid_gltf",
                    "message": f"GLB/glTF 解析失败：{exc}",
                    "hint": "请重新从 Blender / Sculta 导出标准 glTF 2.0 (.glb)。",
                }
            ],
            "summary": f"{rel_label} 解析失败：{exc}",
            "fixPrompt": f"模型 `{rel_label}` 的 GLB/glTF 文件损坏或格式非法（{exc}），请检查导出脚本并重新导出合法 glTF 2.0 `.glb`。",
        }

    meshes = gltf.get("meshes") or []
    skins = gltf.get("skins") or []
    animations = gltf.get("animations") or []
    materials = gltf.get("materials") or []
    textures = _inspect_textures(gltf, buffers, model_path.parent)

    total_triangles = 0
    total_vertices = 0
    primitive_count = 0
    max_mats_in_single_mesh = 0
    uv_missing_prims = 0
    max_bone_weights = 0
    open_boundary_edges = 0
    non_manifold_edges = 0
    degenerate_tris = 0
    watertight_checked = True

    bbox_min = [math.inf, math.inf, math.inf]
    bbox_max = [-math.inf, -math.inf, -math.inf]

    for mesh in meshes:
        prims = mesh.get("primitives") or []
        mesh_mat_set: set[int] = set()
        mesh_edge_counts: dict[tuple[tuple[int, int, int], tuple[int, int, int]], int] = defaultdict(int)
        mesh_tri_budget_for_edges = 0

        for prim in prims:
            primitive_count += 1
            mode = int(prim.get("mode", 4))
            attrs = prim.get("attributes") or {}
            mat_idx = prim.get("material")
            if mat_idx is not None:
                mesh_mat_set.add(int(mat_idx))
            if "TEXCOORD_0" not in attrs:
                uv_missing_prims += 1

            pos_idx = attrs.get("POSITION")
            if pos_idx is None:
                continue
            accessors = gltf.get("accessors") or []
            pos_acc = accessors[pos_idx] if 0 <= int(pos_idx) < len(accessors) else {}
            v_count = int(pos_acc.get("count", 0))
            total_vertices += v_count

            # Bounding box from accessor min/max first (fast), refined from actual coords
            acc_min = pos_acc.get("min")
            acc_max = pos_acc.get("max")
            if isinstance(acc_min, list) and len(acc_min) >= 3 and isinstance(acc_max, list) and len(acc_max) >= 3:
                for axis in range(3):
                    bbox_min[axis] = min(bbox_min[axis], float(acc_min[axis]))
                    bbox_max[axis] = max(bbox_max[axis], float(acc_max[axis]))

            # Compute triangle count
            idx_acc_idx = prim.get("indices")
            if idx_acc_idx is not None and 0 <= int(idx_acc_idx) < len(accessors):
                i_count = int(accessors[int(idx_acc_idx)].get("count", 0))
            else:
                i_count = v_count

            if mode == 4:
                prim_tris = i_count // 3
            elif mode in (5, 6):
                prim_tris = max(0, i_count - 2)
            else:
                prim_tris = 0
            total_triangles += prim_tris
            mesh_tri_budget_for_edges += prim_tris

            # Check bone weights per vertex
            if "WEIGHTS_0" in attrs:
                w0 = _read_accessor(gltf, buffers, int(attrs["WEIGHTS_0"]), max_items=10000)
                w1 = (
                    _read_accessor(gltf, buffers, int(attrs["WEIGHTS_1"]), max_items=10000)
                    if "WEIGHTS_1" in attrs
                    else []
                )
                for vi, row0 in enumerate(w0):
                    nz = sum(1 for val in row0 if abs(float(val)) > 1e-4)
                    if vi < len(w1):
                        nz += sum(1 for val in w1[vi] if abs(float(val)) > 1e-4)
                    if nz > max_bone_weights:
                        max_bone_weights = nz

            # Watertight topology check (position-welded so UV seams never false-positive)
            if prim_tris > 0 and total_triangles <= 120000:
                positions = _read_accessor(gltf, buffers, int(pos_idx))
                if positions and not math.isfinite(bbox_min[0]):
                    for p in positions:
                        for axis in range(3):
                            bbox_min[axis] = min(bbox_min[axis], float(p[axis]))
                            bbox_max[axis] = max(bbox_max[axis], float(p[axis]))
                if idx_acc_idx is not None:
                    raw_indices = [int(r[0]) for r in _read_accessor(gltf, buffers, int(idx_acc_idx))]
                else:
                    raw_indices = list(range(len(positions)))
                tris = _extract_triangles_from_indices(mode, raw_indices)
                quant = [
                    (int(round(float(p[0]) * 10000)), int(round(float(p[1]) * 10000)), int(round(float(p[2]) * 10000)))
                    for p in positions
                ]
                q_len = len(quant)
                for a, b, c in tris:
                    if a >= q_len or b >= q_len or c >= q_len or a < 0 or b < 0 or c < 0:
                        continue
                    qa, qb, qc = quant[a], quant[b], quant[c]
                    if qa == qb or qb == qc or qa == qc:
                        degenerate_tris += 1
                        continue
                    for u, v in ((qa, qb), (qb, qc), (qc, qa)):
                        edge = (u, v) if u <= v else (v, u)
                        mesh_edge_counts[edge] += 1
            elif prim_tris > 0:
                watertight_checked = False

        max_mats_in_single_mesh = max(max_mats_in_single_mesh, len(mesh_mat_set))
        if mesh_tri_budget_for_edges > 0 and mesh_edge_counts:
            for cnt in mesh_edge_counts.values():
                if cnt == 1:
                    open_boundary_edges += 1
                elif cnt > 2:
                    non_manifold_edges += 1

    # Bounding box & origin metrics
    has_bounds = all(math.isfinite(x) for x in bbox_min + bbox_max)
    dims = [round(bbox_max[i] - bbox_min[i], 4) for i in range(3)] if has_bounds else [0.0, 0.0, 0.0]
    if has_bounds:
        cx = (bbox_min[0] + bbox_max[0]) * 0.5
        cy = (bbox_min[1] + bbox_max[1]) * 0.5
        cz = (bbox_min[2] + bbox_max[2]) * 0.5
        dist_center = math.sqrt(cx * cx + cy * cy + cz * cz)
        dist_base = math.sqrt(cx * cx + bbox_min[1] * bbox_min[1] + cz * cz)
        origin_dist = round(min(dist_center, dist_base), 3)
    else:
        origin_dist = 0.0

    max_tex_dim = max((max(int(t.get("width", 0)), int(t.get("height", 0))) for t in textures), default=0)
    watertight = bool(watertight_checked and open_boundary_edges == 0 and total_triangles > 0)

    issues: list[dict[str, Any]] = []

    if total_triangles == 0:
        issues.append(
            {
                "severity": "error",
                "code": "empty_geometry",
                "message": "模型不含任何有效三角面（0 triangles）。",
                "hint": "检查导出时是否选中了网格对象或模型为空。",
            }
        )
    elif total_triangles > tri_limit:
        issues.append(
            {
                "severity": "error",
                "code": "triangle_budget_exceeded",
                "message": f"三角面数超标：{total_triangles:,} > {tri_limit:,}（{budget['displayName']} 上限）。",
                "hint": f"在 Blender Decimate 或 Sculta 中将面数压到 {tri_limit:,} 以下后重新导出。",
            }
        )
    elif total_triangles > tri_warn:
        issues.append(
            {
                "severity": "warning",
                "code": "triangle_budget_high",
                "message": f"三角面数偏高：{total_triangles:,}（建议 <= {tri_warn:,}）。",
                "hint": "非英雄核心道具建议进一步减面以节省 DrawCall 与内存。",
            }
        )

    if watertight_checked and open_boundary_edges > 0:
        issues.append(
            {
                "severity": "error" if req_watertight else "warning",
                "code": "open_mesh_not_watertight",
                "message": f"模型存在 {open_boundary_edges} 条开放边界边（非封闭/漏光/单面片）。",
                "hint": "Roblox MeshPart 背面剔除会导致漏光破洞，请在 Blender/Sculta 中封口或加厚（Solidify）形成封闭体。",
            }
        )

    if watertight_checked and non_manifold_edges > 0:
        issues.append(
            {
                "severity": "warning",
                "code": "non_manifold_edges",
                "message": f"检测到 {non_manifold_edges} 条非流形边（>2 个面共用同一条边）。",
                "hint": "建议清理内部多余面片并执行 Merge by Distance / Recalculate Normals。",
            }
        )

    if max_mats_in_single_mesh > mat_limit:
        issues.append(
            {
                "severity": "error" if pid == "roblox" else "warning",
                "code": "too_many_materials_per_mesh",
                "message": f"单个 Mesh 绑定了 {max_mats_in_single_mesh} 个材质槽（{budget['displayName']} 单网格上限 {mat_limit}）。",
                "hint": "Roblox 单个 MeshPart 仅支持 1 套 SurfaceAppearance，请烘焙合并为单张 PBR 贴图或拆分导出。",
            }
        )

    if max_bone_weights > weight_limit:
        issues.append(
            {
                "severity": "error",
                "code": "bone_weights_exceeded",
                "message": f"顶点最大骨骼权重数为 {max_bone_weights}（上限 {weight_limit}）。",
                "hint": "在 Blender Weight Paint 中执行 Limit Total (4) 并 Normalize All。",
            }
        )

    oversized_tex = [
        t for t in textures if max(int(t.get("width", 0)), int(t.get("height", 0))) > tex_limit
    ]
    if oversized_tex:
        names = ", ".join(f"{t['name']}({t['width']}x{t['height']})" for t in oversized_tex[:3])
        issues.append(
            {
                "severity": "error" if pid == "roblox" else "warning",
                "code": "texture_resolution_exceeded",
                "message": f"贴图尺寸超出 {tex_limit}px 上限：{names}。",
                "hint": f"Roblox 导入会强行缩放且浪费显存，请统一缩放到 <= {tex_limit}x{tex_limit}。",
            }
        )

    if any(t.get("decodeError") for t in textures):
        issues.append(
            {
                "severity": "error",
                "code": "texture_decode_failed",
                "message": "模型内嵌贴图无法解码（可能损坏或格式不受支持）。",
                "hint": "请以标准 PNG/JPEG 重新打包贴图。",
            }
        )

    if uv_missing_prims > 0 and (materials or textures):
        issues.append(
            {
                "severity": "warning",
                "code": "missing_uv_map",
                "message": f"{uv_missing_prims} 个图元缺少 TEXCOORD_0（UV 坐标）。",
                "hint": "请展开 UV 后重新烘焙 PBR 贴图，否则导入后纹理会失效。",
            }
        )

    if has_bounds and origin_dist > origin_limit:
        issues.append(
            {
                "severity": "warning",
                "code": "pivot_far_from_origin",
                "message": f"模型枢轴偏离原点 {origin_dist:.2f} 单位（阈值 {origin_limit}）。",
                "hint": "建议将物体底面中心对齐世界原点 (0, 0, 0) 并 Apply All Transforms，防止 Studio 放置时悬空/错位。",
            }
        )

    # AI-Mesh / glTF material traps: doubleSided masking holes & unmapped metallicFactor=1.0 chrome blowout
    double_sided_mats = [
        str(m.get("name") or f"mat_{i}")
        for i, m in enumerate(materials)
        if isinstance(m, dict) and m.get("doubleSided") is True
    ]
    if double_sided_mats:
        issues.append(
            {
                "severity": "warning",
                "code": "double_sided_material",
                "message": f"材质启用了 doubleSided（{', '.join(double_sided_mats[:3])}），可能掩盖破洞或反转法线。",
                "hint": "请关闭 doubleSided 并在 Blender 用显式封口/Solidify 加厚修复开边，避免导入引擎后漏光透空。",
            }
        )

    full_metal_unmapped = []
    for i, m in enumerate(materials):
        if not isinstance(m, dict):
            continue
        pbr = m.get("pbrMetallicRoughness") if isinstance(m.get("pbrMetallicRoughness"), dict) else {}
        mf = pbr.get("metallicFactor")
        if mf is not None and float(mf) >= 0.99 and not pbr.get("metallicRoughnessTexture"):
            full_metal_unmapped.append(str(m.get("name") or f"mat_{i}"))
    if full_metal_unmapped:
        issues.append(
            {
                "severity": "warning",
                "code": "full_metallic_without_map",
                "message": f"材质 `{', '.join(full_metal_unmapped[:3])}` 的 metallicFactor=1.0 且缺少金属度贴图（常见 AI 坯体通病）。",
                "hint": "非纯金属部位请将 Metallic 归 0，金属与非金属混用部位请烘焙独立 MetalnessMap，防止进引擎变漆黑/塑料反光。",
            }
        )

    errors_count = sum(1 for i in issues if i["severity"] == "error")
    warnings_count = sum(1 for i in issues if i["severity"] == "warning")
    passed = errors_count == 0

    metrics = {
        "fileSizeKB": round(model_path.stat().st_size / 1024.0, 1),
        "triangles": total_triangles,
        "triangleLimit": tri_limit,
        "vertices": total_vertices,
        "meshCount": len(meshes),
        "primitiveCount": primitive_count,
        "materialCount": len(materials),
        "maxMaterialsPerMesh": max_mats_in_single_mesh,
        "textureCount": len(textures),
        "maxTextureSide": max_tex_dim,
        "textureLimit": tex_limit,
        "watertight": watertight,
        "watertightChecked": watertight_checked,
        "openBoundaryEdges": open_boundary_edges,
        "nonManifoldEdges": non_manifold_edges,
        "degenerateTriangles": degenerate_tris,
        "hasSkin": len(skins) > 0,
        "maxBoneWeights": max_bone_weights,
        "animationCount": len(animations),
        "dimensions": dims,
        "originDistance": origin_dist,
    }

    status_tag = "通过" if passed else f"不通过（{errors_count} 项阻断问题）"
    summary = (
        f"[{budget['displayName']}] {rel_label} · {status_tag} · "
        f"{total_triangles:,}/{tri_limit:,} 面 · 材质槽 {max_mats_in_single_mesh} · "
        f"{'封闭体' if watertight else f'开放边 {open_boundary_edges}'}"
        + (f" · 最大贴图 {max_tex_dim}px" if max_tex_dim else "")
    )

    fix_prompt = ""
    if issues:
        issue_lines = "\n".join(
            f"- [{i['severity'].upper()}] {i['message']}" + (f"（建议：{i['hint']}）" if i.get("hint") else "")
            for i in issues
        )
        fix_prompt = (
            f"请按 {budget['displayName']} 3D 入库标准修复模型 `{rel_label}` 的以下预检问题，"
            f"修复后重新导出 `.glb` 并再次调用 `qa_check_model` 验证通过：\n{issue_lines}"
        )

    return {
        "ok": True,
        "passed": passed,
        "platform": pid,
        "path": rel_label,
        "metrics": metrics,
        "textures": textures[:16],
        "issues": issues,
        "errorCount": errors_count,
        "warningCount": warnings_count,
        "summary": summary,
        "fixPrompt": fix_prompt,
    }


def _run_blender_audit(project_root: Path, **kwargs: Any) -> dict[str, Any]:
    try:
        from ..blender_runner import run_blender_mesh_qa

        result = run_blender_mesh_qa(project_root, **kwargs)
        if result.get("ok") and not isinstance((result.get("report") or {}).get("pass"), bool):
            return {"ok": False, "error": "Blender 未返回有效的深检报告。"}
        return result
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _blender_audit_to_preflight(
    project_root: Path,
    target: Path,
    *,
    platform: str,
    display_path: str,
    max_triangles: int | None = None,
    accessory: bool = False,
    ground_z: float | None = None,
) -> dict[str, Any]:
    """Run headless Blender mesh_qa_audit.py and wrap findings into standard preflight schema."""

    pid = normalize_platform_id(platform)
    budget = get_platform_budget(pid)
    prof = "roblox" if pid == "roblox" else "game"
    is_blend = target.suffix.lower() == ".blend"
    bres = _run_blender_audit(
        project_root,
        model_path=None if is_blend else target,
        blend_file=target if is_blend else None,
        profile=prof,
        accessory=accessory,
        max_tris=max_triangles,
        ground_z=ground_z,
    )
    if not bres.get("ok"):
        return {
            "ok": True,
            "passed": False,
            "platform": pid,
            "path": display_path,
            "metrics": {"blenderAuditAvailable": bool(bres.get("available", False))},
            "issues": [
                {
                    "severity": "error",
                    "code": "blender_mesh_qa_failed",
                    "message": f"Blender 深度拓扑体检执行失败：{bres.get('error', 'unknown')}",
                    "hint": "请确认已安装 Blender 5.x 且模型文件可正常导入。",
                }
            ],
            "errorCount": 1,
            "warningCount": 0,
            "summary": f"[{budget['displayName']}] {display_path} · Blender 深度体检失败",
            "fixPrompt": f"模型 `{display_path}` 在 Blender 深度回读验收时失败（{bres.get('error', '')}），请排查导出格式与拓扑后重试。",
        }

    rep = bres.get("report") or {}
    issues: list[dict[str, Any]] = []
    for msg in rep.get("errors") or []:
        issues.append({"severity": "error", "code": "blender_qa_error", "message": str(msg)})
    for msg in rep.get("warnings") or []:
        issues.append({"severity": "warning", "code": "blender_qa_warning", "message": str(msg)})
    for msg in rep.get("skipped") or []:
        issues.append({"severity": "error", "code": "blender_qa_skipped", "message": f"未完成校验：{msg}"})

    err_n = sum(1 for i in issues if i["severity"] == "error")
    warn_n = sum(1 for i in issues if i["severity"] == "warning")
    passed = bool(rep.get("pass", False)) and err_n == 0
    total_tris = int(rep.get("total_tris") or 0)
    per_obj = rep.get("per_object") if isinstance(rep.get("per_object"), dict) else {}

    summary = (
        f"[{budget['displayName']} · Blender 深度回读] {display_path} · "
        + ("通过" if passed else f"不通过（{err_n} 项阻断）")
        + f" · {total_tris:,} 面 · {len(per_obj)} 对象"
        + (f" · {warn_n} 警" if warn_n else "")
    )
    fix_prompt = ""
    if issues:
        lines = "\n".join(f"- [{i['severity'].upper()}] {i['message']}" for i in issues[:15])
        fix_prompt = (
            f"请修复模型 `{display_path}` 的 Blender 深度拓扑/法线/悬空体检问题，重新导出后调用 "
            f"`qa_check_model(path=\"{display_path}\", deep_audit=True)` 复验直至 0 Error：\n{lines}"
        )
    return {
        "ok": True,
        "passed": passed,
        "platform": pid,
        "path": display_path,
        "metrics": {
            "triangles": total_tris,
            "meshCount": len(per_obj),
            "diagonal": rep.get("diagonal"),
            "blenderAudit": rep,
        },
        "issues": issues,
        "errorCount": err_n,
        "warningCount": warn_n,
        "summary": summary,
        "fixPrompt": fix_prompt,
    }


def _merge_blender_deep_audit(
    single: dict[str, Any],
    project_root: Path,
    target: Path,
    *,
    platform: str,
    max_triangles: int | None = None,
    accessory: bool = False,
    ground_z: float | None = None,
) -> dict[str, Any]:
    """Augment fast pure-Python GLB preflight with deterministic Blender BMesh/BVHTree checks."""

    pid = normalize_platform_id(platform)
    prof = "roblox" if pid == "roblox" else "game"
    bres = _run_blender_audit(
        project_root,
        model_path=target,
        profile=prof,
        accessory=accessory,
        max_tris=max_triangles,
        ground_z=ground_z,
    )
    single.setdefault("path", target.name)
    metrics = dict(single.get("metrics") or {})
    issues = list(single.get("issues") or [])
    if not bres.get("ok"):
        metrics["blenderAuditAvailable"] = bool(bres.get("available", False))
        metrics["blenderAuditNote"] = str(bres.get("error") or "Blender 深检未执行")[:200]
        issues.append({"severity": "error", "code": "blender_mesh_qa_failed",
                       "message": f"Blender 深检失败：{metrics['blenderAuditNote']}"})
        rep = {}
    else:
        rep = bres["report"]
        metrics.update(blenderAuditAvailable=True, blenderAudit=rep)
        if not rep["pass"] and not (rep.get("errors") or rep.get("skipped")):
            issues.append({"severity": "error", "code": "blender_qa_failed", "message": "Blender 深检未通过。"})
    single["metrics"] = metrics

    existing_codes = {str(i.get("code") or "") for i in issues}
    for msg in rep.get("errors") or []:
        mstr = str(msg)
        # Avoid double-counting open boundary / tri cap if pure-Python layer already raised it
        if "open boundary" in mstr.lower() and "open_mesh_not_watertight" in existing_codes:
            continue
        if "exceeds budget" in mstr.lower() and "triangle_budget_exceeded" in existing_codes:
            continue
        issues.append({"severity": "error", "code": "blender_qa_error", "message": f"[Blender深度体检] {mstr}"})
    for msg in rep.get("warnings") or []:
        mstr = str(msg)
        if "non-manifold" in mstr.lower() and "non_manifold_edges" in existing_codes:
            continue
        issues.append({"severity": "warning", "code": "blender_qa_warning", "message": f"[Blender深度体检] {mstr}"})
    for msg in rep.get("skipped") or []:
        issues.append({"severity": "error", "code": "blender_qa_skipped", "message": f"[Blender深度体检] 未完成校验：{msg}"})

    err_n = sum(1 for i in issues if i["severity"] == "error")
    warn_n = sum(1 for i in issues if i["severity"] == "warning")
    single["issues"] = issues
    single["errorCount"] = err_n
    single["warningCount"] = warn_n
    single["passed"] = bool(single.get("passed") and err_n == 0 and rep.get("pass"))
    if not single["passed"] and "通过" in str(single.get("summary") or "") and "不通过" not in str(single.get("summary") or ""):
        single["summary"] = str(single["summary"]).replace("通过", f"不通过（深度体检 {err_n} 项阻断）", 1)
    elif single["passed"]:
        single["summary"] = f"{single.get('summary', '')} · Blender深度回读通过"
    if issues:
        issue_lines = "\n".join(
            f"- [{i['severity'].upper()}] {i['message']}" + (f"（建议：{i['hint']}）" if i.get("hint") else "")
            for i in issues
        )
        single["fixPrompt"] = (
            f"请按 {get_platform_budget(pid)['displayName']} 3D 入库标准修复模型 `{single['path']}` 的以下问题，"
            f"修复后重新导出并再次调用 `qa_check_model(path=\"{single['path']}\", deep_audit=True)` 验证通过：\n{issue_lines}"
        )
    return single


def check_project_models(
    project_root: Path,
    *,
    platform: str = "roblox",
    rel_path: str = "",
    max_triangles: int | None = None,
    max_texture_side: int | None = None,
    deep_audit: bool = False,
    accessory: bool = False,
    ground_z: float | None = None,
    limit: int = 40,
) -> dict[str, Any]:
    """Check one model (if rel_path is set) or batch-scan project GLB/glTF assets."""
    pid = normalize_platform_id(platform)
    root_res = project_root.resolve()

    if rel_path.strip():
        clean = rel_path.strip().replace("\\", "/").lstrip("/")
        target = (project_root / clean).resolve()
        if target != root_res and root_res not in target.parents:
            raise PermissionError(f"Path outside project root: {rel_path}")
        if not target.is_file():
            single = check_model_preflight(target, platform=pid, display_path=clean)
        elif target.suffix.lower() in (".fbx", ".obj", ".stl", ".blend"):
            single = _blender_audit_to_preflight(
                project_root,
                target,
                platform=pid,
                display_path=clean,
                max_triangles=max_triangles,
                accessory=accessory,
                ground_z=ground_z,
            )
        else:
            effective_max_tris = max_triangles or (4000 if (accessory and pid == "roblox") else None)
            single = check_model_preflight(
                target,
                platform=pid,
                max_triangles=effective_max_tris,
                max_texture_side=max_texture_side,
                display_path=clean,
            )
            if deep_audit or accessory or ground_z is not None:
                single = _merge_blender_deep_audit(
                    single,
                    project_root,
                    target,
                    platform=pid,
                    max_triangles=effective_max_tris,
                    accessory=accessory,
                    ground_z=ground_z,
                )
        single["mode"] = "single"
        single["models"] = [dict(single)]
        single["totalModels"] = 1
        single["passedCount"] = 1 if single["passed"] else 0
        single["failedCount"] = 0 if single["passed"] else 1
        return single

    # Batch scan assets/ first, then fallback to project root
    found: list[Path] = []
    search_roots = [project_root / "assets"] if (project_root / "assets").is_dir() else [project_root]
    for sroot in search_roots:
        for p in sorted(sroot.rglob("*")):
            if len(found) >= limit:
                break
            if not p.is_file() or p.suffix.lower() not in (".glb", ".gltf"):
                continue
            if any(part in _SKIP_SCAN_DIRS for part in p.relative_to(project_root).parts):
                continue
            found.append(p)

    if not found and search_roots != [project_root]:
        for p in sorted(project_root.rglob("*")):
            if len(found) >= limit:
                break
            if not p.is_file() or p.suffix.lower() not in (".glb", ".gltf"):
                continue
            if any(part in _SKIP_SCAN_DIRS for part in p.relative_to(project_root).parts):
                continue
            found.append(p)

    if not found:
        return {
            "ok": True,
            "passed": True,
            "mode": "batch",
            "platform": pid,
            "totalModels": 0,
            "passedCount": 0,
            "failedCount": 0,
            "errorCount": 0,
            "warningCount": 0,
            "models": [],
            "issues": [],
            "summary": "当前项目暂未发现 `.glb` / `.gltf` 模型文件（无需修复）。",
            "fixPrompt": "",
        }

    models: list[dict[str, Any]] = []
    flat_issues: list[dict[str, Any]] = []
    for p in found:
        raise_if_cancelled()
        rel = p.relative_to(project_root).as_posix()
        rep = check_model_preflight(
            p,
            platform=pid,
            max_triangles=max_triangles,
            max_texture_side=max_texture_side,
            display_path=rel,
        )
        if deep_audit or accessory or ground_z is not None:
            rep = _merge_blender_deep_audit(
                rep, project_root, p, platform=pid, max_triangles=max_triangles,
                accessory=accessory, ground_z=ground_z,
            )
        models.append(rep)
        for iss in rep.get("issues") or []:
            flat_issues.append({**iss, "path": rel})

    passed_count = sum(1 for m in models if m["passed"])
    failed_count = len(models) - passed_count
    err_count = sum(int(m.get("errorCount", 0)) for m in models)
    warn_count = sum(int(m.get("warningCount", 0)) for m in models)
    passed = failed_count == 0

    summary = (
        f"3D 模型入库全检（{get_platform_budget(pid)['displayName']}）："
        f"扫描 {len(models)} 个模型，通过 {passed_count} 个，阻断 {failed_count} 个"
        + (f"（{err_count} 错 / {warn_count} 警）" if (err_count or warn_count) else "，全部符合入库标准。")
    )

    fix_prompt = ""
    if failed_count > 0 or warn_count > 0:
        bad_lines = []
        for m in models:
            if not m.get("issues"):
                continue
            brief = "; ".join(f"[{i['severity'].upper()}] {i['message']}" for i in m["issues"][:3])
            bad_lines.append(f"- `{m['path']}`: {brief}")
        fix_prompt = (
            f"请修复以下 3D 模型的入库预检问题（{get_platform_budget(pid)['displayName']} 标准），"
            f"修复重新导出后调用 `qa_check_model` 复验：\n" + "\n".join(bad_lines[:12])
        )

    return {
        "ok": True,
        "passed": passed,
        "mode": "batch",
        "platform": pid,
        "totalModels": len(models),
        "passedCount": passed_count,
        "failedCount": failed_count,
        "errorCount": err_count,
        "warningCount": warn_count,
        "models": models,
        "issues": flat_issues[:60],
        "summary": summary,
        "fixPrompt": fix_prompt,
    }


# ---------------------------------------------------------------------------
# Multi-Platform Adapter Facade
# ---------------------------------------------------------------------------


def render_multi_device_ui_sheet(
    devices_report: list[dict[str, Any]],
    out_path: Path,
    *,
    title: str = "MULTI-DEVICE RESPONSIVE UI QA",
) -> Path:
    """Render a crisp 2x2 studio wireframe proof sheet across Desktop / Phone Landscape / Phone Portrait / Tablet."""
    canvas_w, canvas_h = 1280, 780
    img = Image.new("RGB", (canvas_w, canvas_h), (13, 16, 24))
    draw = ImageDraw.Draw(img)

    # Top title bar
    draw.rectangle([0, 0, canvas_w, 46], fill=(20, 25, 38))
    draw.line([0, 46, canvas_w, 46], fill=(45, 58, 82), width=1)
    draw.text((18, 15), title, fill=(226, 232, 240))

    slots = [
        (18, 60, 620, 395),
        (650, 60, 1262, 395),
        (18, 412, 620, 762),
        (650, 412, 1262, 762),
    ]

    for idx, dev in enumerate(devices_report[:4]):
        x1, y1, x2, y2 = slots[idx]
        draw.rounded_rectangle([x1, y1, x2, y2], radius=10, fill=(19, 24, 36), outline=(44, 56, 78), width=1)
        vw = max(1, int(dev.get("width") or 1280))
        vh = max(1, int(dev.get("height") or 720))
        name = str(dev.get("name") or f"Device {idx + 1}")
        issue_cnt = int(dev.get("issueCount") or 0)
        badge_col = (52, 211, 153) if issue_cnt == 0 else (244, 63, 94)
        status_txt = "PASS" if issue_cnt == 0 else f"{issue_cnt} ISSUES"
        draw.text((x1 + 12, y1 + 10), f"{name} ({vw}x{vh})", fill=(226, 232, 240))
        draw.text((x2 - 96, y1 + 10), status_txt, fill=badge_col)

        # Fit device viewport inside slot body
        pad_x, pad_top, pad_bot = 18, 36, 16
        avail_w = (x2 - x1) - pad_x * 2
        avail_h = (y2 - y1) - pad_top - pad_bot
        scale = min(avail_w / vw, avail_h / vh)
        dw = max(40, int(round(vw * scale)))
        dh = max(40, int(round(vh * scale)))
        ox = x1 + pad_x + (avail_w - dw) // 2
        oy = y1 + pad_top + (avail_h - dh) // 2

        # Device bezel + screen background
        draw.rectangle([ox, oy, ox + dw, oy + dh], fill=(10, 13, 20), outline=(96, 118, 154), width=2)

        # Safe-area guide
        inset_t = int(round((dev.get("insetTop") or 0) * scale))
        inset_l = int(round((dev.get("insetSide") or 0) * scale))
        inset_b = int(round((dev.get("insetBottom") or 0) * scale))
        if inset_t or inset_l or inset_b:
            draw.rectangle(
                [ox + inset_l, oy + inset_t, ox + dw - inset_l, oy + dh - inset_b],
                outline=(56, 189, 248),
                width=1,
            )

        # Draw each simulated GuiObject rect
        for elem in (dev.get("rects") or [])[:120]:
            ex = ox + int(round(float(elem.get("x", 0)) * scale))
            ey = oy + int(round(float(elem.get("y", 0)) * scale))
            ew = max(2, int(round(float(elem.get("w", 0)) * scale)))
            eh = max(2, int(round(float(elem.get("h", 0)) * scale)))
            sev = str(elem.get("severity") or "ok")
            if sev == "high":
                col = (244, 63, 94)
            elif sev == "medium":
                col = (245, 158, 11)
            else:
                col = (56, 189, 248)
            draw.rectangle([ex, ey, ex + ew, ey + eh], outline=col, width=2 if sev != "ok" else 1)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


class BasePlatformAdapter:
    """Engine-neutral QA contract implemented by each game platform adapter."""

    platform_id: str = "generic"
    display_name: str = "Generic Engine"
    script_extensions: tuple[str, ...] = ()

    @property
    def model_budget(self) -> dict[str, Any]:
        return get_platform_budget(self.platform_id)

    async def check_scripts(
        self,
        project_root: Path,
        *,
        all_files: bool = False,
        changed_files: list[str] | None = None,
    ) -> dict[str, Any]:
        return {
            "ok": False,
            "passed": False,
            "executed": False,
            "error": "unsupported",
            "platform": self.platform_id,
            "mode": "unsupported",
            "toolsUsed": [],
            "missingTools": [],
            "checkedCount": 0,
            "errors": [],
            "warnings": [],
            "summary": f"当前平台（{self.display_name}）尚未启用专用脚本静态检查适配器。",
            "fixPrompt": "",
        }

    async def install_script_tools(self, tools: list[str] | None = None) -> dict[str, Any]:
        return {
            "ok": False,
            "platform": self.platform_id,
            "installed": [],
            "failed": [],
            "tools": {},
            "summary": f"当前平台（{self.display_name}）暂无可自动安装的离线脚本检查工具。",
        }

    async def check_model(
        self,
        project_root: Path,
        *,
        rel_path: str = "",
        max_triangles: int | None = None,
        max_texture_side: int | None = None,
        deep_audit: bool = False,
        accessory: bool = False,
        ground_z: float | None = None,
    ) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                check_project_models,
                project_root,
                platform=self.platform_id,
                rel_path=rel_path,
                max_triangles=max_triangles,
                max_texture_side=max_texture_side,
                deep_audit=deep_audit,
                accessory=accessory,
                ground_z=ground_z,
            )
        except PermissionError:
            raise
        except Exception as exc:
            if self.platform_id == "roblox":
                raise
            return {"ok": False, "passed": False, "platform": self.platform_id,
                    "error": str(exc), "summary": "模型检查未完成。"}

    async def check_security(
        self,
        bridge: Any,
        project_root: Path,
        *,
        max_remotes: int = 24,
        stop_after: bool = True,
        studio_id: str | None = None,
    ) -> dict[str, Any]:
        return {
            "ok": False,
            "passed": False,
            "executed": False,
            "error": "unsupported",
            "platform": self.platform_id,
            "mode": "unsupported",
            "remoteCount": 0,
            "findings": [],
            "staticFindings": [],
            "liveFindings": [],
            "consoleErrors": [],
            "summary": f"当前平台（{self.display_name}）暂未接入运行时网络防外挂压测适配器。",
            "fixPrompt": "",
        }

    async def check_ui(
        self,
        bridge: Any,
        project_root: Path,
        *,
        project_id: str = "",
        studio_id: str | None = None,
    ) -> dict[str, Any]:
        return {
            "ok": False,
            "passed": False,
            "executed": False,
            "error": "unsupported",
            "platform": self.platform_id,
            "mode": "unsupported",
            "devices": [],
            "findings": [],
            "staticFindings": [],
            "liveFindings": [],
            "summary": f"当前平台（{self.display_name}）暂未接入多屏 UI 适配体检适配器。",
            "fixPrompt": "",
        }


class GenericPlatformAdapter(BasePlatformAdapter):
    def __init__(self, platform_id: str) -> None:
        self.platform_id = normalize_platform_id(platform_id)
        self.display_name = PLATFORM_MODEL_BUDGETS.get(self.platform_id, {}).get("displayName", self.platform_id)

    async def check_scripts(self, project_root: Path, *, all_files: bool = False,
                            changed_files: list[str] | None = None) -> dict[str, Any]:
        if self.platform_id != "godot":
            return await super().check_scripts(project_root, all_files=all_files, changed_files=changed_files)
        try:
            from ..godot4 import lint_godot_project_static

            result = await asyncio.to_thread(lint_godot_project_static, project_root)
            passed = result.get("ok") is True and not result.get("errors")
            return {**result, "passed": passed, "platform": self.platform_id, "mode": "static",
                    "checkedCount": result.get("checkedScripts", 0) + result.get("checkedScenes", 0),
                    "toolsUsed": ["godot_static"], "missingTools": [], "fixPrompt": "",
                    "summary": "Godot 静态检查通过。" if passed else "Godot 静态检查未通过。"}
        except Exception as exc:
            return {"ok": False, "passed": False, "platform": self.platform_id, "mode": "static",
                    "error": str(exc), "errors": [{"message": str(exc)}], "warnings": [],
                    "checkedCount": 0, "summary": f"Godot 静态检查失败：{exc}", "fixPrompt": ""}


def get_platform_adapter(kind: str | None = "roblox") -> BasePlatformAdapter:
    """Resolve the matching platform adapter for a project's `kind`."""
    pid = normalize_platform_id(kind)
    if pid == "roblox":
        from .roblox import RobloxPlatformAdapter

        return RobloxPlatformAdapter()
    return GenericPlatformAdapter(pid)


__all__ = [
    "PLATFORM_MODEL_BUDGETS",
    "BasePlatformAdapter",
    "GenericPlatformAdapter",
    "check_model_preflight",
    "check_project_models",
    "get_platform_adapter",
    "get_platform_budget",
    "normalize_platform_id",
    "render_multi_device_ui_sheet",
]
