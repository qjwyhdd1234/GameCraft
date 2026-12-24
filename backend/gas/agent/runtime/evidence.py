"""Scoped read-only evidence inspection (screenshots, operation receipts, run events, reports)."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

SCHEMAS: dict[str, str] = {
    "evidence.read": (
        '{"evidenceId?":"ev_...","runId?":"run_...","kind?":"list|screenshot|receipt|events|report",'
        '"limit?":20,"mode?":"full|summary","rebind?":false,"attachImage?":false,"visual?":false,"includeBase64?":false} '
        "read screenshots, operation receipts, or event logs scoped to the current project and session "
        "(use mode='summary' or rebind=true for cross-session evidence; attachImage=true attaches screenshot for visual review)."
    ),
    "evidence.compare": (
        '{"beforeEvidenceId":"ev_...","afterEvidenceId":"ev_..."} compare two saved evidence records '
        "in the current project and session, returning digest equality, byte/dimension deltas, and metadata diff (read-only)."
    ),
}

_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_MAX_BASE64_BYTES = 2 * 1024 * 1024
_MAX_REPORT_CHARS = 32 * 1024


def _evidence_dir(data_dir: Path, project_id: str) -> Path:
    safe_pid = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(project_id or "default"))[:80] or "default"
    return Path(data_dir).resolve() / "evidence" / safe_pid


def _jpeg_dimensions(raw: bytes) -> tuple[int | None, int | None]:
    pos = 2
    n = len(raw)
    while pos + 1 < n:
        while pos < n and raw[pos] != 0xFF:
            pos += 1
        while pos < n and raw[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break
        marker = raw[pos]
        pos += 1
        if marker in (0xD8, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        if marker in (0xD9, 0xDA):
            break
        if pos + 2 > n:
            break
        seg_len = int.from_bytes(raw[pos : pos + 2], "big")
        if seg_len < 2 or pos + seg_len > n:
            break
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if seg_len >= 7 and pos + 7 <= n:
                h = int.from_bytes(raw[pos + 3 : pos + 5], "big")
                w = int.from_bytes(raw[pos + 5 : pos + 7], "big")
                return (w if w > 0 else None), (h if h > 0 else None)
            break
        pos += seg_len
    return None, None


def _webp_dimensions(raw: bytes) -> tuple[int | None, int | None]:
    if len(raw) < 30:
        return None, None
    chunk = raw[12:16]
    if chunk == b"VP8 " and len(raw) >= 30 and raw[23:26] == b"\x9d\x01\x2a":
        w = int.from_bytes(raw[26:28], "little") & 0x3FFF
        h = int.from_bytes(raw[28:30], "little") & 0x3FFF
        return (w if w > 0 else None), (h if h > 0 else None)
    if chunk == b"VP8L" and len(raw) >= 25 and raw[20] == 0x2F:
        bits = int.from_bytes(raw[21:25], "little")
        w = (bits & 0x3FFF) + 1
        h = ((bits >> 14) & 0x3FFF) + 1
        return w, h
    if chunk == b"VP8X" and len(raw) >= 30:
        w = int.from_bytes(raw[24:27], "little") + 1
        h = int.from_bytes(raw[27:30], "little") + 1
        return w, h
    return None, None


def _image_dimensions(raw: bytes) -> tuple[int | None, int | None, str]:
    if len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        w = int.from_bytes(raw[16:20], "big")
        h = int.from_bytes(raw[20:24], "big")
        return (w if w > 0 else None), (h if h > 0 else None), "image/png"
    if len(raw) >= 2 and raw[:2] == b"\xff\xd8":
        w, h = _jpeg_dimensions(raw)
        return w, h, "image/jpeg"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        w, h = _webp_dimensions(raw)
        return w, h, "image/webp"
    return None, None, "application/octet-stream"


def _is_measured_camera(cam: Any) -> bool:
    if not isinstance(cam, dict):
        return False
    pos = cam.get("position")
    if not (isinstance(pos, list) and len(pos) == 3):
        return False
    look_at = cam.get("lookAt")
    look_vec = cam.get("lookVector")
    return (isinstance(look_at, list) and len(look_at) == 3) or (
        isinstance(look_vec, list) and len(look_vec) == 3
    )


def _normalize_camera_for_compare(cam: Any) -> dict[str, Any] | None:
    """Normalize lookAt or lookVector camera dicts into unified {position, lookVector, fov?, viewportSize?}."""
    if not _is_measured_camera(cam):
        return None
    try:
        pos = [float(x) for x in cam["position"]]  # type: ignore[index]
    except (TypeError, ValueError):
        return None
    lv_raw = cam.get("lookVector")
    la_raw = cam.get("lookAt")
    look_vec: list[float] | None = None
    if isinstance(lv_raw, list) and len(lv_raw) == 3:
        try:
            lv = [float(x) for x in lv_raw]
            norm = (lv[0] ** 2 + lv[1] ** 2 + lv[2] ** 2) ** 0.5
            if norm > 1e-9:
                look_vec = [lv[0] / norm, lv[1] / norm, lv[2] / norm]
        except (TypeError, ValueError):
            look_vec = None
    if look_vec is None and isinstance(la_raw, list) and len(la_raw) == 3:
        try:
            la = [float(x) for x in la_raw]
            dx, dy, dz = la[0] - pos[0], la[1] - pos[1], la[2] - pos[2]
            norm = (dx ** 2 + dy ** 2 + dz ** 2) ** 0.5
            if norm > 1e-9:
                look_vec = [dx / norm, dy / norm, dz / norm]
        except (TypeError, ValueError):
            look_vec = None
    if look_vec is None:
        return None
    out: dict[str, Any] = {"position": pos, "lookVector": look_vec}
    if cam.get("fov") is not None:
        try:
            out["fov"] = float(cam["fov"])
        except (TypeError, ValueError):
            pass
    vp = cam.get("viewportSize")
    if isinstance(vp, (list, tuple)) and len(vp) >= 2:
        try:
            out["viewportSize"] = [float(vp[0]), float(vp[1])]
        except (TypeError, ValueError):
            pass
    return out


def save_screenshot_evidence(
    data_dir: Path,
    project_id: str,
    session_id: str,
    run_id: str,
    raw_bytes: bytes,
    *,
    studio_id: str = "",
    scene_identity_key: str = "",
    label: str = "",
    camera: dict[str, Any] | None = None,
    requested_camera: dict[str, Any] | None = None,
    source: str = "studio_bridge",
    frame_id: int | None = None,
    generation: int | None = None,
    camera_measured: bool | None = None,
) -> dict[str, Any]:
    """Persist a captured screenshot under dataDir/evidence/<projectId> and return its metadata."""
    if not raw_bytes:
        raise ValueError("Empty screenshot bytes")
    ev_dir = _evidence_dir(data_dir, project_id)
    ev_dir.mkdir(parents=True, exist_ok=True)
    ev_id = f"ev_{uuid.uuid4().hex[:16]}"
    w, h, mime = _image_dimensions(raw_bytes)
    ext = ".png" if mime == "image/png" else (".jpg" if mime == "image/jpeg" else ".webp" if mime == "image/webp" else ".bin")
    img_path = ev_dir / f"{ev_id}{ext}"
    meta_path = ev_dir / f"{ev_id}.json"
    img_path.write_bytes(raw_bytes)
    measured_camera = dict(camera) if _is_measured_camera(camera) else None
    is_measured = bool(
        measured_camera is not None
        if camera_measured is None
        else (camera_measured and measured_camera is not None)
    )
    record: dict[str, Any] = {
        "evidenceId": ev_id,
        "kind": "screenshot",
        "projectId": str(project_id or ""),
        "sessionId": str(session_id or ""),
        "runId": str(run_id or ""),
        "studioId": str(studio_id or ""),
        "sceneIdentityKey": str(scene_identity_key or ""),
        "source": str(source or "studio_bridge"),
        "label": str(label or "")[:120],
        "path": str(img_path),
        "mimeType": mime,
        "bytes": len(raw_bytes),
        "width": w,
        "height": h,
        "frameId": frame_id,
        "generation": generation,
        "cameraMeasured": is_measured,
        "camera": measured_camera if is_measured else None,
        "requestedCamera": requested_camera if isinstance(requested_camera, dict) else None,
        "alignment": "camera_aligned" if is_measured else "image_only",
        "capturedAt": time.time(),
    }
    meta_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def _fail(error: str, summary: str | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "verified": False,
        "mutated": False,
        "status": "rejected",
        "error": error,
        "summary": summary or error,
    }


def _load_records(ev_dir: Path, project_id: str, session_id: str, limit: int) -> list[dict[str, Any]]:
    if not ev_dir.is_dir():
        return []
    records: list[dict[str, Any]] = []
    for meta_file in sorted(ev_dir.glob("ev_*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            rec = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(rec, dict):
            continue
        if rec.get("projectId") and project_id and rec.get("projectId") != project_id:
            continue
        if rec.get("sessionId") and session_id and rec.get("sessionId") != session_id:
            continue
        records.append(rec)
        if len(records) >= limit:
            break
    return records


def _load_scoped_evidence(
    ev_dir: Path, ev_id: str, project_id: str, session_id: str
) -> tuple[dict[str, Any] | None, str | None]:
    if not _ID_RE.fullmatch(ev_id):
        return None, f"Invalid evidenceId: {ev_id}"
    meta_path = (ev_dir / f"{ev_id}.json").resolve()
    if meta_path.parent != ev_dir.resolve() or not meta_path.is_file():
        return None, f"Evidence not found: {ev_id}"
    try:
        rec = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return None, f"Corrupted evidence metadata: {ev_id}"
    if not isinstance(rec, dict):
        return None, f"Corrupted evidence metadata: {ev_id}"
    if rec.get("projectId") and project_id and rec.get("projectId") != project_id:
        return None, "Evidence belongs to another project"
    if rec.get("sessionId") and session_id and rec.get("sessionId") != session_id:
        return None, "Evidence belongs to another session"
    return rec, None


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if name not in SCHEMAS or not isinstance(args, dict):
        return _fail("Invalid evidence tool or arguments")

    context_ok = ctx.get("context_ok")
    if callable(context_ok) and not context_ok():
        return _fail("Unauthorized evidence context")

    data_dir = Path(ctx["dataDir"])
    project_id = str(ctx.get("projectId") or "")
    session_id = str(ctx.get("sessionId") or "")
    ev_dir = _evidence_dir(data_dir, project_id)

    if name == "evidence.compare":
        if set(args) != {"beforeEvidenceId", "afterEvidenceId"}:
            return _fail("evidence.compare requires beforeEvidenceId and afterEvidenceId")
        before_id = str(args.get("beforeEvidenceId") or "").strip()
        after_id = str(args.get("afterEvidenceId") or "").strip()
        before_rec, err = _load_scoped_evidence(ev_dir, before_id, project_id, session_id)
        if err or before_rec is None:
            return _fail(err or "Before evidence unavailable")
        after_rec, err = _load_scoped_evidence(ev_dir, after_id, project_id, session_id)
        if err or after_rec is None:
            return _fail(err or "After evidence unavailable")
        before_path = Path(str(before_rec.get("path") or ""))
        after_path = Path(str(after_rec.get("path") or ""))
        if not before_path.is_file() or not after_path.is_file():
            return _fail("Evidence file missing on disk")
        before_bytes = before_path.read_bytes()
        after_bytes = after_path.read_bytes()
        before_sha = hashlib.sha256(before_bytes).hexdigest()
        after_sha = hashlib.sha256(after_bytes).hexdigest()
        changed = before_sha != after_sha
        bw, bh = before_rec.get("width"), before_rec.get("height")
        aw, ah = after_rec.get("width"), after_rec.get("height")
        if not (isinstance(bw, int) and bw > 0 and isinstance(bh, int) and bh > 0):
            bw, bh, _ = _image_dimensions(before_bytes)
        if not (isinstance(aw, int) and aw > 0 and isinstance(ah, int) and ah > 0):
            aw, ah, _ = _image_dimensions(after_bytes)
        dims_known = all(isinstance(v, int) and v > 0 for v in (bw, bh, aw, ah))
        same_dims = bool(dims_known and bw == aw and bh == ah)
        bt, at = before_rec.get("capturedAt"), after_rec.get("capturedAt")
        time_delta = round(float(at) - float(bt), 3) if isinstance(bt, (int, float)) and isinstance(at, (int, float)) else None

        b_studio = str(before_rec.get("studioId") or "").strip()
        a_studio = str(after_rec.get("studioId") or "").strip()
        studio_match = not (b_studio and a_studio and b_studio != a_studio)

        b_scene = str(before_rec.get("sceneIdentityKey") or "").strip()
        a_scene = str(after_rec.get("sceneIdentityKey") or "").strip()
        scene_match = not (b_scene and a_scene and b_scene != a_scene)

        b_gen = before_rec.get("generation")
        a_gen = after_rec.get("generation")
        gen_match = not (isinstance(b_gen, int) and isinstance(a_gen, int) and b_gen != a_gen)

        b_cam = before_rec.get("camera")
        a_cam = after_rec.get("camera")
        has_b_cam = _is_measured_camera(b_cam) and before_rec.get("cameraMeasured", True) is not False
        has_a_cam = _is_measured_camera(a_cam) and after_rec.get("cameraMeasured", True) is not False
        norm_b = _normalize_camera_for_compare(b_cam) if has_b_cam else None
        norm_a = _normalize_camera_for_compare(a_cam) if has_a_cam else None
        if norm_b is not None and norm_a is not None:
            from ...engines.viewport_stream import cameras_drifted

            camera_match = not cameras_drifted(norm_b, norm_a)
        else:
            camera_match = False

        if not studio_match:
            comparable = False
            comp_reason = "studio_mismatch"
        elif not scene_match:
            comparable = False
            comp_reason = "scene_mismatch"
        elif not gen_match:
            comparable = False
            comp_reason = "generation_mismatch"
        elif not (has_b_cam and has_a_cam and norm_b is not None and norm_a is not None):
            comparable = False
            comp_reason = "camera_metadata_missing"
        elif not camera_match:
            comparable = False
            comp_reason = "camera_mismatch"
        elif not dims_known:
            comparable = False
            comp_reason = "dimensions_unknown"
        elif not same_dims:
            comparable = False
            comp_reason = "dimensions_mismatch"
        else:
            comparable = True
            comp_reason = "camera_matched"

        comp_note = "视角可比" if comparable else f"不可直接对比（{comp_reason}）"
        summary = (
            f"已对比证据 {before_id} 与 {after_id}："
            + ("内容已变化" if changed else "内容完全一致")
            + f"（字节差 {len(after_bytes) - len(before_bytes):+d}，{comp_note}）。"
        )
        return {
            "ok": True,
            "verified": True,
            "mutated": False,
            "status": "verified",
            "data": {
                "before": {
                    "evidenceId": before_id,
                    "kind": before_rec.get("kind"),
                    "label": before_rec.get("label"),
                    "studioId": b_studio,
                    "sceneIdentityKey": b_scene,
                    "bytes": len(before_bytes),
                    "width": bw,
                    "height": bh,
                    "mimeType": before_rec.get("mimeType"),
                    "capturedAt": bt,
                    "frameId": before_rec.get("frameId"),
                    "generation": b_gen,
                    "cameraMeasured": has_b_cam,
                    "camera": b_cam,
                    "sha256": before_sha,
                },
                "after": {
                    "evidenceId": after_id,
                    "kind": after_rec.get("kind"),
                    "label": after_rec.get("label"),
                    "studioId": a_studio,
                    "sceneIdentityKey": a_scene,
                    "bytes": len(after_bytes),
                    "width": aw,
                    "height": ah,
                    "mimeType": after_rec.get("mimeType"),
                    "capturedAt": at,
                    "frameId": after_rec.get("frameId"),
                    "generation": a_gen,
                    "cameraMeasured": has_a_cam,
                    "camera": a_cam,
                    "sha256": after_sha,
                },
                "changed": changed,
                "identical": not changed,
                "bytesDelta": len(after_bytes) - len(before_bytes),
                "sameDimensions": same_dims,
                "studioMatch": studio_match,
                "sceneMatch": scene_match,
                "generationMatch": gen_match,
                "comparable": comparable,
                "cameraMatch": camera_match,
                "comparabilityReason": comp_reason,
                "timeDeltaSec": time_delta,
            },
            "summary": summary,
        }

    allowed_keys = {"evidenceId", "runId", "kind", "limit", "includeBase64", "attachImage", "visual", "mode", "rebind"}
    if not set(args) <= allowed_keys:
        return _fail(f"Unsupported arguments: {sorted(set(args) - allowed_keys)}")

    kind = str(args.get("kind") or "").strip().lower()
    ev_id = str(args.get("evidenceId") or "").strip()
    run_id = str(args.get("runId") or "").strip()
    mode = str(args.get("mode") or "full").strip().lower()
    if mode not in ("full", "summary"):
        return _fail(f"Invalid mode: {mode} (expected 'full' or 'summary')")
    rebind = bool(args.get("rebind", False))
    want_visual = bool(args.get("attachImage", False) or args.get("visual", False) or args.get("includeBase64", False))
    try:
        limit = max(1, min(100, int(args.get("limit", 20))))
    except (TypeError, ValueError):
        return _fail("Invalid limit")

    if ev_id:
        if not _ID_RE.fullmatch(ev_id):
            return _fail("Invalid evidenceId")
        meta_path = (ev_dir / f"{ev_id}.json").resolve()
        if meta_path.parent != ev_dir.resolve() or not meta_path.is_file():
            return _fail(f"Evidence not found: {ev_id}")
        try:
            rec = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            return _fail(f"Corrupted evidence metadata: {ev_id}")
        if rec.get("projectId") and project_id and rec.get("projectId") != project_id:
            return _fail("Evidence belongs to another project")

        ev_sid = str(rec.get("sessionId") or "")
        same_session = (not ev_sid) or (not session_id) or (ev_sid == session_id)
        file_path = Path(str(rec.get("path") or ""))
        file_exists = file_path.is_file()

        if not same_session:
            if mode == "summary" and not rebind:
                access_status = "requires_rebind" if file_exists else "summary_only"
                summary_payload = {
                    "evidenceId": rec.get("evidenceId") or ev_id,
                    "kind": rec.get("kind"),
                    "label": rec.get("label"),
                    "projectId": rec.get("projectId"),
                    "sessionId": ev_sid,
                    "capturedAt": rec.get("capturedAt"),
                    "width": rec.get("width"),
                    "height": rec.get("height"),
                    "bytes": rec.get("bytes"),
                    "mimeType": rec.get("mimeType"),
                    "camera": rec.get("camera"),
                    "exists": file_exists,
                    "accessStatus": access_status,
                    "rebindRequired": file_exists,
                    "crossSessionSummary": True,
                }
                return {
                    "ok": True,
                    "verified": True,
                    "mutated": False,
                    "data": summary_payload,
                    "summary": f"已读取跨会话证据摘要 {ev_id}（如需完整读取或视觉检查请显式传入 rebind=true）",
                }
            if rebind:
                if not file_exists:
                    return _fail(f"Cannot rebind evidence {ev_id}: backing file missing")
                raw_bytes = file_path.read_bytes()
                rebound_id = f"ev_{uuid.uuid4().hex[:12]}"
                rebound_rec = dict(rec)
                rebound_rec.update(
                    evidenceId=rebound_id,
                    sessionId=session_id,
                    runId=str(ctx.get("runId") or rec.get("runId") or ""),
                    reboundFrom=ev_id,
                    originalSessionId=ev_sid,
                    reboundAt=time.time(),
                    sha256=rec.get("sha256") or hashlib.sha256(raw_bytes).hexdigest(),
                    bytes=len(raw_bytes),
                )
                (ev_dir / f"{rebound_id}.json").write_text(
                    json.dumps(rebound_rec, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                rec = rebound_rec
                ev_id = rebound_id
            else:
                return _fail("Evidence belongs to another session (use mode='summary' or rebind=true)")

        payload = dict(rec)
        payload["exists"] = file_exists
        payload["accessStatus"] = "reopenable" if file_exists else "summary_only"
        if rec.get("reboundFrom"):
            payload["rebound"] = True
        visual_attachment: dict[str, Any] | None = None
        if rec.get("kind") == "screenshot" and file_exists:
            raw = file_path.read_bytes()
            sha = rec.get("sha256") or hashlib.sha256(raw).hexdigest()
            payload["sha256"] = sha
            payload["bytes"] = len(raw)
            if args.get("includeBase64") and mode != "summary":
                if len(raw) <= _MAX_BASE64_BYTES:
                    payload["base64"] = base64.b64encode(raw).decode("ascii")
                else:
                    payload["base64Truncated"] = True
            if want_visual and mode != "summary":
                payload["visualAttachmentRequested"] = True
                visual_attachment = {
                    "evidenceId": payload.get("evidenceId") or ev_id,
                    "path": str(file_path),
                    "sha256": sha,
                    "bytes": len(raw),
                    "mimeType": payload.get("mimeType") or "image/png",
                }
        elif rec.get("kind") == "report" and file_exists and mode != "summary":
            txt = file_path.read_text(encoding="utf-8", errors="replace")
            payload["truncated"] = len(txt) > _MAX_REPORT_CHARS
            payload["content"] = txt[:_MAX_REPORT_CHARS]
        out: dict[str, Any] = {
            "ok": True,
            "verified": True,
            "mutated": False,
            "data": payload,
            "summary": f"已读取证据 {ev_id}",
        }
        if visual_attachment is not None:
            out["_visualAttachment"] = visual_attachment
        return out

    if run_id or kind in ("receipt", "events"):
        journal = getattr(agent, "journal", None)
        if journal is None:
            return _fail("Journal unavailable for evidence lookup")
        target_rid = run_id or str(ctx.get("runId") or "")
        if not target_rid:
            last = journal.last(session_id, project_id)
            if last:
                target_rid = str(last.get("id") or "")
        if not target_rid or not _ID_RE.fullmatch(target_rid):
            return _fail("Run not found")
        run_rec = journal.lookup(session_id, project_id, target_rid)
        if not run_rec:
            return _fail(f"Run not found in current session/project: {target_rid}")
        result_obj: dict[str, Any] = {}
        if isinstance(run_rec.get("result"), str) and run_rec["result"]:
            try:
                result_obj = json.loads(run_rec["result"])
            except Exception:
                result_obj = {}
        elif isinstance(run_rec.get("result"), dict):
            result_obj = run_rec["result"]

        if kind == "events":
            evs = journal.events(target_rid) or []
            return {
                "ok": True,
                "verified": True,
                "mutated": False,
                "data": {
                    "runId": target_rid,
                    "state": run_rec.get("state"),
                    "events": evs[-limit:],
                    "totalEvents": len(evs),
                },
                "summary": f"已读取运行 {target_rid} 的 {min(len(evs), limit)} 条事件",
            }

        writes = journal.writes(target_rid) or []
        return {
            "ok": True,
            "verified": True,
            "mutated": False,
            "data": {
                "runId": target_rid,
                "state": run_rec.get("state"),
                "operationReceipt": result_obj.get("operationReceipt"),
                "workflow": result_obj.get("workflow"),
                "writesCount": len(writes),
            },
            "summary": f"已读取运行 {target_rid} 的操作回执",
        }

    # Default: list available evidence in current project/session
    items = _load_records(ev_dir, project_id, session_id, limit)
    last_run_summary: dict[str, Any] | None = None
    journal = getattr(agent, "journal", None)
    if journal is not None:
        try:
            last = journal.last(session_id, project_id)
            if last:
                last_run_summary = {"runId": last.get("id"), "state": last.get("state")}
        except Exception:
            last_run_summary = None
    return {
        "ok": True,
        "verified": True,
        "mutated": False,
        "data": {
            "evidence": items,
            "count": len(items),
            "lastRun": last_run_summary,
        },
        "summary": f"已列出 {len(items)} 条可用证据",
    }
