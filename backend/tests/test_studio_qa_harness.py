"""Unit tests for GC7 hardened safe Roblox Studio QA harness (P0-QA)."""

from __future__ import annotations

import asyncio
import json
import re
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
    """Enforces the exact same (runId, itemId, debugId) triple & bottom-up logic as Lua."""

    def __init__(
        self,
        initial_containers: list[_FakeInstance] | None = None,
        *,
        return_empty_container_dbg: bool = False,
    ) -> None:
        self.containers: list[_FakeInstance] = list(initial_containers or [])
        self.executed_scripts: list[str] = []
        self._return_empty_container_dbg = return_empty_container_dbg
        self._seq = 1

    def _next_dbg(self, prefix: str = "dbg") -> str:
        self._seq += 1
        return f"{prefix}_{self._seq}"

    async def execute_luau(self, script: str, studio_id: str | None = None, timeout: float = 20.0):
        self.executed_scripts.append(script)

        # Create container path
        if "Instance.new('Folder')" in script:
            name = json.loads(re.search(r"local targetName = (\"[^\"]+\")", script).group(1))
            run_id = json.loads(
                re.search(r"folder:SetAttribute\(\"GC_QARunId\", (\"[^\"]+\")\)", script).group(1)
            )
            for existing in self.containers:
                if not existing.destroyed and existing.name == name:
                    return {"ok": False, "code": "CONTAINER_COLLISION", "name": name}
            if self._return_empty_container_dbg:
                return {"ok": True, "containerName": name, "debugId": "", "runId": run_id}
            dbg = self._next_dbg("folder")
            folder = _FakeInstance(
                name,
                "Folder",
                dbg,
                attrs={ATTR_RUN_ID: run_id, ATTR_ITEM_ID: "container"},
            )
            self.containers.append(folder)
            return {"ok": True, "containerName": name, "debugId": dbg, "runId": run_id}

        # Cleanup path (exact triple verification + bottom-up ancestor protection)
        if "humanChildrenPreserved" in script:
            name = json.loads(re.search(r"local targetName = (\"[^\"]+\")", script).group(1))
            run_id = json.loads(re.search(r"local runId = (\"[^\"]+\")", script).group(1))
            exp_dbg = json.loads(re.search(r"local expectedContainerDbg = (\"[^\"]*\")", script).group(1))
            pairs_raw = json.loads(
                json.loads(re.search(r"allowedPairs = HttpService:JSONDecode\((\".*?\")\)", script).group(1))
            )
            allowed_pairs: set[tuple[str, str]] = set()
            for p in pairs_raw:
                pi = str(p.get("itemId") or "")
                pd = str(p.get("debugId") or "")
                if pi and pd:
                    allowed_pairs.add((pi, pd))

            if not exp_dbg:
                return {
                    "ok": False,
                    "code": "MISSING_CONTAINER_DEBUG_ID",
                    "containerFound": False,
                    "containerDestroyed": False,
                    "destroyedItems": [],
                    "humanChildrenPreserved": [],
                    "uncleanedItems": [],
                    "skippedForeignContainers": [],
                }

            skipped_foreign = []
            matched = []
            for c in self.containers:
                if c.destroyed or c.name != name:
                    continue
                if c.attrs.get(ATTR_RUN_ID) == run_id and c.debug_id and c.debug_id == exp_dbg:
                    matched.append(c)
                else:
                    skipped_foreign.append({"name": c.name, "debugId": c.debug_id})

            if len(matched) != 1:
                return {
                    "ok": len(matched) == 0,
                    "code": "AMBIGUOUS_CONTAINER" if len(matched) > 1 else None,
                    "containerFound": len(matched) > 0,
                    "containerDestroyed": False,
                    "destroyedItems": [],
                    "humanChildrenPreserved": [],
                    "uncleanedItems": [],
                    "skippedForeignContainers": skipped_foreign,
                }

            target = matched[0]
            desc = target.descendants()
            dbg_counts: dict[str, int] = {}
            for inst in desc:
                did = str(inst.debug_id or "")
                if did:
                    dbg_counts[did] = dbg_counts.get(did, 0) + 1

            # Build parent map for bottom-up ancestor protection
            parent_map: dict[int, _FakeInstance] = {}

            def _map_parents(node: _FakeInstance) -> None:
                for ch in node.children:
                    if not ch.destroyed:
                        parent_map[id(ch)] = node
                        _map_parents(ch)

            _map_parents(target)

            preserved = []
            protected_ids: set[int] = set()
            to_destroy = []
            for inst in desc:
                i_run = inst.attrs.get(ATTR_RUN_ID)
                i_item = inst.attrs.get(ATTR_ITEM_ID)
                i_item_str = i_item if isinstance(i_item, str) else ""
                i_dbg = str(inst.debug_id or "")
                owned = (
                    isinstance(i_run, str)
                    and i_run == run_id
                    and bool(i_item_str)
                    and bool(i_dbg)
                    and dbg_counts.get(i_dbg, 0) == 1
                    and (i_item_str, i_dbg) in allowed_pairs
                )
                if owned:
                    to_destroy.append(inst)
                else:
                    protected_ids.add(id(inst))
                    anc = parent_map.get(id(inst))
                    while anc is not None and anc is not target:
                        protected_ids.add(id(anc))
                        anc = parent_map.get(id(anc))
                    preserved.append(
                        {"name": inst.name, "className": inst.class_name, "debugId": i_dbg, "itemId": i_item_str}
                    )

            uncleaned = list(preserved)
            destroyed = []
            for inst in reversed(to_destroy):
                if id(inst) in protected_ids:
                    uncleaned.append(
                        {
                            "name": inst.name,
                            "itemId": str(inst.attrs.get(ATTR_ITEM_ID) or ""),
                            "debugId": str(inst.debug_id or ""),
                            "reason": "has_protected_descendant",
                        }
                    )
                else:
                    inst.destroyed = True
                    destroyed.append(
                        {
                            "name": inst.name,
                            "itemId": str(inst.attrs.get(ATTR_ITEM_ID) or ""),
                            "debugId": str(inst.debug_id or ""),
                        }
                    )

            def _prune(node: _FakeInstance) -> None:
                node.children = [ch for ch in node.children if not ch.destroyed]
                for ch in node.children:
                    _prune(ch)

            _prune(target)
            container_destroyed = False
            if not preserved and not uncleaned and not target.children:
                target.destroyed = True
                container_destroyed = True

            return {
                "ok": len(uncleaned) == 0,
                "containerFound": True,
                "containerDestroyed": container_destroyed,
                "destroyedItems": destroyed,
                "humanChildrenPreserved": preserved,
                "uncleanedItems": uncleaned,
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
        self.assertEqual(resolve_safe_qa_studio([other, good])["studioId"], "st_qa")
        with self.assertRaisesRegex(QAStudioError, "CLOUD_OR_UNKNOWN"):
            resolve_safe_qa_studio([dict(good, persistedToCloud=True)])
        with self.assertRaisesRegex(QAStudioError, "CLOUD_OR_UNKNOWN"):
            resolve_safe_qa_studio([{k: v for k, v in good.items() if k != "persistedToCloud"}])
        with self.assertRaisesRegex(QAStudioError, "NOT_EDIT"):
            resolve_safe_qa_studio([dict(good, mode="Play")])
        with self.assertRaisesRegex(QAStudioError, "NOT_FOUND"):
            resolve_safe_qa_studio([other])
        with self.assertRaisesRegex(QAStudioError, "AMBIGUOUS"):
            resolve_safe_qa_studio([good, dict(good, studioId="st_qa_2")])

    def test_setup_rejects_empty_container_debug_id(self) -> None:
        bridge = _MockStudioBridge(return_empty_container_dbg=True)
        sb = IsolatedStudioSandbox(bridge, "st_qa", run_id="nodbg01")
        with self.assertRaisesRegex(QAStudioError, "MISSING_CONTAINER_HANDLE"):
            asyncio.run(sb.setup())
        report = asyncio.run(sb.cleanup())
        self.assertFalse(report["ok"])
        self.assertEqual(report["code"], "MISSING_CONTAINER_DEBUG_ID")
        self.assertFalse(report["containerDestroyed"])

    def test_exact_triple_destroys_original_and_preserves_unregistered_copy(self) -> None:
        bridge = _MockStudioBridge()
        sb = IsolatedStudioSandbox(bridge, "st_qa", run_id="copychk")
        asyncio.run(sb.setup())
        original = _FakeInstance(
            "Item",
            "Part",
            "old",
            attrs={ATTR_RUN_ID: sb.run_id, ATTR_ITEM_ID: "fixture"},
        )
        duplicate = _FakeInstance(
            "Item",
            "Part",
            "new",
            attrs={ATTR_RUN_ID: sb.run_id, ATTR_ITEM_ID: "fixture"},
        )
        bridge.containers[0].children.extend([original, duplicate])
        sb.register_created_item(item_id="fixture", debug_id="old", name="Item")

        report = asyncio.run(sb.cleanup())
        self.assertTrue(original.destroyed)
        self.assertFalse(duplicate.destroyed)
        self.assertFalse(report["containerDestroyed"])
        self.assertEqual(report["destroyedCount"], 1)
        self.assertEqual(len(report["humanChildrenPreserved"]), 1)
        self.assertEqual(report["humanChildrenPreserved"][0]["debugId"], "new")

    def test_swapped_attributes_and_empty_or_duplicate_handles_preserved(self) -> None:
        bridge = _MockStudioBridge()
        sb = IsolatedStudioSandbox(bridge, "st_qa", run_id="swap01")
        asyncio.run(sb.setup())
        swap_a = _FakeInstance("A", "Part", "dbg_b", attrs={ATTR_RUN_ID: "swap01", ATTR_ITEM_ID: "item_a"})
        swap_b = _FakeInstance("B", "Part", "dbg_a", attrs={ATTR_RUN_ID: "swap01", ATTR_ITEM_ID: "item_b"})
        empty_h = _FakeInstance("E", "Part", "", attrs={ATTR_RUN_ID: "swap01", ATTR_ITEM_ID: "item_e"})
        dup_1 = _FakeInstance("D1", "Part", "dbg_dup", attrs={ATTR_RUN_ID: "swap01", ATTR_ITEM_ID: "item_d1"})
        dup_2 = _FakeInstance("D2", "Part", "dbg_dup", attrs={ATTR_RUN_ID: "swap01", ATTR_ITEM_ID: "item_d1"})
        bridge.containers[0].children.extend([swap_a, swap_b, empty_h, dup_1, dup_2])
        sb.register_created_item(item_id="item_a", debug_id="dbg_a", name="A")
        sb.register_created_item(item_id="item_b", debug_id="dbg_b", name="B")
        sb.register_created_item(item_id="item_e", debug_id="", name="E")
        sb.register_created_item(item_id="item_d1", debug_id="dbg_dup", name="D1")

        report = asyncio.run(sb.cleanup())
        self.assertFalse(report["ok"])
        for inst in (swap_a, swap_b, empty_h, dup_1, dup_2):
            self.assertFalse(inst.destroyed, inst.name)
        self.assertFalse(report["containerDestroyed"])
        self.assertEqual(len(report["humanChildrenPreserved"]), 5)

    def test_unregistered_child_preserves_owned_parent_model_and_container(self) -> None:
        bridge = _MockStudioBridge()
        sb = IsolatedStudioSandbox(bridge, "st_qa", run_id="nest01")
        asyncio.run(sb.setup())
        human_child = _FakeInstance("UserDecal", "Part", "human_sub", attrs={})
        parent_model = _FakeInstance(
            "QA_Building",
            "Model",
            "owned_m",
            attrs={ATTR_RUN_ID: "nest01", ATTR_ITEM_ID: "bldg_left"},
            children=[human_child],
        )
        sibling_clean = _FakeInstance(
            "QA_Building",
            "Model",
            "owned_clean",
            attrs={ATTR_RUN_ID: "nest01", ATTR_ITEM_ID: "bldg_right"},
        )
        bridge.containers[0].children.extend([parent_model, sibling_clean])
        sb.register_created_item(item_id="bldg_left", debug_id="owned_m", name="QA_Building")
        sb.register_created_item(item_id="bldg_right", debug_id="owned_clean", name="QA_Building")

        report = asyncio.run(sb.cleanup())
        self.assertFalse(report["ok"])
        self.assertTrue(sibling_clean.destroyed)
        self.assertFalse(human_child.destroyed)
        self.assertFalse(parent_model.destroyed)
        self.assertFalse(bridge.containers[0].destroyed)
        self.assertFalse(report["containerDestroyed"])
        self.assertTrue(any(u.get("reason") == "has_protected_descendant" for u in report["uncleanedItems"]))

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
        self.assertTrue(sb._last_cleanup["ok"])
        self.assertFalse(preexisting.destroyed)
        self.assertTrue(b1.destroyed)
        self.assertTrue(b2.destroyed)
        self.assertTrue(container.destroyed)
        self.assertTrue(sb._last_cleanup["containerDestroyed"])
        self.assertEqual(sb._last_cleanup["destroyedCount"], 2)
        self.assertEqual(sb._last_cleanup["humanChildrenPreserved"], [])


if __name__ == "__main__":
    unittest.main()
