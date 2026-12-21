"""Cross-platform local MobileSAM ONNX segmentation engine.

Supports:
- Windows: DirectML (DmlExecutionProvider) / CUDA -> CPU fallback
- macOS (Apple Silicon M1/M2/M3/M4): CoreML (CoreMLExecutionProvider) -> CPU fallback
- Linux: CUDA -> CPU fallback

Features:
- Thread-safe lazy ONNX session initialization
- Per-image LRU embedding cache (68ms first encode -> 12-35ms interactive point/box refine)
- Full-image automatic object decomposition (multi-mask IoU + stability filter + NMS)
- Interactive multi-point positive/negative (+ / -) & box prompt refinement
- 3D Studio raycast prior mask refinement (physics-checked SAM edge snapping)
"""

from __future__ import annotations

from collections import OrderedDict
import concurrent.futures
from pathlib import Path
import sys
import threading
import time
from typing import Any
import urllib.request

import numpy as np
from PIL import Image

from ..config import APP_DATA_DIR, bundle_root

class _LazyOptionalModule:
    def __init__(self, mod_name: str):
        self._mod_name = mod_name
        self._mod: Any = None
        self._loaded = False

    def _ensure(self) -> Any:
        if not self._loaded:
            self._loaded = True
            try:
                import importlib
                self._mod = importlib.import_module(self._mod_name)
            except ImportError:
                self._mod = None
        return self._mod

    def __getattr__(self, item: str) -> Any:
        mod = self._ensure()
        if mod is None:
            raise ImportError(f"Module '{self._mod_name}' is not installed")
        return getattr(mod, item)

    def __bool__(self) -> bool:
        return self._ensure() is not None


cv2: Any = _LazyOptionalModule("cv2")
ort: Any = _LazyOptionalModule("onnxruntime")


SAM_MODELS_DIR = APP_DATA_DIR / "models" / "mobilesam"
ENCODER_FILENAME = "mobile_sam_image_encoder.onnx"
DECODER_FILENAME = "sam_mask_decoder_multi.onnx"
MODEL_MIRRORS = (
    "https://hf-mirror.com/Acly/MobileSAM/resolve/main",
    "https://huggingface.co/Acly/MobileSAM/resolve/main",
)

_SAM_LONG_SIDE = 1024
_WORK_MAX_SIDE = 512
_EMBED_CACHE_MAX = 6

_SESSION_LOCK = threading.RLock()
_DOWNLOAD_LOCK = threading.Lock()
_ENCODER_SESS: Any = None
_DECODER_SESS: Any = None
_ACTIVE_PROVIDER: str = ""
_INIT_ERROR: str = ""
_EMBED_CACHE: OrderedDict[tuple[str, int, int], dict[str, Any]] = OrderedDict()


def _preferred_providers() -> list[str]:
    if not ort:
        return []
    avail = set(ort.get_available_providers())
    if sys.platform == "darwin":
        order = ["CoreMLExecutionProvider", "CPUExecutionProvider"]
    elif sys.platform == "win32":
        order = ["DmlExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider"]
    else:
        order = ["CUDAExecutionProvider", "CPUExecutionProvider"]
    picked = [p for p in order if p in avail]
    return picked or ["CPUExecutionProvider"]


def _provider_label(provider: str) -> str:
    return {
        "DmlExecutionProvider": "DirectML GPU",
        "CUDAExecutionProvider": "CUDA GPU",
        "CoreMLExecutionProvider": "Apple CoreML",
        "CPUExecutionProvider": "CPU",
    }.get(provider, provider or "Unavailable")


def _resolve_sam_model_dir() -> Path:
    """Resolve MobileSAM ONNX weights dir (user AppData first, bundled fallback for offline .app/zip)."""
    candidates = [
        SAM_MODELS_DIR,
        bundle_root() / "models" / "mobilesam",
        Path(__file__).resolve().parents[3] / "models" / "mobilesam",
    ]
    for d in candidates:
        enc = d / ENCODER_FILENAME
        dec = d / DECODER_FILENAME
        try:
            if (
                enc.is_file()
                and enc.stat().st_size > 1_000_000
                and dec.is_file()
                and dec.stat().st_size > 1_000_000
            ):
                return d
        except OSError:
            continue
    return SAM_MODELS_DIR


def get_sam_status() -> dict[str, Any]:
    model_dir = _resolve_sam_model_dir()
    enc = model_dir / ENCODER_FILENAME
    dec = model_dir / DECODER_FILENAME
    import importlib.util
    ort_ok = importlib.util.find_spec("onnxruntime") is not None
    weights_ok = (
        enc.is_file()
        and enc.stat().st_size > 1_000_000
        and dec.is_file()
        and dec.stat().st_size > 1_000_000
    )
    provs = _preferred_providers() if ort_ok else []
    primary = _ACTIVE_PROVIDER or (provs[0] if provs else "")
    return {
        "onnxruntimeInstalled": ort_ok,
        "weightsReady": weights_ok,
        "ready": bool(ort_ok and weights_ok),
        "provider": primary,
        "providerLabel": _provider_label(primary),
        "availableProviders": provs,
        "modelDir": str(model_dir),
        "cachedImages": len(_EMBED_CACHE),
        "error": _INIT_ERROR,
    }


def is_sam_ready() -> bool:
    return bool(get_sam_status()["ready"])


def _download_single_weight(fname: str) -> Path:
    import httpx
    from .proxy import _build_ssl_verify, _load_saved_network_cfg, resolve_proxy_settings

    SAM_MODELS_DIR.mkdir(parents=True, exist_ok=True)
    dst = SAM_MODELS_DIR / fname
    if dst.is_file() and dst.stat().st_size > 1_000_000:
        return dst

    st = resolve_proxy_settings(_load_saved_network_cfg())
    proxy_url = None if st["mode"] == "direct" or not st["effectiveProxy"] else st["effectiveProxy"]
    verify = _build_ssl_verify()
    headers_base = {"User-Agent": "DreamcraftStudio/1.0"}

    last_err = ""
    for base in MODEL_MIRRORS:
        url = f"{base}/{fname}"
        try:
            with httpx.Client(timeout=25.0, follow_redirects=True, proxy=proxy_url, trust_env=False, verify=verify) as hc:
                head = hc.head(url, headers=headers_base)
                if head.status_code >= 400:
                    continue
                final_url = str(head.url)
                total = int(head.headers.get("Content-Length") or 0)
            if total < 1_000_000:
                continue

            n_chunks = 16
            chunk_sz = (total + n_chunks - 1) // n_chunks
            tasks = []
            for i in range(n_chunks):
                s = i * chunk_sz
                e = min(total - 1, s + chunk_sz - 1)
                if s <= e:
                    tasks.append((s, e, i))

            def _fetch(args: tuple[int, int, int]) -> tuple[int, bytes]:
                s, e, idx = args
                expected = e - s + 1
                for attempt in range(4):
                    try:
                        with httpx.Client(timeout=90.0, follow_redirects=True, proxy=proxy_url, trust_env=False, verify=verify) as cc:
                            r = cc.get(final_url, headers={**headers_base, "Range": f"bytes={s}-{e}"})
                            if r.status_code in (200, 206) and len(r.content) == expected:
                                return idx, r.content
                    except Exception:
                        time.sleep(0.5 * (attempt + 1))
                raise RuntimeError(f"Chunk {idx} download failed")

            parts: list[bytes | None] = [None] * len(tasks)
            with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
                for idx, data in pool.map(_fetch, tasks):
                    parts[idx] = data

            tmp = dst.with_suffix(".onnx.tmp")
            with open(tmp, "wb") as fh:
                for p in parts:
                    if p:
                        fh.write(p)
            if tmp.stat().st_size == total:
                tmp.replace(dst)
                return dst
            tmp.unlink(missing_ok=True)
        except Exception as exc:
            last_err = str(exc)
    raise RuntimeError(f"Failed to download {fname}: {last_err}")


def ensure_sam_weights() -> dict[str, Any]:
    if is_sam_ready():
        return get_sam_status()
    with _DOWNLOAD_LOCK:
        _download_single_weight(ENCODER_FILENAME)
        _download_single_weight(DECODER_FILENAME)
    return get_sam_status()


def _ensure_sessions() -> tuple[Any, Any, str] | None:
    global _ENCODER_SESS, _DECODER_SESS, _ACTIVE_PROVIDER, _INIT_ERROR
    if not ort:
        _INIT_ERROR = "onnxruntime not installed"
        return None
    model_dir = _resolve_sam_model_dir()
    enc_path = model_dir / ENCODER_FILENAME
    dec_path = model_dir / DECODER_FILENAME
    if not (enc_path.is_file() and dec_path.is_file()):
        _INIT_ERROR = "MobileSAM ONNX weights not found"
        return None

    with _SESSION_LOCK:
        if _ENCODER_SESS is not None and _DECODER_SESS is not None:
            return _ENCODER_SESS, _DECODER_SESS, _ACTIVE_PROVIDER

        providers = _preferred_providers()
        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        opts.log_severity_level = 3

        for cand in (providers, ["CPUExecutionProvider"]):
            try:
                enc = ort.InferenceSession(str(enc_path), sess_options=opts, providers=cand)
                dec = ort.InferenceSession(str(dec_path), sess_options=opts, providers=cand)
                _ENCODER_SESS = enc
                _DECODER_SESS = dec
                active = enc.get_providers()
                _ACTIVE_PROVIDER = active[0] if active else "CPUExecutionProvider"
                _INIT_ERROR = ""
                return _ENCODER_SESS, _DECODER_SESS, _ACTIVE_PROVIDER
            except Exception as exc:
                _INIT_ERROR = str(exc)
        return None


def _encode_image_cached(image_path: Path) -> dict[str, Any] | None:
    """Encode an image into MobileSAM [1, 256, 64, 64] embeddings with LRU caching."""
    sess_bundle = _ensure_sessions()
    if sess_bundle is None or not image_path.is_file():
        return None
    enc_sess, _, active_prov = sess_bundle

    st = image_path.stat()
    cache_key = (str(image_path.resolve()), int(st.st_mtime_ns), int(st.st_size))

    with _SESSION_LOCK:
        hit = _EMBED_CACHE.get(cache_key)
        if hit is not None:
            _EMBED_CACHE.move_to_end(cache_key)
            return hit

        with Image.open(image_path) as im:
            rgb_im = im.convert("RGB")
            orig_w, orig_h = rgb_im.size
            # Acly/MobileSAM encoder internally normalizes & pads to 1024x1024 WITHOUT resizing:
            # longest side MUST be resized to exactly 1024 so embeddings align 1:1 with mask decoder!
            enc_scale = _SAM_LONG_SIDE / float(max(1, max(orig_w, orig_h)))
            enc_w = max(32, int(round(orig_w * enc_scale)))
            enc_h = max(32, int(round(orig_h * enc_scale)))
            if orig_w != enc_w or orig_h != enc_h:
                enc_im = rgb_im.resize((enc_w, enc_h), Image.Resampling.BILINEAR)
            else:
                enc_im = rgb_im
            enc_rgb_f32 = np.asarray(enc_im, dtype=np.float32)

            work_scale = _WORK_MAX_SIDE / float(max(1, max(enc_w, enc_h)))
            work_w = max(64, int(round(enc_w * work_scale)))
            work_h = max(64, int(round(enc_h * work_scale)))
            work_u8 = np.asarray(enc_im.resize((work_w, work_h), Image.Resampling.BILINEAR), dtype=np.uint8)

        t0 = time.perf_counter()
        embeddings = enc_sess.run(None, {"input_image": enc_rgb_f32})[0]
        enc_ms = round((time.perf_counter() - t0) * 1000.0, 1)

        entry = {
            "embeddings": embeddings,
            "enc_w": enc_w,
            "enc_h": enc_h,
            "work_w": work_w,
            "work_h": work_h,
            "bgr": work_u8[:, :, ::-1].copy(),
            "provider": active_prov,
            "encodeMs": enc_ms,
        }
        _EMBED_CACHE[cache_key] = entry
        while len(_EMBED_CACHE) > _EMBED_CACHE_MAX:
            _EMBED_CACHE.popitem(last=False)
        return entry


def _run_decoder_raw(
    entry: dict[str, Any],
    *,
    points: list[tuple[float, float, int]] | None = None,
    box: list[float] | None = None,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Run MobileSAM multi-mask decoder and return (logits [4, H, W], iou_preds [4])."""
    sess_bundle = _ensure_sessions()
    if sess_bundle is None:
        return None
    _, dec_sess, _ = sess_bundle

    enc_w = int(entry["enc_w"])
    enc_h = int(entry["enc_h"])
    w = int(entry["work_w"])
    h = int(entry["work_h"])

    coords: list[list[float]] = []
    labels: list[float] = []

    if points:
        for u, v, lbl in points:
            cu = float(np.clip(u, 0.0, 1.0)) * float(max(1, enc_w - 1))
            cv_y = float(np.clip(v, 0.0, 1.0)) * float(max(1, enc_h - 1))
            coords.append([cu, cv_y])
            labels.append(1.0 if int(lbl) > 0 else 0.0)

    has_box = False
    if box and len(box) == 4:
        rx1, ry1, rx2, ry2 = [float(np.clip(x, 0.0, 1.0)) for x in box]
        u1, u2 = min(rx1, rx2), max(rx1, rx2)
        v1, v2 = min(ry1, ry2), max(ry1, ry2)
        if u2 > u1 and v2 > v1:
            coords.append([u1 * float(max(1, enc_w - 1)), v1 * float(max(1, enc_h - 1))])
            labels.append(2.0)
            coords.append([u2 * float(max(1, enc_w - 1)), v2 * float(max(1, enc_h - 1))])
            labels.append(3.0)
            has_box = True

    if not coords:
        return None

    # Official SAM ONNX protocol: append one dummy (0, 0) label=-1 point when no box prompt is included
    if not has_box:
        coords.append([0.0, 0.0])
        labels.append(-1.0)

    point_coords = np.array([coords], dtype=np.float32)
    point_labels = np.array([labels], dtype=np.float32)
    mask_input = np.zeros((1, 1, 256, 256), dtype=np.float32)
    has_mask_input = np.array([0.0], dtype=np.float32)
    orig_im_size = np.array([float(h), float(w)], dtype=np.float32)

    with _SESSION_LOCK:
        masks, iou_preds, _ = dec_sess.run(
            None,
            {
                "image_embeddings": entry["embeddings"],
                "point_coords": point_coords,
                "point_labels": point_labels,
                "mask_input": mask_input,
                "has_mask_input": has_mask_input,
                "orig_im_size": orig_im_size,
            },
        )
    return masks[0], iou_preds[0]


def _pick_best_mask_from_logits(
    logits_4: np.ndarray,
    ious_4: np.ndarray,
    *,
    is_disambiguated: bool,
    points: list[tuple[float, float, int]] | None = None,
    box: list[float] | None = None,
    prefer_area_cap: float = 0.55,
) -> tuple[np.ndarray, float, float]:
    """Select the cleanest object/part mask from SAM's 4 heads and compute stability score."""
    h, w = logits_4.shape[1], logits_4.shape[2]
    total = float(max(1, h * w))
    pos_px: list[tuple[int, int]] = []
    neg_px: list[tuple[int, int]] = []
    for u, v, lbl in points or []:
        px = int(np.clip(round(u * (w - 1)), 0, w - 1))
        py = int(np.clip(round(v * (h - 1)), 0, h - 1))
        if int(lbl) > 0:
            pos_px.append((px, py))
        else:
            neg_px.append((px, py))

    box_px: tuple[int, int, int, int] | None = None
    if box and len(box) == 4:
        bx1 = int(np.clip(round(min(box[0], box[2]) * (w - 1)), 0, w - 1))
        by1 = int(np.clip(round(min(box[1], box[3]) * (h - 1)), 0, h - 1))
        bx2 = int(np.clip(round(max(box[0], box[2]) * (w - 1)), 0, w - 1))
        by2 = int(np.clip(round(max(box[1], box[3]) * (h - 1)), 0, h - 1))
        if bx2 > bx1 + 2 and by2 > by1 + 2:
            box_px = (bx1, by1, bx2, by2)

    cand_indices = [0, 1, 2, 3] if is_disambiguated else [1, 2, 3]
    best_score = -1e9
    best_idx = cand_indices[0]
    best_stab = 0.0

    for idx in cand_indices:
        lg = logits_4[idx]
        iou = float(ious_4[idx])
        m_hi = lg > 0.65
        m_lo = lg > -0.65
        lo_cnt = int(np.count_nonzero(m_lo))
        stab = float(np.count_nonzero(m_hi)) / float(max(1, lo_cnt))
        m_bin = lg > 0.0
        area_px = int(np.count_nonzero(m_bin))
        area_r = float(area_px) / total
        if area_r < 0.0004:
            continue

        score = iou * 0.68 + stab * 0.32

        if box_px is not None:
            # Drag-box auto-hug: strongly prefer masks tightly contained within the user's dragged box
            bx1, by1, bx2, by2 = box_px
            in_box = int(np.count_nonzero(m_bin[by1 : by2 + 1, bx1 : bx2 + 1]))
            box_area = float(max(1, (bx2 - bx1 + 1) * (by2 - by1 + 1)))
            inside_ratio = float(in_box) / float(max(1, area_px))
            fill_ratio = float(in_box) / box_area
            score += 0.24 * inside_ratio
            if 0.14 <= fill_ratio <= 0.92:
                score += 0.08
            elif fill_ratio > 0.96:
                score -= 0.08
            if idx == 0:
                score += 0.05
        elif is_disambiguated:
            if idx == 0:
                score += 0.05
        else:
            # Single-point click: prioritize exact clicked part (head 1 -> head 2) when confident,
            # leaving whole-object multi-part selection to hold-and-drag box prompt.
            if idx == 1 and iou >= 0.82 and 0.002 <= area_r <= 0.30:
                score += 0.085
            elif idx == 2 and area_r <= 0.38:
                score += 0.045
            if area_r > prefer_area_cap:
                score -= 0.34
            elif area_r > 0.38:
                score -= 0.14

        if pos_px:
            pos_hits = sum(1 for px, py in pos_px if m_bin[py, px])
            score += 0.16 * (pos_hits / len(pos_px))
        if neg_px:
            neg_ok = sum(1 for px, py in neg_px if not m_bin[py, px])
            score += 0.18 * (neg_ok / len(neg_px))

        if score > best_score:
            best_score = score
            best_idx = idx
            best_stab = stab

    chosen = (logits_4[best_idx] > 0.0).astype(np.uint8) * 255
    return chosen, float(ious_4[best_idx]), float(best_stab)


def _clean_sam_mask(
    mask: np.ndarray,
    *,
    pos_points: list[tuple[float, float]] | None = None,
    keep_multi_components: bool = False,
) -> np.ndarray:
    if not cv2:
        return mask
    out = ((mask > 0).astype(np.uint8)) * 255
    kc = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    ko = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    out = cv2.morphologyEx(out, cv2.MORPH_CLOSE, kc)
    out = cv2.morphologyEx(out, cv2.MORPH_OPEN, ko)

    bin_m = (out > 0).astype(np.uint8)
    n_lbl, labels, stats, _ = cv2.connectedComponentsWithStats(bin_m, connectivity=8)
    if n_lbl <= 1:
        return out

    areas = [(int(stats[i, cv2.CC_STAT_AREA]), i) for i in range(1, n_lbl)]
    areas.sort(reverse=True)
    max_area = areas[0][0]
    keep: set[int] = set()
    h, w = bin_m.shape[:2]

    if pos_points:
        for u, v in pos_points:
            px = int(np.clip(round(u * (w - 1)), 0, w - 1))
            py = int(np.clip(round(v * (h - 1)), 0, h - 1))
            lbl = int(labels[py, px])
            if lbl > 0 and stats[lbl, cv2.CC_STAT_AREA] >= max(16, int(max_area * 0.05)):
                keep.add(lbl)

    if not keep:
        keep.add(areas[0][1])

    if keep_multi_components:
        for area, lbl in areas[:4]:
            if area >= max_area * 0.12:
                keep.add(lbl)
    else:
        for area, lbl in areas[:3]:
            if area >= max_area * 0.16:
                keep.add(lbl)

    cleaned = np.zeros_like(bin_m)
    for lbl in keep:
        cleaned[labels == lbl] = 255
    return cleaned


def segment_with_sam_prompts(
    image_path: Path,
    *,
    points: list[dict[str, Any]] | None = None,
    box: list[float] | None = None,
) -> dict[str, Any] | None:
    """Fast (<35ms cached) interactive SAM segmentation from positive/negative points and/or box."""
    from .visual_parser import _mask_to_polygons

    entry = _encode_image_cached(image_path)
    if entry is None:
        return None

    norm_pts: list[tuple[float, float, int]] = []
    pos_uv: list[tuple[float, float]] = []
    for p in points or []:
        try:
            u = float(p.get("u"))
            v = float(p.get("v"))
            lbl = 1 if int(p.get("label", 1)) > 0 else 0
            norm_pts.append((u, v, lbl))
            if lbl == 1:
                pos_uv.append((u, v))
        except Exception:
            continue

    t0 = time.perf_counter()
    decoded = _run_decoder_raw(entry, points=norm_pts, box=box)
    if decoded is None:
        return None
    logits_4, ious_4 = decoded
    is_disambig = bool(box) or len(norm_pts) >= 2
    raw_mask, iou, stab = _pick_best_mask_from_logits(
        logits_4,
        ious_4,
        is_disambiguated=is_disambig,
        points=norm_pts,
        box=box,
        prefer_area_cap=0.78 if is_disambig else 0.52,
    )
    cleaned = _clean_sam_mask(raw_mask, pos_points=pos_uv, keep_multi_components=len(pos_uv) >= 2)
    polys, tight_box, centroid, area_r = _mask_to_polygons(
        cleaned,
        min_area_ratio=0.0007,
        max_polys=3 if len(pos_uv) >= 2 else 2,
        smooth=True,
    )
    if not polys:
        return None

    dec_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "polygons": polys,
        "box": [round(float(x), 4) for x in tight_box],
        "centroid": centroid,
        "areaRatio": round(float(area_r), 4),
        "iou": round(float(iou), 3),
        "stability": round(float(stab), 3),
        "engine": "mobilesam_onnx",
        "provider": entry["provider"],
        "providerLabel": _provider_label(entry["provider"]),
        "decodeMs": dec_ms,
        "mask": cleaned,
    }


def refine_prior_mask_with_sam(
    image_path: Path,
    prior_mask_bgr_size: np.ndarray,
    *,
    min_prior_iou: float = 0.42,
) -> dict[str, Any] | None:
    """Snap a Studio 3D raycast/hull prior mask to razor-sharp pixel edges using SAM, physics-verified."""
    from .visual_parser import _mask_to_polygons

    entry = _encode_image_cached(image_path)
    if entry is None or not cv2:
        return None

    wh, ww = int(entry["work_h"]), int(entry["work_w"])
    pm = ((prior_mask_bgr_size > 0).astype(np.uint8)) * 255
    if pm.shape[0] != wh or pm.shape[1] != ww:
        pm = cv2.resize(pm, (ww, wh), interpolation=cv2.INTER_NEAREST)

    prior_area = int(np.count_nonzero(pm))
    if prior_area < 28:
        return None

    ys, xs = np.where(pm > 0)
    x1, y1, x2, y2 = int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())
    u1, v1 = x1 / max(1, ww - 1), y1 / max(1, wh - 1)
    u2, v2 = x2 / max(1, ww - 1), y2 / max(1, wh - 1)

    # Interior positive seed via distance transform peak (guaranteed deep inside the 3D object)
    dist_map = cv2.distanceTransform((pm > 0).astype(np.uint8), cv2.DIST_L2, 5)
    max_loc = np.unravel_index(int(np.argmax(dist_map)), dist_map.shape)
    seed_pts: list[tuple[float, float, int]] = [
        (float(max_loc[1]) / max(1, ww - 1), float(max_loc[0]) / max(1, wh - 1), 1)
    ]

    # Sample up to 2 exterior negative points just outside the prior silhouette
    k_outer = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11))
    k_inner = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    ring = cv2.subtract(cv2.dilate(pm, k_outer), cv2.dilate(pm, k_inner))
    ry, rx = np.where(ring > 0)
    if len(rx) >= 4:
        for idx in (len(rx) // 4, (3 * len(rx)) // 4):
            seed_pts.append((float(rx[idx]) / max(1, ww - 1), float(ry[idx]) / max(1, wh - 1), 0))

    decoded = _run_decoder_raw(entry, points=seed_pts, box=[u1, v1, u2, v2])
    if decoded is None:
        return None
    logits_4, ious_4 = decoded

    # Pick whichever head agrees best with the physical 3D prior mask while keeping high SAM IoU
    best_mask: np.ndarray | None = None
    best_combo = -1.0
    best_iou = 0.0
    pm_bool = pm > 0
    for idx in (0, 1, 2, 3):
        cand = logits_4[idx] > 0.0
        inter = int(np.count_nonzero(cand & pm_bool))
        union = int(np.count_nonzero(cand | pm_bool))
        ov = float(inter) / float(max(1, union))
        sam_iou = float(ious_4[idx])
        if ov >= min_prior_iou:
            combo = ov * 0.65 + sam_iou * 0.35
            if combo > best_combo:
                best_combo = combo
                best_mask = (cand.astype(np.uint8)) * 255
                best_iou = sam_iou

    if best_mask is None:
        return None

    cleaned = _clean_sam_mask(best_mask, pos_points=[(seed_pts[0][0], seed_pts[0][1])], keep_multi_components=True)
    polys, tight_box, centroid, area_r = _mask_to_polygons(cleaned, min_area_ratio=0.0006, max_polys=3, smooth=True)
    if not polys:
        return None
    return {
        "polygons": polys,
        "box": [round(float(x), 4) for x in tight_box],
        "centroid": centroid,
        "areaRatio": round(float(area_r), 4),
        "iou": round(float(best_iou), 3),
        "engine": "studio_ray_sam",
        "provider": entry["provider"],
    }


def auto_segment_image_with_sam(
    image_path: Path,
    *,
    content_kind: str = "terrain_map",
    max_regions: int = 18,
) -> list[dict[str, Any]]:
    """Full-image automatic object-level contour decomposition using MobileSAM ONNX."""
    from .visual_parser import _mask_to_polygons, _name_organic_region

    entry = _encode_image_cached(image_path)
    if entry is None or not cv2:
        return []

    bgr = entry["bgr"]
    h, w = int(entry["work_h"]), int(entry["work_w"])
    total = float(max(1, w * h))
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 45, 130)

    # Build smart prompt points adapted to content kind
    prompt_uvs: list[tuple[float, float]] = []
    modeling_fg_est: np.ndarray | None = None
    if content_kind == "modeling":
        lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
        border = np.concatenate([lab[0, :, :], lab[-1, :, :], lab[:, 0, :], lab[:, -1, :]], axis=0)
        bg_med = np.median(border, axis=0)
        diff = lab - bg_med[None, None, :]
        dist = np.sqrt((0.55 * diff[:, :, 0]) ** 2 + (1.7 * diff[:, :, 1]) ** 2 + (1.7 * diff[:, :, 2]) ** 2)
        b_diff = border - bg_med[None, :]
        b_dist = np.sqrt((0.55 * b_diff[:, 0]) ** 2 + (1.7 * b_diff[:, 1]) ** 2 + (1.7 * b_diff[:, 2]) ** 2)
        fg_est = dist > min(32.0, max(12.0, float(np.percentile(b_dist, 92)) * 1.35))
        modeling_fg_est = fg_est
        for gy in np.linspace(0.08, 0.92, 7):
            for gx in np.linspace(0.08, 0.92, 7):
                px = int(round(gx * (w - 1)))
                py = int(round(gy * (h - 1)))
                if fg_est[py, px]:
                    prompt_uvs.append((float(gx), float(gy)))
        if len(prompt_uvs) < 10:
            for gy in np.linspace(0.14, 0.86, 5):
                for gx in np.linspace(0.14, 0.86, 6):
                    prompt_uvs.append((float(gx), float(gy)))
    else:
        for gy in np.linspace(0.10, 0.90, 5):
            for gx in np.linspace(0.08, 0.92, 7):
                prompt_uvs.append((float(gx), float(gy)))

    # Decode each point on cached embedding (~12ms/pt on DML)
    candidates: list[dict[str, Any]] = []
    for u, v in prompt_uvs[:36]:
        decoded = _run_decoder_raw(entry, points=[(u, v, 1)])
        if decoded is None:
            continue
        logits_4, ious_4 = decoded
        # Evaluate SAM's 3 object granularity heads (1=subpart, 2=part, 3=whole)
        for head_idx in (1, 2, 3):
            iou = float(ious_4[head_idx])
            if iou < 0.78:
                continue
            lg = logits_4[head_idx]
            m_bin = lg > 0.0
            area_px = int(np.count_nonzero(m_bin))
            area_r = float(area_px) / total
            if area_r < 0.0045 or area_r > 0.68:
                continue
            # On studio modeling renders, reject empty studio backdrop masks
            if modeling_fg_est is not None:
                fg_overlap = float(np.count_nonzero(m_bin & modeling_fg_est)) / float(max(1, area_px))
                if fg_overlap < 0.35:
                    continue
            lo_cnt = int(np.count_nonzero(lg > -0.65))
            stab = float(np.count_nonzero(lg > 0.65)) / float(max(1, lo_cnt))
            if stab < 0.72:
                continue
            # Downsample boolean mask to 96x64 for blazing-fast pairwise NMS
            mask_u8 = (m_bin.astype(np.uint8)) * 255
            small = cv2.resize(mask_u8, (96, 64), interpolation=cv2.INTER_NEAREST) > 0
            candidates.append(
                {
                    "score": iou * 0.65 + stab * 0.35 + (0.04 if head_idx == 2 else 0.0),
                    "iou": iou,
                    "stab": stab,
                    "area_r": area_r,
                    "mask": mask_u8,
                    "small": small,
                    "small_cnt": int(np.count_nonzero(small)),
                    "seed": (u, v),
                }
            )

    candidates.sort(key=lambda c: c["score"], reverse=True)

    # Mask-IoU NMS to deduplicate overlapping predictions cleanly
    kept: list[dict[str, Any]] = []
    for cand in candidates:
        dup = False
        s1 = cand["small"]
        c1 = cand["small_cnt"]
        for prev in kept:
            s2 = prev["small"]
            inter = int(np.count_nonzero(s1 & s2))
            if inter == 0:
                continue
            union = c1 + prev["small_cnt"] - inter
            if (inter / max(1, union)) > 0.58:
                dup = True
                break
            # Skip near-identical subset only if almost completely redundant (>92% overlap and similar size)
            if (inter / max(1, min(c1, prev["small_cnt"]))) > 0.92 and abs(cand["area_r"] - prev["area_r"]) < 0.03:
                dup = True
                break
        if not dup:
            kept.append(cand)
            if len(kept) >= max_regions:
                break

    regions: list[dict[str, Any]] = []
    for idx, item in enumerate(kept, start=1):
        cleaned = _clean_sam_mask(item["mask"], pos_points=[item["seed"]], keep_multi_components=False)
        polys, tight_box, centroid, area_r = _mask_to_polygons(cleaned, min_area_ratio=0.0035, max_polys=2, smooth=True)
        if not polys:
            continue
        if content_kind == "modeling":
            y_pos = centroid[1]
            if y_pos < 0.30:
                label = f"模型上部结构 #{idx}"
            elif y_pos > 0.72:
                label = f"模型底座/下缘 #{idx}"
            else:
                label = f"模型主体部件 #{idx}"
            category = "model_part"
        else:
            label, category = _name_organic_region(bgr, edges, cleaned, centroid, tight_box, idx)

        regions.append(
            {
                "id": f"sam_{idx}",
                "label": label,
                "category": category,
                "box": [round(float(x), 4) for x in tight_box],
                "polygons": polys,
                "centroid": centroid,
                "areaRatio": round(float(area_r), 4),
                "iou": round(float(item["iou"]), 3),
                "contourFitted": True,
                "source": "mobilesam_onnx",
                "provider": entry["provider"],
            }
        )

    return regions
