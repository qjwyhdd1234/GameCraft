"""End-to-end deferred domain registration, authz, secret scrubbing, and host-owned undo for mcp/progress/sfx/exec."""

from __future__ import annotations

import json
import sys
import unittest

from gas.agent.runtime import (
    authz,
    contracts,
    mcp_bridge,
    native_tool_schema,
    progress_tools,
    sfx2d,
    tools,
    turn_context,
    workspace_exec,
)
from gas.agent.runtime.provider_contracts import strip_sensitive_payload
from test_integration_native_boundaries import RuntimeFixture


class DeferredDomainsRouting(unittest.TestCase):
    def test_zero_core_bloat_and_strict_authorization_across_modes(self) -> None:
        self.assertEqual(tools.READS, authz.READS)
        for kind in ("roblox", "web", "mini_wx", "mini_tt"):
            ctx = dict(engineKind=kind, mode="agent", projectId="p", allowStudio=(kind == "roblox"), studioId="s1" if kind == "roblox" else "")
            core_defs = native_tool_schema.build_catalog_tool_definitions(ctx)
            # Wiring 4 new deferred domains must keep default native core <= 18 tools!
            self.assertLessEqual(len(core_defs), 18, (kind, len(core_defs)))
            core_names = {d["name"] for d in core_defs}
            for prefix in ("mcp.", "progress.", "sfx.", "exec."):
                self.assertFalse(any(n.startswith(prefix) for n in core_names), f"{prefix} leaked into core!")

            # Never expose private undo handlers
            all_names = {e["name"] for e in tools.catalog(ctx, include_unavailable=True)}
            self.assertNotIn("progress.undo", all_names)
            self.assertNotIn("sfx.undo", all_names)

            # Domain index exposes all 4 deferred domains cleanly
            idx = turn_context.domain_index(set(tools.registry(ctx)), native=True)
            for dom in ("mcp=", "progress=", "sfx=", "exec="):
                self.assertIn(dom, idx)

            # Read-only / preview / worker modes block all new mutating tools
            for flags in ({"mode": "ask"}, {"previewOnly": True}, {"worker": True}):
                c2 = {**ctx, **flags}
                reg = set(tools.registry(c2))
                for write_tool in ("mcp.call", "progress.plan", "progress.update", "sfx.generate", "exec.run"):
                    self.assertNotIn(write_tool, reg, (kind, flags, write_tool))
                    self.assertFalse(authz.authorize_operation(c2, write_tool, {})["allowed"])

            # All labels and effects match
            for mod in (mcp_bridge, progress_tools, sfx2d, workspace_exec):
                for name, eff in mod.EFFECTS.items():
                    self.assertEqual(tools.LABELS[name], mod.LABELS[name])
                    self.assertEqual(authz.operation_effect(name), eff)
                    self.assertEqual(contracts.infer_operation_effect(name), eff)

        # Sensitive undo token redaction
        self.assertNotIn("progundo:", str(strip_sensitive_payload({"x": "progundo:secret"})))
        self.assertNotIn("sfxundo:", str(strip_sensitive_payload({"x": "sfxundo:secret"})))


class DeferredDomainsTransactions(RuntimeFixture, unittest.IsolatedAsyncioTestCase):
    async def test_progress_and_sfx_roundtrip_with_host_only_undo_and_exec_mcp_discovery(self) -> None:
        # 1) Discover all 4 domains via tools.describe(domain=...)
        for dom, expected_tool in (
            ("mcp", "mcp.servers"),
            ("progress", "progress.plan"),
            ("sfx", "sfx.generate"),
            ("exec", "exec.run"),
        ):
            desc = await self.call("tools.describe", domain=dom)
            self.assertTrue(desc.ok, (dom, desc))
            names = {t["name"] for t in (desc.data.get("tools") or [])}
            self.assertIn(expected_tool, names, (dom, names))
            self.assertFalse(any(n.endswith(".undo") for n in names))

        # 2) progress.plan -> progress.update -> operation.undo restores cleanly & never leaks progundo:
        plan = await self.call("progress.plan", **progress_tools.DETAILED_SCHEMAS["progress.plan"]["example"])
        self.assertTrue(plan.ok and plan.verified and plan.undoable, plan)
        self.assertNotIn("progundo:", json.dumps(plan.to_model_payload()))
        row_plan = self.op("progress.plan")
        self.assertTrue(json.loads(row_plan["result"])["undoToken"].startswith("progundo:"))

        # Direct call to host-private progress.undo rejected
        priv_p = await self.call("progress.undo", undoToken=json.loads(row_plan["result"])["undoToken"])
        self.assertFalse(priv_p.ok)

        un_p = await self.call("operation.undo", scope="operation", operationId=row_plan["id"])
        self.assertTrue(un_p.ok and un_p.verified, un_p)
        self.assertEqual(self.op("progress.plan")["state"], "undone")
        self.assertFalse((self.root / ".gamecraft" / "progress_ledger.json").exists())

        # 3) sfx.generate -> operation.undo removes generated wavs & never leaks sfxundo:
        sfx_res = await self.call("sfx.generate", **sfx2d.DETAILED_SCHEMAS["sfx.generate"]["example"])
        self.assertTrue(sfx_res.ok and sfx_res.verified and sfx_res.undoable, sfx_res)
        self.assertNotIn("sfxundo:", json.dumps(sfx_res.to_model_payload()))
        wav_file = self.root / sfx_res.data["wavPaths"][0]
        self.assertTrue(wav_file.is_file())
        row_sfx = self.op("sfx.generate")
        self.assertTrue(json.loads(row_sfx["result"])["undoToken"].startswith("sfxundo:"))
        un_sfx = await self.call("operation.undo", scope="operation", operationId=row_sfx["id"])
        self.assertTrue(un_sfx.ok and un_sfx.verified, un_sfx)
        self.assertFalse(wav_file.exists())

        # 4) exec.capabilities & allowlisted read-only python -m json.tool via ToolBridge
        (self.root / "cfg.json").write_text('{"ok": true}\n', encoding="utf-8")
        ecap = await self.call("exec.capabilities")
        self.assertTrue(ecap.ok, ecap)
        erun = await self.call("exec.run", argv=[sys.executable, "-m", "json.tool", "cfg.json"])
        self.assertTrue(erun.ok and erun.verified, erun)
        self.assertFalse(erun.undoable)

        # 5) mcp.servers empty project returns honest 0 count
        msrv = await self.call("mcp.servers")
        self.assertTrue(msrv.ok and msrv.data["count"] == 0, msrv)


if __name__ == "__main__":
    unittest.main()
