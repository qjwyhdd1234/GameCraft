from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import uuid


def uid(prefix):
    return prefix + "_" + uuid.uuid4().hex


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False, sort_keys=True)


def digest(data):
    return hashlib.sha256(encode(data).encode()).hexdigest()


OUTCOMES = frozenset({"answer", "completed", "cannot_complete", "declined"})


def normalize_target(value: str) -> str:
    raw = str(value or "").strip().replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    return raw.lstrip("/")


def infer_operation_target(tool: str, args: dict | None = None, result: dict | None = None) -> str:
    args = args if isinstance(args, dict) else {}
    result = result if isinstance(result, dict) else {}
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    for src in (result, data, args):
        for key in (
            "studioPath",
            "localPath",
            "path",
            "root",
            "target",
            "fullName",
            "draftId",
            "modelId",
            "modelRootId",
            "editor",
            "objectId",
            "vfxId",
        ):
            val = src.get(key)
            if isinstance(val, str) and val.strip():
                return normalize_target(val)
    return ""


def infer_write_intent_digest(tool: str, args: dict | None = None) -> str:
    """Canonical digest of a write tool's modification intent (excluding target-selector wrapper keys)."""
    tool_key = str(tool or "").strip().lower()
    args = args if isinstance(args, dict) else {}
    if tool_key == "scene.patch":
        if "modelTransform" in args:
            return digest({"tool": tool_key, "kind": "modelTransform", "modelTransform": args.get("modelTransform")})
        changes = args.get("changes")
        if isinstance(changes, list):
            norm_changes = sorted(
                (
                    {
                        "id": c.get("id"),
                        "set": c.get("set"),
                        "detachSurfaceSnaps": bool(c.get("detachSurfaceSnaps")),
                    }
                    for c in changes
                    if isinstance(c, dict)
                ),
                key=lambda x: str(x.get("id") or ""),
            )
            return digest({"tool": tool_key, "kind": "changes", "changes": norm_changes})
    stripped = {k: v for k, v in args.items() if k not in ("modelId", "targetRef")}
    return digest({"tool": tool_key, "args": stripped})


def infer_read_query_key(
    tool: str,
    args: dict | None = None,
    ctx: dict | None = None,
    result: dict | None = None,
) -> str:
    """Build a stable read-query identity (tool + project + studio + exact-case scope/target) for precise failure clearing."""
    tool_key = str(tool or "").strip().lower()
    args = args if isinstance(args, dict) else {}
    ctx = ctx if isinstance(ctx, dict) else {}
    result = result if isinstance(result, dict) else {}
    project_id = str(ctx.get("projectId") or "").strip()
    studio_id = str(ctx.get("studioId") or "").strip()

    if tool_key == "scene.overview":
        root = normalize_target(args.get("root") or "Workspace") or "Workspace"
        scope = f"root:{root}"
    elif tool_key == "scene.inspect":
        view = str(args.get("view") or "parts").strip()
        model_id = normalize_target(args.get("modelId") or "")
        target_ref = normalize_target(args.get("targetRef") or "")
        obj_id = normalize_target(args.get("objectId") or "")
        if model_id:
            scope = f"model:{model_id}|view:{view}"
        elif target_ref:
            scope = f"tref:{target_ref}|view:{view}"
        elif obj_id:
            scope = f"obj:{obj_id}|view:{view}"
        else:
            sel = ctx.get("sceneSelection")
            sel_tag = f"selection:{digest(sel)[:12]}" if isinstance(sel, list) and sel else "selection"
            scope = f"{sel_tag}|view:{view}"
    elif tool_key == "scene.probe":
        kind = str(args.get("kind") or "ground").strip()
        scope = (
            f"kind:{kind}"
            f"|origin:{encode(args.get('origin'))}"
            f"|dir:{encode(args.get('direction'))}"
            f"|dist:{encode(args.get('distance'))}"
            f"|rad:{encode(args.get('radius'))}"
            f"|size:{encode(args.get('size'))}"
            f"|ign:{encode(args.get('ignorePaths'))}"
            f"|max:{encode(args.get('maxHits'))}"
        )
    elif tool_key == "scene.resolve":
        obs_id = str(args.get("observationId") or "").strip()
        cand = str(args.get("candidate") or "").strip()
        frame_id = args.get("frameId")
        gen = args.get("generation")
        level = str(args.get("level") or "outer").strip()
        scope = (
            f"obs:{obs_id}"
            f"|cand:{cand}"
            f"|frame:{encode(frame_id)}"
            f"|gen:{encode(gen)}"
            f"|level:{level}"
            f"|uv:{encode(args.get('uv'))}"
            f"|box:{encode(args.get('box'))}"
        )
    elif tool_key in ("script.inspect", "script.check"):
        sp = normalize_target(args.get("studioPath") or "")
        lp = normalize_target(args.get("localPath") or "")
        if sp or lp:
            scope = f"sp:{sp}|lp:{lp}"
        elif isinstance(args.get("paths"), list):
            ps = sorted(normalize_target(p) for p in args["paths"] if isinstance(p, str) and p.strip())
            scope = f"paths:{encode(ps)}"
        else:
            tgt = normalize_target(infer_operation_target(tool, args, result))
            scope = f"target:{tgt}" if tgt else "default"
    elif tool_key in ("project.read", "project.list", "project.search", "file.read", "file.list"):
        p = normalize_target(args.get("path") or args.get("dir") or args.get("root") or "")
        q = str(args.get("query") or "").strip()
        scope = f"path:{p}|q:{q}" if q else f"path:{p or '.'}"
    else:
        tgt = normalize_target(infer_operation_target(tool, args, result))
        scope = f"target:{tgt}" if tgt else "default"

    return f"{tool_key}|p:{project_id}|s:{studio_id}|{scope}"


def infer_operation_effect(tool: str, args: dict | None = None) -> str:
    t = str(tool or "").strip().lower()
    if t == "web.build":
        return "build"
    if t in ("web.export", "mini.export"):
        return "export"
    if t == "web.verify":
        return "verify"
    if t == "web.initialize":
        return "create"
    if t in ("web.preview", "web.input"):
        return "run"
    if t in (
        "web.observe_frame",
        "mini.check_portable",
        "mini.inspect_target",
        "memory.query",
        "memory.continuity",
        "project.stage_read",
        "project.stage_inspect",
        "project.stage_status",
        "project.stage_diff",
        "project.stage_info",
        "mesh.capabilities",
        "mesh.inspect_glb",
        "material.inspect",
        "effect.list",
        "effect.inspect",
        "effect.preview",
        "cloud.capabilities",
        "cloud.search_assets",
        "reference.list",
        "map.layers",
        "map.scatter_preview",
        "map.inspect_region",
        "media.inspect_2d",
        "media.inspect_audio",
        "media.inspect_animation",
    ):
        return "read"
    if t in ("mesh.generate", "effect.create", "map.extract_to_workbench"):
        return "create"
    if t in ("material.patch", "effect.patch_layer", "effect.timeline"):
        return "modify"
    if t == "memory.remember":
        return "write"
    if t == "memory.forget":
        return "delete"
    if t in ("project.stage", "project.stage_begin", "project.stage_patch", "project.stage_write"):
        return "write"
    if t in ("project.stage_commit", "project.stage_apply", "project.commit_stage"):
        return "modify"
    if t == "project.discard_stage":
        return "delete"
    if t in ("project.stage_abort", "project.stage_discard", "project.stage_rollback"):
        return "undo"
    if t.endswith((".create", ".attach")):
        return "create"
    if t.endswith((".patch", ".edit", ".refine", ".sync", ".apply", ".replace_file")):
        return "modify"
    if t.endswith((".delete", ".remove")):
        return "delete"
    if t.endswith(".undo"):
        return "undo"
    if t.endswith((".control", ".trigger")):
        return "run"
    if t.endswith(
        (
            ".read",
            ".read_range",
            ".read_many",
            ".list",
            ".inspect",
            ".overview",
            ".check",
            ".search",
            ".output",
            ".capture",
            ".resolve",
            ".probe",
            ".status",
            ".logs",
            ".history",
            ".compare",
        )
    ):
        return "read"
    return "modify"


def effect_matches(goal_effect: str, op_effect: str) -> bool:
    ge = str(goal_effect or "").strip().lower()
    oe = str(op_effect or "").strip().lower()
    if not ge or not oe:
        return False
    if ge == oe:
        return True
    mod_family = {"modify", "patch", "edit", "update"}
    if ge in mod_family and oe in mod_family:
        return True
    if ge == "write" and oe in (mod_family | {"create"}):
        return True
    if ge in ("remove", "delete") and oe in ("remove", "delete"):
        return True
    if ge == "build":
        return oe == "build"
    if ge == "export":
        return oe == "export"
    if ge in ("verify", "check"):
        return oe in ("verify", "check")
    return False


@dataclass(frozen=True)
class Binding:
    provider: str
    model: str
    effort: str


@dataclass(frozen=True)
class Decision:
    kind: str
    message: str
    tool: str
    args: dict
    final: bool = False
    taskId: str = ""
    goals: tuple[dict, ...] = ()
    goalId: str = ""
    outcome: str = ""
    visualAssessment: dict | None = None
    calls: tuple[dict, ...] = ()

    @classmethod
    def parse(cls, text):
        raw = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip(), flags=re.I)

        def unique(items):
            d = dict(items)
            if len(d) != len(items):
                raise ValueError("重复字段")
            return d

        item = json.loads(raw, object_pairs_hook=unique)
        encode(item)
        allowed_fields = {
            "kind",
            "message",
            "tool",
            "args",
            "final",
            "taskId",
            "goals",
            "goalId",
            "outcome",
            "visualAssessment",
            "calls",
        }
        if not isinstance(item, dict) or set(item) - allowed_fields:
            raise ValueError("未知的决策字段")
        raw_calls = item.get("calls", None)
        parsed_calls: tuple[dict, ...] = ()
        if raw_calls is not None:
            if item.get("kind") != "observe":
                raise ValueError("仅允许在 observe 中批量执行只读调用")
            if not isinstance(raw_calls, list) or not (1 <= len(raw_calls) <= 4):
                raise ValueError("observe.calls 必须包含 1 到 4 项只读调用")
            call_list = []
            for entry in raw_calls:
                if not isinstance(entry, dict) or set(entry) - {"tool", "args"}:
                    raise ValueError("observe.calls 条目格式无效")
                ctool = entry.get("tool")
                cargs = entry.get("args", {})
                if not isinstance(ctool, str) or not ctool.strip() or not isinstance(cargs, dict):
                    raise ValueError("observe.calls 条目缺少有效 tool 或 args")
                call_list.append({"tool": ctool.strip(), "args": dict(cargs)})
            parsed_calls = tuple(call_list)
        raw_goals = item.get("goals", ())
        if raw_goals == ():
            parsed_goals: tuple[dict, ...] = ()
        elif not isinstance(raw_goals, list):
            raise ValueError("goals 格式错误")
        else:
            parsed_list = []
            for g in raw_goals:
                if not isinstance(g, dict) or set(g) - {"id", "target", "effect"}:
                    raise ValueError("goals 条目格式错误")
                gid = g.get("id")
                target = g.get("target")
                effect = g.get("effect")
                if (
                    not isinstance(gid, str)
                    or not gid.strip()
                    or not isinstance(target, str)
                    or not target.strip()
                    or not isinstance(effect, str)
                    or not effect.strip()
                ):
                    raise ValueError("goals 条目缺少 id/target/effect")
                parsed_list.append(
                    {
                        "id": gid.strip(),
                        "target": normalize_target(target),
                        "effect": effect.strip().lower(),
                    }
                )
            parsed_goals = tuple(parsed_list)
        raw_va = item.get("visualAssessment", None)
        if raw_va is not None:
            if not isinstance(raw_va, dict) or set(raw_va) - {"evidenceId", "status", "visibility", "observations"}:
                raise ValueError("visualAssessment 格式或字段无效")
            va_ev = raw_va.get("evidenceId")
            if va_ev is not None and (not isinstance(va_ev, str) or not va_ev.strip()):
                raise ValueError("visualAssessment.evidenceId 无效")
            va_status = raw_va.get("status")
            if va_status is not None and va_status not in ("reviewed", "unseen", "unknown"):
                raise ValueError("visualAssessment.status 无效")
            va_vis = raw_va.get("visibility")
            if va_vis is not None and va_vis not in ("full", "partial", "none", "unknown"):
                raise ValueError("visualAssessment.visibility 无效")
            va_obs = raw_va.get("observations")
            if va_obs is not None and not (
                isinstance(va_obs, str)
                or (isinstance(va_obs, list) and all(isinstance(x, str) for x in va_obs))
            ):
                raise ValueError("visualAssessment.observations 无效")
        decision = cls(
            item.get("kind"),
            item.get("message", ""),
            item.get("tool", ""),
            item.get("args", {}),
            item.get("final", False),
            item.get("taskId", ""),
            parsed_goals,
            item.get("goalId", ""),
            item.get("outcome", ""),
            raw_va,
            parsed_calls,
        )
        if type(decision.final) is not bool or (decision.final and decision.kind != "call"):
            raise ValueError("仅允许最终操作请求确认结束")
        if (
            not isinstance(decision.message, str)
            or not isinstance(decision.args, dict)
            or not isinstance(decision.tool, str)
            or not isinstance(decision.taskId, str)
            or not isinstance(decision.goalId, str)
            or not isinstance(decision.outcome, str)
        ):
            raise ValueError("工具格式错误")
        if decision.outcome and (decision.kind != "finish" or decision.outcome not in OUTCOMES):
            raise ValueError("无效的结束类型")
        if decision.kind == "observe":
            if decision.calls:
                if decision.tool or decision.args:
                    raise ValueError("observe 不能同时指定 tool/args 与 calls")
            elif not decision.tool:
                raise ValueError("缺少工具名")
        elif decision.kind == "call":
            if not decision.tool:
                raise ValueError("缺少工具名")
        elif (
            decision.kind not in ("finish", "clarify", "propose")
            or decision.tool
            or decision.args
            or not decision.message.strip()
        ):
            raise ValueError("结束或追问需要明确答复")
        return decision
