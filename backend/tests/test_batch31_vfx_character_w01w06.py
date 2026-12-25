"""Batch 31 offline regression suite: vfx_entities runtime, entity locks (W01), VFX lifecycle (W02/X06),
playable isolated copy & disconnect draft preservation (W04), and multi-engine adapter probing (W05).
"""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

from gas.agent.runtime import vfx_entities
from gas.engines.entity_inspector import EntityInspector
from gas.engines.multi_engine_adapter import MultiEngineCommandRouter
from gas.engines.playable_template import DEFAULT_RAINY_CAMP_PARAMS, PlaytestTuningManager


class _FakeAgent:
    def __init__(self, bridge: Any) -> None:
        self.studio_bridge = bridge


def _wrap_json(data: dict[str, Any]) -> str:
    return "@@GAS_JSON@@" + json.dumps(data, ensure_ascii=False) + "@@END_GAS_JSON@@"


class _MockVfxStudioBridge:
    """In-memory Roblox Studio double executing real vfx_entities Luau intent accurately."""

    def __init__(self, studio_id: str = "studio-1", mode: str = "Edit") -> None:
        self.studio_id = studio_id
        self.mode = mode
        self.objects: dict[str, dict[str, Any]] = {
            "prop_lamp": {
                "path": "Workspace.LampProp",
                "partName": "LampHead",
                "locked": False,
                "sockets": {},
            }
        }
        self.calls: list[str] = []
        self.corrupt_next_attach_readback = False

    async def list_studios(self, poll_attempts: int = 1, poll_delay: float = 0.06) -> list[dict[str, Any]]:
        return [{"id": self.studio_id, "name": "QAPlace", "mode": self.mode, "placeId": 1001}]

    @staticmethod
    def _extract_lua_var(code: str, pattern: str) -> str:
        m = re.search(pattern, code)
        return json.loads(m.group(1)) if m else ""

    def _resolve_target(self, target_ref: str) -> tuple[str | None, dict[str, Any] | None, str]:
        ref = str(target_ref or "").strip()
        if ref in self.objects:
            return ref, self.objects[ref], ""
        norm_dbg = ref[6:] if ref.startswith("debug:") else ref
        by_dbg = [
            (oid, obj) for oid, obj in self.objects.items()
            if obj.get("debugId") and (obj["debugId"] == norm_dbg or f"debug:{obj['debugId']}" == ref)
        ]
        if len(by_dbg) > 1:
            return None, None, "AMBIGUOUS_TARGET"
        if len(by_dbg) == 1:
            return by_dbg[0][0], by_dbg[0][1], ""
        by_path = [(oid, obj) for oid, obj in self.objects.items() if obj.get("path") == ref]
        if len(by_path) > 1:
            return None, None, "AMBIGUOUS_TARGET"
        if len(by_path) == 1:
            return by_path[0][0], by_path[0][1], ""
        return None, None, "target_not_found"

    async def execute_luau(self, code: str, studio_id: str | None = None, timeout: float = 20.0) -> str:
        self.calls.append(code)
        # 1. Probe socket
        if "socketExisted=existed" in code:
            raw_ref = self._extract_lua_var(code, r'local _reqTargetRef = tostring\(("(?:[^"\\]|\\.)*")')
            sk = self._extract_lua_var(code, r"local att = target:FindFirstChild\((\"(?:[^\"\\]|\\.)*\"), true\)")
            vid = self._extract_lua_var(code, r'c:GetAttribute\("GameCraftVfxId"\) == ("(?:[^"\\]|\\.)*")')
            oid, obj, err = self._resolve_target(raw_ref)
            if not obj:
                return _wrap_json({"ok": False, "error": err})
            if obj["locked"]:
                return _wrap_json({"ok": False, "error": "locked"})
            children = obj["sockets"].get(sk)
            existed = children is not None
            owned = sum(1 for c in (children or []) if c["vfxId"] == vid)
            other = sum(1 for c in (children or []) if c["vfxId"] != vid)
            return _wrap_json({
                "ok": True,
                "targetObjectId": raw_ref,
                "targetPath": obj["path"],
                "socketName": sk,
                "socketExisted": existed,
                "ownedCount": owned,
                "otherChildrenCount": other,
            })

        # 2. Trigger VFX
        if "GameCraftTriggerCount" in code and "emitPerTrigger" in code:
            raw_ref = self._extract_lua_var(code, r'local _reqTargetRef = tostring\(("(?:[^"\\]|\\.)*")')
            sk = self._extract_lua_var(code, r"local att = target:FindFirstChild\((\"(?:[^\"\\]|\\.)*\"), true\)")
            vid = self._extract_lua_var(code, r'c:GetAttribute\("GameCraftVfxId"\) == ("(?:[^"\\]|\\.)*")')
            m_times = re.search(r"local times = (\d+)", code)
            m_emit = re.search(r"local emitPerTrigger = (\d+)", code)
            times = int(m_times.group(1)) if m_times else 1
            emit_n = int(m_emit.group(1)) if m_emit else 12
            oid, obj, err = self._resolve_target(raw_ref)
            if not obj:
                return _wrap_json({"ok": False, "error": err})
            if obj["locked"]:
                return _wrap_json({"ok": False, "error": "locked"})
            children = obj["sockets"].get(sk)
            if children is None:
                return _wrap_json({"ok": False, "error": "socket_not_found"})
            triggered = []
            for c in children:
                if c["vfxId"] == vid:
                    prev = int(c.get("triggerCount", 0))
                    c["triggerCount"] = prev + times
                    emitted = times * emit_n if c["className"] == "ParticleEmitter" else 0
                    triggered.append({
                        "name": c["name"],
                        "className": c["className"],
                        "layerId": c["layerId"],
                        "beforeCount": prev,
                        "afterCount": c["triggerCount"],
                        "emittedParticles": emitted,
                        "parentPath": f"{obj['path']}.{obj['partName']}.{sk}",
                    })
            if not triggered:
                return _wrap_json({"ok": False, "error": "vfx_binding_not_found"})
            return _wrap_json({
                "ok": True,
                "targetObjectId": raw_ref,
                "targetPath": obj["path"],
                "socketName": sk,
                "socketPath": f"{obj['path']}.{obj['partName']}.{sk}",
                "vfxId": vid,
                "triggerTimes": times,
                "triggeredNodes": triggered,
                "triggeredCount": len(triggered),
            })

        # 3. Safe remove VFX (enforces bindingId ownership, layer fingerprint, manual edit detection, and attachment creator ownership)
        if "remainingOwnedNodes" in code:
            raw_ref = self._extract_lua_var(code, r'local _reqTargetRef = tostring\(("(?:[^"\\]|\\.)*")')
            sk = self._extract_lua_var(code, r"local att = target:FindFirstChild\((\"(?:[^\"\\]|\\.)*\"), true\)")
            vid = self._extract_lua_var(code, r'c:GetAttribute\("GameCraftVfxId"\) == ("(?:[^"\\]|\\.)*")')
            req_bid = self._extract_lua_var(code, r'local reqBindingId = ("(?:[^"\\]|\\.)*")')
            check_layers = "local checkLayers = true" in code
            m_exp = re.search(r"local expectedLayers = HttpService:JSONDecode\((\"(?:[^\"\\]|\\.)*\")\)", code)
            expected_layers = json.loads(json.loads(m_exp.group(1))) if m_exp else []
            check_nodes = "local checkNodes = true" in code
            m_nodes = re.search(r"local expectedNodes = HttpService:JSONDecode\((\"(?:[^\"\\]|\\.)*\")\)", code)
            expected_nodes = json.loads(json.loads(m_nodes.group(1))) if m_nodes else []
            rm_att = "if true and attOwner == reqBindingId and remainingOwned == 0 and otherChildren == 0 then" in code
            oid, obj, err = self._resolve_target(raw_ref)
            if not obj:
                return _wrap_json({"ok": False, "error": err})
            if obj["locked"]:
                return _wrap_json({"ok": False, "error": "locked"})
            children = obj["sockets"].get(sk)
            if children is None:
                return _wrap_json({
                    "ok": True,
                    "removed": 0,
                    "remainingOwnedNodes": 0,
                    "preservedOtherChildren": 0,
                    "removedAttachment": False,
                    "hostPreserved": True,
                    "targetObjectId": raw_ref,
                    "socketName": sk,
                    "vfxId": vid,
                    "bindingId": req_bid,
                })
            owned = []
            kept = []
            foreign_same_vfx = 0
            for c in children:
                if c["vfxId"] == vid:
                    if req_bid:
                        if c.get("bindingId", "") == req_bid:
                            owned.append(c)
                        else:
                            foreign_same_vfx += 1
                            kept.append(c)
                    else:
                        owned.append(c)
                else:
                    kept.append(c)
            if req_bid and foreign_same_vfx > 0:
                return _wrap_json({
                    "ok": False,
                    "error": "binding_conflict_replaced",
                    "status": "binding_conflict_replaced",
                    "targetObjectId": raw_ref,
                    "socketName": sk,
                    "vfxId": vid,
                    "bindingId": req_bid,
                    "foreignCount": foreign_same_vfx,
                    "hostPreserved": True,
                })
            if req_bid and len(owned) == 0:
                return _wrap_json({
                    "ok": False,
                    "error": "binding_not_found",
                    "status": "binding_not_found",
                    "targetObjectId": raw_ref,
                    "socketName": sk,
                    "vfxId": vid,
                    "bindingId": req_bid,
                    "hostPreserved": True,
                })
            if check_layers and len(owned) > 0:
                found_ids = {c.get("layerId", "") for c in owned}
                if len(owned) != len(expected_layers) or any(lid not in found_ids for lid in expected_layers):
                    return _wrap_json({
                        "ok": False,
                        "error": "binding_fingerprint_mismatch",
                        "status": "manual_edit_conflict",
                        "targetObjectId": raw_ref,
                        "socketName": sk,
                        "vfxId": vid,
                        "bindingId": req_bid,
                        "hostPreserved": True,
                    })
            if check_nodes and expected_nodes:
                by_layer = {c.get("layerId", ""): c for c in owned}
                for snap in expected_nodes:
                    lid = str(snap.get("layerId") or "")
                    c = by_layer.get(lid)
                    if not c:
                        return _wrap_json({"ok": False, "error": "manual_edit_conflict", "status": "manual_edit_conflict", "reason": "missing_layer", "layerId": lid, "hostPreserved": True})
                    if snap.get("name") is not None and c.get("name") != snap.get("name"):
                        return _wrap_json({"ok": False, "error": "manual_edit_conflict", "status": "manual_edit_conflict", "reason": "renamed", "layerId": lid, "hostPreserved": True})
                    if snap.get("className") is not None and c.get("className") != snap.get("className"):
                        return _wrap_json({"ok": False, "error": "manual_edit_conflict", "status": "manual_edit_conflict", "reason": "class_changed", "layerId": lid, "hostPreserved": True})
                    if snap.get("childCount") is not None and int(c.get("childCount", 0)) != int(snap.get("childCount", 0)):
                        return _wrap_json({"ok": False, "error": "manual_edit_conflict", "status": "manual_edit_conflict", "reason": "children_modified", "layerId": lid, "hostPreserved": True})
                    if c.get("className") == "ParticleEmitter":
                        for pk, eps in (("rate", 0.1), ("speed", 0.1), ("lifetime", 0.1), ("size", 0.05)):
                            if snap.get(pk) is not None and c.get(pk) is not None and abs(float(c[pk]) - float(snap[pk])) > eps:
                                return _wrap_json({"ok": False, "error": "manual_edit_conflict", "status": "manual_edit_conflict", "reason": f"{pk}_modified", "layerId": lid, "hostPreserved": True})
                        if snap.get("color") is not None and c.get("color") is not None and str(c["color"]).lower() != str(snap["color"]).lower():
                            return _wrap_json({"ok": False, "error": "manual_edit_conflict", "status": "manual_edit_conflict", "reason": "color_modified", "layerId": lid, "hostPreserved": True})
                    elif c.get("className") == "PointLight":
                        for pk, eps in (("brightness", 0.1), ("range", 0.2)):
                            if snap.get(pk) is not None and c.get(pk) is not None and abs(float(c[pk]) - float(snap[pk])) > eps:
                                return _wrap_json({"ok": False, "error": "manual_edit_conflict", "status": "manual_edit_conflict", "reason": f"{pk}_modified", "layerId": lid, "hostPreserved": True})
                        if snap.get("color") is not None and c.get("color") is not None and str(c["color"]).lower() != str(snap["color"]).lower():
                            return _wrap_json({"ok": False, "error": "manual_edit_conflict", "status": "manual_edit_conflict", "reason": "color_modified", "layerId": lid, "hostPreserved": True})
            removed = len(owned)
            obj["sockets"][sk] = kept
            removed_att = False
            att_owner = getattr(self, "_socket_owners", {}).get((oid, sk), "")
            if rm_att and att_owner == req_bid and len(kept) == 0:
                del obj["sockets"][sk]
                getattr(self, "_socket_owners", {}).pop((oid, sk), None)
                removed_att = True
            return _wrap_json({
                "ok": True,
                "removed": removed,
                "remainingOwnedNodes": 0,
                "preservedOtherChildren": len(kept),
                "removedAttachment": removed_att,
                "hostPreserved": True,
                "targetObjectId": raw_ref,
                "socketName": sk,
                "vfxId": vid,
                "bindingId": req_bid,
            })

        # 4. Attach VFX (build_attach_vfx_luau: enforces no implicit replace & shared socket offset protection)
        if "local mounted = {}" in code:
            m_layers = re.search(r"local layers = HttpService:JSONDecode\((\"(?:[^\"\\]|\\.)*\")\)", code)
            layers = json.loads(json.loads(m_layers.group(1))) if m_layers else []
            raw_ref = self._extract_lua_var(code, r'local _reqTargetRef = tostring\(("(?:[^"\\]|\\.)*")')
            sk = self._extract_lua_var(code, r'att\.Name = ("(?:[^"\\]|\\.)*")')
            vid = self._extract_lua_var(code, r'GameCraftVfxId", ("(?:[^"\\]|\\.)*")')
            req_bid = self._extract_lua_var(code, r'local reqBindingId = ("(?:[^"\\]|\\.)*")')
            allow_replace = "local allowReplace = true" in code
            allow_offset_update = "local allowOffsetUpdate = true" in code
            has_explicit_offset = "local explicitOffset = Vector3.new(" in code
            oid, obj, err = self._resolve_target(raw_ref)
            if not obj:
                return _wrap_json({"ok": False, "error": err})
            if obj["locked"]:
                return _wrap_json({"ok": False, "error": "locked"})
            if not hasattr(self, "_socket_owners"):
                self._socket_owners: dict[tuple[str, str], str] = {}
            socket_existed = sk in obj["sockets"]
            if socket_existed and has_explicit_offset and not allow_offset_update:
                return _wrap_json({
                    "ok": False,
                    "error": "shared_socket_offset_protected",
                    "targetObjectId": raw_ref,
                    "socketName": sk,
                })
            children = obj["sockets"].setdefault(sk, [])
            if not socket_existed and req_bid:
                self._socket_owners[(oid, sk)] = req_bid
            existing_same = [c for c in children if c["vfxId"] == vid]
            if existing_same and not allow_replace:
                return _wrap_json({
                    "ok": False,
                    "error": "vfx_already_mounted",
                    "targetObjectId": raw_ref,
                    "socketName": sk,
                    "vfxId": vid,
                    "existingCount": len(existing_same),
                    "socketExisted": socket_existed,
                })
            if allow_replace:
                children[:] = [c for c in children if c["vfxId"] != vid]
            mounted = []
            for ly in layers:
                if ly.get("enabled", True) is False:
                    continue
                lt = str(ly.get("type") or "particle")
                pr = ly.get("params") or {}
                cls_name = "PointLight" if lt == "light" else ("Trail" if lt == "trail" else "ParticleEmitter")
                node = {
                    "vfxId": vid,
                    "bindingId": req_bid,
                    "layerId": str(ly.get("layerId") or ""),
                    "name": str(ly.get("name") or ly.get("layerId") or "layer"),
                    "type": lt,
                    "className": cls_name,
                    "enabled": True,
                    "triggerCount": 0,
                    "childCount": 0,
                }
                rec = {
                    "layerId": node["layerId"],
                    "name": node["name"],
                    "type": lt,
                    "className": cls_name,
                    "enabled": True,
                    "socketName": sk,
                    "socketPath": f"{obj['path']}.{obj['partName']}.{sk}",
                    "bindingId": req_bid,
                    "childCount": 0,
                }
                if cls_name == "ParticleEmitter":
                    def _num_scalar(v: Any, d: float) -> float:
                        if isinstance(v, (list, tuple)) and v:
                            return float(v[-1])
                        if isinstance(v, dict):
                            return float(v.get("max", v.get("min", d)))
                        return float(v) if v is not None else d

                    def _num_first(v: Any, d: float) -> float:
                        if isinstance(v, (list, tuple)) and v:
                            return float(v[0])
                        if isinstance(v, dict):
                            return float(v.get("min", v.get("max", d)))
                        return float(v) if v is not None else d

                    rec["rate"] = node["rate"] = _num_scalar(pr.get("rate"), 10.0)
                    rec["speed"] = node["speed"] = _num_scalar(pr.get("speed"), 1.0)
                    rec["lifetime"] = node["lifetime"] = _num_scalar(pr.get("lifetime"), 1.0)
                    rec["size"] = node["size"] = _num_first(pr.get("size"), 0.3)
                    rec["opacity"] = _num_scalar(pr.get("opacity"), 1.0)
                    if pr.get("color"):
                        rec["color"] = node["color"] = str(pr["color"]).lower()
                elif cls_name == "PointLight":
                    rec["brightness"] = node["brightness"] = float(pr.get("brightness", pr.get("intensity", 2)))
                    rec["range"] = node["range"] = float(pr.get("range", 14))
                    if pr.get("color"):
                        rec["color"] = node["color"] = str(pr["color"]).lower()
                children.append(node)
                mounted.append(rec)
            if self.corrupt_next_attach_readback:
                self.corrupt_next_attach_readback = False
                if mounted:
                    mounted[0]["rate"] = 999.0
            return _wrap_json({
                "ok": True,
                "targetObjectId": raw_ref,
                "socketName": sk,
                "socketPath": f"{obj['path']}.{obj['partName']}.{sk}",
                "parentPartName": obj["partName"],
                "socketWorldPos": [0.0, 2.0, 0.0],
                "socketLocalPos": [0.0, 1.0, 0.0],
                "socketExisted": socket_existed,
                "lightCount": 1,
                "vfxId": vid,
                "bindingId": req_bid,
                "mountedLayers": mounted,
                "previewFidelity": "live_engine_verified",
            })

        return _wrap_json({"ok": False, "error": "unsupported_luau"})


class _MockEntityBridge:
    """In-memory Studio double supporting duplicate-name characters & per-field locks."""

    def __init__(self) -> None:
        self.entities: dict[tuple[str, str], dict[str, Any]] = {
            ("Workspace.Guard", "id_a"): {
                "path": "Workspace.Guard",
                "name": "Guard",
                "className": "Model",
                "id": "id_a",
                "handle": "debug:id_a",
                "objectId": "obj_a",
                "component": "hum_a",
                "locked": False,
                "character": True,
                "fields": {
                    "WalkSpeed": {"label": "移动速度", "value": 16.0, "min": 0, "max": 500, "locked": False},
                    "AutoRotate": {"label": "自动朝向", "value": True, "locked": True},
                },
            },
            ("Workspace.Guard", "id_b"): {
                "path": "Workspace.Guard",
                "name": "Guard",
                "className": "Model",
                "id": "id_b",
                "handle": "debug:id_b",
                "objectId": "obj_b",
                "component": "hum_b",
                "locked": False,
                "character": True,
                "fields": {
                    "WalkSpeed": {"label": "移动速度", "value": 16.0, "min": 0, "max": 500, "locked": False},
                    "AutoRotate": {"label": "自动朝向", "value": True, "locked": False},
                },
            },
        }
        self.write_calls = 0

    @staticmethod
    def _decode_request(script: str) -> dict[str, Any]:
        m = re.search(r"JSONDecode\(\[=*\[(.*?)\]=*\]\)", script, flags=re.S)
        return json.loads(m.group(1)) if m else {}

    async def execute_luau(self, script: str, studio_id: str | None = None, timeout: float = 10.0) -> dict[str, Any]:
        req = self._decode_request(script)
        op = req.get("op")
        if op == "list":
            q = str(req.get("query") or "").lower()
            items = [
                {k: e[k] for k in ("path", "name", "className", "objectId", "id", "handle", "locked", "character")}
                for e in self.entities.values()
                if q in e["path"].lower()
            ]
            return {"ok": True, "items": items}
        if op == "inspect":
            key = (req.get("path"), req.get("id"))
            ent = self.entities.get(key)
            if not ent:
                return {"ok": False, "error": "指定句柄的对象已变化或不存在"}
            return {"ok": True, "entity": json.loads(json.dumps(ent))}
        if op == "write":
            self.write_calls += 1
            key = (req.get("path"), req.get("id"))
            ent = self.entities.get(key)
            if not ent:
                return {"ok": False, "error": "实体已更换"}
            for k, old in (req.get("before") or {}).items():
                if ent["fields"][k]["value"] != old:
                    return {"ok": False, "error": "数值已变化"}
            for k, val in (req.get("changes") or {}).items():
                if ent["fields"][k].get("locked"):
                    return {"ok": False, "error": f"字段 {k} 已锁定"}
                ent["fields"][k]["value"] = val
            return {"ok": True, "written": True}
        return {"ok": False, "error": "unknown_op"}


class TestBatch31VfxEntitiesW01W06(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _ctx(self, **overrides: Any) -> dict[str, Any]:
        base: dict[str, Any] = {
            "projectId": "proj_qa",
            "sessionId": "sess_qa",
            "studioId": "studio-1",
            "studioMode": "Edit",
            "studioEditBound": True,
            "allowStudio": True,
            "mode": "agent",
            "previewOnly": False,
            "dataDir": self.data_dir,
        }
        base.update(overrides)
        return base

    def test_specs_and_permission_classification(self) -> None:
        items = {s["name"]: s for s in vfx_entities.specs()}
        self.assertEqual(set(items.keys()), set(vfx_entities.SCHEMAS.keys()))
        self.assertEqual(vfx_entities.READS, frozenset({"entity.inspect"}))
        self.assertEqual(vfx_entities.WRITES, frozenset({"vfx.attach", "vfx.trigger", "vfx.remove", "entity.apply"}))
        self.assertEqual(vfx_entities.UNDOS, frozenset({"vfx.undo", "entity.undo"}))
        self.assertTrue(items["entity.inspect"]["readOnly"])
        for w in vfx_entities.WRITES | vfx_entities.UNDOS:
            self.assertFalse(items[w]["readOnly"])

    async def test_vfx_attach_trigger_twice_remove_and_shared_preservation(self) -> None:
        bridge = _MockVfxStudioBridge()
        agent = _FakeAgent(bridge)
        ctx = self._ctx()

        # Attach new socket + 2 layers
        res = await vfx_entities.invoke(agent, "vfx.attach", {
            "targetObjectId": "prop_lamp",
            "socketName": "Socket_Flame",
            "vfxId": "vfx_flame_1",
            "name": "Camp Flame",
            "layers": [
                {"layerId": "core", "name": "Core", "type": "particle", "enabled": True, "params": {"rate": 24, "opacity": 0.9, "color": "#ff8833"}},
                {"layerId": "glow", "name": "Glow", "type": "light", "enabled": True, "params": {"brightness": 3.0, "range": 16.0, "color": "#ffaa44"}},
            ],
        }, ctx)
        self.assertTrue(res["ok"] and res["verified"] and res["mutated"])
        self.assertTrue(res["studioApplied"])
        self.assertFalse(res["preview"])
        self.assertTrue(res["liveVerified"])
        self.assertTrue(res["data"]["createdAttachment"])
        self.assertTrue(res["data"]["sharedAssetPreserved"])
        token = res["undoToken"]

        # Trigger twice with real count readback
        trig = await vfx_entities.invoke(agent, "vfx.trigger", {
            "targetObjectId": "prop_lamp",
            "socketName": "Socket_Flame",
            "vfxId": "vfx_flame_1",
            "count": 2,
            "emitCount": 10,
        }, ctx)
        self.assertTrue(trig["ok"] and trig["verified"])
        self.assertEqual(trig["effect"], "run")
        self.assertEqual(trig["data"]["triggerTimes"], 2)
        self.assertEqual(trig["data"]["triggeredCount"], 2)
        for node in trig["data"]["triggeredNodes"]:
            self.assertEqual(node["beforeCount"], 0)
            self.assertEqual(node["afterCount"], 2)

        # Add an unrelated shared child to same Attachment -> undo MUST preserve Attachment & shared child!
        bridge.objects["prop_lamp"]["sockets"]["Socket_Flame"].append({
            "vfxId": "shared_other",
            "layerId": "other",
            "name": "SharedSpark",
            "type": "particle",
            "className": "ParticleEmitter",
            "enabled": True,
            "triggerCount": 0,
        })
        # Cross-project undo rejected
        bad_ctx = self._ctx(projectId="other_proj")
        denied = await vfx_entities.invoke(agent, "vfx.undo", {"undoToken": token}, bad_ctx)
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["code"], "undo_scope_mismatch")

        # Valid undo removes ONLY vfx_flame_1, keeps shared_other and Attachment and host
        und = await vfx_entities.invoke(agent, "vfx.undo", {"undoToken": token}, ctx)
        self.assertTrue(und["ok"] and und["verified"])
        self.assertEqual(und["data"]["removed"], 2)
        self.assertFalse(und["data"]["removedAttachment"])
        self.assertEqual(und["data"]["preservedOtherChildren"], 1)
        self.assertTrue(und["data"]["hostPreserved"])
        self.assertIn("prop_lamp", bridge.objects)
        self.assertIn("Socket_Flame", bridge.objects["prop_lamp"]["sockets"])

        # Replay of already-undone token rejected
        replay = await vfx_entities.invoke(agent, "vfx.undo", {"undoToken": token}, ctx)
        self.assertFalse(replay["ok"])
        self.assertEqual(replay["code"], "already_undone")

    async def test_vfx_attach_removes_empty_created_attachment_and_rolls_back_mismatch(self) -> None:
        bridge = _MockVfxStudioBridge()
        agent = _FakeAgent(bridge)
        ctx = self._ctx()

        # Mismatch triggers automatic rollback
        bridge.corrupt_next_attach_readback = True
        bad = await vfx_entities.invoke(agent, "vfx.attach", {
            "targetObjectId": "prop_lamp",
            "socketName": "Socket_Temp",
            "vfxId": "vfx_bad",
            "layers": [{"layerId": "core", "type": "particle", "enabled": True, "params": {"rate": 10}}],
        }, ctx)
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["code"], "mount_readback_mismatch")
        self.assertTrue(bad["data"]["rolledBack"])
        self.assertNotIn("Socket_Temp", bridge.objects["prop_lamp"]["sockets"])

        # Normal attach + undo removes empty Attachment we created
        ok_res = await vfx_entities.invoke(agent, "vfx.attach", {
            "targetObjectId": "prop_lamp",
            "socketName": "Socket_New",
            "vfxId": "vfx_new",
            "layers": [{"layerId": "core", "type": "particle", "enabled": True, "params": {"rate": 12}}],
        }, ctx)
        self.assertTrue(ok_res["ok"])
        und = await vfx_entities.invoke(agent, "vfx.undo", {"undoToken": ok_res["undoToken"]}, ctx)
        self.assertTrue(und["ok"])
        self.assertTrue(und["data"]["removedAttachment"])
        self.assertNotIn("Socket_New", bridge.objects["prop_lamp"]["sockets"])

    async def test_entity_duplicate_names_locks_scope_boundary_and_undo(self) -> None:
        bridge = _MockEntityBridge()
        agent = _FakeAgent(bridge)
        ctx = self._ctx()

        # List disambiguates same-name characters by id/handle
        listing = await vfx_entities.invoke(agent, "entity.inspect", {"query": "Guard"}, ctx)
        self.assertTrue(listing["ok"])
        self.assertEqual(listing["data"]["count"], 2)
        self.assertEqual(listing["data"]["scopeBoundary"], "property_only")
        self.assertFalse(listing["data"]["behaviorVerified"])

        # Ambiguous edit without id/handle rejected with 0 writes
        amb = await vfx_entities.invoke(agent, "entity.apply", {
            "path": "Workspace.Guard",
            "changes": {"WalkSpeed": 24.0},
        }, ctx)
        self.assertFalse(amb["ok"])
        self.assertEqual(amb["code"], "ambiguous_target")
        self.assertEqual(bridge.write_calls, 0)

        # Locked field rejected with 0 writes
        locked = await vfx_entities.invoke(agent, "entity.apply", {
            "path": "Workspace.Guard",
            "handle": "debug:id_a",
            "changes": {"AutoRotate": False},
        }, ctx)
        self.assertFalse(locked["ok"])
        self.assertEqual(locked["code"], "field_validation_or_locked")
        self.assertEqual(bridge.write_calls, 0)

        # Edit WalkSpeed on Guard id_a -> id_b untouched, behaviorVerified stays False
        applied = await vfx_entities.invoke(agent, "entity.apply", {
            "path": "Workspace.Guard",
            "handle": "debug:id_a",
            "changes": {"WalkSpeed": 26.0},
        }, ctx)
        self.assertTrue(applied["ok"] and applied["verified"] and applied["mutated"])
        self.assertTrue(applied["studioApplied"])
        self.assertEqual(applied["data"]["scopeBoundary"], "property_only")
        self.assertFalse(applied["data"]["behaviorVerified"])
        self.assertEqual(bridge.entities[("Workspace.Guard", "id_a")]["fields"]["WalkSpeed"]["value"], 26.0)
        self.assertEqual(bridge.entities[("Workspace.Guard", "id_b")]["fields"]["WalkSpeed"]["value"], 16.0)

        # Undo restores id_a WalkSpeed back to 16.0; replay rejected
        token = applied["undoToken"]
        und = await vfx_entities.invoke(agent, "entity.undo", {"undoToken": token}, ctx)
        self.assertTrue(und["ok"] and und["verified"])
        self.assertEqual(bridge.entities[("Workspace.Guard", "id_a")]["fields"]["WalkSpeed"]["value"], 16.0)
        replay = await vfx_entities.invoke(agent, "entity.undo", {"undoToken": token}, ctx)
        self.assertFalse(replay["ok"])
        self.assertEqual(replay["code"], "already_undone")

    async def test_ask_and_preview_only_block_all_writes(self) -> None:
        bridge = _MockVfxStudioBridge()
        agent = _FakeAgent(bridge)
        for overrides in ({"mode": "ask"}, {"previewOnly": True}):
            ctx = self._ctx(**overrides)
            for tool, args in (
                ("vfx.attach", {"targetObjectId": "prop_lamp", "layers": [{"layerId": "c", "type": "particle", "params": {"rate": 10}}]}),
                ("vfx.trigger", {"targetObjectId": "prop_lamp", "vfxId": "v1"}),
                ("vfx.remove", {"targetObjectId": "prop_lamp", "vfxId": "v1"}),
                ("entity.apply", {"path": "Workspace.Guard", "id": "id_a", "changes": {"WalkSpeed": 20.0}}),
                ("vfx.undo", {"undoToken": "vfx_fake"}),
                ("entity.undo", {"undoToken": "ent_fake"}),
            ):
                res = await vfx_entities.invoke(agent, tool, args, ctx)
                self.assertFalse(res["ok"])
                self.assertEqual(res["code"], "read_only_mode")
        self.assertEqual(len(bridge.calls), 0)

    async def test_entity_inspector_enforces_locks(self) -> None:
        bridge = Mock()
        bridge.list_studios = AsyncMock(return_value=[{"id": "studio", "placeId": 123, "mode": "Edit"}])
        ent = {
            "ok": True,
            "entity": {
                "path": "Workspace.Hero",
                "className": "Model",
                "id": "hero_1",
                "name": "Hero",
                "objectId": "obj_1",
                "component": "hum_1",
                "locked": False,
                "fields": {
                    "WalkSpeed": {"label": "移动速度", "value": 16.0, "min": 0, "max": 500, "locked": True},
                    "AutoRotate": {"label": "自动朝向", "value": True, "locked": False},
                },
            },
        }
        bridge.execute_luau = AsyncMock(return_value=ent)
        inspector = EntityInspector(bridge, lambda: ("proj", "sess"), Mock())
        insp = await inspector.handle({"op": "inspect"})
        self.assertTrue(insp["ok"])
        self.assertEqual(insp["scopeBoundary"], "property_only")
        self.assertFalse(insp["behaviorVerified"])
        blocked = await inspector.handle({"op": "apply", "token": insp["token"], "changes": {"WalkSpeed": 30.0}})
        self.assertFalse(blocked["ok"])
        self.assertIn("锁定", blocked["error"])
        self.assertEqual(bridge.execute_luau.await_count, 1)

    async def test_w04_playable_isolated_copy_and_disconnect_draft_preservation(self) -> None:
        mgr = PlaytestTuningManager(self.data_dir)
        orig = mgr.create_session(project_id="proj_orig", choices={"movementFeel": "grounded"})["session"]
        copy_res = mgr.create_isolated_copy(orig["sessionId"], project_id="proj_copy", choices={"walkSpeed": 22.0})
        self.assertTrue(copy_res["ok"])
        cp = copy_res["session"]
        self.assertTrue(cp["isIsolatedCopy"])
        self.assertFalse(cp["overwritesOriginal"])
        self.assertEqual(cp["sourceSessionId"], orig["sessionId"])
        self.assertEqual(cp["draftParams"]["walkSpeed"], 22.0)
        # Source session untouched
        self.assertEqual(mgr.get_session(orig["sessionId"])["draftParams"]["walkSpeed"], 14.0)

        # Disconnect with bridge=None preserves draft safely across reload
        res_none = await mgr.tune_live_feel(None, cp["sessionId"], {"walkSpeed": 25.0, "guidanceStyle": "lantern_trail"})
        self.assertFalse(res_none["ok"])
        self.assertFalse(res_none["studioApplied"])
        self.assertTrue(res_none["draftPreserved"])
        self.assertEqual(res_none["syncStatus"], "draft_preserved_disconnected")

        reloaded = PlaytestTuningManager(self.data_dir)
        r_sess = reloaded.get_session(cp["sessionId"])
        self.assertEqual(r_sess["draftParams"]["walkSpeed"], 25.0)
        self.assertEqual(r_sess["pendingLiveSync"]["walkSpeed"], 25.0)
        self.assertEqual(r_sess["pendingNextRound"]["guidanceStyle"], "lantern_trail")

        # Empty studios list also preserves draft without clobbering
        empty_bridge = Mock()
        empty_bridge.list_studios = AsyncMock(return_value=[])
        res_empty = await reloaded.tune_live_feel(empty_bridge, cp["sessionId"], {"cameraFov": 75.0})
        self.assertFalse(res_empty["ok"])
        self.assertTrue(res_empty["draftPreserved"])
        self.assertEqual(reloaded.get_session(cp["sessionId"])["draftParams"]["cameraFov"], 75.0)

    async def test_w05_multi_engine_probe_and_isolated_history(self) -> None:
        # 1. Disconnected (no Roblox bridge) + Godot local file only
        router_off = MultiEngineCommandRouter(self.data_dir)
        router_off.godot.reset_fixture()
        caps = router_off.capabilities()
        self.assertFalse(caps["parityClaim"])
        self.assertEqual(caps["adapters"]["roblox"]["status"], "unavailable")
        self.assertFalse(caps["adapters"]["godot"]["liveEngineVerified"])

        probe_off = await router_off.probe_adapters()
        self.assertFalse(probe_off["adapters"]["roblox"]["connected"])
        self.assertFalse(probe_off["adapters"]["roblox"]["liveEngineVerified"])
        self.assertEqual(probe_off["adapters"]["godot"]["adapterKind"], "local_tscn_file")
        self.assertFalse(probe_off["adapters"]["godot"]["liveEngineVerified"])

        # 2. Roblox bridge with one Unavailable + one Edit studio selects the real Edit studio
        fake_bridge = Mock()
        fake_bridge.list_studios = AsyncMock(return_value=[
            {"id": "idle", "mode": "Unavailable"},
            {"id": "live_1", "mode": "Edit"},
        ])
        objs = [{"objectId": "lamp_mid", "name": "Lamp_Mid", "role": "middle", "pos": [0.0, 0.0, 0.0]}]

        async def exec_luau(code: str, studio_id: str | None = None):
            if "local out={}" in code:
                return {"ok": True, "objects": list(objs)}
            m_cf = re.search(r"CFrame\.new\(([\d.-]+),([\d.-]+),([\d.-]+)\)", code)
            if m_cf:
                objs[0]["pos"] = [float(m_cf.group(1)), float(m_cf.group(2)), float(m_cf.group(3))]
                return {"ok": True, "verified": True, "object": dict(objs[0])}
            return {"ok": False, "error": "bad_luau"}

        fake_bridge.execute_luau = AsyncMock(side_effect=exec_luau)
        router_on = MultiEngineCommandRouter(self.data_dir / "eng", roblox_bridge=fake_bridge)
        router_on.godot.reset_fixture()

        probe_on = await router_on.probe_adapters()
        self.assertTrue(probe_on["adapters"]["roblox"]["connected"])
        self.assertEqual(probe_on["adapters"]["roblox"]["studioId"], "live_1")
        self.assertTrue(probe_on["adapters"]["roblox"]["liveEngineVerified"])
        self.assertFalse(probe_on["adapters"]["godot"]["liveEngineVerified"])

        mv = await router_on.execute_spoken_command(engine_id="godot", utterance="把中间那盏灯往右移2米", session_id="s1")
        self.assertTrue(mv["ok"])
        self.assertEqual(mv["adapterKind"], "local_tscn_file")
        self.assertFalse(mv["liveEngineVerified"])
        self.assertEqual(len(router_on.get_history("godot", "s1")), 1)
        self.assertEqual(len(router_on.get_history("godot", "s2")), 0)
        self.assertEqual(len(router_on.get_history("roblox", "s1", target_id="live_1")), 0)

        # Undo in another session/engine must fail cleanly
        self.assertFalse((await router_on.execute_spoken_command(engine_id="godot", utterance="撤销刚才的移动", session_id="s2"))["ok"])
        self.assertFalse((await router_on.execute_spoken_command(engine_id="roblox", utterance="撤销刚才的移动", session_id="s1"))["ok"])

    async def test_p0_01_vfx_ownership_no_implicit_replace_and_user_socket_protection(self) -> None:
        bridge = _MockVfxStudioBridge()
        agent = _FakeAgent(bridge)
        ctx = self._ctx()

        # 1. Pre-existing empty user socket with no host binding record is rejected (0 writes) and NEVER deleted
        bridge.objects["prop_lamp"]["sockets"]["Socket_User"] = []
        rm_user = await vfx_entities.invoke(agent, "vfx.remove", {
            "targetObjectId": "prop_lamp",
            "socketName": "Socket_User",
            "vfxId": "vfx_flame_1",
            "removeEmptyCreatedAttachment": True,
        }, ctx)
        self.assertFalse(rm_user["ok"])
        self.assertEqual(rm_user["code"], "vfx_binding_record_not_found")
        self.assertIn("Socket_User", bridge.objects["prop_lamp"]["sockets"])

        # 2. First attach succeeds with unique bindingId; second same-vfxId attach is REJECTED (no implicit overwrite)
        old = await vfx_entities.invoke(agent, "vfx.attach", {
            "targetObjectId": "prop_lamp",
            "socketName": "Socket_Flame",
            "vfxId": "vfx_flame_1",
            "layers": [{"layerId": "old", "type": "particle", "enabled": True, "params": {"rate": 12}}],
        }, ctx)
        self.assertTrue(old["ok"])
        self.assertTrue(old["data"]["bindingId"])
        dup = await vfx_entities.invoke(agent, "vfx.attach", {
            "targetObjectId": "prop_lamp",
            "socketName": "Socket_Flame",
            "vfxId": "vfx_flame_1",
            "layers": [{"layerId": "new", "type": "particle", "enabled": True, "params": {"rate": 18}}],
        }, ctx)
        self.assertFalse(dup["ok"])
        self.assertEqual(dup["code"], "vfx_already_mounted")
        self.assertEqual(
            [n["layerId"] for n in bridge.objects["prop_lamp"]["sockets"]["Socket_Flame"]],
            ["old"],
        )

        # 3. Simulate external replacement with a different bindingId: older undo MUST fail and preserve new
        bridge.objects["prop_lamp"]["sockets"]["Socket_Flame"] = [{
            "vfxId": "vfx_flame_1",
            "bindingId": "vbind_newer",
            "layerId": "new",
            "name": "new",
            "type": "particle",
            "className": "ParticleEmitter",
            "enabled": True,
            "triggerCount": 0,
        }]
        stale_undo = await vfx_entities.invoke(agent, "vfx.undo", {"undoToken": old["undoToken"]}, ctx)
        self.assertFalse(stale_undo["ok"])
        self.assertEqual(stale_undo["code"], "binding_conflict_replaced")
        self.assertEqual(
            [n["layerId"] for n in bridge.objects["prop_lamp"]["sockets"]["Socket_Flame"]],
            ["new"],
        )

    async def test_p0_01_shared_socket_offset_protected_in_luau_and_handler(self) -> None:
        bridge = _MockVfxStudioBridge()
        agent = _FakeAgent(bridge)
        ctx = self._ctx()
        bridge.objects["prop_lamp"]["sockets"]["Socket_Shared"] = []
        blocked = await vfx_entities.invoke(agent, "vfx.attach", {
            "targetObjectId": "prop_lamp",
            "socketName": "Socket_Shared",
            "vfxId": "vfx_shared_1",
            "localOffset": [1.0, 2.0, 3.0],
            "layers": [{"layerId": "c1", "type": "particle", "enabled": True, "params": {"rate": 10}}],
        }, ctx)
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["code"], "shared_socket_offset_protected")

    async def test_p0_02_commit_boundary_blocks_all_writes_after_async_preflight(self) -> None:
        # entity.apply via context_ok
        ent_bridge = _MockEntityBridge()
        ent_agent = _FakeAgent(ent_bridge)
        valid = True
        orig_exec = ent_bridge.execute_luau

        async def flip_invalid(*args: Any, **kwargs: Any) -> dict[str, Any]:
            nonlocal valid
            ret = await orig_exec(*args, **kwargs)
            valid = False
            return ret

        ent_bridge.execute_luau = flip_invalid
        ctx = self._ctx(context_ok=lambda: valid)
        res = await vfx_entities.invoke(ent_agent, "entity.apply", {
            "path": "Workspace.Guard",
            "handle": "debug:id_a",
            "changes": {"WalkSpeed": 26.0},
        }, ctx)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "CONTEXT_CHANGED")
        self.assertEqual(ent_bridge.write_calls, 0)

        # vfx.attach via _checkCommitBoundary callback
        vfx_bridge = _MockVfxStudioBridge()
        vfx_agent = _FakeAgent(vfx_bridge)
        vfx_ctx = self._ctx(
            _checkCommitBoundary=lambda: {
                "ok": False, "code": "USER_STEER_PENDING", "summary": "收到用户追加指令",
            }
        )
        v_res = await vfx_entities.invoke(vfx_agent, "vfx.attach", {
            "targetObjectId": "prop_lamp",
            "socketName": "Socket_B",
            "vfxId": "vfx_b",
            "layers": [{"layerId": "c1", "type": "particle", "enabled": True, "params": {"rate": 10}}],
        }, vfx_ctx)
        self.assertFalse(v_res["ok"])
        self.assertEqual(v_res["code"], "USER_STEER_PENDING")
        self.assertNotIn("Socket_B", vfx_bridge.objects["prop_lamp"]["sockets"])

        # vfx.trigger & vfx.remove also blocked before write
        trig_res = await vfx_entities.invoke(vfx_agent, "vfx.trigger", {
            "targetObjectId": "prop_lamp",
            "socketName": "Socket_B",
            "vfxId": "vfx_b",
        }, vfx_ctx)
        self.assertFalse(trig_res["ok"])
        self.assertEqual(trig_res["code"], "USER_STEER_PENDING")

        rm_res = await vfx_entities.invoke(vfx_agent, "vfx.remove", {
            "targetObjectId": "prop_lamp",
            "socketName": "Socket_B",
            "vfxId": "vfx_b",
        }, vfx_ctx)
        self.assertFalse(rm_res["ok"])
        self.assertEqual(rm_res["code"], "USER_STEER_PENDING")

        # Generated Luau contains hard ownership & anti-replace guards
        from gas.engines.asset_vfx_workbench import build_attach_vfx_luau
        attach_luau = build_attach_vfx_luau(
            target_object_id="prop_lamp",
            socket_name="Socket_Flame",
            vfx_id="vfx_flame_1",
            vfx_name="Flame",
            layers=[{"layerId": "old", "type": "particle", "enabled": True, "params": {"rate": 12}}],
            binding_id="vbind_123",
        )
        self.assertIn("vfx_already_mounted", attach_luau)
        self.assertIn("shared_socket_offset_protected", attach_luau)
        self.assertIn("GameCraftVfxCreatedByBindingId", attach_luau)
        self.assertIn("GameCraftVfxBindingId", attach_luau)
        rm_luau = vfx_entities.build_safe_remove_vfx_luau(
            target_object_id="prop_lamp",
            socket_name="Socket_Flame",
            vfx_id="vfx_flame_1",
            binding_id="vbind_123",
            expected_layer_ids=["old"],
            remove_empty_attachment=True,
        )
        self.assertIn("binding_conflict_replaced", rm_luau)
        self.assertIn("binding_fingerprint_mismatch", rm_luau)
        self.assertIn("attOwner == reqBindingId", rm_luau)

    async def test_p0_03_vfx_undo_protects_manual_rename_param_and_child_edits(self) -> None:
        bridge = _MockVfxStudioBridge()
        agent = _FakeAgent(bridge)
        ctx = self._ctx()
        args = dict(targetObjectId="prop_lamp", socketName="Socket_Flame", vfxId="vfx_flame_1")
        r = await vfx_entities.invoke(
            agent,
            "vfx.attach",
            dict(args, layers=[{"layerId": "original", "type": "particle", "enabled": True, "params": {"rate": 12}}]),
            ctx,
        )
        self.assertTrue(r["ok"])
        sockets = bridge.objects["prop_lamp"]["sockets"]
        # 1. Manual rename blocks undo
        sockets["Socket_Flame"][0]["name"] = "ManualEdited"
        u1 = await vfx_entities.invoke(agent, "vfx.undo", {"undoToken": r["undoToken"]}, ctx)
        self.assertFalse(u1["ok"])
        self.assertEqual(u1["status"], "manual_edit_conflict")
        self.assertEqual(len(sockets["Socket_Flame"]), 1)
        # Restore name, then trigger twice (legitimate GameCraftTriggerCount change) -> undo MUST still succeed!
        sockets["Socket_Flame"][0]["name"] = "original"
        t = await vfx_entities.invoke(agent, "vfx.trigger", dict(args, count=2), ctx)
        self.assertTrue(t["ok"])
        # 2. Manual rate change blocks undo
        sockets["Socket_Flame"][0]["rate"] = 55.0
        u2 = await vfx_entities.invoke(agent, "vfx.undo", {"undoToken": r["undoToken"]}, ctx)
        self.assertFalse(u2["ok"])
        self.assertEqual(u2["status"], "manual_edit_conflict")
        sockets["Socket_Flame"][0]["rate"] = 12.0
        # 3. Manual added child blocks undo
        sockets["Socket_Flame"][0]["childCount"] = 1
        u3 = await vfx_entities.invoke(agent, "vfx.undo", {"undoToken": r["undoToken"]}, ctx)
        self.assertFalse(u3["ok"])
        self.assertEqual(u3["status"], "manual_edit_conflict")
        sockets["Socket_Flame"][0]["childCount"] = 0
        # 4. Unmodified (even after triggers) succeeds
        u4 = await vfx_entities.invoke(agent, "vfx.undo", {"undoToken": r["undoToken"]}, ctx)
        self.assertTrue(u4["ok"])
        self.assertNotIn("Socket_Flame", sockets)

    async def test_p1_05_vfx_native_debug_and_full_path_target_resolution(self) -> None:
        bridge = _MockVfxStudioBridge()
        bridge.objects["native_1"] = {
            "path": "Workspace.R31_VfxPedestal",
            "partName": "PedestalTop",
            "debugId": "dbg_pedestal_1",
            "locked": False,
            "sockets": {"UserPreexistingSocket": []},
        }
        bridge.objects["dup_a"] = {"path": "Workspace.SameName", "partName": "P", "debugId": "dbg_a", "locked": False, "sockets": {}}
        bridge.objects["dup_b"] = {"path": "Workspace.SameName", "partName": "P", "debugId": "dbg_b", "locked": False, "sockets": {}}
        agent = _FakeAgent(bridge)
        ctx = self._ctx()

        # Ambiguous full path rejected
        amb = await vfx_entities.invoke(agent, "vfx.attach", {
            "targetObjectId": "Workspace.SameName",
            "socketName": "Socket_A",
            "vfxId": "vfx_amb",
            "layers": [{"layerId": "l1", "type": "particle", "enabled": True, "params": {"rate": 10}}],
        }, ctx)
        self.assertFalse(amb["ok"])
        self.assertEqual(amb["code"], "AMBIGUOUS_TARGET")

        # Attach via debug: handle, trigger via full path, undo preserves UserPreexistingSocket
        att = await vfx_entities.invoke(agent, "vfx.attach", {
            "targetObjectId": "debug:dbg_pedestal_1",
            "socketName": "UserPreexistingSocket",
            "vfxId": "vfx_ped",
            "layers": [{"layerId": "flame", "type": "particle", "enabled": True, "params": {"rate": 15}}],
        }, ctx)
        self.assertTrue(att["ok"], att)
        trig = await vfx_entities.invoke(agent, "vfx.trigger", {
            "targetObjectId": "Workspace.R31_VfxPedestal",
            "socketName": "UserPreexistingSocket",
            "vfxId": "vfx_ped",
            "count": 2,
        }, ctx)
        self.assertTrue(trig["ok"], trig)
        self.assertEqual(trig["data"]["triggeredNodes"][0]["afterCount"], 2)
        und = await vfx_entities.invoke(agent, "vfx.undo", {"undoToken": att["undoToken"]}, ctx)
        self.assertTrue(und["ok"], und)
        self.assertFalse(und["data"]["removedAttachment"])
        self.assertIn("UserPreexistingSocket", bridge.objects["native_1"]["sockets"])

    def test_p1_06_list_drafts_project_filter_and_shared_boundary(self) -> None:
        from gas.engines.asset_vfx_workbench import AssetWorkbenchManager
        aw = AssetWorkbenchManager(self.data_dir / "wb")
        base_part = [{"name": "base", "shape": "block", "pos": [0, 1, 0], "size": [1, 2, 1], "color": "#4488cc"}]
        d_a = aw.create_asset_draft(name="A", dimensions=[1, 2, 1], parts=base_part, project_id="proj_a")
        d_b = aw.create_asset_draft(name="B", dimensions=[1, 2, 1], parts=base_part, project_id="proj_b")
        only_a = aw.list_drafts(project_id="proj_a")
        self.assertEqual([d["draftId"] for d in only_a], [d_a["draftId"]])
        self.assertEqual(len(aw.list_drafts()), 2)
        self.assertNotEqual(d_a["draftId"], d_b["draftId"])

    async def test_w02_range_list_and_dict_vfx_params_attach_trigger_undo(self) -> None:
        from gas.engines.asset_vfx_workbench import _normalize_vfx_layers_input, build_attach_vfx_luau

        # 1. Stage-dict input with 2-element lists (exact live W02 failure shape) must NOT raise TypeError
        norm = _normalize_vfx_layers_input({
            "core": {
                "name": "Core",
                "enabled": True,
                "rate": 24,
                "size": [0.2, 0.5],
                "lifetime": [0.4, 0.8],
                "speed": [5, 10],
                "color": "#ff8822",
            },
            "sparks": {
                "name": "Sparks",
                "enabled": True,
                "rate": 16,
                "size": {"min": 0.1, "max": 0.3},
                "lifetime": {"min": 0.3, "max": 0.6},
                "speed": {"min": 4, "max": 9},
            },
        })
        self.assertEqual(norm[0]["params"]["size"], [0.2, 0.5])
        self.assertEqual(norm[0]["params"]["lifetime"], [0.4, 0.8])
        self.assertEqual(norm[0]["params"]["speed"], [5.0, 10.0])
        self.assertEqual(norm[1]["params"]["size"], [0.1, 0.3])

        luau = build_attach_vfx_luau(
            target_object_id="prop_lamp",
            socket_name="Socket_Range",
            vfx_id="vfx_range",
            vfx_name="Range VFX",
            layers=norm,
            binding_id="vbind_r",
        )
        self.assertIn("toNumberRange(pr.lifetime, 1)", luau)
        self.assertIn("toNumberRange(pr.speed, 1)", luau)
        self.assertIn("toNumberSequence(pr.size, 0.3)", luau)

        # 2. End-to-end attach -> trigger -> undo with 2-element list params
        bridge = _MockVfxStudioBridge()
        agent = _FakeAgent(bridge)
        ctx = self._ctx()
        att = await vfx_entities.invoke(agent, "vfx.attach", {
            "targetObjectId": "prop_lamp",
            "socketName": "Socket_Range",
            "vfxId": "vfx_range",
            "layers": {
                "core": {
                    "name": "Core",
                    "enabled": True,
                    "rate": 24,
                    "size": [0.2, 0.5],
                    "lifetime": [0.4, 0.8],
                    "speed": [5, 10],
                    "color": "#ff8822",
                },
            },
        }, ctx)
        self.assertTrue(att["ok"], att)
        trig = await vfx_entities.invoke(agent, "vfx.trigger", {
            "targetObjectId": "prop_lamp",
            "socketName": "Socket_Range",
            "vfxId": "vfx_range",
            "count": 2,
        }, ctx)
        self.assertTrue(trig["ok"], trig)
        und = await vfx_entities.invoke(agent, "vfx.undo", {"undoToken": att["undoToken"]}, ctx)
        self.assertTrue(und["ok"], und)
        self.assertNotIn("Socket_Range", bridge.objects["prop_lamp"]["sockets"])


if __name__ == "__main__":
    unittest.main()
