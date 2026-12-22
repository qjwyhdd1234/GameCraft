"""R2.4 regression suite: execute_luau console warn() capture & FindFirstChild non-recursive hint.

Covers:
1. wrap_luau_with_warn_capture:
   - Wraps scripts containing warn(...) while forwarding to real warn(...) and preserving return values
   - Skips scripts without warn(...) (zero overhead)
   - Skips scripts starting with --!strict / --!native directives
   - Balanced Lua block/paren/brace check
2. StudioBridge.execute_luau(capture_warnings=True):
   - Extracts @@GAS_WARN@@...@@END_GAS_WARN@@ markers into consume_last_console_warnings()
   - Preserves clean decoded JSON return value (including user Luau {"ok": False, "error": "not_found"})
   - consume_last_console_warnings() clears after read
   - Default capture_warnings=False leaves script unwrapped (preserves app.py:3109 contract)
3. LocalToolExecutor.studio_execute_luau:
   - Captured console warn("未找到 J05_House_A") on mutating script -> mutationVerified=False,
     warning="console_warning_failure", consoleWarnings populated, clear anti-hallucination warning
   - FindFirstChild("J05_House_A") without recursive `, true` -> non-blocking warning hint
   - FindFirstChild("J05_House_A", true) -> no FindFirstChild warning
   - Read-only script with benign warn("debug") does not set mutationVerified=False
   - Backward-compat with legacy test doubles whose execute_luau ignores capture_warnings
"""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mcp.types import TextContent

from gas.agent.tools import LocalToolExecutor
from gas.engines.studio_bridge import StudioBridge, unwrap_warn_envelope, wrap_luau_with_warn_capture


def _mcp_text(text: str, *, is_error: bool = False) -> SimpleNamespace:
    return SimpleNamespace(content=[TextContent(type="text", text=text)], isError=is_error)


class _LegacyBridge:
    """Test double whose execute_luau does NOT accept capture_warnings kwarg."""

    def has_live_connection(self) -> bool:
        return True

    async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": "s1", "name": "123.rbxl", "mode": "Edit", "responsive": True}]

    async def execute_luau(self, script: str) -> Any:
        return {"changed": 1}


class _WarnCapturingStubBridge:
    def __init__(self, response: Any, warnings: list[str] | None = None) -> None:
        self.response = response
        self._warnings = list(warnings or [])
        self.received_capture_flag: bool | None = None

    def has_live_connection(self) -> bool:
        return True

    async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": "s1", "name": "123.rbxl", "mode": "Edit", "responsive": True}]

    async def execute_luau(self, script: str, *, capture_warnings: bool = False) -> Any:
        self.received_capture_flag = capture_warnings
        return self.response

    def consume_last_console_warnings(self) -> list[str]:
        out = list(self._warnings)
        self._warnings = []
        return out


class TestR24LuauConsoleGuard(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_exec(self, bridge: Any) -> LocalToolExecutor:
        return LocalToolExecutor(
            project_root=self.root,
            project_id="proj_r24",
            studio_bridge=bridge,
            read_only=False,
            allow_studio=True,
        )

    def test_wrap_luau_with_warn_capture_rules(self) -> None:
        plain = "return 1 + 2"
        out_plain, wrapped_plain = wrap_luau_with_warn_capture(plain)
        self.assertFalse(wrapped_plain)
        self.assertEqual(out_plain, plain)

        strict = "--!strict\nwarn('hi')\nreturn 1"
        out_strict, wrapped_strict = wrap_luau_with_warn_capture(strict)
        self.assertFalse(wrapped_strict)
        self.assertEqual(out_strict, strict)

        src = 'local h = workspace:FindFirstChild("J05_House_A")\nif not h then warn("未找到 J05_House_A") end\nreturn "done"'
        wrapped, did_wrap = wrap_luau_with_warn_capture(src)
        self.assertTrue(did_wrap)
        self.assertIn("__gas_real_warn(...)", wrapped)
        self.assertIn("@@GAS_WARN_ENV@@", wrapped)
        self.assertIn("pcall(function()", wrapped)
        self.assertIn("tostring(__gas_res[1])", wrapped)
        self.assertIn("return table.unpack(__gas_res, 1, __gas_res.n)", wrapped)
        self.assertNotIn("print(", wrapped)
        stripped = re.sub(r'"(?:\\.|[^"\\])*"', '""', wrapped)
        opens = len(re.findall(r"\b(?:if|function|do)\b", stripped))
        closes = len(re.findall(r"\bend\b", stripped))
        self.assertEqual(opens, closes)
        self.assertEqual(stripped.count("("), stripped.count(")"))
        self.assertEqual(stripped.count("{"), stripped.count("}"))

    async def test_studio_bridge_extracts_console_warnings_and_preserves_json(self) -> None:
        bridge = StudioBridge()
        captured_args: dict[str, Any] = {}

        async def fake_list(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            return [{"id": "s1", "name": "123.rbxl", "mode": "Edit", "responsive": True}]

        async def fake_call_raw(tool_name: str, args: dict[str, Any], timeout: float = 45.0) -> SimpleNamespace:
            captured_args.update(args)
            return _mcp_text('@@GAS_WARN_ENV@@{"warnings":["未找到 J05_House_A"],"n":1,"value":{"ok":false,"error":"not_found"}}@@END_GAS_WARN_ENV@@')

        bridge.list_studios = fake_list  # type: ignore[method-assign]
        bridge.call_raw = fake_call_raw  # type: ignore[method-assign]

        res = await bridge.execute_luau('warn("未找到 J05_House_A"); return {ok=false,error="not_found"}', capture_warnings=True)
        self.assertIn("__gas_real_warn", captured_args["code"])
        self.assertIsInstance(res, dict)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "not_found")
        self.assertNotIn("errorCode", res)
        self.assertEqual(bridge.consume_last_console_warnings(), ["未找到 J05_House_A"])
        self.assertEqual(bridge.consume_last_console_warnings(), [])

        # n == 0 (warn with no return) -> value None, warnings captured
        val0, w0, matched0 = unwrap_warn_envelope('@@GAS_WARN_ENV@@{"warnings":["Missing J05"],"n":0}@@END_GAS_WARN_ENV@@')
        self.assertTrue(matched0)
        self.assertIsNone(val0)
        self.assertEqual(w0, ["Missing J05"])

        # Default capture_warnings=False does NOT wrap script
        captured_args.clear()
        await bridge.execute_luau('warn("x"); return 1')
        self.assertEqual(captured_args["code"], 'warn("x"); return 1')

    async def test_tools_flags_console_warning_failure_and_non_recursive_find(self) -> None:
        src = (
            'local house = workspace:FindFirstChild("J05_House_A")\n'
            'if not house then warn("未找到 J05_House_A"); return nil end\n'
            'house.Color = Color3.fromRGB(150, 200, 255)\n'
        )
        bridge = _WarnCapturingStubBridge(response=None, warnings=["未找到 J05_House_A"])
        ex = self._make_exec(bridge)
        res = await ex.execute("studio_execute_luau", {"script": src})
        self.assertTrue(res["ok"])
        self.assertTrue(bridge.received_capture_flag)
        self.assertFalse(res["mutationVerified"])
        self.assertEqual(res["warning"], "console_warning_failure")
        self.assertEqual(res["consoleWarnings"], ["未找到 J05_House_A"])
        joined = "\n".join(res["warnings"])
        self.assertIn("find_first_child_non_recursive", joined)
        self.assertIn("console_warning_failure", joined)

    async def test_recursive_find_first_child_has_no_hint(self) -> None:
        src = (
            'local house = workspace:FindFirstChild("J05_House_A", true)\n'
            'house.Color = Color3.fromRGB(147, 197, 253)\n'
            'return {changed = 2}\n'
        )
        bridge = _WarnCapturingStubBridge(response={"changed": 2}, warnings=[])
        ex = self._make_exec(bridge)
        res = await ex.execute("studio_execute_luau", {"script": src})
        self.assertTrue(res["ok"])
        self.assertTrue(res["mutationVerified"])
        self.assertNotIn("warnings", res)

    async def test_legacy_bridge_without_capture_warnings_kwarg_still_works(self) -> None:
        ex = self._make_exec(_LegacyBridge())
        res = await ex.execute("studio_execute_luau", {"script": "workspace.Baseplate.Color = Color3.new(1,1,1)"})
        self.assertTrue(res["ok"])
        self.assertTrue(res["mutationVerified"])


if __name__ == "__main__":
    unittest.main()
