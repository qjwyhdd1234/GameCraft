"""Unit tests for safe Roblox Studio QA harness (P0-QA)."""

from __future__ import annotations

import asyncio
import unittest

from tests.studio_qa_harness import (
    ATTR_ITEM_ID,
    ATTR_RUN_ID,
    DEFAULT_QA_PLACE_FILE,
    IsolatedStudioSandbox,
    QAStudioError,
    resolve_safe_qa_studio,
)


class _FakeInstance:
    def __init__(
        self,
        name: str,
        class_name: str,
        debug_id: str,
        *,
        attrs: dict[str, object] | None = None,
        children: list["_FakeInstance"] | None = None,
    ) -> None:
        self.name = name
        self.class_name = class_name
        self.debug_id = debug_id
        self.attrs: dict[str, object] = dict(attrs or {})
        self.children: list[_FakeInstance] = list(children or [])
        self.destroyed = False

    def descendants(self) -> list["_FakeInstance"]:
        out: list[_FakeInstance] = []
        for ch in self.children:
            if not ch.destroyed:
                out.append(ch)
                out.extend(ch.descendants())
        return out


class _MockStudioBridge:
    """Simulates container creation and ownership-verified cleanup against fake instances."""

    def __init__(self, initial_containers: list[_FakeInstance] | None = None) -> None:
        self.containers: list[_FakeInstance] = list(initial_containers or [])
        self.executed_scripts: list[str] = []
        self._seq = 1

    def _next_dbg(self, prefix: str = "dbg") -> str:
        self._seq += 1
        return f"{prefix}_{self._seq}"

    async def execute_luau(self, script: str, studio_id: str | None = None, timeout: float = 20.0):
        import json
        import re

        self.executed_scripts.append(script)

        # Create container path
        if "Instance.new('Folder')" in script:
            name = json.loads(re.search(r"local targetName = (\"[^\"]+\")", script).group(1))
            run_id = json.loads(re.search(r"folder:SetAttribute\(\"GC_QARunId\", (\"[^\"]+\")\)", script).group(1))
            for existing in self.containers:
                if not existing.destroyed and existing.name == name:
                    return {"ok": False, "code": "CONTAINER_COLLISION", "name": name}
            dbg = self._next_dbg("folder")
            folder = _FakeInstance(
                name,
                "Folder",
                dbg,
                attrs={ATTR_RUN_ID: run_id, ATTR_ITEM_ID: "container"},
            )
            self.containers.append(folder)
            return {"ok": True, "containerName": name, "debugId": dbg, "runId": run_id}

        # Cleanup path
        if "humanChildrenPreserved" in script:
            name = json.loads(re.search(r"local targetName = (\"[^\"]+\")", script).group(1))
            run_id = json.loads(re.search(r"local runId = (\"[^\"]+\")", script).group(1))
            exp_dbg = json.loads(re.search(r"local expectedContainerDbg = (\"[^\"]*\")", script).group(1))
            item_ids = set(json.loads(json.loads(re.search(r"HttpService:JSONDecode\((\".*?\")\)", script).group(1))))
            dbg_matches = re.findall(r"HttpService:JSONDecode\((\".*?\")\)", script)
            dbg_ids = set(json.loads(json.loads(dbg_matches[1])))

            skipped_foreign = []
            target = None
            for c in self.containers:
                if c.destroyed or c.name != name:
                    continue
                if c.attrs.get(ATTR_RUN_ID) == run_id and (not exp_dbg or c.debug_id == exp_dbg):
                    target = c
                else:
                    skipped_foreign.append({"name": c.name, "debugId": c.debug_id})

            if target is None:
                return {
                    "ok": True,
                    "containerFound": False,
                    "containerDestroyed": False,
                    "destroyedItems": [],
                    "humanChildrenPreserved": [],
                    "skippedForeignContainers": skipped_foreign,
                }

            preserved = []
            to_destroy = []
            for inst in target.descendants():
                i_run = inst.attrs.get(ATTR_RUN_ID)
                i_item = str(inst.attrs.get(ATTR_ITEM_ID) or "")
                owned = (i_run == run_id) and (i_item in item_ids or inst.debug_id in dbg_ids)
                if owned:
                    to_destroy.append(inst)
                else:
                    preserved.append(
                        {"name": inst.name, "className": inst.class_name, "debugId": inst.debug_id, "itemId": i_item}
                    )

            preserved_ids = {p["debugId"] for p in preserved}
            destroyed = []
            for inst in reversed(to_destroy):
                has_preserved_desc = any(d.debug_id in preserved_ids for d in inst.descendants())
                if not has_preserved_desc:
                    inst.destroyed = True
                    destroyed.append(
                        {"name": inst.name, "itemId": str(inst.attrs.get(ATTR_ITEM_ID) or ""), "debugId": inst.debug_id}
                    )

            # Prune destroyed children
            def _prune(node: _FakeInstance) -> None:
                node.children = [ch for ch in node.children if not ch.destroyed]
                for ch in node.children:
                    _prune(ch)

            _prune(target)
            container_destroyed = False
            if not preserved and not target.children:
                target.destroyed = True
                container_destroyed = True

            return {
                "ok": True,
                "containerFound": True,
                "containerDestroyed": container_destroyed,
                "destroyedItems": destroyed,
                "humanChildrenPreserved": preserved,
                "skippedForeignContainers": skipped_foreign,
            }

        raise AssertionError(f"Unexpected script: {script[:120]}")


class TestStudioQAHarness(unittest.TestCase):
    def test_resolve_safe_qa_studio_accepts_only_unique_local_edit(self) -> None:
        good = {
            "studioId": "st_qa",
            "filePath": f"C:/QA/{DEFAULT_QA_PLACE_FILE}",
            "mode": "Edit",
            "persistedToCloud": False,
        }
        other = {
            "studioId": "st_user",
            "filePath": "C:/Games/RealUserGame.rbxlx",
            "mode": "Edit",
            "persistedToCloud": False,
        }
        chosen = resolve_safe_qa_studio([other, good])
        self.assertEqual(chosen["studioId"], "st_qa")

        # Cloud-persisted rejected
        with self.assertRaisesRegex(QAStudioError, "CLOUD_OR_UNKNOWN"):
            resolve_safe_qa_studio([dict(good, persistedToCloud=True)])

        # Missing persistedToCloud rejected
        no_flag = {k: v for k, v in good.items() if k != "persistedToCloud"}
        with self.assertRaisesRegex(QAStudioError, "CLOUD_OR_UNKNOWN"):
            resolve_safe_qa_studio([no_flag])

        # Non-Edit mode rejected
        with self.assertRaisesRegex(QAStudioError, "NOT_EDIT"):
            resolve_safe_qa_studio([dict(good, mode="Play")])

        # Missing target rejected
        with self.assertRaisesRegex(QAStudioError, "NOT_FOUND"):
            resolve_safe_qa_studio([other])

        # Duplicate / ambiguous target rejected
        with self.assertRaisesRegex(QAStudioError, "AMBIGUOUS"):
            resolve_safe_qa_studio([good, dict(good, studioId="st_qa_2")])

    def test_sandbox_preserves_preexisting_same_name_container(self) -> None:
        preexisting = _FakeInstance(
            "GC_QA_Run_fixed123",
            "Folder",
            "foreign_1",
            attrs={"Note": "user_preexisting"},
        )
        bridge = _MockStudioBridge([preexisting])
        sb = IsolatedStudioSandbox(bridge, "st_qa", run_id="fixed123")
        with self.assertRaisesRegex(QAStudioError, "CONTAINER_COLLISION"):
            asyncio.run(sb.setup())
        report = asyncio.run(sb.cleanup())
        self.assertFalse(preexisting.destroyed)
        self.assertFalse(report["containerDestroyed"])
        self.assertEqual(len(report["skippedForeignContainers"]), 1)
        self.assertEqual(report["skippedForeignContainers"][0]["debugId"], "foreign_1")

    def test_sandbox_preserves_human_added_child_inside_container(self) -> None:
        bridge = _MockStudioBridge()
        sb = IsolatedStudioSandbox(bridge, "st_qa", run_id="runabc")
        asyncio.run(sb.setup())
        container = next(c for c in bridge.containers if c.name == sb.container_name)

        owned_bldg = _FakeInstance(
            "QA_Building",
            "Model",
            "owned_bldg_1",
            attrs={ATTR_RUN_ID: "runabc", ATTR_ITEM_ID: "bldg_left"},
        )
        human_note = _FakeInstance("UserManualProp", "Part", "human_99", attrs={})
        container.children.extend([owned_bldg, human_note])
        sb.register_created_item(item_id="bldg_left", debug_id="owned_bldg_1", name="QA_Building")

        report = asyncio.run(sb.cleanup())
        self.assertTrue(report["ok"])
        self.assertTrue(owned_bldg.destroyed)
        self.assertFalse(human_note.destroyed)
        self.assertFalse(container.destroyed)
        self.assertFalse(report["containerDestroyed"])
        self.assertEqual(report["destroyedCount"], 1)
        self.assertEqual(len(report["humanChildrenPreserved"]), 1)
        self.assertEqual(report["humanChildrenPreserved"][0]["name"], "UserManualProp")

    def test_sandbox_cleans_only_run_owned_manifest_items_completely(self) -> None:
        preexisting = _FakeInstance("GC_B75_MapEdit_Test", "Folder", "old_fixed", attrs={})
        bridge = _MockStudioBridge([preexisting])

        async def _run():
            async with IsolatedStudioSandbox(bridge, "st_qa", run_id="clean01") as sb:
                container = next(c for c in bridge.containers if c.name == sb.container_name)
                b1 = _FakeInstance(
                    "QA_Building",
                    "Model",
                    "b1",
                    attrs={ATTR_RUN_ID: "clean01", ATTR_ITEM_ID: "b1"},
                )
                b2 = _FakeInstance(
                    "QA_Building",
                    "Model",
                    "b2",
                    attrs={ATTR_RUN_ID: "clean01", ATTR_ITEM_ID: "b2"},
                )
                container.children.extend([b1, b2])
                sb.register_created_item(item_id="b1", debug_id="b1", name="QA_Building")
                sb.register_created_item(item_id="b2", debug_id="b2", name="QA_Building")
                return sb, container, b1, b2

        sb, container, b1, b2 = asyncio.run(_run())
        self.assertFalse(preexisting.destroyed)
        self.assertTrue(b1.destroyed)
        self.assertTrue(b2.destroyed)
        self.assertTrue(container.destroyed)
        self.assertTrue(sb._last_cleanup["containerDestroyed"])
        self.assertEqual(sb._last_cleanup["destroyedCount"], 2)
        self.assertEqual(sb._last_cleanup["humanChildrenPreserved"], [])


if __name__ == "__main__":
    unittest.main()
