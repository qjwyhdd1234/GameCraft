"""Per-target admission and readback after lost acknowledgements, scoped to a project."""
import os
from pathlib import Path

from .contracts import digest
from .authz import normalize_rel_path

FILES = {"project.create", "project.replace_file", "project.patch"}
READS = {"project.read", "project.read_range", "script.inspect"}


def resource_key(ctx, tool, args):
    if tool not in FILES | READS | {"script.sync"}:
        return None
    if tool.startswith("script."):
        if tool == "script.sync" and args.get("dryRun") is True:
            return None
        path = str(args.get("studioPath") or args.get("path") or "").strip()
        # Match the Studio bridge's splitPath: ignore empty segments and an
        # optional game prefix, but never fold instance-name case.
        segments = [part for part in path.split(".") if part]
        if segments and segments[0].lower() == "game":
            segments.pop(0)
        return digest(["studio", ctx["projectId"], ctx.get("studioId"), ctx.get("sceneIdentity"), segments])
    path = os.path.normcase(normalize_rel_path(args.get("path")))
    root = os.path.normcase(str(Path(ctx["root"]).resolve()))
    return digest(["file",ctx["projectId"],root,path])


def blocked(tool, target, effect):
    read = "script.inspect" if tool == "script.sync" else "project.read"
    return dict(ok=False,verified=False,mutated=False,status="conflict",target=target,effect=effect,
                code="WRITE_RECONCILIATION_REQUIRED",
                summary=f"同一目标有未确认写入，当前调用未执行。先用 {read} 重新读取目标，再根据实测版本决定。")


def observe(journal, resource, fence, tool, result, ctx):
    if not fence or not ctx["context_ok"]():
        return
    key, proof = fence
    data = result.get("data") or {}
    studio = tool == "script.inspect"
    missing = (result.get("code") or result.get("errorCode")) == "NOT_FOUND"
    if not missing and not (result.get("ok") and result.get("verified")):
        return
    actual = data.get("sourceHash") if studio else result.get("version")
    if not missing and not actual:
        return
    allow = True
    if studio and missing and proof.get("create"):
        observed = "missing"
    elif studio and (missing or not data.get("isEditMode") or not data.get("isScript")
                   or not data.get("instanceHandle")
                   or proof.get("handle") and proof["handle"] != data["instanceHandle"]):
        observed, allow = "identity_changed", False
    elif missing:
        observed = "missing"
    elif actual == proof.get("after"):
        observed = "intended"
    elif actual == proof.get("before"):
        observed = "previous"
    else:
        observed = "different"
    note = {"observed": observed, "priorWriteVerified": False}
    note["released"] = bool(allow and journal.release_fence(resource, key, note))
    result["reconciliation"] = note
    result["summary"] = str(result.get("summary") or "") + (
        "。已核对当前状态，历史写入结果仍未确认。请使用新版本，不要重放。" if note["released"]
        else "。尚未确认原目标身份，仍禁止重试。")
