import asyncio
import json
import sys
import unittest
from unittest.mock import patch

from gas.agent import models
from gas.agent.runtime.providers import Provider


class ReuseTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_keeps_real_connection_per_account_and_session(self):
        from gas.agent.runtime.adapters.http_pool import get_http_pool
        self.addAsyncCleanup(get_http_pool().aclose_all)
        sockets = []
        writers = set()

        async def serve(reader, writer):
            writers.add(writer)
            try:
                while True:
                    headers = (await reader.readuntil(b"\r\n\r\n")).decode().lower()
                    await reader.readexactly(int(headers.split("content-length: ")[1].splitlines()[0]))
                    sockets.append(writer.get_extra_info("peername"))
                    body = json.dumps(dict(choices=[dict(message=dict(content="OK"))],
                        candidates=[dict(content=dict(parts=[dict(text="OK")]))],
                        content=[dict(type="text", text="OK")],
                        output=[dict(type="message", content=[dict(type="output_text", text="OK")])])).encode()
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                                 + str(len(body)).encode() + b"\r\n\r\n" + body)
                    await writer.drain()
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            finally:
                writers.discard(writer)
                writer.close()

        async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
            url = "http://127.0.0.1:" + str(server.sockets[0].getsockname()[1])
            for protocol in ("openai", "openai_responses", "gemini", "anthropic"):
                with self.subTest(protocol=protocol):
                    row = dict(id="qa", baseUrl=url, protocol=protocol, apiKey="one")
                    for sid, key in (("s", "one"), ("s", "one"), ("s", "two"), ("other", "two")):
                        cl = Provider(dict(customProviders=[dict(row, apiKey=key)]), "custom:qa", "test", "")
                        if hasattr(cl, "begin_turn"):
                            cl.begin_turn("project", sid)
                        try:
                            self.assertEqual((await cl.ask("sys", "p"))["text"], "OK")
                        finally:
                            if hasattr(cl, "end_turn"):
                                await cl.end_turn()
                    self.assertEqual(sockets[-4], sockets[-3])
                    self.assertEqual(len(set(sockets[-3:])), 3)
            await get_http_pool().aclose_all()

    async def test_only_read_decision_keeps_planner_and_reuses_exact_fields(self):
        child = r'''
import json,sys
for i,line in enumerate(sys.stdin):
    text = json.loads(line)["message"]["content"]
    print(json.dumps({"event":"step_update","step_update":{"step_type":"user_input"}}),flush=True)
    result = (dict(kind="observe",tool="project.list",args={}) if not i else
              dict(kind="finish",message="ok" if "CATALOG" not in text and "NEW_ITEM" in text else "wrong"))
    def usage(amount):
        return dict(total_tokens=amount, input_tokens=amount-1-i*int(amount==4288), output_tokens=1+i*int(amount==4288))
    print(json.dumps(dict(event="step_update",step_update=dict(step_type="agent_response",usage=usage(2600 if i else 1688)))),flush=True)
    print(json.dumps({"event":"result","result":{"usage":usage(4288 if i else 1688),"status":"SUCCESS","conversation_id":"test","response":json.dumps(result)}}),flush=True)
'''
        processes = []
        create = asyncio.create_subprocess_exec

        async def spawn(*cmd, **kw):
            proc = await create(sys.executable, "-u", "-c", child, **kw)
            processes.append(proc)
            return proc

        p = Provider({}, "cli_agy", "gemini-4-neon-high", "high")
        with patch.object(models, "find_agy_bin", return_value=sys.executable), \
             patch.object(models, "_agy_profile_supported", return_value=True), \
             patch.object(asyncio, "create_subprocess_exec", spawn):
            if hasattr(p, "begin_turn"):
                p.begin_turn("p", "s")
            try:
                for items in ([], ["NEW_ITEM"]):
                    value = await p.ask("system", json.dumps(dict(user="same", tools={"project.list":"CATALOG"*3800},results=items)))
                self.assertEqual(len(processes), 1)
                self.assertEqual(p.transport_stats["plannerStarts"], 1)
                self.assertEqual(p.transport_stats["plannerStops"], {"finish": 1})
                self.assertTrue(value["session_reused"])
                self.assertEqual(value["usage"]["total_tokens"], 2600)
                self.assertEqual(value["cli_attempts"][0]["usage"]["total_tokens"], 2600)
                self.assertEqual(json.loads(value["text"])["message"], "ok")
                self.assertEqual(processes[0].returncode, 0)
            finally:
                if hasattr(p, "end_turn"):
                    await p.end_turn()

    async def test_close_cancels_parked_reader_and_deletes_private_workspace(self):
        from gas.agent.runtime.turn_transport import TurnTransport
        transport = TurnTransport("p", "s")
        folder = transport.workspace()
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "import sys;sys.stdin.read()", cwd=folder, stdin=-1,
        )
        transport.process = process
        await transport.close()
        self.assertIsNotNone(process.returncode)
        self.assertFalse(folder.exists())
        self.assertIsNone(transport.process)

    async def test_auth_changed_invalidates_login_and_no_shared_cli_between_users(self):
        from gas.agent.runtime.turn_transport import TurnTransport
        checks = []
        t = TurnTransport("p", "s")
        with patch("gas.agent.runtime.turn_transport._credentials", side_effect=["a","a","b"]):
            for _ in range(3):
                await t.check_login(sys.executable, checks.append)
        self.assertEqual(len(checks), 2)
        self.assertEqual(t.stats["loginReuses"], 1)

    def test_reuse_never_authorizes_writes_or_unknown_observations(self):
        from gas.agent.runtime.turn_transport import readonly
        for kind, tool in [("observe","project.create"),("call","project.patch"),("observe","x"),
                           ("finish","project.list")]:
            self.assertFalse(readonly(json.dumps(dict(kind=kind, tool=tool, args={})), {tool}))
