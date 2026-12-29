"""All skill file access must leave the main asyncio thread."""
import threading
import unittest
from unittest.mock import patch

from gas.agent.runtime import tools


class SkillsTest(unittest.IsolatedAsyncioTestCase):
    async def test_search_and_read_disk_io_run_off_event_loop(self):
        main = threading.get_ident()
        calls = []

        def record(*a, **kw):
            calls.append(threading.get_ident())
            return {"ok": True, "results": [{"id": "demo"}], "content": "hello"}

        with patch.object(tools, "search_skills", record), patch.object(tools, "load_skill_section", record):
            await tools.knowledge(None, "skills.search", {"query": "demo", "include": "first"}, {})
            await tools.knowledge(None, "skills.read", {"id": "demo"}, {})
        self.assertEqual(len(calls), 3)
        self.assertNotIn(main, calls)
