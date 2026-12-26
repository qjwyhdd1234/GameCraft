"""Workbench tools for the decision loop. Only complete model-supplied batches are applied."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing, contextmanager

from .. import editor_tasks as tasks
from ..basic_models import invalidate_mesh_source_if_geometry_changed, save_model
from ..creator_workbench_tools import AssetWorkbenchManager, MapEditorEngine, workbench_service
from ...engines.asset_vfx_workbench import compute_studio_placement_preflight
from .contracts import digest, encode, uid

_PART = (
    "{name:unique string,shape:block|ball|cylinder|cone|wedge,pos:[x,y,z],"
    "size:[w,h,d],color:'#RRGGBB',rot?:[rx,ry,rz] radians,transparency?:0..1}"
    " Y up, center pos, positive size, ground y=0"
)
_EDIT = (
    "{index:zero-based,name:exact original,changed part fields only} or "
    "{index:zero-based,name:exact original,remove:true} or full part with index:'new'"
)
SCHEMAS: dict[str, str] = {
    "model.create": "{title:string,parts?:Part[],batches?:Part[][]} create local draft (1..256 parts, batches for frames). Part={name:unique,shape:block|ball|cylinder|cone|wedge,pos:[x,y,z],size:[w,h,d],color:'#RRGGBB',rot?:[rx,ry,rz],transparency?:0..1}",
    "model.patch": "{edits?:Edit[],batches?:Edit[][],baseRevision?:string,draftId?:string,versionId?:string} "
    "edit current model or inspected draft as a new draft. Use stage.edit for linked objects. Edit="
    + _EDIT,
    "model.list": "{query?:string,limit?:1..50} search saved local drafts by name or id",
    "model.inspect": "{draftId?:string,versionId?:string,cursor?:string} read current model or saved parts (paged) plus materials & rig metadata",
    "model.reopen": "{draftId:string,versionId:string} open saved draft (or read-only historical version snapshot without rolling back current version or manual edits)",
    "model.undo": "{undoToken:string} restore model preview at its verified revision, keep saved copies",
    "stage.read": "{editor:workbench|map|vfx|entity} inspect open preview before stage.edit",
    "stage.edit": "{editor:workbench|map|vfx|entity,baseRevision:stage.read.revision,edits?:Edit[],patch?:object,parts?:Part[]} preview only. "
    "workbench: edits as model.patch. map: patch {maxItems?:int 1..120,minSpacing?:1..40,"
    "seed?:int 0..999999}, supply parts (1..32 original) for new asset or patch.assetIds:string[] "
    "for requested library assets. vfx: patch dotted keys core.intensity 0.4..2, "
    "sparks.rate 8..70, smoke.opacity 0.05..1, light.range 4..32, <layer>.enabled bool, "
    "<layer>.color #RRGGBB (enable with all fields). entity: patch existing numeric/bool fields.",
    "stage.refine": "{objectId:string,baseRevision:map.revision,edits:Edit[]} "
    "Open one unlocked map preview placement in modeling, edit its parts, return to same map position. "
    "Use objects[].assetId -> geometry[assetId]. Preserve all other placements. Preview only.",
    "stage.undo": "{undoToken:string} restore verified preview only if still at the recorded revision",
}


def _result(summary, data, *, mutated=False, token=None, ok=True):
    return {
        "ok": ok,
        "mutated": mutated,
        "verified": ok,
        "summary": summary,
        "data": data,
        "status": "verified" if ok else "rejected",
        **({"undoToken": token} if token else {}),
    }


def _keys(args, *allowed):
    if not isinstance(args, dict) or args.keys() - set(allowed):
        raise ValueError("参数与工具声明不符。")


def _target(snap):
    return (
        snap.get("targetObjectId") or snap.get("objectId") or "",
        snap.get("targetPath") or snap.get("path") or "",
    )


def _match(before, after):
    if (
        not before.get("revision")
        or before["revision"] != after.get("revision")
        or _target(before) != _target(after)
        or any(
            before.get(k) != after.get(k)
            for k in (
                "project",
                "session",
                "parts",
                "selectedPartName",
                "values",
                "placements",
                "dirty",
                "scaleXYZ",
                "sockets",
                "title",
                "draftId",
                "versionId",
            )
        )
    ):
        raise ValueError("目标、选区或版本已变化，已停止编辑。")


def _parts(snapshot):
    parts = snapshot.get("parts")
    if (
        snapshot.get("truncated")
        or snapshot.get("hasDuplicateNames")
        or not isinstance(parts, list)
        or len(parts) > 256
        or any(
            not isinstance(p, dict)
            or not isinstance(p.get("name"), str)
            or not p["name"].strip()
            or not all(tasks._valid_field(key, p.get(key)) for key in ("pos", "size", "color"))
            for p in parts
        )
        or len({p["name"] for p in parts}) != len(parts)
    ):
        raise ValueError("模型有截断、重名或无效部件，无法安全修改。")
    return parts


def _draft_info(draft):
    parts = draft.get("parts") or []
    preflight = compute_studio_placement_preflight(parts)
    ov = draft.get("manualOverlay") if isinstance(draft.get("manualOverlay"), dict) else {}
    has_manual = bool(ov.get("added") or ov.get("overrides") or ov.get("removed"))
    local_saved = bool(draft.get("localSaved", draft.get("status") == "ready" and bool(parts)))
    info = {key: draft[key] for key in ("draftId", "versionId", "name", "status")} | {
        "partCount": len(parts),
        "draftRevision": max(1, int(draft.get("revision") or 1)),
        "hasManualChanges": has_manual,
        "versionLocked": bool(draft.get("versionLocked", False)),
        "versionCount": len(draft.get("versions") or []),
        "localSaved": local_saved,
        "previewRendered": bool(draft.get("previewRendered", False)),
        "studioApplied": bool(draft.get("studioApplied", False)),
        "studioPlacementPreflight": preflight,
    }
    if draft.get("previousVersionId"):
        info["previousVersionId"] = draft["previousVersionId"]
    if has_manual:
        info["manualOverlaySummary"] = {
            "addedCount": len(ov.get("added") or []),
            "overrideCount": len(ov.get("overrides") or {}),
            "removedCount": len(ov.get("removed") or []),
        }
    return info


def _view(snapshot):
    # Keep local object paths, project/session identifiers and full placement arrays host-side.
    data = {
        k: snapshot[k]
        for k in (
            "editor",
            "title",
            "revision",
            "selectedPartName",
            "parts",
            "isSingleMesh",
            "values",
            "fields",
            "assets",
            "dirty",
        )
        if k in snapshot
    }
    if snapshot.get("editor") == "workbench" and isinstance(snapshot.get("parts"), list):
        data["studioPlacementPreflight"] = compute_studio_placement_preflight(snapshot["parts"])
    if any(_target(snapshot)):
        data["linked"] = True
    if "placements" in snapshot:
        rows = snapshot["placements"]
        data["placementCount"] = len(rows)
        data["objects"] = [
            {k: p.get(k) for k in ("objectId", "name", "pos", "assetId", "locked")} for p in rows
        ]
        data["geometry"] = {p["assetId"]: p["parts"] for p in rows if p.get("parts")}
    return data


def _validate_change(ctx, editor, before, update):
    locked_objects = {str(x).strip() for x in (ctx.get("lockedObjects") or ()) if str(x).strip()}
    locked_part_paths = {str(x).strip() for x in (ctx.get("lockedPartPaths") or ()) if str(x).strip()}
    locked = locked_objects | locked_part_paths
    editable_fields = {str(x).strip() for x in (ctx.get("editableFields") or ()) if str(x).strip()}

    if editor == "workbench":
        after_by_name = {p["name"]: p for p in (update.get("parts") or [])}
        for part in before.get("parts") or []:
            name = part.get("name", "")
            if name in locked or part.get("locked") is True:
                if name not in after_by_name or after_by_name[name] != part:
                    raise ValueError(f"部件「{name}」已锁定，禁止修改。")
    else:
        before_vals = before.get("values") or {}
        after_vals = update.get("values") or {}
        changed_keys = [k for k in (set(before_vals) | set(after_vals)) if before_vals.get(k) != after_vals.get(k)]
        if editable_fields:
            disallowed = [k for k in changed_keys if k not in editable_fields]
            if disallowed:
                raise ValueError(f"字段未在允许编辑范围内：{', '.join(sorted(disallowed))}。")
        for key in changed_keys:
            if key in locked:
                raise ValueError(f"字段「{key}」已锁定，禁止修改。")
        if editor == "map" and "placements" in update and "placements" in before:
            after_objs = {p.get("objectId"): p for p in update["placements"]}
            for obj in before["placements"]:
                oid = obj.get("objectId")
                if obj.get("locked") or oid in locked:
                    if oid not in after_objs or after_objs[oid] != obj:
                        raise ValueError(f"地图对象「{obj.get('name') or oid}」已锁定，禁止修改。")

    # Legacy compatibility only when constraints are explicitly supplied by caller.
    constraints = ctx.get("constraints") or []
    if constraints:
        scope_names = {"预览", "预览草稿", "草稿", "当前预览", "当前画布"} | {
            tasks.EDITORS[editor] + suffix for suffix in ("预览", "草稿", "编辑器", "画布")
        }
        constraints = [
            c for c in constraints if not (c.get("kind") == "only_modify" and c.get("target") in scope_names)
        ]
        if editor == "workbench":
            error = tasks._validate_workbench_constraints_before_apply(
                before["parts"], update["parts"], constraints
            )
        else:
            error = tasks._validate_values_constraints_before_apply(
                editor, before["values"], update["values"], constraints
            )
        if error:
            raise ValueError(error)


class _Call:
    def __init__(self, agent, ctx):
        self.ctx = ctx
        self.control = ctx.get("control") or getattr(agent, "control_plane", None)
        self.scope = tuple(ctx.get(k) for k in ("projectId", "sessionId", "studioId", "studioFile"))
        self.stages = ctx.setdefault("_editorStages", {})
        if ctx.get("modelContext"):
            self.stages.setdefault(ctx["modelContext"].get("editor", "workbench"), ctx["modelContext"])
        self.sent = self.mutated = False

    def check(self):
        if not self.ctx["context_ok"]():
            raise ValueError("工程、会话或场景已变化，停止操作。")

    @property
    def store(self):
        return workbench_service(AssetWorkbenchManager, self.ctx["dataDir"])

    async def snapshot(self, editor):
        self.check()
        actual = await tasks.read_stage(self.control, list(self.scope[:2]), editor)
        self.check()
        if editor == "workbench":
            _parts(actual)
        return actual

    async def current(self, editor, revision=None):
        if editor not in tasks.EDITORS:
            raise ValueError("未知编辑器。")
        actual = await self.snapshot(editor)
        if editor in self.stages:
            _match(self.stages[editor], actual)
        if revision is not None and revision != actual["revision"]:
            raise ValueError("画布版本不符。")
        if actual.get("draftId"):
            self.check_version(actual)
        self.stages[editor] = actual
        return actual

    def check_version(self, snapshot):
        saved = self.store.get_draft(snapshot["draftId"])
        if not saved or not snapshot.get("versionId") or saved["versionId"] != snapshot["versionId"]:
            raise ValueError("当前画布对应的草稿版本已变化，请重新打开。")

    async def apply(self, before, update):
        editor = before.get("editor", "workbench")
        oid, path = _target(before)
        payload = {
            "editor": editor,
            "revision": before["revision"],
            "jobId": self.ctx["callId"],
            "targetObjectId": oid,
            "targetPath": path,
            **update,
        }
        self.check()
        if before.get("draftId"):
            self.check_version(before)
        if editor == "map" and update.get("placements") == []:
            payload["restoreEmpty"] = True
        self.sent = True
        actual = await tasks.stage_command(self.control, "agent.stage_apply", payload)
        self.check()
        if (
            not actual.get("revision")
            or actual["revision"] == before["revision"]
            or actual.get("editor", "workbench") != editor
            or _target(actual) != (oid, path)
            or any(actual.get(k) != before.get(k) for k in ("draftId", "versionId"))
            or (actual.get("project"), actual.get("session")) != self.scope[:2]
            or any(actual.get(k) != v for k, v in update.items())
        ):
            raise ValueError("预览回读与提交内容或目标不符。")
        self.sent, self.mutated = False, True
        self.stages[editor] = actual
        return actual

    @contextmanager
    def undo_store(self):
        path = self.ctx["dataDir"] / "agent_preview_undo.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS previews("
                "token TEXT PRIMARY KEY, scope TEXT, editor TEXT, before TEXT, after TEXT)"
            )
            yield db

    def remember(self, before, after):
        # The UI rejects empty replacement arrays. Only offer an inverse it can actually apply.
        if not before or not after or _target(before) != _target(after):
            return None
        editor = after.get("editor", "workbench")
        if (
            editor == "workbench"
            and not after.get("buildJob")
            and (not before["parts"] or before.get("title") != after.get("title"))
        ):
            return None
        token = uid("stage")
        with self.undo_store() as db:
            db.execute(
                "INSERT INTO previews VALUES (?,?,?,?,?)",
                (token, digest(self.scope), editor, encode(before), encode(after)),
            )
        return token

    async def stage(self, name, args):
        if name in ("stage.undo", "model.undo"):
            _keys(args, "undoToken")
            token = args.get("undoToken")
            if not isinstance(token, str) or not token.startswith("stage_"):
                raise ValueError("请提供预览撤销凭据。")
            with self.undo_store() as db:
                entry = db.execute(
                    "SELECT before,after FROM previews WHERE token=? AND scope=?", (token, digest(self.scope))
                ).fetchone()
            if not entry:
                raise ValueError("预览撤销凭据无效或已过期。")
            before, after = map(json.loads, entry)
            editor = after.get("editor", "workbench")
            if name == "model.undo" and editor != "workbench":
                raise ValueError("撤销凭据不属于建模工作台。")
            current = await self.current(editor, after["revision"])
            _match(after, current)
            update = {k: before[k] for k in ("parts", "values", "placements") if k in before}
            if after.get("buildJob"):
                self.sent = True
                restored = await tasks.stage_command(
                    self.control,
                    "agent.restore_build",
                    dict(
                        editor=editor,
                        revision=current["revision"],
                        jobId=after["buildJob"],
                        draftId=after["draftId"],
                    ),
                )
                _match({**before, "revision": restored.get("revision")}, restored)
                self.sent = False
            else:
                restored = await self.apply(current, update)
            with self.undo_store() as db:
                db.execute("DELETE FROM previews WHERE token=?", (token,))
            if editor == "workbench":
                self.ctx.pop("modelDraft", None)
            return _result("已回读撤销后的预览，另存的草稿保留。", _view(restored), mutated=True)

        if name == "stage.refine":
            _keys(args, "objectId", "baseRevision", "edits")
            if not args.get("baseRevision") or not args.get("objectId"):
                raise ValueError("缺少地图版本或目标编号。")
            before = await self.current("map", args["baseRevision"])
            rows = list(before["placements"])
            hits = [i for i, p in enumerate(rows) if p["objectId"] == args["objectId"]]
            if len(hits) != 1 or rows[hits[0]].get("locked"):
                raise ValueError("地图对象缺失、重名或已锁定。")
            i = hits[0]
            target = rows[i]
            original = _parts(target)
            updated = tasks.apply_part_edits(original, {"edits": args["edits"]})
            _validate_change(self.ctx, "workbench", target, {"parts": updated})
            asset = tasks._generated_asset(updated, target["name"])
            rows[i] = {
                **target,
                **{
                    key: asset[key]
                    for key in ("assetId", "assetVersionId", "parts", "footprint", "triangles", "color")
                    if key in asset
                },
            }
            self.check()
            self.sent = True
            actual = await tasks.stage_command(
                self.control,
                "agent.stage_apply",
                dict(
                    editor="map",
                    revision=before["revision"],
                    jobId=self.ctx["callId"],
                    values=before["values"],
                    placements=rows,
                    refineId=target["objectId"],
                ),
            )
            self.check()
            if (
                not actual.get("revision")
                or actual.get("revision") == before["revision"]
                or (actual.get("project"), actual.get("session")) != self.scope[:2]
                or actual.get("placements") != rows
                or actual.get("values") != before["values"]
                or actual.get("refined") != target["objectId"]
            ):
                raise ValueError("精修结果或原位回填未核实。")
            self.sent, self.mutated = False, True
            self.stages["map"] = actual
            return _result(
                "已在建模画布精修并原位回填 1 个地图预览对象，其余落点未变，未写入实机。",
                _view(actual),
                mutated=True,
                token=self.remember(before, actual),
            )
        editor = args.get("editor")
        if name == "stage.read":
            _keys(args, "editor")
            return _result("已读取当前预览。", _view(await self.current(editor)))
        if not args.get("baseRevision"):
            raise ValueError("请先 stage.read 并传入 baseRevision。")
        before = await self.current(editor, args["baseRevision"])
        plan = {k: v for k, v in args.items() if k not in ("editor", "baseRevision")}
        engine = None
        if editor == "map":
            engine = workbench_service(MapEditorEngine, self.ctx["dataDir"])
            engine.library.refresh()
        update = tasks._compile(editor, before, plan, engine)
        _validate_change(self.ctx, editor, before, update)
        after = await self.apply(before, update)
        if editor == "workbench":
            self.ctx.pop("modelDraft", None)
        return _result(
            f"已回读{tasks.EDITORS[editor]}预览，未写入实机。",
            _view(after),
            mutated=True,
            token=self.remember(before, after),
        )

    def _draft_raw(self, draft_id):
        if not isinstance(draft_id, str) or not draft_id:
            raise ValueError("缺少 draftId。")
        active_pid = str(self.ctx.get("projectId") or "").strip()
        if active_pid:
            draft, access_err = self.store.check_draft_project_access(draft_id, active_pid)
            if access_err is not None:
                code = str(access_err.get("code") or access_err.get("error") or "WRONG_PROJECT")
                raise ValueError(f"{code}: {access_err.get('detail') or '草稿不属于当前工程或无归属，已停止访问。'}")
        else:
            draft = self.store.get_draft(draft_id)
        if not draft or draft.get("status") != "ready" or not _parts(draft):
            raise ValueError("找不到可编辑的已保存草稿。")
        return draft

    def draft(self, draft_id, version=None):
        draft = self._draft_raw(draft_id)
        known = self.ctx.setdefault("_draftVersions", {})
        cur_vid = draft["versionId"]
        cur_rev = max(1, int(draft.get("revision") or 1))
        if cur_vid != known.get(draft_id, cur_vid) or (
            version is not None and version != cur_vid
        ):
            ov = draft.get("manualOverlay") if isinstance(draft.get("manualOverlay"), dict) else {}
            manual_note = "（检测到未保存人工修改）" if (ov.get("added") or ov.get("overrides") or ov.get("removed")) else ""
            raise ValueError(
                f"草稿版本已变化{manual_note}，当前 versionId={cur_vid}、revision={cur_rev}，请重新读取后再操作。"
            )
        known[draft_id] = cur_vid
        return draft

    async def query(self, name, args):
        if name == "model.list":
            _keys(args, "query", "limit")
            query, limit = args.get("query", ""), args.get("limit", 20)
            if not isinstance(query, str) or type(limit) is not int or not 1 <= limit <= 50:
                raise ValueError("query 应为字符串，limit 应为 1 到 50 的整数。")
            active_pid = self.ctx.get("projectId")
            if active_pid is None:
                matches = []
            else:
                matches = [
                    _draft_info(d)
                    for d in reversed(self.store.list_drafts(project_id=str(active_pid)))
                    if query.casefold() in (d["name"] + " " + d["draftId"]).casefold()
                    and d.get("status") == "ready"
                    and d.get("parts")
                ][:limit]
            return _result(f"已读取 {len(matches)} 份草稿。", {"drafts": matches})

        _keys(args, "draftId", "versionId", "cursor")
        reopen = name == "model.reopen"
        if reopen and (not args.get("draftId") or not args.get("versionId")):
            raise ValueError("请提供 draftId 和 versionId。")
        if reopen and "cursor" in args:
            raise ValueError("model.reopen 不支持 cursor 参数。")
        if not args and not self.ctx.get("modelDraft"):
            return _result("已读取画布模型。", _view(await self.current("workbench")))
        source = args or self.ctx["modelDraft"]
        draft_id = source.get("draftId")
        req_version = source.get("versionId")
        req_cursor = args.get("cursor")
        if reopen:
            if self.ctx.get("_modelStep"):
                raise ValueError("本轮正在展示其他模型，请另起一轮打开草稿。")
            current = self._draft_raw(draft_id)
            cur_vid = current["versionId"]
            cur_rev = max(1, int(current.get("revision") or 1))
            if req_version != cur_vid:
                hist = self.store.get_draft_version(draft_id, req_version)
                if not hist.get("ok"):
                    ov = current.get("manualOverlay") if isinstance(current.get("manualOverlay"), dict) else {}
                    manual_note = (
                        "（检测到未保存人工修改）"
                        if (ov.get("added") or ov.get("overrides") or ov.get("removed"))
                        else ""
                    )
                    raise ValueError(
                        f"草稿版本 {req_version} 不存在或已失效{manual_note}，"
                        f"当前 versionId={cur_vid}、revision={cur_rev}，请重新读取后再操作。"
                    )
                hist_parts = _parts({"parts": hist.get("parts") or []})
                hist_name = str(hist.get("name") or current["name"])
                hist_status = str(hist.get("status") or current.get("status") or "ready")
                preflight = hist.get("studioPlacementPreflight") or compute_studio_placement_preflight(hist_parts)
                # Keep historical reopen strictly read-only: do not overwrite ctx["modelDraft"],
                # ctx["_draftVersions"], current v2, or any unsaved manual overlay.
                data = {
                    "draftId": draft_id,
                    "versionId": hist["versionId"],
                    "name": hist_name,
                    "status": hist_status,
                    "partCount": len(hist_parts),
                    "parts": hist_parts,
                    "revision": hist["versionId"],
                    "draftRevision": None,
                    "currentVersionId": hist.get("currentVersionId") or cur_vid,
                    "currentRevision": hist.get("currentRevision") or cur_rev,
                    "isHistoricalVersion": True,
                    "readOnly": True,
                    "localSaved": True,
                    "previewRendered": False,
                    "studioApplied": False,
                    "studioPlacementPreflight": preflight,
                }
                return _result(
                    f"已按只读历史快照读取版本 {hist['versionId']}（当前版本 {cur_vid} 与未保存手改均保留，未回滚），等待客户端打开预览。",
                    data,
                )
            draft = self.draft(draft_id, req_version)
            self.ctx["modelDraft"] = draft
            data = {
                **_draft_info(draft),
                "parts": draft["parts"],
                "revision": draft["versionId"],
                "isHistoricalVersion": False,
            }
            return _result("已读取草稿，等待客户端打开。", data)

        # model.inspect: read-only, exposes manual edits/version drift, metadata refs, and version-bound pagination.
        current = self._draft_raw(draft_id)

        def _paginate_parts(all_parts: list, d_id: str, v_id: str, cursor_raw) -> tuple[list, int, bool, str | None]:
            total = len(all_parts)
            offset = 0
            if cursor_raw is not None and str(cursor_raw).strip() != "":
                parts_tok = str(cursor_raw).strip().split(":")
                if len(parts_tok) != 4 or parts_tok[0] != "mp1" or not parts_tok[3].isdigit():
                    raise ValueError(f"STALE_CURSOR: 无效游标格式 {cursor_raw}")
                _, c_did, c_vid, c_off = parts_tok
                if c_did != d_id or c_vid != v_id:
                    raise ValueError("STALE_CURSOR: 草稿或版本已变化，请从首页重新读取。")
                offset = int(c_off)
                if offset < 0 or offset >= total:
                    raise ValueError("STALE_CURSOR: 游标偏移越界。")
            # Cap each page to <=45 parts and <=8500 JSON bytes so loop.summarize never truncates ProbePart names.
            page: list = []
            used_bytes = 0
            for item in all_parts[offset : offset + 45]:
                item_sz = len(encode(item)) + 2
                if page and used_bytes + item_sz > 8500:
                    break
                page.append(item)
                used_bytes += item_sz
            next_off = offset + len(page)
            has_more = next_off < total
            next_cursor = f"mp1:{d_id}:{v_id}:{next_off}" if has_more else None
            return page, total, has_more, next_cursor

        def _meta_fields(obj: dict) -> dict:
            mats = obj.get("materials") if isinstance(obj.get("materials"), dict) else {}
            rig_obj = obj.get("rig") if isinstance(obj.get("rig"), dict) else {}
            return {
                "materials": mats,
                "materialRefs": sorted(mats.keys()),
                "rig": rig_obj,
                "rigRef": {
                    "rigType": rig_obj.get("rigType") or "None",
                    "boneCount": len(rig_obj.get("bones") or []),
                    "socketCount": len(rig_obj.get("sockets") or obj.get("vfxSockets") or []),
                },
                **({"toonProfile": obj["toonProfile"]} if isinstance(obj.get("toonProfile"), dict) else {}),
                **({"meshSource": obj["meshSource"]} if isinstance(obj.get("meshSource"), dict) else {}),
            }

        if req_version is not None and req_version != current["versionId"]:
            hist = self.store.get_draft_version(draft_id, req_version)
            if not hist.get("ok"):
                raise ValueError(
                    f"草稿版本 {req_version} 不存在；当前 versionId={current['versionId']}、revision={max(1, int(current.get('revision') or 1))}。"
                )
            page_parts, total_parts, has_more, next_cursor = _paginate_parts(
                hist["parts"], draft_id, hist["versionId"], req_cursor
            )
            hist_state = ((hist.get("version") or {}).get("state")) or {}
            data = {
                "draftId": draft_id,
                "versionId": hist["versionId"],
                "name": hist["name"],
                "status": hist["status"],
                "partCount": total_parts,
                "totalParts": total_parts,
                "returnedParts": len(page_parts),
                "hasMore": has_more,
                "nextCursor": next_cursor,
                "parts": page_parts,
                "revision": hist["versionId"],
                "draftRevision": None,
                "currentVersionId": hist["currentVersionId"],
                "currentRevision": hist["currentRevision"],
                "isHistoricalVersion": True,
                "localSaved": True,
                "previewRendered": False,
                "studioApplied": False,
                "studioPlacementPreflight": hist["studioPlacementPreflight"],
                **_meta_fields(hist_state),
            }
            res = _result(f"已只读读取历史版本 {hist['versionId']}。", data)
            if next_cursor:
                res["nextCursor"] = next_cursor
                res["hasMore"] = True
            return res

        known = self.ctx.setdefault("_draftVersions", {})
        prev_known = known.get(draft_id)
        version_changed = prev_known is not None and prev_known != current["versionId"]
        known[draft_id] = current["versionId"]
        page_parts, total_parts, has_more, next_cursor = _paginate_parts(
            current["parts"], draft_id, current["versionId"], req_cursor
        )
        data = {
            **_draft_info(current),
            "partCount": total_parts,
            "totalParts": total_parts,
            "returnedParts": len(page_parts),
            "hasMore": has_more,
            "nextCursor": next_cursor,
            "parts": page_parts,
            "revision": current["versionId"],
            "isHistoricalVersion": False,
            **_meta_fields(current),
        }
        if version_changed:
            data["versionChanged"] = True
            data["previousKnownVersionId"] = prev_known
        msg = "已读取保存的模型（检测到版本已更新，请基于当前版本修改）。" if version_changed else "已读取保存的模型。"
        if has_more:
            msg += f"（共 {total_parts} 件，当前返回 {len(page_parts)} 件，请传 cursor 继续读取。）"
        res = _result(msg, data)
        res["totalParts"] = total_parts
        res["returnedParts"] = len(page_parts)
        res["hasMore"] = has_more
        if next_cursor:
            res["nextCursor"] = next_cursor
        return res

    async def frame(self, step, title, parts, editing, base_revision):
        ctx = self.ctx
        self.check()
        self.sent = step > 0
        event = {
            "type": "model_frame",
            "turnId": ctx.get("turnId") or ctx["runId"],
            "runId": ctx["runId"],
            "callId": ctx["callId"],
            "sessionId": ctx["sessionId"],
            "seq": step,
            "draftId": "preview_" + ctx["runId"],
            "revision": digest(parts),
            "projectId": ctx["projectId"],
            "step": step,
            "title": title,
            "parts": parts,
            "label": "调整模型" if editing else "创建模型",
            "editing": editing,
            "baseRevision": base_revision,
        }
        ack = await ctx["emit"](event)
        # The opted-in websocket sender awaits model_frame_ack and raises on NACK/timeout.
        if ack is False or (
            isinstance(ack, dict)
            and (
                ack.get("ok") is not True
                or any(ack[k] != event[k] for k in ("runId", "turnId", "step", "seq", "draftId") if k in ack)
            )
        ):
            raise ValueError("建模画面未确认。")
        revision = ack.get("revision") if isinstance(ack, dict) else None
        if revision and (
            (step and revision == base_revision) or (not step and base_revision and revision != base_revision)
        ):
            raise ValueError("建模画面版本不符。")
        self.sent = False
        ack_confirmed = (
            isinstance(ack, dict)
            and ack.get("ok") is True
            and all(ack.get(k) == event[k] for k in ("runId", "turnId", "step", "seq", "draftId") if k in ack)
        )
        if step >= 1 and parts and ack_confirmed:
            ctx["_previewFrameAcked"] = True
            timing = ctx.setdefault("timing", {})
            if "firstPreviewAckMonotonic" not in timing:
                timing["firstPreviewAckMonotonic"] = time.monotonic()
                timing["firstPreviewAckCallId"] = ctx.get("callId")
                timing["firstPreviewAckSeq"] = step
        if step >= 1 and parts and ack_confirmed and ack.get("visible") is True:
            ctx["canvasVisible"] = True
            timing = ctx.setdefault("timing", {})
            if "firstVisibleMonotonic" not in timing:
                timing["firstVisibleMonotonic"] = time.monotonic()
        if step:
            self.mutated = True
            ctx["_modelStep"] = step
        self.check()
        return revision

    async def model(self, name, args):
        ctx = self.ctx
        create = name == "model.create"
        key = "parts" if create else "edits"
        if create:
            _keys(args, "title", "parts", "batches")
        else:
            _keys(args, "edits", "batches", "baseRevision", "draftId", "versionId")
        batches = args.get("batches", [args.get(key)])
        if (
            (key in args) == ("batches" in args)
            or not isinstance(batches, list)
            or not 1 <= len(batches) <= 32
        ):
            raise ValueError(f"请提供 {key} 或 1 到 32 组 batches。")
        frames = ctx.get("modelFrames") is True
        step = ctx.get("_modelStep", 0)
        source = ctx.get("modelDraft")
        if create and (source or step):
            raise ValueError("当前任务已有模型，请使用 model.patch 追加修改。")
        if "draftId" in args:
            if source and source["draftId"] != args["draftId"]:
                raise ValueError("不能切换正在编辑的模型。")
            if not args.get("versionId") and args["draftId"] not in ctx.get("_draftVersions", {}):
                raise ValueError("请先 model.inspect 读取要修改的草稿版本。")
            source = self.draft(args["draftId"], args.get("versionId"))
        elif source:
            source = self.draft(source["draftId"], source["versionId"])
        elif "versionId" in args:
            raise ValueError("使用 versionId 时需要 draftId。")

        before = self.stages.get("workbench")
        if before or (not create and not source):
            before = await self.current("workbench")
        if before and (create or (source and not step)) and before.get("dirty"):
            raise ValueError("请先保存当前画布。")
        if before and any(_target(before)) and not source and not create:
            raise ValueError("已绑定场景对象，请用 stage.edit 保留原目标。")
        origin = {} if create else source or before
        revision = origin.get("versionId") if source else (origin.get("revision") or origin.get("versionId"))
        if ("baseRevision" in args and args["baseRevision"] != revision) or (
            "versionId" in args and args["versionId"] != origin.get("versionId")
        ):
            raise ValueError("模型版本不符。")
        title = args.get("title") if create else origin.get("name") or origin.get("title")
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 80:
            raise ValueError("模型标题应为 1 到 80 个字符。")
        title = title.strip()
        parts = [] if create else _parts(origin)
        previews = []
        for batch in batches:
            if not isinstance(batch, list) or not 1 <= len(batch) <= 256:
                raise ValueError("每批须包含 1 到 256 项。")
            if create:
                if any(not isinstance(p, dict) or "index" in p for p in batch):
                    raise ValueError("创建时请提供不含 index 的完整部件。")
                batch = [dict(p, index="new") for p in batch]
            updated = tasks.apply_part_edits(parts, {"edits": batch})
            if not create:
                _validate_change(ctx, "workbench", {"parts": parts}, {"parts": updated})
            previews.append(updated)
            parts = updated

        # Reject invalid geometry before the first frame, including a late invalid batch.
        if not all(
            0.05
            < max(p["pos"][i] + p["size"][i] / 2 for p in parts)
            - min(p["pos"][i] - p["size"][i] / 2 for p in parts)
            <= 500
            for i in range(3)
        ):
            raise ValueError("模型尺寸超出草稿范围。")
        meta = {
            **origin,
            "sockets": origin.get("vfxSockets", origin.get("sockets")),
            "projectId": ctx.get("projectId"),
            "taskId": ctx.get("taskId") or ctx.get("turnId") or ctx.get("runId"),
            "operationId": ctx.get("operationId") or ctx.get("runId"),
        }
        if not create and isinstance(origin.get("meshSource"), dict):
            meta["meshSource"] = invalidate_mesh_source_if_geometry_changed(
                origin["meshSource"],
                origin.get("parts") or [],
                parts,
                parent_draft_id=str(origin.get("draftId") or ""),
                parent_version_id=str(origin.get("versionId") or ""),
            )
        after = None
        if frames:
            ctx["_previewFrameAcked"] = False
            editing = not create and (not source or bool(step))
            base = (before or {}).get("revision", "")
            frame_revision = base or ctx.get("_frameRevision", "")
            if not step:
                frame_revision = await self.frame(0, title, origin.get("parts", []), editing, base) or base
            for preview in previews:
                if before and before.get("draftId"):
                    self.check_version(before)
                if source:
                    self.check_version(source)
                step += 1
                frame_revision = await self.frame(step, title, preview, editing, frame_revision)
            ctx["_frameRevision"] = frame_revision
            if self.control and (before or self.control.ui_state.get("connected")):
                after = await self.snapshot("workbench")
                if (
                    after["parts"] != parts
                    or after["title"] != title
                    or any(_target(after))
                    or (frame_revision and after["revision"] != frame_revision)
                    or after["revision"] == base
                ):
                    raise ValueError("建模回读与提交不符，已停止保存。")
                self.stages["workbench"] = after
        elif before and create and ctx.get("origin") == "voice":
            after = before
            for i, preview in enumerate(previews):
                self.check()
                self.sent = True
                actual = await tasks.stage_command(
                    self.control,
                    "agent.stage_apply",
                    dict(
                        editor="workbench",
                        revision=after["revision"],
                        jobId=ctx["runId"],
                        beginBuild=i == 0,
                        buildTitle=title,
                        label="创建模型",
                        parts=preview,
                    ),
                )
                if (
                    actual.get("parts") != preview
                    or actual.get("revision") == after["revision"]
                    or (actual.get("project"), actual.get("session")) != self.scope[:2]
                    or any(_target(actual))
                ):
                    raise ValueError("建模预览回读不匹配。")
                after = actual
                self.sent, self.mutated = False, True
            self.stages["workbench"] = after
        elif before and not source and not create:
            after = before
            for preview in previews:
                after = await self.apply(after, {"parts": preview})

        self.check()
        if before and before.get("draftId"):
            self.check_version(before)
        if source and self.draft(source["draftId"], source["versionId"]) != source:
            raise ValueError("原草稿已变化，已停止保存。")
        self.sent = True
        saved = save_model(title, parts, meta, manager=self.store)
        self.sent, self.mutated = False, True
        ctx.setdefault("timing", {})["savedAtMonotonic"] = time.monotonic()
        ctx.setdefault("_draftProjects", {})[saved["draftId"]] = ctx.get("projectId")
        ctx.setdefault("_draftVersions", {})[saved["draftId"]] = saved["versionId"]
        saved_link = {
            "projectId": ctx.get("projectId"),
            "taskId": ctx.get("taskId") or ctx.get("turnId") or ctx.get("runId"),
            "operationId": ctx.get("operationId") or ctx.get("runId"),
            "draftId": saved["draftId"],
            "draftVersionId": saved["versionId"],
        }
        ctx["savedDraft"] = saved_link
        ctx["modelDraft"] = saved
        ctx["draftSaved"] = True
        ctx["previewBound"] = False
        ctx.setdefault("canvasVisible", None)
        ctx["placedInStudio"] = False
        ctx["recoveryAvailable"] = True
        ctx["bindError"] = None
        persist_progress = ctx.get("persistProgress")
        if callable(persist_progress):
            persist_progress(
                {
                    **saved_link,
                    "name": saved["name"],
                    "partCount": len(saved.get("parts") or []),
                    "draftSaved": True,
                    "previewBound": False,
                    "canvasVisible": ctx.get("canvasVisible"),
                    "placedInStudio": False,
                    "recoveryAvailable": True,
                    "mutated": True,
                }
            )
        if after and (frames or (create and ctx.get("origin") == "voice")):
            self.sent = True
            try:
                await tasks.stage_command(
                    self.control,
                    "agent.bind_draft",
                    dict(
                        editor="workbench",
                        jobId=ctx["runId"],
                        revision=after["revision"],
                        draftId=saved["draftId"],
                        versionId=saved["versionId"],
                    ),
                )
                after = await self.snapshot("workbench")
                if (
                    after.get("parts") != parts
                    or after.get("dirty")
                    or after.get("draftId") != saved["draftId"]
                    or after.get("versionId") != saved["versionId"]
                ):
                    raise ValueError("已保存草稿，画布绑定待核对。")
                after["buildJob"] = ctx["runId"]
                ctx["previewBound"] = True
                self.stages["workbench"] = after
                self.sent = False
            except Exception as bind_exc:
                self.sent = False
                bind_error = str(bind_exc) or "画布连接失败"
                ctx["previewBound"] = False
                ctx["bindError"] = bind_error
                ctx["recoveryAvailable"] = True
                draft_info = _draft_info(saved)
                preflight = draft_info["studioPlacementPreflight"]
                partial_data = {
                    **draft_info,
                    **saved_link,
                    "revision": saved["versionId"],
                    "rendered": False,
                    "batches": len(batches),
                    "draftSaved": True,
                    "localSaved": True,
                    "previewBound": False,
                    "previewRendered": False,
                    "canvasVisible": ctx.get("canvasVisible"),
                    "placedInStudio": False,
                    "studioApplied": False,
                    "bindError": bind_error,
                    "recoveryAvailable": True,
                }
                pf_note = "" if preflight["compatible"] else f"（Studio 直接入场预检未通过：{preflight['reason']}）"
                return {
                    **_result(
                        f"草稿已保存，画布连接失败：{bind_error}{pf_note}",
                        partial_data,
                        mutated=True,
                        ok=False,
                    ),
                    "status": "partial",
                    **saved_link,
                    "draftSaved": True,
                    "localSaved": True,
                    "previewBound": False,
                    "previewRendered": False,
                    "canvasVisible": ctx.get("canvasVisible"),
                    "placedInStudio": False,
                    "studioApplied": False,
                    "studioPlacementPreflight": preflight,
                    "bindError": bind_error,
                    "recoveryAvailable": True,
                }
        rendered = bool(ctx.get("_previewFrameAcked")) or (after is not None and not frames)
        draft_info = _draft_info(saved)
        preflight = draft_info["studioPlacementPreflight"]
        data = {
            **draft_info,
            **saved_link,
            "revision": saved["versionId"],
            "rendered": rendered,
            "batches": len(batches),
            "draftSaved": True,
            "localSaved": True,
            "previewBound": bool(ctx.get("previewBound")),
            "previewRendered": bool(rendered),
            "canvasVisible": ctx.get("canvasVisible"),
            "placedInStudio": False,
            "studioApplied": False,
            "bindError": ctx.get("bindError"),
            "recoveryAvailable": True,
        }
        if after:
            data["stageRevision"] = after["revision"]
        message = "已回读本地草稿及预览" if rendered else "已回读本地草稿，待显示"
        pf_note = "" if preflight["compatible"] else f"（Studio 直接入场预检未通过：{preflight['reason']}）"
        return {
            **_result(
                f"{message}「{title}」共 {len(parts)} 个部件，未写入实机。{pf_note}",
                data,
                mutated=True,
                token=self.remember(before, after),
            ),
            **saved_link,
            "draftSaved": True,
            "localSaved": True,
            "previewBound": bool(ctx.get("previewBound")),
            "previewRendered": bool(rendered),
            "canvasVisible": ctx.get("canvasVisible"),
            "placedInStudio": False,
            "studioApplied": False,
            "studioPlacementPreflight": preflight,
            "bindError": ctx.get("bindError"),
            "recoveryAvailable": True,
        }


async def invoke(agent, name, args, ctx) -> dict:
    call = _Call(agent, ctx)
    try:
        call.check()
        if name not in SCHEMAS or not isinstance(args, dict):
            raise ValueError("未知工作台工具或无效参数。")
        if name.startswith("stage.") or name == "model.undo":
            return await call.stage(name, args)
        if name in ("model.create", "model.patch"):
            return await call.model(name, args)
        return await call.query(name, args)
    except ValueError as exc:
        reason = str(exc)
    except (
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OverflowError,
        OSError,
        RuntimeError,
        sqlite3.Error,
    ):
        reason = "工作台参数或回读无效，请检查当前草稿。"
    status = "unknown" if call.sent else "partial" if call.mutated else "rejected"
    if call.sent:
        reason += " 提交结果未确认，请回读，勿重复执行。"
    err_data = {}
    extra = {}
    saved = call.ctx.get("modelDraft")
    if isinstance(saved, dict) and saved.get("draftId"):
        saved_link = call.ctx.get("savedDraft") or {
            "projectId": call.ctx.get("projectId"),
            "taskId": call.ctx.get("taskId") or call.ctx.get("turnId") or call.ctx.get("runId"),
            "operationId": call.ctx.get("operationId") or call.ctx.get("runId"),
            "draftId": saved["draftId"],
            "draftVersionId": saved.get("versionId"),
        }
        draft_info = _draft_info(saved)
        extra = {
            **saved_link,
            "draftSaved": True,
            "localSaved": True,
            "previewBound": bool(call.ctx.get("previewBound")),
            "previewRendered": bool(call.ctx.get("previewBound") and call.ctx.get("canvasVisible")),
            "canvasVisible": call.ctx.get("canvasVisible"),
            "placedInStudio": bool(call.ctx.get("placedInStudio", False)),
            "studioApplied": bool(call.ctx.get("placedInStudio", False)),
            "studioPlacementPreflight": draft_info["studioPlacementPreflight"],
            "bindError": call.ctx.get("bindError") or reason,
            "recoveryAvailable": True,
        }
        err_data = {**draft_info, **extra}
    return {**_result(reason, err_data, mutated=call.mutated, ok=False), "status": status, **extra}
