"""Targeted regression tests for the full-stack health checkup (P0 + P1 fixes)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from gas.agent.micro_ops import _build_micro_op_luau, execute_direct_studio_micro_op
from gas.agent.models import AnthropicAPIAdapter
from gas.agent.rules import RulesStore
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.clash_ctl import _normalize_controller_base_url
from gas.engines import proxy as proxy_mod
from gas.engines.updater import _safe_extract_zip, _safe_version_dirname


class _FakeStudioBridge:
    def __init__(self, response):
        self.response = response
        self.called_execute_luau = False
        self.last_script = ""

    async def execute_luau(self, script: str, studio_id: str | None = None, timeout: float = 45.0, *, datamodel_type: str = "Edit"):
        self.called_execute_luau = True
        self.last_script = script
        return self.response


class _FakeSSEResponse:
    def __init__(self, lines: list[str], status_code: int = 200):
        self._lines = lines
        self.status_code = status_code
        self.headers = {"content-type": "text/event-stream"}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def aiter_lines(self):
        for ln in self._lines:
            yield ln


class _FakeAsyncClient:
    def __init__(self, lines: list[str]):
        self._lines = lines

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def stream(self, method: str, url: str, headers=None, json=None):
        return _FakeSSEResponse(self._lines)


class HealthCheckupRegressionTests(unittest.TestCase):
    def test_micro_ops_calls_execute_luau_and_escapes_long_brackets(self):
        spec = {
            "op": "delete",
            "targets": ["Workspace.Box[==[Tricky]==].Part"],
            "label": "删除 1 个目标",
        }
        luau = _build_micro_op_luau(spec)
        # Must NOT collide with [==[ or ]==] inside payload
        self.assertIn("[===[", luau)
        self.assertIn("]===]", luau)

        bridge = _FakeStudioBridge(
            json.dumps(
                {
                    "ok": True,
                    "op": "delete",
                    "results": [{"path": spec["targets"][0], "name": "Part", "ok": True, "action": "deleted"}],
                    "error": "",
                }
            )
        )
        # Legacy direct micro-op entrypoint must remain disabled with zero Studio writes
        with self.assertRaisesRegex(RuntimeError, "旧执行入口已停用"):
            asyncio.run(execute_direct_studio_micro_op(bridge, spec))  # type: ignore[arg-type]
        self.assertFalse(bridge.called_execute_luau)

        # Current runtime scene bridge also escapes long brackets safely via _luau_long_quote
        from gas.agent.runtime.scene import _execute as scene_execute

        captured_scripts: list[str] = []

        class _CapturingBridge:
            async def execute_luau(self, script: str, **_kwargs):
                captured_scripts.append(script)
                return {"ok": True, "request": "mismatch"}

        with self.assertRaises(ValueError):
            asyncio.run(scene_execute(_CapturingBridge(), "sid_1", {"op": "bind", "note": spec["targets"][0]}))
        self.assertEqual(len(captured_scripts), 1)
        self.assertIn("[===[", captured_scripts[0])
        self.assertIn("]===]", captured_scripts[0])

    def test_proxy_managed_env_no_self_poisoning_and_no_proxy_matching(self):
        saved_env = {k: os.environ.get(k) for k in proxy_mod._PROXY_ENV_KEYS}
        try:
            for k in proxy_mod._PROXY_ENV_KEYS:
                os.environ.pop(k, None)
            with proxy_mod._MANAGED_PROXY_LOCK:
                proxy_mod._MANAGED_PROXY_ENV.clear()

            # Simulate system proxy ON -> written to env
            with (
                patch.object(
                    proxy_mod,
                    "_detect_windows_registry_proxy",
                    return_value={"httpProxy": "http://127.0.0.1:7897", "httpsProxy": "http://127.0.0.1:7897", "socksProxy": "", "noProxy": "127.0.0.1"},
                ),
                patch.object(
                    proxy_mod,
                    "_detect_macos_scutil_proxy",
                    return_value={"httpProxy": "http://127.0.0.1:7897", "httpsProxy": "http://127.0.0.1:7897", "socksProxy": "", "noProxy": "127.0.0.1"},
                ),
                patch.object(proxy_mod, "discover_local_proxy_client", return_value={"running": False}),
            ):
                st_on = proxy_mod.apply_system_proxy_to_env({"proxyMode": "system"})
                self.assertEqual(st_on["effectiveProxy"], "http://127.0.0.1:7897")
                self.assertEqual(os.environ.get("HTTPS_PROXY"), "http://127.0.0.1:7897")

            # Simulate VPN disconnected -> detect must NOT read back stale self-written env, and apply clears it
            with (
                patch.object(
                    proxy_mod,
                    "_detect_windows_registry_proxy",
                    return_value={"httpProxy": "", "httpsProxy": "", "socksProxy": "", "noProxy": "127.0.0.1"},
                ),
                patch.object(
                    proxy_mod,
                    "_detect_macos_scutil_proxy",
                    return_value={"httpProxy": "", "httpsProxy": "", "socksProxy": "", "noProxy": "127.0.0.1"},
                ),
                patch.object(proxy_mod, "discover_local_proxy_client", return_value={"running": False}),
            ):
                st_off = proxy_mod.apply_system_proxy_to_env({"proxyMode": "system"})
                self.assertEqual(st_off["effectiveProxy"], "")
                self.assertNotIn("HTTPS_PROXY", os.environ)
                self.assertNotIn("HTTP_PROXY", os.environ)

            # _matches_no_proxy supports CIDR, suffix, wildcard, and <local>
            self.assertTrue(proxy_mod._matches_no_proxy("http://192.168.1.42:8080/v1", "127.0.0.1,192.168.0.0/16"))
            self.assertTrue(proxy_mod._matches_no_proxy("https://api.internal.corp/test", ".internal.corp"))
            self.assertTrue(proxy_mod._matches_no_proxy("http://intranet/api", "<local>"))
            self.assertFalse(proxy_mod._matches_no_proxy("https://api.anthropic.com/v1/messages", "127.0.0.1,192.168.0.0/16,.local"))
        finally:
            with proxy_mod._MANAGED_PROXY_LOCK:
                proxy_mod._MANAGED_PROXY_ENV.clear()
            for k, v in saved_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_updater_zip_slip_and_version_sanitization(self):
        san = _safe_version_dirname("../../evil")
        self.assertNotIn("..", san)
        self.assertNotIn("/", san)
        self.assertEqual(san, "vevil")
        self.assertEqual(_safe_version_dirname("1.2.3-beta.1"), "v1.2.3-beta.1")
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            bad_zip = td_path / "slip.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../escape.txt", "boom")
            stage = td_path / "stage"
            stage.mkdir()
            with self.assertRaises(RuntimeError):
                _safe_extract_zip(bad_zip, stage)
            self.assertFalse((td_path / "escape.txt").exists())

            good_zip = td_path / "ok.zip"
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("app/hello.txt", "ok")
            _safe_extract_zip(good_zip, stage)
            self.assertEqual((stage / "app" / "hello.txt").read_text(encoding="utf-8"), "ok")

    def test_db_list_messages_returns_newest_window_in_asc_order(self):
        with tempfile.TemporaryDirectory() as td:
            db = StudioDB(Path(td) / "test.sqlite3")
            sess = db.create_session("proj", "Long Chat")
            for i in range(1, 116):
                db.add_message(sess["id"], "user" if i % 2 else "assistant", f"msg-{i}")
            self.assertEqual(db.count_messages(sess["id"]), 115)
            recent = db.list_messages(sess["id"], limit=100)
            self.assertEqual(len(recent), 100)
            self.assertEqual(recent[0]["content"], "msg-16")
            self.assertEqual(recent[-1]["content"], "msg-115")

    def test_anthropic_sse_preserves_thinking_signature_delta(self):
        sse_lines = [
            'data: {"type":"message_start","message":{"model":"claude-opus-5-5","usage":{"input_tokens":100}}}',
            'data: {"type":"content_block_start","index":0,"content_block":{"type":"thinking","thinking":""}}',
            'data: {"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":"step 1"}}',
            'data: {"type":"content_block_delta","index":0,"delta":{"type":"signature_delta","signature":"sig_abc"}}',
            'data: {"type":"content_block_delta","index":0,"delta":{"type":"signature_delta","signature":"_123"}}',
            'data: {"type":"content_block_stop","index":0}',
            'data: {"type":"content_block_start","index":1,"content_block":{"type":"text","text":""}}',
            'data: {"type":"content_block_delta","index":1,"delta":{"type":"text_delta","text":"done"}}',
            'data: {"type":"content_block_stop","index":1}',
            'data: {"type":"message_delta","usage":{"output_tokens":12}}',
            'data: {"type":"message_stop"}',
        ]
        adapter = AnthropicAPIAdapter(api_key="sk-test", base_url="https://api.anthropic.com", model="claude-opus-5-5")
        with patch("gas.agent.models.create_async_http_client", return_value=_FakeAsyncClient(sse_lines)):
            res = asyncio.run(
                adapter.messages(
                    system_prompt="sys",
                    messages=[{"role": "user", "content": "hi"}],
                    stream=True,
                )
            )
        blocks = res["content"]
        self.assertEqual(blocks[0]["type"], "thinking")
        self.assertEqual(blocks[0]["thinking"], "step 1")
        self.assertEqual(blocks[0]["signature"], "sig_abc_123")
        self.assertEqual(blocks[1]["text"], "done")

    def test_rules_store_atomic_and_does_not_clobber_corrupt_file(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "custom_rules.json"
            p.write_text("{corrupt-json", encoding="utf-8")
            store = RulesStore(p)
            rules = store.list_rules()
            self.assertGreaterEqual(len(rules), 1)
            # Disk file must NOT be wiped back to defaults when unreadable/corrupt
            self.assertEqual(p.read_text(encoding="utf-8"), "{corrupt-json")

    def test_project_id_sanitization_and_clash_url_normalization(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            proj_dir = td_path / "my_game"
            proj_dir.mkdir()
            store = ConfigStore(td_path / "config.json")
            cfg = store.add_project(str(proj_dir), name="../../evil/proj")
            self.assertNotIn("..", cfg["activeProjectId"])
            self.assertNotIn("/", cfg["activeProjectId"])
            self.assertNotIn("\\", cfg["activeProjectId"])

        self.assertEqual(_normalize_controller_base_url(":9090"), "http://127.0.0.1:9090")
        self.assertEqual(_normalize_controller_base_url("0.0.0.0:9097"), "http://127.0.0.1:9097")
        self.assertEqual(_normalize_controller_base_url("[::]:9097"), "http://127.0.0.1:9097")


if __name__ == "__main__":
    unittest.main()
