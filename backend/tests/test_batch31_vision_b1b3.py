"""Batch 3.1 offline tests for AI Vision B1/B2/B3 (V01-V10, N05, N06, N20, J02, J05)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import struct
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from typing import Any
from unittest import mock

import numpy as np

from gas.agent import models as m_mod
from gas.agent.runtime import evidence, providers
from gas.engines import viewport_stream


def _make_png(width: int = 16, height: int = 16, rgb: tuple[int, int, int] = (20, 40, 80)) -> bytes:
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    raw_rows = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw_rows)) + _chunk(b"IEND", b"")


def _cam(
    pos: list[float] | None = None,
    look: list[float] | None = None,
    fov: float = 70.0,
    vp: list[float] | None = None,
) -> dict[str, Any]:
    return {
        "position": pos if pos is not None else [0.0, 10.0, 20.0],
        "lookVector": look if look is not None else [0.0, 0.0, -1.0],
        "fov": fov,
        "viewportSize": vp if vp is not None else [1280, 720],
    }


class _FakeBridge:
    def __init__(self, responses: list[Any] | None = None, delay_sec: float = 0.0) -> None:
        self.responses = list(responses or [])
        self.delay_sec = delay_sec
        self.calls: list[str] = []

    async def execute_luau(self, code: str) -> Any:
        self.calls.append(code)
        if self.delay_sec > 0:
            await asyncio.sleep(self.delay_sec)
        if not self.responses:
            return json.dumps({"ok": False, "error": "MISS", "camera": _cam()})
        item = self.responses.pop(0)
        if callable(item):
            return item(code)
        return json.dumps(item) if isinstance(item, (dict, list)) else item


def _pick_response(
    *,
    name: str = "Lamp",
    full_name: str = "Workspace.Street.Lamp",
    inst_id: str = "gc_lamp_1",
    handle: str = "debug:h_lamp_1",
    part_name: str = "Bulb",
    part_id: str = "gc_bulb_1",
    part_handle: str = "debug:h_bulb_1",
    nearest_name: str | None = None,
    nearest_id: str | None = None,
    nearest_handle: str | None = None,
    camera: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "ok": True,
        "name": name,
        "partName": part_name,
        "className": "Model",
        "fullName": full_name,
        "instanceId": inst_id,
        "instanceHandle": handle,
        "hitPart": f"{full_name}.{part_name}",
        "hitPartId": part_id,
        "hitPartHandle": part_handle,
        "nearestModel": full_name if nearest_name is None else nearest_name,
        "nearestModelId": inst_id if nearest_id is None else nearest_id,
        "nearestModelHandle": handle if nearest_handle is None else nearest_handle,
        "outerModel": full_name,
        "outerModelId": inst_id,
        "outerModelHandle": handle,
        "camera": _cam() if camera is None else camera,
        "partBox": {"u1": 0.4, "v1": 0.3, "u2": 0.45, "v2": 0.4},
        "nearestBox": {"u1": 0.35, "v1": 0.2, "u2": 0.5, "v2": 0.7},
        "outerBox": {"u1": 0.3, "v1": 0.15, "u2": 0.55, "v2": 0.8},
        "box": {"u1": 0.3, "v1": 0.15, "u2": 0.55, "v2": 0.8},
    }


def _ingest(mgr: viewport_stream.ViewportStreamManager, cam: dict[str, Any] | None = None, h: int = 180, w: int = 320, val: int = 80) -> dict[str, Any]:
    mgr._crop_mode = "full"
    mgr._running = True
    mgr.set_camera_snapshot(cam)
    mgr._ingest_bgr_frame(np.full((h, w, 3), val, dtype=np.uint8), 0.0)
    snap = mgr.get_latest_frame_snapshot()
    assert snap is not None
    return snap


# ---------------------------------------------------------------------------
# B1: Frame Evidence & Multi-Image Attempt Provenance (V01-V03, N20)
# ---------------------------------------------------------------------------

class TestB1FrameEvidenceAndProvenance(unittest.TestCase):
    def test_v01_frame_hash_and_seq_binding_and_tamper_detection(self) -> None:
        mgr = viewport_stream.ViewportStreamManager(_FakeBridge())
        snap = _ingest(mgr, cam=_cam(), val=64)
        expected_hash = hashlib.sha256(snap["jpeg"]).hexdigest()
        self.assertEqual(snap["frameHash"], expected_hash)
        self.assertEqual(snap["renderedFrameSeq"], snap["sourceSequence"])

        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            png = _make_png(32, 24, (11, 22, 33))
            png_sha = hashlib.sha256(png).hexdigest()
            rec = evidence.save_screenshot_evidence(
                data_dir,
                "p1",
                "s1",
                "r1",
                png,
                studio_id="st1",
                scene_identity_key="sc1",
                frame_id=snap["frameId"],
                generation=snap["generation"],
                source_sequence=snap["sourceSequence"],
                rendered_frame_seq=snap["renderedFrameSeq"],
                frame_hash=png_sha,
                camera=_cam(),
            )
            self.assertEqual(rec["sha256"], png_sha)
            self.assertEqual(rec["frameHash"], png_sha)
            self.assertEqual(rec["renderedFrameSeq"], snap["renderedFrameSeq"])

            ctx = {"dataDir": str(data_dir), "projectId": "p1", "sessionId": "s1", "runId": "r1"}
            ok_read = asyncio.run(
                evidence.invoke(None, "evidence.read", {"evidenceId": rec["evidenceId"], "attachImage": True}, ctx)
            )
            self.assertTrue(ok_read["ok"])
            self.assertTrue(ok_read["data"]["integrityOk"])
            self.assertEqual(ok_read["data"]["visualStatus"], "ready_for_model")
            self.assertFalse(ok_read["data"]["visualEvaluated"])
            att = ok_read["_visualAttachment"]
            self.assertEqual(att["index"], 0)
            self.assertEqual(att["sha256"], png_sha)
            self.assertEqual(att["frameHash"], png_sha)
            self.assertEqual(att["renderedFrameSeq"], snap["renderedFrameSeq"])

            # Tamper image on disk -> must reject visual attachment & mark image_unavailable
            Path(rec["path"]).write_bytes(_make_png(32, 24, (99, 0, 0)))
            bad_read = asyncio.run(
                evidence.invoke(None, "evidence.read", {"evidenceId": rec["evidenceId"], "attachImage": True}, ctx)
            )
            self.assertTrue(bad_read["ok"])
            self.assertFalse(bad_read["data"]["integrityOk"])
            self.assertEqual(bad_read["data"]["visualStatus"], "image_unavailable")
            self.assertEqual(bad_read["data"]["unavailableReason"], "digest_mismatch")
            self.assertFalse(bad_read["data"]["visualEvaluated"])
            self.assertNotIn("_visualAttachment", bad_read)

    def test_v02_multi_image_manifest_retry_and_text_only_degradation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            p1 = td_p / "img_a.png"
            p2 = td_p / "img_b.png"
            raw1 = _make_png(16, 16, (255, 0, 0))
            raw2 = _make_png(16, 16, (0, 255, 0))
            p1.write_bytes(raw1)
            p2.write_bytes(raw2)

            manifest = evidence.build_image_attachment_manifest(
                [p1, p2],
                attempt_id="att_1",
                evidence_ids=["ev_a", "ev_b"],
            )
            self.assertEqual(len(manifest), 2)
            self.assertEqual(manifest[0]["index"], 0)
            self.assertEqual(manifest[0]["evidenceId"], "ev_a")
            self.assertEqual(manifest[0]["sha256"], hashlib.sha256(raw1).hexdigest())
            self.assertEqual(manifest[1]["index"], 1)
            self.assertEqual(manifest[1]["evidenceId"], "ev_b")
            self.assertEqual(manifest[1]["sha256"], hashlib.sha256(raw2).hexdigest())
            self.assertNotEqual(manifest[0]["sha256"], manifest[1]["sha256"])

            # Attempt 1 fails -> attempted_failed; Attempt 2 succeeds -> model_evaluated
            # Attempt 1 MUST stay attempted_failed!
            ledger = evidence.VisualAttemptLedger()
            a1 = ledger.record_attempt("att_1", manifest=manifest, supports_vision=True, request_succeeded=False, error="502")
            self.assertEqual(a1["visualState"], "attempted_failed")
            self.assertFalse(a1["evaluated"])
            self.assertFalse(ledger.evaluated_for("ev_a"))

            a2 = ledger.record_attempt("att_2", manifest=manifest, supports_vision=True, request_succeeded=True, claimed_evidence_ids=["ev_a", "ev_b"])
            self.assertEqual(a2["visualState"], "model_evaluated")
            self.assertTrue(a2["evaluated"])
            self.assertEqual(ledger.get_attempt("att_1")["visualState"], "attempted_failed")
            self.assertTrue(ledger.evaluated_for("ev_a"))
            self.assertTrue(ledger.evaluated_for("ev_b"))

            # Text-only provider retry -> explicit image_unavailable, never evaluated
            a3 = ledger.record_attempt("att_3", manifest=manifest, supports_vision=False, request_succeeded=True)
            self.assertEqual(a3["visualState"], "image_unavailable")
            self.assertTrue(a3["degraded"])
            self.assertFalse(a3["evaluated"])

            # Provider.ask real wiring: failed API call attaches attempted_failed receipt
            engine_vis = {"openaiApiKey": "k", "openaiBaseUrl": "https://example.invalid/v1", "openaiModel": "gpt-4o"}
            prov_vis = providers.Provider(engine_vis, "openai_compat", "gpt-4o", "medium")
            with mock.patch.object(m_mod.OpenAICompatAdapter, "chat", side_effect=RuntimeError("502 bad gateway")):
                with self.assertRaises(RuntimeError) as ctx_err:
                    asyncio.run(prov_vis.ask("sys", "hi", (p1, p2), attempt_id="att_fail", evidence_ids=["ev_a", "ev_b"]))
            rec_fail = getattr(ctx_err.exception, "visual_receipt")
            self.assertEqual(rec_fail["attemptId"], "att_fail")
            self.assertEqual(rec_fail["visualState"], "attempted_failed")
            self.assertFalse(rec_fail["evaluated"])
            self.assertEqual([x["index"] for x in rec_fail["images"]], [0, 1])

            # Retry succeeds -> model_evaluated with exact per-image hashes
            async def _ok_chat(self_adapter, *, messages, tools=None, timeout=240.0, max_429_retries=0):
                return {"model": "gpt-4o", "choices": [{"message": {"content": "ok"}}]}

            with mock.patch.object(m_mod.OpenAICompatAdapter, "chat", new=_ok_chat):
                ok_res = asyncio.run(prov_vis.ask("sys", "hi", (p1, p2), attempt_id="att_ok", evidence_ids=["ev_a", "ev_b"]))
            rec_ok = ok_res["visualReceipt"]
            self.assertEqual(rec_ok["attemptId"], "att_ok")
            self.assertEqual(rec_ok["visualState"], "model_evaluated")
            self.assertTrue(rec_ok["evaluated"])
            self.assertEqual(rec_ok["submittedEvidenceIds"], ["ev_a", "ev_b"])

            # Non-vision provider must reject images with image_unavailable receipt
            engine_txt = {"openaiApiKey": "k", "openaiBaseUrl": "https://example.invalid/v1", "openaiModel": "deepseek-reasoner"}
            prov_txt = providers.Provider(engine_txt, "openai_compat", "deepseek-reasoner", "medium")
            self.assertFalse(prov_txt.supports_images())
            self.assertEqual(prov_txt.describe_visual_capability()["degradedStatus"], "image_unavailable")
            with self.assertRaises(ValueError) as txt_err:
                asyncio.run(prov_txt.ask("sys", "hi", (p1,), attempt_id="att_txt", evidence_ids=["ev_a"]))
            rec_txt = getattr(txt_err.exception, "visual_receipt")
            self.assertEqual(rec_txt["visualState"], "image_unavailable")
            self.assertTrue(rec_txt["degraded"])
            self.assertFalse(rec_txt["evaluated"])

            # Missing image file MUST fail instead of silently sending text-only
            missing_p = td_p / "does_not_exist.png"
            with self.assertRaises(ValueError) as miss_err:
                asyncio.run(prov_vis.ask("sys", "hi", (missing_p,), attempt_id="att_miss", evidence_ids=["ev_missing"]))
            rec_miss = getattr(miss_err.exception, "visual_receipt")
            self.assertEqual(rec_miss["visualState"], "image_unavailable")
            self.assertFalse(rec_miss["evaluated"])
            self.assertEqual(rec_miss["images"][0]["unavailableReason"], "missing_file")

    def test_b1_01_image_specs_sha256_mismatch_and_immutable_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "frame.png"
            red_bytes = _make_png(16, 16, (255, 0, 0))
            blue_bytes = _make_png(16, 16, (0, 0, 255))
            p.write_bytes(red_bytes)
            red_sha = hashlib.sha256(red_bytes).hexdigest()
            blue_sha = hashlib.sha256(blue_bytes).hexdigest()

            engine_vis = {"openaiApiKey": "k", "openaiBaseUrl": "https://example.invalid/v1", "openaiModel": "gpt-4o"}
            prov = providers.Provider(engine_vis, "openai_compat", "gpt-4o", "medium")

            # 1) Mutate file BEFORE ask -> sha256_mismatch, zero calls to _api
            p.write_bytes(blue_bytes)
            api_calls: list[list[str]] = []

            async def _spy_api(system, prompt, images):
                api_calls.append([hashlib.sha256(Path(x).read_bytes()).hexdigest() for x in images])
                return {"text": "ok"}

            prov._api = _spy_api  # type: ignore[method-assign]
            with self.assertRaises(ValueError) as err_ctx:
                asyncio.run(
                    prov.ask(
                        "sys",
                        "check",
                        image_specs=[{"path": str(p), "evidenceId": "ev_red", "sha256": red_sha, "bytes": len(red_bytes)}],
                        attempt_id="att_mismatch",
                    )
                )
            self.assertEqual(api_calls, [])
            rec = getattr(err_ctx.exception, "visual_receipt")
            self.assertEqual(rec["visualState"], "image_unavailable")
            self.assertFalse(rec["evaluated"])
            self.assertEqual(rec["reason"], "sha256_mismatch")
            self.assertEqual(rec["reasonCode"], "sha256_mismatch")
            self.assertEqual(rec["submittedEvidenceIds"], [])
            self.assertEqual(rec["images"][0]["unavailableReason"], "sha256_mismatch")
            self.assertEqual(rec["images"][0]["expectedSha256"], red_sha)
            self.assertEqual(rec["images"][0]["sha256"], blue_sha)

            # 2) Verified snapshot isolation: temp file passed to _api is decoupled from original path
            p.write_bytes(red_bytes)
            captured_paths: list[Path] = []
            captured_shas: list[str] = []

            async def _mutate_during_api(system, prompt, images):
                p.write_bytes(blue_bytes)
                for item in images:
                    ip = Path(item)
                    captured_paths.append(ip)
                    captured_shas.append(hashlib.sha256(ip.read_bytes()).hexdigest())
                return {"text": "ok"}

            prov._api = _mutate_during_api  # type: ignore[method-assign]
            ok_res = asyncio.run(
                prov.ask(
                    "sys",
                    "check",
                    image_specs=[{"path": str(p), "evidenceId": "ev_red", "sha256": red_sha, "bytes": len(red_bytes)}],
                    attempt_id="att_iso",
                )
            )
            self.assertEqual(captured_shas, [red_sha])
            self.assertNotEqual(captured_paths[0].resolve(), p.resolve())
            self.assertFalse(captured_paths[0].exists(), "Temp snapshot dir must be cleaned up")
            vrec = ok_res["visualReceipt"]
            self.assertEqual(vrec["attemptId"], "att_iso")
            self.assertEqual(vrec["visualState"], "model_evaluated")
            self.assertTrue(vrec["evaluated"])
            self.assertEqual(vrec["submittedEvidenceIds"], ["ev_red"])
            self.assertEqual(vrec["images"][0]["sha256"], red_sha)

    def test_v03_n20_cross_evidence_claim_and_text_only_retry_never_evaluated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            img1 = _make_png(20, 20, (10, 10, 200))
            ev1 = evidence.save_screenshot_evidence(data_dir, "p1", "s1", "r1", img1)

            # Text-only retry after failed image attempt MUST NOT mark ev1 as evaluated
            ledger = evidence.VisualAttemptLedger()
            manifest = evidence.build_image_attachment_manifest([ev1["path"]], attempt_id="att_1", evidence_ids=[ev1["evidenceId"]])
            ledger.record_attempt("att_1", manifest=manifest, supports_vision=True, request_succeeded=False, error="timeout")
            r_txt = ledger.record_attempt("att_2", manifest=[], supports_vision=True, request_succeeded=True, claimed_evidence_ids=[ev1["evidenceId"]])
            self.assertEqual(r_txt["visualState"], "no_image")
            self.assertFalse(r_txt["evaluated"])
            self.assertFalse(ledger.evaluated_for(ev1["evidenceId"]))

            # Claiming another evidenceId not in submitted images -> attempted_failed / evidence_id_mismatch
            r_bad = ledger.record_attempt(
                "att_3",
                manifest=manifest,
                supports_vision=True,
                request_succeeded=True,
                claimed_evidence_ids=["ev_other_unsubmitted"],
            )
            self.assertEqual(r_bad["visualState"], "attempted_failed")
            self.assertFalse(r_bad["evaluated"])
            self.assertEqual(r_bad["reasonCode"], "evidence_id_mismatch")
            self.assertEqual(r_bad["mismatchedEvidenceIds"], ["ev_other_unsubmitted"])
            self.assertFalse(ledger.evaluated_for(ev1["evidenceId"]))
            self.assertFalse(ledger.evaluated_for("ev_other_unsubmitted"))

            # Missing backing file in evidence.read -> image_unavailable, no attachment
            Path(ev1["path"]).unlink()
            ctx = {"dataDir": str(data_dir), "projectId": "p1", "sessionId": "s1", "runId": "r1"}
            res_missing = asyncio.run(
                evidence.invoke(None, "evidence.read", {"evidenceId": ev1["evidenceId"], "attachImage": True}, ctx)
            )
            self.assertTrue(res_missing["ok"])
            self.assertEqual(res_missing["data"]["visualStatus"], "image_unavailable")
            self.assertEqual(res_missing["data"]["unavailableReason"], "file_missing")
            self.assertFalse(res_missing["data"]["visualEvaluated"])
            self.assertNotIn("_visualAttachment", res_missing)


# ---------------------------------------------------------------------------
# B2: Inverse Transform, Disambiguation & Stale-Frame Hard Gates (J05, V04-V08, N05-N06)
# ---------------------------------------------------------------------------

class TestB2InverseTransformAndGates(unittest.TestCase):
    def test_v04_nine_point_grid_crop_letterbox_dpi_dual_screen_and_toolbar_rejection(self) -> None:
        uv_grid = [(u, v) for v in (0.0, 0.5, 1.0) for u in (0.0, 0.5, 1.0)]

        # 1) Full window 9-point
        for u, v in uv_grid:
            res = viewport_stream.map_subimage_point_to_viewport_uv(
                (u * 1280.0, v * 720.0),
                original_size_px=(1280, 720),
                viewport_rect_px=(0, 0, 1280, 720),
                crop_rect_px=(0, 0, 1280, 720),
                subimage_size_px=(1280, 720),
            )
            self.assertTrue(res["ok"], res)
            self.assertAlmostEqual(res["uv"][0], u, places=5)
            self.assertAlmostEqual(res["uv"][1], v, places=5)

        # 2) Auto/custom crop with Studio ribbon & side panels + resized subimage
        orig_sz = (1920, 1080)
        vp_rect = (200.0, 140.0, 1280.0, 720.0)
        crop_rect = (200.0, 140.0, 1280.0, 720.0)
        sub_sz = (640, 360)
        for u, v in uv_grid:
            res = viewport_stream.map_subimage_point_to_viewport_uv(
                (u * sub_sz[0], v * sub_sz[1]),
                original_size_px=orig_sz,
                viewport_rect_px=vp_rect,
                crop_rect_px=crop_rect,
                subimage_size_px=sub_sz,
            )
            self.assertTrue(res["ok"], res)
            self.assertAlmostEqual(res["uv"][0], u, places=5)
            self.assertAlmostEqual(res["uv"][1], v, places=5)

        # 3) Letterbox/pillarbox black bars inside subimage: black bar rejected, content 9-point exact
        content_rect = (80.0, 40.0, 640.0, 360.0)
        sub_lb = (800, 440)
        bar_left = viewport_stream.map_subimage_point_to_viewport_uv(
            (20.0, 220.0),
            original_size_px=orig_sz,
            viewport_rect_px=vp_rect,
            crop_rect_px=crop_rect,
            subimage_size_px=sub_lb,
            content_rect_px=content_rect,
        )
        self.assertFalse(bar_left["ok"])
        self.assertEqual(bar_left["errorCode"], "OUT_OF_VIEWPORT")
        self.assertEqual(bar_left["subError"], "LETTERBOX")

        bar_top = viewport_stream.map_subimage_point_to_viewport_uv(
            (400.0, 10.0),
            original_size_px=orig_sz,
            viewport_rect_px=vp_rect,
            crop_rect_px=crop_rect,
            subimage_size_px=sub_lb,
            content_rect_px=content_rect,
        )
        self.assertFalse(bar_top["ok"])
        self.assertEqual(bar_top["subError"], "LETTERBOX")

        for u, v in uv_grid:
            res = viewport_stream.map_subimage_point_to_viewport_uv(
                (content_rect[0] + u * content_rect[2], content_rect[1] + v * content_rect[3]),
                original_size_px=orig_sz,
                viewport_rect_px=vp_rect,
                crop_rect_px=crop_rect,
                subimage_size_px=sub_lb,
                content_rect_px=content_rect,
            )
            self.assertTrue(res["ok"], res)
            self.assertAlmostEqual(res["uv"][0], u, places=5)
            self.assertAlmostEqual(res["uv"][1], v, places=5)

        # 4) DPI / Retina logical-to-physical scaling (1.25x, 1.5x, 2.0x)
        for dpi in (1.25, 1.5, 2.0):
            logical_pt = ((320.0) / dpi, (180.0) / dpi)
            res = viewport_stream.map_subimage_point_to_viewport_uv(
                logical_pt,
                original_size_px=orig_sz,
                viewport_rect_px=vp_rect,
                crop_rect_px=crop_rect,
                subimage_size_px=sub_sz,
                dpi_scale=dpi,
                point_in_logical_px=True,
            )
            self.assertTrue(res["ok"], res)
            self.assertAlmostEqual(res["uv"][0], 0.5, places=5)
            self.assertAlmostEqual(res["uv"][1], 0.5, places=5)
            self.assertEqual(res["dpiScale"], dpi)

        # 5) Dual-screen negative monitor origin (left display at x=-1920, y=-100)
        ds_res = viewport_stream.map_screen_point_to_viewport_uv(
            (-1920.0 + 320.0, -100.0 + 180.0),
            window_origin_px=(-1920.0, -100.0),
            original_size_px=orig_sz,
            viewport_rect_px=vp_rect,
            crop_rect_px=crop_rect,
            subimage_size_px=sub_sz,
        )
        self.assertTrue(ds_res["ok"], ds_res)
        self.assertAlmostEqual(ds_res["uv"][0], 0.5, places=5)
        self.assertAlmostEqual(ds_res["uv"][1], 0.5, places=5)

        # 6) Studio top toolbar click on full window strictly rejected
        toolbar = viewport_stream.map_subimage_point_to_viewport_uv(
            (400.0, 50.0),
            original_size_px=orig_sz,
            viewport_rect_px=vp_rect,
            crop_rect_px=(0.0, 0.0, 1920.0, 1080.0),
            subimage_size_px=orig_sz,
        )
        self.assertFalse(toolbar["ok"])
        self.assertEqual(toolbar["errorCode"], "OUT_OF_VIEWPORT")

    def test_v05_n05_disambiguation_levels_forged_pick_and_rebuilt_sibling(self) -> None:
        bridge = _FakeBridge(
            responses=[
                _pick_response(inst_id="gc_lamp_a", handle="debug:h_a", part_id="gc_bulb_a", part_handle="debug:hb_a"),
                _pick_response(inst_id="gc_lamp_b", handle="debug:h_b", part_id="gc_bulb_b", part_handle="debug:hb_b"),
                {"ok": False, "error": "AMBIGUOUS_TARGET", "matchCount": 2},
            ]
        )
        mgr = viewport_stream.ViewportStreamManager(bridge)
        snap = _ingest(mgr, cam=_cam())

        # Verified pick for sibling A
        res_a = asyncio.run(mgr.pick_at_uv(0.4, 0.5, frame_id=snap["frameId"], generation=snap["generation"]))
        self.assertTrue(res_a["ok"])
        self.assertTrue(res_a["writeAuthorized"])
        pick_id_a = res_a["pick"]["pickId"]

        # Level switch part/nearest/outer uses exact verified handle for that level
        hl_part = mgr.set_local_highlight({
            "pickId": pick_id_a,
            "fullName": "Workspace.Street.Lamp.Bulb",
            "hitPart": "Workspace.Street.Lamp.Bulb",
            "hitPartId": "gc_bulb_a",
            "nearestModel": "Workspace.Street.Lamp",
            "nearestModelId": "gc_lamp_a",
            "outerModel": "Workspace.Street.Lamp",
            "outerModelId": "gc_lamp_a",
            "level": "part",
        })
        assert hl_part is not None
        self.assertTrue(hl_part["verified"])
        self.assertTrue(hl_part["handleVerified"])
        self.assertTrue(hl_part["writeAuthorized"])
        self.assertEqual(hl_part["instanceHandle"], "debug:hb_a")

        # Forged pickId -> zero write authorization & empty handles
        hl_forged = mgr.set_local_highlight({
            "pickId": "pick_forged_999",
            "fullName": "Workspace.Street.Lamp",
            "instanceId": "gc_lamp_a",
            "instanceHandle": "debug:forged",
            "level": "outer",
        })
        assert hl_forged is not None
        self.assertFalse(hl_forged["verified"])
        self.assertFalse(hl_forged["handleVerified"])
        self.assertFalse(hl_forged["writeAuthorized"])
        self.assertEqual(hl_forged["instanceHandle"], "")
        self.assertEqual(hl_forged["pickRejectedReason"], "INVALID_OR_STALE_PICK_ID")

        # Rebuilt same-name sibling with new instanceId -> old pickId MUST NOT authorize
        hl_rebuilt = mgr.set_local_highlight({
            "pickId": pick_id_a,
            "fullName": "Workspace.Street.Lamp",
            "hitPart": "Workspace.Street.Lamp.Bulb",
            "hitPartId": "gc_bulb_rebuilt",
            "nearestModel": "Workspace.Street.Lamp",
            "nearestModelId": "gc_lamp_rebuilt",
            "outerModel": "Workspace.Street.Lamp",
            "outerModelId": "gc_lamp_rebuilt",
            "instanceId": "gc_lamp_rebuilt",
            "level": "outer",
        })
        assert hl_rebuilt is not None
        self.assertFalse(hl_rebuilt["verified"])
        self.assertFalse(hl_rebuilt["writeAuthorized"])
        self.assertEqual(hl_rebuilt["instanceHandle"], "")

        # Verified pick for sibling B stays distinct from A
        res_b = asyncio.run(mgr.pick_at_uv(0.6, 0.5, frame_id=snap["frameId"], generation=snap["generation"]))
        self.assertTrue(res_b["ok"])
        self.assertEqual(res_b["pick"]["instanceHandle"], "debug:h_b")
        self.assertNotEqual(res_b["pick"]["pickId"], pick_id_a)

        # sync_selection_to_studio with path-only ambiguous name refuses to guess first sibling
        amb_sync = asyncio.run(mgr.sync_selection_to_studio(full_name="Workspace.Street.Lamp"))
        self.assertFalse(amb_sync["ok"])
        self.assertEqual(amb_sync["error"], "AMBIGUOUS_TARGET")
        self.assertIn("ambiguousCount", bridge.calls[-1])

    def test_v06_v08_n06_stale_crop_disconnect_switch_image_only_and_camera_gates(self) -> None:
        # cameras_drifted must fail closed on missing/partial/NaN camera
        self.assertTrue(viewport_stream.cameras_drifted(None, _cam()))
        self.assertTrue(viewport_stream.cameras_drifted(_cam(), {"position": [0, 0, 0]}))
        self.assertTrue(viewport_stream.cameras_drifted(_cam(pos=[math.nan, 0, 0]), _cam()))
        self.assertFalse(viewport_stream.cameras_drifted(_cam(), {"position": [0, 10, 20], "lookAt": [0, 10, 19], "fov": 70, "viewportSize": [1280, 720]}))

        # 1) image_only frame rejects pick without calling Studio bridge
        bridge = _FakeBridge(responses=[_pick_response(camera=_cam(pos=[50.0, 10.0, 20.0]))])
        mgr = viewport_stream.ViewportStreamManager(bridge)
        snap_img_only = _ingest(mgr, cam=None)
        self.assertEqual(snap_img_only["alignment"], "image_only")
        res_io = asyncio.run(mgr.pick_at_uv(0.5, 0.5, frame_id=snap_img_only["frameId"], generation=snap_img_only["generation"]))
        self.assertFalse(res_io["ok"])
        self.assertFalse(res_io["writeAuthorized"])
        self.assertEqual(res_io["errorCode"], "IMAGE_ONLY_FRAME")
        self.assertEqual(len(bridge.calls), 0)

        # Incomplete camera snapshot is downgraded to image_only
        snap_inc = _ingest(mgr, cam={"position": [0, 10, 20], "lookVector": [0, 0, -1]})
        self.assertEqual(snap_inc["alignment"], "image_only")
        auth_inc = mgr.is_frame_write_authorized(snap_inc["frameId"], generation=snap_inc["generation"])
        self.assertFalse(auth_inc["authorized"])
        self.assertEqual(auth_inc["reasonCode"], "IMAGE_ONLY_FRAME")

        # 2) Valid frame, live camera drifted -> CAMERA_DRIFTED
        snap_ok = _ingest(mgr, cam=_cam())
        self.assertTrue(mgr.is_frame_write_authorized(snap_ok["frameId"], generation=snap_ok["generation"])["authorized"])
        res_drift = asyncio.run(mgr.pick_at_uv(0.5, 0.5, frame_id=snap_ok["frameId"], generation=snap_ok["generation"]))
        self.assertFalse(res_drift["ok"])
        self.assertFalse(res_drift["writeAuthorized"])
        self.assertEqual(res_drift["errorCode"], "CAMERA_DRIFTED")

        # 3) Live camera missing -> CAMERA_METADATA_MISSING
        bridge.responses.append(_pick_response(camera={}))
        res_nocam = asyncio.run(mgr.pick_at_uv(0.5, 0.5, frame_id=snap_ok["frameId"], generation=snap_ok["generation"]))
        self.assertFalse(res_nocam["ok"])
        self.assertFalse(res_nocam["writeAuthorized"])
        self.assertEqual(res_nocam["errorCode"], "CAMERA_METADATA_MISSING")

        # 4) Crop rect outside captured frame crop -> CROP_CHANGED
        mgr._crop_mode = "custom"
        mgr._custom_crop = (0.2, 0.2, 0.5, 0.5)
        mgr._ingest_bgr_frame(np.full((200, 400, 3), 90, dtype=np.uint8), 0.0)
        snap_crop = mgr.get_latest_frame_snapshot()
        assert snap_crop is not None
        res_crop = asyncio.run(
            mgr.pick_at_uv(
                0.0,
                0.0,
                frame_id=snap_crop["frameId"],
                generation=snap_crop["generation"],
                subimage_point_px=(10, 10),
                crop_rect_px=(0, 0, 400, 200),
            )
        )
        self.assertFalse(res_crop["ok"])
        self.assertFalse(res_crop["writeAuthorized"])
        self.assertEqual(res_crop["errorCode"], "CROP_CHANGED")

        # 5) Changing crop_mode bumps generation and invalidates old frame
        old_gen = snap_crop["generation"]
        mgr.update_config(crop_mode="full")
        self.assertIsNone(mgr.get_frame(snap_crop["frameId"], generation=old_gen))
        self.assertFalse(mgr.is_frame_write_authorized(snap_crop["frameId"], generation=old_gen)["authorized"])

        # 6) Studio switch and disconnect invalidate frames/picks/highlights
        snap_s1 = _ingest(mgr, cam=_cam())
        mgr.notify_studio_switched("studio_1")
        snap_s1 = _ingest(mgr, cam=_cam())
        self.assertTrue(mgr.is_frame_write_authorized(snap_s1["frameId"], generation=snap_s1["generation"], studio_id="studio_1")["authorized"])
        self.assertFalse(mgr.is_frame_write_authorized(snap_s1["frameId"], generation=snap_s1["generation"], studio_id="studio_2")["authorized"])
        mgr.notify_studio_switched("studio_2")
        self.assertIsNone(mgr.get_frame(snap_s1["frameId"], generation=snap_s1["generation"]))

        snap_s2 = _ingest(mgr, cam=_cam())
        mgr.handle_studio_disconnect("lost_connection")
        self.assertIsNone(mgr.get_frame(snap_s2["frameId"], generation=snap_s2["generation"]))

        # 7) Expired frame and minimized window denied
        snap_exp = _ingest(mgr, cam=_cam())
        mgr._frame_ring[snap_exp["frameId"]]["capturedAt"] = time.time() - 30.0
        self.assertEqual(
            mgr.is_frame_write_authorized(snap_exp["frameId"], generation=snap_exp["generation"], max_age_sec=5.0)["reasonCode"],
            "FRAME_EXPIRED",
        )
        mgr._window_info = {"found": True, "minimized": True}
        self.assertEqual(
            mgr.is_frame_write_authorized(snap_exp["frameId"], generation=snap_exp["generation"])["reasonCode"],
            "STUDIO_MINIMIZED",
        )

    def test_v07_superseded_pick_returns_stale_and_does_not_overwrite_highlight(self) -> None:
        bridge = _FakeBridge(
            responses=[
                _pick_response(inst_id="gc_old", handle="debug:h_old"),
                _pick_response(inst_id="gc_new", handle="debug:h_new"),
            ],
            delay_sec=0.04,
        )
        mgr = viewport_stream.ViewportStreamManager(bridge)
        snap = _ingest(mgr, cam=_cam())

        async def _race() -> tuple[dict[str, Any], dict[str, Any]]:
            t1 = mgr.begin_pick_request()
            task1 = asyncio.create_task(
                mgr.pick_at_uv(0.2, 0.5, frame_id=snap["frameId"], generation=snap["generation"], _preallocated_ticket=t1)
            )
            await asyncio.sleep(0.01)
            t2 = mgr.begin_pick_request()
            res2 = await mgr.pick_at_uv(0.8, 0.5, frame_id=snap["frameId"], generation=snap["generation"], _preallocated_ticket=t2)
            res1 = await task1
            return res1, res2

        r1, r2 = asyncio.run(_race())
        self.assertFalse(r1["ok"])
        self.assertTrue(r1.get("stale"))
        self.assertEqual(r1["errorCode"], "STALE_PICK")
        self.assertTrue(r2["ok"])
        hl = mgr.get_local_highlight()
        assert hl is not None
        self.assertEqual(hl["instanceId"], "gc_new")
        self.assertEqual(hl["instanceHandle"], "debug:h_new")

    def test_b2_01_same_gen_new_frame_reprojects_and_screen_point_path(self) -> None:
        cam = _cam()

        def _advance_frame_and_pick(_code: str) -> dict[str, Any]:
            # Simulate a newer same-generation frame arriving during raycast
            _ingest(mgr, cam=cam, val=120)
            return _pick_response(inst_id="gc_lamp_7", handle="debug:h_7", camera=cam)

        bridge = _FakeBridge(responses=[_advance_frame_and_pick, _pick_response(inst_id="gc_lamp_ds", handle="debug:h_ds", camera=cam)])
        mgr = viewport_stream.ViewportStreamManager(bridge)
        snap7 = _ingest(mgr, cam=cam, val=80)
        res = asyncio.run(mgr.pick_at_uv(0.5, 0.5, frame_id=snap7["frameId"], generation=snap7["generation"]))
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["reprojected"])
        self.assertEqual(res["boundFrameId"], snap7["frameId"])
        self.assertGreater(res["currentFrameId"], snap7["frameId"])
        self.assertEqual(res["generation"], snap7["generation"])
        self.assertTrue(res["writeAuthorized"])
        hl = mgr.get_local_highlight()
        assert hl is not None
        self.assertEqual(hl["instanceId"], "gc_lamp_7")

        # Screen-point pick path with negative dual-monitor origin invokes map_screen_point_to_viewport_uv
        snap_ds = _ingest(mgr, cam=cam, h=180, w=320, val=90)
        res_ds = asyncio.run(
            mgr.pick_at_uv(
                0.0,
                0.0,
                frame_id=snap_ds["frameId"],
                generation=snap_ds["generation"],
                screen_point_px=(-1920.0 + 160.0, -50.0 + 90.0),
                window_origin_px=(-1920.0, -50.0),
            )
        )
        self.assertTrue(res_ds["ok"], res_ds)
        self.assertIn("vs.X * 0.500000, vs.Y * 0.500000", bridge.calls[-1])

        # status() exposes generation, studioId, renderedFrameSeq, frameHash
        st = mgr.status()
        self.assertEqual(st["generation"], snap_ds["generation"])
        self.assertEqual(st["renderedFrameSeq"], snap_ds["renderedFrameSeq"])
        self.assertEqual(st["frameHash"], snap_ds["frameHash"])

        # WS studio_switched and studio_disconnected bump generation and send clearHighlight=True
        async def _ws_switch_and_disconnect() -> list[dict[str, Any]]:
            q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
            sent: list[dict[str, Any]] = []

            class _FakeWS:
                async def accept(self) -> None:
                    pass

                async def receive_json(self) -> dict[str, Any]:
                    item = await q.get()
                    if item.get("_close"):
                        raise RuntimeError("close")
                    return item

                async def send_json(self, data: dict[str, Any]) -> None:
                    sent.append(data)

                async def send_bytes(self, _data: bytes) -> None:
                    pass

            mgr.start = lambda: None  # type: ignore[method-assign]
            mgr._stop_if_idle = lambda: None  # type: ignore[method-assign]
            ws_task = asyncio.create_task(mgr.handle_websocket(_FakeWS()))
            await asyncio.sleep(0.02)
            gen_before = mgr._generation
            await q.put({"type": "studio_switched", "studioId": "studio_B"})
            await asyncio.sleep(0.02)
            gen_after_sw = mgr._generation
            self.assertGreater(gen_after_sw, gen_before)
            await q.put({"type": "studio_disconnected", "reason": "closed"})
            await asyncio.sleep(0.02)
            self.assertGreater(mgr._generation, gen_after_sw)
            await q.put({"_close": True})
            await asyncio.wait_for(ws_task, timeout=2.0)
            return sent

        ws_msgs = asyncio.run(_ws_switch_and_disconnect())
        sw_ack = next(m for m in ws_msgs if m.get("type") == "studio_switched_ack")
        dc_ack = next(m for m in ws_msgs if m.get("type") == "studio_disconnected_ack")
        self.assertTrue(sw_ack["clearHighlight"])
        self.assertTrue(dc_ack["clearHighlight"])


# ---------------------------------------------------------------------------
# B3: Before/After Visual Comparison Comparability (V09-V10)
# ---------------------------------------------------------------------------

class TestB3ComparisonComparability(unittest.TestCase):
    def test_v09_v10_comparability_matrix(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            ctx = {"dataDir": str(data_dir), "projectId": "p1", "sessionId": "s1", "runId": "r1"}
            png1 = _make_png(32, 32, (20, 20, 20))
            png2 = _make_png(32, 32, (200, 120, 40))
            cam_a = _cam(pos=[0.0, 10.0, 20.0])
            cam_b = _cam(pos=[5.0, 10.0, 20.0])

            t0 = 1_700_000_000.0
            ev_before = evidence.save_screenshot_evidence(
                data_dir, "p1", "s1", "r1", png1,
                studio_id="st1", scene_identity_key="sc1", generation=1,
                frame_id=10, source_sequence=10, camera=cam_a, captured_at=t0,
            )
            ev_after_ok = evidence.save_screenshot_evidence(
                data_dir, "p1", "s1", "r1", png2,
                studio_id="st1", scene_identity_key="sc1", generation=1,
                frame_id=12, source_sequence=12, camera=cam_a, captured_at=t0 + 1.0,
            )
            ev_after_same_pixels = evidence.save_screenshot_evidence(
                data_dir, "p1", "s1", "r1", png1,
                studio_id="st1", scene_identity_key="sc1", generation=1,
                frame_id=13, source_sequence=13, camera=cam_a, captured_at=t0 + 2.0,
            )
            ev_after_cam_moved = evidence.save_screenshot_evidence(
                data_dir, "p1", "s1", "r1", png2,
                studio_id="st1", scene_identity_key="sc1", generation=1,
                frame_id=14, source_sequence=14, camera=cam_b, captured_at=t0 + 3.0,
            )
            ev_after_no_cam = evidence.save_screenshot_evidence(
                data_dir, "p1", "s1", "r1", png2,
                studio_id="st1", scene_identity_key="sc1", generation=1,
                frame_id=15, source_sequence=15, camera=None, captured_at=t0 + 4.0,
            )
            ev_after_late_time = evidence.save_screenshot_evidence(
                data_dir, "p1", "s1", "r1", png2,
                studio_id="st1", scene_identity_key="sc1", generation=1,
                frame_id=16, source_sequence=16, camera=cam_a, captured_at=t0 - 1.0,
            )
            ev_after_older_fid = evidence.save_screenshot_evidence(
                data_dir, "p1", "s1", "r1", png2,
                studio_id="st1", scene_identity_key="sc1", generation=1,
                frame_id=9, source_sequence=9, camera=cam_a, captured_at=t0 + 5.0,
            )
            ev_after_gen2 = evidence.save_screenshot_evidence(
                data_dir, "p1", "s1", "r1", png2,
                studio_id="st1", scene_identity_key="sc1", generation=2,
                frame_id=17, source_sequence=17, camera=cam_a, captured_at=t0 + 6.0,
            )
            ev_after_same_fid = evidence.save_screenshot_evidence(
                data_dir, "p1", "s1", "r1", png2,
                studio_id="st1", scene_identity_key="sc1", generation=1,
                frame_id=10, source_sequence=10, camera=cam_a, captured_at=t0 + 7.0,
            )

            async def _cmp(b_id: str, a_id: str, **extra: Any) -> dict[str, Any]:
                res = await evidence.invoke(None, "evidence.compare", {"beforeEvidenceId": b_id, "afterEvidenceId": a_id, **extra}, ctx)
                self.assertTrue(res["ok"], res)
                return res["data"]

            # 1) Valid new frame -> comparable=True & validAsVisualProof=True
            d_ok = asyncio.run(_cmp(ev_before["evidenceId"], ev_after_ok["evidenceId"]))
            self.assertTrue(d_ok["comparable"])
            self.assertTrue(d_ok["validAsVisualProof"])
            self.assertEqual(d_ok["frameStatus"], "new_frame")
            self.assertEqual(d_ok["temporalStatus"], "monotonic")
            self.assertFalse(d_ok["sameFrame"])

            # 2) Same evidenceId -> comparable=False, same_frame
            d_self = asyncio.run(_cmp(ev_before["evidenceId"], ev_before["evidenceId"]))
            self.assertFalse(d_self["comparable"])
            self.assertFalse(d_self["validAsVisualProof"])
            self.assertTrue(d_self["sameFrame"])
            self.assertEqual(d_self["comparabilityReason"], "same_frame")

            # 3) Different evidenceId but same frameId -> comparable=False, same_frame
            d_same_fid = asyncio.run(_cmp(ev_before["evidenceId"], ev_after_same_fid["evidenceId"]))
            self.assertFalse(d_same_fid["comparable"])
            self.assertFalse(d_same_fid["validAsVisualProof"])
            self.assertTrue(d_same_fid["sameFrame"])
            self.assertEqual(d_same_fid["comparabilityReason"], "same_frame")

            # 4) Genuinely new frame with identical pixels -> comparable=True, changed=False, validAsVisualProof=False
            d_noop = asyncio.run(_cmp(ev_before["evidenceId"], ev_after_same_pixels["evidenceId"]))
            self.assertTrue(d_noop["comparable"])
            self.assertFalse(d_noop["changed"])
            self.assertTrue(d_noop["identical"])
            self.assertFalse(d_noop["validAsVisualProof"])

            # 5) Camera moved -> comparable=False, camera_mismatch
            d_cam = asyncio.run(_cmp(ev_before["evidenceId"], ev_after_cam_moved["evidenceId"]))
            self.assertFalse(d_cam["comparable"])
            self.assertFalse(d_cam["validAsVisualProof"])
            self.assertEqual(d_cam["comparabilityReason"], "camera_mismatch")

            # 6) Missing camera -> comparable=False, camera_metadata_missing
            d_nocam = asyncio.run(_cmp(ev_before["evidenceId"], ev_after_no_cam["evidenceId"]))
            self.assertFalse(d_nocam["comparable"])
            self.assertFalse(d_nocam["validAsVisualProof"])
            self.assertEqual(d_nocam["comparabilityReason"], "camera_metadata_missing")

            # 7) Late arrival (after.capturedAt < before.capturedAt) -> comparable=False, non_monotonic_time
            d_late = asyncio.run(_cmp(ev_before["evidenceId"], ev_after_late_time["evidenceId"]))
            self.assertFalse(d_late["comparable"])
            self.assertFalse(d_late["validAsVisualProof"])
            self.assertEqual(d_late["temporalStatus"], "non_monotonic")
            self.assertEqual(d_late["comparabilityReason"], "non_monotonic_time")

            # 8) Older frameId arrived late -> comparable=False, older_frame
            d_old = asyncio.run(_cmp(ev_before["evidenceId"], ev_after_older_fid["evidenceId"]))
            self.assertFalse(d_old["comparable"])
            self.assertFalse(d_old["validAsVisualProof"])
            self.assertEqual(d_old["frameStatus"], "older_frame")
            self.assertEqual(d_old["comparabilityReason"], "older_frame")

            # 9) Different generation -> comparable=False, generation_mismatch
            d_gen = asyncio.run(_cmp(ev_before["evidenceId"], ev_after_gen2["evidenceId"]))
            self.assertFalse(d_gen["comparable"])
            self.assertFalse(d_gen["validAsVisualProof"])
            self.assertEqual(d_gen["comparabilityReason"], "generation_mismatch")

            # 10) V10: After manual edit bumped currentGeneration -> stale_after_generation
            d_stale = asyncio.run(_cmp(ev_before["evidenceId"], ev_after_ok["evidenceId"], currentGeneration=2))
            self.assertFalse(d_stale["comparable"])
            self.assertFalse(d_stale["validAsVisualProof"])
            self.assertEqual(d_stale["comparabilityReason"], "stale_after_generation")

            # 11) Tampered bytes on disk -> evidence_digest_mismatch
            Path(ev_after_ok["path"]).write_bytes(_make_png(32, 32, (1, 2, 3)))
            d_tamper = asyncio.run(_cmp(ev_before["evidenceId"], ev_after_ok["evidenceId"]))
            self.assertFalse(d_tamper["comparable"])
            self.assertEqual(d_tamper["integrityStatus"], "corrupted")
            self.assertEqual(d_tamper["comparabilityReason"], "evidence_digest_mismatch")

    def test_b3_01_build_visual_comparison_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            ctx = {
                "dataDir": str(data_dir),
                "projectId": "p1",
                "sessionId": "s1",
                "runId": "r1",
                "studioId": "st1",
                "sceneIdentityKey": "sc1",
                "streamGeneration": 1,
            }
            png1 = _make_png(16, 16, (10, 20, 30))
            png2 = _make_png(16, 16, (200, 100, 50))
            cam_a = _cam(pos=[0.0, 5.0, 10.0])
            cam_b = _cam(pos=[4.0, 5.0, 10.0])
            t0 = 1_700_000_000.0
            ev1 = evidence.save_screenshot_evidence(
                data_dir, "p1", "s1", "r1", png1,
                studio_id="st1", scene_identity_key="sc1", generation=1, frame_id=1, source_sequence=1, camera=cam_a, captured_at=t0,
            )
            ev2 = evidence.save_screenshot_evidence(
                data_dir, "p1", "s1", "r1", png2,
                studio_id="st1", scene_identity_key="sc1", generation=1, frame_id=2, source_sequence=2, camera=cam_a, captured_at=t0 + 1.0,
            )
            ev_cam_moved = evidence.save_screenshot_evidence(
                data_dir, "p1", "s1", "r1", png2,
                studio_id="st1", scene_identity_key="sc1", generation=1, frame_id=3, source_sequence=3, camera=cam_b, captured_at=t0 + 2.0,
            )

            # Direct lazy build from ctx + before/after ids
            vc_ok = evidence.build_visual_comparison_receipt(
                ctx,
                before_id=ev1["evidenceId"],
                after_id=ev2["evidenceId"],
                operation_id="op_123",
                before_image_url="/shots/before.png",
                after_image_url="/shots/after.png",
                diff_score=0.42,
            )
            assert vc_ok is not None
            self.assertEqual(vc_ok["operationId"], "op_123")
            self.assertTrue(vc_ok["comparable"])
            self.assertTrue(vc_ok["validAsVisualProof"])
            self.assertEqual(vc_ok["comparabilityReason"], "camera_matched")
            self.assertEqual(vc_ok["beforeEvidenceId"], ev1["evidenceId"])
            self.assertEqual(vc_ok["afterEvidenceId"], ev2["evidenceId"])
            self.assertEqual(vc_ok["beforeImageUrl"], "/shots/before.png")
            self.assertEqual(vc_ok["afterImageUrl"], "/shots/after.png")
            self.assertEqual(vc_ok["diffScore"], 0.42)
            self.assertIsNotNone(vc_ok["beforeCameraHash"])
            self.assertEqual(vc_ok["beforeCameraHash"], vc_ok["afterCameraHash"])

            # Drifted camera -> comparable=False, authorized image URLs still point to protected API route
            vc_bad = evidence.build_visual_comparison_receipt(
                ctx,
                before_id=ev1["evidenceId"],
                after_id=ev_cam_moved["evidenceId"],
                operation_id="op_124",
            )
            assert vc_bad is not None
            self.assertFalse(vc_bad["comparable"])
            self.assertFalse(vc_bad["validAsVisualProof"])
            self.assertEqual(vc_bad["comparabilityReason"], "camera_mismatch")
            self.assertTrue((vc_bad["beforeImageUrl"] or "").startswith(f"/api/agent/runtime/evidence/{ev1['evidenceId']}/image?"))
            self.assertTrue((vc_bad["afterImageUrl"] or "").startswith(f"/api/agent/runtime/evidence/{ev_cam_moved['evidenceId']}/image?"))
            self.assertIn("operation_id=op_124", vc_bad["beforeImageUrl"] or "")
            self.assertNotEqual(vc_bad["beforeCameraHash"], vc_bad["afterCameraHash"])

            # Authorized resolver verifies ownership, bytes, mimeType, and rejects cross-project/cross-session/tamper
            auth_ok = evidence.resolve_authorized_evidence_image(data_dir, ev1["evidenceId"], project_id="p1", session_id="s1")
            self.assertTrue(auth_ok["ok"])
            self.assertEqual(auth_ok["bytes"], png1)
            self.assertEqual(auth_ok["mimeType"], "image/png")

            auth_other_sess = evidence.resolve_authorized_evidence_image(data_dir, ev1["evidenceId"], project_id="p1", session_id="s2")
            self.assertFalse(auth_other_sess["ok"])
            self.assertEqual(auth_other_sess["status"], 403)
            self.assertEqual(auth_other_sess["reason"], "session_mismatch")

            auth_other_proj = evidence.resolve_authorized_evidence_image(data_dir, ev1["evidenceId"], project_id="p_other", session_id="s1")
            self.assertFalse(auth_other_proj["ok"])
            self.assertEqual(auth_other_proj["status"], 403)
            self.assertEqual(auth_other_proj["reason"], "project_mismatch")

            auth_missing = evidence.resolve_authorized_evidence_image(data_dir, "ev_does_not_exist", project_id="p1", session_id="s1")
            self.assertFalse(auth_missing["ok"])
            self.assertEqual(auth_missing["status"], 404)

            # Tampered image -> no URL emitted in comparison receipt and resolver returns 404 digest_mismatch
            Path(ev_cam_moved["path"]).write_bytes(_make_png(16, 16, (9, 9, 9)))
            vc_tampered = evidence.build_visual_comparison_receipt(
                ctx,
                before_id=ev1["evidenceId"],
                after_id=ev_cam_moved["evidenceId"],
                operation_id="op_125",
            )
            assert vc_tampered is not None
            self.assertFalse(vc_tampered["comparable"])
            self.assertIsNone(vc_tampered["afterImageUrl"])
            auth_tamper = evidence.resolve_authorized_evidence_image(data_dir, ev_cam_moved["evidenceId"], project_id="p1", session_id="s1")
            self.assertFalse(auth_tamper["ok"])
            self.assertEqual(auth_tamper["status"], 404)
            self.assertEqual(auth_tamper["reason"], "digest_mismatch")

            # Missing evidence -> returns None
            self.assertIsNone(evidence.build_visual_comparison_receipt(ctx, before_id="ev_missing", after_id=ev2["evidenceId"]))
            self.assertIsNone(evidence.build_visual_comparison_receipt(ctx, compare_result={"ok": False, "error": "nope"}))


if __name__ == "__main__":
    unittest.main()
