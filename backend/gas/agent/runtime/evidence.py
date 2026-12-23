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
        '"limit?":20,"includeBase64?":false} read screenshots, operation receipts, or event logs '
        "scoped to the current project and session."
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


def _image_dimensions(raw: bytes) -> tuple[int | None, int | None, str]:
    if len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        w = int.from_bytes(raw[16:20], "big")
        h = int.from_bytes(raw[20:24], "big")
        return w, h, "image/png"
    if len(raw) >= 2 and raw[:2] == b"\xff\xd8":
        return None, None, "image/jpeg"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return None, None, "image/webp"
    return None, None, "application/octet-stream"


def save_screenshot_evidence(
    data_dir: Path,
    project_id: str,
    session_id: str,
    run_id: str,
    raw_bytes: bytes,
    *,
    studio_id: str = "",
    label: str = "",
    camera: dict[str, Any] | None = None,
    source: str = "studio_bridge",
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
    record: dict[str, Any] = {
        "evidenceId": ev_id,
        "kind": "screenshot",
        "projectId": str(project_id or ""),
        "sessionId": str(session_id or ""),
        "runId": str(run_id or ""),
        "studioId": str(studio_id or ""),
        "source": str(source or "studio_bridge"),
        "label": str(label or "")[:120],
        "path": str(img_path),
        "mimeType": mime,
        "bytes": len(raw_bytes),
        "width": w,
        "height": h,
        "camera": camera if isinstance(camera, dict) else None,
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
        same_dims = (bw == aw) and (bh == ah)
        bt, at = before_rec.get("capturedAt"), after_rec.get("capturedAt")
        time_delta = round(float(at) - float(bt), 3) if isinstance(bt, (int, float)) and isinstance(at, (int, float)) else None
        summary = (
            f"已对比证据 {before_id} 与 {after_id}："
            + ("内容已变化" if changed else "内容完全一致")
            + f"（字节差 {len(after_bytes) - len(before_bytes):+d}）。"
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
                    "bytes": len(before_bytes),
                    "width": bw,
                    "height": bh,
                    "mimeType": before_rec.get("mimeType"),
                    "capturedAt": bt,
                    "sha256": before_sha,
                },
                "after": {
                    "evidenceId": after_id,
                    "kind": after_rec.get("kind"),
                    "label": after_rec.get("label"),
                    "bytes": len(after_bytes),
                    "width": aw,
                    "height": ah,
                    "mimeType": after_rec.get("mimeType"),
                    "capturedAt": at,
                    "sha256": after_sha,
                },
                "changed": changed,
                "identical": not changed,
                "bytesDelta": len(after_bytes) - len(before_bytes),
                "sameDimensions": same_dims,
                "timeDeltaSec": time_delta,
            },
            "summary": summary,
        }

    allowed_keys = {"evidenceId", "runId", "kind", "limit", "includeBase64"}
    if not set(args) <= allowed_keys:
        return _fail(f"Unsupported arguments: {sorted(set(args) - allowed_keys)}")

    kind = str(args.get("kind") or "").strip().lower()
    ev_id = str(args.get("evidenceId") or "").strip()
    run_id = str(args.get("runId") or "").strip()
    include_b64 = bool(args.get("includeBase64", False))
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
        if rec.get("sessionId") and session_id and rec.get("sessionId") != session_id:
            return _fail("Evidence belongs to another session")

        payload = dict(rec)
        file_path = Path(str(rec.get("path") or ""))
        payload["exists"] = file_path.is_file()
        if rec.get("kind") == "screenshot":
            if include_b64 and file_path.is_file():
                raw = file_path.read_bytes()
                if len(raw) <= _MAX_BASE64_BYTES:
                    payload["base64"] = base64.b64encode(raw).decode("ascii")
                else:
                    payload["base64Truncated"] = True
        elif rec.get("kind") == "report" and file_path.is_file():
            txt = file_path.read_text(encoding="utf-8", errors="replace")
            payload["truncated"] = len(txt) > _MAX_REPORT_CHARS
            payload["content"] = txt[:_MAX_REPORT_CHARS]
        return {
            "ok": True,
            "verified": True,
            "mutated": False,
            "data": payload,
            "summary": f"已读取证据 {ev_id}",
        }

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
