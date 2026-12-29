"""Controlled procedural 2D/Web/Mini-Game SFX audio synthesis runtime tools.

Uniform runtime tool contract (`TOOLS`, `SCHEMAS`, `DETAILED_SCHEMAS`,
`READS`, `LABELS`, `EFFECTS`, `invoke`). Host-private undo: `sfx.undo` (`sfxundo:`).
"""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import json
import shutil
import uuid
from pathlib import Path
from typing import Any

from ...engines.sfx2d import (
    DEFAULT_SAMPLE_RATE,
    MAX_DURATION_SEC,
    MAX_VARIATIONS,
    MAX_VOICES,
    SCHEMA_VERSION,
    SfxAssetStore,
    VALID_WAVEFORMS,
    apply_sfx_patches,
    audit_wav_file,
    normalize_sfx_spec,
    render_sfx_wav_bytes,
    resolve_audio_budget,
)
from ...engines.sfx2d.synth import sanitize_slug
from .. import editor_tasks as tasks

_UNDO_PREFIX = "sfxundo:"
_FORBIDDEN_KEYS = frozenset({"code", "script", "python", "command", "shell", "eval", "exec"})
_QA_ALLOWED = frozenset({"path", "assetId"})
_GEN_ALLOWED = frozenset(
    {
        "title",
        "name",
        "sampleRate",
        "seed",
        "normalizePeak",
        "variations",
        "variationSpread",
        "voices",
        "exportDir",
        "assetId",
        "baseVersion",
        "voicePatches",
        "removeVoices",
        "addVoices",
    }
)

TOOLS: list[tuple[str, str]] = [
    (
        "sfx.capabilities",
        "{} read-only probe of local procedural WAV SFX synthesizer, waveforms, limits, and audio budget",
    ),
    (
        "sfx.qa",
        "{path?:str,assetId?:str} deterministic WAV integrity, loudness (dBFS), clipping, and silence QA",
    ),
    (
        "sfx.generate",
        "{title?:str,voices?:Voice[],sampleRate?:int,seed?:int,variations?:int,exportDir?:str,"
        "assetId?:str,baseVersion?:str,voicePatches?:Patch[],removeVoices?:(str|int)[],addVoices?:Voice[]} "
        "deterministic layered procedural SFX WAV generator with QA gate & CAS versioning",
    ),
]

SCHEMAS: dict[str, str] = dict(TOOLS)
READS: frozenset[str] = frozenset({"sfx.capabilities", "sfx.qa"})
LABELS: dict[str, str] = {
    "sfx.capabilities": "探测本地确定性音效合成引擎能力与预算",
    "sfx.qa": "执行 WAV 音频响度、削波与静音质量审计",
    "sfx.generate": "确定性合成并导出游戏 WAV 音效（含多变体与原位微调）",
}
EFFECTS: dict[str, str] = {
    "sfx.capabilities": "read",
    "sfx.qa": "read",
    "sfx.generate": "create",
}

DETAILED_SCHEMAS: dict[str, dict[str, Any]] = {
    "sfx.capabilities": {"description": "Probe procedural NumPy/WAV SFX synthesizer limits and active platform audio budget.", "args": {}},
    "sfx.qa": {
        "description": "Audit a project .wav file or managed SFX assetId for WAV integrity, silence, clipping, DC offset, loudness dBFS, and return in-place iteration metadata.",
        "args": {
            "path": {"type": "string", "required": False},
            "assetId": {"type": "string", "required": False},
        },
    },
    "sfx.generate": {
        "description": (
            "Deterministically synthesize layered 16-bit PCM WAV game sound effects (jump, coin, hit, laser, UI click, explosion). "
            "Pass full `voices` to create, OR `assetId` + `baseVersion` + `voicePatches`/`addVoices`/`removeVoices` for in-place iteration."
        ),
        "args": {
            "title": {"type": "string", "required": False},
            "sampleRate": {"type": "integer", "required": False, "default": DEFAULT_SAMPLE_RATE},
            "seed": {"type": "integer", "required": False, "default": 42},
            "variations": {"type": "integer", "required": False, "min": 1, "max": MAX_VARIATIONS, "default": 1},
            "variationSpread": {"type": "number", "required": False, "default": 0.05},
            "voices": {
                "type": "array",
                "required": False,
                "maxItems": MAX_VOICES,
                "description": (
                    "[{name, waveform:'sine'|'square'|'triangle'|'saw'|'noise', startHz, endHz?, startSec?, "
                    "durationSec, gain?, attackSec?, decaySec?, sustainLevel?, releaseSec?, duty?, vibratoHz?, vibratoDepthHz?, arpeggioHz?, lowpassHz?}]"
                ),
            },
            "exportDir": {"type": "string", "required": False},
            "assetId": {"type": "string", "required": False},
            "baseVersion": {"type": "string", "required": False},
            "voicePatches": {"type": "array", "required": False},
            "removeVoices": {"type": "array", "required": False},
            "addVoices": {"type": "array", "required": False},
        },
        "example": {
            "title": "CoinPickup",
            "variations": 2,
            "voices": [
                {
                    "name": "chime",
                    "waveform": "square",
                    "arpeggioHz": [987.77, 1318.51],
                    "durationSec": 0.22,
                    "gain": 0.8,
                    "attackSec": 0.005,
                    "decaySec": 0.06,
                    "sustainLevel": 0.4,
                    "releaseSec": 0.08,
                }
            ],
        },
    },
}


def _err(code: str, message: str, *, stage: str = "", data: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = dict(data or {})
    payload.setdefault("ok", False)
    payload.setdefault("code", code)
    payload.setdefault("errorCode", code)
    payload.setdefault("error", message)
    if stage:
        payload.setdefault("stage", stage)
    return {
        "ok": False,
        "verified": False,
        "mutated": False,
        "status": "rejected",
        "code": code,
        "errorCode": code,
        "error": message,
        "summary": message,
        "data": payload,
    }


def _ok(summary: str, data: dict[str, Any], *, mutated: bool = False, verified: bool = True, status: str = "verified", extra: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": True, "verified": verified, "mutated": mutated, "status": status, "summary": summary, "data": data}
    if extra:
        out.update(extra)
    return out


def _encode_undo_token(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return _UNDO_PREFIX + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_undo_token(token: Any) -> dict[str, Any]:
    if not isinstance(token, str) or not token.startswith(_UNDO_PREFIX):
        raise ValueError("无效的音效撤销凭据。")
    body = token[len(_UNDO_PREFIX) :]
    pad = "=" * ((4 - len(body) % 4) % 4)
    doc = json.loads(base64.urlsafe_b64decode((body + pad).encode("ascii")).decode("utf-8"))
    if not isinstance(doc, dict) or doc.get("kind") not in ("sfx_create", "sfx_iterate"):
        raise ValueError("不支持的音效撤销类型。")
    return doc


def _resolve_scope(ctx: dict[str, Any]) -> tuple[str, Path | None, dict[str, Any] | None]:
    pid = str(ctx.get("projectId") or "").strip()
    raw_root = ctx.get("projectRoot") or ctx.get("root")
    if not pid or not raw_root:
        return "", None, _err("SCOPE_CHANGED", "缺少当前工程 projectId 或 projectRoot。")
    return pid, Path(str(raw_root)).resolve(), None


def _store(ctx: dict[str, Any]) -> SfxAssetStore:
    if isinstance(ctx.get("sfxStore"), SfxAssetStore):
        return ctx["sfxStore"]
    raw_data = ctx.get("dataDir")
    if raw_data:
        return SfxAssetStore(Path(str(raw_data)).resolve())
    raw_root = ctx.get("projectRoot") or ctx.get("root")
    return SfxAssetStore(Path(str(raw_root)).resolve() / ".gamecraft")


def _resolve_safe_path(project_root: Path, rel_path: str) -> Path:
    rp = str(rel_path or "").strip()
    if not rp or "\x00" in rp:
        raise PermissionError("路径不能为空。")
    p = Path(rp)
    if p.is_absolute():
        raise PermissionError(f"禁止工程外绝对路径：{rp}")
    root_res = project_root.resolve()
    cand = (root_res / p).resolve()
    if not cand.is_relative_to(root_res):
        raise PermissionError(f"路径越界（超出工程根目录）：{rp}")
    return cand


def _check_commit_boundary(ctx: dict[str, Any], stage: str) -> dict[str, Any] | None:
    boundary_fn = ctx.get("_checkCommitBoundary")
    if callable(boundary_fn):
        verdict = boundary_fn()
        if isinstance(verdict, dict) and verdict.get("ok") is False:
            return _err(str(verdict.get("code") or "SCOPE_CHANGED"), str(verdict.get("error") or verdict.get("message") or "提交边界已变更。"), stage=stage)
    ctx_ok = ctx.get("context_ok")
    if (callable(ctx_ok) and not ctx_ok()) or ctx_ok is False:
        return _err("SCOPE_CHANGED", "当前工程上下文已失效，已放弃发布音效。", stage=stage)
    guard = tasks.check_task_guard(ctx, stage=stage, initial_steering_seq=ctx.get("_initialSteeringSeq"))
    if guard is not None:
        return _err(str(guard.get("code") or "USER_STEER_PENDING"), str(guard.get("summary") or "检测到新指令，已放弃发布音效。"), stage=stage)
    return None


def _verify_manifest_unmodified(project_root: Path, manifest: list[dict[str, Any]]) -> list[str]:
    bad: list[str] = []
    for entry in manifest:
        rel = str(entry.get("relPath") or "")
        exp = str(entry.get("sha256") or "")
        if not rel or not exp:
            continue
        try:
            fp = _resolve_safe_path(project_root, rel)
        except PermissionError:
            bad.append(rel)
            continue
        if not fp.is_file() or hashlib.sha256(fp.read_bytes()).hexdigest() != exp:
            bad.append(rel)
    return bad


def _handle_generate_sync(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(args, dict):
        return _err("INVALID_ARGUMENT", "sfx.generate 参数必须为对象。", stage="sfx.generate")
    forb = sorted(set(args.keys()) & _FORBIDDEN_KEYS)
    if forb:
        return _err("FORBIDDEN_ARGUMENT", f"禁止传入任意脚本/命令字段：{', '.join(forb)}", stage="sfx.generate")
    extra = sorted(set(args.keys()) - _GEN_ALLOWED)
    if extra:
        return _err("INVALID_ARGUMENT", f"sfx.generate 包含不支持的参数：{', '.join(extra)}", stage="sfx.generate")

    pid, proj_root, scope_err = _resolve_scope(ctx)
    if scope_err is not None or proj_root is None:
        return scope_err or _err("SCOPE_CHANGED", "缺少工程作用域。")

    if "_initialSteeringSeq" not in ctx:
        ctx["_initialSteeringSeq"] = tasks.read_steering_seq(ctx)
    berr = _check_commit_boundary(ctx, "sfx.generate")
    if berr is not None:
        return berr

    store = _store(ctx)
    req_aid = str(args.get("assetId") or "").strip()
    req_base_ver = str(args.get("baseVersion") or "").strip()
    prior_asset: dict[str, Any] | None = None
    prior_manifest: list[dict[str, Any]] | None = None

    if req_aid:
        if not req_base_ver:
            return _err("INVALID_ARGUMENT", "同资产原位微调必须提供 baseVersion。", stage="sfx.generate")
        prior_asset, denied = store.check_access(req_aid, pid)
        if denied is not None or prior_asset is None:
            return _err(str((denied or {}).get("code") or "ASSET_NOT_FOUND"), str((denied or {}).get("message") or "访问被拒"), stage="sfx.generate")
        if str(prior_asset.get("versionId") or "") != req_base_ver:
            return _err("VERSION_CONFLICT", f"音效版本已变化（当前 {prior_asset.get('versionId')}）。", stage="sfx.generate")
        prior_manifest = list(prior_asset.get("generatedArtifacts") or [])
        mod = _verify_manifest_unmodified(proj_root, prior_manifest)
        if mod:
            return _err("MANUAL_ARTIFACT_MODIFIED", f"检测到磁盘 WAV 已被人工修改（{', '.join(mod)}），已拒绝覆写。", stage="sfx.generate")
        patched, p_issues = apply_sfx_patches(prior_asset["spec"], args)
        if p_issues:
            return _err("INVALID_ARGUMENT", "; ".join(p_issues), stage="sfx.generate")
        spec_in = patched
    else:
        spec_in = dict(args)

    try:
        spec = normalize_sfx_spec(spec_in)
    except ValueError as exc:
        return _err("INVALID_ARGUMENT", str(exc), stage="sfx.generate")

    job_id = uuid.uuid4().hex[:10]
    asset_id = req_aid or f"sfx_{uuid.uuid4().hex[:10]}"
    next_rev = (int(prior_asset.get("revision") or 1) + 1) if prior_asset else 1
    version_id = f"sfxv_{next_rev}_{uuid.uuid4().hex[:6]}"
    slug = sanitize_slug(spec["title"], "sfx")

    if prior_asset and not args.get("exportDir"):
        export_dir_rel = str(prior_asset.get("exportDir") or "")
    elif args.get("exportDir"):
        export_dir_rel = str(args["exportDir"]).strip().replace("\\", "/").strip("/")
    else:
        ek = str(ctx.get("engineKind") or "web").strip().lower()
        export_dir_rel = f".gamecraft/assets/audio/{slug}_{job_id[:6]}" if ek == "roblox" else f"assets/audio/{slug}_{job_id[:6]}"

    try:
        export_dir = _resolve_safe_path(proj_root, export_dir_rel)
    except PermissionError as exc:
        return _err("PATH_OUT_OF_SCOPE", str(exc), stage="sfx.generate")

    tmp_dir = proj_root / ".gamecraft" / ".tmp" / f"sfx_{job_id}"
    snap_dir_rel = f".gamecraft/assets/sfx2d/{asset_id}/{version_id}"
    snap_dir = proj_root / snap_dir_rel
    try:
        tmp_dir.mkdir(parents=True, exist_ok=True)
        rendered = render_sfx_wav_bytes(spec)
        qa_reports: dict[str, Any] = {}
        wav_names: list[str] = []
        for fname, wav_bytes in rendered:
            fp = tmp_dir / fname
            fp.write_bytes(wav_bytes)
            qa = audit_wav_file(fp)
            qa_reports[fname] = qa
            if not qa["passed"]:
                return _err("QA_FAILED", f"音频 QA 未通过（{fname}）：{'; '.join(qa['errors'])}", stage="sfx.generate", data={"qa": qa_reports})
            wav_names.append(fname)
        (tmp_dir / "sfxspec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

        berr2 = _check_commit_boundary(ctx, "sfx.generate")
        if berr2 is not None:
            return berr2

        # Stage-to-publish copy with no-clobber check on fresh create
        staged_files = sorted([p for p in tmp_dir.iterdir() if p.is_file()], key=lambda p: p.name)
        if prior_manifest is None and export_dir.exists():
            for sf in staged_files:
                if (export_dir / sf.name).exists():
                    return _err("FILE_ALREADY_EXISTS", f"目标音频文件已存在，拒绝覆写：{export_dir_rel}/{sf.name}", stage="sfx.generate")

        snap_dir.mkdir(parents=True, exist_ok=True)
        export_dir.mkdir(parents=True, exist_ok=True)
        manifest: list[dict[str, Any]] = []
        new_rels: set[str] = set()
        total_bytes = 0
        for sf in staged_files:
            shutil.copy2(sf, snap_dir / sf.name)
            dest = export_dir / sf.name
            shutil.copy2(sf, dest)
            raw = dest.read_bytes()
            rel = dest.relative_to(proj_root).as_posix()
            new_rels.add(rel)
            total_bytes += len(raw)
            manifest.append({"relPath": rel, "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)})

        if prior_manifest:
            for old_e in prior_manifest:
                orel = str(old_e.get("relPath") or "")
                if orel and orel not in new_rels:
                    try:
                        oabs = _resolve_safe_path(proj_root, orel)
                        if oabs.is_file():
                            oabs.unlink(missing_ok=True)
                    except (PermissionError, OSError):
                        pass

        wav_rels = [f"{export_dir_rel}/{fn}" for fn in wav_names]
        qa_summary = {"passed": True, "files": qa_reports}
        if prior_asset is not None:
            upd = store.update_asset(
                asset_id,
                project_id=pid,
                expected_version_id=req_base_ver,
                title=spec["title"],
                spec=spec,
                export_dir=export_dir_rel,
                wav_paths=wav_rels,
                generated_artifacts=manifest,
                snapshot_dir=snap_dir_rel,
                qa_summary=qa_summary,
                version_id=version_id,
            )
            if not upd.get("ok"):
                return _err(str(upd.get("code") or "VERSION_CONFLICT"), str(upd.get("message") or "更新失败"), stage="sfx.generate")
            token = _encode_undo_token(
                {
                    "kind": "sfx_iterate",
                    "assetId": asset_id,
                    "projectId": pid,
                    "expectedCurrentVersionId": version_id,
                    "targetVersionId": req_base_ver,
                    "exportDir": export_dir_rel,
                    "generatedArtifacts": manifest,
                }
            )
            iterated = True
        else:
            store.create_asset(
                project_id=pid,
                title=spec["title"],
                spec=spec,
                export_dir=export_dir_rel,
                wav_paths=wav_rels,
                generated_artifacts=manifest,
                snapshot_dir=snap_dir_rel,
                qa_summary=qa_summary,
                asset_id=asset_id,
                version_id=version_id,
            )
            token = _encode_undo_token(
                {
                    "kind": "sfx_create",
                    "assetId": asset_id,
                    "projectId": pid,
                    "expectedVersionId": version_id,
                    "exportDir": export_dir_rel,
                    "generatedArtifacts": manifest,
                }
            )
            iterated = False

        budget = resolve_audio_budget(str(ctx.get("engineKind") or "web"), total_bytes=total_bytes)
        data = {
            "ok": True,
            "title": spec["title"],
            "assetId": asset_id,
            "versionId": version_id,
            **({"previousVersionId": req_base_ver} if iterated else {}),
            "iteratedInPlace": iterated,
            "canIterateInPlace": True,
            "voiceNames": [v["name"] for v in spec["voices"]],
            "exportDir": export_dir_rel,
            "wavPaths": wav_rels,
            "qa": qa_summary,
            "audioBudget": budget,
            "localSaved": True,
        }
        return _ok(
            f"已确定性合成音效「{spec['title']}」（{asset_id}，{len(wav_rels)} 个 WAV 变体，QA 通过）。",
            data,
            mutated=True,
            verified=True,
            extra={**data, "undoToken": token},
        )
    finally:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)


def _handle_undo_sync(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    pid, proj_root, scope_err = _resolve_scope(ctx)
    if scope_err is not None or proj_root is None:
        return scope_err or _err("SCOPE_CHANGED", "缺少工程作用域。")
    try:
        tok = _decode_undo_token(args.get("undoToken"))
    except Exception as exc:
        return _err("INVALID_UNDO_TOKEN", str(exc), stage="sfx.undo")
    if str(tok.get("projectId")) != pid:
        return _err("WRONG_PROJECT", "音效撤销凭据不属于当前工程。", stage="sfx.undo")

    store = _store(ctx)
    aid = str(tok["assetId"])
    manifest = list(tok.get("generatedArtifacts") or [])
    mod = _verify_manifest_unmodified(proj_root, manifest)
    if mod:
        return _err("MANUAL_ARTIFACT_MODIFIED", f"检测到磁盘音频已被人工修改（{', '.join(mod)}），已拒绝撤回并保留现场。", stage="sfx.undo")

    if tok["kind"] == "sfx_create":
        exp_dir = _resolve_safe_path(proj_root, str(tok["exportDir"]))
        tracked = {str(e["relPath"]) for e in manifest}
        if exp_dir.is_dir():
            extras = [p.relative_to(proj_root).as_posix() for p in exp_dir.rglob("*") if p.is_file() and p.relative_to(proj_root).as_posix() not in tracked]
            if extras:
                return _err("EXTRA_USER_FILES_PRESENT", f"导出目录存在用户新增文件（{', '.join(extras[:4])}），已拒绝删除。", stage="sfx.undo")
        arc = store.archive_asset(aid, project_id=pid, expected_version_id=str(tok["expectedVersionId"]))
        if not arc.get("ok"):
            return _err(str(arc.get("code") or "UNDO_CONFLICT"), str(arc.get("message") or "撤销失败"), stage="sfx.undo")
        deleted: list[str] = []
        for e in manifest:
            fp = _resolve_safe_path(proj_root, str(e["relPath"]))
            if fp.is_file():
                fp.unlink(missing_ok=True)
                deleted.append(str(e["relPath"]))
        if exp_dir.is_dir() and not any(exp_dir.iterdir()):
            exp_dir.rmdir()
        return _ok(
            f"已撤回新建音效资产 {aid}。",
            {"assetId": aid, "exportDir": str(tok["exportDir"]), "deletedFiles": deleted},
            mutated=True,
            verified=True,
        )

    rb = store.rollback_to_version(
        aid,
        project_id=pid,
        expected_current_version_id=str(tok["expectedCurrentVersionId"]),
        target_version_id=str(tok["targetVersionId"]),
    )
    if not rb.get("ok"):
        return _err(str(rb.get("code") or "UNDO_CONFLICT"), str(rb.get("message") or "回滚失败"), stage="sfx.undo")
    tstate = rb["restoredState"]
    snap_dir = _resolve_safe_path(proj_root, str(tstate["snapshotDir"]))
    exp_dir = _resolve_safe_path(proj_root, str(tstate["exportDir"]))
    exp_dir.mkdir(parents=True, exist_ok=True)
    restored_rels: set[str] = set()
    for e in tstate.get("generatedArtifacts") or []:
        rel = str(e["relPath"])
        restored_rels.add(rel)
        dest = _resolve_safe_path(proj_root, rel)
        shutil.copy2(snap_dir / dest.name, dest)
    for e in manifest:
        rel = str(e["relPath"])
        if rel not in restored_rels:
            fp = _resolve_safe_path(proj_root, rel)
            if fp.is_file():
                fp.unlink(missing_ok=True)
    return _ok(
        f"已将音效资产 {aid} 回滚至版本 {tok['targetVersionId']}。",
        {
            "assetId": aid,
            "exportDir": str(tstate.get("exportDir") or ""),
            "restoredFromVersionId": tok["targetVersionId"],
            "versionId": rb["versionId"],
            "restoredFiles": sorted(restored_rels),
        },
        mutated=True,
        verified=True,
    )


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if name == "sfx.capabilities":
        budget = resolve_audio_budget(str(ctx.get("engineKind") or "web"))
        data = {
            "ok": True,
            "installed": True,
            "schemaVersion": SCHEMA_VERSION,
            "waveforms": sorted(VALID_WAVEFORMS),
            "limits": {"maxVoices": MAX_VOICES, "maxVariations": MAX_VARIATIONS, "maxDurationSec": MAX_DURATION_SEC},
            "audioBudget": budget,
        }
        return _ok("本地确定性音效合成引擎就绪（NumPy + WAV，零外部依赖）。", data, mutated=False, verified=True, extra=data)

    if name == "sfx.qa":
        if not isinstance(args, dict) or (set(args.keys()) - _QA_ALLOWED):
            return _err("INVALID_ARGUMENT", "sfx.qa 仅支持 path 或 assetId 参数。", stage="sfx.qa")
        pid, proj_root, scope_err = _resolve_scope(ctx)
        if scope_err is not None or proj_root is None:
            return scope_err or _err("SCOPE_CHANGED", "缺少工程作用域。")
        raw_path = str(args.get("path") or "").strip()
        raw_aid = str(args.get("assetId") or "").strip()
        if not raw_path and not raw_aid:
            return _err("INVALID_ARGUMENT", "必须提供 path 或 assetId。", stage="sfx.qa")
        store = _store(ctx)
        asset_meta: dict[str, Any] | None = None
        targets: list[Path] = []
        if raw_aid:
            asset_meta, denied = store.check_access(raw_aid, pid)
            if denied is not None or asset_meta is None:
                return _err(str((denied or {}).get("code") or "ASSET_NOT_FOUND"), str((denied or {}).get("message") or "访问被拒"), stage="sfx.qa")
            for r in asset_meta.get("wavPaths") or []:
                targets.append(_resolve_safe_path(proj_root, str(r)))
        else:
            try:
                tp = _resolve_safe_path(proj_root, raw_path)
            except PermissionError as exc:
                return _err("PATH_OUT_OF_SCOPE", str(exc), stage="sfx.qa")
            if not tp.is_file():
                return _err("FILE_NOT_FOUND", f"未找到音频文件：{raw_path}", stage="sfx.qa")
            targets.append(tp)
            rel_norm = tp.relative_to(proj_root).as_posix()
            for cand in store.list_assets(project_id=pid):
                if rel_norm in (cand.get("wavPaths") or []):
                    asset_meta = cand
                    break

        reports = {tp.relative_to(proj_root).as_posix(): audit_wav_file(tp) for tp in targets}
        passed = all(r["passed"] for r in reports.values())
        data: dict[str, Any] = {"ok": passed, "passed": passed, "files": reports}
        if asset_meta is not None:
            data["assetId"] = asset_meta["assetId"]
            data["versionId"] = asset_meta["versionId"]
            data["canIterateInPlace"] = True
            data["voiceNames"] = [v["name"] for v in (asset_meta.get("spec") or {}).get("voices", [])]
        return _ok(f"WAV 音频 QA {'通过' if passed else '未通过'}（{len(reports)} 文件）。", data, mutated=False, verified=passed, status="verified" if passed else "qa_failed", extra=data)

    if name == "sfx.generate":
        return await asyncio.to_thread(_handle_generate_sync, args, ctx)

    if name == "sfx.undo":
        return await asyncio.to_thread(_handle_undo_sync, args, ctx)

    return _err("UNKNOWN_TOOL", f"未知音效工具：{name}", stage=name)
