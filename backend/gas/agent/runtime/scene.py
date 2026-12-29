"""Model-directed Edit tools. All Studio reads and writes use a pinned StudioBridge."""

from __future__ import annotations

import json
import math
import re
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

from ...engines.studio_bridge import StudioBridge, _luau_long_quote, is_studio_reachable
from .contracts import digest as _digest, encode as _encode
from . import evidence as _evidence
from .scene_luau import SCRIPT

SCHEMAS: dict[str, str] = {
    "scene.inspect": (
        '{"modelId?":"...","targetRef?":"tref_...","view?":"parts|children|summary","limit?":96,"cursor?":"cur_..."} '
        "Inspect pinned picks or Studio selection by default. Specify modelId for a created model "
        "or targetRef for a resolved visual target without changing Studio selection. "
        "Use returned parts[].id and fingerprint verbatim for patch."
    ),
    "scene.overview": (
        '{"root?":"Workspace","maxDepth?":3,"maxItems?":120} reads live Studio hierarchy '
        "(maxDepth 1..6, maxItems 1..300), class counts, spatial bounds, terrain flag, and basic Lighting parameters (read-only)."
    ),
    "scene.probe": (
        '{"kind":"ground|raycast|overlap","origin":[x,y,z],"direction?":[x,y,z],'
        '"distance?":256,"radius?":8,"size?":[x,y,z],"ignorePaths?":["..."],"maxHits?":32} '
        "queries ground height, raycast occlusion, or spatial overlap in Studio (read-only)."
    ),
    "scene.capture": (
        '{"label?":"...","cameraPosition?":[x,y,z],"lookAtPosition?":[x,y,z],'
        '"useLiveFrame?":false,"frameId?":1,"generation?":1} '
        "captures a Studio viewport image (or atomic live viewport_stream frame with measured camera) "
        "and saves it as verifiable evidence (read-only)."
    ),
    "scene.resolve": (
        '{"frameId?":1,"generation?":1,"observationId?":"obs_...","candidate?":"01","uv?":[u,v],"box?":[u1,v1,u2,v2],"level?":"part|nearest|outer"} '
        "resolves a candidate, viewport UV point, or normalized box to read-only Studio targets "
        "and issues a host-managed targetRef without mutating Studio selection or camera."
    ),
    "scene.create": (
        '{"name":"model name","parts":[{"name":"part name","size":[x,y,z],"position":[x,y,z]}]}. '
        "Design all 1-96 parts yourself in world studs (center, Y up). Optional per part: "
        "shape Block|Ball|Cylinder (axis X)|Wedge|CornerWedge, rotation [x,y,z] XYZ degrees, "
        'color "#RRGGBB", material Roblox enum name, transparency 0..1, canCollide bool, '
        'light {"color":"#RRGGBB","brightness":2,"range":12}. Anchored. No code.'
    ),
    "scene.patch": (
        '{"modelId?":"...","targetRef?":"tref_...","modelTransform?":object,"changes?":[{"id":"...","fingerprint":"...","set":{"color":"#FFFFFF"},"detachSurfaceSnaps?":false}]} '
        'Part changes omit modelId (use id and fingerprint from scene.inspect). Allowed set: position, rotation XYZ degrees, size, color, material, transparency, canCollide. Or whole-Model PivotTo: {"modelTransform":{"deltaPosition":[dx,dy,dz],"deltaRotation?":[rx,ry,rz]}} '
        '(for current Studio selection, omit modelId/targetRef; NEVER pass modelRootId or debug:... as modelId; '
        'pass modelId ONLY for models created by scene.create, or pass targetRef from scene.resolve; follow scene.inspect modelTransformTarget.patchArgs). '
        "Connected parts still allow color/material/transparency/canCollide edits; transform on Snap/Glue-only parts requires detachSurfaceSnaps:true."
    ),
    "scene.place_model": (
        '{"draftId":"...","versionId?":"...","name?":"...","position?":[x,y,z],'
        '"rotation?":[rx,ry,rz],"scale?":1.0} places a verified saved local model draft '
        "into live Roblox Studio with readback and undo. Max 96 parts, no cones. Placement rotation is XYZ degrees, draft rot is radians."
    ),
    "scene.undo": '{"undoToken":"..."} restores one verified batch in this project and session.',
}

Json = dict[str, Any]
_FIELDS = {"position", "rotation", "size", "color", "material", "transparency", "canCollide"}
_LIMIT = 96
_READ_LIMIT = 512
_INSPECT_CHAR_BUDGET = 9600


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
        _check(set(args) <= {"modelId", "targetRef", "view", "limit", "cursor"}, SCHEMAS[name])
        _check(not ("modelId" in args and "targetRef" in args), "scene.inspect cannot specify both modelId and targetRef")
        if "modelId" in args:
            _check(_name(args["modelId"]), "Invalid modelId")
        if "targetRef" in args:
            _check(_name(args["targetRef"]), "Invalid targetRef")
        if "view" in args:
            _check(args["view"] in ("parts", "children", "summary"), "view must be parts, children, or summary")
        if "limit" in args:
            _check(type(args["limit"]) is int and 1 <= args["limit"] <= _LIMIT, f"limit must be 1..{_LIMIT}")
        if "cursor" in args:
            _check(isinstance(args["cursor"], str) and 1 <= len(args["cursor"].strip()) <= 80, "Invalid cursor")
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
        _check(
            set(args) <= {"label", "cameraPosition", "lookAtPosition", "useLiveFrame", "frameId", "generation"},
            SCHEMAS[name],
        )
        if "label" in args:
            _check(isinstance(args["label"], str) and len(args["label"]) <= 120, "Invalid label")
        if "useLiveFrame" in args:
            _check(type(args["useLiveFrame"]) is bool, "useLiveFrame must be boolean")
        if "frameId" in args and args["frameId"] is not None:
            _check(type(args["frameId"]) is int and args["frameId"] >= 1, "frameId must be a positive integer")
        if "generation" in args and args["generation"] is not None:
            _check(type(args["generation"]) is int and args["generation"] >= 1, "generation must be a positive integer")
        for vec_key in ("cameraPosition", "lookAtPosition"):
            if vec_key in args:
                v = args[vec_key]
                _check(isinstance(v, list) and len(v) == 3 and all(_number(n, -100000, 100000) for n in v), f"Invalid {vec_key}")
    elif name == "scene.resolve":
        _check(set(args) <= {"frameId", "generation", "observationId", "candidate", "uv", "box", "level"}, SCHEMAS[name])
        modes = [k for k in ("candidate", "uv", "box") if k in args and args[k] is not None]
        _check(len(modes) == 1, "scene.resolve requires exactly one of candidate, uv, or box")
        if "level" in args and args["level"] is not None:
            _check(args["level"] in ("part", "nearest", "outer"), "level must be part, nearest, or outer")
        if "frameId" in args and args["frameId"] is not None:
            _check(type(args["frameId"]) is int and args["frameId"] >= 1, "frameId must be a positive integer")
        if "generation" in args and args["generation"] is not None:
            _check(type(args["generation"]) is int and args["generation"] >= 1, "generation must be a positive integer")
        if "observationId" in args and args["observationId"] is not None:
            _check(isinstance(args["observationId"], str) and 1 <= len(args["observationId"].strip()) <= 64, "Invalid observationId")
        if "candidate" in args and args["candidate"] is not None:
            _check(isinstance(args["candidate"], str) and 1 <= len(args["candidate"].strip()) <= 64, "Invalid candidate")
        if "uv" in args and args["uv"] is not None:
            uv = args["uv"]
            _check(isinstance(uv, list) and len(uv) == 2 and all(_number(n, 0.0, 1.0) for n in uv), "uv must be [u, v] in 0..1")
        if "box" in args and args["box"] is not None:
            bx = args["box"]
            _check(
                isinstance(bx, list) and len(bx) == 4 and all(_number(n, 0.0, 1.0) for n in bx) and bx[0] < bx[2] and bx[1] < bx[3],
                "box must be [u1, v1, u2, v2] in 0..1 with u1<u2 and v1<v2",
            )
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
    elif name == "scene.place_model":
        _check(
            set(args) <= {"draftId", "versionId", "name", "position", "rotation", "scale"}
            and "draftId" in args
            and _name(args["draftId"]),
            SCHEMAS[name],
        )
        if "versionId" in args:
            _check(_name(args["versionId"]), "Invalid versionId")
        if "name" in args:
            _check(_name(args["name"]), "Invalid name")
        if "position" in args:
            _fields({"position": args["position"]})
        if "rotation" in args:
            _fields({"rotation": args["rotation"]})
        if "scale" in args:
            _check(_number(args["scale"], 0.05, 100), "scale must be 0.05..100")
    else:
        if "modelTransform" in args:
            _check(
                set(args) <= {"modelTransform", "targetRef", "modelId"}
                and not ("targetRef" in args and "modelId" in args),
                SCHEMAS[name],
            )
            if "targetRef" in args:
                _check(_name(args["targetRef"]), "Invalid targetRef")
            if "modelId" in args:
                _check(_name(args["modelId"]), "Invalid modelId")
            mt = args["modelTransform"]
            _check(
                isinstance(mt, dict)
                and "deltaPosition" in mt
                and set(mt) <= {"deltaPosition", "deltaRotation"},
                "modelTransform requires deltaPosition [dx,dy,dz] and optional deltaRotation [rx,ry,rz]",
            )
            dp = mt["deltaPosition"]
            _check(
                isinstance(dp, list) and len(dp) == 3 and all(_number(n, -100000, 100000) for n in dp),
                "deltaPosition requires three numbers",
            )
            if "deltaRotation" in mt:
                dr = mt["deltaRotation"]
                _check(
                    isinstance(dr, list) and len(dr) == 3 and all(_number(n, -3600, 3600) for n in dr),
                    "deltaRotation requires three numbers",
                )
        else:
            _check(
                set(args) in ({"changes"}, {"targetRef", "changes"})
                and isinstance(args["changes"], list)
                and 1 <= len(args["changes"]) <= _LIMIT,
                'Part patch accepts changes[1..96] and optional targetRef only. Omit modelId, use scene.inspect parts[].id and fingerprint.',
            )
            if "targetRef" in args:
                _check(_name(args["targetRef"]), "Invalid targetRef")
            seen = set()
            for c in args["changes"]:
                _check(
                    isinstance(c, dict)
                    and {"id", "fingerprint", "set"} <= set(c) <= {"id", "fingerprint", "set", "detachSurfaceSnaps"}
                    and _name(c["id"])
                    and c["id"] not in seen
                    and _name(c["fingerprint"])
                    and isinstance(c["set"], dict)
                    and c["set"]
                    and set(c["set"]) <= _FIELDS,
                    "Each change requires unique id, fingerprint and nonempty set. Allowed set fields: position, rotation (XYZ degrees), size, color, material, transparency, canCollide.",
                )
                if "detachSurfaceSnaps" in c:
                    _check(type(c["detachSurfaceSnaps"]) is bool, "detachSurfaceSnaps must be boolean")
                _fields(c["set"])
                seen.add(c["id"])


async def resolve_studio_binding(
    bridge: StudioBridge,
    *,
    poll_attempts: int = 2,
    poll_delay: float = 0.2,
) -> Json:
    studios = await bridge.list_studios(poll_attempts=poll_attempts, poll_delay=poll_delay, use_cache_ttl=0)
    studios = studios if isinstance(studios, list) else []
    live = [s for s in studios if is_studio_reachable(s)]
    if len(live) == 1 and live[0].get("mode") == "Edit":
        st = live[0]
        target = dict(
            studioId=str(st["id"]),
            studioFile=st.get("file") or st.get("name") or st.get("placeName") or "",
            studioTarget={k: st.get(k) for k in ("file", "name", "placeName", "placeId", "universeId")},
        )
        return dict(
            studioBound=True,
            studioId=target["studioId"],
            studioCount=len(studios),
            liveCount=len(live),
            reason="",
            target=target,
        )
    if len(live) == 0:
        reason = "studio_unavailable"
    elif len(live) > 1:
        reason = "multiple_studios_connected"
    else:
        reason = "studio_not_in_edit_mode"
    return dict(
        studioBound=False,
        studioId="",
        studioCount=len(studios),
        liveCount=len(live),
        reason=reason,
        target=None,
        liveStudio=dict(live[0]) if len(live) == 1 else None,
    )


def _non_empty_meta(v: Any) -> bool:
    return v is not None and str(v).strip() != ""


def _targets_compatible(bound: Json | None, live: Json | None) -> bool:
    """Compare Studio target metadata while allowing one-way completion of empty display fields."""
    b = bound if isinstance(bound, dict) else {}
    l = live if isinstance(live, dict) else {}
    # Stable identity fields: file, placeId, universeId
    b_file, l_file = b.get("file"), l.get("file")
    if _non_empty_meta(b_file):
        if not _non_empty_meta(l_file) or str(b_file) != str(l_file):
            return False
    for key in ("placeId", "universeId"):
        bv, lv = b.get(key), l.get(key)
        if _non_empty_meta(bv) and _non_empty_meta(lv) and str(bv) != str(lv):
            return False
        if _non_empty_meta(bv) and str(bv) != "0" and not _non_empty_meta(lv):
            return False
    # Display-only fields: name, placeName (allow empty -> non-empty completion; reject non-empty mismatch)
    for key in ("name", "placeName"):
        bv, lv = b.get(key), l.get(key)
        if _non_empty_meta(bv) and _non_empty_meta(lv) and str(bv) != str(lv):
            return False
    return True


def _target_compatible(bound_target: Json, live_target: Json) -> bool:
    if str(bound_target.get("studioId") or "") != str(live_target.get("studioId") or ""):
        return False
    bf, lf = bound_target.get("studioFile"), live_target.get("studioFile")
    if _non_empty_meta(bf) and _non_empty_meta(lf) and str(bf) != str(lf):
        return False
    return _targets_compatible(bound_target.get("studioTarget"), live_target.get("studioTarget"))


def studio_binding_compatible(bound: Json, live: Json) -> bool:
    """Check stable Studio identity (studioId, studioTarget, sceneIdentity) without failing on Selection or metadata completion."""
    if not _target_compatible(bound, live):
        return False
    if bound.get("sceneIdentity") and live.get("sceneIdentity") != bound.get("sceneIdentity"):
        return False
    return True


def _bindings_compatible(bound: Json, live: Json) -> bool:
    return (
        bound.get("projectId") == live.get("projectId")
        and bound.get("sessionId") == live.get("sessionId")
        and studio_binding_compatible(bound, live)
    )


async def _target(bridge: StudioBridge) -> Json:
    binding = await resolve_studio_binding(bridge, poll_attempts=2, poll_delay=0.2)
    _check(binding["studioBound"] and binding["target"] is not None, "请只打开一个可编辑的 Studio 工程并停止试玩。")
    return binding["target"]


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
    live_target = await _target(bridge)
    _check(_target_compatible(target, live_target), "Studio 工程已切换。")
    return dict(live_target, sceneIdentity=result["identity"], sceneSelection=result["selection"])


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


def _scope(ids: list[str], *, expected_handles: dict[str, str] | None = None) -> Json:
    out: Json = dict(ids=ids, debug=any(i.startswith("debug:") for i in ids))
    if isinstance(expected_handles, dict):
        clean = {str(k): str(v) for k, v in expected_handles.items() if k and isinstance(v, str) and v.strip()}
        if clean:
            out["expectedHandles"] = clean
    return out


def _canonical_target_scope(target_id: str, expected_handle: str) -> Json:
    """Canonical scope shared by inspect() and prepare() so fingerprints always match."""
    exp = str(expected_handle or "").strip()
    return _scope([target_id], expected_handles={target_id: exp} if exp else None)


_SURFACE_JOINT_TYPES = frozenset({"Snap", "Glue"})


def _check_model_transform_constraints(before: Json) -> None:
    """Defense-in-depth hard rejection for whole-model PivotTo (A2 / N11).

    Refuses any move with zero displacement when:
    - the model root itself is locked,
    - any descendant part is locked,
    - any constraint is external to the model member set,
    - any constraint endpoint is unresolved or unverifiable.
    Allows whole-model transform only when all constraints are resolved and self-closed.
    """
    model_meta = before.get("model") if isinstance(before.get("model"), dict) else {}
    if model_meta.get("locked"):
        raise ValueError("Model is locked; refusing PivotTo (zero displacement).")
    parts = [p for p in (before.get("parts") or []) if isinstance(p, dict)]
    member_ids = {str(p.get("id") or "") for p in parts if p.get("id")}
    for p in parts:
        pname = str(p.get("name") or p.get("id") or "part")
        if p.get("locked"):
            raise ValueError(f"Model contains locked part ({pname}); refusing PivotTo (zero displacement).")
        tc = p.get("transformConstraints") if isinstance(p.get("transformConstraints"), dict) else {}
        if tc.get("hasUnresolvedConnections") or int(tc.get("unresolvedConnectionCount") or 0) > 0:
            raise ValueError(f"Model has unresolved constraint endpoint on {pname}; refusing PivotTo (zero displacement).")
        if tc.get("hasExternalConnections") or int(tc.get("externalConnectionCount") or 0) > 0:
            raise ValueError(f"Model has external constraint on {pname} outside model; refusing PivotTo (zero displacement).")
        for conn in p.get("connections") or []:
            if not isinstance(conn, dict):
                raise ValueError(f"Model has unresolved constraint endpoint on {pname}; refusing PivotTo (zero displacement).")
            ctype = str(conn.get("type") or "Constraint")
            scope = conn.get("scope")
            target_id = str(conn.get("targetId") or "").strip()
            target_path = str(conn.get("targetPath") or "").strip()
            if scope == "unresolved":
                raise ValueError(f"Model has unresolved constraint endpoint ({ctype}) on {pname}; refusing PivotTo (zero displacement).")
            if scope == "external":
                dest = target_path or target_id or "external"
                raise ValueError(f"Model has external constraint ({ctype} -> {dest}) outside model; refusing PivotTo (zero displacement).")
            if scope == "internal":
                if target_id and target_id not in member_ids:
                    raise ValueError(f"Model has external constraint ({ctype} -> {target_id}) outside model; refusing PivotTo (zero displacement).")
            elif ctype and ctype not in _SURFACE_JOINT_TYPES:
                # Missing scope on a mechanical joint: require verified internal targetId
                if not target_id:
                    raise ValueError(f"Model has unresolved constraint endpoint ({ctype}) on {pname}; refusing PivotTo (zero displacement).")
                if target_id not in member_ids:
                    dest = target_path or target_id
                    raise ValueError(f"Model has external constraint ({ctype} -> {dest}) outside model; refusing PivotTo (zero displacement).")


def _check_part_transform_constraints(before: Json, changes: list[Json]) -> None:
    """Defense-in-depth rejection for per-part transform edits on connected/mechanical joints."""
    by_id = {str(p.get("id") or ""): p for p in (before.get("parts") or []) if isinstance(p, dict)}
    transform_fields = {"position", "rotation", "size"}
    for c in changes:
        if not (set(c.get("set") or {}) & transform_fields):
            continue
        p = by_id.get(str(c.get("id") or ""))
        if not p:
            continue
        conns = [cn for cn in (p.get("connections") or []) if isinstance(cn, dict)]
        tc = p.get("transformConstraints") if isinstance(p.get("transformConstraints"), dict) else {}
        if not conns and not tc.get("connected"):
            continue
        joint_types = sorted({str(cn.get("type") or "") for cn in conns if cn.get("type")} or {str(t) for t in (tc.get("jointTypes") or []) if t})
        non_surface = [jt for jt in joint_types if jt and jt not in _SURFACE_JOINT_TYPES]
        if c.get("detachSurfaceSnaps"):
            if non_surface:
                raise ValueError(f"Cannot detach mechanical joint ({', '.join(non_surface)}); only surface Snap/Glue can be detached.")
            if tc.get("surfaceSnapOnly") is False:
                raise ValueError("Cannot detach mechanical joint; only surface Snap/Glue can be detached.")
        else:
            label = ",".join(joint_types) if joint_types else "unknown"
            raise ValueError(
                f"Connected part cannot transform without detachSurfaceSnaps (joints: {label}); appearance fields remain editable."
            )


def _check_expected_instance_handles(state: Json, expected_handles: dict[str, str] | None) -> None:
    parts = state.get("parts") or []
    seen_ids: set[str] = set()
    for p in parts:
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "")
        if pid:
            _check(pid not in seen_ids, f"检测到重复的对象 ID（{pid}），已停止操作。")
            seen_ids.add(pid)
        if isinstance(expected_handles, dict) and pid in expected_handles:
            exp = str(expected_handles[pid] or "").strip()
            actual = str(p.get("instanceHandle") or "").strip()
            if exp:
                if not actual:
                    raise ValueError("TARGET_UNVERIFIABLE: 目标实例缺少可校验的 instanceHandle，已停止操作，请重新定位。")
                if actual != exp:
                    raise ValueError("TARGET_REPLACED: 目标实例句柄已变化（原实例已被替换），已停止操作，请重新定位。")


def _view(state: Json, binding: Json, scope: Json, selection: list) -> Json:
    model = scope.get("modelId")
    version = _digest([binding, scope, selection, state])
    fields = _FIELDS | {
        "name",
        "className",
        "id",
        "path",
        "locked",
        "anchored",
        "shape",
        "light",
        "connections",
        "connectionCount",
        "editableFields",
        "transformConstraints",
    }
    parts = []
    for p in state["parts"]:
        part = {k: v for k, v in p.items() if k in fields}
        part["fingerprint"] = ("m" if model else "s") + _digest([version, p["id"]])[:24]
        parts.append(part)
    data = dict(parts=parts, count=len(parts))
    if model:
        data["modelId"] = model
    if state.get("modelPivot"):
        data["modelPivot"] = state["modelPivot"]
        if model:
            data["modelTransformTarget"] = {"mode": "createdModel", "patchArgs": {"modelId": model}}
        else:
            data["modelTransformTarget"] = {"mode": "selection", "patchArgs": {}}
    if state.get("modelRootId"):
        data["modelRootId"] = state["modelRootId"]
    return data


def _patch_scope(ctx: Json, changes: list[Json]) -> Json:
    c = changes[0]
    if c["fingerprint"].startswith("m"):
        return {"modelId": c["id"].rsplit("_", 1)[0]}
    picks = _picks(ctx)
    return {"picks": picks} if picks else {}


def _compute_pivot_after(before_pivot: list[float], model_transform: Json) -> list[float]:
    """Compute expected 12-component CFrame after deltaPosition + optional deltaRotation."""
    px, py, pz = float(before_pivot[0]), float(before_pivot[1]), float(before_pivot[2])
    rot_mat = [
        [float(before_pivot[3]), float(before_pivot[4]), float(before_pivot[5])],
        [float(before_pivot[6]), float(before_pivot[7]), float(before_pivot[8])],
        [float(before_pivot[9]), float(before_pivot[10]), float(before_pivot[11])],
    ]
    dp = model_transform.get("deltaPosition") or [0.0, 0.0, 0.0]
    nx, ny, nz = px + float(dp[0]), py + float(dp[1]), pz + float(dp[2])
    dr = model_transform.get("deltaRotation")
    if isinstance(dr, list) and len(dr) == 3:
        rot_mat = _mat_mul(rot_mat, _rot_mat_xyz_deg([float(v) for v in dr]))
    return [
        nx, ny, nz,
        rot_mat[0][0], rot_mat[0][1], rot_mat[0][2],
        rot_mat[1][0], rot_mat[1][1], rot_mat[1][2],
        rot_mat[2][0], rot_mat[2][1], rot_mat[2][2],
    ]


def _pivot_close(a: list | None, b: list | None, tol: float = 0.002) -> bool:
    if not (isinstance(a, list) and isinstance(b, list) and len(a) == 12 and len(b) == 12):
        return False
    return all(abs(float(a[i]) - float(b[i])) <= tol for i in range(12))


def _check_patch(plan: Json, after: Json) -> bool:
    """Studio checks requested values. Independently compare everything outside that delta."""
    before, live = _rows(plan["before"]), _rows(after)
    if before.keys() != live.keys() or plan["before"].get("model") != after.get("model"):
        return False
    action = plan.get("action")
    if action in ("model_transform", "model_transform_restore"):
        if not _pivot_close(after.get("modelPivot"), plan.get("expectedPivot")):
            return False
        for key, b_row in before.items():
            l_row = live[key]
            for field, val in b_row.items():
                if field in ("position", "rotation", "frame", "revision"):
                    continue
                if l_row.get(field) != val:
                    return False
            if action == "model_transform" and l_row.get("revision") != plan["token"]:
                return False
        return True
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
        if c.get("detachSurfaceSnaps"):
            allowed.update({"connections", "connectionCount", "editableFields", "transformConstraints", "children"})
        expected[key] = {**before[key], **{k: live[key][k] for k in allowed if k in live[key]}, "revision": plan["token"]}
    return expected == live


def _undo_plan(original: Json) -> Json:
    plan, after = original["plan"], original["after"]
    if plan["action"] == "create":
        return dict(action="remove", before=after, scope=plan["scope"], ignoreSelection=True)
    if plan["action"] == "model_transform":
        before, current = _rows(plan["before"]), _rows(after)
        restore_pivot = plan["before"].get("modelPivot")
        _check(isinstance(restore_pivot, list) and len(restore_pivot) == 12, "缺少原模型 Pivot 快照，无法撤销。")
        undo_scope = dict(plan["scope"]) if isinstance(plan.get("scope"), dict) else {}
        if not undo_scope.get("modelId") and not undo_scope.get("ids"):
            model_root_id = str(plan["before"].get("modelRootId") or after.get("modelRootId") or "").strip()
            if model_root_id:
                undo_scope = _scope([model_root_id])
        restore_plan: Json = dict(
            action="model_transform_restore",
            scope=undo_scope,
            ignoreSelection=True,
            restorePivot=restore_pivot,
            expectedPivot=restore_pivot,
            restoreRevisions={pid: p.get("revision", "") for pid, p in before.items()},
            expected=list(after["parts"]),
        )
        return restore_plan
    _check(plan["action"] == "patch", "不能撤销撤销操作。")
    before, current = _rows(plan["before"]), _rows(after)
    detached = original.get("detachedJoints") if isinstance(original.get("detachedJoints"), dict) else {}
    changes = []
    for c in plan["changes"]:
        entry = dict(c, restore=before[c["id"]])
        if detached.get(c["id"]):
            entry["restoreJoints"] = detached[c["id"]]
        changes.append(entry)
    ids = sorted(c["id"] for c in changes)
    restore_plan = dict(
        action="restore",
        scope=_scope(ids),
        ignoreSelection=True,
        changes=changes,
        expected=[current[i] for i in ids],
    )
    return restore_plan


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
        _check(_target_compatible(self.target, await _target(self.bridge)), "Studio 实例或工程已切换。")
        if not reconciling:
            _check(self.ctx["context_ok"](), "工程、会话或指令已改变。")

    def _resolve_target_ref(self, target_ref: str, *, agent: Any = None, require_editable: bool = True) -> tuple[str, Json]:
        trefs = self.ctx.get("_targetRefs")
        entry = trefs.get(target_ref) if isinstance(trefs, dict) else None
        _check(isinstance(entry, dict), "无效或已过期的 targetRef，请重新定位目标。")
        scene_id_key = _digest(self.binding.get("sceneIdentity") or {})
        _check(
            entry.get("studioId") == self.sid and entry.get("sceneIdentityKey") == scene_id_key,
            "targetRef 不属于当前 Studio 工程或场景，请重新定位。",
        )
        vs = getattr(agent, "viewport_stream", None) if agent is not None else None
        cur_gen = getattr(vs, "_generation", None) if vs is not None else None
        if cur_gen is not None and entry.get("streamGeneration") not in (None, cur_gen):
            raise ValueError("视口流代次已变化，targetRef 已失效，请重新定位。")
        primary = entry.get("primary") if isinstance(entry.get("primary"), dict) else {}
        exp_handle = str(entry.get("instanceHandle") or primary.get("instanceHandle") or "").strip()
        if require_editable:
            if entry.get("identityStatus") == "unverified_handle" or not exp_handle:
                raise ValueError("TARGET_UNVERIFIABLE: 该 targetRef 缺少可校验的 instanceHandle，不可用于精准编辑，请重新定位。")
            if entry.get("editable", True) is False or entry.get("spatialVerified", True) is False:
                raise ValueError("该 targetRef 仅基于未对齐相机画面（image_only），不可用于精准编辑，请重新定位。")
        target_id = str(entry.get("targetId") or primary.get("instanceId") or primary.get("id") or "").strip()
        _check(bool(target_id), "targetRef 缺少有效实例 ID，无法定位唯一目标。")
        return target_id, entry

    async def read(
        self,
        scope: Json,
        *,
        ignore_selection: bool = False,
        view: str | None = None,
        read_limit: int | None = None,
    ) -> Json:
        await self.guard()
        payload: Json = dict(op="read", scope=scope, identity=self.binding["sceneIdentity"])
        if not ignore_selection:
            payload["selection"] = self.selection
        if view:
            payload["view"] = view
        if read_limit is not None:
            payload["readLimit"] = int(read_limit)
        result = await _execute(self.bridge, self.sid, payload)
        _check(result["ok"], result.get("error", "读取失败。"))
        _check(self.ctx["context_ok"](), "工程、会话或指令已改变。")
        return result

    async def inspect(self, args: Json, *, agent: Any = None) -> Json:
        view = str(args.get("view") or "parts")
        req_limit = args.get("limit")
        cursor_arg = str(args.get("cursor") or "").strip()
        target_ref = str(args.get("targetRef") or "").strip() or None
        model_id = str(args.get("modelId") or "").strip() or None
        target_id: str | None = None
        exp_handles: dict[str, str] | None = None

        if target_ref:
            target_id, entry = self._resolve_target_ref(target_ref, agent=agent, require_editable=True)
            exp_handle = str(entry.get("instanceHandle") or (entry.get("primary") or {}).get("instanceHandle") or "").strip()
            scope = _canonical_target_scope(target_id, exp_handle)
            exp_handles = scope.get("expectedHandles")
            ignore_sel = True
            eff_sel: list = []
        elif model_id:
            scope = {"modelId": model_id}
            ignore_sel = False
            eff_sel = self.selection
        else:
            scope = {"picks": _picks(self.ctx)} if self.ctx["selection"] else {}
            ignore_sel = False
            eff_sel = self.selection

        result = await self.read(
            scope,
            ignore_selection=ignore_sel,
            view=("children" if view == "children" else None),
            read_limit=_READ_LIMIT,
        )
        state = result["state"]
        scope_version = _digest([self.binding, scope, eff_sel, state])
        scene_id_key = _digest(self.binding.get("sceneIdentity") or {})

        if view == "children":
            children = list(state.get("children") or [])
            data: Json = {
                "children": children,
                "count": len(children),
                "returned": len(children),
                "total": len(children),
                "hasMore": False,
                "nextCursor": None,
                "scopeVersion": scope_version,
                "view": "children",
                "focus": result.get("focus"),
            }
            if target_ref:
                data["targetRef"] = target_ref
                data["targetId"] = target_id
            if model_id:
                data["modelId"] = model_id
            return dict(
                ok=True,
                mutated=False,
                verified=True,
                data=data,
                status="verified",
                evidence=dict(studioId=self.sid, fingerprint=_digest(state), targetId=target_id),
                summary=f"已读取 {len(children)} 个直接子级摘要。",
            )

        if target_ref:
            _check(bool(state.get("parts")), "目标实例已不存在或已被替换（未找到对应部件），请重新定位。")
            _check_expected_instance_handles(state, exp_handles)
        if model_id:
            _check(state.get("model"), "未找到指定模型。")

        full_data = _view(state, self.binding, scope, eff_sel)
        all_parts = list(full_data["parts"])
        total_parts = len(all_parts)
        current_part_ids = [str(p.get("id") or "") for p in all_parts]
        source_truncated = bool(result.get("truncated")) or (result.get("coverageComplete") is False)
        source_scan_limit = int(result.get("scanLimit") or _READ_LIMIT)
        source_total_detected = int(result.get("totalDetected") or total_parts)
        if source_truncated and source_total_detected <= total_parts:
            source_total_detected = total_parts + 1

        if view == "summary":
            locked_count = sum(1 for p in all_parts if p.get("locked"))
            materials = sorted({str(p.get("material") or "") for p in all_parts if p.get("material")})[:12]
            sample_names = [str(p.get("name") or "") for p in all_parts[:12]]
            cov_complete = not source_truncated
            cov_reason = str(result.get("coverageReason") or ("read_limit_exceeded" if source_truncated else ""))
            data = {
                "count": 0,
                "returned": 0,
                "total": total_parts,
                "totalDetected": source_total_detected,
                "scanLimit": source_scan_limit,
                "lockedCount": locked_count,
                "materials": materials,
                "sampleNames": sample_names,
                "hasMore": False,
                "nextCursor": None,
                "truncated": source_truncated,
                "sourceTruncated": source_truncated,
                "coverageComplete": cov_complete,
                "coverageReason": cov_reason,
                "scopeVersion": scope_version,
                "view": "summary",
                "focus": result.get("focus"),
            }
            if target_ref:
                data["targetRef"] = target_ref
                data["targetId"] = target_id
            if model_id:
                data["modelId"] = model_id
            warn = "（扫描达到上限，未覆盖全部对象，coverageComplete=false）" if source_truncated else ""
            return dict(
                ok=True,
                mutated=False,
                verified=True,
                data=data,
                status="verified",
                evidence=dict(studioId=self.sid, fingerprint=_digest(state), targetId=target_id),
                summary=f"已读取目标摘要：共 {total_parts} 个部件（锁定 {locked_count} 个）{warn}。",
            )

        offset = 0
        prior_seen_ids: set[str] = set()
        if cursor_arg:
            cursors = self.ctx.get("_inspectCursors")
            rec = cursors.get(cursor_arg) if isinstance(cursors, dict) else None
            if not isinstance(rec, dict):
                raise ValueError("CURSOR_INVALID: 分页游标无效或已过期，请从头重新读取。")
            if (
                rec.get("projectId") != self.ctx.get("projectId")
                or rec.get("sessionId") != self.ctx.get("sessionId")
                or rec.get("studioId") != self.sid
                or rec.get("sceneIdentityKey") != scene_id_key
                or rec.get("targetRef") != target_ref
                or rec.get("modelId") != model_id
                or rec.get("view") != view
            ):
                raise ValueError("CURSOR_STALE: 分页游标与当前场景版本或目标不匹配，请从头重新读取。")
            prior_ids = rec.get("partIds")
            if isinstance(prior_ids, list) and prior_ids != current_part_ids:
                prior_set = set(prior_ids)
                curr_set = set(current_part_ids)
                deleted_cnt = len(prior_set - curr_set)
                added_cnt = len(curr_set - prior_set)
                raise ValueError(
                    f"CURSOR_STALE: 翻页期间目标对象集合已变化（删除 {deleted_cnt} 个、新增 {added_cnt} 个），游标已失效，请从头重新读取。"
                )
            if rec.get("scopeVersion") != scope_version:
                raise ValueError("CURSOR_STALE: 分页游标与当前场景版本或目标不匹配，请从头重新读取。")
            offset = int(rec.get("offset") or 0)
            if offset < 0 or offset > total_parts:
                raise ValueError("CURSOR_INVALID: 分页游标偏移越界，请从头重新读取。")
            prior_seen_ids = {str(x) for x in (rec.get("seenIds") or []) if x}

        max_items = int(req_limit) if req_limit is not None else _LIMIT
        page_parts: list[Json] = []
        used_chars = 0
        deduplicated_count = 0
        scanned_from_offset = 0
        page_seen_ids = set(prior_seen_ids)
        for part in all_parts[offset:]:
            if len(page_parts) >= max_items:
                break
            pid = str(part.get("id") or "")
            if pid and pid in page_seen_ids:
                scanned_from_offset += 1
                deduplicated_count += 1
                continue
            part_chars = len(_encode(part)) + 2
            if page_parts and (used_chars + part_chars) > _INSPECT_CHAR_BUDGET:
                break
            page_parts.append(part)
            if pid:
                page_seen_ids.add(pid)
            used_chars += part_chars
            scanned_from_offset += 1

        next_offset = offset + scanned_from_offset
        has_more = next_offset < total_parts
        coverage_complete = (not has_more) and (not source_truncated)
        coverage_reason = (
            str(result.get("coverageReason") or "read_limit_exceeded")
            if source_truncated
            else ("more_pages" if has_more else "")
        )
        next_cursor: str | None = None
        if has_more:
            next_cursor = f"cur_{uuid.uuid4().hex[:12]}"
            self.ctx.setdefault("_inspectCursors", {})[next_cursor] = {
                "projectId": self.ctx.get("projectId"),
                "sessionId": self.ctx.get("sessionId"),
                "studioId": self.sid,
                "sceneIdentityKey": scene_id_key,
                "targetRef": target_ref,
                "modelId": model_id,
                "scopeVersion": scope_version,
                "view": view,
                "offset": next_offset,
                "partIds": current_part_ids,
                "seenIds": sorted(page_seen_ids),
                "createdAt": time.time(),
            }

        data = {
            "parts": page_parts,
            "count": len(page_parts),
            "returned": len(page_parts),
            "total": total_parts,
            "totalDetected": source_total_detected,
            "scanLimit": source_scan_limit,
            "pageOffset": offset,
            "hasMore": has_more,
            "nextCursor": next_cursor,
            "truncated": has_more or source_truncated,
            "sourceTruncated": source_truncated,
            "coverageComplete": coverage_complete,
            "coverageReason": coverage_reason,
            "deduplicatedCount": deduplicated_count,
            "scopeVersion": scope_version,
            "view": "parts",
            "focus": result.get("focus"),
        }
        if target_ref:
            data["targetRef"] = target_ref
            data["targetId"] = target_id
        if model_id:
            data["modelId"] = model_id
        if full_data.get("modelPivot"):
            data["modelPivot"] = full_data["modelPivot"]
            if target_ref:
                data["modelTransformTarget"] = {"mode": "targetRef", "patchArgs": {"targetRef": target_ref}}
            elif model_id:
                data["modelTransformTarget"] = {"mode": "createdModel", "patchArgs": {"modelId": model_id}}
            else:
                data["modelTransformTarget"] = {"mode": "selection", "patchArgs": {}}
        if full_data.get("modelRootId"):
            data["modelRootId"] = full_data["modelRootId"]
        incomplete_note = (
            "（扫描达到上限，未覆盖全部对象，coverageComplete=false，勿视为整图已查）。"
            if source_truncated
            else ("（还有下一页，coverageComplete=false）。" if has_more else "。")
        )
        if target_ref:
            summary_text = f"已按 targetRef 读取目标实例的 {len(page_parts)}/{total_parts} 个部件{incomplete_note}"
            ev = dict(studioId=self.sid, fingerprint=_digest(state), targetId=target_id)
        else:
            summary_text = f"已读取 Studio 选区的 {len(page_parts)}/{total_parts} 个部件{incomplete_note}"
            ev = dict(studioId=self.sid, fingerprint=_digest(state))
        return dict(
            ok=True,
            mutated=False,
            verified=True,
            data=data,
            status="verified",
            evidence=ev,
            summary=summary_text,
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
        truncated = bool(data.get("truncated"))
        depth_truncated = bool(data.get("depthTruncated"))
        cov_complete = bool(data.get("coverageComplete")) if "coverageComplete" in data else (not truncated and not depth_truncated)
        cov_reason = str(data.get("coverageReason") or "")
        if not cov_complete and not cov_reason:
            if truncated and depth_truncated:
                cov_reason = "max_items_and_depth_reached"
            elif truncated:
                cov_reason = "max_items_reached"
            else:
                cov_reason = "max_depth_reached"
        data["truncated"] = truncated
        data["depthTruncated"] = depth_truncated
        data["coverageComplete"] = cov_complete
        data["coverageReason"] = cov_reason
        data["coverageScope"] = "subtree_complete" if cov_complete else "subtree_partial"
        data["readOnly"] = True
        data["targetAcquisition"] = {
            "readOnly": True,
            "issuesTargetRef": False,
            "methods": [
                "studio_selection: 让用户在 Studio 选中目标后调用 scene.inspect({}) 与 scene.patch（不要传 modelId/targetRef）",
                "visual_resolve: 当实时视口流可用时调用 scene.capture + scene.resolve(uv/box/candidate) 获取 targetRef",
            ],
            "rules": [
                "不要把路径或 debug:... 传作 modelId",
                "遇到 NO_LIVE_FRAME 不要盲目重试",
                "不要按同名模糊写入",
            ],
        }
        cov_note = "（未读全，coverageComplete=false，勿视为整图已查）" if not cov_complete else ""
        return dict(
            ok=True,
            mutated=False,
            verified=True,
            status="verified",
            data=data,
            evidence=dict(studioId=self.sid, fingerprint=_digest(data)),
            summary=f"已读取场景概览：{data.get('totalInstances', 0)} 个实例{cov_note}。",
        )

    async def probe(self, args: Json) -> Json:
        await self.guard()
        payload = {"op": "probe", "identity": self.binding["sceneIdentity"], "kind": args.get("kind", "ground"), **args}
        res = await _execute(self.bridge, self.sid, payload)
        await self.guard()
        _check(res.get("ok") is True, res.get("error", "Studio 空间探测失败。"))
        data = {k: v for k, v in res.items() if k not in ("ok", "request")}
        kind = str(data.get("kind") or args.get("kind") or "ground")
        data["readOnly"] = True
        uncovered: list[str] = []
        suspects: list[str] = []
        if kind in ("ground", "raycast") and data.get("hit"):
            mat = str(data.get("material") or "")
            trans = data.get("transparency")
            is_glass = bool(data.get("isGlassLike")) or mat == "Glass" or (isinstance(trans, (int, float)) and trans >= 0.5)
            data["isGlassLike"] = is_glass
            if is_glass:
                data["occlusionNote"] = "glass_or_transparent_hit"
                suspects.append("glass_or_transparent_surface_occludes_ray")
                uncovered.append("geometry_behind_transparent_surface")
            if data.get("intentionalSuspension"):
                data["suspensionNote"] = "intentional_suspension_attribute_present"
        elif kind == "overlap":
            glass_hits = [
                h for h in (data.get("hits") or [])
                if isinstance(h, dict) and (h.get("isGlassLike") or h.get("material") == "Glass" or (isinstance(h.get("transparency"), (int, float)) and h["transparency"] >= 0.5))
            ]
            if glass_hits:
                suspects.append(f"{len(glass_hits)}_glass_or_transparent_overlap_hits")
        data["evidenceClassification"] = {
            "evidenceType": "measured_overlap" if kind == "overlap" else "measured_raycast",
            "measured": bool(data.get("hit")),
            "suspectItems": suspects,
            "uncoveredChecks": uncovered,
        }
        hit_label = "命中目标" if data.get("hit") else "未命中"
        if suspects:
            hit_label += "，含透明/玻璃遮挡疑点"
        return dict(
            ok=True,
            mutated=False,
            verified=True,
            status="verified",
            data=data,
            evidence=dict(studioId=self.sid, fingerprint=_digest(data)),
            summary=f"已完成 {kind} 探测（{hit_label}）。",
        )

    async def resolve(self, args: Json, *, agent: Any = None) -> Json:
        frame_id = args.get("frameId")
        generation = args.get("generation")
        bound_frame: Json | None = None
        vs = getattr(agent, "viewport_stream", None) if agent is not None else None
        cur_gen = getattr(vs, "_generation", None) if vs is not None else None
        if frame_id is not None:
            bound_frame = vs.get_frame(frame_id, generation=generation) if vs is not None and hasattr(vs, "get_frame") else None
            if bound_frame is None:
                return dict(
                    ok=False,
                    mutated=False,
                    verified=False,
                    status="rejected",
                    errorCode="STALE_FRAME",
                    error=f"Frame {frame_id} is unavailable or stream generation changed.",
                    data={"frameId": frame_id, "generation": generation},
                    summary=f"帧 {frame_id} 已过期或流代次变化（STALE_FRAME）。",
                )
            generation = bound_frame.get("generation", generation)

        candidates: list[Json] = []
        viewport_size = None
        resolved_camera: Json | None = None
        spatial_alignment = bound_frame.get("alignment", "image_only") if isinstance(bound_frame, dict) else "live_studio"
        spatial_verified = True
        editable = True
        scene_id_key = _digest(self.binding.get("sceneIdentity") or {})
        obs_id_arg = str(args.get("observationId") or "").strip() or None
        observation_id: str | None = obs_id_arg

        def _norm_cand(c: Json) -> Json:
            out = dict(c)
            uid_val = str(out.get("instanceId") or out.get("id") or "")
            if uid_val:
                out["id"] = uid_val
                out["instanceId"] = uid_val
            return out

        if args.get("candidate") is not None:
            want = str(args["candidate"]).strip()
            observations = self.ctx.get("_observations") if isinstance(self.ctx.get("_observations"), dict) else {}
            obs_index = self.ctx.get("_observationIndex") if isinstance(self.ctx.get("_observationIndex"), dict) else {}
            active_hl = vs.get_local_highlight() if vs is not None and hasattr(vs, "get_local_highlight") else None

            validated_obs_rec: Json | None = None
            if obs_id_arg:
                obs_rec = observations.get(obs_id_arg)
                if not isinstance(obs_rec, dict):
                    return dict(
                        ok=False,
                        mutated=False,
                        verified=False,
                        status="rejected",
                        errorCode="OBSERVATION_NOT_FOUND",
                        error=f"Observation '{obs_id_arg}' not found in current context.",
                        data={"candidate": want, "observationId": obs_id_arg, "frameId": frame_id, "generation": generation},
                        summary=f"未找到观测记录：{obs_id_arg}（OBSERVATION_NOT_FOUND）。",
                    )
                obs_matches_scope = (
                    obs_rec.get("studioId") == self.sid
                    and obs_rec.get("sceneIdentityKey") == scene_id_key
                    and (frame_id is None or obs_rec.get("frameId") == frame_id)
                    and (generation is None or obs_rec.get("generation") == generation)
                    and (cur_gen is None or obs_rec.get("streamGeneration") in (None, cur_gen))
                )
                if not obs_matches_scope:
                    return dict(
                        ok=False,
                        mutated=False,
                        verified=False,
                        status="rejected",
                        errorCode="STALE_OBSERVATION",
                        error=f"Observation '{obs_id_arg}' is stale or out of current scope.",
                        data={"candidate": want, "observationId": obs_id_arg, "frameId": frame_id, "generation": generation},
                        summary=f"观测记录 {obs_id_arg} 已过期或不属于当前上下文（STALE_OBSERVATION）。",
                    )
                validated_obs_rec = obs_rec

            # 1) Direct targetRef lookup (strictly respecting observationId/frameId/generation/studioId/sceneIdentityKey)
            trefs = self.ctx.get("_targetRefs")
            if isinstance(trefs, dict) and want in trefs and isinstance(trefs[want], dict):
                ref_entry = trefs[want]
                if obs_id_arg is not None and ref_entry.get("observationId") != obs_id_arg:
                    return dict(
                        ok=False,
                        mutated=False,
                        verified=False,
                        status="rejected",
                        errorCode="STALE_OBSERVATION",
                        error=f"targetRef '{want}' does not belong to observation '{obs_id_arg}'.",
                        data={"candidate": want, "observationId": obs_id_arg, "frameId": frame_id, "generation": generation},
                        summary=f"候选引用 {want} 与观测记录 {obs_id_arg} 不匹配（STALE_OBSERVATION）。",
                    )
                ref_ok = (
                    (obs_id_arg is None or ref_entry.get("observationId") == obs_id_arg)
                    and (frame_id is None or ref_entry.get("frameId") == frame_id)
                    and (generation is None or ref_entry.get("generation") == generation)
                    and (cur_gen is None or ref_entry.get("streamGeneration") in (None, cur_gen))
                    and (not ref_entry.get("studioId") or ref_entry.get("studioId") == self.sid)
                    and (not ref_entry.get("sceneIdentityKey") or ref_entry.get("sceneIdentityKey") == scene_id_key)
                )
                if ref_ok and isinstance(ref_entry.get("primary"), dict):
                    candidates.append(_norm_cand(ref_entry["primary"]))
                    observation_id = ref_entry.get("observationId") or observation_id
                    spatial_verified = bool(ref_entry.get("spatialVerified", True))
                    editable = bool(ref_entry.get("editable", True))
                    if ref_entry.get("alignment"):
                        spatial_alignment = str(ref_entry["alignment"])

            # 2) Scoped observation pool ONLY (never bleed across frames, generations, or studios)
            if not candidates:
                scoped_pool: list[Json] = []
                source_obs_rec: Json | None = None
                if validated_obs_rec is not None:
                    source_obs_rec = validated_obs_rec
                    scoped_pool.extend(_norm_cand(c) for c in (validated_obs_rec.get("candidates") or []) if isinstance(c, dict))
                elif frame_id is not None:
                    scope_key = (self.sid, scene_id_key, frame_id, generation)
                    latest_obs_id = obs_index.get(scope_key)
                    if latest_obs_id and isinstance(observations.get(latest_obs_id), dict):
                        observation_id = latest_obs_id
                        source_obs_rec = observations[latest_obs_id]
                        scoped_pool.extend(
                            _norm_cand(c) for c in (source_obs_rec.get("candidates") or []) if isinstance(c, dict)
                        )
                else:
                    # No frameId/observationId given: use only active localHighlight + latest observation for this studio/scene
                    if isinstance(active_hl, dict):
                        hl_gen_ok = cur_gen is None or active_hl.get("generation") in (None, cur_gen)
                        if hl_gen_ok:
                            scoped_pool.append(_norm_cand(active_hl))
                    latest_obs_id = self.ctx.get("_latestObservationId")
                    if latest_obs_id and isinstance(observations.get(latest_obs_id), dict):
                        obs_rec = observations[latest_obs_id]
                        if (
                            obs_rec.get("studioId") == self.sid
                            and obs_rec.get("sceneIdentityKey") == scene_id_key
                            and (cur_gen is None or obs_rec.get("streamGeneration") in (None, cur_gen))
                        ):
                            observation_id = latest_obs_id
                            source_obs_rec = obs_rec
                            scoped_pool.extend(_norm_cand(c) for c in (obs_rec.get("candidates") or []) if isinstance(c, dict))
                if isinstance(source_obs_rec, dict):
                    spatial_verified = bool(source_obs_rec.get("spatialVerified", True))
                    editable = bool(source_obs_rec.get("editable", True))
                    if source_obs_rec.get("alignment"):
                        spatial_alignment = str(source_obs_rec["alignment"])

                # Allow active localHighlight only when not querying a specific observationId and generation/scope match
                if isinstance(active_hl, dict) and obs_id_arg is None:
                    hl_norm = _norm_cand(active_hl)
                    hl_gen_ok = cur_gen is None or active_hl.get("generation") in (None, cur_gen)
                    hl_same_scope = (
                        hl_gen_ok
                        and (frame_id is None or active_hl.get("frameId") in (None, frame_id))
                        and (generation is None or active_hl.get("generation") in (None, generation))
                    )
                    if hl_same_scope and hl_norm not in scoped_pool:
                        scoped_pool.insert(0, hl_norm)

                # Match priority: exact candidateId or exact instanceId first
                exact_matches: list[Json] = []
                name_matches: list[Json] = []
                seen_ids: set[str] = set()
                for item in scoped_pool:
                    iid = str(item.get("instanceId") or item.get("id") or "")
                    cid = str(item.get("candidateId") or "")
                    if want and (want == cid or (iid and want == iid)):
                        key_dedup = iid or f"cid:{cid}"
                        if key_dedup not in seen_ids:
                            seen_ids.add(key_dedup)
                            exact_matches.append(item)
                    elif want and want in {str(item.get("fullName") or ""), str(item.get("name") or "")}:
                        key_dedup = iid or f"path:{item.get('fullName')}:{cid}"
                        if key_dedup not in seen_ids:
                            seen_ids.add(key_dedup)
                            name_matches.append(item)

                if exact_matches:
                    candidates = [exact_matches[0]]
                elif len(name_matches) == 1:
                    candidates = [name_matches[0]]
                elif len(name_matches) > 1:
                    # Disambiguate same-name siblings via active localHighlight instanceId if available
                    hl_id = str(active_hl.get("instanceId") or "") if isinstance(active_hl, dict) else ""
                    hl_pick = [m for m in name_matches if hl_id and str(m.get("instanceId") or "") == hl_id]
                    if len(hl_pick) == 1:
                        candidates = [hl_pick[0]]
                    else:
                        return dict(
                            ok=False,
                            mutated=False,
                            verified=False,
                            status="rejected",
                            errorCode="AMBIGUOUS_TARGET",
                            error=f"Multiple instances match '{want}'; specify instanceId, candidateId, or highlight one target.",
                            data={
                                "candidate": want,
                                "frameId": frame_id,
                                "generation": generation,
                                "observationId": observation_id,
                                "matches": name_matches,
                            },
                            summary=f"存在 {len(name_matches)} 个同名目标「{want}」，请通过实例 ID 或工作台高亮指定具体目标。",
                        )

            if not candidates:
                return dict(
                    ok=False,
                    mutated=False,
                    verified=False,
                    status="rejected",
                    errorCode="CANDIDATE_NOT_FOUND",
                    error=f"Candidate '{want}' not found in current observation context.",
                    data={"candidate": want, "frameId": frame_id, "generation": generation, "observationId": observation_id},
                    summary=f"未找到候选目标：{want}",
                )
        else:
            await self.guard()
            req_level = str(args.get("level") or "outer")
            payload: Json = {"op": "resolve", "identity": self.binding["sceneIdentity"], "level": req_level}
            if "uv" in args and args["uv"] is not None:
                payload["uv"] = args["uv"]
            if "box" in args and args["box"] is not None:
                payload["box"] = args["box"]
            res = await _execute(self.bridge, self.sid, payload)
            await self.guard()
            if vs is not None:
                post_gen = getattr(vs, "_generation", None)
                if cur_gen is not None and post_gen != cur_gen:
                    return dict(
                        ok=False,
                        mutated=False,
                        verified=False,
                        status="rejected",
                        errorCode="STALE_FRAME",
                        error="Viewport stream generation changed during 3D raycast; discarding stale resolve result.",
                        data={"frameId": frame_id, "generation": generation, "currentGeneration": post_gen},
                        summary="空间定位期间视口流代次已变化（STALE_FRAME），已丢弃过期结果。",
                    )
                if frame_id is not None and hasattr(vs, "get_frame") and vs.get_frame(frame_id, generation=generation) is None:
                    return dict(
                        ok=False,
                        mutated=False,
                        verified=False,
                        status="rejected",
                        errorCode="STALE_FRAME",
                        error=f"Frame {frame_id} expired or invalidated during 3D raycast.",
                        data={"frameId": frame_id, "generation": generation},
                        summary=f"空间定位期间帧 {frame_id} 已失效（STALE_FRAME），已丢弃过期结果。",
                    )
            _check(res.get("ok") is True, res.get("error", "Studio 空间定位失败。"))
            candidates = [_norm_cand(c) for c in (res.get("candidates") or []) if isinstance(c, dict)]
            viewport_size = res.get("viewportSize")
            resolved_camera = res.get("camera") if isinstance(res.get("camera"), dict) else None

            # Verify bound frame camera alignment using the unified drift check shared with viewport_stream
            if isinstance(bound_frame, dict):
                if isinstance(bound_frame.get("camera"), dict) and isinstance(resolved_camera, dict):
                    from gas.engines.viewport_stream import cameras_drifted

                    if cameras_drifted(bound_frame["camera"], resolved_camera):
                        return dict(
                            ok=False,
                            mutated=False,
                            verified=False,
                            status="rejected",
                            errorCode="CAMERA_DRIFTED",
                            error=f"Studio camera moved since frame {frame_id} was captured; refusing mismatched 3D raycast.",
                            data={"frameId": frame_id, "generation": generation, "frameCamera": bound_frame["camera"], "currentCamera": resolved_camera},
                            summary=f"帧 {frame_id} 捕获后相机已移动（CAMERA_DRIFTED），已拒绝按旧画面误定位。",
                        )
                    spatial_alignment = "camera_aligned"
                    spatial_verified = True
                    editable = True
                else:
                    spatial_alignment = "image_only"
                    spatial_verified = False
                    editable = False

            # Record this fresh observation under a unique observationId scoped by (studioId, sceneIdentity, frameId, generation)
            observation_id = f"obs_{uuid.uuid4().hex[:12]}"
            observations = self.ctx.setdefault("_observations", {})
            obs_index = self.ctx.setdefault("_observationIndex", {})
            if isinstance(observations, dict):
                observations[observation_id] = {
                    "observationId": observation_id,
                    "studioId": self.sid,
                    "sceneIdentityKey": scene_id_key,
                    "frameId": frame_id,
                    "generation": generation,
                    "streamGeneration": generation if generation is not None else cur_gen,
                    "alignment": spatial_alignment,
                    "spatialVerified": spatial_verified,
                    "editable": editable,
                    "level": req_level,
                    "candidates": [dict(c) for c in candidates],
                    "createdAt": time.time(),
                }
                self.ctx["_latestObservationId"] = observation_id
            if isinstance(obs_index, dict):
                obs_index[(self.sid, scene_id_key, frame_id, generation)] = observation_id
            self.ctx["candidates"] = [dict(c) for c in candidates]

        primary = candidates[0] if candidates else None
        primary_handle = str(primary.get("instanceHandle") or "").strip() if isinstance(primary, dict) else ""
        identity_status = "verified_handle" if primary_handle else "unverified_handle"
        if primary is not None and not primary_handle:
            editable = False
        target_ref = f"tref_{uuid.uuid4().hex[:12]}" if primary is not None else None
        if target_ref is not None:
            store = self.ctx.setdefault("_targetRefs", {})
            if isinstance(store, dict):
                store[target_ref] = {
                    "targetRef": target_ref,
                    "targetId": str(primary.get("instanceId") or primary.get("id") or ""),
                    "instanceHandle": primary_handle,
                    "identityStatus": identity_status,
                    "level": str(primary.get("level") or args.get("level") or "outer"),
                    "studioId": self.sid,
                    "sceneIdentityKey": scene_id_key,
                    "observationId": observation_id,
                    "frameId": frame_id,
                    "generation": generation,
                    "streamGeneration": generation if generation is not None else cur_gen,
                    "alignment": spatial_alignment,
                    "spatialVerified": spatial_verified,
                    "editable": editable,
                    "primary": primary,
                    "candidates": candidates,
                    "createdAt": time.time(),
                }
        data: Json = {
            "targetRef": target_ref,
            "observationId": observation_id,
            "studioId": self.sid,
            "frameId": frame_id,
            "generation": generation,
            "alignment": spatial_alignment,
            "spatialVerified": spatial_verified,
            "identityStatus": identity_status,
            "editable": editable,
            "count": len(candidates),
            "candidates": candidates,
            "primary": primary,
        }
        if viewport_size is not None:
            data["viewportSize"] = viewport_size
        if resolved_camera is not None:
            data["camera"] = resolved_camera
        return dict(
            ok=True,
            mutated=False,
            verified=True,
            status="verified",
            data=data,
            evidence=dict(studioId=self.sid, fingerprint=_digest(data)),
            summary=f"已完成只读空间定位，解析到 {len(candidates)} 个候选目标。",
        )

    async def capture(self, args: Json, *, agent: Any = None) -> Json:
        await self.guard()
        cam_pos = args.get("cameraPosition")
        look_at = args.get("lookAtPosition")
        label = str(args.get("label") or "").strip()
        use_live = bool(args.get("useLiveFrame")) or args.get("frameId") is not None or args.get("generation") is not None
        raw_bytes: bytes | None = None
        source = "studio_bridge"
        frame_id_out: int | None = None
        gen_out: int | None = None
        measured_camera: Json | None = None
        camera_measured = False
        errors: list[str] = []

        vs = getattr(agent, "viewport_stream", None) if agent is not None else None
        if use_live:
            _check(vs is not None, "视口流不可用，无法截取同帧画面。")
            req_fid = args.get("frameId")
            req_gen = args.get("generation")
            if req_fid is not None:
                snap = vs.get_frame(req_fid, generation=req_gen) if hasattr(vs, "get_frame") else None
                if snap is None:
                    return dict(
                        ok=False,
                        mutated=False,
                        verified=False,
                        status="rejected",
                        errorCode="STALE_FRAME",
                        error=f"Frame {req_fid} is unavailable or stream generation changed.",
                        data={"frameId": req_fid, "generation": req_gen},
                        summary=f"帧 {req_fid} 已过期或流代次变化（STALE_FRAME）。",
                    )
            else:
                snap = vs.get_latest_frame_snapshot() if hasattr(vs, "get_latest_frame_snapshot") else None
                if snap is None:
                    return dict(
                        ok=False,
                        mutated=False,
                        verified=False,
                        status="rejected",
                        errorCode="NO_LIVE_FRAME",
                        error="No fresh live frame available in viewport_stream.",
                        data={"frameId": req_fid, "generation": req_gen},
                        summary="视口流当前没有可用实时帧（NO_LIVE_FRAME）。",
                    )
                if req_gen is not None and snap.get("generation") != req_gen:
                    return dict(
                        ok=False,
                        mutated=False,
                        verified=False,
                        status="rejected",
                        errorCode="STALE_FRAME",
                        error=f"Latest live frame generation {snap.get('generation')} does not match requested generation {req_gen}.",
                        data={"frameId": snap.get("frameId"), "generation": req_gen, "currentGeneration": snap.get("generation")},
                        summary="实时帧代次与请求不一致（STALE_FRAME）。",
                    )
            raw_bytes = bytes(snap["jpeg"])
            source = "viewport_stream"
            frame_id_out = snap.get("frameId")
            gen_out = snap.get("generation")
            if snap.get("alignment") == "camera_aligned" and isinstance(snap.get("camera"), dict):
                measured_camera = dict(snap["camera"])
                camera_measured = True
        else:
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

            if not raw_bytes and vs is not None:
                if hasattr(vs, "get_latest_frame_snapshot"):
                    try:
                        snap = vs.get_latest_frame_snapshot()
                        if snap and snap.get("jpeg"):
                            raw_bytes = bytes(snap["jpeg"])
                            source = "viewport_stream"
                            frame_id_out = snap.get("frameId")
                            gen_out = snap.get("generation")
                            if snap.get("alignment") == "camera_aligned" and isinstance(snap.get("camera"), dict):
                                measured_camera = dict(snap["camera"])
                                camera_measured = True
                    except Exception as exc:
                        errors.append(f"viewport_stream: {exc}")
                if not raw_bytes and hasattr(vs, "get_latest_frame_jpeg"):
                    try:
                        frame = vs.get_latest_frame_jpeg()
                        if frame and frame[0]:
                            raw_bytes = bytes(frame[0])
                            source = "viewport_stream"
                    except Exception as exc:
                        errors.append(f"viewport_stream: {exc}")

        err_msg = "; ".join(errors) or "Studio 未返回图像"
        _check(bool(raw_bytes), f"无法获取实机画面：{err_msg}")
        if source == "viewport_stream" and frame_id_out is not None and vs is not None and hasattr(vs, "pin_frame"):
            try:
                vs.pin_frame(
                    frame_id_out,
                    generation=gen_out,
                    owner=str(self.ctx.get("runId") or ""),
                    ttl_sec=60.0,
                )
            except TypeError:
                vs.pin_frame(frame_id_out, generation=gen_out)
        requested_camera = {"position": cam_pos, "lookAt": look_at} if (cam_pos or look_at) else None
        record = _evidence.save_screenshot_evidence(
            Path(self.ctx["dataDir"]),
            str(self.ctx.get("projectId") or ""),
            str(self.ctx.get("sessionId") or ""),
            str(self.ctx.get("runId") or ""),
            raw_bytes,
            studio_id=self.sid,
            scene_identity_key=_digest(self.binding.get("sceneIdentity") or {}),
            label=label,
            camera=measured_camera,
            requested_camera=requested_camera,
            source=source,
            frame_id=frame_id_out,
            generation=gen_out,
            camera_measured=camera_measured,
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

    async def prepare(self, db: sqlite3.Connection, token: str, name: str, args: Json, *, agent: Any = None) -> Json:
        plan: Json
        if name == "scene.undo":
            original = _lookup(db, args["undoToken"])
            _check(
                original and _bindings_compatible(original["binding"], self.binding) and original["status"] == "verified",
                "未找到此工程与会话的可撤销操作。",
            )
            plan = _undo_plan(original)
        elif name == "scene.create":
            plan = dict(action="create", scope={"modelId": token}, **args)
        elif name == "scene.patch" and "modelTransform" in args:
            if args.get("targetRef"):
                target_id, entry = self._resolve_target_ref(args["targetRef"], agent=agent, require_editable=True)
                exp_handle = str(entry.get("instanceHandle") or (entry.get("primary") or {}).get("instanceHandle") or "").strip()
                plan = dict(
                    action="model_transform",
                    scope=_canonical_target_scope(target_id, exp_handle),
                    ignoreSelection=True,
                    readLimit=_READ_LIMIT,
                    targetRef=args["targetRef"],
                    targetId=target_id,
                    modelTransform=args["modelTransform"],
                )
            elif args.get("modelId"):
                plan = dict(
                    action="model_transform",
                    scope={"modelId": args["modelId"]},
                    readLimit=_READ_LIMIT,
                    modelTransform=args["modelTransform"],
                )
            else:
                picks = _picks(self.ctx)
                plan = dict(
                    action="model_transform",
                    scope={"picks": picks} if picks else {},
                    readLimit=_READ_LIMIT,
                    modelTransform=args["modelTransform"],
                )
        elif args.get("targetRef"):
            target_id, entry = self._resolve_target_ref(args["targetRef"], agent=agent, require_editable=True)
            exp_handle = str(entry.get("instanceHandle") or (entry.get("primary") or {}).get("instanceHandle") or "").strip()
            plan = dict(
                action="patch",
                scope=_canonical_target_scope(target_id, exp_handle),
                ignoreSelection=True,
                readLimit=_READ_LIMIT,
                targetRef=args["targetRef"],
                targetId=target_id,
                changes=args["changes"],
            )
        else:
            plan = dict(action="patch", scope=_patch_scope(self.ctx, args["changes"]), **args)
        scope = plan["scope"]
        ignore_sel = bool(plan.get("ignoreSelection"))
        before = (await self.read(scope, ignore_selection=ignore_sel, read_limit=_READ_LIMIT))["state"]
        if name == "scene.patch" and plan["action"] == "model_transform":
            if ignore_sel:
                _check(bool(before.get("parts")), "目标模型已不存在或已被替换，已停止写入。")
                _check_expected_instance_handles(before, scope.get("expectedHandles"))
            _check(isinstance(before.get("modelPivot"), list) and len(before["modelPivot"]) == 12, "目标不是单个可变换的 Model，无法执行 modelTransform。")
            _check_model_transform_constraints(before)
            plan["expectedPivot"] = _compute_pivot_after(before["modelPivot"], args["modelTransform"])
        elif name == "scene.patch":
            if ignore_sel:
                _check(bool(before.get("parts")), "目标实例已不存在或已被替换（未找到对应部件），已停止写入。")
                _check_expected_instance_handles(before, scope.get("expectedHandles"))
            eff_sel = [] if ignore_sel else self.selection
            data = _view(before, self.binding, scope, eff_sel)
            versions = {p["id"]: p["fingerprint"] for p in data["parts"] if not p["locked"]}
            _check(
                all(versions.get(c["id"]) == c["fingerprint"] for c in args["changes"]),
                "选区或版本已改变，或目标已锁定。请重新读取。",
            )
            _check_part_transform_constraints(before, args["changes"])
        elif name == "scene.create":
            _check(not before.get("model"), "模型标识已存在。")
        elif plan["action"] in ("restore", "model_transform_restore"):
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
        if action in ("patch", "restore", "model_transform", "model_transform_restore"):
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
        eff_sel = [] if plan.get("ignoreSelection") else record["selection"]
        data = _view(after, self.binding, plan["scope"], eff_sel)
        changed = (
            [c["id"] for c in plan["changes"]]
            if "changes" in plan
            else list(_rows(after if action in ("create", "model_transform", "model_transform_restore") else plan["before"]))
        )
        data["changedIds"] = changed
        changed_set = set(changed)
        changed_paths: list[str] = []
        for p in after.get("parts") or []:
            if isinstance(p, dict) and p.get("id") in changed_set and isinstance(p.get("path"), str) and p["path"]:
                changed_paths.append(p["path"])
        root_paths: list[str] = []
        for raw_root in (after.get("roots") or plan["before"].get("roots") or []):
            if isinstance(raw_root, str):
                try:
                    parsed_root = json.loads(raw_root)
                    if isinstance(parsed_root, list) and parsed_root and isinstance(parsed_root[0], str) and parsed_root[0]:
                        root_paths.append(parsed_root[0])
                except Exception:
                    pass
        if changed_paths:
            data["changedPaths"] = changed_paths
        if root_paths:
            data["rootPaths"] = root_paths
            if action in ("model_transform", "model_transform_restore") and len(root_paths) == 1:
                data["modelRootPath"] = root_paths[0]
        if action in ("model_transform", "model_transform_restore"):
            data["action"] = action
            data["modelTransformed"] = True
        if plan.get("targetRef"):
            data["targetRef"] = plan["targetRef"]
            data["targetId"] = plan.get("targetId")
        label = {
            "create": "创建",
            "patch": "修改",
            "remove": "撤销创建",
            "restore": "恢复",
            "model_transform": "整体变换",
            "model_transform_restore": "恢复整体变换",
        }[action]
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
        if action in ("create", "patch", "model_transform"):
            receipt["undoToken"] = plan["token"]
        record.update(after=after, result=receipt, status="verified")
        return receipt

    async def write(self, db: sqlite3.Connection, name: str, args: Json, *, agent: Any = None) -> Json:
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
            check_cb = ctx.get("_checkCommitBoundary")
            try:
                plan = await self.prepare(db, token, name, args, agent=agent)
                await self.guard()
            except ValueError:
                if callable(check_cb):
                    abort = check_cb()
                    if isinstance(abort, dict):
                        return abort
                raise
            if callable(check_cb):
                abort = check_cb()
                if isinstance(abort, dict):
                    return abort
            from . import transactions as _transactions

            tref_abort = _transactions.validate_target_ref_boundary(
                agent,
                ctx,
                args,
                studio_id=self.sid,
                scene_identity=self.binding.get("sceneIdentity"),
            )
            if isinstance(tref_abort, dict):
                return tref_abort
            ignore_sel = bool(plan.get("ignoreSelection"))
            record = dict(
                status="sent",
                binding=self.binding,
                digest=digest,
                selection=[] if ignore_sel else self.selection,
                runId=ctx["runId"],
                callId=ctx["callId"],
                plan=plan,
            )
            # Short local transaction. The unique pending-studio index also serializes
            # writers in other processes. Never hold a SQLite transaction across await.
            with db:
                db.execute("INSERT INTO scene_ops VALUES(?,?,'sent',?)", (token, self.sid, _encode(record)))
            write_payload = dict(plan, op="write")
            if not ignore_sel:
                write_payload["selection"] = self.selection
            try:
                result = await _execute(self.bridge, self.sid, write_payload)
            except Exception:
                # Lost acknowledgement: only the independent read below may resolve it.
                result = None
            if result is not None and result["ok"] is False:
                rejected = _failure(result.get("error", "Studio 拒绝写入。"), "conflict")
                record.update(status="conflict", result=rejected)
                with db:
                    _finish(db, record)
                return rejected
            if isinstance(result, dict) and isinstance(result.get("detachedJoints"), dict):
                record["detachedJoints"] = result["detachedJoints"]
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
    out: Json = dict(ok=False, mutated=False, verified=False, status=status, summary=summary)
    m = re.match(r"^([A-Z][A-Z0-9_]{2,40}):\s*", str(summary or ""))
    if m:
        out["errorCode"] = m.group(1)
    return out


_DRAFT_SHAPE_MAP = {
    "block": "Block",
    "box": "Block",
    "cube": "Block",
    "ball": "Ball",
    "sphere": "Ball",
    "cylinder": "Cylinder",
    "wedge": "Wedge",
    "cornerwedge": "CornerWedge",
}


def _rot_mat_xyz_deg(rot_deg: list[float]) -> list[list[float]]:
    rx, ry, rz = (math.radians(float(a)) for a in rot_deg)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    # Rx @ Ry @ Rz (matches Roblox CFrame.fromEulerAnglesXYZ / CFrame.Angles)
    return [
        [cy * cz, -cy * sz, sy],
        [cx * sz + sx * sy * cz, cx * cz - sx * sy * sz, -sx * cy],
        [sx * sz - cx * sy * cz, sx * cz + cx * sy * sz, cx * cy],
    ]


def _mat_mul(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    return [
        [sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)]
        for i in range(3)
    ]


def _mat_vec(m: list[list[float]], v: list[float]) -> list[float]:
    return [
        round(m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2], 4),
        round(m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2], 4),
        round(m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2], 4),
    ]


def _mat_to_xyz_deg(m: list[list[float]]) -> list[float]:
    sy = max(-1.0, min(1.0, m[0][2]))
    ry = math.asin(sy)
    if abs(sy) < 0.999999:
        rx = math.atan2(-m[1][2], m[2][2])
        rz = math.atan2(-m[0][1], m[0][0])
    else:
        rx = math.atan2(m[2][1], m[1][1])
        rz = 0.0
    out = [round(math.degrees(rx), 4), round(math.degrees(ry), 4), round(math.degrees(rz), 4)]
    return [0.0 if abs(v) < 1e-4 else v for v in out]


def _rotate_xyz_deg(vec: list[float], rot_deg: list[float]) -> list[float]:
    return _mat_vec(_rot_mat_xyz_deg(rot_deg), [float(vec[0]), float(vec[1]), float(vec[2])])


def _resolve_draft_placement(ctx: Json, args: Json) -> tuple[Json, Json, Json]:
    from ..creator_workbench_tools import AssetWorkbenchManager, workbench_service

    draft_id = str(args["draftId"]).strip()
    req_version = str(args.get("versionId") or "").strip() or None
    store = workbench_service(AssetWorkbenchManager, ctx["dataDir"])
    store.reload_state()
    draft = store.get_draft(draft_id)
    _check(
        draft and draft.get("status") == "ready" and isinstance(draft.get("parts"), list) and draft["parts"],
        "找不到可入场的已保存模型草稿。",
    )
    draft_project = (
        draft.get("projectId")
        or (draft.get("meta") or {}).get("projectId")
        or (ctx.get("_draftProjects") or {}).get(draft_id)
    )
    if ctx.get("projectId"):
        if not draft_project:
            raise ValueError("UNOWNED_DRAFT: 草稿无工程归属，禁止自动解析入场。")
        if str(draft_project) != str(ctx["projectId"]):
            raise ValueError("草稿不属于当前工程，已停止入场。")
    known = ctx.setdefault("_draftVersions", {})
    actual_version = str(draft.get("versionId") or "")
    target_draft = draft
    if req_version is not None and req_version != actual_version:
        hist_snap: Json | None = None
        get_ver = getattr(store, "get_draft_version", None)
        if callable(get_ver):
            try:
                ver_res = get_ver(draft_id, req_version)
            except TypeError:
                ver_res = None
            if isinstance(ver_res, dict) and ver_res.get("ok") is True and isinstance(ver_res.get("parts"), list) and ver_res["parts"]:
                hist_snap = ver_res
        if hist_snap is None:
            matched_ver = next(
                (
                    v for v in (draft.get("versions") or [])
                    if isinstance(v, dict) and str(v.get("versionId") or "") == req_version
                ),
                None,
            )
            if isinstance(matched_ver, dict):
                v_state = matched_ver.get("state") if isinstance(matched_ver.get("state"), dict) else {}
                v_parts = v_state.get("parts") if isinstance(v_state.get("parts"), list) else matched_ver.get("parts")
                if isinstance(v_parts, list) and v_parts:
                    hist_snap = {
                        "draftId": draft_id,
                        "versionId": req_version,
                        "name": v_state.get("name") or matched_ver.get("name") or draft.get("name"),
                        "status": v_state.get("status") or matched_ver.get("status") or draft.get("status") or "ready",
                        "parts": v_parts,
                        "projectId": v_state.get("projectId") or draft_project,
                        "isHistoricalVersion": True,
                        "currentVersionId": actual_version,
                    }
        if hist_snap is None:
            raise ValueError("草稿版本已变化，请重新读取后再入场。")
        hist_project = hist_snap.get("projectId") or draft_project
        if hist_project and ctx.get("projectId") and str(hist_project) != str(ctx["projectId"]):
            raise ValueError("草稿不属于当前工程，已停止入场。")
        if hist_snap.get("status") not in (None, "ready"):
            raise ValueError("找不到可入场的已保存模型草稿。")
        # Build a read-only shallow copy for placement without mutating the active draft.
        target_draft = {
            **draft,
            "draftId": str(hist_snap.get("draftId") or draft_id),
            "versionId": str(hist_snap.get("versionId") or req_version),
            "name": hist_snap.get("name") or draft.get("name"),
            "status": str(hist_snap.get("status") or draft.get("status") or "ready"),
            "parts": [dict(p) if isinstance(p, dict) else p for p in hist_snap["parts"]],
            "isHistoricalVersion": True,
            "currentVersionId": actual_version,
        }
    else:
        if actual_version != known.get(draft_id, actual_version):
            raise ValueError("草稿版本已变化，请重新读取后再入场。")
        known[draft_id] = actual_version

    raw_parts = target_draft["parts"]
    _check(1 <= len(raw_parts) <= _LIMIT, f"草稿部件数超出实机单次入场上限（1..{_LIMIT}）。")
    offset = [float(v) for v in args.get("position", [0.0, 0.0, 0.0])]
    rot_deg = [float(v) for v in args.get("rotation", [0.0, 0.0, 0.0])]
    scale = float(args.get("scale", 1.0))
    place_name = str(args.get("name") or target_draft.get("name") or draft_id).strip()[:100]
    _check(_name(place_name), "入场模型名称无效。")

    place_mat = _rot_mat_xyz_deg(rot_deg)
    cyl_align_mat = _rot_mat_xyz_deg([0.0, 0.0, 90.0])
    unsupported_parts: list[str] = []
    for idx, p in enumerate(raw_parts):
        _check(isinstance(p, dict), f"草稿第 {idx + 1} 个部件格式无效。")
        pname = str(p.get("name") or f"Part_{idx + 1}").strip()[:100]
        shape_key = str(p.get("shape") or "block").strip().lower()
        if shape_key not in _DRAFT_SHAPE_MAP:
            unsupported_parts.append(f"{pname}({shape_key})")
    if unsupported_parts:
        raise ValueError(
            "草稿包含 Studio 原生基础部件暂不支持无损转换的形状："
            f"{', '.join(unsupported_parts)}。原草稿已保留，未执行入场写入。"
        )

    scene_parts: list[Json] = []
    for idx, p in enumerate(raw_parts):
        pname = str(p.get("name") or f"Part_{idx + 1}").strip()[:100]
        pos_raw = p.get("pos") if "pos" in p else p.get("position")
        size_raw = p.get("size")
        _check(
            isinstance(pos_raw, list) and len(pos_raw) == 3 and isinstance(size_raw, list) and len(size_raw) == 3,
            f"草稿部件「{pname}」缺少有效的 pos/size。",
        )
        scaled_pos = [float(pos_raw[i]) * scale for i in range(3)]
        rotated_pos = _mat_vec(place_mat, scaled_pos) if any(rot_deg) else [round(v, 4) for v in scaled_pos]
        world_pos = [round(rotated_pos[i] + offset[i], 4) for i in range(3)]
        shape_key = str(p.get("shape") or "block").strip().lower()
        roblox_shape = _DRAFT_SHAPE_MAP[shape_key]
        if roblox_shape == "Cylinder":
            # Three.js cylinder height is along Y (size[1]); Roblox Cylinder length is along X (size[0]).
            world_size = [
                round(max(0.01, float(size_raw[1]) * scale), 4),
                round(max(0.01, float(size_raw[0]) * scale), 4),
                round(max(0.01, float(size_raw[2]) * scale), 4),
            ]
        else:
            world_size = [round(max(0.01, float(size_raw[i]) * scale), 4) for i in range(3)]

        part_obj: Json = {
            "name": pname,
            "shape": roblox_shape,
            "position": world_pos,
            "size": world_size,
        }
        if _color(p.get("color")):
            part_obj["color"] = p["color"]

        part_rot_rad = p.get("rot")
        has_part_rot = isinstance(part_rot_rad, list) and len(part_rot_rad) == 3
        part_rot_deg = [math.degrees(float(part_rot_rad[i])) for i in range(3)] if has_part_rot else [0.0, 0.0, 0.0]
        if has_part_rot or any(rot_deg) or roblox_shape == "Cylinder":
            world_mat = _mat_mul(place_mat, _rot_mat_xyz_deg(part_rot_deg))
            if roblox_shape == "Cylinder":
                world_mat = _mat_mul(world_mat, cyl_align_mat)
            combined_rot = _mat_to_xyz_deg(world_mat)
            if any(combined_rot):
                part_obj["rotation"] = combined_rot

        if isinstance(p.get("material"), str) and re.fullmatch("[A-Za-z]{1,40}", p["material"]):
            part_obj["material"] = p["material"]
        if p.get("transparency") is not None and _number(p["transparency"], 0, 1):
            part_obj["transparency"] = float(p["transparency"])
        if type(p.get("canCollide")) is bool:
            part_obj["canCollide"] = p["canCollide"]
        scene_parts.append(part_obj)

    create_args: Json = {"name": place_name, "parts": scene_parts}
    _validate("scene.create", create_args)
    placement = {"position": offset, "rotation": rot_deg, "scale": scale}
    return target_draft, create_args, placement


async def invoke(agent: Any, name: str, args: dict, ctx: dict) -> dict:
    """Use the runtime's authorization/context gate. Never accept a Studio id from tool arguments."""
    try:
        _validate(name, args)
        _check(ctx.get("allowStudio", True) and ctx["context_ok"](), "Studio 上下文不可用。")
        scene = _Scene(agent.studio_bridge, ctx)
        if name == "scene.inspect":
            return await scene.inspect(args, agent=agent)
        if name == "scene.overview":
            return await scene.overview(args)
        if name == "scene.probe":
            return await scene.probe(args)
        if name == "scene.capture":
            return await scene.capture(args, agent=agent)
        if name == "scene.resolve":
            return await scene.resolve(args, agent=agent)
        placed_meta: tuple[Json, Json] | None = None
        write_name, write_args = name, args
        if name == "scene.place_model":
            draft, create_args, placement = _resolve_draft_placement(ctx, args)
            write_name, write_args = "scene.create", create_args
            placed_meta = (draft, placement)
        path = Path(ctx["dataDir"]) / "scene_operations.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS scene_ops(
                    token TEXT PRIMARY KEY, studio TEXT NOT NULL, status TEXT NOT NULL, record TEXT NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS scene_pending ON scene_ops(studio) WHERE status='sent';
            """)
            receipt = await scene.write(db, write_name, write_args, agent=agent)
        if placed_meta is not None and receipt.get("ok") and receipt.get("verified"):
            draft, placement = placed_meta
            place_name = write_args["name"]
            model_id = (receipt.get("data") or {}).get("modelId") or receipt.get("undoToken")
            if isinstance(receipt.get("data"), dict):
                receipt["data"].update(
                    draftId=draft["draftId"],
                    draftVersionId=draft["versionId"],
                    isHistoricalVersion=bool(draft.get("isHistoricalVersion", False)),
                    placedInStudio=True,
                    placement=placement,
                )
            ctx["placedInStudio"] = True
            ctx["placedModel"] = {
                "modelId": model_id,
                "draftId": draft["draftId"],
                "draftVersionId": draft["versionId"],
                "isHistoricalVersion": bool(draft.get("isHistoricalVersion", False)),
                "name": place_name,
                "placement": placement,
                "partCount": len(write_args["parts"]),
                "undoToken": receipt.get("undoToken"),
            }
            receipt["draftId"] = draft["draftId"]
            receipt["draftVersionId"] = draft["versionId"]
            receipt["placedInStudio"] = True
            receipt["summary"] = (
                f"已将草稿「{place_name}」（{draft['draftId']}@{draft['versionId']}）"
                f"入场到 Studio 并回读 {len(write_args['parts'])} 个部件。"
            )
        return receipt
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
        if not record or not _bindings_compatible(record["binding"], scene.binding) or record.get("callId") != op["id"]:
            return None
        if record["status"] == "verified":
            return record["result"]
        if record["status"] != "sent":
            return None
        receipt = await scene.reconcile(record)
        with db:
            _finish(db, record)
        return receipt
