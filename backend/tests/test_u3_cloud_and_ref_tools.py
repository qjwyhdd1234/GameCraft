"""Phase 3 Track E unit tests: cloud.* and reference.* read-only runtime tools."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from gas.agent.runtime import assets_cloud


def _write_fake_png(path: Path, width: int, height: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", width, height) + b"\x08\x02\x00\x00\x00"
    path.write_bytes(header + b"\x00" * 16)


class _DummyBridge:
    def __init__(self, *, results: list[dict] | None = None, fail_msg: str = "") -> None:
        self._results = results
        self._fail_msg = fail_msg
        self.calls: list[dict] = []

    async def search_asset(self, **kwargs):
        self.calls.append(dict(kwargs))
        if self._fail_msg:
            raise RuntimeError(self._fail_msg)
        return {"results": list(self._results or [])}

    async def open_cloud_invoke(self, **kwargs):
        return {"ok": True}


class TestAssetsCloudAndRefTools(unittest.TestCase):
    def test_contract_exports_and_readonly_guarantees(self) -> None:
        names = [name for name, _ in assets_cloud.TOOLS]
        self.assertEqual(names, ["cloud.capabilities", "cloud.search_assets", "reference.list"])
        self.assertEqual(set(names), set(assets_cloud.SCHEMAS.keys()))
        self.assertEqual(set(names), set(assets_cloud.DETAILED_SCHEMAS.keys()))
        self.assertEqual(set(names), set(assets_cloud.LABELS.keys()))
        self.assertEqual(set(names), set(assets_cloud.READS))
        self.assertEqual(assets_cloud.EFFECTS, {n: "read" for n in names})
        self.assertEqual(assets_cloud.ROBLOX_ONLY, frozenset({"cloud.search_assets"}))

    def test_cloud_capabilities_sanitizes_secrets(self) -> None:
        secret = "rbxa_SUPER_SECRET_TOKEN_123456789"
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"ROBLOX_OPEN_CLOUD_API_KEY": secret}, clear=False):
                res = asyncio.run(
                    assets_cloud.invoke(
                        None,
                        "cloud.capabilities",
                        {},
                        {
                            "engineKind": "roblox",
                            "cacheDir": tmp,
                            "allowStudio": True,
                            "studioBridge": _DummyBridge(),
                            "studioId": "st_1",
                        },
                    )
                )
        self.assertTrue(res["ok"])
        self.assertFalse(res["mutated"])
        self.assertTrue(res["data"]["credentialsConfigured"])
        self.assertTrue(res["data"]["hasApiKeyEnv"])
        self.assertTrue(res["data"]["mcpSearchAvailable"])
        self.assertTrue(res["data"]["limits"]["readOnly"])
        self.assertFalse(res["data"]["limits"]["purchasesAllowed"])
        self.assertFalse(res["data"]["limits"]["publishingAllowed"])
        self.assertNotIn(secret, repr(res))

    def test_cloud_search_assets_isolation_unconfigured_and_success(self) -> None:
        # Non-Roblox engines must be rejected
        for eng in ("web", "mini_wx", "mini_tt"):
            res = asyncio.run(
                assets_cloud.invoke(None, "cloud.search_assets", {"query": "tree"}, {"engineKind": eng})
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res["code"], "ENGINE_MISMATCH")
            self.assertFalse(res["mutated"])

        # Roblox without bridge -> structured OPEN_CLOUD_UNCONFIGURED
        res_unconf = asyncio.run(
            assets_cloud.invoke(None, "cloud.search_assets", {"query": "tree"}, {"engineKind": "roblox"})
        )
        self.assertFalse(res_unconf["ok"])
        self.assertEqual(res_unconf["code"], "OPEN_CLOUD_UNCONFIGURED")
        self.assertEqual(res_unconf["data"]["candidates"], [])

        # Roblox with mocked bridge -> read-only sanitized candidates
        bridge = _DummyBridge(
            results=[
                {
                    "assetId": "123456",
                    "name": "Pine Tree",
                    "assetType": "Model",
                    "creatorName": "Dev",
                    "secretField": "MUST_NOT_PASS",
                }
            ]
        )
        res_ok = asyncio.run(
            assets_cloud.invoke(
                None,
                "cloud.search_assets",
                {"query": "pine", "assetType": "Model", "scope": "store", "maxResults": 5},
                {"engineKind": "roblox", "allowStudio": True, "studioBridge": bridge, "studioId": "st_1"},
            )
        )
        self.assertTrue(res_ok["ok"])
        self.assertFalse(res_ok["mutated"])
        self.assertFalse(res_ok["data"]["uploadsPerformed"])
        self.assertEqual(res_ok["data"]["count"], 1)
        self.assertEqual(res_ok["data"]["results"][0]["assetId"], "123456")
        self.assertNotIn("secretField", res_ok["data"]["results"][0])
        self.assertEqual(len(bridge.calls), 1)

        # Bridge error containing secret token must be scrubbed
        bad_bridge = _DummyBridge(fail_msg="Unauthorized: Bearer rbxa_LEAKED_XYZ_9999")
        res_err = asyncio.run(
            assets_cloud.invoke(
                None,
                "cloud.search_assets",
                {"query": "pine"},
                {"engineKind": "roblox", "allowStudio": True, "studioBridge": bad_bridge},
            )
        )
        self.assertFalse(res_err["ok"])
        self.assertEqual(res_err["code"], "OPEN_CLOUD_UNCONFIGURED")
        self.assertNotIn("rbxa_LEAKED_XYZ_9999", res_err["error"])

    def test_reference_list_scans_project_and_blocks_traversal_and_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as outer:
            outer_path = Path(outer)
            proj = outer_path / "proj"
            secret_dir = outer_path / "secret"
            proj.mkdir()
            secret_dir.mkdir()
            _write_fake_png(proj / "assets" / "concepts" / "hero.png", 1024, 512)
            _write_fake_png(proj / "textures" / "wood.png", 256, 256)
            _write_fake_png(proj / "refs" / "mood.png", 800, 600)
            _write_fake_png(secret_dir / "outside.png", 100, 100)
            (proj / "notes.txt").write_text("ignored", encoding="utf-8")

            # Attempt symlink pointing outside project root (if OS allows)
            link_path = proj / "refs" / "escape.png"
            symlink_created = False
            try:
                os.symlink(secret_dir / "outside.png", link_path)
                symlink_created = True
            except OSError:
                pass

            res = asyncio.run(
                assets_cloud.invoke(
                    None,
                    "reference.list",
                    {"limit": 10},
                    {"projectId": "p1", "projectRoot": str(proj)},
                )
            )
            self.assertTrue(res["ok"])
            self.assertFalse(res["mutated"])
            rels = [item["relPath"] for item in res["data"]["items"]]
            self.assertEqual(
                rels,
                ["assets/concepts/hero.png", "refs/mood.png", "textures/wood.png"],
            )
            hero = res["data"]["items"][0]
            self.assertEqual(hero["width"], 1024)
            self.assertEqual(hero["height"], 512)
            self.assertEqual(hero["sourceTag"], "concept_art")
            self.assertNotIn("base64", repr(res["data"]).lower())
            self.assertNotIn(str(proj), repr(res["data"]["items"]))
            if symlink_created:
                self.assertGreaterEqual(res["data"]["skippedOutOfRootSymlinks"], 1)

            # Reject path traversal and absolute paths
            for bad_sub in ("../secret", "refs/../../secret", str(secret_dir)):
                res_bad = asyncio.run(
                    assets_cloud.invoke(
                        None,
                        "reference.list",
                        {"subdir": bad_sub},
                        {"projectId": "p1", "projectRoot": str(proj)},
                    )
                )
                self.assertFalse(res_bad["ok"], bad_sub)
                self.assertEqual(res_bad["code"], "PATH_TRAVERSAL_DENIED", bad_sub)

    def test_cloud_search_assets_disabled_when_allow_studio_false(self) -> None:
        from gas.agent.runtime import authz, tools as rtools

        self.assertEqual(rtools.READS, authz.READS)
        bridge = _DummyBridge(results=[{"assetId": "1", "name": "Fence"}])
        ctx = {
            "projectId": "p1",
            "engineKind": "roblox",
            "mode": "agent",
            "allowStudio": False,
            "studioBridge": bridge,
        }
        cat = {e["name"]: e for e in rtools.catalog(ctx, include_unavailable=True)}
        self.assertIn("cloud.search_assets", cat)
        self.assertFalse(cat["cloud.search_assets"]["available"])
        self.assertEqual(cat["cloud.search_assets"]["reason"], "studio_disabled")
        self.assertTrue(cat["cloud.capabilities"]["available"])

        reg = rtools.registry(ctx)
        self.assertNotIn("cloud.search_assets", reg)
        self.assertIn("cloud.capabilities", reg)

        snap = rtools.runtime_capabilities_snapshot(ctx, include_unavailable=True)
        self.assertFalse(snap["allowStudio"])
        snap_tools = {t["name"]: t for t in snap["tools"]}
        self.assertFalse(snap_tools["cloud.search_assets"]["available"])
        self.assertEqual(snap_tools["cloud.search_assets"]["reason"], "studio_disabled")

        verdict = authz.authorize_operation(ctx, "cloud.search_assets", {"query": "fence"})
        self.assertFalse(verdict["allowed"])
        self.assertEqual(verdict["code"], "studio_disabled")

        res_search = asyncio.run(assets_cloud.invoke(None, "cloud.search_assets", {"query": "fence"}, ctx))
        self.assertFalse(res_search["ok"])
        self.assertEqual(res_search["code"], "STUDIO_DISABLED")
        self.assertEqual(bridge.calls, [])

        res_caps = asyncio.run(assets_cloud.invoke(None, "cloud.capabilities", {}, ctx))
        self.assertTrue(res_caps["ok"])
        self.assertEqual(res_caps["data"]["reasonCode"], "STUDIO_DISABLED")
        self.assertFalse(res_caps["data"]["mcpSearchAvailable"])


if __name__ == "__main__":
    unittest.main()
