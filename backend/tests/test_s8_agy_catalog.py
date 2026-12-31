"""Synthetic catalog discovery. No provider calls."""
import asyncio
import unittest
from unittest.mock import patch

from gas.agent import models


class CatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_scope_joins_account_change_invalidates(self):
        calls = []
        def discover(binary):
            calls.append(binary)
            return [{"id": "model-a"}] if len(calls) == 1 else []
        with patch.object(models, "_agy_catalog_scope", return_value=("bin", "alpha")) as identity, \
             patch.object(models, "_AGY_MODELS_CACHE", None), \
             patch.object(models, "_discover_agy_models_sync", side_effect=discover):
            values = await asyncio.gather(*(models.discover_agy_models("bin", force=True) for _ in range(5)))
            self.assertEqual(len(calls), 1)
            self.assertTrue(all(v == [{"id":"model-a"}] for v in values))
            self.assertEqual(await models.discover_agy_models("bin"), values[0])
            identity.return_value = ("bin", "other")
            self.assertEqual(await models.discover_agy_models("bin"), [])
            self.assertEqual(len(calls), 2)

    async def test_late_discovery_not_published(self):
        with patch.object(models, "_agy_catalog_scope", side_effect=["a","b"]), \
             patch.object(models, "_AGY_MODELS_CACHE", None), \
             patch.object(models, "_discover_agy_models_sync", return_value=[{"id":"old"}]):
            self.assertFalse(await models.discover_agy_models("bin"))

    def test_error_disambiguation(self):
        error = models._cli_failure("cli_agy", 'invalid value "missing-xhigh" for flag --model')
        self.assertIn("模型", error)
        self.assertNotIn("missing-xhigh", error)
        self.assertIn("强度", models._cli_failure("cli_agy", "invalid value for --effort"))
        self.assertIn("额度", models._cli_failure("cli_agy", "429 quota exhausted"))
