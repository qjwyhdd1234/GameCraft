import asyncio
import unittest

from gas.agent.runtime import authz
from gas.agent.runtime.readonly_worker import ReadOnlyWorkerPool


class S3DReadonlyWorkerTests(unittest.TestCase):
    def test_concurrency_is_bounded_and_results_keep_input_order(self):
        async def run():
            active = 0
            peak = 0

            async def callback(item, ctx):
                nonlocal active, peak
                self.assertTrue(ctx["worker"])
                self.assertEqual(ctx["mode"], "ask")
                self.assertTrue(ctx["readOnly"])
                active += 1
                peak = max(peak, active)
                await asyncio.sleep(0.01)
                active -= 1
                return item * 2

            results = await ReadOnlyWorkerPool(max_workers=3).run(range(8), callback)
            return peak, [row.value for row in results]

        peak, values = asyncio.run(run())
        self.assertLessEqual(peak, 3)
        self.assertEqual(values, [0, 2, 4, 6, 8, 10, 12, 14])

    def test_timeout_converges_and_worker_cannot_write_or_ask(self):
        async def run():
            async def callback(item, ctx):
                await asyncio.sleep(0.05)
                return item
            return await ReadOnlyWorkerPool(timeout_sec=0.01).run([1], callback)

        result = asyncio.run(run())[0]
        self.assertTrue(result.timed_out)
        ctx = {"worker": True, "mode": "ask", "readOnly": True}
        self.assertFalse(authz.authorize_operation(ctx, "operation.undo", {})["allowed"])
        self.assertFalse(authz.authorize_operation(ctx, "user.ask", {})["allowed"])
        self.assertFalse(authz.authorize_operation(ctx, "project.patch", {"path": "x"})["allowed"])
