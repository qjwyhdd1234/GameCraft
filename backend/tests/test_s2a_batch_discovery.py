import unittest

from gas.agent.runtime import turn_context


class BatchDiscoveryTests(unittest.TestCase):
    def test_tools_load_accepts_multiple_domains(self):
        name, args = turn_context.decode_call("tools.load", {"domains": ["project", "scene"]}, set())
        self.assertEqual(name, "tools.describe")
        self.assertEqual(args["domains"], ["project", "scene"])

    def test_tools_load_rejects_empty_or_extra_arguments(self):
        with self.assertRaises(ValueError):
            turn_context.decode_call("tools.load", {"domains": []}, set())
        with self.assertRaises(ValueError):
            turn_context.decode_call("tools.load", {"domain": "project", "extra": True}, set())
