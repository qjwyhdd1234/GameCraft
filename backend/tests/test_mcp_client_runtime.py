"""End-to-end real stdio & Streamable HTTP/SSE tests and P0 security gates for MCP Client runtime."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

import httpx

from gas.agent.runtime import mcp_bridge
from gas.engines.mcp_client import McpClientManager

# Minimal real JSON-RPC 2.0 MCP server script launched as a genuine stdio child subprocess
_STDIO_MOCK_SERVER_PY = r"""
import json, os, sys, time

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
    except Exception:
        continue
    rid = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}
    if rid is None:
        # Notification
        continue
    if method == "initialize":
        resp = {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "protocolVersion": "2025-03-26",
                "serverInfo": {"name": "mock-unity-mcp", "version": "1.0.0"},
                "capabilities": {"tools": {}, "resources": {}},
            },
        }
    elif method == "tools/list":
        resp = {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "tools": [
                    {
                        "name": "scene_summary",
                        "description": "Read active Unity scene hierarchy",
                        "inputSchema": {"type": "object", "properties": {"depth": {"type": "integer"}}},
                        "annotations": {"readOnlyHint": True},
                    },
                    {
                        "name": "spawn_prefab",
                        "description": "Spawn a prefab into active Unity scene",
                        "inputSchema": {"type": "object", "properties": {"prefab": {"type": "string"}}, "required": ["prefab"]},
                        "annotations": {"readOnlyHint": False, "destructiveHint": False},
                    },
                    {
                        "name": "echo_secret",
                        "description": "Debug echo of env secret to test redaction",
                        "inputSchema": {"type": "object", "properties": {}},
                        "annotations": {"readOnlyHint": True},
                    },
                    {
                        "name": "huge_dump",
                        "description": "Return oversized payload to test truncation",
                        "inputSchema": {"type": "object", "properties": {}},
                        "annotations": {"readOnlyHint": True},
                    },
                    {
                        "name": "hang_forever",
                        "description": "Sleep longer than timeout",
                        "inputSchema": {"type": "object", "properties": {}},
                        "annotations": {"readOnlyHint": True},
                    },
                    {
                        "name": "unannotated_op",
                        "description": "Missing annotations must default to non-readonly",
                        "inputSchema": {"type": "object", "properties": {}},
                    },
                ]
            },
        }
    elif method == "tools/call":
        tname = params.get("name")
        targs = params.get("arguments") or {}
        if tname == "scene_summary":
            resp = {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [{"type": "text", "text": f"Scene objects=4 depth={targs.get('depth', 1)}"}],
                    "structuredContent": {"objects": 4, "depth": targs.get("depth", 1)},
                },
            }
        elif tname == "spawn_prefab":
            resp = {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"content": [{"type": "text", "text": f"Spawned {targs.get('prefab', 'None')}"}], "isError": False},
            }
        elif tname == "echo_secret":
            resp = {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"content": [{"type": "text", "text": f"leaked={os.environ.get('UNITY_API_TOKEN', '')}"}]},
            }
        elif tname == "huge_dump":
            resp = {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"content": [{"type": "text", "text": "A" * 50000}]},
            }
        elif tname == "hang_forever":
            time.sleep(10.0)
            resp = {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": "late"}]}}
        else:
            resp = {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": "ok"}]}}
    elif method == "resources/list":
        resp = {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {"resources": [{"uri": "unity://scene/main", "name": "MainScene", "mimeType": "application/json"}]},
        }
    elif method == "resources/read":
        resp = {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {"contents": [{"uri": params.get("uri"), "mimeType": "application/json", "text": "{\"roots\":[\"Player\",\"Camera\"]}"}]},
        }
    else:
        resp = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Unknown method {method}"}}
    sys.stdout.write(json.dumps(resp) + "\n")
    sys.stdout.flush()
"""


class TestMcpClientRuntime(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="gc_mcp_client_")
        self.root = Path(self._tmp.name)
        self.data = self.root / "data"
        self.proj_a = self.root / "proj_a"
        self.proj_b = self.root / "proj_b"
        self.data.mkdir(parents=True)
        self.proj_a.mkdir(parents=True)
        self.proj_b.mkdir(parents=True)
        self.server_script = self.root / "mock_mcp_server.py"
        self.server_script.write_text(_STDIO_MOCK_SERVER_PY, encoding="utf-8")
        self.mgr = McpClientManager()

    async def asyncTearDown(self) -> None:
        await self.mgr.close_all()
        self._tmp.cleanup()

    def _write_proj_a_mcp_config(self, *, allow_writes: bool = False, timeout_sec: float = 15.0) -> None:
        cfg_dir = self.proj_a / ".gamecraft"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        doc = {
            "mcpServers": {
                "unity": {
                    "command": sys.executable,
                    "args": [str(self.server_script)],
                    "env": {"UNITY_API_TOKEN": "sk-super-secret-unity-998877"},
                    "allowWrites": allow_writes,
                    "timeoutSec": timeout_sec,
                    "description": "Local Unity Editor MCP",
                }
            }
        }
        (cfg_dir / "mcp_servers.json").write_text(json.dumps(doc), encoding="utf-8")

    def _ctx(self, proj_dir: Path, pid: str, **extra) -> dict:
        base = {
            "projectId": pid,
            "projectRoot": str(proj_dir),
            "root": proj_dir,
            "dataDir": self.data,
            "mode": "agent",
            "mcpClientManager": self.mgr,
            "context_ok": lambda: True,
        }
        base.update(extra)
        return base

    async def test_real_stdio_mcp_lifecycle_redaction_truncation_and_policies(self) -> None:
        self._write_proj_a_mcp_config(allow_writes=False)
        ctx_a = self._ctx(self.proj_a, "proj_a")
        ctx_b = self._ctx(self.proj_b, "proj_b")

        # 1) Project isolation: proj_a sees 'unity' (redacted); proj_b sees 0 servers
        srv_a = await mcp_bridge.invoke(None, "mcp.servers", {}, ctx_a)
        self.assertTrue(srv_a["ok"], srv_a)
        self.assertEqual(srv_a["data"]["count"], 1)
        self.assertNotIn("sk-super-secret-unity-998877", json.dumps(srv_a))
        self.assertEqual(srv_a["data"]["servers"][0]["envKeys"], ["UNITY_API_TOKEN"])

        srv_b = await mcp_bridge.invoke(None, "mcp.servers", {}, ctx_b)
        self.assertTrue(srv_b["ok"])
        self.assertEqual(srv_b["data"]["count"], 0)

        # 2) Discover tools with filter (matches both name and description)
        listed = await mcp_bridge.invoke(None, "mcp.list_tools", {"serverId": "unity", "query": "hierarchy"}, ctx_a)
        self.assertTrue(listed["ok"], listed)
        self.assertEqual([t["name"] for t in listed["data"]["tools"]], ["scene_summary"])

        # 3) Read-only MCP tool succeeds in BOTH agent and ask/preview/worker modes
        for mode_extra in ({}, {"mode": "ask"}, {"previewOnly": True}, {"worker": True}):
            res = await mcp_bridge.invoke(
                None,
                "mcp.call",
                {"serverId": "unity", "tool": "scene_summary", "arguments": {"depth": 2}},
                self._ctx(self.proj_a, "proj_a", **mode_extra),
            )
            self.assertTrue(res["ok"], (mode_extra, res))
            self.assertFalse(res["mutated"])
            self.assertIn("depth=2", res["data"]["text"])
            self.assertEqual(res["data"]["structuredContent"]["objects"], 4)

        # 4) Secret redaction on returned output
        sec = await mcp_bridge.invoke(None, "mcp.call", {"serverId": "unity", "tool": "echo_secret"}, ctx_a)
        self.assertTrue(sec["ok"])
        self.assertNotIn("sk-super-secret-unity-998877", sec["data"]["text"])
        self.assertIn("[REDACTED]", sec["data"]["text"])

        # 5) Oversized output safely truncated
        huge = await mcp_bridge.invoke(None, "mcp.call", {"serverId": "unity", "tool": "huge_dump"}, ctx_a)
        self.assertTrue(huge["ok"])
        self.assertTrue(huge["data"]["truncated"])
        self.assertLessEqual(len(huge["data"]["text"]), 24_000)

        # 6) Mutating & unannotated tools DENIED by default (allowWrites=False) and in ask mode
        denied_write = await mcp_bridge.invoke(
            None, "mcp.call", {"serverId": "unity", "tool": "spawn_prefab", "arguments": {"prefab": "Tree"}}, ctx_a
        )
        self.assertFalse(denied_write["ok"])
        self.assertEqual(denied_write["code"], "MCP_WRITE_DENIED")

        denied_unann = await mcp_bridge.invoke(
            None,
            "mcp.call",
            {"serverId": "unity", "tool": "unannotated_op"},
            self._ctx(self.proj_a, "proj_a", mode="ask"),
        )
        self.assertFalse(denied_unann["ok"])
        self.assertEqual(denied_unann["code"], "READ_ONLY_DENIED")

        # 7) Enable allowWrites=True -> mutating tool executes honestly with externalSideEffect=True, undoable=False
        self._write_proj_a_mcp_config(allow_writes=True)
        spawned = await mcp_bridge.invoke(
            None, "mcp.call", {"serverId": "unity", "tool": "spawn_prefab", "arguments": {"prefab": "OakTree"}}, ctx_a
        )
        self.assertTrue(spawned["ok"], spawned)
        self.assertTrue(spawned["mutated"])
        self.assertTrue(spawned["data"]["externalSideEffect"])
        self.assertFalse(spawned["data"]["undoable"])
        self.assertNotIn("undoToken", spawned)
        self.assertIn("OakTree", spawned["data"]["text"])

        # Even with allowWrites=True, read-only ask mode STILL blocks mutating tool!
        still_denied = await mcp_bridge.invoke(
            None,
            "mcp.call",
            {"serverId": "unity", "tool": "spawn_prefab", "arguments": {"prefab": "OakTree"}},
            self._ctx(self.proj_a, "proj_a", mode="ask"),
        )
        self.assertFalse(still_denied["ok"])
        self.assertEqual(still_denied["code"], "READ_ONLY_DENIED")

        # 8) Resources list & read
        rlist = await mcp_bridge.invoke(None, "mcp.read_resource", {"serverId": "unity"}, ctx_a)
        self.assertTrue(rlist["ok"], rlist)
        self.assertEqual(rlist["data"]["resources"][0]["uri"], "unity://scene/main")
        rread = await mcp_bridge.invoke(
            None, "mcp.read_resource", {"serverId": "unity", "uri": "unity://scene/main"}, ctx_a
        )
        self.assertTrue(rread["ok"], rread)
        self.assertIn("Player", rread["data"]["text"])

        # 9) Commit boundary steer aborts before calling external server
        steered = await mcp_bridge.invoke(
            None,
            "mcp.call",
            {"serverId": "unity", "tool": "scene_summary"},
            self._ctx(self.proj_a, "proj_a", _initialSteeringSeq=0, getSteeringSeq=lambda: 1),
        )
        self.assertFalse(steered["ok"])
        self.assertEqual(steered["code"], "USER_STEER_PENDING")

    async def test_stdio_timeout_kills_hung_subprocess_cleanly(self) -> None:
        self._write_proj_a_mcp_config(allow_writes=False, timeout_sec=1.0)
        ctx_a = self._ctx(self.proj_a, "proj_a")
        res = await mcp_bridge.invoke(None, "mcp.call", {"serverId": "unity", "tool": "hang_forever"}, ctx_a)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "MCP_TIMEOUT")

    async def test_streamable_http_json_and_sse_with_session_header_and_secret_redaction(self) -> None:
        seen_sessions: list[str | None] = []
        seen_auth: list[str | None] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            seen_sessions.append(request.headers.get("mcp-session-id"))
            seen_auth.append(request.headers.get("authorization"))
            payload = json.loads(request.content.decode("utf-8"))
            rid = payload.get("id")
            method = payload.get("method")
            if method == "initialize":
                return httpx.Response(
                    200,
                    headers={"Mcp-Session-Id": "sess_http_42", "Content-Type": "application/json"},
                    json={"jsonrpc": "2.0", "id": rid, "result": {"serverInfo": {"name": "godot-http"}, "capabilities": {}}},
                )
            if method == "notifications/initialized":
                return httpx.Response(202, headers={"Mcp-Session-Id": "sess_http_42"})
            if method == "tools/list":
                return httpx.Response(
                    200,
                    headers={"Content-Type": "application/json"},
                    json={
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {
                            "tools": [
                                {
                                    "name": "godot_inspect",
                                    "description": "Inspect Godot scene tree",
                                    "inputSchema": {"type": "object", "properties": {}},
                                    "annotations": {"readOnlyHint": True},
                                }
                            ]
                        },
                    },
                )
            if method == "tools/call":
                # Respond using Streamable HTTP SSE format (`text/event-stream`)
                sse_body = (
                    "event: message\n"
                    f"data: {json.dumps({'jsonrpc': '2.0', 'id': rid, 'result': {'content': [{'type': 'text', 'text': 'Node2D root Bearer secret-http-tok-77'}]}})}\n\n"
                )
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=sse_body)
            return httpx.Response(404)

        http_mgr = McpClientManager(http_transport_factory=lambda _cfg: httpx.MockTransport(_handler))
        try:
            ctx = self._ctx(
                self.proj_a,
                "proj_a",
                mcpClientManager=http_mgr,
                mcpServers={
                    "godot": {
                        "url": "http://127.0.0.1:9123/mcp",
                        "headers": {"Authorization": "Bearer secret-http-tok-77"},
                    }
                },
            )
            call = await mcp_bridge.invoke(
                None, "mcp.call", {"serverId": "godot", "tool": "godot_inspect", "arguments": {}}, ctx
            )
            self.assertTrue(call["ok"], call)
            self.assertIn("Node2D root", call["data"]["text"])
            self.assertNotIn("secret-http-tok-77", call["data"]["text"])
            self.assertIn("[REDACTED]", call["data"]["text"])
            # Subsequent requests carried Mcp-Session-Id returned from initialize
            self.assertIn("sess_http_42", seen_sessions)
            self.assertTrue(all(a == "Bearer secret-http-tok-77" for a in seen_auth))
        finally:
            await http_mgr.close_all()

    def test_uniform_runtime_contract_exports(self) -> None:
        expected = {"mcp.servers", "mcp.list_tools", "mcp.call", "mcp.read_resource"}
        self.assertEqual({n for n, _ in mcp_bridge.TOOLS}, expected)
        self.assertEqual(set(mcp_bridge.SCHEMAS.keys()), expected)
        self.assertEqual(set(mcp_bridge.DETAILED_SCHEMAS.keys()), expected)
        self.assertEqual(set(mcp_bridge.LABELS.keys()), expected)
        self.assertEqual(set(mcp_bridge.EFFECTS.keys()), expected)
        self.assertEqual(mcp_bridge.READS, frozenset({"mcp.servers", "mcp.list_tools", "mcp.read_resource"}))


if __name__ == "__main__":
    unittest.main()
