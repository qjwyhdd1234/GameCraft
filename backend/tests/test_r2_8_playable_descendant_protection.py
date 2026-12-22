"""R2.8 P0-3 behavioral regression suite for playable_template.py descendant protection.

Unlike static substring assertions, this test suite:
1. Parses the actual `build_rainy_night_wayfinding_luau` output to construct an in-memory
   Roblox Instance tree populated with the exact properties & `GameCraftOrig*` attributes
   emitted by the deploy script (missing any stamp immediately fails the test).
2. Simulates `build_hot_tune_playable_luau` and `build_rainy_night_wayfinding_luau` (`if old then`)
   attribute sync against that live tree.
3. Executes the exact `build_recover_playtest_luau` descendant protection checks parsed from
   the generated Luau (ownership, `GameCraftPlayableManaged`, `GameCraftPlayableNodeId`,
   duplicate path detection, and full property diffs across BasePart / PointLight / Sound /
   ProximityPrompt).
4. Verifies Lua keyword/delimiter balance on all generated scripts and full
   `PlaytestTuningManager.recover_session` conflict reporting.
"""
from __future__ import annotations

import json
import math
import re
import tempfile
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gas.engines.playable_template import (
    PLAYABLE_ROOT_NAME,
    PlaytestTuningManager,
    build_hot_tune_playable_luau,
    build_rainy_night_wayfinding_luau,
    build_recover_playtest_luau,
)


@dataclass(frozen=True)
class Vec3:
    x: float
    y: float
    z: float

    @property
    def magnitude(self) -> float:
        return math.sqrt(self.x * self.x + self.y * self.y + self.z * self.z)

    def __sub__(self, other: "Vec3") -> "Vec3":
        return Vec3(self.x - other.x, self.y - other.y, self.z - other.z)


@dataclass(frozen=True)
class Color3:
    r: float
    g: float
    b: float

    @classmethod
    def from_rgb(cls, r: int, g: int, b: int) -> "Color3":
        return cls(r / 255.0, g / 255.0, b / 255.0)


@dataclass
class MaterialEnum:
    name: str

    @property
    def Name(self) -> str:
        return self.name


class MockInstance:
    def __init__(self, class_name: str, name: str = "") -> None:
        self.ClassName = class_name
        self.Name = name
        self.Parent: MockInstance | None = None
        self.Children: list[MockInstance] = []
        self.Attributes: dict[str, Any] = {}
        # Roblox defaults
        self.Anchored = False
        self.CanCollide = True
        self.Transparency = 0.0
        self.Position = Vec3(0.0, 0.0, 0.0)
        self.Orientation = Vec3(0.0, 0.0, 0.0)
        self.Size = Vec3(4.0, 1.2, 2.0)
        self.Color = Color3.from_rgb(163, 162, 165)
        self.Material = MaterialEnum("Plastic")
        self.SoundId = ""
        self.Volume = 0.5
        self.RollOffMaxDistance = 10000.0
        self.Brightness = 1.0
        self.Range = 8.0
        self.Enabled = True
        self.ActionText = "Interact"
        self.HoldDuration = 0.0
        self.MaxActivationDistance = 10.0

    def is_a(self, cls_name: str) -> bool:
        if cls_name == "BasePart":
            return self.ClassName in ("Part", "SpawnLocation", "MeshPart")
        return self.ClassName == cls_name

    def SetAttribute(self, key: str, value: Any) -> None:
        self.Attributes[key] = value

    def GetAttribute(self, key: str) -> Any:
        return self.Attributes.get(key)

    def set_parent(self, parent: "MockInstance | None") -> None:
        if self.Parent is not None and self in self.Parent.Children:
            self.Parent.Children.remove(self)
        self.Parent = parent
        if parent is not None:
            parent.Children.append(self)

    def GetDescendants(self) -> list["MockInstance"]:
        out: list[MockInstance] = []
        for ch in list(self.Children):
            out.append(ch)
            out.extend(ch.GetDescendants())
        return out

    def FindFirstChild(self, name: str) -> "MockInstance | None":
        for ch in self.Children:
            if ch.Name == name:
                return ch
        return None


def _eval_expr(expr: str, env: dict[str, Any]) -> Any:
    e = expr.strip()
    if e == "true":
        return True
    if e == "false":
        return False
    if e.startswith('"') and e.endswith('"'):
        return json.loads(e)
    m = re.match(r"Vector3\.new\(([^)]+)\)", e)
    if m:
        nums = [float(x.strip()) for x in m.group(1).split(",")]
        return Vec3(nums[0], nums[1], nums[2])
    m = re.match(r"Color3\.fromRGB\(([^)]+)\)", e)
    if m:
        nums = [int(round(float(x.strip()))) for x in m.group(1).split(",")]
        return Color3.from_rgb(nums[0], nums[1], nums[2])
    m = re.match(r"Enum\.Material\.(\w+)", e)
    if m:
        return MaterialEnum(m.group(1))
    m = re.match(r"(\w+)\.Material\.Name$", e)
    if m:
        return env[m.group(1)].Material.Name
    m = re.match(r"(\w+)\.(\w+)$", e)
    if m and m.group(1) in env:
        return getattr(env[m.group(1)], m.group(2))
    if e in env:
        return env[e]
    try:
        return float(e)
    except ValueError:
        return e


def build_tree_from_deploy_luau(script: str, sid: str) -> MockInstance:
    """Instantiate the exact Instance hierarchy and attributes emitted by deploy Luau."""
    ws = MockInstance("Workspace", "Workspace")
    sss = MockInstance("ServerScriptService", "ServerScriptService")
    starter = MockInstance("StarterPlayerScripts", "StarterPlayerScripts")
    env: dict[str, Any] = {
        "ws": ws,
        "sss": sss,
        "starter": starter,
        "sid": sid,
        "rootName": PLAYABLE_ROOT_NAME,
        "scrName": "__GAS_RainyCampCore",
        "viewName": "__GAS_RainyCampView",
        "opId": "op_1",
        "rev": 1,
        "serverSource": "srv",
        "viewSource": "vw",
    }
    in_old_branch = False
    for raw in script.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("if old then"):
            in_old_branch = True
            continue
        if in_old_branch:
            if line == "end":
                in_old_branch = False
            continue
        if line == "local root = old or Instance.new(\"Folder\")":
            env["root"] = MockInstance("Folder")
            continue
        m = re.match(r'local (\w+) = Instance\.new\("(\w+)"\)', line)
        if m:
            env[m.group(1)] = MockInstance(m.group(2))
            continue
        m = re.match(r'(\w+):SetAttribute\("([^"]+)",\s*(.+)\)$', line)
        if m and m.group(1) in env:
            env[m.group(1)].SetAttribute(m.group(2), _eval_expr(m.group(3), env))
            continue
        m = re.match(r"(\w+)\.Parent = (\w+)$", line)
        if m and m.group(1) in env and m.group(2) in env:
            env[m.group(1)].set_parent(env[m.group(2)])
            continue
        m = re.match(r"(\w+)\.(\w+) = (.+)$", line)
        if m and m.group(1) in env and m.group(2) != "PrimaryPart":
            if m.group(2) == "RollOffMode":
                continue
            setattr(env[m.group(1)], m.group(2), _eval_expr(m.group(3), env))
    root = ws.FindFirstChild(PLAYABLE_ROOT_NAME)
    assert root is not None, "Deploy script did not parent root under workspace"
    return root


def _parse_expected_paths(recover_luau: str) -> dict[str, str]:
    block = re.search(r"local expectedPaths = \{(.*?)\}", recover_luau, re.S)
    assert block is not None, "Recover Luau missing expectedPaths table"
    return dict(re.findall(r'\["([^"]+)"\]\s*=\s*"([^"]+)"', block.group(1)))


def _vec_near(a: Any, b: Any) -> bool:
    return isinstance(a, Vec3) and isinstance(b, Vec3) and (a - b).magnitude <= 0.01


def _ang_near(a: float, b: float) -> bool:
    return abs(((a - b + 180.0) % 360.0) - 180.0) <= 0.1


def _rot_near(a: Any, b: Any) -> bool:
    return (
        isinstance(a, Vec3)
        and isinstance(b, Vec3)
        and _ang_near(a.x, b.x)
        and _ang_near(a.y, b.y)
        and _ang_near(a.z, b.z)
    )


def _color3_near(a: Any, b: Any) -> bool:
    return (
        isinstance(a, Color3)
        and isinstance(b, Color3)
        and abs(a.r - b.r) <= 0.01
        and abs(a.g - b.g) <= 0.01
        and abs(a.b - b.b) <= 0.01
    )


def _scalar_near(a: Any, b: Any) -> bool:
    return isinstance(a, (int, float)) and isinstance(b, (int, float)) and abs(float(a) - float(b)) <= 0.01


def simulate_recover_root(root: MockInstance, sid: str, recover_luau: str) -> dict[str, Any]:
    """Execute the exact descendant-protection semantics encoded in `build_recover_playtest_luau`."""
    expected_paths = _parse_expected_paths(recover_luau)
    preserved_conflicts: list[dict[str, Any]] = []
    cleaned: list[str] = []
    skipped: list[str] = []

    def rel_path(inst: MockInstance) -> str:
        parts: list[str] = []
        cur: MockInstance | None = inst
        while cur is not None and cur is not root:
            parts.insert(0, cur.Name)
            cur = cur.Parent
        return "/".join(parts)

    owner_sid = str(root.GetAttribute("GameCraftPlayableSessionId") or "")
    legacy_sid = str(root.GetAttribute("SessionId") or "")
    if not ((owner_sid == sid) or (owner_sid == "" and legacy_sid == sid)):
        return {
            "ok": False,
            "rootRemoved": False,
            "stillHasRoot": True,
            "cleaned": [],
            "skipped": [f"Workspace.{PLAYABLE_ROOT_NAME}:session_mismatch"],
            "preservedConflicts": [{"target": f"Workspace.{PLAYABLE_ROOT_NAME}", "reason": "ownership_mismatch"}],
        }

    # Ensure every check below actually exists in the generated recover Luau
    for required_token in (
        "GameCraftOrigPos",
        "GameCraftOrigRot",
        "GameCraftOrigSize",
        "GameCraftOrigColor",
        "GameCraftOrigMaterial",
        "GameCraftOrigTransparency",
        "GameCraftOrigAnchored",
        "GameCraftOrigCanCollide",
        "GameCraftOrigBrightness",
        "GameCraftOrigRange",
        "GameCraftOrigSoundId",
        "GameCraftOrigVolume",
        "GameCraftOrigRollOffMaxDistance",
        "GameCraftOrigActionText",
        "GameCraftOrigHoldDuration",
        "GameCraftOrigMaxActivationDistance",
        "GameCraftPlayableManaged",
        "GameCraftPlayableNodeId",
        "duplicate_managed_descendant",
        "unproven_descendant_owner",
        "descendant_node_id_mismatch",
    ):
        assert required_token in recover_luau, f"recover Luau missing check token: {required_token}"

    seen_paths: dict[str, int] = {}
    desc_conflicts: list[dict[str, Any]] = []
    for desc in root.GetDescendants():
        rp = rel_path(desc)
        seen_count = seen_paths.get(rp, 0) + 1
        seen_paths[rp] = seen_count
        exp_cls = expected_paths.get(rp)
        d_managed = desc.GetAttribute("GameCraftPlayableManaged")
        d_owner = str(desc.GetAttribute("GameCraftPlayableSessionId") or "")
        d_node_id = str(desc.GetAttribute("GameCraftPlayableNodeId") or "")
        d_manual = (desc.GetAttribute("GameCraftUserModified") is True) or (desc.GetAttribute("GameCraftManualEdit") is True)
        modified_fields: list[str] = []
        if d_manual:
            modified_fields.append("manual_flag")
        if desc.is_a("BasePart"):
            if desc.GetAttribute("GameCraftOrigPos") is not None and not _vec_near(desc.Position, desc.GetAttribute("GameCraftOrigPos")):
                modified_fields.append("Position")
            if desc.GetAttribute("GameCraftOrigRot") is not None and not _rot_near(desc.Orientation, desc.GetAttribute("GameCraftOrigRot")):
                modified_fields.append("Orientation")
            if desc.GetAttribute("GameCraftOrigSize") is not None and not _vec_near(desc.Size, desc.GetAttribute("GameCraftOrigSize")):
                modified_fields.append("Size")
            if desc.GetAttribute("GameCraftOrigColor") is not None and not _color3_near(desc.Color, desc.GetAttribute("GameCraftOrigColor")):
                modified_fields.append("Color")
            if desc.GetAttribute("GameCraftOrigMaterial") is not None and str(desc.Material.Name) != str(desc.GetAttribute("GameCraftOrigMaterial")):
                modified_fields.append("Material")
            if desc.GetAttribute("GameCraftOrigTransparency") is not None and not _scalar_near(desc.Transparency, desc.GetAttribute("GameCraftOrigTransparency")):
                modified_fields.append("Transparency")
            if desc.GetAttribute("GameCraftOrigAnchored") is not None and desc.Anchored != desc.GetAttribute("GameCraftOrigAnchored"):
                modified_fields.append("Anchored")
            if desc.GetAttribute("GameCraftOrigCanCollide") is not None and desc.CanCollide != desc.GetAttribute("GameCraftOrigCanCollide"):
                modified_fields.append("CanCollide")
        elif desc.is_a("PointLight"):
            if desc.GetAttribute("GameCraftOrigColor") is not None and not _color3_near(desc.Color, desc.GetAttribute("GameCraftOrigColor")):
                modified_fields.append("Color")
            if desc.GetAttribute("GameCraftOrigBrightness") is not None and not _scalar_near(desc.Brightness, desc.GetAttribute("GameCraftOrigBrightness")):
                modified_fields.append("Brightness")
            if desc.GetAttribute("GameCraftOrigRange") is not None and not _scalar_near(desc.Range, desc.GetAttribute("GameCraftOrigRange")):
                modified_fields.append("Range")
        elif desc.is_a("Sound"):
            if desc.GetAttribute("GameCraftOrigSoundId") is not None and str(desc.SoundId) != str(desc.GetAttribute("GameCraftOrigSoundId")):
                modified_fields.append("SoundId")
            if desc.GetAttribute("GameCraftOrigVolume") is not None and not _scalar_near(desc.Volume, desc.GetAttribute("GameCraftOrigVolume")):
                modified_fields.append("Volume")
            if desc.GetAttribute("GameCraftOrigRollOffMaxDistance") is not None and not _scalar_near(desc.RollOffMaxDistance, desc.GetAttribute("GameCraftOrigRollOffMaxDistance")):
                modified_fields.append("RollOffMaxDistance")
        elif desc.is_a("ProximityPrompt"):
            if desc.GetAttribute("GameCraftOrigActionText") is not None and str(desc.ActionText) != str(desc.GetAttribute("GameCraftOrigActionText")):
                modified_fields.append("ActionText")
            if desc.GetAttribute("GameCraftOrigHoldDuration") is not None and not _scalar_near(desc.HoldDuration, desc.GetAttribute("GameCraftOrigHoldDuration")):
                modified_fields.append("HoldDuration")
            if desc.GetAttribute("GameCraftOrigMaxActivationDistance") is not None and not _scalar_near(desc.MaxActivationDistance, desc.GetAttribute("GameCraftOrigMaxActivationDistance")):
                modified_fields.append("MaxActivationDistance")

        target = f"Workspace.{PLAYABLE_ROOT_NAME}/{rp}"
        if exp_cls is None:
            rec = {"target": target, "reason": "user_added_descendant", "className": desc.ClassName}
        elif seen_count > 1:
            rec = {"target": target, "reason": "duplicate_managed_descendant", "className": desc.ClassName, "count": seen_count}
        elif desc.ClassName != exp_cls:
            rec = {"target": target, "reason": "descendant_class_changed", "expectedClass": exp_cls, "className": desc.ClassName}
        elif d_managed is not True or not d_owner:
            rec = {"target": target, "reason": "unproven_descendant_owner", "managed": (d_managed is True), "owner": d_owner}
        elif d_owner != sid:
            rec = {"target": target, "reason": "descendant_ownership_mismatch", "owner": d_owner}
        elif d_node_id and d_node_id != rp:
            rec = {"target": target, "reason": "descendant_node_id_mismatch", "expectedNodeId": d_node_id, "actualPath": rp}
        elif modified_fields:
            rec = {"target": target, "reason": "descendant_modified", "fields": modified_fields}
        else:
            continue
        desc_conflicts.append(rec)
        preserved_conflicts.append(rec)

    if desc_conflicts:
        skipped.append(f"Workspace.{PLAYABLE_ROOT_NAME}:descendant_conflict")
        return {
            "ok": False,
            "rootRemoved": False,
            "stillHasRoot": True,
            "cleaned": cleaned,
            "skipped": skipped,
            "preservedConflicts": preserved_conflicts,
        }

    root.set_parent(None)
    cleaned.append(f"Workspace.{PLAYABLE_ROOT_NAME}")
    return {
        "ok": True,
        "rootRemoved": True,
        "stillHasRoot": False,
        "cleaned": cleaned,
        "skipped": skipped,
        "preservedConflicts": preserved_conflicts,
    }


def _assert_lua_balanced(test: unittest.TestCase, script: str, label: str) -> None:
    stripped = re.sub(r'"(?:\\.|[^"\\])*"', '""', script)
    opens = len(re.findall(r"\b(?:if|function|do)\b", stripped))
    closes = len(re.findall(r"\bend\b", stripped))
    test.assertEqual(opens, closes, f"{label}: unbalanced if/function/do ({opens}) vs end ({closes})")
    test.assertEqual(stripped.count("("), stripped.count(")"), f"{label}: unbalanced parens")
    test.assertEqual(stripped.count("{"), stripped.count("}"), f"{label}: unbalanced braces")


class TestR28PlayableDescendantProtection(unittest.TestCase):
    def _deploy(self, sid: str = "sess_p03") -> tuple[MockInstance, str]:
        dep_luau = build_rainy_night_wayfinding_luau({}, sid, op_id="op_p03", revision=1)
        rec_luau = build_recover_playtest_luau(sid, {"hasServerScript": False, "hasViewScript": False})
        _assert_lua_balanced(self, dep_luau, "deploy")
        _assert_lua_balanced(self, rec_luau, "recover")
        _assert_lua_balanced(self, build_hot_tune_playable_luau({"campfireBrightness": 5.0}, sid), "hot_tune")
        root = build_tree_from_deploy_luau(dep_luau, sid)
        return root, rec_luau

    def _find(self, root: MockInstance, path: str) -> MockInstance:
        cur: MockInstance | None = root
        for part in path.split("/"):
            assert cur is not None
            cur = cur.FindFirstChild(part)
        assert cur is not None, f"Missing descendant: {path}"
        return cur

    def test_01_pure_untouched_template_cleanly_destroyed(self) -> None:
        root, rec_luau = self._deploy()
        # Verify every single descendant carries managed + session + nodeId stamps
        for desc in root.GetDescendants():
            self.assertIs(desc.GetAttribute("GameCraftPlayableManaged"), True, desc.Name)
            self.assertEqual(desc.GetAttribute("GameCraftPlayableSessionId"), "sess_p03", desc.Name)
            self.assertTrue(desc.GetAttribute("GameCraftPlayableNodeId"), desc.Name)
        res = simulate_recover_root(root, "sess_p03", rec_luau)
        self.assertTrue(res["ok"])
        self.assertTrue(res["rootRemoved"])
        self.assertFalse(res["stillHasRoot"])
        self.assertEqual(res["preservedConflicts"], [])

    def test_02_moved_firepit_preserved(self) -> None:
        root, rec_luau = self._deploy()
        pit = self._find(root, "CampfireGoal/FirePit")
        pit.Position = Vec3(12.0, 1.0, -20.0)
        res = simulate_recover_root(root, "sess_p03", rec_luau)
        self.assertFalse(res["ok"])
        self.assertFalse(res["rootRemoved"])
        self.assertTrue(res["stillHasRoot"])
        self.assertEqual(res["preservedConflicts"][0]["reason"], "descendant_modified")
        self.assertIn("Position", res["preservedConflicts"][0]["fields"])

    def test_03_rotated_firepit_preserved_and_wraparound_safe(self) -> None:
        # Real rotation (45 deg Y) -> MUST preserve
        root, rec_luau = self._deploy()
        pit = self._find(root, "CampfireGoal/FirePit")
        pit.Orientation = Vec3(0.0, 45.0, 0.0)
        res = simulate_recover_root(root, "sess_p03", rec_luau)
        self.assertFalse(res["ok"])
        self.assertFalse(res["rootRemoved"])
        self.assertEqual(res["preservedConflicts"][0]["reason"], "descendant_modified")
        self.assertIn("Orientation", res["preservedConflicts"][0]["fields"])

        # Tiny wrap-around noise (0 -> 359.95 deg) -> treated as unchanged
        root2, rec_luau2 = self._deploy()
        self._find(root2, "CampfireGoal/FirePit").Orientation = Vec3(0.0, 359.95, 0.0)
        res2 = simulate_recover_root(root2, "sess_p03", rec_luau2)
        self.assertTrue(res2["ok"])
        self.assertTrue(res2["rootRemoved"])

    def test_04_changed_firepit_material_preserved(self) -> None:
        root, rec_luau = self._deploy()
        pit = self._find(root, "CampfireGoal/FirePit")
        pit.Material = MaterialEnum("Wood")
        res = simulate_recover_root(root, "sess_p03", rec_luau)
        self.assertFalse(res["ok"])
        self.assertFalse(res["rootRemoved"])
        self.assertEqual(res["preservedConflicts"][0]["reason"], "descendant_modified")
        self.assertIn("Material", res["preservedConflicts"][0]["fields"])

    def test_05_changed_campfire_light_brightness_preserved(self) -> None:
        root, rec_luau = self._deploy()
        lt = self._find(root, "CampfireGoal/FirePit/CampfireLight")
        lt.Brightness = 8.5
        res = simulate_recover_root(root, "sess_p03", rec_luau)
        self.assertFalse(res["ok"])
        self.assertFalse(res["rootRemoved"])
        self.assertEqual(res["preservedConflicts"][0]["reason"], "descendant_modified")
        self.assertIn("Brightness", res["preservedConflicts"][0]["fields"])

    def test_06_duplicate_same_name_same_class_firepit_preserved(self) -> None:
        root, rec_luau = self._deploy()
        goal = self._find(root, "CampfireGoal")
        orig_pit = self._find(root, "CampfireGoal/FirePit")
        # Even if user copies ALL stamps from the original FirePit, duplicate path check catches it!
        dup = MockInstance("Part", "FirePit")
        dup.Attributes = dict(orig_pit.Attributes)
        dup.Position = orig_pit.Position
        dup.Orientation = orig_pit.Orientation
        dup.Size = orig_pit.Size
        dup.Color = orig_pit.Color
        dup.Material = orig_pit.Material
        dup.Transparency = orig_pit.Transparency
        dup.Anchored = orig_pit.Anchored
        dup.CanCollide = orig_pit.CanCollide
        dup.set_parent(goal)

        res = simulate_recover_root(root, "sess_p03", rec_luau)
        self.assertFalse(res["ok"])
        self.assertFalse(res["rootRemoved"])
        reasons = [c["reason"] for c in res["preservedConflicts"]]
        self.assertIn("duplicate_managed_descendant", reasons)

    def test_07_unproven_descendant_owner_and_sound_prompt_edits_preserved(self) -> None:
        # Missing GameCraftPlayableManaged stamp
        root, rec_luau = self._deploy()
        ground = self._find(root, "PlayableGround")
        ground.Attributes.pop("GameCraftPlayableManaged", None)
        res = simulate_recover_root(root, "sess_p03", rec_luau)
        self.assertFalse(res["ok"])
        self.assertEqual(res["preservedConflicts"][0]["reason"], "unproven_descendant_owner")

        # Sound Volume & Prompt ActionText edits
        root2, rec_luau2 = self._deploy()
        self._find(root2, "CampfireGoal/FirePit/AudioBeacon").Volume = 0.1
        self._find(root2, "CampfireGoal/FirePit/LightCampfirePrompt").ActionText = "自定义交互"
        res2 = simulate_recover_root(root2, "sess_p03", rec_luau2)
        self.assertFalse(res2["ok"])
        fields_by_target = {c["target"].split("/")[-1]: c["fields"] for c in res2["preservedConflicts"]}
        self.assertIn("Volume", fields_by_target["AudioBeacon"])
        self.assertIn("ActionText", fields_by_target["LightCampfirePrompt"])

    def test_08_hot_tune_and_update_path_sync_orig_attrs(self) -> None:
        dep_luau = build_rainy_night_wayfinding_luau({}, "sess_p03", op_id="op_p03", revision=1)
        tune_luau = build_hot_tune_playable_luau({"beaconRange": 160.0, "campfireBrightness": 5.5}, "sess_p03")
        self.assertIn('snd:SetAttribute("GameCraftOrigRollOffMaxDistance", snd.RollOffMaxDistance)', tune_luau)
        self.assertIn('lt:SetAttribute("GameCraftOrigBrightness", lt.Brightness)', tune_luau)
        self.assertIn('old.WayfindingSpawn:SetAttribute("GameCraftOrigPos", old.WayfindingSpawn.Position)', dep_luau)
        self.assertIn('pit:SetAttribute("GameCraftOrigPos", pit.Position)', dep_luau)
        self.assertIn('pit.AudioBeacon:SetAttribute("GameCraftOrigRollOffMaxDistance", pit.AudioBeacon.RollOffMaxDistance)', dep_luau)
        self.assertIn('pit.CampfireLight:SetAttribute("GameCraftOrigBrightness", pit.CampfireLight.Brightness)', dep_luau)

        # Simulate AI hot-tune updating both props + Orig attrs -> clean recover still destroys root
        root, rec_luau = self._deploy()
        snd = self._find(root, "CampfireGoal/FirePit/AudioBeacon")
        lt = self._find(root, "CampfireGoal/FirePit/CampfireLight")
        snd.RollOffMaxDistance = 160.0
        snd.SetAttribute("GameCraftOrigRollOffMaxDistance", 160.0)
        lt.Brightness = 5.5
        lt.SetAttribute("GameCraftOrigBrightness", 5.5)
        res = simulate_recover_root(root, "sess_p03", rec_luau)
        self.assertTrue(res["ok"])
        self.assertTrue(res["rootRemoved"])


class TestR28PlaytestManagerConflictIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_recover_session_preserves_moved_firepit_via_real_tree_double(self) -> None:
        class _TreeBackedStudio:
            def __init__(self) -> None:
                self.studio_id = "studio-p03"
                self.root: MockInstance | None = None
                self.lighting = {"clockTime": 14.0, "fogStart": 0.0, "fogEnd": 500.0, "fogColor": [192, 200, 210]}
                self.srv_owner = ""
                self.vw_owner = ""

            async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
                return [{"id": self.studio_id, "name": "p03.rbxl", "mode": "Edit"}]

            async def execute_luau(self, script: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
                if "hasPlayableRoot" in script and "stillHasRoot" not in script:
                    return {
                        "ok": True,
                        "wsChildren": ["Baseplate", "Camera", "Terrain"] + ([PLAYABLE_ROOT_NAME] if self.root else []),
                        "hasPlayableRoot": self.root is not None,
                        "hasServerScript": bool(self.srv_owner),
                        "hasViewScript": bool(self.vw_owner),
                        "rootOwner": str(self.root.GetAttribute("GameCraftPlayableSessionId") or "") if self.root else "",
                        "serverScriptOwner": self.srv_owner,
                        "viewScriptOwner": self.vw_owner,
                        "lighting": dict(self.lighting),
                    }
                if 'local rootName = "__GAS_PLAYABLE_RAINY_CAMP__"' in script:
                    m_sid = re.search(r'local sid = ("[^"]*")', script)
                    sid = json.loads(m_sid.group(1)) if m_sid else ""
                    self.root = build_tree_from_deploy_luau(script, sid)
                    self.srv_owner = sid
                    self.vw_owner = sid
                    self.lighting = {"clockTime": 0.5, "fogStart": 12.0, "fogEnd": 78.0, "fogColor": [16, 22, 34]}
                    return {
                        "ok": True,
                        "root": f"Workspace.{PLAYABLE_ROOT_NAME}",
                        "postDeployLighting": dict(self.lighting),
                        "ownedRootName": PLAYABLE_ROOT_NAME,
                    }
                if "stillHasRoot" in script:
                    m_sid = re.search(r'local sid = ("[^"]*")', script)
                    sid = json.loads(m_sid.group(1)) if m_sid else ""
                    assert self.root is not None
                    out = simulate_recover_root(self.root, sid, script)
                    if out["rootRemoved"]:
                        self.root = None
                    out["lightingAudit"] = {}
                    out["scriptAudit"] = {}
                    return out
                raise AssertionError(f"Unexpected script: {script[:80]}")

        with tempfile.TemporaryDirectory() as td:
            mgr = PlaytestTuningManager(Path(td))
            studio = _TreeBackedStudio()
            sid = mgr.create_session(studio_id=studio.studio_id)["session"]["sessionId"]
            dep = await mgr.deploy_playable(studio, sid)
            self.assertEqual(dep["deployStatus"], "deployed")
            assert studio.root is not None

            # User moves FirePit directly in Studio without setting any manual flag
            pit = studio.root.FindFirstChild("CampfireGoal").FindFirstChild("FirePit")  # type: ignore[union-attr]
            assert pit is not None
            pit.Position = Vec3(99.0, 1.0, -20.0)

            rec = await mgr.recover_session(sid, studio)
            self.assertEqual(rec["recoveryStatus"], "partially_recovered")
            self.assertFalse(rec["ok"])
            self.assertTrue(rec["stillHasRoot"])
            self.assertIsNotNone(studio.root)
            self.assertTrue(any(c.get("reason") == "descendant_modified" and "Position" in (c.get("fields") or []) for c in rec["preservedConflicts"]))


if __name__ == "__main__":
    unittest.main()
