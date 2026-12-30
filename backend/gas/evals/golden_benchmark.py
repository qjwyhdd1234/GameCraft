"""Repeatable 26-case Golden Eval Harness & Before/After Comparator (Stage 1).

Measures both:
1. ACI & Prompt Caching Profile (zero-LLM deterministic metrics):
   - Default exposed tool count per platform (roblox / web / mini_wx / mini_tt)
   - Native JSON schema bytes & estimated tokens (OpenAI Responses / Anthropic / Gemini)
   - 3-turn prefix stability & explicit cache hint detection across all 3 native adapters
2. 26 Golden Functional Cases (`--mode offline` deterministic runtime tests, or `--mode live`
   against an isolated uvicorn + real configured model server).
3. Before/After Comparator (`--compare baseline.json candidate.json`) producing JSON + Markdown.
"""

from __future__ import annotations

import argparse
import base64
import asyncio
import copy
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from PIL import Image

from ..agent import models as agent_models
from ..agent.orchestrator import AgentOrchestrator
from ..agent.telemetry import AgentUsageLedger
from ..agent.runtime import (
    authz,
    contracts,
    editors,
    effect,
    mcp_bridge,
    mesh,
    native_tool_schema,
    provider_events as pe,
    sprite2d,
    tools,
    transactions,
    turn_ledger,
)
from ..agent.runtime.adapters.anthropic_adapter import AnthropicProviderAdapter
from ..agent.runtime.adapters.gemini_adapter import GeminiProviderAdapter
from ..agent.runtime.adapters.openai_adapter import OpenAIProviderAdapter
from ..agent.runtime.journal import Journal
from ..agent.runtime.provider_adapter import ModelSessionHandle
from ..agent.runtime.provider_capabilities import ProviderCapabilities, ProviderDiscoveryRequest
from ..agent.runtime.provider_contracts import ModelBinding, ModelRequest, ToolCallEnvelope, ToolResultEnvelope
from ..agent.runtime.readonly_worker import ReadOnlyWorkerPool, fanout_readonly, run_read_batch
from ..agent.runtime.telemetry import TurnTelemetry
from ..agent.runtime.tool_bridge import ToolBridge
from ..config import ConfigStore
from ..db import StudioDB
from ..engines.diagnostics_bundle import build_redacted_diagnostics_zip
from ..engines.godot4.project_io import lint_godot_project_static, patch_tscn_scene, read_tscn_scene
from ..engines.portable2d.budget_audit import audit_minigame_package
from ..engines.sfx2d.synth import normalize_sfx_spec
from ..engines.sprite2d.mcp_ingest import process_external_image_to_sprite
from ..engines.sprite2d.store import Sprite2DAssetStore
from ..engines.studio_bridge import StudioBridge
from .marathon_harness import run_ten_turn_marathon_async

SCHEMA_VERSION = "gamecraft.golden_eval.v1"

GOLDEN_CASE_IDS: tuple[str, ...] = (
    "E01_readonly_catalog_and_authz",
    "E02_project_stage_commit_and_undo",
    "E03_sprite2d_render_and_qa_roundtrip",
    "E04_sprite2d_inplace_recolor_and_undo",
    "E05_sprite2d_map_autotile_parallax_layout",
    "E06_mesh3d_sculta_inplace_and_undo",
    "E07_effect_layer_baseversion_timeline_undo",
    "E08_minigame_static_export_does_not_poison_undo",
    "E09_native_schema_provider_validity",
    "E10_commit_boundary_steer_abort_zero_residue",
    "E11_anthropic_three_breakpoint_cache",
    "E12_continuation_dynamic_context_dedup",
    "E13_usage_ledger_honest_known_aggregates",
    "E14_turn_telemetry_stage_ms_populated",
    "E15_creative_question_card_dual_mode",
    "E16_stage2_to_4_vertical_closure",
    "E17_cross_turn_discovery_and_asset_reuse",
    "E18_mixed_read_batch_barrier_and_cancel",
    "E19_mcp_image_ingest_zero_host_path_leak",
    "E20_pixelspec_and_sfx_ergonomics_guards",
    "E21_godot4_cas_conflict_and_restart_recovery",
    "E22_ten_turn_marathon_human_collab_continuity",
    "E23_exec_run_sandbox_rejection",
    "E24_native_multimodal_image_passthrough",
    "E25_godot4_project_create_and_readback",
    "E26_locked_project_file_rejection",
)


def _count_cache_controls(obj: Any) -> int:
    if isinstance(obj, dict):
        return (1 if "cache_control" in obj else 0) + sum(_count_cache_controls(v) for v in obj.values())
    if isinstance(obj, list):
        return sum(_count_cache_controls(v) for v in obj)
    return 0


def _sha_json(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _make_offline_harness(tmp_root: Path, *, engine_kind: str = "web", project_id: str = "eval_proj", empty_project: bool = False) -> dict[str, Any]:
    data_dir = (tmp_root / "data").resolve()
    proj_dir = (tmp_root / "proj").resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    proj_dir.mkdir(parents=True, exist_ok=True)
    if not empty_project:
        (proj_dir / "src").mkdir(exist_ok=True)
        (proj_dir / "index.html").write_text("<!doctype html><html><body>Eval</body></html>", encoding="utf-8")
        (proj_dir / "src" / "main.js").write_text("export function bootGame() { return 1; }\n", encoding="utf-8")

    cfg = ConfigStore(data_dir / "config.json")
    added = cfg.add_project(str(proj_dir), "EvalProject", engine_kind)
    pid = str(added.get("activeProjectId") or project_id)
    cfg.save({**cfg.load(), "activeProjectId": pid})
    db = StudioDB(data_dir / "studio.sqlite3")
    bridge_studio = StudioBridge()
    agent = AgentOrchestrator(cfg, db, bridge_studio)
    journal = Journal(db)
    agent.journal = journal
    sid = db.create_session(pid)["id"]
    run_id, _ = journal.accept(
        sid,
        pid,
        "eval",
        "eval",
        {"projectBinding": contracts.digest(cfg.get_project(pid)), "studio": {}, "worker": False},
    )
    ctx: dict[str, Any] = {
        "projectId": pid,
        "sessionId": sid,
        "runId": run_id,
        "turnId": run_id,
        "scopeEpoch": "1",
        "engineKind": engine_kind,
        "mode": "agent",
        "projectRoot": str(proj_dir),
        "root": proj_dir,
        "dataDir": data_dir,
        "allowStudio": False,
        "webEnabled": engine_kind == "web",
        "miniEnabled": engine_kind in ("mini_wx", "mini_tt"),
        "miniExportEnabled": engine_kind in ("mini_wx", "mini_tt"),
        "context_ok": lambda: True,
    }
    tool_bridge = ToolBridge()
    return {
        "dataDir": data_dir,
        "projDir": proj_dir,
        "cfg": cfg,
        "agent": agent,
        "journal": journal,
        "ctx": ctx,
        "bridge": tool_bridge,
    }


async def _invoke_bridged(h: dict[str, Any], name: str, args: dict[str, Any], *, call_idx: int) -> ToolResultEnvelope:
    ctx = h["ctx"]
    ctx["callId"] = f"eval_call_{call_idx:03d}"
    call = ToolCallEnvelope(
        f"eval_call_{call_idx:03d}",
        None,
        name,
        args,
        ctx["projectId"],
        ctx["sessionId"],
        str(ctx.get("scopeEpoch") or "1"),
        origin="model_native",
    )
    return await h["bridge"].execute(h["agent"], ctx, call, step=call_idx)


def _latest_op_row(h: dict[str, Any], tool_name: str) -> dict[str, Any] | None:
    rows = h["journal"].writes(h["ctx"]["runId"])
    for r in rows:
        if r.get("tool") == tool_name:
            return r
    return None


class _EvalScriptedNativeAdapter:
    """Offline deterministic native ProviderAdapter stub for golden eval cases."""

    def __init__(self, turns: list[list[dict[str, Any]]]) -> None:
        self.turns = list(turns)
        self.turn_idx = 0
        self.submitted_results: list[ToolResultEnvelope] = []
        self.cancelled_reasons: list[str] = []
        self.open_count = 0

    async def discover(self, request: ProviderDiscoveryRequest) -> ProviderCapabilities:
        return ProviderCapabilities(
            native_tool_calls=True,
            streaming=True,
            persistent_session=True,
            resumable_session=True,
            structured_output=True,
            vision_input=False,
            usage_reporting=True,
            cancel=True,
            max_context_tokens=128_000,
            max_output_tokens=8_192,
            source="golden_eval_stub",
            capability_revision="r1",
        )

    async def open_session(self, binding: ModelBinding) -> ModelSessionHandle:
        self.open_count += 1
        return ModelSessionHandle(
            handle_id=f"eval_nh_{self.open_count}",
            binding=binding,
            project_id="",
            gamecraft_session_id="",
            engine_kind="",
        )

    async def run_turn(self, session: ModelSessionHandle, request: ModelRequest):
        script = self.turns[min(self.turn_idx, len(self.turns) - 1)]
        self.turn_idx += 1
        for seq, item in enumerate(script, start=1):
            kind = item["type"]
            if kind == "text":
                yield pe.make_text_delta(turn_id=request.turn_id, session_id=request.session_id, text=item["text"], seq=seq)
            elif kind == "tool_call":
                yield pe.make_tool_call(
                    turn_id=request.turn_id,
                    session_id=request.session_id,
                    call_id=item["callId"],
                    name=item["name"],
                    arguments=item.get("args") or {},
                    origin="model_native",
                    seq=seq,
                )
            elif kind == "completed":
                yield pe.make_turn_completed(turn_id=request.turn_id, session_id=request.session_id, seq=seq)

    async def submit_tool_result(self, session: ModelSessionHandle, result: ToolResultEnvelope) -> None:
        self.submitted_results.append(result)

    async def cancel(self, session: ModelSessionHandle, reason: str) -> None:
        self.cancelled_reasons.append(reason)

    async def close(self, session: ModelSessionHandle) -> None:
        session.closed = True


async def _eval_e15_creative_question_card_dual_mode(tmp: Path) -> dict[str, Any]:
    """Golden gate E15: dual-mode creative QuestionCard normalization, budget, compat & native flows."""
    t0 = time.perf_counter()

    # 1. Normalization, dedup, unique recommended pinning, <think> stripping, secret redaction & Decision.parse guard
    sk_secret = "sk-" + "a1b2c3d4" * 4
    bearer_secret = "Bearer " + "e5f6g7h8" * 4
    raw_card = {
        "step": 2,
        "of": 4,
        "recap": f"<think>hidden {sk_secret}</think> 准备制作横版冒险 {sk_secret}",
        "question": "<thought>internal</thought>先选核心玩法方向？",
        "details": f"说明内容 {bearer_secret}",
        "options": "\n".join([
            "",
            "- 快节奏：每局 30 秒分胜负 | 适合碎片时间",
            "• 策略回合制 (Recommended) | 强调资源规划：慢热耐玩",
            "  快节奏：每局 30 秒分胜负 | 重复项应被去重",
            "<think>nope</think>探索解谜【推荐】 | 偏重叙事与氛围",
            "",
        ]),
    }
    card, err = contracts.normalize_question_card(raw_card, card_id="eval_qcard_01")
    assert err == "" and card is not None, f"normalize_question_card failed: {err}"
    assert card["id"] == "eval_qcard_01"
    assert (card["step"], card["of"]) == (2, 4)
    opts = card["options"]
    assert len(opts) == 3, f"expected 3 deduped options, got {len(opts)}: {opts}"
    assert opts[0]["label"] == "策略回合制" and opts[0]["recommended"] is True, opts
    assert sum(1 for o in opts if o["recommended"]) == 1, opts
    assert opts[1]["label"] == "快节奏：每局 30 秒分胜负", opts
    assert opts[2]["label"] == "探索解谜" and opts[2]["recommended"] is False, opts
    card_json = json.dumps(card, ensure_ascii=False)
    assert "<think>" not in card_json and "</think>" not in card_json and "<thought>" not in card_json, card_json
    assert sk_secret not in card_json and bearer_secret not in card_json, card_json
    assert card["recap"] == "[REDACTED]" and card["details"] == "[REDACTED]", card

    rejected_finish = False
    try:
        contracts.Decision.parse(json.dumps({
            "kind": "finish",
            "outcome": "answer",
            "message": "done",
            "questionCard": {"question": "选风格", "options": ["像素", "写实"]},
        }))
    except ValueError as exc:
        rejected_finish = "questionCard" in str(exc)
    assert rejected_finish, "Decision.parse must reject questionCard on finish"

    # 2. Native tool slot budget across all 4 platforms and hidden from workers
    platform_counts: dict[str, int] = {}
    for ek in ("web", "roblox", "mini_wx", "mini_tt"):
        defs = native_tool_schema.build_catalog_tool_definitions({
            "mode": "agent",
            "engineKind": ek,
            "allowStudio": True,
            "studioId": "studio_eval_1",
        })
        names = {d["name"] for d in defs}
        assert "user.ask" in names, f"{ek} missing user.ask"
        assert len(defs) <= 18, f"{ek} tool budget exceeded: {len(defs)}"
        platform_counts[ek] = len(defs)

        worker_defs = native_tool_schema.build_catalog_tool_definitions({
            "mode": "agent",
            "engineKind": ek,
            "worker": True,
        })
        assert "user.ask" not in {d["name"] for d in worker_defs}, f"{ek} worker leaked user.ask"

    # 3. Compat mode closed loop (propose + questionCard -> waiting_user, mutated=False, persisted)
    h_compat = _make_offline_harness(tmp / "compat", engine_kind="web")
    compat_agent = h_compat["agent"]
    compat_db = compat_agent.db
    compat_sid = h_compat["ctx"]["sessionId"]
    compat_events: list[dict[str, Any]] = []

    async def _compat_sink(ev: dict[str, Any]) -> None:
        compat_events.append(ev)

    async def _fake_cli(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return {
            "ok": True,
            "text": json.dumps({
                "kind": "propose",
                "message": "先确定美术方向。",
                "questionCard": {
                    "step": 1,
                    "of": 2,
                    "question": "你偏好哪种画风？",
                    "options": [
                        {"label": "像素复古 (Recommended)", "description": "清晰可爱"},
                        {"label": "低多边形", "description": "清爽现代"},
                    ],
                },
            }),
            "cli_conversation_id": "conv_eval_e15",
            "reported_model": "codex-eval",
        }

    with patch.object(agent_models, "run_local_cli_turn", new=AsyncMock(side_effect=_fake_cli)):
        r_compat = await compat_agent.run_turn(
            session_id=compat_sid,
            user_text="帮我构思一款新游戏",
            mode="agent",
            allow_studio=False,
            tool_mode="compat",
            provider_override="cli_codex",
            model_override="codex-eval",
            emit=_compat_sink,
        )
    assert r_compat.get("ok") is True, r_compat
    assert r_compat.get("status") == "waiting_user", r_compat
    assert r_compat.get("mutated") is False, r_compat
    assert isinstance(r_compat.get("questionCard"), dict), r_compat
    compat_msgs = [m for m in compat_db.list_messages(compat_sid, limit=10) if m["role"] == "assistant"]
    assert compat_msgs and compat_msgs[-1]["meta"].get("questionCard") == r_compat["questionCard"], compat_msgs
    assert [e["questionCard"] for e in compat_events if e.get("type") == "question_card"] == [r_compat["questionCard"]]

    # 4. Native mode closed loop + mixed write/ask rejection with zero mutation
    h_native = _make_offline_harness(tmp / "native", engine_kind="web")
    native_agent = h_native["agent"]
    native_db = native_agent.db
    native_sid = h_native["ctx"]["sessionId"]
    native_proj = h_native["projDir"]
    native_agent.config_store.save({
        **native_agent.config_store.load(),
        "engine": {
            "provider": "openai_compat",
            "model": "gpt-eval",
            "openaiModel": "gpt-eval",
            "effort": "high",
        },
    })
    native_events: list[dict[str, Any]] = []

    async def _native_sink(ev: dict[str, Any]) -> None:
        native_events.append(ev)

    adapter = _EvalScriptedNativeAdapter(turns=[
        [
            {"type": "tool_call", "callId": "w1", "name": "project__create", "args": {"path": "should_not_exist.txt", "content": "nope"}},
            {"type": "tool_call", "callId": "a1", "name": "user__ask", "args": {"question": "确认吗？", "options": "是 | 继续\n否 | 取消"}},
            {"type": "completed"},
        ],
        [
            {"type": "tool_call", "callId": "a2", "name": "user__ask", "args": {"question": "先选核心风格？", "options": "像素 (Recommended) | 经典\n卡通 | 鲜艳"}},
            {"type": "completed"},
        ],
    ])
    r_native = await native_agent.run_turn(
        session_id=native_sid,
        user_text="做个新游戏",
        mode="agent",
        allow_studio=False,
        tool_mode="native",
        provider_adapter=adapter,
        emit=_native_sink,
    )
    assert not (native_proj / "should_not_exist.txt").exists(), "mixed write+ask must not write files"
    assert r_native.get("ok") is True, r_native
    assert r_native.get("status") == "waiting_user", r_native
    assert r_native.get("mutated") is False, r_native
    assert [r.call_id for r in adapter.submitted_results] == ["w1", "a1", "a2"], adapter.submitted_results
    assert adapter.submitted_results[0].error_code == "ASK_CANNOT_MIX_WITH_WRITES", adapter.submitted_results[0]
    assert adapter.submitted_results[1].error_code == "ASK_CANNOT_MIX_WITH_WRITES", adapter.submitted_results[1]
    assert adapter.submitted_results[2].ok is True and adapter.submitted_results[2].status == "waiting_user", adapter.submitted_results[2]
    assert isinstance(r_native.get("questionCard"), dict), r_native
    native_msgs = [m for m in native_db.list_messages(native_sid, limit=10) if m["role"] == "assistant"]
    assert native_msgs and native_msgs[-1]["meta"].get("questionCard") == r_native["questionCard"], native_msgs
    assert [e["questionCard"] for e in native_events if e.get("type") == "question_card"] == [r_native["questionCard"]]

    return {
        "passed": True,
        "durationSec": round(time.perf_counter() - t0, 3),
        "details": {
            "platformToolCounts": platform_counts,
            "compatStatus": r_compat["status"],
            "nativeStatus": r_native["status"],
            "nativeSubmittedCalls": len(adapter.submitted_results),
        },
    }


async def _eval_e16_stage2_to_4_vertical_closure(tmp: Path) -> dict[str, Any]:
    """Golden gate E16: Stage 2–4 vertical invariants (batch domains, MCP sprite ingest, minigame audit, readonly worker, Godot CAS+lint, redacted diagnostics ZIP)."""
    t0 = time.perf_counter()

    # 1. Stage 2A: Batch domain discovery via tools.describe while keeping default native catalog <= 18
    h = _make_offline_harness(tmp / "s2a", engine_kind="web")
    default_defs = native_tool_schema.build_catalog_tool_definitions(h["ctx"])
    assert len(default_defs) <= 18, f"default native tool count exceeded 18: {len(default_defs)}"
    desc = await _invoke_bridged(h, "tools.describe", {"domains": ["sprite", "sfx"]}, call_idx=1)
    assert desc.ok, f"tools.describe batch domains failed: {desc}"
    assert desc.data.get("domains") == ["sprite", "sfx"], desc.data
    described_tools = desc.data.get("tools") or []
    described_names = [t.get("name", "") for t in described_tools if isinstance(t, dict)]
    assert any(n.startswith("sprite.") for n in described_names), f"missing sprite.* tools: {described_names}"
    assert any(n.startswith("sfx.") for n in described_names), f"missing sfx.* tools: {described_names}"
    assert len(described_names) == len(set(described_names)), f"duplicate tools returned: {described_names}"

    # 2. Stage 3A/3C: External 2x2 colored-background PNG -> sprite2d atlas + QA + Sprite2DAssetStore
    s3_proj = h["projDir"]
    s3_data = h["dataDir"]
    s3_pid = h["ctx"]["projectId"]
    bg_rgba = (255, 0, 255, 255)
    fg_colors = [
        (240, 80, 60, 255),
        (60, 200, 120, 255),
        (70, 140, 240, 255),
        (245, 210, 60, 255),
    ]
    sheet = Image.new("RGBA", (64, 64), bg_rgba)
    for idx, color in enumerate(fg_colors):
        cx = (idx % 2) * 32
        cy = (idx // 2) * 32
        for y in range(cy + 10, cy + 22):
            for x in range(cx + 10, cx + 22):
                sheet.putpixel((x, y), color)
    sheet.save(s3_proj / "external_2x2.png", format="PNG")

    ingest_res = process_external_image_to_sprite(
        project_root=s3_proj,
        project_id=s3_pid,
        data_dir=s3_data,
        source_rel_path="external_2x2.png",
        title="EvalExternalHero",
        cols=2,
        rows=2,
        remove_background=True,
        bg_tolerance=28,
        max_colors=16,
        anchor="bottom_center",
        fps=8,
        export_aseprite=True,
    )
    assert ingest_res.get("ok") is True, ingest_res
    assert ingest_res.get("frameCount") == 4, ingest_res
    atlas_rel = str(ingest_res.get("atlasPath") or "")
    anim_rel = str(ingest_res.get("animationJsonPath") or "")
    assert atlas_rel and (s3_proj / atlas_rel).is_file(), ingest_res
    assert anim_rel and (s3_proj / anim_rel).is_file(), ingest_res
    assert (ingest_res.get("qa") or {}).get("passed") is True, ingest_res.get("qa")
    sp_store = Sprite2DAssetStore(s3_data)
    stored = sp_store.get_asset(str(ingest_res["assetId"]))
    assert stored is not None and stored.get("versionId") == ingest_res.get("versionId"), stored
    assert stored.get("projectId") == s3_pid, stored

    # 3. Stage 3B: Mini-game 4MB main package audit without host absolute path leak
    mg_dir = tmp / "mini_wx_eval"
    (mg_dir / "assets").mkdir(parents=True, exist_ok=True)
    (mg_dir / "game.json").write_text(json.dumps({"deviceOrientation": "portrait"}), encoding="utf-8")
    (mg_dir / "game.js").write_text("console.log('mini eval');\n", encoding="utf-8")
    Image.new("RGBA", (32, 32), (40, 120, 200, 255)).save(mg_dir / "assets" / "icon.png", format="PNG")
    audit = audit_minigame_package(mg_dir, "mini_wx")
    assert audit.get("ok") is True, audit
    assert (audit.get("budget") or {}).get("status") == "ok", audit.get("budget")
    cats = audit.get("categories") or {}
    assert {"scripts", "images", "audio", "data", "other"}.issubset(cats.keys()), cats
    top_files = audit.get("topFiles") or []
    assert isinstance(top_files, list) and len(top_files) >= 1, audit
    audit_json = json.dumps(audit, ensure_ascii=False)
    mg_abs = str(mg_dir.resolve())
    home_abs = str(Path.home())
    assert mg_abs not in audit_json, f"host project path leaked in audit: {mg_abs}"
    if len(home_abs) > 3:
        assert home_abs not in audit_json, f"host home path leaked in audit: {home_abs}"

    # 4. Stage 3D: Bounded strictly read-only worker pool & deterministic convergence
    forced_ctx = ReadOnlyWorkerPool.context({"mode": "agent", "readOnly": False, "worker": False, "previewOnly": False})
    assert forced_ctx["worker"] is True and forced_ctx["mode"] == "ask"
    assert forced_ctx["readOnly"] is True and forced_ctx["previewOnly"] is True
    worker_reg = set(tools.registry(forced_ctx).keys())
    assert not (worker_reg - set(tools.READS)), f"readonly worker leaked write tools: {sorted(worker_reg - set(tools.READS))}"

    active = 0
    peak = 0

    async def _ro_cb(item: int, wctx: dict[str, Any]) -> dict[str, Any]:
        nonlocal active, peak
        assert wctx["worker"] is True and wctx["mode"] == "ask" and wctx["readOnly"] is True
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return {"item": item, "doubled": item * 2}

    w_results = await fanout_readonly([0, 1, 2, 3, 4], _ro_cb, context={"mode": "agent", "readOnly": False}, max_workers=2, timeout_sec=5.0)
    assert [r.index for r in w_results] == [0, 1, 2, 3, 4], w_results
    assert all(r.ok for r in w_results), w_results
    assert peak <= 2, f"ReadOnlyWorkerPool exceeded max_workers=2: peak={peak}"
    assert [r.value["doubled"] for r in w_results] == [0, 2, 4, 6, 8], w_results

    # 5. Stage 4A: Godot 4 .tscn CAS (including VERSION_CONFLICT) + static broken-link lint
    gd_dir = tmp / "godot_eval"
    gd_dir.mkdir(parents=True, exist_ok=True)
    (gd_dir / "project.godot").write_text(
        '[application]\nconfig/name="EvalGodot"\nrun/main_scene="res://main.tscn"\n',
        encoding="utf-8",
    )
    (gd_dir / "main.tscn").write_text(
        '[gd_scene format=3]\n\n[ext_resource type="Texture2D" path="res://missing.png" id="1_miss"]\n\n[node name="Main" type="Node2D"]\n',
        encoding="utf-8",
    )
    r1 = read_tscn_scene(gd_dir, "main.tscn")
    assert r1.get("ok") is True and r1.get("version"), r1
    v1 = str(r1["version"])
    p_ok = patch_tscn_scene(
        gd_dir,
        "main.tscn",
        expected_version=v1,
        ops=[{"op": "add_node", "name": "Player", "type": "CharacterBody2D", "parent": "."}],
    )
    assert p_ok.get("ok") is True and str(p_ok.get("version") or "") != v1, p_ok
    p_conflict = patch_tscn_scene(
        gd_dir,
        "main.tscn",
        expected_version=v1,
        ops=[{"op": "add_node", "name": "Enemy", "type": "Node2D", "parent": "."}],
    )
    assert p_conflict.get("ok") is False and p_conflict.get("code") == "VERSION_CONFLICT", p_conflict
    r2 = read_tscn_scene(gd_dir, "main.tscn")
    assert any(n.get("name") == "Player" for n in (r2.get("nodes") or [])), r2
    gd_lint = lint_godot_project_static(gd_dir)
    assert gd_lint.get("isGodotProject") is True and int(gd_lint.get("errorCount") or 0) >= 1, gd_lint
    assert any(i.get("code") == "MISSING_RESOURCE" and i.get("resource") == "res://missing.png" for i in (gd_lint.get("issues") or [])), gd_lint

    # 6. Stage 4B: One-click redacted diagnostics ZIP bundle
    fake_sk = "sk-" + "z9y8x7w6" * 4
    fake_bearer = "Bearer " + "m1n2b3v4" * 4
    diag_data = tmp / "diag_data"
    diag_proj = tmp / "diag_proj"
    (diag_data / "logs").mkdir(parents=True, exist_ok=True)
    diag_proj.mkdir(parents=True, exist_ok=True)
    diag_cfg = ConfigStore(diag_data / "config.json")
    added = diag_cfg.add_project(str(diag_proj), "DiagEval", "web")
    diag_pid = str(added.get("activeProjectId") or "")
    diag_cfg.save({
        **diag_cfg.load(),
        "activeProjectId": diag_pid,
        "engine": {
            "provider": "openai_compat",
            "apiKey": fake_sk,
            "authHeader": fake_bearer,
            "model": "gpt-eval",
        },
    })
    (diag_data / "logs" / "runtime.log").write_text(
        f"home={home_abs} key={fake_sk} header={fake_bearer}\n",
        encoding="utf-8",
    )
    zip_bytes, manifest = build_redacted_diagnostics_zip(diag_cfg, diag_data, project_id=diag_pid)
    assert manifest.get("redacted") is True and zip_bytes, manifest
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        assert zf.testzip() is None, "diagnostics ZIP integrity check failed"
        names = zf.namelist()
        for required_entry in ("manifest.json", "environment_health.json", "config_sanitized.json"):
            assert required_entry in names, f"missing {required_entry} in {names}"
        for entry_name in names:
            content = zf.read(entry_name).decode("utf-8", errors="replace")
            assert fake_sk not in content, f"leaked sk- secret in {entry_name}"
            assert fake_bearer not in content, f"leaked Bearer secret in {entry_name}"
            assert not re.search(r"sk-[A-Za-z0-9]{16,}", content), f"raw sk- token pattern in {entry_name}"
            assert not re.search(r"Bearer\s+[A-Za-z0-9._-]{16,}", content), f"raw Bearer token pattern in {entry_name}"
            if len(home_abs) > 3:
                assert home_abs not in content, f"leaked user home directory in {entry_name}"

    return {
        "passed": True,
        "durationSec": round(time.perf_counter() - t0, 3),
        "details": {
            "defaultToolCount": len(default_defs),
            "batchDescribedTools": len(described_names),
            "ingestedFrames": ingest_res["frameCount"],
            "minigameBudgetStatus": audit["budget"]["status"],
            "workerPeakConcurrency": peak,
            "godotLintErrors": gd_lint["errorCount"],
            "diagnosticsZipEntries": len(names),
        },
    }


def _probe_adapter_prefix_stability() -> dict[str, Any]:
    """Check whether Anthropic / OpenAI Responses / OpenAI Chat / Gemini Native keep static prefixes stable across 3 turns."""
    ctx = {
        "mode": "agent",
        "engineKind": "web",
        "projectId": "eval_cache_proj",
        "projectRoot": str(Path.cwd()),
        "webEnabled": True,
    }
    defs = native_tool_schema.build_catalog_tool_definitions(ctx)
    binding = ModelBinding(provider_id="eval", model_id="eval-model", protocol="openai_responses", session_id="s_cache")

    def _turn_proj(step: int) -> dict[str, Any]:
        return {
            "system": "You are GameCraft eval assistant.",
            "tools": defs,
            "recentHistory": [{"role": "user", "content": f"step {step} dynamic history token {step * 997}"}],
            "sceneSummary": f"dynamic_objects={step + 1}",
            "timestamp": f"2026-12-29T15:0{step}:00Z",
        }

    out: dict[str, Any] = {}

    # 1) Anthropic
    ant = AnthropicProviderAdapter(api_key="test")
    ant_handle = asyncio.run(ant.open_session(ModelBinding(provider_id="anthropic", model_id="claude-sonnet-4", protocol="anthropic_messages", session_id="s1")))
    ant_sys_hashes: list[str] = []
    ant_tool_hashes: list[str] = []
    ant_has_cache_ctrl = False
    ant_cache_ctrl_counts: list[int] = []
    ant_has_rolling_bp = False
    ant_state = ant._state(ant_handle.handle_id)
    for step in range(3):
        if step > 0:
            ant_state["messages"].extend([
                {"role": "user", "content": f"turn {step - 1}"},
                {"role": "assistant", "content": [{"type": "text", "text": f"reply {step - 1}"}]},
            ])
        req = ModelRequest(turn_id=f"t{step}", session_id="s1", project_id="p1", engine_kind="web", user_text=f"turn {step}", context_projection=_turn_proj(step))
        _, body = ant._build_request_body(ant_handle, req)
        ant_sys_hashes.append(_sha_json(body.get("system")))
        ant_tool_hashes.append(_sha_json(body.get("tools")))
        cnt = _count_cache_controls(body)
        ant_cache_ctrl_counts.append(cnt)
        if cnt > 0:
            ant_has_cache_ctrl = True
        if _count_cache_controls(body.get("messages")) > 0:
            ant_has_rolling_bp = True
    out["anthropic"] = {
        "systemPrefixStable": len(set(ant_sys_hashes)) == 1,
        "toolsPrefixStable": len(set(ant_tool_hashes)) == 1,
        "hasExplicitCacheControl": ant_has_cache_ctrl,
        "cacheControlCount": max(ant_cache_ctrl_counts) if ant_cache_ctrl_counts else 0,
        "hasRollingHistoryBreakpoint": ant_has_rolling_bp,
        "systemHashes": ant_sys_hashes,
    }

    # 2) OpenAI Responses
    oai = OpenAIProviderAdapter(api_key="test", protocol="openai_responses")
    oai_handle = asyncio.run(oai.open_session(binding))
    oai_inst_hashes: list[str] = []
    oai_tool_hashes: list[str] = []
    oai_has_cache_key = False
    for step in range(3):
        req = ModelRequest(turn_id=f"t{step}", session_id="s1", project_id="p1", engine_kind="web", user_text=f"turn {step}", context_projection=_turn_proj(step))
        _, body = oai._build_request_body(oai_handle, req)
        oai_inst_hashes.append(_sha_json(body.get("instructions")))
        oai_tool_hashes.append(_sha_json(body.get("tools")))
        if body.get("prompt_cache_key"):
            oai_has_cache_key = True
    out["openai_responses"] = {
        "systemPrefixStable": len(set(oai_inst_hashes)) == 1,
        "toolsPrefixStable": len(set(oai_tool_hashes)) == 1,
        "hasPromptCacheKey": oai_has_cache_key,
        "instructionHashes": oai_inst_hashes,
    }

    # 3) Gemini Native
    gem = GeminiProviderAdapter(api_key="test")
    gem_handle = asyncio.run(gem.open_session(ModelBinding(provider_id="gemini", model_id="gemini-2.5-pro", protocol="gemini_native", session_id="s1")))
    gem_sys_hashes: list[str] = []
    gem_tool_hashes: list[str] = []
    for step in range(3):
        req = ModelRequest(turn_id=f"t{step}", session_id="s1", project_id="p1", engine_kind="web", user_text=f"turn {step}", context_projection=_turn_proj(step))
        _, body = gem._build_request_body(gem_handle, req)
        gem_sys_hashes.append(_sha_json(body.get("systemInstruction")))
        gem_tool_hashes.append(_sha_json(body.get("tools")))
    out["gemini_native"] = {
        "systemPrefixStable": len(set(gem_sys_hashes)) == 1,
        "toolsPrefixStable": len(set(gem_tool_hashes)) == 1,
        "systemHashes": gem_sys_hashes,
    }
    return out


def measure_aci_and_cache_profile() -> dict[str, Any]:
    """Deterministic ACI tool-surface & prefix-cache profile across all 4 platforms."""
    platforms: dict[str, Any] = {}
    for ek in ("roblox", "web", "mini_wx", "mini_tt"):
        ctx = {
            "mode": "agent",
            "engineKind": ek,
            "projectId": f"eval_{ek}",
            "projectRoot": str(Path.cwd()),
            "allowStudio": ek == "roblox",
            "studioId": "studio_eval_1" if ek == "roblox" else "",
            "studioMode": "Edit",
            "studioEditBound": True,
            "webEnabled": ek == "web",
            "miniEnabled": ek in ("mini_wx", "mini_tt"),
            "miniExportEnabled": ek in ("mini_wx", "mini_tt"),
        }
        defs = native_tool_schema.build_catalog_tool_definitions(ctx)
        oai_bytes = len(json.dumps(native_tool_schema.to_openai_responses_tools(defs), ensure_ascii=False))
        ant_bytes = len(json.dumps(native_tool_schema.to_anthropic_tools(defs), ensure_ascii=False))
        gem_bytes = len(json.dumps(native_tool_schema.to_gemini_tools(defs), ensure_ascii=False))
        platforms[ek] = {
            "toolCount": len(defs),
            "openaiResponsesChars": oai_bytes,
            "openaiResponsesEstTokens": oai_bytes // 4,
            "anthropicChars": ant_bytes,
            "anthropicEstTokens": ant_bytes // 4,
            "geminiChars": gem_bytes,
            "geminiEstTokens": gem_bytes // 4,
        }
    return {
        "platforms": platforms,
        "adapterPrefixStability": _probe_adapter_prefix_stability(),
    }


async def _run_case_offline(case_id: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix=f"gc_eval_{case_id[:8]}_") as td:
        tmp = Path(td)
        if case_id == "E01_readonly_catalog_and_authz":
            for ek in ("roblox", "web", "mini_wx", "mini_tt"):
                ro_ctx = {"mode": "ask", "engineKind": ek, "projectId": "p1", "allowStudio": False}
                reg = set(tools.registry(ro_ctx).keys())
                writes = sorted(n for n in reg if n not in tools.READS)
                assert not writes, f"{ek} leaked write tools in ask mode: {writes}"
                all_names = {e["name"] for e in tools.catalog(ro_ctx, include_unavailable=True)}
                private_undos = {"sprite.undo", "mesh.undo", "effect.undo", "project.undo", "progress.undo", "sfx.undo"}
                leaked_undos = sorted(all_names & private_undos)
                assert not leaked_undos, f"{ek} leaked private undo tools: {leaked_undos}"
            return {"passed": True, "durationSec": round(time.perf_counter() - t0, 3), "details": {"platformsChecked": 4}}

        if case_id == "E02_project_stage_commit_and_undo":
            h = _make_offline_harness(tmp, engine_kind="web")
            st = await _invoke_bridged(
                h,
                "project.stage",
                {"items": [{"op": "create", "path": "src/level.js", "content": "export const level = 1;\n"}]},
                call_idx=1,
            )
            assert st.ok and st.data.get("stageId") and st.data.get("manifestDigest"), st
            cm = await _invoke_bridged(
                h,
                "project.commit_stage",
                {"stageId": st.data["stageId"], "manifestDigest": st.data["manifestDigest"]},
                call_idx=2,
            )
            assert cm.ok and cm.verified and (h["projDir"] / "src/level.js").is_file(), cm
            row = _latest_op_row(h, "project.commit_stage")
            assert row is not None
            un = await _invoke_bridged(h, "operation.undo", {"scope": "operation", "operationId": row["id"]}, call_idx=3)
            assert un.ok and un.verified and not (h["projDir"] / "src/level.js").exists(), un
            return {"passed": True, "durationSec": round(time.perf_counter() - t0, 3), "details": {"stageIdPreserved": True, "undone": True}}

        if case_id == "E03_sprite2d_render_and_qa_roundtrip":
            h = _make_offline_harness(tmp, engine_kind="web")
            desc = await _invoke_bridged(h, "tools.describe", {"name": "sprite.render_spec"}, call_idx=1)
            example = desc.data["tool"]["detailedSchema"]["example"]
            gen = await _invoke_bridged(h, "sprite.render_spec", example, call_idx=2)
            assert gen.ok and gen.verified, gen
            sheet_rel = gen.data["outputPaths"]["atlasPath"]
            anim_rel = gen.data["outputPaths"]["animationJson"]
            assert (h["projDir"] / sheet_rel).is_file() and (h["projDir"] / anim_rel).is_file()
            qa = await _invoke_bridged(h, "sprite.qa", {"path": sheet_rel}, call_idx=3)
            assert qa.ok and qa.verified, qa
            assert qa.data.get("assetId") == gen.data.get("assetId")
            assert qa.data.get("versionId") == gen.data.get("versionId")
            assert qa.data.get("canIterateInPlace") is True
            assert qa.data.get("layerNames") and qa.data.get("palette") and qa.data.get("frameNames")
            return {"passed": True, "durationSec": round(time.perf_counter() - t0, 3), "details": {"frameCount": len(qa.data["frameNames"])}}

        if case_id == "E04_sprite2d_inplace_recolor_and_undo":
            h = _make_offline_harness(tmp, engine_kind="web")
            example = sprite2d.DETAILED_SCHEMAS["sprite.render_spec"]["example"]
            v1 = await _invoke_bridged(h, "sprite.render_spec", example, call_idx=1)
            assert v1.ok and v1.verified, v1
            sheet_p = h["projDir"] / v1.data["outputPaths"]["atlasPath"]
            sha1 = hashlib.sha256(sheet_p.read_bytes()).hexdigest()
            v2 = await _invoke_bridged(
                h,
                "sprite.render_spec",
                {
                    "assetId": v1.data["assetId"],
                    "baseVersion": v1.data["versionId"],
                    "palette": {"plume": "#ffd700"},
                },
                call_idx=2,
            )
            assert v2.ok and v2.verified and v2.data.get("iteratedInPlace") is True, v2
            sha2 = hashlib.sha256(sheet_p.read_bytes()).hexdigest()
            assert sha2 != sha1
            row = _latest_op_row(h, "sprite.render_spec")
            assert row is not None
            un = await _invoke_bridged(h, "operation.undo", {"scope": "operation", "operationId": row["id"]}, call_idx=3)
            assert un.ok and un.verified, un
            sha3 = hashlib.sha256(sheet_p.read_bytes()).hexdigest()
            assert sha3 == sha1
            return {"passed": True, "durationSec": round(time.perf_counter() - t0, 3), "details": {"byteExactUndo": True}}

        if case_id == "E05_sprite2d_map_autotile_parallax_layout":
            h = _make_offline_harness(tmp, engine_kind="web")
            at = await _invoke_bridged(
                h,
                "sprite.build_map_assets",
                {"kind": "autotile", "title": "EvalGrass", "tileSize": 16, "scheme": "wang16"},
                call_idx=1,
            )
            assert at.ok and at.verified and at.data.get("seamProofPassed") is True, at
            px = await _invoke_bridged(
                h,
                "sprite.build_map_assets",
                {
                    "kind": "parallax",
                    "title": "EvalSky",
                    "width": 128,
                    "height": 64,
                    "layers": [{"name": "sky", "depth": 0.1, "baseColor": "#0f172a", "accentColor": "#1e293b", "pattern": "sky"}],
                },
                call_idx=2,
            )
            assert px.ok and px.verified and px.data.get("seamProofPassed") is True, px
            row = _latest_op_row(h, "sprite.build_map_assets")
            assert row is not None
            un = await _invoke_bridged(h, "operation.undo", {"scope": "operation", "operationId": row["id"]}, call_idx=3)
            assert un.ok and un.verified, un
            return {"passed": True, "durationSec": round(time.perf_counter() - t0, 3), "details": {"seamProofPassed": True}}

        if case_id == "E06_mesh3d_sculta_inplace_and_undo":
            h = _make_offline_harness(tmp, engine_kind="web")
            caps = await _invoke_bridged(h, "mesh.capabilities", {}, call_idx=1)
            sculta_ok = bool((caps.data.get("backends") or {}).get("sculta", {}).get("available"))
            if not sculta_ok:
                return {"passed": True, "skipped": True, "durationSec": round(time.perf_counter() - t0, 3), "details": {"reason": "sculta_not_installed"}}
            g1 = await _invoke_bridged(
                h,
                "mesh.generate",
                {
                    "backend": "sculta",
                    "title": "EvalPillar",
                    "runQa": False,
                    "primitives": [
                        {"name": "base", "shape": "box", "pos": [0, 0.25, 0], "size": [1.0, 0.5, 1.0], "color": "#888888"},
                        {"name": "shaft", "shape": "cylinder", "pos": [0, 1.25, 0], "size": [0.5, 1.5, 0.5], "color": "#cccccc"},
                    ],
                },
                call_idx=2,
            )
            assert g1.ok and g1.verified, g1
            insp = await _invoke_bridged(h, "model.inspect", {"draftId": g1.data["draftId"]}, call_idx=3)
            assert insp.ok and insp.data.get("canIterateInPlace") is True, insp
            assert insp.data.get("primitiveNames") == ["base", "shaft"], insp.data
            g2 = await _invoke_bridged(
                h,
                "mesh.generate",
                {
                    "backend": "sculta",
                    "draftId": g1.data["draftId"],
                    "baseVersion": g1.data["versionId"],
                    "runQa": False,
                    "primitivePatches": [{"name": "shaft", "color": "#ddaa33"}],
                },
                call_idx=4,
            )
            assert g2.ok and g2.verified and g2.data.get("draftId") == g1.data["draftId"], g2
            row = _latest_op_row(h, "mesh.generate")
            assert row is not None
            un = await _invoke_bridged(h, "operation.undo", {"scope": "operation", "operationId": row["id"]}, call_idx=5)
            assert un.ok and un.verified, un
            return {"passed": True, "durationSec": round(time.perf_counter() - t0, 3), "details": {"inPlaceMeshVerified": True}}

        if case_id == "E07_effect_layer_baseversion_timeline_undo":
            h = _make_offline_harness(tmp, engine_kind="web")
            c = await _invoke_bridged(
                h,
                "effect.create",
                {
                    "vfxId": "eval_fx",
                    "name": "EvalFrost",
                    "layers": [{"layerId": "core", "type": "particle", "params": {"rate": 10, "lifetime": 1.0}}],
                },
                call_idx=1,
            )
            assert c.ok and c.verified, c
            v1 = c.data["versionId"]
            p = await _invoke_bridged(
                h,
                "effect.patch_layer",
                {"vfxId": "eval_fx", "layerId": "core", "baseVersion": v1, "params": {"rate": 18}},
                call_idx=2,
            )
            assert p.ok and p.verified, p
            t = await _invoke_bridged(
                h,
                "effect.timeline",
                {"vfxId": "eval_fx", "baseVersion": p.data["versionId"], "durationSec": 3.0},
                call_idx=3,
            )
            assert t.ok and t.verified, t
            row = _latest_op_row(h, "effect.timeline")
            assert row is not None
            un = await _invoke_bridged(h, "operation.undo", {"scope": "operation", "operationId": row["id"]}, call_idx=4)
            assert un.ok and un.verified, un
            return {"passed": True, "durationSec": round(time.perf_counter() - t0, 3), "details": {"baseVersionAliasVerified": True}}

        if case_id == "E08_minigame_static_export_does_not_poison_undo":
            h = _make_offline_harness(tmp, engine_kind="mini_wx")
            cr = await _invoke_bridged(h, "project.create", {"path": "src/helper.js", "content": "export const x = 1;\n"}, call_idx=1)
            assert cr.ok and cr.verified, cr
            ex = await _invoke_bridged(h, "mini.export", {"platform": "mini_wx"}, call_idx=2)
            assert ex.ok and ex.status == "static_export" and ex.verified is False, ex
            row = _latest_op_row(h, "project.create")
            assert row is not None
            un = await _invoke_bridged(h, "operation.undo", {"scope": "operation", "operationId": row["id"]}, call_idx=3)
            assert un.ok and un.verified and not (h["projDir"] / "src/helper.js").exists(), un
            return {"passed": True, "durationSec": round(time.perf_counter() - t0, 3), "details": {"staticExportHonest": True, "undoUnblocked": True}}

        if case_id == "E09_native_schema_provider_validity":
            ctx_core = {
                "mode": "agent",
                "engineKind": "roblox",
                "projectId": "p1",
                "allowStudio": True,
                "studioId": "studio_eval_1",
                "studioMode": "Edit",
                "studioEditBound": True,
            }
            core_defs = native_tool_schema.build_catalog_tool_definitions(ctx_core)
            core_names = {d["name"] for d in core_defs}
            assert len(core_defs) <= 18, f"deferred core bloated: {len(core_defs)}"
            assert "tools.load" in core_names and "tools.call" in core_names
            full_defs = native_tool_schema.build_catalog_tool_definitions({**ctx_core, "deferredTools": False})
            by_name = {d["name"]: d["parameters"] for d in full_defs}
            for must_have_props in (
                "scene.create",
                "scene.patch",
                "scene.overview",
                "evidence.read",
                "sprite.render_spec",
                "mcp.call",
                "progress.plan",
                "sfx.generate",
                "exec.run",
            ):
                assert must_have_props in by_name, f"missing {must_have_props}"
                assert by_name[must_have_props].get("properties"), f"empty properties on {must_have_props}"
            for provider_name, conv in (
                ("openai_responses", native_tool_schema.to_openai_responses_tools),
                ("openai_chat", native_tool_schema.to_openai_chat_tools),
                ("anthropic", native_tool_schema.to_anthropic_tools),
                ("gemini", native_tool_schema.to_gemini_tools),
            ):
                assert conv(core_defs), f"{provider_name} empty core projection"
                assert conv(full_defs), f"{provider_name} empty full projection"
            return {
                "passed": True,
                "durationSec": round(time.perf_counter() - t0, 3),
                "details": {"coreTools": len(core_defs), "fullTools": len(full_defs)},
            }

        if case_id == "E10_commit_boundary_steer_abort_zero_residue":
            h = _make_offline_harness(tmp, engine_kind="web")
            seq_box = {"seq": 1}
            h["ctx"]["getSteeringSeq"] = lambda: seq_box["seq"]
            h["ctx"]["_initialSteeringSeq"] = 0
            example = sprite2d.DETAILED_SCHEMAS["sprite.render_spec"]["example"]
            aborted = await _invoke_bridged(h, "sprite.render_spec", example, call_idx=1)
            assert not aborted.ok and (
                aborted.error_code == "USER_STEER_PENDING"
                or "USER_STEER_PENDING" in json.dumps(aborted.to_model_payload(), ensure_ascii=False)
            ), aborted
            assets_dir = h["projDir"] / "assets"
            assert not assets_dir.exists() or not list(assets_dir.rglob("*.png"))
            return {"passed": True, "durationSec": round(time.perf_counter() - t0, 3), "details": {"zeroResidue": True}}

        if case_id == "E11_anthropic_three_breakpoint_cache":
            ctx = {
                "mode": "agent",
                "engineKind": "web",
                "projectId": "eval_cache_3bp",
                "projectRoot": str(tmp),
                "webEnabled": True,
            }
            defs = native_tool_schema.build_catalog_tool_definitions(ctx)
            ant = AnthropicProviderAdapter(api_key="test")
            handle = await ant.open_session(
                ModelBinding(provider_id="anthropic", model_id="claude-sonnet-4", protocol="anthropic_messages", session_id="s_3bp")
            )
            st = ant._state(handle.handle_id)
            st["messages"].extend([
                {"role": "user", "content": "create player controller"},
                {"role": "assistant", "content": [{"type": "text", "text": "Sure, inspecting project."}]},
                {"role": "user", "content": "now add jump buffering"},
            ])
            st_snapshot = copy.deepcopy(st["messages"])
            req = ModelRequest(
                turn_id="t_3bp",
                session_id="s_3bp",
                project_id="eval_cache_3bp",
                engine_kind="web",
                user_text="",
                context_projection={"system": "You are GameCraft eval assistant.", "tools": defs, "scene": "eval_scene"},
            )
            _, body = ant._build_request_body(handle, req)
            sys_bp = _count_cache_controls(body.get("system"))
            tool_bp = _count_cache_controls(body.get("tools"))
            msg_bp = _count_cache_controls(body.get("messages"))
            total_bp = sys_bp + tool_bp + msg_bp
            assert sys_bp >= 1, f"missing system cache_control: {body.get('system')}"
            assert tool_bp >= 1, "missing tools cache_control"
            assert msg_bp == 1, f"expected 1 rolling history cache_control, got {msg_bp}"
            assert total_bp <= 3, f"expected <= 3 total cache_control breakpoints, got {total_bp}"
            assert st["messages"] == st_snapshot, "adapter mutated st['messages'] in place"
            return {
                "passed": True,
                "durationSec": round(time.perf_counter() - t0, 3),
                "details": {"sysBp": sys_bp, "toolBp": tool_bp, "msgBp": msg_bp, "totalBp": total_bp},
            }

        if case_id == "E12_continuation_dynamic_context_dedup":
            proj = {
                "mode": "agent",
                "scene": {"activeScene": "Level1"},
                "task": {"goal": "add sword swing"},
                "recentHistory": [{"role": "user", "content": "H" * 120}],
                "memorySummary": "M" * 200,
            }
            full_tail = native_tool_schema.dynamic_context(proj, continuation=False)
            cont_tail = native_tool_schema.dynamic_context(proj, continuation=True)
            assert "recentHistory" in full_tail and "memorySummary" in full_tail, full_tail
            assert "recentHistory" not in cont_tail, f"continuation leaked recentHistory: {cont_tail}"
            assert "memorySummary" not in cont_tail, f"continuation leaked memorySummary: {cont_tail}"
            assert "Level1" in cont_tail and "add sword swing" in cont_tail, cont_tail
            assert len(cont_tail) < len(full_tail)
            return {
                "passed": True,
                "durationSec": round(time.perf_counter() - t0, 3),
                "details": {"fullChars": len(full_tail), "continuationChars": len(cont_tail)},
            }

        if case_id == "E13_usage_ledger_honest_known_aggregates":
            ledger = AgentUsageLedger(tmp)
            ledger.record_turn(
                {
                    "provider": "anthropic",
                    "model": "claude-sonnet-4",
                    "durationSec": 2.0,
                    "inputTokens": 10000,
                    "outputTokens": 2000,
                    "totalTokens": 12000,
                    "cacheReadTokens": 6000,
                    "cacheHitPct": 60.0,
                    "costUsd": 0.05,
                    "cacheSavedUsd": 0.02,
                },
                session_id="s_eval",
                project_id="proj_a",
                run_id="run_1",
                status="ok",
                retries=1,
                error_code="",
            )
            ledger.record_turn(
                {
                    "provider": "anthropic",
                    "model": "claude-sonnet-4",
                    "durationSec": 3.0,
                    "inputTokens": None,
                    "outputTokens": None,
                    "totalTokens": None,
                    "costUsd": None,
                },
                session_id="s_eval",
                project_id="proj_a",
                run_id="run_2",
                status="error",
                retries=2,
                error_code="rate_limit",
            )
            ledger.record_turn(
                {
                    "provider": "openai",
                    "model": "gpt-5",
                    "durationSec": 1.0,
                    "inputTokens": 500,
                    "outputTokens": 100,
                    "totalTokens": 600,
                    "costUsd": 0.01,
                },
                session_id="s_other",
                project_id="proj_b",
                run_id="run_3",
                status="ok",
            )
            recent_a = ledger.list_recent(limit=10, project_id="proj_a")
            assert len(recent_a) == 2
            by_run = {r.get("runId"): r for r in recent_a}
            assert by_run["run_1"]["cacheSavedUsd"] == 0.02
            assert by_run["run_2"]["retries"] == 2
            assert by_run["run_2"]["errorCode"] == "rate_limit"

            summary_a = ledger.summarize(limit=10, project_id="proj_a")
            assert summary_a["turnCount"] == 2
            assert summary_a["totalTokens"] is None
            assert summary_a["totalCostUsd"] is None
            assert summary_a["turnsWithUsage"] == 1
            assert summary_a["turnsWithCost"] == 1
            assert summary_a["knownTotalTokens"] == 12000
            assert summary_a["knownTotalCostUsd"] == 0.05
            assert summary_a["knownCacheSavedUsd"] == 0.02
            assert summary_a["knownModelCacheHitPct"] == 60.0
            assert summary_a["totalRetries"] == 3
            assert summary_a["errorCount"] == 1
            return {
                "passed": True,
                "durationSec": round(time.perf_counter() - t0, 3),
                "details": {"knownTotalTokens": summary_a["knownTotalTokens"], "knownCacheSavedUsd": summary_a["knownCacheSavedUsd"]},
            }

        if case_id == "E14_turn_telemetry_stage_ms_populated":
            tel = TurnTelemetry(turn_id="eval_tel_1", project_id="proj_1", request_id="req_1", run_id="run_1", started_at=100.0)
            tel.record_provider(
                provider="anthropic",
                model="claude-sonnet-4",
                started_at=100.05,
                ended_at=100.65,
                prompt_tokens=1000,
                completion_tokens=200,
                ttft_ms=180.0,
            )
            tel.record_tool(
                tool="project.read",
                effect="read",
                started_at=100.70,
                ended_at=100.90,
                ok=True,
                call_id="c1",
            )
            tel.mark_first_useful(at=100.65)
            tel.mark_completed(at=101.00)
            summary = tel.summary()
            stage_ms = summary.get("stageMs") or {}
            expected_keys = ("firstUsefulEventMs", "firstToolCallMs", "toolRoundTripMs", "modelTotalMs", "hostOverheadMs", "totalTurnMs")
            populated = {k: stage_ms.get(k) for k in expected_keys if stage_ms.get(k) is not None}
            assert populated, f"all key stageMs fields were None: {stage_ms}"
            missing = [k for k in expected_keys if stage_ms.get(k) is None]
            assert not missing, f"expected stageMs fields missing: {missing} (got {stage_ms})"
            assert all(float(v) >= 0.0 for v in populated.values())
            return {"passed": True, "durationSec": round(time.perf_counter() - t0, 3), "details": {"stageMs": populated}}

        if case_id == "E15_creative_question_card_dual_mode":
            return await _eval_e15_creative_question_card_dual_mode(tmp)

        if case_id == "E16_stage2_to_4_vertical_closure":
            return await _eval_e16_stage2_to_4_vertical_closure(tmp)

        if case_id == "E17_cross_turn_discovery_and_asset_reuse":
            h = _make_offline_harness(tmp, engine_kind="web")
            agent, ctx, journal = h["agent"], h["ctx"], h["journal"]
            live = tools.registry(ctx)
            # First turn records discovered tool names within the exact security boundary
            view0 = tools.discovery_view(agent, ctx, live)
            assert view0 == {}
            recorded = tools.discovery_view(
                agent,
                ctx,
                live,
                data={
                    "tools": [
                        {"name": "sprite.render_spec", "available": True},
                        {"name": "web.verify", "available": True},
                    ]
                },
            )
            assert "sprite.render_spec" in recorded
            # Same boundary next turn reuses discovered names
            view1 = tools.discovery_view(agent, ctx, live)
            assert "sprite.render_spec" in view1 and "web.verify" in view1, view1
            # Switching to ask / read-only revokes prior write-capable discovery cache
            ask_ctx = dict(ctx, mode="ask")
            view_ask = tools.discovery_view(agent, ask_ctx, tools.registry(ask_ctx))
            assert "sprite.render_spec" not in view_ask, view_ask
            # Completed turn asset handles only expose public scalar references
            res_sp = await _invoke_bridged(
                h,
                "sprite.render_spec",
                {
                    "title": "ReuseBot",
                    "width": 16,
                    "height": 16,
                    "palette": {"a": "#2c7"},
                    "layers": [{"name": "base", "ops": [{"op": "rect", "x": 2, "y": 2, "w": 12, "h": 12, "color": "a"}]}],
                    "runQa": True,
                },
                call_idx=1,
            )
            assert res_sp.ok and res_sp.verified, res_sp.summary
            binding = contracts.digest(h["cfg"].get_project(ctx["projectId"]))
            journal.finish(ctx["runId"], "completed", {"status": "completed", "reply": "done"})
            assets, recent_writes = turn_ledger.recent_turn_references(journal, ctx, binding)
            assert any(a.get("assetId") == res_sp.data["assetId"] and a.get("versionId") == res_sp.data["versionId"] for a in assets), assets
            assert any(w.get("tool") == "sprite.render_spec" for w in recent_writes), recent_writes
            assert turn_ledger.recent_turn_references(journal, ctx, "wrong_binding_hash") == ([], [])
            return {
                "passed": True,
                "durationSec": round(time.perf_counter() - t0, 3),
                "details": {"reusedAssets": len(assets), "revokedOnAsk": True},
            }

        if case_id == "E18_mixed_read_batch_barrier_and_cancel":
            # Verify Godot stateful reads stay out of global READS allowlist while supported in BATCH_READS
            assert "godot.inspect" not in tools.READS and "godot.read_scene" not in tools.READS
            assert "godot.inspect" in tools.BATCH_READS and "godot.read_scene" in tools.BATCH_READS
            calls = [
                ("project.list", {}),
                ("project.read", {"path": "a"}),
                ("godot.inspect", {}),
                ("project.read", {"path": "b"}),
                ("project.read", {"path": "c"}),
            ]

            async def _runner(idx: int, wctx: dict[str, Any]):
                name, _ = calls[idx]
                await asyncio.sleep(0.01)
                return {"idx": idx, "name": name, "worker": bool(wctx.get("worker"))}

            ctx_b = {"mode": "agent", "projectId": "p_b", "engineKind": "godot", "context_ok": lambda: True}
            out = await run_read_batch(
                None,
                ctx_b,
                calls,
                _runner,
                lambda i, code, _start: {"idx": i, "error": code},
                max_workers=2,
            )
            assert [r["idx"] for r in out] == [0, 1, 2, 3, 4], out
            assert out[0]["worker"] is True and out[1]["worker"] is True
            assert out[3]["worker"] is True and out[4]["worker"] is True
            assert out[2]["worker"] is False, "stateful godot.inspect must execute on host barrier, not worker"
            return {
                "passed": True,
                "durationSec": round(time.perf_counter() - t0, 3),
                "details": {"orderedIndices": [r["idx"] for r in out], "hostBarrierEnforced": True},
            }

        if case_id == "E19_mcp_image_ingest_zero_host_path_leak":
            h = _make_offline_harness(tmp, engine_kind="web")
            ctx, proj_dir = h["ctx"], h["projDir"]
            rel_img = ".gamecraft/mcp_images/eval_mcp_tile.png"
            abs_img = proj_dir / rel_img
            abs_img.parent.mkdir(parents=True, exist_ok=True)
            img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
            for x in range(8, 24):
                for y in range(8, 24):
                    img.putpixel((x, y), (220, 80, 60, 255))
            img.save(abs_img, format="PNG")

            fake_norm = {
                "ok": True,
                "isError": False,
                "truncated": False,
                "text": "generated sprite",
                "blocks": [
                    {
                        "type": "image",
                        "mimeType": "image/png",
                        "savedPath": str(abs_img.resolve()),
                        "relativePath": rel_img,
                        "bytes": abs_img.stat().st_size,
                    }
                ],
                "savedImages": [
                    {
                        "savedPath": str(abs_img.resolve()),
                        "relativePath": rel_img,
                        "mimeType": "image/png",
                        "bytes": abs_img.stat().st_size,
                    }
                ],
                "structuredContent": None,
            }

            class _FakeCfg:
                enabled = True
                server_id = "art"

            class _FakeMgr:
                def load_configs(self, *a, **kw):
                    return {"art": _FakeCfg()}

                async def call_tool(self, *a, **kw):
                    return {"result": fake_norm, "externalSideEffect": False, "readOnlyTool": True}

            with patch.object(mcp_bridge, "_get_manager", return_value=_FakeMgr()):
                res_mcp = await mcp_bridge.invoke(
                    h["agent"],
                    "mcp.call",
                    {"serverId": "art", "tool": "gen_sprite", "arguments": {}},
                    ctx,
                )
            assert res_mcp.get("ok") is True, res_mcp
            raw_dump = json.dumps(res_mcp, ensure_ascii=False)
            assert str(proj_dir.resolve()) not in raw_dump, f"mcp.call leaked host path: {raw_dump}"
            assert str(abs_img.resolve()) not in raw_dump, f"mcp.call leaked savedPath: {raw_dump}"
            saved_imgs = (res_mcp.get("data") or {}).get("savedImages") or []
            assert saved_imgs == [rel_img], saved_imgs
            res_ext = await _invoke_bridged(
                h,
                "sprite.process_external",
                {"sourcePath": saved_imgs[0], "title": "EvalMcpSprite", "cols": 1, "rows": 1},
                call_idx=1,
            )
            assert res_ext.ok and res_ext.verified, res_ext.summary
            return {
                "passed": True,
                "durationSec": round(time.perf_counter() - t0, 3),
                "details": {"savedImages": saved_imgs, "assetId": res_ext.data.get("assetId")},
            }

        if case_id == "E20_pixelspec_and_sfx_ergonomics_guards":
            h = _make_offline_harness(tmp, engine_kind="web")
            # 1) Ergonomic sprite.render_spec passes on try #1
            res_sp = await _invoke_bridged(
                h,
                "sprite.render_spec",
                {
                    "title": "ErgoSlime",
                    "width": 16,
                    "height": 16,
                    "fps": 10,
                    "loop": True,
                    "palette": {"g": "#3c5", "e": "#111"},
                    "layers": [
                        {
                            "name": "body",
                            "ops": [
                                {"type": "ellipse", "x": 3, "y": 5, "width": 10, "height": 8, "color": "g"},
                                {"op": "pixel_stamp", "x": 5, "y": 8, "rows": ["e..e"], "colorMap": {"e": "e", ".": "transparent"}},
                            ],
                        }
                    ],
                    "runQa": True,
                },
                call_idx=1,
            )
            assert res_sp.ok and res_sp.verified, res_sp.summary
            # 2) Ergonomic sfx.generate aliases (freqStart/freqEnd/duration/volume/sawtooth) pass & reject unknown keys
            norm_sfx = normalize_sfx_spec(
                {
                    "title": "ErgoLaser",
                    "voices": [
                        {"type": "sawtooth", "freqStart": 880, "freqEnd": 220, "duration": 0.15, "volume": 0.6},
                    ],
                }
            )
            assert norm_sfx["voices"][0]["waveform"] == "saw"
            assert norm_sfx["voices"][0]["startHz"] == 880.0 and norm_sfx["voices"][0]["endHz"] == 220.0
            rejected_bad = False
            try:
                normalize_sfx_spec({"title": "Bad", "voices": [{"waveform": "sine", "bogusField": 123}]})
            except ValueError:
                rejected_bad = True
            assert rejected_bad, "normalize_sfx_spec must reject unknown keys"
            return {
                "passed": True,
                "durationSec": round(time.perf_counter() - t0, 3),
                "details": {"spriteOk": True, "sfxAliasOk": True, "unknownRejected": rejected_bad},
            }

        if case_id == "E21_godot4_cas_conflict_and_restart_recovery":
            h = _make_offline_harness(tmp, engine_kind="godot")
            proj_dir = h["projDir"]
            (proj_dir / "project.godot").write_text(
                'config_version=5\n\n[application]\nconfig/name="E21"\nrun/main_scene="res://main.tscn"\n',
                encoding="utf-8",
            )
            tscn = proj_dir / "main.tscn"
            tscn.write_text(
                '[gd_scene format=3]\n\n[node name="Root" type="Node2D"]\n\n'
                '[node name="Hero" type="CharacterBody2D" parent="."]\nposition = Vector2(0, 0)\n',
                encoding="utf-8",
            )
            r1 = await _invoke_bridged(h, "godot.read_scene", {"path": "main.tscn"}, call_idx=1)
            assert r1.ok and r1.data.get("version"), r1.summary
            v1 = str(r1.data["version"])
            # External human edit invalidates v1
            tscn.write_text(tscn.read_text(encoding="utf-8") + "\n# keep human comment\n", encoding="utf-8")
            r_stale = await _invoke_bridged(
                h,
                "godot.patch_scene",
                {"path": "main.tscn", "expectedVersion": v1, "ops": [{"op": "set_properties", "name": "Hero", "properties": {"position": "Vector2(10, 0)"}}]},
                call_idx=2,
            )
            assert not r_stale.ok, "stale godot.patch_scene must fail"
            # Fresh read via direct engine check + new turn patch + undo restores exact state while preserving comment
            v2 = str(read_tscn_scene(proj_dir, "main.tscn")["version"])
            r_ok = await _invoke_bridged(
                h,
                "godot.patch_scene",
                {"path": "main.tscn", "expectedVersion": v2, "ops": [{"op": "set_properties", "name": "Hero", "properties": {"position": "Vector2(10, 0)"}}]},
                call_idx=3,
            )
            assert r_ok.ok and r_ok.verified and "Vector2(10, 0)" in tscn.read_text(encoding="utf-8")
            r_undo = await _invoke_bridged(
                h,
                "operation.undo",
                {"operationId": str(r_ok.operation_id or ""), "scope": "operation"},
                call_idx=4,
            )
            assert r_undo.ok and r_undo.verified
            after_txt = tscn.read_text(encoding="utf-8")
            assert "Vector2(0, 0)" in after_txt and "# keep human comment" in after_txt
            return {
                "passed": True,
                "durationSec": round(time.perf_counter() - t0, 3),
                "details": {"staleRejected": True, "undoPreservedComment": True},
            }

        if case_id == "E22_ten_turn_marathon_human_collab_continuity":
            rep = await run_ten_turn_marathon_async(tmp / "e22_marathon")
            assert rep.get("passed") is True and rep.get("turnsPassed") == 10, rep
            return {
                "passed": True,
                "durationSec": round(time.perf_counter() - t0, 3),
                "details": {"turnsPassed": rep["turnsPassed"], "turnsTotal": rep["turnsTotal"]},
            }

        if case_id == "E23_exec_run_sandbox_rejection":
            h = _make_offline_harness(tmp)
            checks = [
                ({"argv": ["bash", "-c", "echo hello"]}, "COMMAND_FORBIDDEN"),
                ({"argv": ["node", "-e", "0"]}, "EVAL_FORBIDDEN"),
                ({"argv": ["git", "status"], "cwd": ".."}, "PATH_OUT_OF_SCOPE"),
            ]
            with patch.object(asyncio, "create_subprocess_exec", side_effect=AssertionError("unexpected launch")) as launch:
                for idx, (args, expected) in enumerate(checks, 1):
                    result = await _invoke_bridged(h, "exec.run", args, call_idx=idx)
                    assert not (result.ok or result.verified or result.mutated), result
                    assert result.status == "rejected" and result.data.get("code") == expected, result
                launch.assert_not_called()
            rows = h["journal"].writes(h["ctx"]["runId"])
            assert len(rows) == len(checks)
            assert all(r["state"] == "rejected" and json.loads(r["result"])["mutated"] is False for r in rows)
            return {"passed": True, "durationSec": round(time.perf_counter() - t0, 3),
                    "details": {"rejections": [code for _, code in checks], "launches": launch.call_count}}

        if case_id == "E24_native_multimodal_image_passthrough":
            buf = io.BytesIO()
            Image.new("RGBA", (3, 2), (1, 2, 3, 255)).save(buf, "PNG")
            raw = buf.getvalue()
            encoded = base64.b64encode(raw).decode("ascii")
            uri = "data:image/png;base64," + encoded
            path = tmp / "private-attachment.png"
            path.write_bytes(raw)
            protocols = {
                "openai_responses": (OpenAIProviderAdapter(api_key="test", protocol="openai_responses"),
                                     "input", "content", {"type": "input_image", "image_url": uri}),
                "openai_chat": (OpenAIProviderAdapter(api_key="test", protocol="openai_chat"),
                                "messages", "content", {"type": "image_url", "image_url": {"url": uri}}),
                "anthropic_messages": (AnthropicProviderAdapter(api_key="test"), "messages", "content",
                                       {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                                    "data": encoded}}),
                "gemini_native": (GeminiProviderAdapter(api_key="test"), "contents", "parts",
                                  {"inlineData": {"mimeType": "image/png", "data": encoded}}),
            }
            for proto, (adapter, key, field, image) in protocols.items():
                binding = ModelBinding(adapter.provider_id, adapter.model_id, proto, tool_mode="native")
                session = await adapter.open_session(binding)
                request = ModelRequest("t", "p", "s", "检查图片", "web", response_mode="native",
                                       attachments=[{"bytes_data": path.read_bytes(), "mimeType": "image/png",
                                                     "path": str(path)}])
                _, body = adapter._build_request_body(session, request)
                parts = body[key][0][field]
                assert parts[0]["text"] == request.user_text and image in parts, proto
                wire = json.dumps(body)
                assert wire.count(encoded) == 1 and path.name not in wire, proto
            return {"passed": True, "durationSec": round(time.perf_counter() - t0, 3),
                    "details": {"protocols": list(protocols), "pngBytes": len(raw)}}

        if case_id == "E25_godot4_project_create_and_readback":
            # An empty project exercises the production ConfigStore starter.
            h = _make_offline_harness(tmp, engine_kind="godot", empty_project=True)
            inspect = await _invoke_bridged(h, "godot.inspect", {}, call_idx=1)
            assert inspect.ok and inspect.verified and inspect.data["isGodotProject"], inspect
            assert inspect.data["project"]["mainScene"] == "res://scenes/main.tscn", inspect
            scene = await _invoke_bridged(h, "godot.read_scene", {"path": "scenes/main.tscn"}, call_idx=2)
            assert scene.ok and scene.verified and scene.data["version"], scene
            assert scene.data["nodes"][0]["name"] == "Main" and scene.data["format"] == 3, scene
            path, content = "scenes/main.gd", "extends Node2D\n"
            created = await _invoke_bridged(h, "project.create", {"path": path, "content": content}, call_idx=3)
            assert created.ok and created.verified and created.mutated, created
            read = await _invoke_bridged(h, "project.read", {"path": path}, call_idx=4)
            assert read.ok and read.verified and read.data["content"] == content, read
            assert (h["projDir"] / path).read_bytes() == content.encode("utf-8")
            verify = await _invoke_bridged(h, "godot.verify", {"headless": False}, call_idx=5)
            assert verify.ok and verify.verified, verify
            return {"passed": True, "durationSec": round(time.perf_counter() - t0, 3),
                    "details": {"mainScene": scene.data["path"], "script": path, "verification": "static"}}

        if case_id == "E26_locked_project_file_rejection":
            h = _make_offline_harness(tmp)
            root = h["projDir"]
            original = (root / "src/main.js").read_bytes()
            h["ctx"].update(lockedObjects=["src/main.js"], lockedPartPaths=["src/new.js"])
            create = {"path": "src/new.js", "content": "export const value = 1;\n"}
            batch = {"items": [{"op": "create", "path": "src/other.js", "content": create["content"]},
                               {"op": "update", "path": "src/main.js", "content": create["content"]}]}
            for idx, (name, args) in enumerate((("project.create", create), ("project.stage", batch)), 1):
                result = await _invoke_bridged(h, name, args, call_idx=idx)
                assert not (result.ok or result.mutated or result.verified), result
                assert result.status == "rejected" and result.data.get("code") == "locked", result
            assert (root / "src/main.js").read_bytes() == original
            assert not (root / "src/other.js").exists() and not (root / "src/new.js").exists()
            assert not h["journal"].writes(h["ctx"]["runId"])
            read = await _invoke_bridged(h, "project.read", {"path": "src/main.js"}, call_idx=3)
            assert read.ok and read.verified and read.data["content"].encode() == original, read
            return {"passed": True, "durationSec": round(time.perf_counter() - t0, 3),
                    "details": {"blocked": ["project.create", "project.stage"], "readbackUnchanged": True}}

        raise ValueError(f"Unknown eval case: {case_id}")


def run_offline_golden_suite(*, cases: list[str] | None = None, label: str = "") -> dict[str, Any]:
    selected = list(cases) if cases else list(GOLDEN_CASE_IDS)
    aci_profile = measure_aci_and_cache_profile()
    results: dict[str, Any] = {}
    passed = 0
    failed = 0
    t_all = time.perf_counter()
    for cid in selected:
        try:
            res = asyncio.run(_run_case_offline(cid))
        except Exception as exc:
            res = {"passed": False, "error": f"{type(exc).__name__}: {exc}", "durationSec": 0.0}
        results[cid] = res
        if res.get("passed"):
            passed += 1
        else:
            failed += 1
    return {
        "schemaVersion": SCHEMA_VERSION,
        "mode": "offline",
        "label": label,
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "summary": {
            "total": len(selected),
            "passed": passed,
            "failed": failed,
            "passRatePct": round((passed / len(selected)) * 100.0, 2) if selected else 0.0,
            "totalDurationSec": round(time.perf_counter() - t_all, 3),
        },
        "aciProfile": aci_profile,
        "cases": results,
    }


def compare_reports(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Compute exact before/after delta metrics across ACI tool surface, cache stability, and case pass rates."""
    b_plat = (baseline.get("aciProfile") or {}).get("platforms") or {}
    c_plat = (candidate.get("aciProfile") or {}).get("platforms") or {}
    platform_deltas: dict[str, Any] = {}
    for ek in sorted(set(b_plat.keys()) | set(c_plat.keys())):
        bp = b_plat.get(ek) or {}
        cp = c_plat.get(ek) or {}
        b_tools = int(bp.get("toolCount") or 0)
        c_tools = int(cp.get("toolCount") or 0)
        b_tok = int(bp.get("openaiResponsesEstTokens") or 0)
        c_tok = int(cp.get("openaiResponsesEstTokens") or 0)
        tok_pct = round(((c_tok - b_tok) / b_tok) * 100.0, 1) if b_tok > 0 else 0.0
        platform_deltas[ek] = {
            "toolCountBefore": b_tools,
            "toolCountAfter": c_tools,
            "toolCountDelta": c_tools - b_tools,
            "schemaTokensBefore": b_tok,
            "schemaTokensAfter": c_tok,
            "schemaTokensDeltaPct": tok_pct,
        }

    b_ad = (baseline.get("aciProfile") or {}).get("adapterPrefixStability") or {}
    c_ad = (candidate.get("aciProfile") or {}).get("adapterPrefixStability") or {}
    adapter_deltas: dict[str, Any] = {}
    for ad in sorted(set(b_ad.keys()) | set(c_ad.keys())):
        adapter_deltas[ad] = {
            "prefixStableBefore": bool((b_ad.get(ad) or {}).get("systemPrefixStable")),
            "prefixStableAfter": bool((c_ad.get(ad) or {}).get("systemPrefixStable")),
            "cacheHintBefore": bool(
                (b_ad.get(ad) or {}).get("hasExplicitCacheControl")
                or (b_ad.get(ad) or {}).get("hasPromptCacheKey")
            ),
            "cacheHintAfter": bool(
                (c_ad.get(ad) or {}).get("hasExplicitCacheControl")
                or (c_ad.get(ad) or {}).get("hasPromptCacheKey")
            ),
        }

    b_sum = baseline.get("summary") or {}
    c_sum = candidate.get("summary") or {}
    b_cases = baseline.get("cases") or {}
    c_cases = candidate.get("cases") or {}
    regressions = [
        cid for cid in sorted(set(b_cases.keys()) & set(c_cases.keys()))
        if b_cases[cid].get("passed") and not c_cases[cid].get("passed")
    ]
    fixes = [
        cid for cid in sorted(set(b_cases.keys()) & set(c_cases.keys()))
        if not b_cases[cid].get("passed") and c_cases[cid].get("passed")
    ]
    return {
        "baselineLabel": baseline.get("label") or "baseline",
        "candidateLabel": candidate.get("label") or "candidate",
        "passBefore": f"{b_sum.get('passed', 0)}/{b_sum.get('total', 0)}",
        "passAfter": f"{c_sum.get('passed', 0)}/{c_sum.get('total', 0)}",
        "regressions": regressions,
        "fixes": fixes,
        "platforms": platform_deltas,
        "adapters": adapter_deltas,
    }


def format_comparison_markdown(delta: dict[str, Any]) -> str:
    lines = [
        f"# Golden Eval Comparison: `{delta['baselineLabel']}` → `{delta['candidateLabel']}`",
        "",
        f"- **Functional Pass**: `{delta['passBefore']}` → `{delta['passAfter']}` | Regressions: `{len(delta['regressions'])}` | Fixes: `{len(delta['fixes'])}`",
        "",
        "## Platform Tool Surface & Native Schema Budget",
        "| Platform | Tools Before | Tools After | Δ Tools | Est Schema Tokens Before | After | Δ % |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for ek, row in delta["platforms"].items():
        lines.append(
            f"| `{ek}` | {row['toolCountBefore']} | {row['toolCountAfter']} | {row['toolCountDelta']:+d} | "
            f"{row['schemaTokensBefore']} | {row['schemaTokensAfter']} | {row['schemaTokensDeltaPct']:+.1f}% |"
        )
    lines.extend(
        [
            "",
            "## Native Adapter Prefix Cache Stability",
            "| Adapter | Prefix Stable (Before → After) | Explicit Cache Hint (Before → After) |",
            "|---|---|---|",
        ]
    )
    for ad, row in delta["adapters"].items():
        lines.append(
            f"| `{ad}` | {row['prefixStableBefore']} → {row['prefixStableAfter']} | "
            f"{row['cacheHintBefore']} → {row['cacheHintAfter']} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="GameCraft 26-case Golden Eval Harness & Comparator")
    parser.add_argument("--mode", choices=("offline",), default="offline")
    parser.add_argument("--label", default="")
    parser.add_argument("--out", default="", help="Write JSON report to path")
    parser.add_argument("--compare", nargs=2, metavar=("BASELINE", "CANDIDATE"), help="Compare two eval JSON reports")
    args = parser.parse_args(argv)

    if args.compare:
        b = json.loads(Path(args.compare[0]).read_text(encoding="utf-8"))
        c = json.loads(Path(args.compare[1]).read_text(encoding="utf-8"))
        delta = compare_reports(b, c)
        print(format_comparison_markdown(delta))
        if args.out:
            Path(args.out).write_text(json.dumps(delta, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0 if not delta["regressions"] else 1

    rep = run_offline_golden_suite(label=args.label or "current")
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"summary": rep["summary"], "aciProfile": rep["aciProfile"]}, ensure_ascii=False, indent=2))
    return 0 if rep["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
