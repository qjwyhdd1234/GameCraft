"""Safe, shell-free workspace ZIP archive tools (`archive.inspect`, `archive.extract`).

Uniform runtime tool contract (`TOOLS`, `SCHEMAS`, `DETAILED_SCHEMAS`,
`READS`, `LABELS`, `EFFECTS`, `invoke`). Uses Python's built-in `zipfile`
directly (zero shell/subprocess) with strict zip-slip, symlink, and zip-bomb
protections plus Windows GBK/CP437 Chinese filename decoding.
"""

from __future__ import annotations

import asyncio
import posixpath
import re
import zipfile
from pathlib import Path
from typing import Any

from .. import editor_tasks as tasks
from ..tools import _safe_project_path

SCHEMA_VERSION = "1.0"

MAX_INSPECT_ENTRIES = 500
DEFAULT_INSPECT_ENTRIES = 200
MAX_PREVIEW_CHARS = 64_000
DEFAULT_PREVIEW_CHARS = 16_000
MAX_PREVIEW_ENTRY_BYTES = 20 * 1024 * 1024
MAX_EXTRACT_FILES = 1000
DEFAULT_EXTRACT_FILES = 500
MAX_EXTRACT_SINGLE_BYTES = 50 * 1024 * 1024
MAX_EXTRACT_TOTAL_BYTES = 250 * 1024 * 1024

_INSPECT_ALLOWED = frozenset({"path", "previewFile", "maxEntries", "maxChars"})
_EXTRACT_ALLOWED = frozenset({"path", "destDir", "overwrite", "maxFiles"})
_DRIVE_PREFIX_RE = re.compile(r"^[a-zA-Z]:")

TOOLS: list[tuple[str, str]] = [
    (
        "archive.inspect",
        "{path:str,previewFile?:str,maxEntries?:int,maxChars?:int} "
        "read-only inspect a .zip archive inside projectRoot: list entries and optionally preview a UTF-8/GBK text file inside it",
    ),
    (
        "archive.extract",
        "{path:str,destDir?:str,overwrite?:bool,maxFiles?:int} "
        "safely extract a .zip archive into projectRoot (default attachments/<stem>), zero shell, zip-slip & zip-bomb guarded",
    ),
]

SCHEMAS: dict[str, str] = dict(TOOLS)
READS: frozenset[str] = frozenset({"archive.inspect"})
LABELS: dict[str, str] = {
    "archive.inspect": "查看工程内 ZIP 压缩包目录与内容预览",
    "archive.extract": "安全解压工程内 ZIP 压缩包到项目目录",
}
EFFECTS: dict[str, str] = {
    "archive.inspect": "read",
    "archive.extract": "create",
}

DETAILED_SCHEMAS: dict[str, dict[str, Any]] = {
    "archive.inspect": {
        "description": (
            "Read-only inspection of a .zip archive inside projectRoot. Lists entry paths, sizes, "
            "and optionally previews a text/markdown/json/code file inside the archive without extracting."
        ),
        "args": {
            "path": {"type": "string", "required": True},
            "previewFile": {"type": "string", "required": False},
            "maxEntries": {"type": "integer", "required": False, "min": 1, "max": MAX_INSPECT_ENTRIES, "default": DEFAULT_INSPECT_ENTRIES},
            "maxChars": {"type": "integer", "required": False, "min": 256, "max": MAX_PREVIEW_CHARS, "default": DEFAULT_PREVIEW_CHARS},
        },
        "example": {"path": "attachments/design_pack.zip"},
    },
    "archive.extract": {
        "description": (
            "Safely extract a .zip archive into a target directory inside projectRoot using Python's built-in zipfile "
            "(zero shell execution). Blocks path traversal (zip-slip), symlinks, >1000 files, >50MB single file, and >250MB total."
        ),
        "args": {
            "path": {"type": "string", "required": True},
            "destDir": {"type": "string", "required": False},
            "overwrite": {"type": "boolean", "required": False, "default": False},
            "maxFiles": {"type": "integer", "required": False, "min": 1, "max": MAX_EXTRACT_FILES, "default": DEFAULT_EXTRACT_FILES},
        },
        "example": {"path": "attachments/design_pack.zip", "destDir": "attachments/design_pack"},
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


def _ok(
    summary: str,
    data: dict[str, Any],
    *,
    mutated: bool = False,
    verified: bool = True,
    status: str = "verified",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": True,
        "verified": verified,
        "mutated": mutated,
        "status": status,
        "summary": summary,
        "data": data,
    }
    if extra:
        out.update(extra)
    return out


def _decode_zip_member_name(info: zipfile.ZipInfo) -> str:
    """Decode ZIP member filename, fixing Chinese GBK names packed without the UTF-8 flag."""
    raw = info.filename
    if info.flag_bits & 0x800:
        return raw
    try:
        raw_bytes = raw.encode("cp437")
    except UnicodeEncodeError:
        return raw
    for enc in ("utf-8", "gb18030", "gbk"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0o170000
    return mode == 0o120000


def _sanitize_member_relpath(decoded_name: str) -> str | None:
    """Return safe normalized POSIX relative path, or None if unsafe/traversal."""
    s = decoded_name.replace("\\", "/").strip()
    if not s or "\x00" in s:
        return None
    if s.startswith("/") or _DRIVE_PREFIX_RE.match(s):
        return None
    parts = [p for p in s.split("/") if p not in ("", ".")]
    if not parts:
        return None
    if any(p == ".." for p in parts):
        return None
    norm = posixpath.normpath("/".join(parts))
    if not norm or norm in (".", "..") or norm.startswith("../") or norm.startswith("/"):
        return None
    return norm


def _decode_text_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _check_commit_boundary(ctx: dict[str, Any], stage: str) -> dict[str, Any] | None:
    boundary_fn = ctx.get("_checkCommitBoundary")
    if callable(boundary_fn):
        verdict = boundary_fn()
        if isinstance(verdict, dict) and verdict.get("ok") is False:
            return _err(
                str(verdict.get("code") or "SCOPE_CHANGED"),
                str(verdict.get("error") or verdict.get("message") or "提交边界已变更。"),
                stage=stage,
            )
    ctx_ok = ctx.get("context_ok")
    if (callable(ctx_ok) and not ctx_ok()) or ctx_ok is False:
        return _err("SCOPE_CHANGED", "工程上下文已失效，已中止解压操作。", stage=stage)
    guard = tasks.check_task_guard(ctx, stage=stage, initial_steering_seq=ctx.get("_initialSteeringSeq"))
    if guard is not None:
        return _err(
            str(guard.get("code") or "USER_STEER_PENDING"),
            str(guard.get("summary") or "检测到新用户指令，已中止解压操作。"),
            stage=stage,
        )
    return None


def _inspect_zip_sync(
    root: Path,
    rel_path: str,
    *,
    preview_file: str = "",
    max_entries: int = DEFAULT_INSPECT_ENTRIES,
    max_chars: int = DEFAULT_PREVIEW_CHARS,
) -> dict[str, Any]:
    try:
        zip_path = _safe_project_path(root, rel_path)
    except PermissionError:
        return _err("PATH_OUT_OF_SCOPE", "压缩包路径超出当前工程目录。", stage="archive.inspect")
    if not zip_path.is_file():
        return _err("FILE_NOT_FOUND", f"找不到压缩包：{rel_path}", stage="archive.inspect")
    if not zipfile.is_zipfile(zip_path):
        return _err("INVALID_ARCHIVE", f"仅支持标准 .zip 压缩包：{zip_path.name}", stage="archive.inspect")

    entries: list[dict[str, Any]] = []
    skipped_unsafe = 0
    total_uncompressed = 0
    file_count = 0
    dir_count = 0
    preview_obj: dict[str, Any] | None = None
    want_preview = preview_file.strip().replace("\\", "/").lstrip("./")

    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        for info in infos:
            decoded = _decode_zip_member_name(info)
            is_dir = info.is_dir() or decoded.endswith("/")
            safe_rel = _sanitize_member_relpath(decoded)
            if safe_rel is None or _is_zip_symlink(info):
                skipped_unsafe += 1
                continue
            if is_dir:
                dir_count += 1
            else:
                file_count += 1
                total_uncompressed += max(0, int(info.file_size))

            if len(entries) < max_entries:
                entries.append(
                    {
                        "path": safe_rel,
                        "isDir": is_dir,
                        "bytes": int(info.file_size),
                        "compressedBytes": int(info.compress_size),
                        "ext": Path(safe_rel).suffix.lower() if not is_dir else "",
                    }
                )

            if want_preview and not is_dir and preview_obj is None:
                if safe_rel == want_preview or safe_rel.lower() == want_preview.lower():
                    if info.file_size > MAX_PREVIEW_ENTRY_BYTES:
                        preview_obj = {
                            "path": safe_rel,
                            "error": f"文件过大（{info.file_size} 字节），请先解包再分段读取。",
                        }
                    else:
                        with zf.open(info, "r") as fh:
                            raw = fh.read(MAX_PREVIEW_CHARS * 4 + 1)
                        text = _decode_text_bytes(raw)
                        truncated = len(text) > max_chars or len(raw) > MAX_PREVIEW_CHARS * 4
                        preview_obj = {
                            "path": safe_rel,
                            "bytes": int(info.file_size),
                            "truncated": truncated,
                            "content": text[:max_chars],
                        }

    root_resolved = root.resolve()
    rel_zip = zip_path.resolve().relative_to(root_resolved).as_posix()
    data: dict[str, Any] = {
        "archivePath": rel_zip,
        "fileCount": file_count,
        "dirCount": dir_count,
        "totalUncompressedBytes": total_uncompressed,
        "truncatedEntries": (file_count + dir_count) > len(entries),
        "skippedUnsafeEntries": skipped_unsafe,
        "entries": entries,
    }
    if want_preview:
        data["preview"] = preview_obj or {"path": want_preview, "error": "压缩包内未找到指定文件"}

    summary = f"已检查压缩包 {rel_zip}（{file_count} 个文件，共 {total_uncompressed} 字节）"
    if preview_obj and "content" in preview_obj:
        summary += f"，并预览了 {preview_obj['path']}"
    return _ok(summary, data, mutated=False, verified=True)


def _extract_zip_sync(
    root: Path, ctx: dict,
    rel_path: str,
    *,
    dest_dir: str = "",
    cancel,
    overwrite: bool = False,
    max_files: int = DEFAULT_EXTRACT_FILES,
) -> dict[str, Any]:
    try:
        zip_path = _safe_project_path(root, rel_path)
    except PermissionError:
        return _err("PATH_OUT_OF_SCOPE", "压缩包路径超出当前工程目录。", stage="archive.extract")
    if not zip_path.is_file():
        return _err("FILE_NOT_FOUND", f"找不到压缩包：{rel_path}", stage="archive.extract")
    if not zipfile.is_zipfile(zip_path):
        return _err("INVALID_ARCHIVE", f"仅支持标准 .zip 压缩包：{zip_path.name}", stage="archive.extract")

    default_dest = f"attachments/{zip_path.stem}"
    dest_rel_in = dest_dir.strip() or default_dest
    try:
        dest_root = _safe_project_path(root, dest_rel_in)
    except PermissionError:
        return _err("PATH_OUT_OF_SCOPE", "目标解压目录超出当前工程目录。", stage="archive.extract")

    import json
    import shutil
    import tempfile
    import uuid
    from . import archive_commit as ac

    root_resolved = root.resolve()
    dest_resolved = dest_root.resolve()
    if (Path(dest_rel_in).is_absolute() or ".." in Path(dest_rel_in).parts
            or root_resolved / dest_rel_in != dest_resolved):
        return _err("PATH_OUT_OF_SCOPE", "请指定工程内的普通目录。")
    extracted_files, skipped_existing, skipped_unsafe = [], [], []
    rows, seen = [], set()
    total_written = total_backup = 0
    token = uuid.uuid4().hex
    # Standalone inspection fixtures have no host journal.
    managed = bool(ctx.get("dataDir"))
    folder = ac.journal(ctx, token) if managed else Path(tempfile.mkdtemp())
    retain = False
    try:
        folder.mkdir(parents=True, exist_ok=not managed)
        with zipfile.ZipFile(zip_path) as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if len(infos) > max_files:
                return _err("ARCHIVE_LIMIT_EXCEEDED", "压缩包文件数量超过安全上限。")
            for info in infos:
                if cancel.is_set():
                    return _err("CANCELLED", "已取消解压。")
                rel = _sanitize_member_relpath(_decode_zip_member_name(info))
                if not rel or _is_zip_symlink(info):
                    skipped_unsafe.append(info.filename)
                    continue
                if rel.split("/")[0] == "__MACOSX" or Path(rel).name == ".DS_Store":
                    continue
                path = (dest_resolved / rel).relative_to(root_resolved).as_posix()
                target = ac.checked(root_resolved, path, ctx)
                if target == zip_path or target in seen or any(p in seen for p in target.parents):
                    raise PermissionError
                seen.add(target)
                if target.exists() and not overwrite:
                    skipped_existing.append(path)
                    continue
                total_written += info.file_size
                if info.file_size > MAX_EXTRACT_SINGLE_BYTES or total_written > MAX_EXTRACT_TOTAL_BYTES:
                    return _err("ARCHIVE_LIMIT_EXCEEDED", "解压体积超过安全上限。")
                slot = folder / str(len(rows))
                slot.mkdir()
                if target.exists():
                    original_size = target.stat().st_size
                    total_backup += original_size
                    if original_size > MAX_EXTRACT_SINGLE_BYTES or total_backup > MAX_EXTRACT_TOTAL_BYTES:
                        return _err("ARCHIVE_LIMIT_EXCEEDED", "原文件超过安全备份上限。")
                    shutil.copyfile(target, slot / "old")
                with zf.open(info) as src, (slot / "new").open("xb") as out:
                    shutil.copyfileobj(src, out, 1024 * 1024)
                if (slot / "new").stat().st_size != info.file_size:
                    raise ValueError
                rows.append(dict(path=path, id=slot.name, old=ac.stamp(slot / "old"), new=ac.stamp(slot / "new")))
                extracted_files.append(path)
        if any(p in seen for target in seen for p in target.parents):
            raise PermissionError
        if rows:
            manifest = dict(scope=ac.scope(ctx, root_resolved), files=rows)
            (folder / "manifest.json").write_text(json.dumps(manifest), "utf-8")
            error = ac.commit(root_resolved, ctx, folder, rows, cancel)
            retain = managed and (not error or error.get("mutated"))
            if error:
                return error
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile):
        return _err("EXTRACT_FAILED", "无法安全解压，请检查压缩包、目标冲突和文件锁定状态。")
    finally:
        if not retain:
            shutil.rmtree(folder, ignore_errors=True)

    verified_all = True
    written_file_count = len(rows)
    dest_rel = dest_resolved.relative_to(root_resolved).as_posix()
    rel_zip = zip_path.resolve().relative_to(root_resolved).as_posix()

    data = {
        "archivePath": rel_zip,
        "destDir": dest_rel,
        "extractedCount": written_file_count,
        "extractedFiles": extracted_files[:200],
        "extractedTruncated": len(extracted_files) > 200,
        "skippedExistingCount": len(skipped_existing),
        "skippedExisting": skipped_existing[:60],
        "skippedUnsafeCount": len(skipped_unsafe),
        "totalExtractedBytes": total_written,
    }
    mutated = written_file_count > 0
    summary = (
        f"已安全解压 {rel_zip} 到 {dest_rel}（写入 {written_file_count} 个文件，跳过已存在 {len(skipped_existing)} 个）"
        if mutated
        else f"压缩包 {rel_zip} 目标目录 {dest_rel} 下文件均已存在（跳过 {len(skipped_existing)} 个），无需重复写入"
    )
    return _ok(
        summary,
        data,
        mutated=mutated,
        verified=verified_all,
        status="verified" if (mutated and verified_all) else "no_change",
        extra={"paths": extracted_files[:200], "destDir": dest_rel,
               **({"undoToken": "archiveundo:" + token} if retain else {})},
    )


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    del agent
    if not isinstance(args, dict):
        return _err("INVALID_ARGUMENT", f"{name} 参数必须为对象。", stage=name)
    root_raw = ctx.get("root") or ctx.get("projectRoot")
    if not root_raw:
        return _err("NO_PROJECT", "当前未绑定工程目录。", stage=name)
    root = Path(str(root_raw))

    if name == "archive.inspect":
        unknown = set(args) - _INSPECT_ALLOWED
        if unknown:
            return _err("INVALID_ARGUMENT", f"archive.inspect 不支持参数：{', '.join(sorted(unknown))}", stage=name)
        rel_path = str(args.get("path") or "").strip()
        if not rel_path:
            return _err("INVALID_ARGUMENT", "archive.inspect 缺少必填参数 path。", stage=name)
        preview_file = str(args.get("previewFile") or "").strip()
        try:
            max_entries = max(1, min(MAX_INSPECT_ENTRIES, int(args.get("maxEntries", DEFAULT_INSPECT_ENTRIES))))
            max_chars = max(256, min(MAX_PREVIEW_CHARS, int(args.get("maxChars", DEFAULT_PREVIEW_CHARS))))
        except (TypeError, ValueError):
            return _err("INVALID_ARGUMENT", "maxEntries / maxChars 必须为整数。", stage=name)
        return await asyncio.to_thread(
            _inspect_zip_sync,
            root,
            rel_path,
            preview_file=preview_file,
            max_entries=max_entries,
            max_chars=max_chars,
        )

    if name == "archive.extract":
        unknown = set(args) - _EXTRACT_ALLOWED
        if unknown:
            return _err("INVALID_ARGUMENT", f"archive.extract 不支持参数：{', '.join(sorted(unknown))}", stage=name)
        if ctx.get("mode", "agent") != "agent" or ctx.get("previewOnly") is True:
            return _err("READ_ONLY_DENIED", "只读或预览模式下禁止解压写入文件，可先用 archive.inspect 预览。", stage=name)
        boundary_err = _check_commit_boundary(ctx, name)
        if boundary_err is not None:
            return boundary_err
        rel_path = str(args.get("path") or "").strip()
        if not rel_path:
            return _err("INVALID_ARGUMENT", "archive.extract 缺少必填参数 path。", stage=name)
        dest_dir = str(args.get("destDir") or "").strip()
        overwrite = args.get("overwrite", False)
        if type(overwrite) is not bool:
            return _err("INVALID_ARGUMENT", "overwrite 必须是布尔值。")
        try:
            max_files = max(1, min(MAX_EXTRACT_FILES, int(args.get("maxFiles", DEFAULT_EXTRACT_FILES))))
        except (TypeError, ValueError):
            return _err("INVALID_ARGUMENT", "maxFiles 必须为整数。", stage=name)
        from .archive_commit import settled
        return await settled(
            _extract_zip_sync,
            root, ctx,
            rel_path,
            dest_dir=dest_dir,
            overwrite=overwrite,
            max_files=max_files,
        )

    return _err("UNKNOWN_TOOL", f"未知归档工具：{name}", stage=name)
