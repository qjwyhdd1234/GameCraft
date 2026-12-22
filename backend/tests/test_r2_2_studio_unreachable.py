"""R2.2 regression tests for Bug #1: unreachable Studio detection & reachability helper.

Covers:
- execute_luau returns ok=False + errorCode='studio_unreachable' when StudioMCP returns
  network/DMN_ID_EDIT/Target-is-not-reachable failure text even with isError=False.
- execute_luau returns ok=False + errorCode='luau_parse_error' on AssistantBridge parse failure.
- execute_luau preserves ok=True on normal JSON / plain text outputs (no false positives when
  a normal sentence mentions words inside a JSON payload value).
- is_studio_reachable returns False for ghost entries ({id, name: None, responsive: False},
  Unavailable mode, Place is not open) and True for valid open Edit/Play entries.
- resolve_studio_id skips ghost entries and refuses to bind when only dead entries remain.
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from mcp.types import TextContent

from gas.engines.studio_bridge import StudioBridge, is_studio_reachable


def _mcp_text(text: str, *, is_error: bool = False) -> SimpleNamespace:
    return SimpleNamespace(content=[TextContent(type="text", text=text)], isError=is_error)


class TestR22StudioUnreachable(unittest.IsolatedAsyncioTestCase):
    async def test_execute_luau_detects_unreachable_without_is_error(self) -> None:
        msg = "Network action ExecuteLuau.loadCode sent to DMN_ID_EDIT failed - Target is not reachable"
        bridge = StudioBridge()

        async def fake_list_studios(*args, **kwargs):
            return [{"id": "s1", "name": "未命名的体验", "mode": "Edit", "responsive": True}]

        async def fake_call_raw(tool_name, args, timeout=45.0):
            return _mcp_text(msg, is_error=False)

        bridge.list_studios = fake_list_studios  # type: ignore[method-assign]
        bridge.call_raw = fake_call_raw  # type: ignore[method-assign]

        res = await bridge.execute_luau("return 'hi'")
        self.assertIsInstance(res, dict)
        self.assertFalse(res["ok"])
        self.assertEqual(res["errorCode"], "studio_unreachable")
        self.assertIn("Target is not reachable", res["result"])

    async def test_execute_luau_detects_unreachable_wrapped_dict_and_parse_failure(self) -> None:
        bridge = StudioBridge()

        async def fake_list_studios(*args, **kwargs):
            return [{"id": "s1", "name": "Baseplate", "mode": "Edit"}]

        bridge.list_studios = fake_list_studios  # type: ignore[method-assign]

        async def fake_wrapped(tool_name, args, timeout=45.0):
            return _mcp_text('{"output": "Network action ExecuteLuau.loadCode sent to DMN_ID_EDIT failed"}', is_error=False)

        bridge.call_raw = fake_wrapped  # type: ignore[method-assign]
        res = await bridge.execute_luau("return 1")
        self.assertIsInstance(res, dict)
        self.assertFalse(res["ok"])
        self.assertEqual(res["errorCode"], "studio_unreachable")

        async def fake_parse_err(tool_name, args, timeout=45.0):
            return _mcp_text("AssistantBridge/RunCodeAsync: Failed to parse command code", is_error=False)

        bridge.call_raw = fake_parse_err  # type: ignore[method-assign]
        res2 = await bridge.execute_luau("bad(")
        self.assertIsInstance(res2, dict)
        self.assertFalse(res2["ok"])
        self.assertEqual(res2["errorCode"], "luau_parse_error")

    async def test_execute_luau_preserves_normal_json_and_text(self) -> None:
        bridge = StudioBridge()

        async def fake_list_studios(*args, **kwargs):
            return [{"id": "s1", "name": "Baseplate", "mode": "Edit", "responsive": True}]

        async def fake_ok_json(tool_name, args, timeout=45.0):
            return _mcp_text('{"ok": true, "note": "user wrote Target is not reachable in chat"}', is_error=False)

        bridge.list_studios = fake_list_studios  # type: ignore[method-assign]
        bridge.call_raw = fake_ok_json  # type: ignore[method-assign]

        res = await bridge.execute_luau("return '{}'")
        self.assertIsInstance(res, dict)
        self.assertTrue(res["ok"])

        async def fake_ok_text(tool_name, args, timeout=45.0):
            return _mcp_text("ok: placed 2 houses", is_error=False)

        bridge.call_raw = fake_ok_text  # type: ignore[method-assign]
        res2 = await bridge.execute_luau("print('ok')")
        self.assertEqual(res2, "ok: placed 2 houses")

    def test_is_studio_reachable_matrix(self) -> None:
        self.assertFalse(is_studio_reachable(None))
        self.assertFalse(is_studio_reachable({}))
        self.assertFalse(is_studio_reachable({"id": "cec753c3", "name": None, "responsive": False}))
        self.assertFalse(is_studio_reachable({"id": "s1", "name": "Place", "responsive": False, "mode": "Edit"}))
        self.assertFalse(is_studio_reachable({"id": "s1", "name": None, "mode": "Edit"}))
        self.assertFalse(is_studio_reachable({"id": "s1", "name": "Place", "mode": "Unavailable"}))
        self.assertFalse(is_studio_reachable({"id": "s1", "name": "Place", "state": "Place is not open"}))
        self.assertFalse(is_studio_reachable({"id": "s1", "name": "Place", "mode": "Disconnected"}))

        self.assertTrue(is_studio_reachable({"id": "s1", "name": "Baseplate", "mode": "Edit"}))
        self.assertTrue(is_studio_reachable({"id": "s1", "name": "未命名的体验", "mode": "Edit", "responsive": True}))
        self.assertTrue(is_studio_reachable({"id": "s1", "placeId": 122027214914075, "mode": "Edit"}))
        self.assertTrue(is_studio_reachable({"id": "s1", "file": "test.rbxl", "mode": "Edit", "responsive": True}))

    async def test_resolve_studio_id_skips_ghost_entries(self) -> None:
        bridge = StudioBridge()

        async def only_ghost(*args, **kwargs):
            return [{"id": "dead", "name": None, "responsive": False}]

        bridge.list_studios = only_ghost  # type: ignore[method-assign]
        with self.assertRaises(RuntimeError):
            await bridge.resolve_studio_id()

        async def ghost_and_live(*args, **kwargs):
            return [
                {"id": "dead", "name": None, "responsive": False},
                {"id": "live", "name": "Baseplate", "mode": "Edit", "responsive": True},
            ]

        bridge.list_studios = ghost_and_live  # type: ignore[method-assign]
        sid, meta = await bridge.resolve_studio_id()
        self.assertEqual(sid, "live")
        self.assertEqual(meta["name"], "Baseplate")


if __name__ == "__main__":
    unittest.main()
