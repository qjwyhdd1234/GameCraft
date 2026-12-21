import asyncio, tempfile, unittest
from pathlib import Path
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gas.engines.control_plane import ControlPlaneHub, register_control_plane_routes
from gas.engines.evolution_runner import EvolutionRunner
from gas.engines.evolution_watchdog import EvolutionWatchdog
from gas.engines.local_fleet import LocalFleetManager


class TestEvolutionPhase2(unittest.TestCase):
    def _setup(self, tmp: str):
        root = Path(tmp) / "repo"
        data = Path(tmp) / "data"
        (root / "frontend/src").mkdir(parents=True)
        (root / "evolution").mkdir(parents=True)
        (root / "frontend/src/styles.css").write_text("body { color: #fff; }", encoding="utf-8")
        (root / "evolution/helper.py").write_text("VALUE = 1\n", encoding="utf-8")
        wd = EvolutionWatchdog(root, data, base_version="0.10")
        fm = LocalFleetManager(data, settings_provider=lambda: {"gemini_api_key": "k"})
        return root, wd, fm, EvolutionRunner(root, wd, fm)

    def test_auth_block_and_tiered_proposal(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, fm, runner = self._setup(tmp)
            self.assertEqual(asyncio.run(runner.propose("微调圆角", ["frontend/src/styles.css"]))["status"], "needs_authorization")
            fm.update_authorization(authorized=True, policy="tiered")
            runner.pick_executor = lambda *a, **k: "cli:mock"
            self.assertEqual(asyncio.run(runner.propose("改执行器", ["backend/gas/engines/evolution_runner.py"]))["status"], "blocked")
            r_maj = asyncio.run(runner.propose("新增后端 API 路由并重构", ["backend/gas/app.py", "frontend/src/App.tsx"]))
            self.assertEqual(r_maj["status"], "pending_confirm")
            c = runner.cancel(r_maj["proposal"]["proposal_id"])
            self.assertTrue(c["ok"])
            self.assertEqual(c["proposal"]["status"], "cancelled")

    def test_execute_verify_rollback_and_undo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, wd, fm, runner = self._setup(tmp)
            fm.update_authorization(authorized=True, policy="tiered", allowed_executors=["cli:mock"])
            runner.pick_executor = lambda *a, **k: "cli:mock"
            py_file = root / "evolution/helper.py"

            runner._invoke_executor = lambda prop, prompt: (py_file.write_text("def broken(:\n", encoding="utf-8") and 0, "bad")
            p1 = asyncio.run(runner.propose("破坏语法", ["evolution/helper.py"], title="坏改动", auto_execute_if_allowed=False))
            r1 = asyncio.run(runner.confirm(p1["proposal"]["proposal_id"], wait=True))
            self.assertEqual(r1["status"], "rolled_back")
            self.assertEqual(py_file.read_text(encoding="utf-8"), "VALUE = 1\n")

            def good_exec(prop, prompt):
                py_file.write_text("VALUE = 42\n", encoding="utf-8")
                return 0, "updated VALUE to 42"

            runner._invoke_executor = good_exec
            p2 = asyncio.run(runner.propose("更新常量", ["evolution/helper.py"], title="好改动", auto_execute_if_allowed=False))
            r2 = asyncio.run(runner.confirm(p2["proposal"]["proposal_id"], wait=True))
            self.assertEqual(r2["status"], "applied")
            self.assertEqual(py_file.read_text(encoding="utf-8"), "VALUE = 42\n")

            undo = asyncio.run(runner.undo_last())
            self.assertTrue(undo["ok"])
            self.assertEqual(py_file.read_text(encoding="utf-8"), "VALUE = 1\n")

    def test_rest_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, wd, fm, runner = self._setup(tmp)
            app = FastAPI()
            hub = ControlPlaneHub(wd, fm)
            app.state.evolution_runner = runner
            register_control_plane_routes(app, hub)
            client = TestClient(app)
            self.assertEqual(client.get("/api/evolution/proposals").status_code, 200)
            r = client.post("/api/evolution/propose", json={"request": "微调颜色", "touchedFiles": ["frontend/src/styles.css"]})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["status"], "needs_authorization")


if __name__ == "__main__":
    unittest.main()
