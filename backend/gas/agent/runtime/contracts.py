from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
import uuid


VALID_GOAL_EFFECTS: frozenset[str] = frozenset(
    {
        "create",
        "modify",
        "patch",
        "edit",
        "update",
        "write",
        "delete",
        "remove",
        "undo",
        "run",
        "play",
        "trigger",
        "build",
        "export",
        "verify",
        "check",
        "read",
    }
)
VALID_GOAL_STATUSES: frozenset[str] = frozenset(
    {"pending", "completed", "superseded", "cancelled", "blocked"}
)
INACTIVE_GOAL_STATUSES: frozenset[str] = frozenset({"superseded", "cancelled"})
GOAL_REVISION_ACTIONS: frozenset[str] = frozenset({"replace", "keep", "cancel", "add"})

_ALLOWED_GOAL_FIELDS: frozenset[str] = frozenset(
    {
        "id",
        "goalId",
        "target",
        "effect",
        "label",
        "description",
        "status",
        "supersededBy",
        "revisedAt",
        "versionId",
        "expectedVersion",
        "requiresEngine",
    }
)
_OPTIONAL_GOAL_META_FIELDS: tuple[str, ...] = (
    "label",
    "description",
    "status",
    "supersededBy",
    "revisedAt",
    "versionId",
    "expectedVersion",
    "requiresEngine",
    "requiresEnginePlayback",
    "enginePlayback",
    "mode",
    "cancelReason",
    "replaces",
)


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
    if tool.startswith(("sprite.", "sfx.")):
        for src in (data, result, args):
            if src.get("assetId"):
                return normalize_target(str(src["assetId"]))
        for src in (data, result, args):
            for key in ("exportDir", "outputDir", "path"):
                val = src.get(key)
                if isinstance(val, str) and val.strip():
                    return normalize_target(val)
    if tool.startswith("progress."):
        for src in (data, result, args):
            if src.get("featureId"):
                return normalize_target(str(src["featureId"]))
        return "progress_ledger"
    if tool.startswith("mcp."):
        sid = str(data.get("serverId") or args.get("serverId") or "").strip()
        tn = str(data.get("tool") or args.get("tool") or args.get("uri") or "").strip()
        if sid or tn:
            return normalize_target(f"{sid}:{tn}".strip(":"))
    if tool.startswith("exec."):
        argv = args.get("argv")
        if isinstance(argv, list) and argv:
            return normalize_target(str(argv[0]))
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

    if tool_key == "session.history":
        scope = digest([ctx.get("sessionId"), args.get("query", ""), args.get("cursor", "")])
    elif tool_key == "task.inspect":
        scope = digest([args.get("scope", "session"), args.get("taskId"), args.get("section"),
                        args.get("expectedVersion"), args.get("offset", 0)])
    elif tool_key == "scene.overview":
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
    if t == "operation.recover" and str((args or {}).get("mode", "")).strip().lower() == "preview":
        return "read"
    if t.startswith(("sprite.", "sfx.", "progress.", "mcp.", "exec.")) or t == "model.reopen":
        from .authz import operation_effect
        return operation_effect(t)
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


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_goal(
    goal: dict,
    *,
    default_id: str = "",
    default_status: str = "pending",
) -> dict:
    """Normalize a goal record, decoupling user-facing label/description from verifiable binding fields."""
    if not isinstance(goal, dict):
        raise ValueError("goal 必须为对象。")
    gid = str(goal.get("goalId") or goal.get("id") or default_id or "").strip()
    raw_target = str(goal.get("target") or "").strip()
    target = normalize_target(raw_target) if raw_target else ""
    effect = str(goal.get("effect") or "").strip().lower()
    raw_status = str(goal.get("status") or default_status or "pending").strip().lower()
    label = str(goal.get("label") or "").strip()
    description = str(goal.get("description") or "").strip()
    superseded_by = str(goal.get("supersededBy") or "").strip()
    revised_at = str(goal.get("revisedAt") or "").strip()
    out: dict = {
        "id": gid,
        "goalId": gid,
        "label": label,
        "description": description,
        "target": target,
        "effect": effect,
        "status": raw_status,
        "supersededBy": superseded_by,
        "revisedAt": revised_at,
    }
    for key in (
        "versionId",
        "expectedVersion",
        "requiresEngine",
        "requiresEnginePlayback",
        "enginePlayback",
        "mode",
        "cancelReason",
        "replaces",
    ):
        if key in goal and goal.get(key) is not None and goal.get(key) != "":
            out[key] = goal[key]
    return out


def validate_goal_binding(goal: dict | None) -> dict:
    """Validate the goal wire contract while preserving model-selected bindings.

    Returns {"valid": bool, "code": str, "field": str, "reason": str, "hint": str, "normalized": dict | None}.
    Target meaning is established by tool observations and verified host evidence.
    This layer validates type, size, identity, and effect fields. It does not
    guess whether a target is valid by inspecting its characters.
    """
    if not isinstance(goal, dict):
        return {
            "valid": False,
            "code": "invalid_goal",
            "field": "goal",
            "reason": "目标条目必须为对象。",
            "hint": "请提供包含 id/goalId、target、effect（以及可选 label/description）的目标对象。",
            "normalized": None,
        }

    for key in ("id", "goalId", "target", "effect", "label", "description"):
        if key in goal and not isinstance(goal[key], str):
            return {"valid": False, "code": "invalid_type", "field": key,
                    "reason": f"{key} 必须为字符串。", "hint": "请修正目标字段类型。", "normalized": None}
    if "goalId" in goal and "id" in goal and goal["goalId"].strip() != goal["id"].strip():
        return {"valid": False, "code": "conflicting_id", "field": "goalId",
                "reason": "目标标识不一致。", "hint": "请只提供一个唯一目标标识。", "normalized": None}

    gid = str(goal.get("goalId") or goal.get("id") or "").strip()
    if not gid or len(gid) > 128:
        return {
            "valid": False,
            "code": "missing_id",
            "field": "id",
            "reason": "目标缺少有效的 id / goalId。",
            "hint": "请为每个目标指定简短且唯一的 id/goalId（如 g_speed、g_title）。",
            "normalized": None,
        }

    raw_status = goal.get("status")
    status = "pending" if raw_status is None or str(raw_status).strip() == "" else str(raw_status).strip().lower()
    if status not in VALID_GOAL_STATUSES:
        return {
            "valid": False,
            "code": "invalid_status",
            "field": "status",
            "reason": f"非法目标状态：{raw_status!r}。",
            "hint": f"合法 status 集合为：{', '.join(sorted(VALID_GOAL_STATUSES))}。",
            "normalized": None,
        }

    raw_effect = str(goal.get("effect") or "").strip().lower()
    if not raw_effect or raw_effect not in VALID_GOAL_EFFECTS:
        return {
            "valid": False,
            "code": "invalid_effect",
            "field": "effect",
            "reason": f"非法或缺失的 effect：{raw_effect or '(空)'}。",
            "hint": f"请使用合法 effect：{', '.join(sorted(VALID_GOAL_EFFECTS))}。",
            "normalized": None,
        }

    raw_target = str(goal.get("target") or "").strip()
    label = str(goal.get("label") or "").strip()
    description = str(goal.get("description") or "").strip()
    if status not in INACTIVE_GOAL_STATUSES:
        if not normalize_target(raw_target) or "\0" in raw_target:
            if label or description:
                return {
                    "valid": False,
                    "code": "unbound_target",
                    "field": "target",
                    "reason": f"目标 {gid} 仅提供了自然语言描述，尚未绑定具体 target。",
                    "hint": "请先使用只读工具（如 project.list/project.search/project.read）探索工程，确认具体文件路径或对象句柄后再绑定 target。",
                    "normalized": None,
                }
            return {
                "valid": False,
                "code": "missing_target",
                "field": "target",
                "reason": f"目标 {gid} 缺少具体 target。",
                "hint": "请先探索工程后将具体文件路径、选择器或对象句柄填入 target；自然语言意图请放在 label/description。",
                "normalized": None,
            }
        if len(raw_target) > 512:
            return {
                "valid": False,
                "code": "target_too_long",
                "field": "target",
                "reason": f"目标 {gid} 的 target 过长（{len(raw_target)} 字符）。",
                "hint": "target 应为标准化文件路径或对象句柄，长句描述请放入 label/description。",
                "normalized": None,
            }
    return {
        "valid": True,
        "code": "ok",
        "field": "",
        "reason": "",
        "hint": "",
        "normalized": normalize_goal(goal, default_id=gid, default_status=status),
    }


def revise_goals(
    existing_goals: list[dict] | None,
    updates: list[dict] | None,
    *,
    now_iso: str | None = None,
) -> dict:
    """Explicitly revise goals while preserving full audit history.

    Supported actions per update item:
      - "replace": {"action": "replace", "goalId": "<old_id>", "newGoal": {...}}
        Marks old goal status="superseded", supersededBy=<new_id>, revisedAt=<ts>,
        and appends the validated new goal. Rejects without superseding if newGoal is invalid.
      - "cancel": {"action": "cancel", "goalId": "<old_id>", "reason"?: "..."}
        Marks old goal status="cancelled", revisedAt=<ts>, preserving history.
      - "keep": {"action": "keep", "goalId": "<old_id>"}
        Explicitly keeps an active existing goal unchanged.
      - "add": {"action": "add", "goal": {...}}
        Validates and appends a new goal without touching existing goals.

    Never automatically clears or guesses which old goals to supersede.
    """
    ts = str(now_iso).strip() if now_iso else _utc_now_iso()
    goals: list[dict] = []
    index_by_id: dict[str, int] = {}
    for idx, raw_g in enumerate(existing_goals or ()):
        if not isinstance(raw_g, dict):
            continue
        gid = str(raw_g.get("goalId") or raw_g.get("id") or f"g{idx + 1}").strip()
        item = normalize_goal(raw_g, default_id=gid, default_status=str(raw_g.get("status") or "pending"))
        goals.append(item)
        if gid and gid not in index_by_id:
            index_by_id[gid] = len(goals) - 1

    superseded_ids: list[str] = []
    cancelled_ids: list[str] = []
    kept_ids: list[str] = []
    added_ids: list[str] = []
    errors: list[dict] = []

    for u_idx, upd in enumerate(updates or ()):
        if not isinstance(upd, dict):
            errors.append(
                {
                    "index": u_idx,
                    "action": "",
                    "goalId": "",
                    "code": "invalid_update",
                    "reason": "修订项必须为对象。",
                    "hint": "请提供包含 action（replace|keep|cancel|add）的对象。",
                }
            )
            continue
        action = str(upd.get("action") or "").strip().lower()
        if action not in GOAL_REVISION_ACTIONS:
            errors.append(
                {
                    "index": u_idx,
                    "action": action,
                    "goalId": str(upd.get("goalId") or upd.get("id") or "").strip(),
                    "code": "invalid_action",
                    "reason": f"不支持的修订动作：{action!r}。",
                    "hint": f"合法 action 为：{', '.join(sorted(GOAL_REVISION_ACTIONS))}。",
                }
            )
            continue

        if action == "add":
            raw_new = upd.get("goal") if isinstance(upd.get("goal"), dict) else {
                k: v for k, v in upd.items() if k != "action"
            }
            check = validate_goal_binding(raw_new)
            if not check["valid"]:
                errors.append(
                    {
                        "index": u_idx,
                        "action": action,
                        "goalId": str(raw_new.get("goalId") or raw_new.get("id") or "").strip(),
                        "code": check["code"],
                        "field": check["field"],
                        "reason": check["reason"],
                        "hint": check["hint"],
                    }
                )
                continue
            new_g = dict(check["normalized"])
            new_gid = new_g["goalId"]
            if new_gid in index_by_id:
                errors.append(
                    {
                        "index": u_idx,
                        "action": action,
                        "goalId": new_gid,
                        "code": "duplicate_goal_id",
                        "reason": f"目标 {new_gid} 已存在，不能静默覆盖。",
                        "hint": "如需替换请使用 action='replace'，或为新目标分配唯一 goalId。",
                    }
                )
                continue
            if not new_g.get("revisedAt"):
                new_g["revisedAt"] = ts
            goals.append(new_g)
            index_by_id[new_gid] = len(goals) - 1
            added_ids.append(new_gid)
            continue

        old_gid = str(upd.get("goalId") or upd.get("oldGoalId") or upd.get("replaces") or upd.get("id") or "").strip()
        if not old_gid or old_gid not in index_by_id:
            errors.append(
                {
                    "index": u_idx,
                    "action": action,
                    "goalId": old_gid,
                    "code": "goal_not_found",
                    "reason": f"未找到待修订的目标：{old_gid or '(空)'}。",
                    "hint": "请先读取当前任务目标列表，使用准确的 goalId。",
                }
            )
            continue

        old_pos = index_by_id[old_gid]
        old_g = goals[old_pos]
        if old_g.get("status") in INACTIVE_GOAL_STATUSES:
            errors.append(
                {
                    "index": u_idx,
                    "action": action,
                    "goalId": old_gid,
                    "code": "goal_already_inactive",
                    "reason": f"目标 {old_gid} 已处于历史状态（{old_g.get('status')}），不能再次修订或复活。",
                    "hint": "如需新目标请使用 action='add' 创建独立目标。",
                }
            )
            continue

        if action == "keep":
            if old_gid not in kept_ids:
                kept_ids.append(old_gid)
            continue

        if action == "cancel":
            updated_old = dict(old_g)
            updated_old["status"] = "cancelled"
            updated_old["revisedAt"] = ts
            cancel_reason = str(upd.get("reason") or upd.get("cancelReason") or "").strip()
            if cancel_reason:
                updated_old["cancelReason"] = cancel_reason
            goals[old_pos] = updated_old
            cancelled_ids.append(old_gid)
            continue

        # action == "replace"
        if isinstance(upd.get("newGoal"), dict):
            raw_new = dict(upd["newGoal"])
        elif isinstance(upd.get("replacement"), dict):
            raw_new = dict(upd["replacement"])
        elif isinstance(upd.get("goal"), dict):
            raw_new = dict(upd["goal"])
        else:
            raw_new = {
                k: v
                for k, v in upd.items()
                if k not in ("action", "goalId", "oldGoalId", "replaces", "id")
            }
            if upd.get("newGoalId"):
                raw_new["goalId"] = upd["newGoalId"]
        # Prevent silently replacing with the same ID as the superseded goal.
        cand_new_id = str(raw_new.get("goalId") or raw_new.get("id") or "").strip()
        if not cand_new_id or cand_new_id == old_gid:
            errors.append(
                {
                    "index": u_idx,
                    "action": action,
                    "goalId": old_gid,
                    "code": "invalid_replacement_id",
                    "reason": f"replace 必须为新目标提供不同于旧目标 {old_gid} 的唯一 goalId。",
                    "hint": "请为 newGoal 指定新的 goalId（如 g_speed_restore），以便完整保留旧目标历史与 supersededBy 关系。",
                }
            )
            continue
        check = validate_goal_binding(raw_new)
        if not check["valid"]:
            errors.append(
                {
                    "index": u_idx,
                    "action": action,
                    "goalId": old_gid,
                    "code": check["code"],
                    "field": check["field"],
                    "reason": check["reason"],
                    "hint": check["hint"],
                }
            )
            continue
        if cand_new_id in index_by_id:
            errors.append(
                {
                    "index": u_idx,
                    "action": action,
                    "goalId": old_gid,
                    "code": "duplicate_goal_id",
                    "reason": f"新目标 {cand_new_id} 已存在于目标历史中。",
                    "hint": "请为 replacement 提供尚未使用的唯一 goalId。",
                }
            )
            continue
        new_g = dict(check["normalized"])
        new_g["status"] = "pending" if new_g.get("status") not in ("blocked",) else new_g["status"]
        new_g["revisedAt"] = ts
        new_g["replaces"] = old_gid

        updated_old = dict(old_g)
        updated_old["status"] = "superseded"
        updated_old["supersededBy"] = cand_new_id
        updated_old["revisedAt"] = ts
        goals[old_pos] = updated_old
        goals.append(new_g)
        index_by_id[cand_new_id] = len(goals) - 1
        superseded_ids.append(old_gid)
        added_ids.append(cand_new_id)

    active_goals = [g for g in goals if str(g.get("status") or "pending").strip().lower() not in INACTIVE_GOAL_STATUSES]
    return {
        "ok": len(errors) == 0,
        "goals": goals,
        "activeGoals": active_goals,
        "supersededIds": superseded_ids,
        "cancelledIds": cancelled_ids,
        "keptIds": kept_ids,
        "addedIds": added_ids,
        "errors": errors,
    }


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
    suggestedEngine: str = ""
    progress: str = ""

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
            "suggestedEngine",
            "progress",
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
            goal_ids: set[str] = set()
            for g in raw_goals:
                if not isinstance(g, dict) or set(g) - _ALLOWED_GOAL_FIELDS:
                    raise ValueError("goals 条目格式错误")
                gid = g.get("id") if g.get("id") is not None else g.get("goalId")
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
                if ("id" in g and "goalId" in g and g["id"] != g["goalId"]) or gid.strip() in goal_ids:
                    raise ValueError("goals 条目标识重复或冲突")
                goal_ids.add(gid.strip())
                entry = {
                    "id": gid.strip(),
                    "target": normalize_target(target),
                    "effect": effect.strip().lower(),
                }
                if "goalId" in g:
                    entry["goalId"] = gid.strip()
                if "status" in g and g["status"] is not None:
                    st_val = str(g["status"]).strip().lower()
                    if st_val not in VALID_GOAL_STATUSES:
                        raise ValueError("goals 条目 status 无效")
                    entry["status"] = st_val
                for meta_key in _OPTIONAL_GOAL_META_FIELDS:
                    if meta_key == "status":
                        continue
                    if meta_key in g and g[meta_key] is not None:
                        entry[meta_key] = g[meta_key]
                parsed_list.append(entry)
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
            item.get("suggestedEngine", ""),
            item.get("progress", "") if isinstance(item.get("progress"), str) else "",
        )
        if "suggestedEngine" in item and (
            decision.kind != "clarify"
            or decision.suggestedEngine not in ("web", "roblox", "mini_wx", "mini_tt")
        ):
            raise ValueError("平台建议仅允许在追问中指定受支持的目标工程类型")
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
