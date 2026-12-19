"""Zero-dependency binary GLB preflight gate & modeling error diagnostics (Stage 4)."""
from __future__ import annotations
import json, math, struct
from pathlib import Path
from typing import Any


def _parse_glb_json(p: Path) -> tuple[dict[str, Any] | None, str]:
    sz = p.stat().st_size
    with p.open("rb") as fh:
        header = fh.read(12)
        if len(header) < 12:
            return None, "GLB 头部不完整"
        magic, ver, declared_len = struct.unpack("<4sII", header)
        if magic != b"glTF" or ver != 2:
            return None, "非有效 glTF 2.0 二进制 GLB 文件"
        if declared_len < 20 or declared_len > sz:
            return None, f"GLB 声明长度越界或文件被截断 (declared={declared_len}, actual={sz})"
        ch = fh.read(8)
        if len(ch) < 8:
            return None, "GLB 缺少块头"
        clen, ctype = struct.unpack("<I4s", ch)
        if ctype != b"JSON":
            return None, "GLB 缺少 JSON 元数据块"
        if clen == 0 or clen > 32 * 1024 * 1024 or (20 + clen) > sz:
            return None, f"GLB JSON 块长度非法或超出文件大小 (clen={clen}, size={sz})"
        raw_json = fh.read(clen)
        if len(raw_json) < clen:
            return None, "GLB JSON 块数据被截断"
        parsed = json.loads(raw_json.decode("utf-8"))
        if not isinstance(parsed, dict):
            return None, "GLB JSON 根节点必须为对象"
        if 20 + clen + 8 <= sz:
            bh = fh.read(8)
            if len(bh) == 8:
                blen, _btype = struct.unpack("<I4s", bh)
                if (20 + clen + 8 + blen) > sz:
                    return None, f"GLB BIN 块被截断 (blen={blen}, size={sz})"
        return parsed, ""


def _mat4_mul(a: list[float], b: list[float]) -> list[float]:
    return [sum(a[k * 4 + r] * b[c * 4 + k] for k in range(4)) for c in range(4) for r in range(4)]

def _node_mat4(nd: dict[str, Any]) -> list[float]:
    m = nd.get("matrix")
    if isinstance(m, list) and len(m) == 16: return [float(v) for v in m]
    tx, ty, tz = [float(v) for v in (nd.get("translation") or [0.0, 0.0, 0.0])[:3]]
    qx, qy, qz, qw = [float(v) for v in (nd.get("rotation") or [0.0, 0.0, 0.0, 1.0])[:4]]
    sx, sy, sz = [float(v) for v in (nd.get("scale") or [1.0, 1.0, 1.0])[:3]]
    xx, yy, zz, xy, xz, yz = qx*qx, qy*qy, qz*qz, qx*qy, qx*qz, qy*qz
    wx, wy, wz = qw*qx, qw*qy, qw*qz
    return [(1-2*(yy+zz))*sx, 2*(xy+wz)*sx, 2*(xz-wy)*sx, 0.0,
            2*(xy-wz)*sy, (1-2*(xx+zz))*sy, 2*(yz+wx)*sy, 0.0,
            2*(xz+wy)*sz, 2*(yz-wx)*sz, (1-2*(xx+yy))*sz, 0.0, tx, ty, tz, 1.0]

def _bounds_from(bmin: list[float], bmax: list[float]) -> tuple[dict[str, Any] | None, float]:
    if not all(math.isfinite(v) for v in bmin + bmax): return None, 0.0
    c = [round((bmin[k] + bmax[k]) * 0.5, 4) for k in range(3)]
    return {"min": [round(v, 4) for v in bmin], "max": [round(v, 4) for v in bmax],
            "size": [round(bmax[k] - bmin[k], 4) for k in range(3)], "center": c}, round(math.sqrt(sum(v*v for v in c)), 4)

def _scene_world_stats(gltf: dict[str, Any], mtris: list[int], mbnds: list[Any], has_morph: bool) -> tuple[int, int, dict[str, Any] | None, float, bool]:
    nodes = gltf.get("nodes") or []
    ident = [1.0,0,0,0, 0,1.0,0,0, 0,0,1.0,0, 0,0,0,1.0]
    wb0, wb1, icnt, itris, wunk = [math.inf]*3, [-math.inf]*3, 0, 0, has_morph
    sc, si = gltf.get("scenes") or [], gltf.get("scene", 0)
    if isinstance(sc, list) and isinstance(si, int) and 0 <= si < len(sc):
        roots = [int(i) for i in (sc[si].get("nodes") or []) if isinstance(i, int)]
    else:
        ch = {c for n in nodes if isinstance(n, dict) for c in (n.get("children") or []) if isinstance(c, int)}
        roots = [i for i in range(len(nodes)) if i not in ch]
    def _walk(ni: int, pm: list[float], stk: set[int]) -> None:
        nonlocal icnt, itris, wunk
        if ni < 0 or ni >= len(nodes) or ni in stk or not isinstance(nodes[ni], dict): return
        stk.add(ni); nd = nodes[ni]
        if nd.get("skin") is not None: wunk = True
        wm = _mat4_mul(pm, _node_mat4(nd))
        mi = nd.get("mesh")
        if isinstance(mi, int) and 0 <= mi < len(mtris):
            icnt += 1; itris += mtris[mi]
            if mbnds[mi] is not None:
                b0, b1 = mbnds[mi]
                for x in (b0[0], b1[0]):
                    for y in (b0[1], b1[1]):
                        for z in (b0[2], b1[2]):
                            pt = (wm[0]*x+wm[4]*y+wm[8]*z+wm[12], wm[1]*x+wm[5]*y+wm[9]*z+wm[13], wm[2]*x+wm[6]*y+wm[10]*z+wm[14])
                            for k in range(3): wb0[k], wb1[k] = min(wb0[k], pt[k]), max(wb1[k], pt[k])
        for ci in (nd.get("children") or []):
            if isinstance(ci, int): _walk(ci, wm, stk)
        stk.discard(ni)
    for ri in roots: _walk(ri, ident, set())
    wbnd, worg = (None, 0.0) if wunk else _bounds_from(wb0, wb1)
    return icnt, itris, wbnd, worg, wunk

def _extract_glb_metrics(gltf: dict[str, Any], sz: int) -> dict[str, Any]:
    accs, meshes, mats, nodes = gltf.get("accessors") or [], gltf.get("meshes") or [], gltf.get("materials") or [], gltf.get("nodes") or []
    mtris, mbnds, has_morph = [], [], False
    lb0, lb1 = [math.inf]*3, [-math.inf]*3
    for m in meshes:
        mt, b0, b1 = 0, [math.inf]*3, [-math.inf]*3
        for pr in (m.get("primitives") or []):
            if pr.get("targets"): has_morph = True
            ia, pa, md = pr.get("indices"), (pr.get("attributes") or {}).get("POSITION"), int(pr.get("mode", 4))
            a = accs[ia] if isinstance(ia, int) and 0 <= ia < len(accs) else (accs[pa] if isinstance(pa, int) and 0 <= pa < len(accs) else {})
            cnt = int(a.get("count") or 0)
            mt += (cnt // 3) if md == 4 else (max(0, cnt - 2) if md in (5, 6) else 0)
            if isinstance(pa, int) and 0 <= pa < len(accs):
                mn, mx = accs[pa].get("min"), accs[pa].get("max")
                if isinstance(mn, list) and len(mn) == 3 and isinstance(mx, list) and len(mx) == 3:
                    for k in range(3):
                        v0, v1 = float(mn[k]), float(mx[k])
                        b0[k], b1[k] = min(b0[k], v0), max(b1[k], v1)
                        lb0[k], lb1[k] = min(lb0[k], v0), max(lb1[k], v1)
        mtris.append(mt)
        mbnds.append((b0, b1) if all(math.isfinite(v) for v in b0 + b1) else None)
    atris = sum(mtris)
    lbnd, lorg = _bounds_from(lb0, lb1)
    icnt, itris, wbnd, worg, wunk = _scene_world_stats(gltf, mtris, mbnds, has_morph)
    uw = icnt > 0 and wbnd is not None and not wunk
    return {
        "fileSizeBytes": sz, "fileSizeMb": round(sz / (1024 * 1024), 3),
        "meshCount": len(meshes), "meshInstanceCount": icnt,
        "assetTriangleCount": atris, "instanceTriangleCount": itris,
        "triangleCount": itris if icnt > 0 else atris, "materialCount": len(mats),
        "nodeCount": len(nodes), "textureCount": len(gltf.get("textures") or []),
        "originDistance": worg if uw else (0.0 if wunk else lorg),
        "bounds": wbnd if uw else (None if wunk else lbnd),
        "localBounds": lbnd, "worldBounds": wbnd, "worldBoundsUnknown": wunk,
    }


def inspect_glb_preflight(
    file_path: Path, *, max_triangles: int = 20000, max_file_mb: float = 20.0, max_origin_distance: float = 5.0,
) -> dict[str, Any]:
    p = Path(file_path)
    errors: list[str] = []
    warnings: list[str] = []
    if not p.is_file():
        return {"passed": False, "errors": [f"文件不存在: {p}"], "warnings": [], "metrics": {}}
    sz = p.stat().st_size
    if sz < 20:
        return {"passed": False, "errors": ["GLB 文件为空或头部不完整 (< 20 bytes)"], "warnings": [], "metrics": {"fileSizeBytes": sz}}
    try:
        gltf, perr = _parse_glb_json(p)
        if perr or gltf is None:
            return {"passed": False, "errors": [perr or "GLB 解析失败"], "warnings": [], "metrics": {"fileSizeBytes": sz}}
    except Exception as exc:
        return {"passed": False, "errors": [f"GLB 解析失败: {exc}"], "warnings": [], "metrics": {"fileSizeBytes": sz}}

    metrics = _extract_glb_metrics(gltf, sz)
    if metrics["fileSizeMb"] > max_file_mb:
        errors.append(f"文件体积 {metrics['fileSizeMb']} MB 超过上限 {max_file_mb} MB")
    if metrics["meshCount"] == 0 or metrics["triangleCount"] <= 0:
        errors.append("GLB 不包含有效三角面网格（meshCount=0 或 triangleCount=0）")
    if metrics["triangleCount"] > max_triangles:
        errors.append(f"三角面数 {metrics['triangleCount']} 超过 Roblox 预算上限 {max_triangles}，请先减面再上传")
    if metrics["materialCount"] > 4:
        warnings.append(f"材质数量偏多 ({metrics['materialCount']} > 4)，建议合并材质槽")
    if metrics["originDistance"] > max_origin_distance:
        warnings.append(f"模型中心距原点偏移 {metrics['originDistance']}（建议 <= {max_origin_distance}）")
    return {"passed": not errors, "errors": errors, "warnings": warnings, "metrics": metrics}


def classify_modeling_error(
    returncode: int, stdout: str = "", stderr: str = "", *, engine: str = "blender", expected_outputs: list[Path] | None = None,
) -> dict[str, Any]:
    """Classify Blender/Sculta failures into actionable errorKind + fixHint."""
    missing = [str(x) for x in (expected_outputs or []) if not Path(x).is_file() or Path(x).stat().st_size == 0]
    if returncode == 0 and not missing:
        return {"ok": True, "errorKind": "none", "fixHint": "", "missingOutputs": []}
    if returncode == 0 and missing:
        return {"ok": False, "errorKind": "empty_output", "missingOutputs": missing,
                "fixHint": f"{engine} 执行退出码为 0，但预期输出文件缺失或为空，请检查导出路径与 export 调用。"}
    # Prioritize stderr / traceback tail over stdout version banners
    err_lines = [ln.strip() for ln in (stderr or "").splitlines() if ln.strip()]
    out_lines = [ln.strip() for ln in (stdout or "").splitlines() if ln.strip()]
    tail = "\n".join(err_lines[-12:]) if err_lines else "\n".join(out_lines[-12:])
    tail_low = tail.lower()
    last_line = (err_lines[-1] if err_lines else (out_lines[-1] if out_lines else "")).lower()
    if returncode == 124 or "timeoutexpired" in tail_low or "timed out" in tail_low or ("timeout" in last_line and "error" in last_line):
        return {"ok": False, "errorKind": "timeout", "missingOutputs": missing,
                "fixHint": f"{engine} 执行超时，建议降低细分级别、减少布尔运算复杂度或拆分子部件。"}
    if returncode == 127 or any(k in tail_low for k in ("is not recognized as an internal", "command not found", "winerror 2", "executable not found")):
        return {"ok": False, "errorKind": "missing_binary", "missingOutputs": missing,
                "fixHint": f"未找到 {engine} 可执行程序，请检查安装路径或环境变量。"}
    if "filenotfounderror" in tail_low or "no such file or directory" in tail_low or "cannot open" in tail_low:
        return {"ok": False, "errorKind": "missing_input_file", "missingOutputs": missing,
                "fixHint": "建模脚本引用的输入文件不存在，请检查贴图或参考文件路径。"}
    if "syntaxerror" in tail_low or "indentationerror" in tail_low or "parse error" in tail_low:
        return {"ok": False, "errorKind": "syntax_error", "missingOutputs": missing,
                "fixHint": "建模脚本存在语法或缩进错误，请先修正报错行后再执行。"}
    if any(k in tail_low for k in ("attributeerror", "use_auto_smooth", "keyerror: 'specular'", "has no attribute", "unexpected keyword argument")):
        return {"ok": False, "errorKind": "api_compat_error", "missingOutputs": missing,
                "fixHint": "命中 Blender 5.x API 兼容差异（如 use_auto_smooth 已移除、Principled BSDF 端口更名），请改用新版 API。"}
    if any(k in tail_low for k in ("valueerror", "typeerror", "keyerror", "indexerror", "zerodivisionerror", "runtimeerror", "traceback")):
        return {"ok": False, "errorKind": "script_error", "missingOutputs": missing,
                "fixHint": f"{engine} 建模脚本执行报错（退出码 {returncode}），请查看 stderr 末尾异常定位。"}
    return {"ok": False, "errorKind": "runtime_error", "missingOutputs": missing,
            "fixHint": f"{engine} 运行期报错（退出码 {returncode}），请查看 stderr 末尾堆栈定位。"}
