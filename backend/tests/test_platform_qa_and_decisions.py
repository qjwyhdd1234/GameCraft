"""Regression unit tests for Wave 1 multi-platform QA engine & decision cards."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest

from fastapi.testclient import TestClient
from PIL import Image

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gas.agent.orchestrator import extract_decision_card
from gas.agent.tools import LocalToolExecutor
from gas.agent.workflow import evaluate_hard_finish_gate
from gas.app import create_app
from gas.engines.platforms import check_model_preflight, check_project_models, get_platform_adapter
from gas.engines.platforms.roblox import check_luau_scripts, run_roblox_security_probe


def _build_minimal_glb(
    positions: list[tuple[float, float, float]],
    indices: list[int],
    *,
    prim_groups: list[tuple[list[int], int]] | None = None,
    texture_size: tuple[int, int] | None = None,
) -> bytes:
    """Build a valid binary glTF 2.0 (.glb) in memory for deterministic preflight tests."""
    bin_parts: list[bytes] = []
    buffer_views: list[dict] = []
    accessors: list[dict] = []

    def _pad4(b: bytes) -> bytes:
        rem = len(b) % 4
        return b if rem == 0 else b + (b"\x00" * (4 - rem))

    def _append_bv(data: bytes) -> int:
        offset = sum(len(x) for x in bin_parts)
        padded = _pad4(data)
        bin_parts.append(padded)
        idx = len(buffer_views)
        buffer_views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(data)})
        return idx

    pos_bytes = b"".join(struct.pack("<fff", *p) for p in positions)
    pos_bv = _append_bv(pos_bytes)
    xs = [p[0] for p in positions]
    ys = [p[1] for p in positions]
    zs = [p[2] for p in positions]
    pos_acc = len(accessors)
    accessors.append(
        {
            "bufferView": pos_bv,
            "componentType": 5126,
            "count": len(positions),
            "type": "VEC3",
            "min": [min(xs), min(ys), min(zs)],
            "max": [max(xs), max(ys), max(zs)],
        }
    )

    uv_bytes = b"".join(struct.pack("<ff", 0.0, 0.0) for _ in positions)
    uv_bv = _append_bv(uv_bytes)
    uv_acc = len(accessors)
    accessors.append({"bufferView": uv_bv, "componentType": 5126, "count": len(positions), "type": "VEC2"})

    primitives: list[dict] = []
    groups = prim_groups or [(indices, 0)]
    max_mat = 0
    for grp_idx, mat_id in groups:
        max_mat = max(max_mat, mat_id)
        ibytes = b"".join(struct.pack("<H", i) for i in grp_idx)
        ibv = _append_bv(ibytes)
        iacc = len(accessors)
        accessors.append({"bufferView": ibv, "componentType": 5123, "count": len(grp_idx), "type": "SCALAR"})
        primitives.append({"attributes": {"POSITION": pos_acc, "TEXCOORD_0": uv_acc}, "indices": iacc, "material": mat_id})

    materials = [{"name": f"Mat_{i}"} for i in range(max_mat + 1)]
    images: list[dict] = []
    if texture_size is not None:
        buf = io.BytesIO()
        Image.new("RGB", texture_size, (120, 180, 90)).save(buf, format="PNG")
        img_bv = _append_bv(buf.getvalue())
        images.append({"bufferView": img_bv, "mimeType": "image/png", "name": "albedo.png"})

    bin_blob = b"".join(bin_parts)
    gltf = {
        "asset": {"version": "2.0"},
        "buffers": [{"byteLength": len(bin_blob)}],
        "bufferViews": buffer_views,
        "accessors": accessors,
        "materials": materials,
        "meshes": [{"name": "TestMesh", "primitives": primitives}],
        "nodes": [{"mesh": 0}],
        "scenes": [{"nodes": [0]}],
        "scene": 0,
    }
    if images:
        gltf["images"] = images

    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    while len(json_bytes) % 4 != 0:
        json_bytes += b" "
    while len(bin_blob) % 4 != 0:
        bin_blob += b"\x00"

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_blob)
    header = struct.pack("<4sII", b"glTF", 2, total_len)
    j_chunk = struct.pack("<II", len(json_bytes), 0x4E4F534A) + json_bytes
    b_chunk = struct.pack("<II", len(bin_blob), 0x004E4942) + bin_blob
    return header + j_chunk + b_chunk


_CUBE_POS = [
    (-0.5, 0.0, -0.5),
    (0.5, 0.0, -0.5),
    (0.5, 1.0, -0.5),
    (-0.5, 1.0, -0.5),
    (-0.5, 0.0, 0.5),
    (0.5, 0.0, 0.5),
    (0.5, 1.0, 0.5),
    (-0.5, 1.0, 0.5),
]
_CUBE_INDICES = [
    0, 2, 1, 0, 3, 2,  # back
    4, 5, 6, 4, 6, 7,  # front
    0, 1, 5, 0, 5, 4,  # bottom
    3, 6, 2, 3, 7, 6,  # top
    0, 4, 7, 0, 7, 3,  # left
    1, 2, 6, 1, 6, 5,  # right
]


class _FakeExploitBridge:
    """Simulated Roblox Studio bridge where a hostile Remote payload grants Coins and crashes Server."""

    def __init__(self) -> None:
        self.playing = False
        self.snap_calls = 0
        self.console_calls = 0

    async def list_studios(self, **_kwargs):
        return [{"id": "studio_mock_1", "name": "MockStudio"}]

    async def get_studio_state(self, **_kwargs):
        return {"available_datamodel_types": ["Edit", "Server", "Client"] if self.playing else ["Edit"]}

    async def start_stop_play(self, is_start: bool, **_kwargs):
        self.playing = bool(is_start)
        return {"ok": True}

    async def get_console_output(self, **_kwargs):
        self.console_calls += 1
        if self.console_calls == 1:
            return {"lines": ["[Info] Server boot ready"]}
        return {"lines": ["[Info] Server boot ready", "ServerScriptService.Shop:14: attempt to perform arithmetic (sub) on nil"]}

    async def execute_luau(self, code: str, *, datamodel_type: str = "Edit", **_kwargs):
        if datamodel_type == "Server":
            self.snap_calls += 1
            coins = 100 if self.snap_calls == 1 else 1000999
            return {
                "ok": True,
                "remotes": [
                    {"name": "BuyItem", "className": "RemoteEvent", "fullName": "ReplicatedStorage.Remotes.BuyItem"}
                ],
                "players": [
                    {"name": "Player1", "userId": 1, "leaderstats": {"Coins": coins}, "attributes": {}, "backpackCount": 1}
                ],
            }
        return {
            "ok": True,
            "fuzzed": [
                {
                    "fullName": "ReplicatedStorage.Remotes.BuyItem",
                    "className": "RemoteEvent",
                    "sent": 8,
                    "invokeErrors": [],
                    "timedOut": False,
                }
            ],
        }


class _OfflineBridge:
    async def list_studios(self, **_kwargs):
        return []


class TestPlatformQaAndDecisions(unittest.TestCase):
    def test_glb_preflight_pass_and_fail_budgets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            assets = root / "assets"
            assets.mkdir()

            good_glb = assets / "good_cube.glb"
            good_glb.write_bytes(_build_minimal_glb(_CUBE_POS, _CUBE_INDICES, texture_size=(16, 16)))
            rep_good = check_model_preflight(good_glb, platform="roblox")
            self.assertTrue(rep_good["passed"], rep_good)
            self.assertEqual(rep_good["metrics"]["triangles"], 12)
            self.assertTrue(rep_good["metrics"]["watertight"])
            self.assertEqual(rep_good["metrics"]["maxMaterialsPerMesh"], 1)
            self.assertEqual(rep_good["metrics"]["maxTextureSide"], 16)

            # Open mesh (missing top face), 2 materials on one mesh, oversized 1028px texture
            bad_glb = assets / "bad_open.glb"
            bad_glb.write_bytes(
                _build_minimal_glb(
                    _CUBE_POS,
                    _CUBE_INDICES[:-6],
                    prim_groups=[(_CUBE_INDICES[:12], 0), (_CUBE_INDICES[12:-6], 1)],
                    texture_size=(1028, 512),
                )
            )
            rep_bad = check_model_preflight(bad_glb, platform="roblox")
            self.assertFalse(rep_bad["passed"])
            codes = {i["code"] for i in rep_bad["issues"]}
            self.assertIn("open_mesh_not_watertight", codes)
            self.assertIn("too_many_materials_per_mesh", codes)
            self.assertIn("texture_resolution_exceeded", codes)
            self.assertIn("qa_check_model", rep_bad["fixPrompt"])

            # Batch scan catches the bad model and blocks traversal
            batch = check_project_models(root, platform="roblox")
            self.assertFalse(batch["passed"])
            self.assertEqual(batch["totalModels"], 2)
            self.assertEqual(batch["passedCount"], 1)
            self.assertEqual(batch["failedCount"], 1)
            with self.assertRaises(PermissionError):
                check_project_models(root, platform="roblox", rel_path="../escape.glb")

    def test_luau_offline_script_gate_and_hard_finish_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src"
            src.mkdir()

            good_file = src / "GoodUtil.luau"
            good_file.write_text(
                "local GoodUtil = {}\n"
                "function GoodUtil.double(x: number): number\n"
                "    return x * 2\n"
                "end\n"
                "return GoodUtil\n",
                encoding="utf-8",
            )
            rep_ok = asyncio.run(check_luau_scripts(root, changed_files=["src/GoodUtil.luau"]))
            self.assertTrue(rep_ok["passed"], rep_ok)
            self.assertEqual(rep_ok["checkedCount"], 1)

            bad_file = src / "Broken.server.luau"
            bad_file.write_text(
                "local function boom(a)\n"
                "    if a > 0 then\n"
                "        loadstring('print(1)')()\n"
                "end\n",
                encoding="utf-8",
            )
            rep_bad = asyncio.run(check_luau_scripts(root, changed_files=["src/Broken.server.luau"]))
            self.assertFalse(rep_bad["passed"])
            err_codes = {e["code"] for e in rep_bad["errors"]}
            self.assertIn("unclosed_block", err_codes)
            self.assertIn("dangerous_dynamic_exec", err_codes)

            # Hard finish gate must block broken Luau EVEN WHEN Studio is offline!
            executor = LocalToolExecutor("proj1", root, _OfflineBridge(), project_kind="roblox")
            executor.code_touched_files.append("src/Broken.server.luau")
            verdict = asyncio.run(
                evaluate_hard_finish_gate(
                    contract={"required": "gameplay", "reason": "test"},
                    studio_bridge=_OfflineBridge(),
                    project_id="proj1",
                    project_root=root,
                    executor=executor,
                    user_text="修复服务端脚本",
                    picks=[],
                    reference_camera=None,
                )
            )
            self.assertFalse(verdict["passed"])
            self.assertTrue(any("离线脚本检查失败" in d for d in verdict["defects"]))

    def test_security_probe_static_and_live_mock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv = root / "src" / "server"
            srv.mkdir(parents=True)
            (srv / "Shop.server.luau").write_text(
                "local ReplicatedStorage = game:GetService('ReplicatedStorage')\n"
                "local BuyEvent = ReplicatedStorage.Remotes.BuyItem\n"
                "BuyEvent.OnServerEvent:Connect(function(player, amount)\n"
                "    player.leaderstats.Coins.Value += amount\n"
                "end)\n",
                encoding="utf-8",
            )

            # Offline static mode
            static_rep = asyncio.run(run_roblox_security_probe(_OfflineBridge(), root))
            self.assertEqual(static_rep["mode"], "static_only")
            self.assertFalse(static_rep["passed"])
            scodes = {f["code"] for f in static_rep["staticFindings"]}
            self.assertIn("unvalidated_remote_args", scodes)
            self.assertIn("unbounded_economy_mutation", scodes)
            self.assertIn("missing_remote_ratelimit", scodes)

            # Live Playtest mock catching leaderstats tamper + server console error
            bridge = _FakeExploitBridge()
            live_rep = asyncio.run(run_roblox_security_probe(bridge, root, stop_after=True))
            self.assertEqual(live_rep["mode"], "live+static")
            self.assertFalse(live_rep["passed"])
            self.assertFalse(bridge.playing)  # stopped cleanly after fuzzing
            lcodes = {f["code"] for f in live_rep["liveFindings"]}
            self.assertIn("live_leaderstats_tampered", lcodes)
            self.assertIn("live_server_console_error", lcodes)

    def test_decision_card_tool_and_text_extractor(self) -> None:
        raw = (
            "我已经分析完两个地形布局方案，请拍板：\n\n"
            "```dreamcraft-choice\n"
            "{\n"
            '  "question": "中心广场采用哪种光照氛围？",\n'
            '  "recap": "已完成白模布局与地面贴合",\n'
            '  "stepLabel": "美术拍板 1/2",\n'
            '  "options": [\n'
            '    {"label": "暖阳童话草地", "description": "高饱和清新氛围", "recommended": true},\n'
            '    {"label": "黄昏魔幻霓虹", "description": "高对比紫金光影"}\n'
            "  ]\n"
            "}\n"
            "```\n"
        )
        cleaned, card = extract_decision_card(raw)
        self.assertIsNotNone(card)
        self.assertNotIn("dreamcraft-choice", cleaned)
        assert card is not None
        self.assertEqual(card["stepLabel"], "美术拍板 1/2")
        self.assertEqual(len(card["options"]), 2)
        self.assertTrue(card["options"][0]["recommended"])

        # Tool path
        with tempfile.TemporaryDirectory() as td:
            ex = LocalToolExecutor("p1", Path(td), _OfflineBridge(), project_kind="roblox")
            res = asyncio.run(
                ex.execute(
                    "ask_user",
                    {
                        "question": "商店货币采用哪种数值曲线？",
                        "options": [
                            {"label": "平滑线性", "description": "上手轻松", "recommended": True},
                            {"label": "指数成长", "description": "长线数值爽感"},
                        ],
                    },
                )
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["awaitingUser"])
            self.assertIsNotNone(ex.pending_decision)
            assert ex.pending_decision is not None
            self.assertEqual(len(ex.pending_decision["options"]), 2)

    def test_generic_platform_adapter_extensibility(self) -> None:
        unity = get_platform_adapter("unity")
        self.assertEqual(unity.platform_id, "unity")
        self.assertEqual(unity.model_budget["maxTriangles"], 65000)
        self.assertFalse(unity.model_budget["requireWatertight"])

    def test_qa_api_routes_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "assets").mkdir()
            (root / "assets" / "box.glb").write_bytes(_build_minimal_glb(_CUBE_POS, _CUBE_INDICES, texture_size=(16, 16)))
            (root / "src").mkdir()
            (root / "src" / "Hello.luau").write_text("local M = {}\nreturn M\n", encoding="utf-8")

            app = create_app()
            client = TestClient(app)
            # Register temp project dynamically via config API isn't needed if we test against active project or add project
            # Better: inspect /api/qa/check-model path traversal rejection on active project
            r_escape = client.post("/api/qa/check-model", json={"path": "../../Windows/win.ini"})
            self.assertEqual(r_escape.status_code, 403)

            r_scripts = client.post("/api/qa/check-scripts", json={"all_files": False, "changed_files": []})
            self.assertEqual(r_scripts.status_code, 200)
            self.assertIn("summary", r_scripts.json())

            r_active = client.get("/api/ops/active")
            self.assertEqual(r_active.status_code, 200)
            self.assertTrue(r_active.json()["ok"])

            r_cancel_missing = client.post("/api/ops/nonexistent_op_123/cancel")
            self.assertEqual(r_cancel_missing.status_code, 200)
            self.assertFalse(r_cancel_missing.json()["cancelled"])

            r_upd_cancel = client.post("/api/updater/cancel")
            self.assertEqual(r_upd_cancel.status_code, 200)
            self.assertIn("已手动取消", r_upd_cancel.json().get("message", ""))

    def test_op_registry_cancels_live_async_task_and_runs_finally(self) -> None:
        from gas.engines.op_registry import OperationRegistry, is_current_op_cancelled

        async def _scenario() -> tuple[bool, bool, bool]:
            reg = OperationRegistry()
            cleaned = False
            saw_cancel_flag = False

            async def _worker() -> None:
                nonlocal cleaned, saw_cancel_flag
                async with reg.track("op_test_stop", label="/api/test"):
                    try:
                        for _ in range(50):
                            if is_current_op_cancelled():
                                saw_cancel_flag = True
                            await asyncio.sleep(0.05)
                    finally:
                        cleaned = True

            task = asyncio.create_task(_worker())
            await asyncio.sleep(0.08)
            active = reg.list_active()
            found_active = any(a["opId"] == "op_test_stop" for a in active)
            res = reg.cancel("op_test_stop")
            try:
                await task
            except asyncio.CancelledError:
                pass
            return found_active, bool(res["cancelled"]), cleaned

        found_active, did_cancel, cleaned = asyncio.run(_scenario())
        self.assertTrue(found_active)
        self.assertTrue(did_cancel)
        self.assertTrue(cleaned)


if __name__ == "__main__":
    unittest.main()
