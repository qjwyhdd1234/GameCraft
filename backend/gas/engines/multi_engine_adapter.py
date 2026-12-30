"""Batch 5 (E · M3 扩展验证): Multi-Engine Adapter & Godot Minimal Vertical Slice."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


from ._io import atomic_write_json, atomic_write_text, file_lock
from ._luau import escape_luau_literal
from .adapters.scene_binding import bind_scene_path, load_scene_path
from .studio_bridge import decode_bridge_payload


ENGINE_CAPABILITIES: Dict[str, Dict[str, Dict[str, Any]]] = {
    "roblox": {
        "select_object": {"status": "supported", "note": "Live Studio DataModel selection via GameCraftObjectId."},
        "move_object": {"status": "supported", "note": "PivotTo / CFrame move with readback verification."},
        "verify_object": {"status": "supported", "note": "Reads live Transform & attributes back from Studio."},
        "undo_object": {"status": "supported", "note": "Conflict-aware rollback to pre-move baseline."},
        "light_tune": {"status": "supported", "note": "PointLight / SpotLight color, brightness, and range."},
        "vfx_socket_attach": {"status": "supported", "note": "Attachment socket mounting for ParticleEmitter/PointLight/Trail."},
        "open_cloud_upload": {"status": "supported", "note": "Roblox Open Cloud asset upload & dedup."},
        "playable_luau_deploy": {"status": "supported", "note": "Luau playable core-loop template deployment."},
        "place_asset": {"status": "supported", "note": "Live Studio asset placement via MapEditorManager / Roblox Studio bridge."},
    },
    "godot": {
        "select_object": {"status": "supported", "note": "Godot 4 Node3D lookup via metadata/GameCraftObjectId or name."},
        "move_object": {"status": "supported", "note": "Updates Node3D Transform3D origin in .tscn with atomic write."},
        "verify_object": {"status": "supported", "note": "Re-parses .tscn from disk to verify Transform3D."},
        "undo_object": {"status": "supported", "note": "Conflict-aware rollback protecting external manual edits."},
        "light_tune": {"status": "partial", "note": "Basic OmniLight3D energy/color only; no Roblox Atmosphere parity."},
        "vfx_socket_attach": {
            "status": "unsupported",
            "note": "Godot GPUParticles3D / Marker3D layered VFX mounting is not enabled in M3 validation.",
            "alternative": "Use Roblox Studio for layered VFX workbench, or attach GPUParticles3D in Godot manually.",
        },
        "open_cloud_upload": {
            "status": "unsupported",
            "note": "Open Cloud upload is specific to Roblox.",
            "alternative": "Keep assets as local .glb/.tscn files inside your Godot project directory.",
        },
        "playable_luau_deploy": {
            "status": "unsupported",
            "note": "Luau playable template cannot run in Godot (requires GDScript).",
            "alternative": "Use Roblox for Luau playable templates; GDScript templates are scheduled for M4.",
        },
        "place_asset": {
            "status": "partial",
            "note": "Local .tscn node instantiation supported via scene patch; no live editor viewport drag-drop.",
            "alternative": "Use Roblox Studio for live interactive placement, or apply .tscn patches in Godot.",
        },
    },
}


def check_engine_capability(engine_id: str, operation: str) -> Dict[str, Any]:
    eng = str(engine_id or "").strip().lower()
    if eng not in ENGINE_CAPABILITIES:
        return {
            "engine": eng, "operation": operation, "status": "unsupported", "supported": False,
            "explanation": f"Unknown engine '{eng}'. Supported: {', '.join(ENGINE_CAPABILITIES.keys())}.",
            "alternative": "Switch engine to 'roblox' or 'godot'.",
        }
    cap = ENGINE_CAPABILITIES[eng].get(operation)
    if not cap:
        return {
            "engine": eng, "operation": operation, "status": "unsupported", "supported": False,
            "explanation": f"Operation '{operation}' is not registered for engine '{eng}'.",
            "alternative": "Inspect GET /api/multi-engine/capabilities for supported operations.",
        }
    st = cap["status"]
    return {
        "engine": eng, "operation": operation, "status": st,
        "supported": st in ("supported", "partial"),
        "explanation": cap["note"], "alternative": cap.get("alternative", ""),
    }


def parse_spoken_command(utterance: str) -> Dict[str, Any]:
    text = str(utterance or "").strip()
    low = text.lower()
    if any(k in low for k in ("open cloud", "opencloud", "上传云端", "上传到 open")):
        return {"action": "unsupported_request", "capability": "open_cloud_upload", "raw": text}
    if any(k in low for k in ("粒子特效", "挂载特效", "vfx", "socket", "火光特效")):
        return {"action": "unsupported_request", "capability": "vfx_socket_attach", "raw": text}
    if any(k in low for k in ("luau", "雨夜找路模板", "部署可玩模板")):
        return {"action": "unsupported_request", "capability": "playable_luau_deploy", "raw": text}
    if any(k in low for k in ("撤销", "恢复", "回退", "undo", "revert", "rollback")):
        return {"action": "undo", "capability": "undo_object", "raw": text}

    target_hint = "middle"
    if any(k in low for k in ("左边", "左侧", "left")):
        target_hint = "left"
    elif any(k in low for k in ("右边", "右侧", "right_lamp")):
        target_hint = "right"
    elif any(k in low for k in ("中间", "中央", "middle", "center")):
        target_hint = "middle"

    m_dist = re.search(r"(-?\d+(?:\.\d+)?)\s*(?:米|格|m|stud|unit)?", low)
    dist = float(m_dist.group(1)) if m_dist else 2.0
    delta = [0.0, 0.0, 0.0]
    if any(k in low for k in ("往右", "向右", "move right", "right ")):
        delta = [dist, 0.0, 0.0]
    elif any(k in low for k in ("往左", "向左", "move left", "left ")):
        delta = [-dist, 0.0, 0.0]
    elif any(k in low for k in ("往上", "向上", "抬高", "up")):
        delta = [0.0, dist, 0.0]
    elif any(k in low for k in ("往下", "向下", "降低", "down")):
        delta = [0.0, -dist, 0.0]
    elif any(k in low for k in ("往前", "向前", "forward")):
        delta = [0.0, 0.0, -dist]
    elif any(k in low for k in ("往后", "向后", "backward", "back")):
        delta = [0.0, 0.0, dist]

    if any(k in low for k in ("移", "挪", "move", "shift")) and any(delta):
        return {"action": "move", "capability": "move_object", "targetHint": target_hint, "delta": delta, "raw": text}
    if any(k in low for k in ("选中", "选择", "锁定", "select")):
        return {"action": "select", "capability": "select_object", "targetHint": target_hint, "raw": text}
    return {"action": "select", "capability": "select_object", "targetHint": target_hint, "raw": text}


def build_three_lamps_godot_tscn() -> str:
    return """[gd_scene format=3]

[node name="CampScene" type="Node3D"]

[node name="Lamp_Left" type="Node3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, -6, 0, 0)
metadata/GameCraftObjectId = "lamp_left"
metadata/GameCraftRole = "left"

[node name="Lamp_Mid" type="Node3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0)
metadata/GameCraftObjectId = "lamp_mid"
metadata/GameCraftRole = "middle"

[node name="Lamp_Right" type="Node3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 6, 0, 0)
metadata/GameCraftObjectId = "lamp_right"
metadata/GameCraftRole = "right"
"""


class GodotTscnSceneAdapter:
    """Real Godot 4 .tscn scene adapter supporting select -> move -> verify -> undo."""

    engine_id = "godot"

    def __init__(self, scene_path: Path | None, *, data_dir: Path | None = None) -> None:
        self.scene_path = Path(scene_path) if scene_path else None
        self.data_dir = data_dir

    def reset_fixture(self) -> Path:
        # Explicit fixture creation must never overwrite a bound user scene.
        if self.data_dir is None:
            raise ValueError("A separate fixture directory is required")
        fixture = self.data_dir / "fixtures" / f"{uuid.uuid4().hex}.tscn"
        atomic_write_text(fixture, build_three_lamps_godot_tscn())
        self.scene_path = bind_scene_path(self.data_dir, fixture)
        return self.scene_path

    def list_objects(self) -> List[Dict[str, Any]]:
        if not self.scene_path or not self.scene_path.is_file():
            return []
        text = self.scene_path.read_text(encoding="utf-8")
        blocks = re.split(r"\n(?=\[node )", text)
        objs: List[Dict[str, Any]] = []
        for blk in blocks:
            m_name = re.search(r'^\[node name="([^"]+)" type="([^"]+)"', blk)
            if not m_name:
                continue
            m_oid = re.search(r'metadata/GameCraftObjectId\s*=\s*"([^"]+)"', blk)
            if not m_oid:
                continue
            m_role = re.search(r'metadata/GameCraftRole\s*=\s*"([^"]+)"', blk)
            m_tf = re.search(r"transform\s*=\s*Transform3D\(([^)]+)\)", blk)
            nums = [float(x.strip()) for x in m_tf.group(1).split(",")] if m_tf else [1,0,0,0,1,0,0,0,1,0,0,0]
            pos = [nums[9], nums[10], nums[11]] if len(nums) == 12 else [0.0, 0.0, 0.0]
            objs.append({
                "objectId": m_oid.group(1),
                "name": m_name.group(1),
                "nodeType": m_name.group(2),
                "role": m_role.group(1) if m_role else "",
                "pos": pos,
            })
        return objs

    def select_object(self, target_hint: str) -> Optional[Dict[str, Any]]:
        objs = self.list_objects()
        hint = str(target_hint or "").strip().lower()
        for obj in objs:
            if hint in (obj["objectId"].lower(), obj["name"].lower(), obj["role"].lower()):
                return obj
        if hint in ("left", "middle", "right") and len(objs) >= 3:
            ordered = sorted(objs, key=lambda o: o["pos"][0])
            return ordered[{"left": 0, "middle": 1, "right": 2}[hint]]
        return None

    async def set_position(self, object_id: str, new_pos: List[float]) -> Dict[str, Any]:
        if not self.scene_path or not self.scene_path.is_file():
            return {"ok": False, "error": "missing_tscn"}
        text = self.scene_path.read_text(encoding="utf-8")
        blocks = re.split(r"(?=\[node )", text)
        updated = False
        for i, blk in enumerate(blocks):
            if f'metadata/GameCraftObjectId = "{object_id}"' not in blk:
                continue
            m_tf = re.search(r"transform\s*=\s*Transform3D\(([^)]+)\)", blk)
            nums = [float(x.strip()) for x in m_tf.group(1).split(",")] if m_tf else [1,0,0,0,1,0,0,0,1,0,0,0]
            nums[9], nums[10], nums[11] = float(new_pos[0]), float(new_pos[1]), float(new_pos[2])
            tf_str = "transform = Transform3D(" + ", ".join(f"{n:g}" for n in nums) + ")"
            blocks[i] = (blk[:m_tf.start()] + tf_str + blk[m_tf.end():]) if m_tf else (blk + f"\n{tf_str}\n")
            updated = True
            break
        if not updated:
            return {"ok": False, "error": f"godot_object_not_found:{object_id}"}
        atomic_write_text(self.scene_path, "".join(blocks))
        readback = self.select_object(object_id)
        if not readback:
            return {"ok": False, "error": "godot_readback_missing"}
        err = sum(abs(readback["pos"][k] - float(new_pos[k])) for k in range(3))
        return {"ok": err < 1e-3, "verified": err < 1e-3, "object": readback}


class RobloxMoveAdapter:
    """Thin Roblox adapter matching GodotTscnSceneAdapter's select/move/verify protocol."""

    engine_id = "roblox"

    def __init__(self, bridge: Any) -> None:
        self.bridge = bridge
        self.studio_id = None

    @staticmethod
    def _parse_bridge_result(raw: Any) -> Dict[str, Any]:
        decoded = decode_bridge_payload(raw)
        if isinstance(decoded, dict):
            if decoded.get("ok") is False or decoded.get("isError"):
                return {**decoded, "ok": False}
            if not any(key in decoded for key in ("output", "stdout", "result", "return_value")):
                return decoded
            decoded = decoded.get("output") or decoded.get("stdout") or decoded.get("result") or decoded.get("return_value")
        text = str(decoded or "")
        if text.startswith("[Luau Error]"):
            return {"ok": False, "error": text}
        for line in reversed(text.splitlines()):
            s = line.strip()
            if s.startswith("{") and s.endswith("}"):
                try:
                    parsed = json.loads(s)
                    if isinstance(parsed, dict):
                        return parsed
                except Exception:
                    continue
        return {"ok": False, "error": "roblox_bridge_no_json"}

    async def list_objects_async(self) -> List[Dict[str, Any]]:
        luau = (
            'local H=game:GetService("HttpService"); local out={}\n'
            'for _,i in ipairs(workspace:GetDescendants()) do\n'
            '  local oid=i:GetAttribute("GameCraftObjectId")\n'
            '  if type(oid)=="string" then\n'
            '    local p=i:IsA("BasePart") and i or (i:IsA("Model") and (i.PrimaryPart or i:FindFirstChildWhichIsA("BasePart",true)))\n'
            '    if p then table.insert(out,{objectId=oid,name=i.Name,role=tostring(i:GetAttribute("GameCraftRole") or ""),pos={p.Position.X,p.Position.Y,p.Position.Z}}) end\n'
            '  end\n'
            'end\n'
            'return "@@GAS_JSON@@" .. H:JSONEncode({ok=true,objects=out}) .. "@@END_GAS_JSON@@"'
        )
        try:
            raw = await self.bridge.execute_luau(luau, **({"studio_id": self.studio_id} if self.studio_id else {}))
        except Exception:
            return []
        parsed = self._parse_bridge_result(raw)
        return list(parsed.get("objects") or []) if parsed.get("ok") else []

    async def set_position(self, object_id: str, new_pos: List[float], expected: List[float] | None = None) -> Dict[str, Any]:
        oid_j = escape_luau_literal(object_id)
        x, y, z = float(new_pos[0]), float(new_pos[1]), float(new_pos[2])
        guard = f"Vector3.new({expected[0]}, {expected[1]}, {expected[2]})" if expected is not None else "nil"
        luau = f"""
local H=game:GetService("HttpService"); local oid={oid_j}
local function response(t)
    return "@@GAS_JSON@@" .. H:JSONEncode(t) .. "@@END_GAS_JSON@@"
end
if not game:GetService("RunService"):IsEdit() then
    return response({{ok=false,error="studio_not_in_edit_mode"}})
end
local target = nil
for _,i in ipairs(workspace:GetDescendants()) do
    if i:GetAttribute("GameCraftObjectId")==oid then
        if target then return response({{ok=false,error="duplicate_id"}}) end
        target=i
    end
end
local p=target and (target:IsA("BasePart") and target or (target:IsA("Model") and (target.PrimaryPart or target:FindFirstChildWhichIsA("BasePart",true))))
if not p then return response({{ok=false,error="roblox_object_not_found"}}) end
local expected = {guard}
if expected and (p.Position-expected).Magnitude > 0.001 then
    return response({{ok=false,error="position_changed"}})
end
local destination = CFrame.new({x:.3f},{y:.3f},{z:.3f}).Position
target:PivotTo(target:GetPivot() + (destination - p.Position))
local np=p.Position
return response({{ok=true,verified=(np-destination).Magnitude<0.001,object={{objectId=oid,name=target.Name,pos={{np.X,np.Y,np.Z}}}}}})
"""
        try:
            raw = await self.bridge.execute_luau(luau, **({"studio_id": self.studio_id} if self.studio_id else {}))
        except Exception as exc:
            return {"ok": False, "error": "studio_disconnected", "detail": str(exc)}
        return self._parse_bridge_result(raw)

class MultiEngineCommandRouter:
    """Routes the same spoken command across Roblox and Godot with capability preflight."""

    def __init__(self, data_dir: Path, roblox_bridge: Any = None, godot_scene_path: Optional[Path] = None) -> None:
        self.data_dir = Path(data_dir)
        scene = (bind_scene_path(self.data_dir, Path(godot_scene_path))
                 if godot_scene_path is not None else load_scene_path(self.data_dir))
        self.godot = GodotTscnSceneAdapter(scene, data_dir=self.data_dir)
        self.roblox = RobloxMoveAdapter(roblox_bridge) if roblox_bridge is not None else None
        self._history_path = self.data_dir / "move_history.json"

    def _load_history(self) -> dict:
        if not self._history_path.exists():
            return {}
        value = json.loads(self._history_path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("Invalid movement history")
        return value

    def _save_history(self, key, stack):
        with file_lock(self._history_path):
            history = self._load_history()
            history[key] = stack[-50:]
            atomic_write_json(self._history_path, history)

    def reset_godot_fixture(self):
        return self.godot.reset_fixture()

    def capabilities(self) -> Dict[str, Any]:
        from .adapters.capability_manifest import build_all_engine_manifests

        manifests = build_all_engine_manifests(
            active_engine="roblox" if self.roblox is not None else "godot",
            roblox_configured=self.roblox is not None,
            roblox_connected=False,
            roblox_mode="Disconnected",
            godot_scene_path=self.godot.scene_path,
        )
        return {
            "ok": True,
            "parityClaim": False,
            "engines": copy.deepcopy(ENGINE_CAPABILITIES),
            "manifests": manifests,
            "adapters": {
                "roblox": {
                    "configured": self.roblox is not None,
                    "adapterKind": "live_bridge" if self.roblox is not None else "unavailable",
                    "liveEngineVerified": False,
                    "status": "configured_unprobed" if self.roblox is not None else "unavailable",
                    "note": (
                        "已挂载 Studio 桥接器；请调用实时探测确认当前连接状态。"
                        if self.roblox is not None
                        else "未连接 Roblox Studio 桥接器，实机操作不可用。"
                    ),
                },
                "godot": {
                    "configured": self.godot.scene_path is not None,
                    "adapterKind": "local_tscn_file",
                    "liveEngineVerified": False,
                    "sceneExists": bool(self.godot.scene_path and self.godot.scene_path.is_file()),
                    "status": "local_file_ready" if bool(self.godot.scene_path and self.godot.scene_path.is_file()) else "local_file_missing",
                    "note": "仅读写本地 .tscn 场景文件，无实时 Godot 编辑器视口连接，不记为实机支持。",
                },
            },
        }

    async def probe_adapters(self) -> Dict[str, Any]:
        """Probe real adapter reachability without claiming live support when unavailable."""
        roblox_status: Dict[str, Any] = {
            "configured": self.roblox is not None,
            "connected": False,
            "usableStudioCount": 0,
            "adapterKind": "live_bridge" if self.roblox is not None else "unavailable",
            "liveEngineVerified": False,
            "status": "unavailable",
            "reason": "no_bridge",
        }
        if self.roblox is not None:
            if hasattr(self.roblox.bridge, "list_studios"):
                try:
                    raw_studios = await self.roblox.bridge.list_studios(poll_attempts=1, poll_delay=0.06)
                    usable = [
                        s for s in (raw_studios or [])
                        if isinstance(s, dict) and s.get("id") and s.get("mode") != "Unavailable"
                    ]
                    roblox_status["usableStudioCount"] = len(usable)
                    if len(usable) == 1:
                        mode = str(usable[0].get("mode") or "Edit")
                        roblox_status.update(
                            connected=True,
                            studioId=str(usable[0]["id"]),
                            mode=mode,
                            liveEngineVerified=(mode == "Edit"),
                            status="ready" if mode == "Edit" else "not_in_edit_mode",
                            reason="" if mode == "Edit" else f"studio_mode_{mode}",
                        )
                    elif len(usable) == 0:
                        roblox_status["status"] = "disconnected"
                        roblox_status["reason"] = "no_usable_studio"
                    else:
                        roblox_status["status"] = "ambiguous"
                        roblox_status["reason"] = "multiple_studios_connected"
                except Exception as exc:
                    roblox_status["status"] = "disconnected"
                    roblox_status["reason"] = f"probe_error:{type(exc).__name__}"
            else:
                roblox_status["status"] = "bridge_without_discovery"
                roblox_status["reason"] = "list_studios_unavailable"

        scene_exists = bool(self.godot.scene_path and self.godot.scene_path.is_file())
        scene_readable = False
        if scene_exists:
            try:
                _ = self.godot.scene_path.read_text(encoding="utf-8")
                scene_readable = True
            except (OSError, UnicodeError):
                scene_readable = False
        godot_status: Dict[str, Any] = {
            "configured": self.godot.scene_path is not None,
            "connected": False,
            "adapterKind": "local_tscn_file",
            "liveEngineVerified": False,
            "sceneExists": scene_exists,
            "sceneReadable": scene_readable,
            "status": "local_file_ready" if scene_readable else ("local_file_unreadable" if scene_exists else "local_file_missing"),
            "reason": "" if scene_readable else ("unreadable_tscn" if scene_exists else "missing_tscn"),
            "note": "仅读写本地 .tscn 场景文件，无实时 Godot 编辑器视口连接，不记为实机支持。",
        }
        from .adapters.capability_manifest import build_all_engine_manifests

        manifests = build_all_engine_manifests(
            active_engine="roblox" if roblox_status["connected"] else "godot",
            roblox_configured=self.roblox is not None,
            roblox_connected=bool(roblox_status["connected"]),
            roblox_mode=str(roblox_status.get("mode") or ("Edit" if roblox_status["connected"] else "Disconnected")),
            roblox_reason=str(roblox_status.get("reason") or ""),
            godot_scene_path=self.godot.scene_path,
        )
        return {
            "ok": True,
            "parityClaim": False,
            "adapters": {"roblox": roblox_status, "godot": godot_status},
            "manifests": manifests,
            "engines": copy.deepcopy(ENGINE_CAPABILITIES),
        }

    def get_history(self, engine_id: str, session_id: str = "default", *, target_id: str = "") -> List[Dict[str, Any]]:
        """Return isolated undo history strictly scoped to (engine, target, session)."""
        eng = str(engine_id or "").strip().lower()
        resolved_target = target_id
        if not resolved_target:
            if eng == "godot":
                resolved_target = str(self.godot.scene_path or "")
            elif eng == "roblox" and self.roblox is not None:
                resolved_target = str(self.roblox.studio_id or id(self.roblox.bridge))
        if not resolved_target:
            return []
        hist_key = f"{eng}:{resolved_target}:{session_id}"
        return copy.deepcopy(self._load_history().get(hist_key, []))

    async def list_scene_objects(self, engine_id: str) -> List[Dict[str, Any]]:
        eng = str(engine_id or "").lower()
        if eng == "godot":
            return self.godot.list_objects()
        if eng == "roblox" and self.roblox is not None:
            return await self.roblox.list_objects_async()
        return []

    @staticmethod
    def _pick_target(objs: List[Dict[str, Any]], hint: str) -> Optional[Dict[str, Any]]:
        h = str(hint or "").strip().lower()
        if not h:
            return None
        exact = [o for o in objs if str(o.get("objectId", "")).lower() == h]
        if exact:
            return exact[0] if len(exact) == 1 else None
        named = [o for o in objs if h in (str(o.get("name", "")).lower(), str(o.get("role", "")).lower())]
        if named:
            return named[0] if len(named) == 1 else None
        if h in ("left", "middle", "right"):
            lamps = [o for o in objs if re.search(r"lamp|lantern|灯", str(o.get("name", "")), re.I)]
            if len(lamps) == 3 and len({o["pos"][0] for o in lamps}) == 3:
                ordered = sorted(lamps, key=lambda x: x["pos"][0])
                return ordered[{"left": 0, "middle": 1, "right": 2}[h]]
        return None

    async def _set_pos(self, engine_id: str, object_id: str, pos: List[float], expected: List[float]) -> Dict[str, Any]:
        if engine_id == "godot":
            return await self.godot.set_position(object_id, pos)
        if engine_id == "roblox" and self.roblox is not None:
            result = await self.roblox.set_position(object_id, pos, expected)
            if not result.get("ok"):
                return result
            matches = [o for o in await self.roblox.list_objects_async() if o.get("objectId") == object_id]
            if len(matches) != 1 or sum(abs(a-b) for a,b in zip(matches[0]["pos"], pos)) > 0.01:
                return {"ok": False, "error": "roblox_readback_mismatch"}
            return {"ok": True, "verified": True, "object": matches[0]}
        return {"ok": False, "error": f"engine_not_connected:{engine_id}"}

    @staticmethod
    def _validate_vec3(value: Any) -> Optional[List[float]]:
        if not isinstance(value, (list, tuple)) or len(value) != 3:
            return None
        out: List[float] = []
        for item in value:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                return None
            f = float(item)
            if not math.isfinite(f):
                return None
            out.append(f)
        return out

    @staticmethod
    def _pick_exact_object(objs: List[Dict[str, Any]], object_id: str) -> Tuple[str, Optional[Dict[str, Any]]]:
        oid = str(object_id or "").strip()
        if not oid:
            return ("missing", None)
        matches = [o for o in objs if str(o.get("objectId") or "") == oid]
        if len(matches) == 1:
            return ("ok", matches[0])
        if len(matches) > 1:
            return ("duplicate", None)
        return ("missing", None)

    def _scene_version(self, engine_id: str, objs: List[Dict[str, Any]]) -> str:
        if engine_id == "godot" and bool(self.godot.scene_path and self.godot.scene_path.is_file()):
            raw = self.godot.scene_path.read_bytes()
            return hashlib.sha256(raw).hexdigest()[:16]
        payload = json.dumps(objs, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()[:16]

    async def _resolve_engine_target(self, eng: str, *, writing: bool) -> Tuple[Optional[str], Optional[Dict[str, Any]], Dict[str, Any]]:
        target_id = str(self.godot.scene_path or "")
        if eng == "roblox":
            if not self.roblox:
                return (None, {"ok": False, "error": "studio_disconnected"}, {})
            if hasattr(self.roblox.bridge, "list_studios"):
                raw_studios = await self.roblox.bridge.list_studios(poll_attempts=1, poll_delay=0.06)
                studios = [
                    s for s in (raw_studios or [])
                    if isinstance(s, dict) and s.get("id") and s.get("mode") != "Unavailable"
                ]
                if len(studios) != 1:
                    return (None, {"ok": False, "error": "studio_not_unique"}, {})
                if writing and str(studios[0].get("mode") or "").lower() != "edit":
                    return (None, {"ok": False, "error": "studio_not_in_edit_mode", "liveEngineVerified": False}, {})
                target_id = str(studios[0]["id"])
                self.roblox.studio_id = target_id
            elif writing:
                return (None, {"ok": False, "error": "studio_not_in_edit_mode", "liveEngineVerified": False}, {})
            else:
                target_id = str(id(self.roblox.bridge))
        adapter_meta = {
            "adapterKind": "local_tscn_file" if eng == "godot" else "live_bridge",
            "liveEngineVerified": bool(eng == "roblox"),
        }
        if eng == "godot" and (not self.godot.scene_path or not self.godot.scene_path.is_file()):
            return (None, {"ok": False, "error": "missing_tscn", **adapter_meta}, adapter_meta)
        return (target_id, None, adapter_meta)

    async def execute_structured_command(
        self,
        *,
        engine_id: str,
        action: str,
        object_id: str = "",
        delta: Optional[List[float]] = None,
        expected_position: Optional[List[float]] = None,
        expected_version: Optional[str] = None,
        session_id: str = "default",
        force_undo: bool = False,
        operation: Optional[str] = None,
        reason: str = "",
    ) -> Dict[str, Any]:
        """AI-native structured multi-engine execution (zero natural-language parsing)."""
        eng = str(engine_id or "").strip().lower()
        act = str(action or "").strip().lower()
        if act == "execute_spoken":
            return {
                "ok": False,
                "engine": eng,
                "error": "AI_NATIVE_STRUCTURED_ONLY",
                "code": "AI_NATIVE_STRUCTURED_ONLY",
                "structuredRequired": True,
                "message": "Production multi-engine execution requires structured actions (select, move, undo).",
            }
        action_to_cap = {
            "select": "select_object",
            "move": "move_object",
            "undo": "undo_object",
        }
        if act not in action_to_cap:
            return {
                "ok": False,
                "engine": eng,
                "error": f"unknown_structured_action:{act}",
                "code": "AI_NATIVE_STRUCTURED_ONLY",
                "structuredRequired": True,
            }

        cap_op = str(operation or "").strip() or action_to_cap[act]
        cap = check_engine_capability(eng, cap_op)
        if not cap["supported"]:
            return {
                "ok": False,
                "engine": eng,
                "preflightBlocked": True,
                "supported": False,
                "capability": cap,
                "message": f"引擎 {eng} 当前不支持 {cap_op}：{cap['explanation']}",
            }

        target_id, err_res, adapter_meta = await self._resolve_engine_target(eng, writing=act in ("move", "undo"))
        if err_res is not None or target_id is None:
            return err_res or {"ok": False, "error": "engine_unavailable"}

        hist_key = f"{eng}:{target_id}:{session_id}"
        stack = self._load_history().get(hist_key, [])

        if act == "undo":
            if not stack:
                return {"ok": False, "engine": eng, "error": "nothing_to_undo", **adapter_meta}
            last = stack[-1]
            req_oid = str(object_id or "").strip()
            if req_oid and req_oid != last["objectId"]:
                return {
                    "ok": False,
                    "engine": eng,
                    "error": "undo_object_mismatch",
                    "expectedObjectId": last["objectId"],
                    "requestedObjectId": req_oid,
                    **adapter_meta,
                }
            objs = await self.list_scene_objects(eng)
            status, cur = self._pick_exact_object(objs, last["objectId"])
            if status == "duplicate":
                return {"ok": False, "engine": eng, "error": "duplicate_object_id", "objectId": last["objectId"], **adapter_meta}
            if status != "ok" or cur is None:
                return {"ok": False, "engine": eng, "error": "undo_target_missing", "objectId": last["objectId"], **adapter_meta}
            drift = sum(abs(cur["pos"][k] - last["afterPos"][k]) for k in range(3))
            if drift > 1e-2 and not force_undo:
                return {
                    "ok": False,
                    "engine": eng,
                    "conflict": True,
                    "error": "manual_edit_conflict",
                    "objectId": last["objectId"],
                    "expectedPos": last["afterPos"],
                    "actualPos": cur["pos"],
                    "message": "检测到对象在提交后被外部手动修改，已保护人工改动并中止撤销。",
                    **adapter_meta,
                }
            res = await self._set_pos(eng, last["objectId"], last["beforePos"], cur["pos"])
            if not res.get("ok"):
                return {"ok": False, "engine": eng, "error": "undo_write_failed", "detail": res, **adapter_meta}
            stack.pop()
            self._save_history(hist_key, stack)
            new_objs = await self.list_scene_objects(eng)
            return {
                "ok": True,
                "engine": eng,
                "action": "undo",
                "txId": last.get("txId", ""),
                "objectId": last["objectId"],
                "restoredPos": res["object"]["pos"],
                "version": self._scene_version(eng, new_objs),
                "verified": bool(res.get("verified")),
                **adapter_meta,
            }

        oid = str(object_id or "").strip()
        if not oid:
            return {"ok": False, "engine": eng, "error": "missing_required_fields", "missing": ["objectId"], **adapter_meta}

        if act == "select":
            objs = await self.list_scene_objects(eng)
            status, target = self._pick_exact_object(objs, oid)
            if status == "duplicate":
                return {"ok": False, "engine": eng, "error": "duplicate_object_id", "objectId": oid, **adapter_meta}
            if status != "ok" or target is None:
                return {"ok": False, "engine": eng, "error": "target_not_found", "objectId": oid, **adapter_meta}
            return {
                "ok": True,
                "engine": eng,
                "action": "select",
                "selected": target,
                "version": self._scene_version(eng, objs),
                "verified": True,
                **adapter_meta,
            }

        # act == "move": require explicit delta + expectedPosition (zero writes on missing/invalid)
        vec_delta = self._validate_vec3(delta)
        vec_expected = self._validate_vec3(expected_position)
        missing: List[str] = []
        if vec_delta is None:
            missing.append("delta")
        if vec_expected is None:
            missing.append("expectedPosition")
        if missing:
            return {"ok": False, "engine": eng, "error": "missing_required_fields", "missing": missing, **adapter_meta}

        objs = await self.list_scene_objects(eng)
        cur_version = self._scene_version(eng, objs)
        if expected_version is not None and str(expected_version).strip() and str(expected_version).strip() != cur_version:
            return {
                "ok": False,
                "engine": eng,
                "conflict": True,
                "error": "version_mismatch",
                "expectedVersion": str(expected_version).strip(),
                "actualVersion": cur_version,
                **adapter_meta,
            }

        status, target = self._pick_exact_object(objs, oid)
        if status == "duplicate":
            return {"ok": False, "engine": eng, "error": "duplicate_object_id", "objectId": oid, **adapter_meta}
        if status != "ok" or target is None:
            return {"ok": False, "engine": eng, "error": "target_not_found", "objectId": oid, **adapter_meta}

        before_pos = list(target["pos"])
        assert vec_expected is not None and vec_delta is not None
        pos_drift = sum(abs(before_pos[k] - vec_expected[k]) for k in range(3))
        if pos_drift > 1e-2:
            return {
                "ok": False,
                "engine": eng,
                "conflict": True,
                "error": "position_changed",
                "objectId": oid,
                "expectedPos": vec_expected,
                "actualPos": before_pos,
                "version": cur_version,
                **adapter_meta,
            }

        after_pos = [round(before_pos[k] + vec_delta[k], 4) for k in range(3)]
        res = await self._set_pos(eng, target["objectId"], after_pos, before_pos)
        if not res.get("ok"):
            return {"ok": False, "engine": eng, "error": "move_failed", "detail": res, **adapter_meta}

        new_objs = await self.list_scene_objects(eng)
        new_version = self._scene_version(eng, new_objs)
        tx_id = f"me_{uuid.uuid4().hex[:8]}"
        stack.append({
            "txId": tx_id,
            "objectId": target["objectId"],
            "beforePos": before_pos,
            "afterPos": list(res["object"]["pos"]),
            "version": new_version,
            "reason": str(reason or ""),
        })
        self._save_history(hist_key, stack)
        return {
            "ok": True,
            "engine": eng,
            "action": "move",
            "txId": tx_id,
            "version": new_version,
            "selected": target,
            "beforePos": before_pos,
            "afterPos": res["object"]["pos"],
            "verified": bool(res.get("verified")),
            **adapter_meta,
        }

    async def execute_spoken_command(
        self,
        *,
        engine_id: str,
        utterance: str,
        session_id: str = "default",
        force_undo: bool = False,
    ) -> Dict[str, Any]:
        eng = str(engine_id or "").strip().lower()
        parsed = parse_spoken_command(utterance)
        cap = check_engine_capability(eng, parsed["capability"])
        if not cap["supported"]:
            return {
                "ok": False,
                "engine": eng,
                "preflightBlocked": True,
                "supported": False,
                "capability": cap,
                "message": f"引擎 {eng} 当前不支持 {parsed['capability']}：{cap['explanation']}",
            }

        target_id = str(self.godot.scene_path or "")
        if eng == "roblox":
            if not self.roblox:
                return {"ok": False, "error": "studio_disconnected"}
            if hasattr(self.roblox.bridge, "list_studios"):
                raw_studios = await self.roblox.bridge.list_studios(poll_attempts=1, poll_delay=0.06)
                studios = [
                    s for s in (raw_studios or [])
                    if isinstance(s, dict) and s.get("id") and s.get("mode") != "Unavailable"
                ]
                if len(studios) != 1:
                    return {"ok": False, "error": "studio_not_unique"}
                target_id = str(studios[0]["id"])
                self.roblox.studio_id = target_id
            else:
                target_id = str(id(self.roblox.bridge))
        adapter_meta = {
            "adapterKind": "local_tscn_file" if eng == "godot" else "live_bridge",
            "liveEngineVerified": bool(eng == "roblox"),
        }
        hist_key = f"{eng}:{target_id}:{session_id}"
        stack = self._load_history().get(hist_key, [])
        if parsed["action"] == "undo":
            if not stack:
                return {"ok": False, "engine": eng, "error": "nothing_to_undo", **adapter_meta}
            last = stack[-1]
            objs = await self.list_scene_objects(eng)
            cur = self._pick_target(objs, last["objectId"])
            if not cur or cur["objectId"] != last["objectId"]:
                return {"ok": False, "engine": eng, "error": "undo_target_missing", **adapter_meta}
            drift = sum(abs(cur["pos"][k] - last["afterPos"][k]) for k in range(3))
            if drift > 1e-2 and not force_undo:
                return {
                    "ok": False,
                    "engine": eng,
                    "conflict": True,
                    "objectId": last["objectId"],
                    "expectedPos": last["afterPos"],
                    "actualPos": cur["pos"],
                    "message": "检测到对象在提交后被外部手动修改，已保护人工改动并中止撤销。",
                    **adapter_meta,
                }
            res = await self._set_pos(eng, last["objectId"], last["beforePos"], cur["pos"])
            if not res.get("ok"):
                return {"ok": False, "engine": eng, "error": "undo_write_failed", "detail": res, **adapter_meta}
            stack.pop()
            self._save_history(hist_key, stack)
            return {
                "ok": True,
                "engine": eng,
                "action": "undo",
                "objectId": last["objectId"],
                "restoredPos": res["object"]["pos"],
                "verified": bool(res.get("verified")),
                **adapter_meta,
            }

        objs = await self.list_scene_objects(eng)
        target = self._pick_target(objs, parsed.get("targetHint", "middle"))
        if not target:
            return {"ok": False, "engine": eng, "error": "target_not_found", "hint": parsed.get("targetHint"), **adapter_meta}

        if parsed["action"] == "select":
            return {"ok": True, "engine": eng, "action": "select", "selected": target, "verified": True, **adapter_meta}

        before_pos = list(target["pos"])
        delta = parsed["delta"]
        after_pos = [round(before_pos[k] + float(delta[k]), 4) for k in range(3)]
        res = await self._set_pos(eng, target["objectId"], after_pos, before_pos)
        if not res.get("ok"):
            return {"ok": False, "engine": eng, "error": "move_failed", "detail": res, **adapter_meta}
        tx_id = f"me_{uuid.uuid4().hex[:8]}"
        stack.append({
            "txId": tx_id,
            "objectId": target["objectId"],
            "beforePos": before_pos,
            "afterPos": list(res["object"]["pos"]),
            "utterance": utterance,
        })
        self._save_history(hist_key, stack)
        return {
            "ok": True,
            "engine": eng,
            "action": "move",
            "txId": tx_id,
            "selected": target,
            "beforePos": before_pos,
            "afterPos": res["object"]["pos"],
            "verified": bool(res.get("verified")),
            **adapter_meta,
        }
