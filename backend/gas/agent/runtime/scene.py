"""Model-directed Edit tools. All Studio reads and writes use a pinned StudioBridge."""

from __future__ import annotations

import json
import math
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from ...engines.studio_bridge import StudioBridge, _luau_long_quote, is_studio_reachable
from .contracts import digest as _digest, encode as _encode
from . import evidence as _evidence
from .scene_luau import SCRIPT

SCHEMAS: dict[str, str] = {
    "scene.inspect": (
        '{} reads pinned picks or Studio selection, or {"modelId":"..."} reads a created model. '
        "Use returned parts[].id and fingerprint verbatim for patch."
    ),
    "scene.overview": (
        '{"root?":"Workspace","maxDepth?":3,"maxItems?":120} reads live Studio hierarchy, '
        "class counts, spatial bounds, terrain flag, and basic Lighting parameters (read-only)."
    ),
    "scene.probe": (
        '{"kind":"ground|raycast|overlap","origin":[x,y,z],"direction?":[x,y,z],'
        '"distance?":256,"radius?":8,"size?":[x,y,z],"ignorePaths?":["..."],"maxHits?":32} '
        "queries ground height, raycast occlusion, or spatial overlap in Studio (read-only)."
    ),
    "scene.capture": (
        '{"label?":"...","cameraPosition?":[x,y,z],"lookAtPosition?":[x,y,z]} '
        "captures the latest live Studio viewport image and saves it as verifiable evidence (read-only)."
    ),
    "scene.create": (
        '{"name":"model name","parts":[{"name":"part name","size":[x,y,z],"position":[x,y,z]}]}. '
        "Design all 1-96 parts yourself in world studs (center, Y up). Optional per part: "
        "shape Block|Ball|Cylinder (axis X)|Wedge|CornerWedge, rotation [x,y,z] XYZ degrees, "
        'color "#RRGGBB", material Roblox enum name, transparency 0..1, canCollide bool, '
        'light {"color":"#RRGGBB","brightness":2,"range":12}. Anchored. No code.'
    ),
    "scene.patch": (
        '{"changes":[{"id":"...","fingerprint":"...","set":{"color":"#FFFFFF"}}]}. '
        "One inspected selection or created model per batch. Only changed fields: position, "
        "rotation, size, color, material, transparency, canCollide. Same formats as create."
    ),
    "scene.undo": '{"undoToken":"..."} restores one verified batch in this project and session.',
}

Json = dict[str, Any]
_FIELDS = {"position", "rotation", "size", "color", "material", "transparency", "canCollide"}
_LIMIT = 96


def _check(condition: Any, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _number(v: Any, lo: float, hi: float) -> bool:
    return type(v) in (float, int) and lo <= v <= hi and math.isfinite(v)


def _name(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip()) and v.isprintable() and len(v.encode()) <= 100


def _color(v: Any) -> bool:
    return isinstance(v, str) and bool(re.fullmatch(r"#[0-9a-fA-F]{6}", v))


def _fields(values: Json) -> None:
    bounds = {"size": (0.01, 2048), "position": (-100000, 100000), "rotation": (-3600, 3600)}
    for k, v in values.items():
        if k in bounds:
            _check(
                isinstance(v, list) and len(v) == 3 and all(_number(n, *bounds[k]) for n in v),
                f"{k} requires three numbers in {bounds[k]}",
            )
        elif k == "color":
            _check(_color(v), "color requires #RRGGBB")
        elif k == "material":
            _check(isinstance(v, str) and re.fullmatch("[A-Za-z]{1,40}", v), "Invalid material")
        elif k == "transparency":
            _check(_number(v, 0, 1), "Invalid transparency")
        elif k == "canCollide":
            _check(type(v) is bool, "canCollide must be boolean")


def _validate(name: str, args: Json) -> None:
    _check(name in SCHEMAS and isinstance(args, dict), "Invalid scene tool or arguments")
    if name == "scene.inspect":
        _check(not args or (set(args) == {"modelId"} and _name(args["modelId"])), SCHEMAS[name])
    elif name == "scene.overview":
        _check(set(args) <= {"root", "maxDepth", "maxItems"}, SCHEMAS[name])
        if "root" in args:
            _check(isinstance(args["root"], str) and 1 <= len(args["root"]) <= 240, "Invalid overview root")
        if "maxDepth" in args:
            _check(type(args["maxDepth"]) is int and 1 <= args["maxDepth"] <= 6, "maxDepth must be 1..6")
        if "maxItems" in args:
            _check(type(args["maxItems"]) is int and 1 <= args["maxItems"] <= 300, "maxItems must be 1..300")
    elif name == "scene.probe":
        _check(
            set(args) <= {"kind", "origin", "direction", "distance", "radius", "size", "ignorePaths", "maxHits"}
            and "origin" in args,
            SCHEMAS[name],
        )
        kind = args.get("kind", "ground")
        _check(kind in ("ground", "raycast", "overlap"), "kind must be ground, raycast, or overlap")
        orig = args["origin"]
        _check(isinstance(orig, list) and len(orig) == 3 and all(_number(n, -100000, 100000) for n in orig), "Invalid origin")
        if kind == "raycast":
            direction = args.get("direction")
            _check(
                isinstance(direction, list)
                and len(direction) == 3
                and all(_number(n, -100000, 100000) for n in direction)
                and any(abs(n) > 1e-6 for n in direction),
                "raycast requires non-zero direction [x,y,z]",
            )
        if "distance" in args:
            _check(_number(args["distance"], 0.1, 10000), "distance must be 0.1..10000")
        if "radius" in args:
            _check(_number(args["radius"], 0.1, 2000), "radius must be 0.1..2000")
        if "size" in args:
            sz = args["size"]
            _check(isinstance(sz, list) and len(sz) == 3 and all(_number(n, 0.1, 2048) for n in sz), "Invalid size")
        if "ignorePaths" in args:
            ig = args["ignorePaths"]
            _check(isinstance(ig, list) and len(ig) <= 32 and all(isinstance(x, str) and len(x) <= 240 for x in ig), "Invalid ignorePaths")
        if "maxHits" in args:
            _check(type(args["maxHits"]) is int and 1 <= args["maxHits"] <= 64, "maxHits must be 1..64")
    elif name == "scene.capture":
        _check(set(args) <= {"label", "cameraPosition", "lookAtPosition"}, SCHEMAS[name])
        if "label" in args:
            _check(isinstance(args["label"], str) and len(args["label"]) <= 120, "Invalid label")
        for vec_key in ("cameraPosition", "lookAtPosition"):
            if vec_key in args:
                v = args[vec_key]
                _check(isinstance(v, list) and len(v) == 3 and all(_number(n, -100000, 100000) for n in v), f"Invalid {vec_key}")
    elif name == "scene.undo":
        _check(
            set(args) == {"undoToken"}
            and isinstance(args["undoToken"], str)
            and re.fullmatch("scene_[0-9a-f]{32}", args["undoToken"]),
            SCHEMAS[name],
        )
    elif name == "scene.create":
        _check(
            set(args) == {"name", "parts"}
            and _name(args["name"])
            and isinstance(args["parts"], list)
            and 1 <= len(args["parts"]) <= _LIMIT,
            SCHEMAS[name],
        )
        for part in args["parts"]:
            _check(
                isinstance(part, dict)
                and {"name", "position", "size"} <= set(part) <= _FIELDS | {"name", "shape", "light"}
                and _name(part["name"]),
                SCHEMAS[name],
            )
            _fields(part)
            _check(
                part.get("shape", "Block") in ("Block", "Ball", "Cylinder", "Wedge", "CornerWedge"),
                "Invalid shape",
            )
            if "light" in part:
                light = part["light"]
                _check(
                    isinstance(light, dict)
                    and set(light) == {"color", "brightness", "range"}
                    and _color(light["color"])
                    and _number(light["brightness"], 0, 100)
                    and _number(light["range"], 0, 60),
                    "Invalid PointLight",
                )
    else:
        _check(
            set(args) == {"changes"}
            and isinstance(args["changes"], list)
            and 1 <= len(args["changes"]) <= _LIMIT,
            SCHEMAS[name],
        )
        seen = set()
        for c in args["changes"]:
            _check(
                isinstance(c, dict)
                and set(c) == {"id", "fingerprint", "set"}
                and _name(c["id"])
                and c["id"] not in seen
                and _name(c["fingerprint"])
                and isinstance(c["set"], dict)
                and c["set"]
                and set(c["set"]) <= _FIELDS,
                SCHEMAS[name],
            )
            _fields(c["set"])
            seen.add(c["id"])


async def _target(bridge: StudioBridge) -> Json:
    studios = await bridge.list_studios(poll_attempts=2, poll_delay=0.2, use_cache_ttl=0)
    live = [s for s in studios if is_studio_reachable(s)]
    _check(len(live) == 1 and live[0].get("mode") == "Edit", "请只打开一个可编辑的 Studio 工程并停止试玩。")
    st = live[0]
    return dict(
        studioId=str(st["id"]),
        studioFile=st.get("file") or st.get("name") or st.get("placeName") or "",
        studioTarget={k: st.get(k) for k in ("file", "name", "placeName", "placeId", "universeId")},
    )


async def _execute(bridge: StudioBridge, sid: str, payload: Json) -> Json:
    request = _digest(payload)
    encoded = _luau_long_quote(_encode(dict(payload, request=request, limit=_LIMIT)))
    script = 'local q=game:GetService("HttpService"):JSONDecode(' + encoded + ")\n" + SCRIPT
    raw = await bridge.execute_luau(script, studio_id=sid, datamodel_type="Edit", timeout=25)
    _check(
        isinstance(raw, dict) and raw.get("request") == request and type(raw.get("ok")) is bool,
        "未收到与本次操作匹配的 Studio 回执。",
    )
    return raw


async def bind(bridge: StudioBridge) -> dict:
    target = await _target(bridge)
    result = await _execute(bridge, target["studioId"], {"op": "bind"})
    _check(
        result["ok"] and result.get("identity") and isinstance(result.get("selection"), list),
        result.get("error", "Studio 身份读取失败。"),
    )
    _check(await _target(bridge) == target, "Studio 工程已切换。")
    return dict(target, sceneIdentity=result["identity"], sceneSelection=result["selection"])


def _picks(ctx: Json) -> list[Json]:
    picks = []
    for pick in ctx["selection"]:
        anchor = pick.get("anchor") or {}
        _check(
            pick.get("project_id", ctx["projectId"]) == ctx["projectId"]
            and anchor.get("studioId", ctx["studioId"]) == ctx["studioId"]
            and anchor.get("kind") == "roblox_studio",
            "选区不属于当前 Studio 工程。",
        )
        primary = anchor.get("primary") or {}
        obj = primary.get("hitInstance") or primary.get("ownerModel") or {}
        path = obj.get("fullName")
        _check(isinstance(path, str) and path.startswith("Workspace."), "选区没有有效的 Studio 路径。")
        picks.append(dict(path=path, className=obj.get("className"), id=obj.get("objectId")))
    return picks


def _rows(state: Json) -> dict[str, Json]:
    return {p["id"]: p for p in state["parts"]}


def _scope(ids: list[str]) -> Json:
    return dict(ids=ids, debug=any(i.startswith("debug:") for i in ids))


def _view(state: Json, binding: Json, scope: Json, selection: list) -> Json:
    model = scope.get("modelId")
    version = _digest([binding, scope, selection, state])
    fields = _FIELDS | {"name", "className", "id", "path", "locked", "anchored", "shape", "light"}
    parts = []
    for p in state["parts"]:
        part = {k: v for k, v in p.items() if k in fields}
        part["fingerprint"] = ("m" if model else "s") + _digest([version, p["id"]])[:24]
        parts.append(part)
    data = dict(parts=parts, count=len(parts))
    if model:
        data["modelId"] = model
    return data


def _patch_scope(ctx: Json, changes: list[Json]) -> Json:
    c = changes[0]
    if c["fingerprint"].startswith("m"):
        return {"modelId": c["id"].rsplit("_", 1)[0]}
    picks = _picks(ctx)
    return {"picks": picks} if picks else {}


def _check_patch(plan: Json, after: Json) -> bool:
    """Studio checks requested values. Independently compare everything outside that delta."""
    before, live = _rows(plan["before"]), _rows(after)
    if before.keys() != live.keys() or plan["before"].get("model") != after.get("model"):
        return False
    expected = dict(before)
    for c in plan["changes"]:
        key = c["id"]
        if "restore" in c:
            expected[key] = c["restore"]
            continue
        allowed = set(c["set"])
        if "color" in allowed:
            allowed.add("rgb")
        if allowed & {"position", "rotation"}:
            allowed.add("frame")
        expected[key] = {**before[key], **{k: live[key][k] for k in allowed}, "revision": plan["token"]}
    return expected == live


def _undo_plan(original: Json) -> Json:
    plan, after = original["plan"], original["after"]
    if plan["action"] == "create":
        return dict(action="remove", before=after, scope=plan["scope"])
    _check(plan["action"] == "patch", "不能撤销撤销操作。")
    before, current = _rows(plan["before"]), _rows(after)
    changes = [dict(c, restore=before[c["id"]]) for c in plan["changes"]]
    ids = sorted(c["id"] for c in changes)
    return dict(action="restore", scope=_scope(ids), changes=changes, expected=[current[i] for i in ids])


class _Scene:
    def __init__(self, bridge: StudioBridge, ctx: Json):
        self.bridge = bridge
        self.ctx = ctx
        self.target = {k: ctx[k] for k in ("studioId", "studioFile", "studioTarget")}
        self.binding = {**self.target, **{k: ctx[k] for k in ("projectId", "sessionId", "sceneIdentity")}}
        self.selection = ctx["sceneSelection"]
        self.sid = ctx["studioId"]
        _check(
            all(ctx[k] for k in ("projectId", "sessionId", "studioId", "sceneIdentity")),
            "未绑定 Studio 工程。",
        )

    async def guard(self, *, reconciling: bool = False) -> None:
        _check(await _target(self.bridge) == self.target, "Studio 实例或工程已切换。")
        if not reconciling:
            _check(self.ctx["context_ok"](), "工程、会话或指令已改变。")

    async def read(self, scope: Json) -> Json:
        await self.guard()
        result = await _execute(
            self.bridge,
            self.sid,
            dict(op="read", scope=scope, identity=self.binding["sceneIdentity"], selection=self.selection),
        )
        _check(result["ok"], result.get("error", "读取失败。"))
        _check(self.ctx["context_ok"](), "工程、会话或指令已改变。")
        return result

    async def inspect(self, args: Json) -> Json:
        scope = args or ({"picks": _picks(self.ctx)} if self.ctx["selection"] else {})
        result = await self.read(scope)
        state = result["state"]
        _check(not args or state.get("model"), "未找到指定模型。")
        data = _view(state, self.binding, scope, self.selection)
        data["focus"] = result.get("focus")
        return dict(
            ok=True,
            mutated=False,
            verified=True,
            data=data,
            status="verified",
            evidence=dict(studioId=self.sid, fingerprint=_digest(state)),
            summary=f"已读取 Studio 选区的 {data['count']} 个部件。",
        )

    async def overview(self, args: Json) -> Json:
        await self.guard()
        payload = {
            "op": "overview",
            "identity": self.binding["sceneIdentity"],
            "root": args.get("root", "Workspace"),
            "maxDepth": args.get("maxDepth", 3),
            "maxItems": args.get("maxItems", 120),
        }
        res = await _execute(self.bridge, self.sid, payload)
        await self.guard()
        _check(res.get("ok") is True, res.get("error", "Studio 场景概览读取失败。"))
        data = {k: v for k, v in res.items() if k not in ("ok", "request")}
        return dict(
            ok=True,
            mutated=False,
            verified=True,
            status="verified",
            data=data,
            evidence=dict(studioId=self.sid, fingerprint=_digest(data)),
            summary=f"已读取场景概览：{data.get('totalInstances', 0)} 个实例。",
        )

    async def probe(self, args: Json) -> Json:
        await self.guard()
        payload = {"op": "probe", "identity": self.binding["sceneIdentity"], "kind": args.get("kind", "ground"), **args}
        res = await _execute(self.bridge, self.sid, payload)
        await self.guard()
        _check(res.get("ok") is True, res.get("error", "Studio 空间探测失败。"))
        data = {k: v for k, v in res.items() if k not in ("ok", "request")}
        hit_label = "命中目标" if data.get("hit") else "未命中"
        return dict(
            ok=True,
            mutated=False,
            verified=True,
            status="verified",
            data=data,
            evidence=dict(studioId=self.sid, fingerprint=_digest(data)),
            summary=f"已完成 {data.get('kind', 'probe')} 探测（{hit_label}）。",
        )

    async def capture(self, args: Json, *, agent: Any = None) -> Json:
        await self.guard()
        cam_pos = args.get("cameraPosition")
        look_at = args.get("lookAtPosition")
        label = str(args.get("label") or "").strip()
        raw_bytes: bytes | None = None
        source = "studio_bridge"
        errors: list[str] = []

        if hasattr(self.bridge, "capture_image"):
            tmp_dir = Path(self.ctx["dataDir"]) / "evidence" / "_tmp"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            tmp_file = tmp_dir / f"cap_{_digest([self.sid, label, cam_pos, look_at])[:12]}.png"
            try:
                out = await self.bridge.capture_image(
                    tmp_file,
                    studio_id=self.sid,
                    camera_position=cam_pos,
                    look_at_position=look_at,
                )
                out_path = Path(out)
                if out_path.is_file():
                    raw_bytes = out_path.read_bytes()
                    out_path.unlink(missing_ok=True)
            except Exception as exc:
                errors.append(f"capture_image: {exc}")
                tmp_file.unlink(missing_ok=True)

        if not raw_bytes and hasattr(self.bridge, "capture_edit_viewport"):
            try:
                raw_bytes = await self.bridge.capture_edit_viewport()
                source = "studio_edit_viewport"
            except Exception as exc:
                errors.append(f"capture_edit_viewport: {exc}")

        if not raw_bytes and agent is not None:
            vs = getattr(agent, "viewport_stream", None)
            if vs is not None and hasattr(vs, "get_latest_frame_jpeg"):
                try:
                    frame = vs.get_latest_frame_jpeg()
                    if frame and frame[0]:
                        raw_bytes = bytes(frame[0])
                        source = "viewport_stream"
                except Exception as exc:
                    errors.append(f"viewport_stream: {exc}")

        err_msg = "; ".join(errors) or "Studio 未返回图像"
        _check(bool(raw_bytes), f"无法获取实机画面：{err_msg}")
        camera = {"position": cam_pos, "lookAt": look_at} if (cam_pos or look_at) else None
        record = _evidence.save_screenshot_evidence(
            Path(self.ctx["dataDir"]),
            str(self.ctx.get("projectId") or ""),
            str(self.ctx.get("sessionId") or ""),
            str(self.ctx.get("runId") or ""),
            raw_bytes,
            studio_id=self.sid,
            label=label,
            camera=camera,
            source=source,
        )
        return dict(
            ok=True,
            mutated=False,
            verified=True,
            status="verified",
            data=record,
            evidence=dict(studioId=self.sid, evidenceId=record["evidenceId"]),
            summary=f"已截取实机画面（证据 {record['evidenceId']}，{record['bytes']} 字节）。",
        )

    async def prepare(self, db: sqlite3.Connection, token: str, name: str, args: Json) -> Json:
        plan: Json
        if name == "scene.undo":
            original = _lookup(db, args["undoToken"])
            _check(
                original and original["binding"] == self.binding and original["status"] == "verified",
                "未找到此工程与会话的可撤销操作。",
            )
            plan = _undo_plan(original)
        elif name == "scene.create":
            plan = dict(action="create", scope={"modelId": token}, **args)
        else:
            plan = dict(action="patch", scope=_patch_scope(self.ctx, args["changes"]), **args)
        scope = plan["scope"]
        before = (await self.read(scope))["state"]
        if name == "scene.patch":
            data = _view(before, self.binding, scope, self.selection)
            versions = {p["id"]: p["fingerprint"] for p in data["parts"] if not p["locked"]}
            _check(
                all(versions.get(c["id"]) == c["fingerprint"] for c in args["changes"]),
                "选区或版本已改变，或目标已锁定。请重新读取。",
            )
        elif name == "scene.create":
            _check(not before.get("model"), "模型标识已存在。")
        elif plan["action"] == "restore":
            _check(plan.pop("expected") == before["parts"], "部件已修改，停止撤销。")
        else:
            _check(plan["before"] == before, "模型已修改，停止撤销。")
        return dict(plan, token=token, before=before, identity=self.binding["sceneIdentity"])

    async def reconcile(self, record: Json) -> Json:
        # Do not require the user still to be looking at the same selection after dispatch.
        plan = record["plan"]
        action = plan["action"]
        await self.guard(reconciling=True)
        query = dict(plan, op="verify")
        del query["before"]
        if action == "patch" and not query["scope"].get("modelId"):
            query["scope"] = _scope(list(_rows(plan["before"])))
        result = await _execute(self.bridge, self.sid, query)
        _check(result["ok"], result.get("error", "无法回读 Studio。"))
        await self.guard(reconciling=True)
        after = result["state"]
        _check(result.get("matched") is True, "Studio 回读与预期不符。")
        if action in ("patch", "restore"):
            _check(_check_patch(plan, after), "目标或未选部件发生额外变化。")
            # The ID-only readback has different roots from a selected model.
            after["roots"] = plan["before"]["roots"]
        if action == "create":
            _check(
                len(_rows(after)) == len(plan["parts"]) and after["model"]["id"] == plan["token"],
                "创建部件数或模型标识不符。",
            )
        if action == "remove":
            _check(not after.get("model") and not after["parts"], "撤销后模型仍存在。")
        data = _view(after, self.binding, plan["scope"], record["selection"])
        changed = (
            [c["id"] for c in plan["changes"]]
            if "changes" in plan
            else list(_rows(after if action == "create" else plan["before"]))
        )
        data["changedIds"] = changed
        label = {"create": "创建", "patch": "修改", "remove": "撤销创建", "restore": "恢复"}[action]
        receipt = dict(
            ok=True,
            verified=True,
            mutated=True,
            status="verified",
            data=data,
            summary=f"Studio 已{label}并回读 {len(changed)} 个部件。",
            evidence=dict(
                studioId=self.sid,
                studioFile=self.target["studioFile"],
                operationId=plan["token"],
                before=_digest(plan["before"]),
                after=_digest(after),
                changedIds=changed,
                unchangedCount=max(0, len(after["parts"]) - len(changed)),
            ),
        )
        if action in ("create", "patch"):
            receipt["undoToken"] = plan["token"]
        record.update(after=after, result=receipt, status="verified")
        return receipt

    async def write(self, db: sqlite3.Connection, name: str, args: Json) -> Json:
        ctx = self.ctx
        _check(ctx["runId"] and ctx["callId"], "缺少写入操作编号。")
        token = "scene_" + _digest([ctx["projectId"], ctx["runId"], ctx["callId"]])[:32]
        digest = _digest([name, args, self.binding])
        record = _lookup(db, token)
        if record:
            _check(record["digest"] == digest, "操作编号已绑定其他请求。")
            _check(record["status"] != "undone", "该操作已撤销。")
            if "result" in record:
                return dict(record["result"], replayed=True)
        else:
            plan = await self.prepare(db, token, name, args)
            await self.guard()
            record = dict(
                status="sent",
                binding=self.binding,
                digest=digest,
                selection=self.selection,
                runId=ctx["runId"],
                callId=ctx["callId"],
                plan=plan,
            )
            # Short local transaction. The unique pending-studio index also serializes
            # writers in other processes. Never hold a SQLite transaction across await.
            with db:
                db.execute("INSERT INTO scene_ops VALUES(?,?,'sent',?)", (token, self.sid, _encode(record)))
            try:
                result = await _execute(
                    self.bridge, self.sid, dict(plan, op="write", selection=self.selection)
                )
            except Exception:
                # Lost acknowledgement: only the independent read below may resolve it.
                result = None
            if result is not None and result["ok"] is False:
                rejected = _failure(result.get("error", "Studio 拒绝写入。"), "conflict")
                record.update(status="conflict", result=rejected)
                with db:
                    _finish(db, record)
                return rejected
        try:
            receipt = await self.reconcile(record)
            with db:
                _finish(db, record)
                if name == "scene.undo":
                    db.execute(
                        "UPDATE scene_ops SET status='undone' WHERE token=? AND status='verified'",
                        (args["undoToken"],),
                    )
            return receipt
        except Exception as error:
            return dict(
                _failure(
                    f"Studio 写入状态未确认，请用原操作编号只读核对，勿重发。{_reason(error)}", "unknown"
                ),
                evidence=dict(studioId=self.sid, operationId=token),
            )


def _lookup(db: sqlite3.Connection, token: str) -> Json:
    row = db.execute("SELECT status,record FROM scene_ops WHERE token=?", (token,)).fetchone()
    return dict(json.loads(row[1]), status=row[0]) if row else {}


def _finish(db: sqlite3.Connection, record: Json) -> None:
    db.execute(
        "UPDATE scene_ops SET status=?,record=? WHERE token=? AND status='sent'",
        (record["status"], _encode(record), record["plan"]["token"]),
    )


def _reason(error: Exception) -> str:
    return str(error)[:240] if isinstance(error, ValueError) else type(error).__name__


def _failure(summary: str, status: str = "rejected") -> Json:
    return dict(ok=False, mutated=False, verified=False, status=status, summary=summary)


async def invoke(agent: Any, name: str, args: dict, ctx: dict) -> dict:
    """Use the runtime's authorization/context gate. Never accept a Studio id from tool arguments."""
    try:
        _validate(name, args)
        _check(ctx.get("allowStudio", True) and ctx["context_ok"](), "Studio 上下文不可用。")
        scene = _Scene(agent.studio_bridge, ctx)
        if name == "scene.inspect":
            return await scene.inspect(args)
        if name == "scene.overview":
            return await scene.overview(args)
        if name == "scene.probe":
            return await scene.probe(args)
        if name == "scene.capture":
            return await scene.capture(args, agent=agent)
        path = Path(ctx["dataDir"]) / "scene_operations.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS scene_ops(
                    token TEXT PRIMARY KEY, studio TEXT NOT NULL, status TEXT NOT NULL, record TEXT NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS scene_pending ON scene_ops(studio) WHERE status='sent';
            """)
            return await scene.write(db, name, args)
    except sqlite3.IntegrityError:
        return _failure("已有 Studio 写入待核对，未重复发送。", "conflict")
    except Exception as error:
        return _failure(_reason(error))


async def recover(agent, ctx, op):
    """Only re-read the original scene. Do not run a second write to resolve a timeout."""
    path = Path(ctx["dataDir"]) / "scene_operations.sqlite3"
    if not path.exists() or op.get("result") and json.loads(op["result"]).get("undoToken"):
        return None
    scene = _Scene(agent.studio_bridge, ctx)
    token = "scene_" + _digest([ctx["projectId"], ctx["runId"], op["id"]])[:32]
    with closing(sqlite3.connect(path)) as db:
        record = _lookup(db, token)
        if not record or record["binding"] != scene.binding or record.get("callId") != op["id"]:
            return None
        if record["status"] == "verified":
            return record["result"]
        if record["status"] != "sent":
            return None
        receipt = await scene.reconcile(record)
        with db:
            _finish(db, record)
        return receipt
