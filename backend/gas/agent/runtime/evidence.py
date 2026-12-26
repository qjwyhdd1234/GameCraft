"""Scoped read-only evidence inspection (screenshots, operation receipts, run events, reports)."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import sqlite3
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

SCHEMAS: dict[str, str] = {
    "evidence.read": (
        '{"evidenceId?":"ev_...","runId?":"run_...","kind?":"list|screenshot|receipt|events|report",'
        '"limit?":20,"mode?":"full|summary","rebind?":false,"attachImage?":false,"visual?":false,"includeBase64?":false,'
        '"cursor?":"after:123|before:123|123","afterSeq?":0,"beforeSeq?":0,"tail?":true} '
        "read screenshots, scoped public operation receipts, or paginated run event logs for the current project and session "
        "(use mode='summary' or rebind=true for cross-session evidence; attachImage=true attaches screenshot for visual review; "
        "events default to true tail page with exact totalEvents and prevCursor/nextCursor)."
    ),
    "evidence.compare": (
        '{"beforeEvidenceId":"ev_...","afterEvidenceId":"ev_..."} compare two saved evidence records '
        "in the current project and session, returning digest equality, byte/dimension deltas, and metadata diff (read-only)."
    ),
}

_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_MAX_BASE64_BYTES = 2 * 1024 * 1024
_MAX_REPORT_CHARS = 32 * 1024
_MAX_RECEIPT_SUMMARY_CHARS = 4000
_SENSITIVE_EVENT_KEYS = frozenset({
    "undoToken",
    "content",
    "oldText",
    "newText",
    "beforeText",
    "afterText",
    "beforeContent",
    "afterContent",
    "before",
    "after",
    "patchText",
    "snapshot",
    "base64",
    "beforeDiff",
    "afterDiff",
    "reversePatch",
    "inversePatch",
    "recoveryPlanSecret",
})
_NON_EXISTENCE_RUN_ERROR = "run_not_found_or_forbidden"
_NON_EXISTENCE_RUN_SUMMARY = "运行记录不存在或不属于当前会话/工程。"

# Canonical B1 visual evaluation states (strictly mutually exclusive).
VISUAL_STATES: tuple[str, ...] = (
    "no_image",
    "image_unavailable",
    "attempted_failed",
    "model_evaluated",
)


def compute_image_sha256(raw: bytes) -> str:
    """Return lowercase hex SHA-256 digest of raw image bytes."""
    return hashlib.sha256(raw).hexdigest()


def build_image_attachment_manifest(
    images: Any,
    *,
    attempt_id: str = "",
    evidence_ids: list[str | None] | tuple[str | None, ...] | None = None,
) -> list[dict[str, Any]]:
    """Build deterministic per-image provenance records with 0-based index and SHA-256 hash.

    Never fabricates hashes or evidenceIds for missing, unreadable, or corrupt images.
    """
    items = list(images or ())
    manifest: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        ev_id: str | None = None
        expected_sha: str | None = None
        path_str = ""
        raw: bytes | None = None
        unavailable_reason: str | None = None
        declared_mime: str | None = None

        if isinstance(item, dict):
            ev_id_raw = item.get("evidenceId")
            ev_id = str(ev_id_raw).strip() if ev_id_raw else None
            exp_raw = item.get("sha256")
            expected_sha = str(exp_raw).strip().lower() if exp_raw else None
            declared_mime = str(item.get("mimeType") or "").strip() or None
            raw_field = item.get("bytes_data")
            if isinstance(raw_field, (bytes, bytearray, memoryview)):
                raw = bytes(raw_field)
            if item.get("path"):
                path_str = str(item["path"])
        elif isinstance(item, (bytes, bytearray, memoryview)):
            raw = bytes(item)
        elif isinstance(item, (Path, str)):
            path_str = str(item)
        else:
            unavailable_reason = "unsupported_image_type"

        if evidence_ids is not None and idx < len(evidence_ids) and evidence_ids[idx]:
            ev_id = str(evidence_ids[idx]).strip() or ev_id

        if raw is None and unavailable_reason is None:
            if not path_str:
                unavailable_reason = "missing_path"
            else:
                p = Path(path_str)
                if not p.is_file():
                    unavailable_reason = "missing_file"
                else:
                    try:
                        raw = p.read_bytes()
                    except OSError:
                        unavailable_reason = "unreadable_file"

        if raw is not None and unavailable_reason is None:
            if not raw:
                unavailable_reason = "empty_image"
            else:
                w, h, mime = _image_dimensions(raw)
                actual_sha = compute_image_sha256(raw)
                if expected_sha and actual_sha != expected_sha:
                    unavailable_reason = "digest_mismatch"
                elif mime == "application/octet-stream":
                    unavailable_reason = "invalid_image"
                else:
                    manifest.append(
                        {
                            "index": idx,
                            "attemptId": str(attempt_id or ""),
                            "evidenceId": ev_id,
                            "path": path_str,
                            "sha256": actual_sha,
                            "bytes": len(raw),
                            "width": w,
                            "height": h,
                            "mimeType": declared_mime or mime,
                            "available": True,
                            "status": "ready",
                            "unavailableReason": None,
                        }
                    )
                    continue

        manifest.append(
            {
                "index": idx,
                "attemptId": str(attempt_id or ""),
                "evidenceId": ev_id,
                "path": path_str,
                "sha256": None,
                "bytes": 0,
                "width": None,
                "height": None,
                "mimeType": declared_mime,
                "available": False,
                "status": "image_unavailable",
                "unavailableReason": unavailable_reason or "image_unavailable",
            }
        )
    return manifest


def classify_visual_attempt_outcome(
    *,
    has_images: bool,
    supports_vision: bool,
    total_count: int = 0,
    available_count: int = 0,
    request_succeeded: bool = False,
    response_parseable: bool = True,
    submitted_evidence_ids: list[str] | tuple[str, ...] | None = None,
    claimed_evidence_ids: list[str] | tuple[str, ...] | None = None,
    attempt_id: str = "",
    error: str | None = None,
) -> dict[str, Any]:
    """Strictly classify a single model attempt into one of VISUAL_STATES.

    Invariant: evaluated is True iff visualState == 'model_evaluated'.
    """
    submitted = [str(x).strip() for x in (submitted_evidence_ids or ()) if str(x).strip()]
    claimed = [str(x).strip() for x in (claimed_evidence_ids or ()) if str(x).strip()]
    submitted_set = set(submitted)

    if not has_images or total_count <= 0:
        return {
            "attemptId": str(attempt_id or ""),
            "visualState": "no_image",
            "evaluated": False,
            "degraded": False,
            "reasonCode": "no_image_provided",
            "submittedEvidenceIds": [],
            "claimedEvidenceIds": claimed,
            "mismatchedEvidenceIds": claimed,
            "error": str(error)[:300] if error else None,
        }

    if not supports_vision:
        return {
            "attemptId": str(attempt_id or ""),
            "visualState": "image_unavailable",
            "evaluated": False,
            "degraded": True,
            "reasonCode": "vision_unavailable",
            "submittedEvidenceIds": [],
            "claimedEvidenceIds": claimed,
            "mismatchedEvidenceIds": claimed,
            "error": str(error)[:300] if error else "vision_channel_unavailable",
        }

    if available_count <= 0 or available_count < total_count:
        return {
            "attemptId": str(attempt_id or ""),
            "visualState": "image_unavailable",
            "evaluated": False,
            "degraded": True,
            "reasonCode": "image_unavailable",
            "submittedEvidenceIds": [],
            "claimedEvidenceIds": claimed,
            "mismatchedEvidenceIds": claimed,
            "error": str(error)[:300] if error else "one_or_more_images_unavailable",
        }

    if not request_succeeded:
        return {
            "attemptId": str(attempt_id or ""),
            "visualState": "attempted_failed",
            "evaluated": False,
            "degraded": False,
            "reasonCode": "request_failed",
            "submittedEvidenceIds": submitted,
            "claimedEvidenceIds": claimed,
            "mismatchedEvidenceIds": [],
            "error": str(error)[:300] if error else "model_request_failed",
        }

    if not response_parseable:
        return {
            "attemptId": str(attempt_id or ""),
            "visualState": "attempted_failed",
            "evaluated": False,
            "degraded": False,
            "reasonCode": "unparseable_response",
            "submittedEvidenceIds": submitted,
            "claimedEvidenceIds": claimed,
            "mismatchedEvidenceIds": [],
            "error": str(error)[:300] if error else "unparseable_model_response",
        }

    mismatched = [eid for eid in claimed if eid not in submitted_set]
    if mismatched:
        return {
            "attemptId": str(attempt_id or ""),
            "visualState": "attempted_failed",
            "evaluated": False,
            "degraded": False,
            "reasonCode": "evidence_id_mismatch",
            "submittedEvidenceIds": submitted,
            "claimedEvidenceIds": claimed,
            "mismatchedEvidenceIds": mismatched,
            "error": f"Claimed evidenceId not in submitted attempt images: {mismatched}",
        }

    return {
        "attemptId": str(attempt_id or ""),
        "visualState": "model_evaluated",
        "evaluated": True,
        "degraded": False,
        "reasonCode": "evaluated",
        "submittedEvidenceIds": submitted,
        "claimedEvidenceIds": claimed,
        "mismatchedEvidenceIds": [],
        "error": None,
    }


class VisualAttemptLedger:
    """Append-only ledger attributing visual outcomes per attempt and per evidenceId.

    Prevents failed attempts or text-only retries from inheriting a false 'model_evaluated' state.
    """

    def __init__(self) -> None:
        self._attempts: list[dict[str, Any]] = []
        self._by_attempt: dict[str, dict[str, Any]] = {}

    def record_attempt(
        self,
        attempt_id: str,
        *,
        manifest: list[dict[str, Any]] | None = None,
        supports_vision: bool,
        request_succeeded: bool,
        response_parseable: bool = True,
        claimed_evidence_ids: list[str] | tuple[str, ...] | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        att_id = str(attempt_id or "").strip() or f"att_{uuid.uuid4().hex[:12]}"
        entries = [dict(x) for x in (manifest or ())]
        available = [x for x in entries if x.get("available") is True]
        submitted_eids = [
            str(x["evidenceId"]).strip()
            for x in available
            if x.get("evidenceId")
        ]
        outcome = classify_visual_attempt_outcome(
            has_images=bool(entries),
            supports_vision=supports_vision,
            total_count=len(entries),
            available_count=len(available),
            request_succeeded=request_succeeded,
            response_parseable=response_parseable,
            submitted_evidence_ids=submitted_eids,
            claimed_evidence_ids=claimed_evidence_ids,
            attempt_id=att_id,
            error=error,
        )
        record = {
            **outcome,
            "images": entries,
            "recordedAt": time.time(),
        }
        if att_id in self._by_attempt:
            raise ValueError(f"Duplicate visual attempt_id: {att_id}")
        self._attempts.append(record)
        self._by_attempt[att_id] = record
        return dict(record)

    def get_attempt(self, attempt_id: str) -> dict[str, Any] | None:
        rec = self._by_attempt.get(str(attempt_id or ""))
        return dict(rec) if rec is not None else None

    def evaluated_for(self, evidence_id: str) -> bool:
        target = str(evidence_id or "").strip()
        if not target:
            return False
        return any(
            rec["visualState"] == "model_evaluated"
            and target in rec["submittedEvidenceIds"]
            for rec in self._attempts
        )

    def summary(self) -> dict[str, Any]:
        evaluated_eids: list[str] = []
        by_evidence: dict[str, list[dict[str, Any]]] = {}
        failed_ids: list[str] = []
        degraded_ids: list[str] = []
        for rec in self._attempts:
            if rec["visualState"] == "attempted_failed":
                failed_ids.append(rec["attemptId"])
            elif rec["visualState"] == "image_unavailable":
                degraded_ids.append(rec["attemptId"])
            if rec["visualState"] == "model_evaluated":
                for eid in rec["submittedEvidenceIds"]:
                    if eid not in evaluated_eids:
                        evaluated_eids.append(eid)
            for img in rec["images"]:
                eid = img.get("evidenceId")
                if eid:
                    by_evidence.setdefault(str(eid), []).append(
                        {
                            "attemptId": rec["attemptId"],
                            "imageIndex": img["index"],
                            "sha256": img.get("sha256"),
                            "visualState": rec["visualState"],
                            "evaluated": rec["evaluated"],
                        }
                    )
        latest = self._attempts[-1] if self._attempts else None
        return {
            "attemptCount": len(self._attempts),
            "latestAttemptId": latest["attemptId"] if latest else None,
            "latestState": latest["visualState"] if latest else "no_image",
            "latestEvaluated": bool(latest["evaluated"]) if latest else False,
            "anyEvaluated": bool(evaluated_eids),
            "evaluatedEvidenceIds": evaluated_eids,
            "failedAttemptIds": failed_ids,
            "degradedAttemptIds": degraded_ids,
            "byEvidenceId": by_evidence,
            "attempts": [dict(r) for r in self._attempts],
        }


def _evidence_dir(data_dir: Path, project_id: str) -> Path:
    safe_pid = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(project_id or "default"))[:80] or "default"
    return Path(data_dir).resolve() / "evidence" / safe_pid


def evidence_image_url(
    evidence_id: str,
    *,
    project_id: str = "",
    session_id: str = "",
    operation_id: str = "",
) -> str:
    """Return the protected API URL for reading an evidence image without exposing disk paths."""
    ev_id = str(evidence_id or "").strip()
    if not ev_id or not _ID_RE.fullmatch(ev_id):
        return ""
    params: dict[str, str] = {}
    if project_id:
        params["project_id"] = str(project_id)
    if session_id:
        params["session_id"] = str(session_id)
    if operation_id:
        params["operation_id"] = str(operation_id)
    qs = urllib.parse.urlencode(params)
    base = f"/api/agent/runtime/evidence/{urllib.parse.quote(ev_id, safe='')}/image"
    return f"{base}?{qs}" if qs else base


def resolve_authorized_evidence_image(
    data_dir: Path,
    evidence_id: str,
    *,
    project_id: str,
    session_id: str,
) -> dict[str, Any]:
    """Validate project/session ownership, path containment, and SHA-256 integrity for an evidence image."""
    ev_id = str(evidence_id or "").strip()
    pid = str(project_id or "").strip()
    sid = str(session_id or "").strip()
    if not ev_id or not _ID_RE.fullmatch(ev_id):
        return {"ok": False, "status": 404, "reason": "invalid_evidence_id"}
    if not pid or not sid:
        return {"ok": False, "status": 403, "reason": "missing_scope"}
    ev_dir = _evidence_dir(data_dir, pid)
    ev_dir_resolved = ev_dir.resolve()
    meta_path = (ev_dir / f"{ev_id}.json").resolve()
    if meta_path.parent != ev_dir_resolved or not meta_path.is_file():
        # Cross-project probe: distinguish 403 if the evidence exists under another project dir
        evidence_root = (Path(data_dir).resolve() / "evidence").resolve()
        if evidence_root.is_dir():
            for other_dir in evidence_root.iterdir():
                if not other_dir.is_dir() or other_dir.resolve() == ev_dir_resolved:
                    continue
                other_meta = (other_dir / f"{ev_id}.json").resolve()
                if other_meta.parent == other_dir.resolve() and other_meta.is_file():
                    return {"ok": False, "status": 403, "reason": "project_mismatch"}
        return {"ok": False, "status": 404, "reason": "evidence_not_found"}
    try:
        rec = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return {"ok": False, "status": 404, "reason": "corrupted_metadata"}
    if not isinstance(rec, dict):
        return {"ok": False, "status": 404, "reason": "corrupted_metadata"}
    rec_pid = str(rec.get("projectId") or "").strip()
    rec_sid = str(rec.get("sessionId") or "").strip()
    if not rec_pid or rec_pid != pid:
        return {"ok": False, "status": 403, "reason": "project_mismatch"}
    if not rec_sid or rec_sid != sid:
        return {"ok": False, "status": 403, "reason": "session_mismatch"}
    if rec.get("kind") != "screenshot":
        return {"ok": False, "status": 404, "reason": "not_screenshot"}
    raw_path = str(rec.get("path") or "").strip()
    if not raw_path:
        return {"ok": False, "status": 404, "reason": "file_missing"}
    img_path = Path(raw_path).resolve()
    if img_path.parent != ev_dir_resolved or not img_path.is_file():
        return {"ok": False, "status": 404, "reason": "file_missing"}
    try:
        raw = img_path.read_bytes()
    except OSError:
        return {"ok": False, "status": 404, "reason": "file_unreadable"}
    if not raw:
        return {"ok": False, "status": 404, "reason": "empty_image"}
    actual_sha = compute_image_sha256(raw)
    stored_sha = str(rec.get("sha256") or "").strip().lower()
    if stored_sha and actual_sha != stored_sha:
        return {"ok": False, "status": 404, "reason": "digest_mismatch"}
    _, _, detected_mime = _image_dimensions(raw)
    mime = str(rec.get("mimeType") or "").strip() or detected_mime
    return {
        "ok": True,
        "path": img_path,
        "bytes": raw,
        "mimeType": mime,
        "sha256": actual_sha,
        "evidenceId": ev_id,
        "projectId": pid,
        "sessionId": sid,
    }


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


def _inspect_camera_for_compare(cam: Any) -> tuple[dict[str, Any] | None, list[str]]:
    """Strictly validate and normalize camera metadata for comparability; return (normalized_cam, missing_fields)."""
    if not isinstance(cam, dict):
        return None, ["camera"]
    missing: list[str] = []
    pos_raw = cam.get("position")
    pos: list[float] | None = None
    if isinstance(pos_raw, list) and len(pos_raw) == 3:
        try:
            cand = [float(x) for x in pos_raw]
            if all(math.isfinite(x) for x in cand):
                pos = cand
        except (TypeError, ValueError):
            pos = None
    if pos is None:
        missing.append("camera.position")

    lv_raw = cam.get("lookVector")
    la_raw = cam.get("lookAt")
    look_vec: list[float] | None = None
    if isinstance(lv_raw, list) and len(lv_raw) == 3:
        try:
            lv = [float(x) for x in lv_raw]
            if all(math.isfinite(x) for x in lv):
                norm = (lv[0] ** 2 + lv[1] ** 2 + lv[2] ** 2) ** 0.5
                if norm > 1e-9:
                    look_vec = [lv[0] / norm, lv[1] / norm, lv[2] / norm]
        except (TypeError, ValueError):
            look_vec = None
    if look_vec is None and pos is not None and isinstance(la_raw, list) and len(la_raw) == 3:
        try:
            la = [float(x) for x in la_raw]
            if all(math.isfinite(x) for x in la):
                dx, dy, dz = la[0] - pos[0], la[1] - pos[1], la[2] - pos[2]
                norm = (dx ** 2 + dy ** 2 + dz ** 2) ** 0.5
                if norm > 1e-9:
                    look_vec = [dx / norm, dy / norm, dz / norm]
        except (TypeError, ValueError):
            look_vec = None
    if look_vec is None:
        missing.append("camera.lookVector")

    fov_val: float | None = None
    if cam.get("fov") is not None:
        try:
            f = float(cam["fov"])
            if math.isfinite(f) and f > 0:
                fov_val = f
        except (TypeError, ValueError):
            fov_val = None
    if fov_val is None:
        missing.append("camera.fov")

    vp_val: list[float] | None = None
    vp_raw = cam.get("viewportSize")
    if isinstance(vp_raw, (list, tuple)) and len(vp_raw) >= 2:
        try:
            vw, vh = float(vp_raw[0]), float(vp_raw[1])
            if math.isfinite(vw) and math.isfinite(vh) and vw > 0 and vh > 0:
                vp_val = [vw, vh]
        except (TypeError, ValueError):
            vp_val = None
    if vp_val is None:
        missing.append("camera.viewportSize")

    if missing or pos is None or look_vec is None or fov_val is None or vp_val is None:
        return None, missing
    return {"position": pos, "lookVector": look_vec, "fov": fov_val, "viewportSize": vp_val}, []


def _normalize_camera_for_compare(cam: Any) -> dict[str, Any] | None:
    """Normalize lookAt or lookVector camera dicts into unified {position, lookVector, fov, viewportSize}."""
    norm, _ = _inspect_camera_for_compare(cam)
    return norm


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
    frame_id: int | str | None = None,
    generation: int | None = None,
    camera_measured: bool | None = None,
    source_sequence: int | None = None,
    rendered_frame_seq: int | None = None,
    frame_hash: str | None = None,
    captured_at: float | None = None,
) -> dict[str, Any]:
    """Persist a captured screenshot under dataDir/evidence/<projectId> and return its metadata."""
    if not raw_bytes:
        raise ValueError("Empty screenshot bytes")
    ev_dir = _evidence_dir(data_dir, project_id)
    ev_dir.mkdir(parents=True, exist_ok=True)
    ev_id = f"ev_{uuid.uuid4().hex[:16]}"
    w, h, mime = _image_dimensions(raw_bytes)
    sha256_hex = compute_image_sha256(raw_bytes)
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
    cap_ts = float(captured_at) if isinstance(captured_at, (int, float)) and math.isfinite(float(captured_at)) else time.time()
    eff_frame_hash = str(frame_hash).strip().lower() if frame_hash else sha256_hex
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
        "imageUrl": evidence_image_url(ev_id, project_id=str(project_id or ""), session_id=str(session_id or "")),
        "mimeType": mime,
        "bytes": len(raw_bytes),
        "sha256": sha256_hex,
        "frameHash": eff_frame_hash,
        "width": w,
        "height": h,
        "frameId": frame_id,
        "sourceSequence": source_sequence,
        "renderedFrameSeq": rendered_frame_seq if rendered_frame_seq is not None else source_sequence,
        "generation": generation,
        "cameraMeasured": is_measured,
        "camera": measured_camera if is_measured else None,
        "requestedCamera": requested_camera if isinstance(requested_camera, dict) else None,
        "alignment": "camera_aligned" if is_measured else "image_only",
        "capturedAt": cap_ts,
    }
    meta_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def _fail(
    error: str,
    summary: str | None = None,
    *,
    error_code: str | None = None,
    status: str = "rejected",
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "verified": False,
        "mutated": False,
        "status": status,
        "error": error,
        "summary": summary or error,
    }
    if error_code:
        out["errorCode"] = error_code
    if data is not None:
        out["data"] = data
    return out


def _scrub_secret_tokens(text: str, secret_tokens: set[str] | tuple[str, ...]) -> str:
    cleaned = str(text or "")
    for tok in secret_tokens:
        if tok and tok in cleaned:
            cleaned = cleaned.replace(tok, "")
    return cleaned


def _sanitize_event_payload(value: Any, secret_tokens: set[str] | None = None) -> Any:
    """Recursively strip undo tokens and raw file bodies from public event payloads."""
    tokens = secret_tokens if secret_tokens is not None else set()
    if isinstance(value, dict):
        tok = value.get("undoToken")
        if isinstance(tok, str) and tok:
            tokens.add(tok)
        out: dict[str, Any] = {}
        for k, v in value.items():
            if k in _SENSITIVE_EVENT_KEYS:
                continue
            out[k] = _sanitize_event_payload(v, tokens)
        if "undoToken" in value and "undoable" not in out:
            out["undoable"] = bool(value.get("undoToken"))
        return out
    if isinstance(value, list):
        return [_sanitize_event_payload(item, tokens) for item in value]
    if isinstance(value, str) and tokens:
        return _scrub_secret_tokens(value, tokens)
    return value


def _parse_json_dict(raw: Any) -> tuple[dict[str, Any] | None, str]:
    """Decode a JSON object column strictly. Returns (dict_or_none, status).

    Status is one of: 'ok', 'empty', 'corrupted'.
    """
    if raw is None:
        return None, "empty"
    if isinstance(raw, dict):
        return raw, "ok"
    if not isinstance(raw, str):
        return None, "corrupted"
    if not raw.strip():
        return None, "empty"
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None, "corrupted"
    if not isinstance(parsed, dict):
        return None, "corrupted"
    return parsed, "ok"


def _parse_event_cursor(args: dict[str, Any]) -> tuple[str | None, int | None, str | None]:
    """Parse cursor/afterSeq/beforeSeq/tail into (direction, seq_bound, error)."""
    has_after = args.get("afterSeq") is not None
    has_before = args.get("beforeSeq") is not None
    has_cursor = args.get("cursor") is not None and str(args.get("cursor")).strip() != ""
    if (has_after and has_before) or (has_cursor and (has_after or has_before)):
        return None, None, "Specify at most one of cursor, afterSeq, or beforeSeq"

    def _non_neg_int(val: Any, label: str, *, min_val: int = 0) -> tuple[int | None, str | None]:
        if isinstance(val, bool):
            return None, f"Invalid {label}"
        try:
            num = int(val)
        except (TypeError, ValueError):
            return None, f"Invalid {label}"
        if num < min_val:
            return None, f"Invalid {label}"
        return num, None

    if has_after:
        num, err = _non_neg_int(args.get("afterSeq"), "afterSeq", min_val=0)
        return ("forward", num, None) if not err else (None, None, err)
    if has_before:
        num, err = _non_neg_int(args.get("beforeSeq"), "beforeSeq", min_val=1)
        return ("backward", num, None) if not err else (None, None, err)
    if has_cursor:
        raw_c = args.get("cursor")
        if isinstance(raw_c, int) and not isinstance(raw_c, bool):
            if raw_c < 0:
                return None, None, "Invalid cursor"
            return "forward", raw_c, None
        s = str(raw_c).strip()
        if s.startswith("after:"):
            num, err = _non_neg_int(s[6:], "cursor", min_val=0)
            return ("forward", num, None) if not err else (None, None, err)
        if s.startswith("before:"):
            num, err = _non_neg_int(s[7:], "cursor", min_val=1)
            return ("backward", num, None) if not err else (None, None, err)
        num, err = _non_neg_int(s, "cursor", min_val=0)
        return ("forward", num, None) if not err else (None, None, err)
    tail_arg = args.get("tail", True)
    if isinstance(tail_arg, bool):
        tail = tail_arg
    else:
        tail = str(tail_arg).strip().lower() not in ("false", "0", "no")
    return ("tail" if tail else "forward", None if tail else 0, None)


def _sqlite_row_value(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key] if key in row.keys() else default
    except Exception:
        return default


def _collect_undo_outcomes(conn: sqlite3.Connection, session_id: str, project_id: str) -> dict[str, dict[str, Any]]:
    """Map referenced operationId -> most recent undo outcome/conflict diagnostics in the same scope."""
    outcomes: dict[str, dict[str, Any]] = {}
    rows = conn.execute(
        "SELECT op.id, op.run, op.state, op.result, op.sequence, r.updated "
        "FROM agent_operations op "
        "JOIN agent_runs r ON r.run = op.run "
        "WHERE r.session=? AND r.project=? AND op.tool='operation.undo' "
        "ORDER BY r.updated DESC, op.sequence DESC, op.rowid DESC "
        "LIMIT 100",
        (session_id, project_id),
    ).fetchall()
    for row in rows:
        res, status = _parse_json_dict(_sqlite_row_value(row, "result"))
        if status != "ok" or not isinstance(res, dict):
            continue
        cd = res.get("conflictDiagnostics") if isinstance(res.get("conflictDiagnostics"), dict) else None
        ref_op = str(
            (cd.get("operationId") if cd else None)
            or res.get("targetOperationId")
            or res.get("sourceOperationId")
            or res.get("operationId")
            or ""
        ).strip()
        if not ref_op or ref_op == str(_sqlite_row_value(row, "id") or ""):
            continue
        if ref_op in outcomes:
            continue
        op_state = str(_sqlite_row_value(row, "state") or "")
        info: dict[str, Any] = {"undoState": op_state, "undoRunId": str(_sqlite_row_value(row, "run") or "")}
        if op_state == "verified":
            info["alreadyUndone"] = True
            info["directUndoAvailable"] = False
            info["conflictReason"] = "already_undone"
            info["recoveryEligible"] = False
        elif cd is not None:
            info["alreadyUndone"] = False
            info["directUndoAvailable"] = (
                bool(cd["directUndoAvailable"]) if isinstance(cd.get("directUndoAvailable"), bool) else False
            )
            reason = cd.get("reason") or cd.get("cannotRecoverReason") or "undo_conflict"
            info["conflictReason"] = str(reason)[:80] if reason else None
            if isinstance(cd.get("partialRecoveryEligible"), bool):
                info["recoveryEligible"] = cd["partialRecoveryEligible"]
            elif isinstance(cd.get("recoveryEligible"), bool):
                info["recoveryEligible"] = cd["recoveryEligible"]
            else:
                info["recoveryEligible"] = None
        elif op_state in ("rejected", "blocked", "failed"):
            info["alreadyUndone"] = False
            info["directUndoAvailable"] = False
            reason = res.get("code") or res.get("errorCode") or res.get("status") or "undo_conflict"
            info["conflictReason"] = str(reason)[:80] if reason else "undo_conflict"
            info["recoveryEligible"] = None
        else:
            continue
        outcomes[ref_op] = info
    return outcomes


def _build_receipt_summary(
    *,
    run_id: str,
    run_state: str,
    receipt_state: str,
    outcome: str,
    op_rows: list[Any],
    undo_outcomes: dict[str, dict[str, Any]] | None = None,
    max_chars: int = _MAX_RECEIPT_SUMMARY_CHARS,
) -> dict[str, Any]:
    """Build a strictly bounded, token-free, content-free public receipt summary."""
    outcomes = undo_outcomes or {}
    secret_tokens: set[str] = set()
    parsed_ops: list[tuple[Any, dict[str, Any]]] = []
    for row in op_rows:
        res, status = _parse_json_dict(_sqlite_row_value(row, "result"))
        res_dict = res if (status == "ok" and isinstance(res, dict)) else {}
        tok = res_dict.get("undoToken")
        if isinstance(tok, str) and tok:
            secret_tokens.add(tok)
        parsed_ops.append((row, res_dict))

    ops_public: list[dict[str, Any]] = []
    writes_count = 0
    verified_writes_count = 0
    undo_requested_count = 0
    undoable_count = 0
    currently_undoable_count = 0

    for row, res in parsed_ops:
        op_id = str(_sqlite_row_value(row, "id") or _sqlite_row_value(row, "operationId") or "")
        tool = str(_sqlite_row_value(row, "tool") or "")
        op_state = str(_sqlite_row_value(row, "state") or "")
        has_token = bool(res.get("undoToken"))
        is_undo_op = tool == "operation.undo"
        if is_undo_op:
            undo_requested_count += 1
        if "mutated" in res and isinstance(res.get("mutated"), bool):
            mutated = res["mutated"]
        else:
            mutated = bool((not is_undo_op) and op_state in ("verified", "partial", "undone"))
        if not is_undo_op and mutated:
            writes_count += 1
            if op_state == "verified":
                verified_writes_count += 1

        later_undo = outcomes.get(op_id)
        cd = res.get("conflictDiagnostics") if isinstance(res.get("conflictDiagnostics"), dict) else None
        raw_undoable = bool(
            has_token
            and op_state in ("verified", "partial")
            and not is_undo_op
            and run_state != "undone"
        )
        undoable = raw_undoable
        direct_undo_available = raw_undoable
        conflict_reason: str | None = None
        recovery_eligible: bool | None = False

        if op_state == "undone" or run_state == "undone":
            undoable = False
            direct_undo_available = False
            conflict_reason = "already_undone"
            recovery_eligible = False
        elif cd is not None:
            direct_undo_available = (
                bool(cd["directUndoAvailable"]) if isinstance(cd.get("directUndoAvailable"), bool) else False
            )
            reason = cd.get("reason") or cd.get("cannotRecoverReason")
            conflict_reason = str(reason)[:80] if reason else None
            if isinstance(cd.get("partialRecoveryEligible"), bool):
                recovery_eligible = cd["partialRecoveryEligible"]
            elif isinstance(cd.get("recoveryEligible"), bool):
                recovery_eligible = cd["recoveryEligible"]
            else:
                recovery_eligible = None
        elif later_undo is not None:
            if later_undo.get("alreadyUndone"):
                undoable = False
                direct_undo_available = False
                conflict_reason = "already_undone"
                recovery_eligible = False
            else:
                direct_undo_available = bool(later_undo.get("directUndoAvailable", False))
                conflict_reason = later_undo.get("conflictReason")
                recovery_eligible = later_undo.get("recoveryEligible")
        elif is_undo_op:
            undoable = False
            direct_undo_available = False
            if op_state in ("rejected", "blocked", "failed"):
                reason = res.get("code") or res.get("errorCode") or res.get("status")
                conflict_reason = str(reason)[:80] if reason else None
                recovery_eligible = None
        elif not undoable:
            recovery_eligible = False

        if undoable:
            undoable_count += 1
        if direct_undo_available:
            currently_undoable_count += 1

        target_raw = str(res.get("target") or res.get("path") or "").strip()
        target_clean = " ".join(_scrub_secret_tokens(target_raw, secret_tokens).split())[:160]
        changed_raw = res.get("changedLines")
        changed_clean: str | None = None
        if isinstance(changed_raw, str) and changed_raw.strip():
            changed_clean = " ".join(_scrub_secret_tokens(changed_raw, secret_tokens).split())[:120] or None
        version_raw = res.get("version") or res.get("versionAfter")
        version_after = str(version_raw)[:96] if isinstance(version_raw, str) and version_raw else None
        if conflict_reason:
            conflict_reason = _scrub_secret_tokens(conflict_reason, secret_tokens)[:80] or None

        ops_public.append(
            {
                "operationId": op_id,
                "tool": tool,
                "target": target_clean,
                "status": op_state,
                "verified": op_state == "verified",
                "mutated": mutated,
                "versionAfter": version_after,
                "changedLines": changed_clean,
                "undoable": undoable,
                "directUndoAvailable": direct_undo_available,
                "conflictReason": conflict_reason,
                "recoveryEligible": recovery_eligible,
            }
        )

    summary: dict[str, Any] = {
        "runId": run_id,
        "state": run_state,
        "receiptState": receipt_state,
        "outcome": _scrub_secret_tokens(outcome, secret_tokens)[:64] if outcome else run_state,
        "operationsCount": len(parsed_ops),
        "writesCount": writes_count,
        "verifiedWritesCount": verified_writes_count,
        "undoRequestedCount": undo_requested_count,
        "undoableCount": undoable_count,
        "currentlyUndoableCount": currently_undoable_count,
        "operations": ops_public,
    }

    def _encoded_len() -> int:
        return len(json.dumps(summary, ensure_ascii=False))

    if _encoded_len() > max_chars:
        for item in ops_public:
            if item.get("changedLines"):
                item["changedLines"] = item["changedLines"][:48]
            if item.get("target"):
                item["target"] = item["target"][:80]
    omitted = 0
    while ops_public and _encoded_len() > max_chars:
        ops_public.pop()
        omitted += 1
        summary["operationsTruncated"] = True
        summary["operationsOmittedCount"] = omitted
    return summary


def _query_scoped_run_row(
    conn: sqlite3.Connection,
    session_id: str,
    project_id: str,
    run_id: str,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT rowid, run, session, project, state, updated, response "
        "FROM agent_runs WHERE run=? AND session=? AND project=? LIMIT 1",
        (run_id, session_id, project_id),
    ).fetchone()
    return dict(row) if row else None


def _query_last_finished_run(
    conn: sqlite3.Connection,
    session_id: str,
    project_id: str,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT rowid, run, session, project, state, updated, response "
        "FROM agent_runs "
        "WHERE session=? AND project=? AND state!='running' "
        "ORDER BY updated DESC, rowid DESC LIMIT 1",
        (session_id, project_id),
    ).fetchone()
    if not row:
        return None
    rid = str(row["run"] or "")
    writes_row = conn.execute(
        "SELECT COUNT(*) FROM agent_operations "
        "WHERE run=? AND tool!='operation.undo' AND state IN ('verified','partial','undone')",
        (rid,),
    ).fetchone()
    writes_count = int(writes_row[0]) if writes_row else 0
    return {
        "runId": rid,
        "state": str(row["state"] or ""),
        "finishedAt": row["updated"],
        "writesCount": writes_count,
    }


def _query_current_running_run_id(
    conn: sqlite3.Connection,
    session_id: str,
    project_id: str,
    ctx_run_id: str,
) -> str | None:
    if ctx_run_id and _ID_RE.fullmatch(ctx_run_id):
        row = conn.execute(
            "SELECT run FROM agent_runs WHERE run=? AND session=? AND project=? AND state='running' LIMIT 1",
            (ctx_run_id, session_id, project_id),
        ).fetchone()
        if row:
            return str(row["run"])
    row = conn.execute(
        "SELECT run FROM agent_runs WHERE session=? AND project=? AND state='running' "
        "ORDER BY updated DESC, rowid DESC LIMIT 1",
        (session_id, project_id),
    ).fetchone()
    return str(row["run"]) if row else None


def _real_sqlite_conn(journal: Any):
    """Return a context manager yielding a real sqlite3.Connection, or None for duck-typed test doubles."""
    connect_fn = getattr(journal, "connect", None)
    if not callable(connect_fn):
        return None
    return connect_fn()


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


def _camera_hash(cam: Any) -> str | None:
    norm, missing = _inspect_camera_for_compare(cam)
    if norm is None or missing:
        return None
    canonical = json.dumps(norm, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _compare_evidence_sync(
    ev_dir: Path,
    project_id: str,
    session_id: str,
    before_id: str,
    after_id: str,
    *,
    current_generation: Any = None,
    current_studio_id: Any = None,
    current_scene_identity_key: Any = None,
) -> dict[str, Any]:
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
    before_sha = compute_image_sha256(before_bytes)
    after_sha = compute_image_sha256(after_bytes)
    stored_b_sha = str(before_rec.get("sha256") or "").strip().lower()
    stored_a_sha = str(after_rec.get("sha256") or "").strip().lower()
    integrity_ok = (not stored_b_sha or stored_b_sha == before_sha) and (not stored_a_sha or stored_a_sha == after_sha)
    integrity_status = "matched" if integrity_ok else "corrupted"
    b_is_shot = before_rec.get("kind") == "screenshot"
    a_is_shot = after_rec.get("kind") == "screenshot"
    kind_ok = b_is_shot and a_is_shot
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
    time_ok = (
        isinstance(bt, (int, float))
        and isinstance(at, (int, float))
        and math.isfinite(float(bt))
        and math.isfinite(float(at))
    )
    time_delta = round(float(at) - float(bt), 6) if time_ok else None

    missing_fields: list[str] = []
    if not time_ok:
        if not (isinstance(bt, (int, float)) and math.isfinite(float(bt))):
            missing_fields.append("before.capturedAt")
        if not (isinstance(at, (int, float)) and math.isfinite(float(at))):
            missing_fields.append("after.capturedAt")

    b_studio = str(before_rec.get("studioId") or "").strip()
    a_studio = str(after_rec.get("studioId") or "").strip()
    if not b_studio:
        missing_fields.append("before.studioId")
    if not a_studio:
        missing_fields.append("after.studioId")
    if not b_studio or not a_studio:
        studio_status = "unknown"
    elif b_studio == a_studio:
        studio_status = "matched"
    else:
        studio_status = "mismatched"

    b_scene = str(before_rec.get("sceneIdentityKey") or "").strip()
    a_scene = str(after_rec.get("sceneIdentityKey") or "").strip()
    if not b_scene:
        missing_fields.append("before.sceneIdentityKey")
    if not a_scene:
        missing_fields.append("after.sceneIdentityKey")
    if not b_scene or not a_scene:
        scene_status = "unknown"
    elif b_scene == a_scene:
        scene_status = "matched"
    else:
        scene_status = "mismatched"

    b_gen = before_rec.get("generation")
    a_gen = after_rec.get("generation")
    b_gen_ok = type(b_gen) is int
    a_gen_ok = type(a_gen) is int
    if not b_gen_ok:
        missing_fields.append("before.generation")
    if not a_gen_ok:
        missing_fields.append("after.generation")
    if not b_gen_ok or not a_gen_ok:
        gen_status = "unknown"
    elif b_gen == a_gen:
        gen_status = "matched"
    else:
        gen_status = "mismatched"

    b_cam = before_rec.get("camera")
    a_cam = after_rec.get("camera")
    b_cam_measured = before_rec.get("cameraMeasured", True) is not False
    a_cam_measured = after_rec.get("cameraMeasured", True) is not False
    norm_b, b_cam_missing = _inspect_camera_for_compare(b_cam) if b_cam_measured else (None, ["camera"])
    norm_a, a_cam_missing = _inspect_camera_for_compare(a_cam) if a_cam_measured else (None, ["camera"])
    for mf in b_cam_missing:
        missing_fields.append(f"before.{mf}")
    for mf in a_cam_missing:
        missing_fields.append(f"after.{mf}")
    has_b_cam = norm_b is not None
    has_a_cam = norm_a is not None
    if norm_b is not None and norm_a is not None:
        from ...engines.viewport_stream import cameras_drifted

        camera_status = "mismatched" if cameras_drifted(norm_b, norm_a) else "matched"
    else:
        camera_status = "unknown"

    if not (isinstance(bw, int) and bw > 0 and isinstance(bh, int) and bh > 0):
        missing_fields.append("before.dimensions")
    if not (isinstance(aw, int) and aw > 0 and isinstance(ah, int) and ah > 0):
        missing_fields.append("after.dimensions")
    if not dims_known:
        dims_status = "unknown"
    elif same_dims:
        dims_status = "matched"
    else:
        dims_status = "mismatched"

    studio_match = studio_status == "matched"
    scene_match = scene_status == "matched"
    gen_match = gen_status == "matched"
    camera_match = camera_status == "matched"

    b_fid = before_rec.get("frameId")
    a_fid = after_rec.get("frameId")
    b_seq = before_rec.get("sourceSequence")
    a_seq = after_rec.get("sourceSequence")

    same_evidence = before_id == after_id
    same_frame_id = bool(
        b_fid is not None
        and a_fid is not None
        and b_fid == a_fid
        and studio_status != "mismatched"
        and scene_status != "mismatched"
        and gen_status != "mismatched"
    )
    same_seq = bool(
        type(b_seq) is int
        and type(a_seq) is int
        and b_seq == a_seq
        and studio_status != "mismatched"
        and scene_status != "mismatched"
        and gen_status != "mismatched"
    )
    same_instant_dup = bool(
        not changed
        and time_delta == 0.0
        and (b_fid is None or a_fid is None)
        and studio_status != "mismatched"
        and scene_status != "mismatched"
        and gen_status != "mismatched"
    )
    same_frame = bool(same_evidence or same_frame_id or same_seq or same_instant_dup)

    older_frame_id = type(b_fid) is int and type(a_fid) is int and a_fid < b_fid
    older_seq = type(b_seq) is int and type(a_seq) is int and a_seq < b_seq
    is_older_frame = bool(not same_frame and (older_frame_id or older_seq))

    if same_frame:
        frame_status = "same_frame"
    elif is_older_frame:
        frame_status = "older_frame"
    elif (
        (b_fid is not None and a_fid is not None and a_fid != b_fid)
        or (type(b_seq) is int and type(a_seq) is int and a_seq > b_seq)
    ):
        frame_status = "new_frame"
    else:
        frame_status = "unknown"

    if same_frame:
        temporal_status = "same_frame"
    elif is_older_frame:
        temporal_status = "non_monotonic"
    elif time_delta is None:
        temporal_status = "unknown"
    elif time_delta < 0.0:
        temporal_status = "non_monotonic"
    else:
        temporal_status = "monotonic"

    stale_after_reason: str | None = None
    if current_studio_id is not None:
        cur_sid = str(current_studio_id or "").strip()
        if cur_sid and a_studio != cur_sid:
            stale_after_reason = "stale_after_studio"
    if stale_after_reason is None and current_scene_identity_key is not None:
        cur_scene = str(current_scene_identity_key or "").strip()
        if cur_scene and a_scene != cur_scene:
            stale_after_reason = "stale_after_scene"
    if stale_after_reason is None and current_generation is not None:
        if type(current_generation) is int and a_gen != current_generation:
            stale_after_reason = "stale_after_generation"

    reasons: list[str] = []
    if not integrity_ok:
        reasons.append("evidence_digest_mismatch")
    if not kind_ok:
        reasons.append("not_screenshot")
    if stale_after_reason is not None:
        reasons.append(stale_after_reason)
    if studio_status == "mismatched":
        reasons.append("studio_mismatch")
    if scene_status == "mismatched":
        reasons.append("scene_mismatch")
    if gen_status == "mismatched":
        reasons.append("generation_mismatch")
    if camera_status == "mismatched":
        reasons.append("camera_mismatch")
    if dims_status == "mismatched":
        reasons.append("dimensions_mismatch")
    if same_frame:
        reasons.append("same_frame")
    if is_older_frame:
        reasons.append("older_frame")
    if temporal_status == "non_monotonic" and not is_older_frame:
        reasons.append("non_monotonic_time")
    if studio_status == "unknown":
        reasons.append("studio_metadata_missing")
    if scene_status == "unknown":
        reasons.append("scene_metadata_missing")
    if gen_status == "unknown":
        reasons.append("generation_metadata_missing")
    if camera_status == "unknown":
        reasons.append("camera_metadata_missing")
    if dims_status == "unknown":
        reasons.append("dimensions_unknown")
    if temporal_status == "unknown":
        reasons.append("timestamp_metadata_missing")

    has_hard_mismatch = any(
        (
            not integrity_ok,
            not kind_ok,
            stale_after_reason is not None,
            studio_status == "mismatched",
            scene_status == "mismatched",
            gen_status == "mismatched",
            camera_status == "mismatched",
            dims_status == "mismatched",
            same_frame,
            temporal_status == "non_monotonic",
        )
    )
    has_unknown = any(
        (
            studio_status == "unknown",
            scene_status == "unknown",
            gen_status == "unknown",
            camera_status == "unknown",
            dims_status == "unknown",
            temporal_status == "unknown",
        )
    )
    if has_hard_mismatch:
        comparability_status = "mismatched"
    elif has_unknown:
        comparability_status = "unknown"
    else:
        comparability_status = "matched"

    comp_reason = reasons[0] if reasons else "camera_matched"
    comparable = comparability_status == "matched"
    valid_as_visual_proof = bool(comparable and not same_frame and changed and dims_known and has_b_cam and has_a_cam)

    comp_note = "视角可比" if comparable else f"不可直接对比（{comp_reason}）"
    summary = (
        f"已对比证据 {before_id} 与 {after_id}："
        + ("内容已变化" if changed else "内容完全一致")
        + f"（字节差 {len(after_bytes) - len(before_bytes):+d}，{comp_note}）。"
    )
    b_integrity_ok = not stored_b_sha or stored_b_sha == before_sha
    a_integrity_ok = not stored_a_sha or stored_a_sha == after_sha
    b_url = (
        str(before_rec.get("imageUrl") or "").strip()
        or evidence_image_url(
            before_id,
            project_id=str(before_rec.get("projectId") or project_id or ""),
            session_id=str(before_rec.get("sessionId") or session_id or ""),
        )
        if (b_is_shot and b_integrity_ok and before_path.is_file())
        else None
    )
    a_url = (
        str(after_rec.get("imageUrl") or "").strip()
        or evidence_image_url(
            after_id,
            project_id=str(after_rec.get("projectId") or project_id or ""),
            session_id=str(after_rec.get("sessionId") or session_id or ""),
        )
        if (a_is_shot and a_integrity_ok and after_path.is_file())
        else None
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
                "frameId": b_fid,
                "sourceSequence": b_seq,
                "renderedFrameSeq": before_rec.get("renderedFrameSeq"),
                "generation": b_gen,
                "cameraMeasured": has_b_cam,
                "camera": b_cam,
                "cameraHash": _camera_hash(b_cam) if has_b_cam else None,
                "sha256": before_sha,
                "frameHash": before_rec.get("frameHash") or before_sha,
                "imageUrl": b_url or None,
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
                "frameId": a_fid,
                "sourceSequence": a_seq,
                "renderedFrameSeq": after_rec.get("renderedFrameSeq"),
                "generation": a_gen,
                "cameraMeasured": has_a_cam,
                "camera": a_cam,
                "cameraHash": _camera_hash(a_cam) if has_a_cam else None,
                "sha256": after_sha,
                "frameHash": after_rec.get("frameHash") or after_sha,
                "imageUrl": a_url or None,
            },
            "changed": changed,
            "identical": not changed,
            "bytesDelta": len(after_bytes) - len(before_bytes),
            "sameDimensions": same_dims,
            "studioMatch": studio_match,
            "sceneMatch": scene_match,
            "generationMatch": gen_match,
            "comparable": comparable,
            "validAsVisualProof": valid_as_visual_proof,
            "cameraMatch": camera_match,
            "integrityStatus": integrity_status,
            "studioStatus": studio_status,
            "sceneStatus": scene_status,
            "generationStatus": gen_status,
            "cameraStatus": camera_status,
            "dimensionsStatus": dims_status,
            "frameStatus": frame_status,
            "temporalStatus": temporal_status,
            "comparabilityStatus": comparability_status,
            "missingFields": missing_fields,
            "sameFrame": same_frame,
            "comparabilityReason": comp_reason,
            "comparabilityReasons": reasons,
            "timeDeltaSec": time_delta,
        },
        "summary": summary,
    }


def build_visual_comparison_receipt(
    ctx: dict[str, Any] | None,
    *,
    before_id: str | None = None,
    after_id: str | None = None,
    operation_id: str | None = None,
    compare_result: dict[str, Any] | None = None,
    before_image_url: str | None = None,
    after_image_url: str | None = None,
    diff_score: float | None = None,
) -> dict[str, Any] | None:
    """Build a frontend-aligned VisualComparisonMeta dict strictly from real evidence.compare data.

    Returns None when no valid comparison result or evidence pair is available.
    Never fabricates comparability=True or synthetic image URLs.
    """
    comp_data: dict[str, Any] | None = None
    if isinstance(compare_result, dict):
        if compare_result.get("ok") is False:
            return None
        if isinstance(compare_result.get("data"), dict):
            comp_data = compare_result["data"]
        elif "comparable" in compare_result:
            comp_data = compare_result
    elif before_id and after_id and isinstance(ctx, dict) and ctx.get("dataDir"):
        ev_dir = _evidence_dir(Path(ctx["dataDir"]), str(ctx.get("projectId") or ""))
        res = _compare_evidence_sync(
            ev_dir,
            str(ctx.get("projectId") or ""),
            str(ctx.get("sessionId") or ""),
            str(before_id).strip(),
            str(after_id).strip(),
            current_generation=ctx.get("streamGeneration"),
            current_studio_id=ctx.get("studioId"),
            current_scene_identity_key=ctx.get("sceneIdentityKey"),
        )
        if not res.get("ok") or not isinstance(res.get("data"), dict):
            return None
        comp_data = res["data"]

    if not isinstance(comp_data, dict):
        return None

    before_meta = comp_data.get("before") if isinstance(comp_data.get("before"), dict) else {}
    after_meta = comp_data.get("after") if isinstance(comp_data.get("after"), dict) else {}
    comparable = comp_data.get("comparable") is True
    reason = str(comp_data.get("comparabilityReason") or ("camera_matched" if comparable else "unknown"))
    reasons_raw = comp_data.get("comparabilityReasons")
    reasons = [str(r) for r in reasons_raw] if isinstance(reasons_raw, list) else [reason]

    eff_diff_score: float | None = None
    if isinstance(diff_score, (int, float)) and math.isfinite(float(diff_score)):
        eff_diff_score = float(diff_score)
    elif comp_data.get("identical") is True:
        eff_diff_score = 0.0

    b_ev_id = str(before_meta.get("evidenceId") or before_id or "").strip() or None
    a_ev_id = str(after_meta.get("evidenceId") or after_id or "").strip() or None
    op_id_clean = str(operation_id).strip() if operation_id else ""

    def _with_op_id(url: str | None) -> str | None:
        if not url:
            return None
        if (
            op_id_clean
            and url.startswith("/api/agent/runtime/evidence/")
            and "operation_id=" not in url
        ):
            sep = "&" if "?" in url else "?"
            return f"{url}{sep}operation_id={urllib.parse.quote(op_id_clean, safe='')}"
        return url

    def _verified_url(explicit: str | None, meta: dict[str, Any], ev_id: str | None) -> str | None:
        if explicit and str(explicit).strip():
            return _with_op_id(str(explicit).strip())
        meta_url = str(meta.get("imageUrl") or "").strip()
        if meta_url:
            return _with_op_id(meta_url)
        if (
            ev_id
            and isinstance(ctx, dict)
            and ctx.get("dataDir")
            and ctx.get("projectId")
            and ctx.get("sessionId")
            and comp_data.get("integrityStatus") != "corrupted"
        ):
            auth = resolve_authorized_evidence_image(
                Path(ctx["dataDir"]),
                ev_id,
                project_id=str(ctx["projectId"]),
                session_id=str(ctx["sessionId"]),
            )
            if auth.get("ok"):
                return evidence_image_url(
                    ev_id,
                    project_id=str(ctx["projectId"]),
                    session_id=str(ctx["sessionId"]),
                    operation_id=op_id_clean,
                )
        return None

    b_url = _verified_url(before_image_url, before_meta, b_ev_id)
    a_url = _verified_url(after_image_url, after_meta, a_ev_id)

    return {
        "operationId": str(operation_id).strip() if operation_id else None,
        "comparable": comparable,
        "validAsVisualProof": bool(comparable and comp_data.get("validAsVisualProof") is True),
        "reason": reason,
        "comparabilityReason": reason,
        "comparabilityReasons": reasons,
        "comparabilityStatus": str(comp_data.get("comparabilityStatus") or ("matched" if comparable else "unknown")),
        "beforeEvidenceId": b_ev_id,
        "afterEvidenceId": a_ev_id,
        "beforeImageUrl": b_url,
        "afterImageUrl": a_url,
        "beforeFrameId": before_meta.get("frameId"),
        "afterFrameId": after_meta.get("frameId"),
        "beforeGeneration": before_meta.get("generation"),
        "afterGeneration": after_meta.get("generation"),
        "beforeCameraHash": before_meta.get("cameraHash") or (_camera_hash(before_meta.get("camera")) if before_meta.get("camera") else None),
        "afterCameraHash": after_meta.get("cameraHash") or (_camera_hash(after_meta.get("camera")) if after_meta.get("camera") else None),
        "sameFrame": bool(comp_data.get("sameFrame", False)),
        "changed": bool(comp_data.get("changed", False)),
        "identical": bool(comp_data.get("identical", False)),
        "bytesDelta": comp_data.get("bytesDelta"),
        "timeDeltaSec": comp_data.get("timeDeltaSec"),
        "frameStatus": comp_data.get("frameStatus"),
        "temporalStatus": comp_data.get("temporalStatus"),
        "integrityStatus": comp_data.get("integrityStatus"),
        "missingFields": list(comp_data.get("missingFields") or []),
        "diffScore": eff_diff_score,
    }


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
        required_keys = {"beforeEvidenceId", "afterEvidenceId"}
        optional_keys = {"currentGeneration", "currentStudioId", "currentSceneIdentityKey"}
        if not required_keys <= set(args) or not set(args) <= (required_keys | optional_keys):
            return _fail("evidence.compare requires beforeEvidenceId and afterEvidenceId")
        before_id = str(args.get("beforeEvidenceId") or "").strip()
        after_id = str(args.get("afterEvidenceId") or "").strip()
        return _compare_evidence_sync(
            ev_dir,
            project_id,
            session_id,
            before_id,
            after_id,
            current_generation=args.get("currentGeneration"),
            current_studio_id=args.get("currentStudioId"),
            current_scene_identity_key=args.get("currentSceneIdentityKey"),
        )

    allowed_keys = {
        "evidenceId",
        "runId",
        "kind",
        "limit",
        "includeBase64",
        "attachImage",
        "visual",
        "mode",
        "rebind",
        "cursor",
        "afterSeq",
        "beforeSeq",
        "tail",
    }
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
                    sha256=rec.get("sha256") or compute_image_sha256(raw_bytes),
                    frameHash=rec.get("frameHash") or rec.get("sha256") or compute_image_sha256(raw_bytes),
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
            actual_sha = compute_image_sha256(raw)
            stored_sha = str(rec.get("sha256") or "").strip().lower()
            integrity_ok = (not stored_sha) or (stored_sha == actual_sha)
            payload["sha256"] = actual_sha
            payload["frameHash"] = rec.get("frameHash") or actual_sha
            payload["bytes"] = len(raw)
            payload["integrityOk"] = integrity_ok
            if not integrity_ok:
                payload["visualStatus"] = "image_unavailable"
                payload["visualEvaluated"] = False
                payload["unavailableReason"] = "digest_mismatch"
                if want_visual and mode != "summary":
                    payload["visualAttachmentRequested"] = True
            else:
                if args.get("includeBase64") and mode != "summary":
                    if len(raw) <= _MAX_BASE64_BYTES:
                        payload["base64"] = base64.b64encode(raw).decode("ascii")
                    else:
                        payload["base64Truncated"] = True
                if want_visual and mode != "summary":
                    payload["visualAttachmentRequested"] = True
                    payload["visualStatus"] = "ready_for_model"
                    payload["visualEvaluated"] = False
                    visual_attachment = {
                        "index": 0,
                        "evidenceId": payload.get("evidenceId") or ev_id,
                        "path": str(file_path),
                        "sha256": actual_sha,
                        "frameHash": payload["frameHash"],
                        "bytes": len(raw),
                        "mimeType": payload.get("mimeType") or "image/png",
                        "frameId": payload.get("frameId"),
                        "generation": payload.get("generation"),
                        "sourceSequence": payload.get("sourceSequence"),
                        "renderedFrameSeq": payload.get("renderedFrameSeq"),
                        "capturedAt": payload.get("capturedAt"),
                        "cameraMeasured": bool(payload.get("cameraMeasured", False)),
                        "alignment": payload.get("alignment") or "image_only",
                    }
        elif rec.get("kind") == "screenshot" and not file_exists:
            payload["visualStatus"] = "image_unavailable"
            payload["visualEvaluated"] = False
            payload["unavailableReason"] = "file_missing"
            if want_visual and mode != "summary":
                payload["visualAttachmentRequested"] = True
        elif rec.get("kind") == "report" and file_exists and mode != "summary":
            txt = file_path.read_text(encoding="utf-8", errors="replace")
            payload["truncated"] = len(txt) > _MAX_REPORT_CHARS
            payload["content"] = txt[:_MAX_REPORT_CHARS]
        elif want_visual and mode != "summary":
            payload["visualStatus"] = "no_image"
            payload["visualEvaluated"] = False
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
        ctx_run_id = str(ctx.get("runId") or "").strip()

        direction: str | None = None
        seq_bound: int | None = None
        if kind == "events":
            direction, seq_bound, cur_err = _parse_event_cursor(args)
            if cur_err:
                return _fail(cur_err)

        conn_cm = _real_sqlite_conn(journal)
        if conn_cm is not None:
            with conn_cm as conn:
                if isinstance(conn, sqlite3.Connection):
                    if run_id:
                        target_kind = "explicit"
                        target_rid = run_id
                    elif ctx_run_id:
                        target_kind = "current"
                        target_rid = ctx_run_id
                    else:
                        target_kind = "last_completed"
                        last_info = _query_last_finished_run(conn, session_id, project_id)
                        target_rid = str(last_info["runId"]) if last_info else ""

                    if not target_rid or not _ID_RE.fullmatch(target_rid):
                        return _fail(
                            _NON_EXISTENCE_RUN_ERROR,
                            _NON_EXISTENCE_RUN_SUMMARY,
                            error_code=_NON_EXISTENCE_RUN_ERROR,
                            data={"receiptState": "not_found", "runId": target_rid or None},
                        )

                    run_row = _query_scoped_run_row(conn, session_id, project_id, target_rid)
                    if not run_row:
                        return _fail(
                            _NON_EXISTENCE_RUN_ERROR,
                            _NON_EXISTENCE_RUN_SUMMARY,
                            error_code=_NON_EXISTENCE_RUN_ERROR,
                            data={"receiptState": "not_found_or_forbidden", "runId": target_rid},
                        )

                    run_state = str(run_row.get("state") or "")
                    if target_kind == "current" and run_state == "running":
                        target_kind = "current_in_progress"

                    if kind == "events":
                        total_row = conn.execute(
                            "SELECT COUNT(*) FROM agent_events WHERE run=?",
                            (target_rid,),
                        ).fetchone()
                        total_events = int(total_row[0]) if total_row else 0
                        fetch_cap = limit + 1
                        if direction == "tail":
                            raw_rows = conn.execute(
                                "SELECT seq, at, kind, data FROM agent_events "
                                "WHERE run=? ORDER BY seq DESC LIMIT ?",
                                (target_rid, fetch_cap),
                            ).fetchall()
                            has_more_dir = len(raw_rows) > limit
                            page_rows = list(reversed(raw_rows[:limit]))
                        elif direction == "backward":
                            raw_rows = conn.execute(
                                "SELECT seq, at, kind, data FROM agent_events "
                                "WHERE run=? AND seq<? ORDER BY seq DESC LIMIT ?",
                                (target_rid, seq_bound, fetch_cap),
                            ).fetchall()
                            has_more_dir = len(raw_rows) > limit
                            page_rows = list(reversed(raw_rows[:limit]))
                        else:
                            bound = seq_bound if seq_bound is not None else 0
                            raw_rows = conn.execute(
                                "SELECT seq, at, kind, data FROM agent_events "
                                "WHERE run=? AND seq>? ORDER BY seq ASC LIMIT ?",
                                (target_rid, bound, fetch_cap),
                            ).fetchall()
                            has_more_dir = len(raw_rows) > limit
                            page_rows = list(raw_rows[:limit])

                        page_start_seq = int(page_rows[0]["seq"]) if page_rows else None
                        page_end_seq = int(page_rows[-1]["seq"]) if page_rows else None
                        has_older = bool(
                            page_start_seq is not None
                            and conn.execute(
                                "SELECT 1 FROM agent_events WHERE run=? AND seq<? LIMIT 1",
                                (target_rid, page_start_seq),
                            ).fetchone()
                        )
                        has_newer = bool(
                            page_end_seq is not None
                            and conn.execute(
                                "SELECT 1 FROM agent_events WHERE run=? AND seq>? LIMIT 1",
                                (target_rid, page_end_seq),
                            ).fetchone()
                        )
                        prev_cursor = f"before:{page_start_seq}" if (has_older and page_start_seq is not None) else None
                        next_cursor = f"after:{page_end_seq}" if (has_newer and page_end_seq is not None) else None
                        truncated = total_events > len(page_rows)
                        events_out: list[dict[str, Any]] = []
                        for r in page_rows:
                            raw_data = r["data"]
                            ev_data, ev_status = _parse_json_dict(raw_data)
                            if ev_status == "ok":
                                safe_data: Any = _sanitize_event_payload(ev_data)
                            elif ev_status == "empty":
                                safe_data = {}
                            else:
                                try:
                                    parsed_any = json.loads(raw_data)
                                    safe_data = _sanitize_event_payload(parsed_any)
                                except Exception:
                                    safe_data = {"_corrupted": True}
                            events_out.append(
                                {
                                    "seq": int(r["seq"]),
                                    "at": r["at"],
                                    "kind": r["kind"],
                                    "data": safe_data,
                                }
                            )
                        return {
                            "ok": True,
                            "verified": True,
                            "mutated": False,
                            "data": {
                                "runId": target_rid,
                                "state": run_state,
                                "targetKind": target_kind,
                                "direction": direction,
                                "events": events_out,
                                "returnedCount": len(events_out),
                                "totalEvents": total_events,
                                "pageStartSeq": page_start_seq,
                                "pageEndSeq": page_end_seq,
                                "hasMore": has_more_dir,
                                "hasOlder": has_older,
                                "hasNewer": has_newer,
                                "truncated": truncated,
                                "prevCursor": prev_cursor,
                                "nextCursor": next_cursor,
                            },
                            "summary": f"已读取运行 {target_rid} 的 {len(events_out)}/{total_events} 条事件",
                        }

                    # kind == "receipt" (or explicit runId without kind)
                    op_rows = conn.execute(
                        "SELECT id, run, tool, state, result, sequence "
                        "FROM agent_operations WHERE run=? ORDER BY sequence DESC, rowid DESC",
                        (target_rid,),
                    ).fetchall()
                    undo_outcomes = _collect_undo_outcomes(conn, session_id, project_id)
                    resp_obj, resp_status = _parse_json_dict(run_row.get("response"))
                    outcome_raw = ""
                    if isinstance(resp_obj, dict):
                        outcome_raw = str(
                            resp_obj.get("conversationStatus")
                            or resp_obj.get("status")
                            or run_state
                            or ""
                        )
                    else:
                        outcome_raw = run_state

                    has_op_receipt = isinstance(resp_obj, dict) and bool(resp_obj.get("operationReceipt"))
                    has_workflow = isinstance(resp_obj, dict) and bool(resp_obj.get("workflow"))
                    has_meaningful_resp = isinstance(resp_obj, dict) and bool(
                        has_op_receipt
                        or has_workflow
                        or resp_obj.get("status")
                        or resp_obj.get("conversationStatus")
                        or resp_obj.get("reply")
                        or resp_obj.get("error")
                        or resp_obj.get("ok") is not None
                    )

                    if run_state == "running":
                        receipt_state = "in_progress"
                        verified = False
                        ok = True
                        status_label = "in_progress"
                        summary_text = f"运行 {target_rid} 尚未结束，暂无终态回执。"
                    elif resp_status == "corrupted":
                        receipt_state = "corrupted"
                        verified = False
                        ok = False
                        status_label = "corrupted"
                        summary_text = f"运行 {target_rid} 的回执 JSON 损坏，无法核验。"
                    elif resp_status == "empty" or (resp_status == "ok" and not has_meaningful_resp and not op_rows):
                        receipt_state = "not_found"
                        verified = False
                        ok = True
                        status_label = "not_found"
                        summary_text = f"运行 {target_rid} 缺少可用的终态回执数据。"
                    elif not op_rows and run_state == "completed":
                        receipt_state = "completed_read_only"
                        verified = True
                        ok = True
                        status_label = "completed_read_only"
                        summary_text = f"已读取只读运行 {target_rid} 的终态回执（0 次写入）。"
                    else:
                        receipt_state = "verified"
                        verified = True
                        ok = True
                        status_label = run_state or "verified"
                        summary_text = f"已读取运行 {target_rid} 的公开操作回执。"

                    receipt_summary = _build_receipt_summary(
                        run_id=target_rid,
                        run_state=run_state,
                        receipt_state=receipt_state,
                        outcome=outcome_raw,
                        op_rows=op_rows,
                        undo_outcomes=undo_outcomes,
                    )
                    data_payload: dict[str, Any] = {
                        "runId": target_rid,
                        "state": run_state,
                        "targetKind": target_kind,
                        "receiptState": receipt_state,
                        "outcome": receipt_summary["outcome"],
                        "responseDecoded": resp_status == "ok",
                        "hasOperationReceipt": has_op_receipt,
                        "hasWorkflow": has_workflow,
                        "writesCount": receipt_summary["writesCount"],
                        "operationsCount": receipt_summary["operationsCount"],
                        "verifiedWritesCount": receipt_summary["verifiedWritesCount"],
                        "undoRequestedCount": receipt_summary["undoRequestedCount"],
                        "undoableCount": receipt_summary["undoableCount"],
                        "currentlyUndoableCount": receipt_summary["currentlyUndoableCount"],
                        "receiptSummary": receipt_summary,
                    }
                    if not ok:
                        return _fail(
                            "receipt_corrupted",
                            summary_text,
                            error_code="receipt_corrupted",
                            status=status_label,
                            data=data_payload,
                        )
                    return {
                        "ok": True,
                        "verified": verified,
                        "mutated": False,
                        "status": status_label,
                        "data": data_payload,
                        "summary": summary_text,
                    }

        # Fallback path for duck-typed non-SQLite test doubles.
        target_rid = run_id or ctx_run_id
        if not target_rid:
            last = journal.last(session_id, project_id)
            if last:
                target_rid = str(last.get("run") or last.get("id") or "")
        if not target_rid or not _ID_RE.fullmatch(target_rid):
            return _fail(_NON_EXISTENCE_RUN_ERROR, _NON_EXISTENCE_RUN_SUMMARY, error_code=_NON_EXISTENCE_RUN_ERROR)
        try:
            run_rec = journal.lookup(session_id, project_id, target_rid)
        except ValueError:
            return _fail(_NON_EXISTENCE_RUN_ERROR, _NON_EXISTENCE_RUN_SUMMARY, error_code=_NON_EXISTENCE_RUN_ERROR)
        if not run_rec:
            return _fail(_NON_EXISTENCE_RUN_ERROR, _NON_EXISTENCE_RUN_SUMMARY, error_code=_NON_EXISTENCE_RUN_ERROR)
        run_state = str(run_rec.get("state") or "")
        raw_resp = run_rec["response"] if "response" in run_rec else run_rec.get("result")
        resp_obj, resp_status = _parse_json_dict(raw_resp)
        if kind == "events":
            evs = journal.events(target_rid) or []
            page = evs[-limit:] if direction == "tail" else evs[:limit]
            safe_page = [_sanitize_event_payload(ev) for ev in page]
            return {
                "ok": True,
                "verified": True,
                "mutated": False,
                "data": {
                    "runId": target_rid,
                    "state": run_state,
                    "events": safe_page,
                    "returnedCount": len(safe_page),
                    "totalEvents": len(evs),
                    "hasMore": len(evs) > len(safe_page),
                    "truncated": len(evs) > len(safe_page),
                },
                "summary": f"已读取运行 {target_rid} 的 {len(safe_page)} 条事件",
            }
        writes = journal.writes(target_rid) or []
        if run_state == "running":
            receipt_state, verified = "in_progress", False
        elif resp_status == "corrupted":
            receipt_state, verified = "corrupted", False
        elif resp_status == "empty" and not writes:
            receipt_state, verified = "not_found", False
        elif not writes and run_state == "completed":
            receipt_state, verified = "completed_read_only", True
        else:
            receipt_state, verified = "verified", True
        receipt_summary = _build_receipt_summary(
            run_id=target_rid,
            run_state=run_state,
            receipt_state=receipt_state,
            outcome=str((resp_obj or {}).get("status") or run_state),
            op_rows=writes,
        )
        return {
            "ok": receipt_state != "corrupted",
            "verified": verified,
            "mutated": False,
            "status": receipt_state,
            "data": {
                "runId": target_rid,
                "state": run_state,
                "receiptState": receipt_state,
                "writesCount": receipt_summary["writesCount"],
                "operationsCount": receipt_summary["operationsCount"],
                "verifiedWritesCount": receipt_summary["verifiedWritesCount"],
                "undoRequestedCount": receipt_summary["undoRequestedCount"],
                "currentlyUndoableCount": receipt_summary["currentlyUndoableCount"],
                "receiptSummary": receipt_summary,
            },
            "summary": f"已读取运行 {target_rid} 的操作回执",
        }

    # Default: list available evidence in current project/session
    items = _load_records(ev_dir, project_id, session_id, limit)
    last_run_summary: dict[str, Any] | None = None
    current_run_id: str | None = None
    journal = getattr(agent, "journal", None)
    if journal is not None:
        conn_cm = _real_sqlite_conn(journal)
        if conn_cm is not None:
            with conn_cm as conn:
                if isinstance(conn, sqlite3.Connection):
                    last_run_summary = _query_last_finished_run(conn, session_id, project_id)
                    current_run_id = _query_current_running_run_id(
                        conn, session_id, project_id, str(ctx.get("runId") or "").strip()
                    )
                else:
                    try:
                        last = journal.last(session_id, project_id)
                        if last:
                            last_run_summary = {
                                "runId": last.get("run") or last.get("id"),
                                "state": last.get("state"),
                            }
                    except Exception:
                        last_run_summary = None
        else:
            try:
                last = journal.last(session_id, project_id)
                if last:
                    last_run_summary = {
                        "runId": last.get("run") or last.get("id"),
                        "state": last.get("state"),
                    }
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
            "currentRunId": current_run_id,
        },
        "summary": f"已列出 {len(items)} 条可用证据",
    }
