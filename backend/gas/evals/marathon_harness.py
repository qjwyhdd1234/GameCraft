"""10-Turn Cross-Engine Human-AI Collaboration Marathon Eval Harness (Stage 6).

Exercises a realistic multi-turn game creation marathon across two projects in one shared
GameCraft data directory using real SQLite Journal, ConfigStore, ToolBridge (full authz,
transactions, CAS, read_freshness, undo & evidence), real disk I/O, and cold process restart:

  Turn 1:  Initialize structured cross-session progress checklist (progress.plan) + read/patch code
  Turn 2:  Create 2D 4-frame pixel knight sprite via sprite.render_spec (ergonomic fps/#RGB/transparent)
  Turn 3:  Generate procedural layered jump SFX WAV via sfx.generate + verify waveform/QA
  Turn 4:  In-place CAS sprite recolor (sprite.render_spec with assetId + baseVersion) + update progress
  Turn 5:  Human external edit conflict guard: user edits src/main.js & drops notes.txt in sprite exportDir;
           stale-version project.patch MUST be rejected without touching user edits
  Turn 6:  Re-read latest src/main.js, apply line-anchored project.patch preserving user edits
  Turn 7:  Simulated process cold restart: drop all in-memory instances, reopen StudioDB / ConfigStore /
           Journal / AgentOrchestrator / ToolBridge from disk; verify progress, history & recent_assets
  Turn 8:  Post-restart host undo (operation.undo) rolls sprite back to Turn 2 while preserving user notes.txt
  Turn 9:  Switch to Godot 4 Project B in same dataDir: inspect/read_scene/patch_scene, external .tscn edit
           triggers CAS rejection, re-read + patch + host operation.undo; assert zero cross-project leakage
  Turn 10: Cross-project audit & redacted diagnostics ZIP export verifying zero host-path or secret leaks
"""

from __future__ import annotations

import argparse
import asyncio
import json
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from ..agent.orchestrator import AgentOrchestrator
from ..agent.runtime import contracts, turn_ledger
from ..agent.runtime.journal import Journal
from ..agent.runtime.provider_contracts import ToolCallEnvelope, ToolResultEnvelope
from ..agent.runtime.tool_bridge import ToolBridge
from ..config import ConfigStore
from ..db import StudioDB
from ..engines.diagnostics_bundle import build_redacted_diagnostics_zip
from ..engines.studio_bridge import StudioBridge


def _make_runtime(data_dir: Path) -> dict[str, Any]:
    cfg = ConfigStore(data_dir / "config.json")
    db = StudioDB(data_dir / "studio.sqlite3")
    studio = StudioBridge()
    agent = AgentOrchestrator(cfg, db, studio)
    journal = Journal(db)
    agent.journal = journal
    bridge = ToolBridge()
    return {
        "cfg": cfg,
        "db": db,
        "studio": studio,
        "agent": agent,
        "journal": journal,
        "bridge": bridge,
    }


def _begin_turn(
    rt: dict[str, Any],
    *,
    data_dir: Path,
    project_id: str,
    session_id: str,
    engine_kind: str,
    proj_dir: Path,
    prompt: str,
    scope_epoch: str = "1",
) -> dict[str, Any]:
    cfg: ConfigStore = rt["cfg"]
    journal: Journal = rt["journal"]
    binding = contracts.digest(cfg.get_project(project_id))
    run_id, _ = journal.accept(
        session_id,
        project_id,
        prompt,
        "marathon",
        {
            "projectBinding": binding,
            "studio": {},
            "worker": False,
        },
    )
    return {
        "projectId": project_id,
        "sessionId": session_id,
        "runId": run_id,
        "turnId": run_id,
        "scopeEpoch": scope_epoch,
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
        "_projectBinding": binding,
    }


async def _call(
    rt: dict[str, Any],
    ctx: dict[str, Any],
    name: str,
    args: dict[str, Any],
    *,
    step: int,
) -> ToolResultEnvelope:
    cid = f"m_call_{ctx['runId'][:8]}_{step:03d}"
    ctx["callId"] = cid
    env = ToolCallEnvelope(
        cid,
        None,
        name,
        args,
        ctx["projectId"],
        ctx["sessionId"],
        str(ctx.get("scopeEpoch") or "1"),
        origin="model_native",
    )
    return await rt["bridge"].execute(rt["agent"], ctx, env, step=step)


def _complete_turn(rt: dict[str, Any], ctx: dict[str, Any], reply: str = "ok") -> None:
    rt["journal"].finish(ctx["runId"], "completed", {"status": "completed", "reply": reply})


def _seed_web_project(proj_dir: Path) -> None:
    (proj_dir / "src").mkdir(parents=True, exist_ok=True)
    (proj_dir / "index.html").write_text(
        "<!doctype html><html><body><canvas id='game'></canvas></body></html>\n",
        encoding="utf-8",
    )
    (proj_dir / "src" / "main.js").write_text(
        "export const PLAYER_SPEED = 120;\n"
        "export function step(dt) {\n"
        "  return PLAYER_SPEED * dt;\n"
        "}\n",
        encoding="utf-8",
    )


def _seed_godot_project(proj_dir: Path) -> None:
    (proj_dir / "scenes").mkdir(parents=True, exist_ok=True)
    (proj_dir / "scripts").mkdir(parents=True, exist_ok=True)
    (proj_dir / "project.godot").write_text(
        '; Engine configuration file.\n'
        'config_version=5\n\n'
        '[application]\n'
        'config/name="MarathonGodot"\n'
        'run/main_scene="res://scenes/main.tscn"\n',
        encoding="utf-8",
    )
    (proj_dir / "scenes" / "main.tscn").write_text(
        '[gd_scene load_steps=2 format=3]\n\n'
        '[ext_resource type="Script" path="res://scripts/player.gd" id="1_p"]\n\n'
        '[node name="Main" type="Node2D"]\n\n'
        '[node name="Player" type="CharacterBody2D" parent="."]\n'
        'position = Vector2(0, 0)\n'
        'script = ExtResource("1_p")\n',
        encoding="utf-8",
    )
    (proj_dir / "scripts" / "player.gd").write_text(
        "extends CharacterBody2D\n"
        "var speed: float = 200.0\n",
        encoding="utf-8",
    )


async def run_ten_turn_marathon_async(tmp_root: Path | None = None) -> dict[str, Any]:
    """Execute the full 10-turn cross-engine marathon and return a structured audit report."""
    owned_tmp = tmp_root is None
    root = Path(tempfile.mkdtemp(prefix="gc_marathon_")) if owned_tmp else Path(tmp_root)
    t_all = time.perf_counter()
    turns_report: list[dict[str, Any]] = []

    def record(turn_num: int, name: str, ok: bool, details: dict[str, Any]) -> None:
        turns_report.append(
            {"turn": turn_num, "name": name, "passed": bool(ok), "details": details}
        )

    try:
        data_dir = (root / "data").resolve()
        proj_web = (root / "proj_web").resolve()
        proj_godot = (root / "proj_godot").resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
        _seed_web_project(proj_web)
        _seed_godot_project(proj_godot)

        rt = _make_runtime(data_dir)
        added_web = rt["cfg"].add_project(str(proj_web), "MarathonWeb", "web")
        pid_web = str(added_web["activeProjectId"])
        rt["cfg"].save({**rt["cfg"].load(), "activeProjectId": pid_web})
        sid_web = rt["db"].create_session(pid_web)["id"]

        # ── Turn 1: Initialize progress checklist + read & patch gameplay script ──
        ctx1 = _begin_turn(
            rt, data_dir=data_dir, project_id=pid_web, session_id=sid_web,
            engine_kind="web", proj_dir=proj_web, prompt="Turn 1: plan & patch speed",
        )
        r_plan = await _call(
            rt, ctx1, "progress.plan",
            {
                "goal": "Build playable knight mini-game",
                "features": [
                    {"id": "f_core", "title": "Player movement", "priority": "P0"},
                    {"id": "f_sprite", "title": "Pixel knight sprite", "priority": "P1", "dependsOn": ["f_core"]},
                    {"id": "f_sfx", "title": "Jump SFX", "priority": "P2", "dependsOn": ["f_core"]},
                ],
            },
            step=1,
        )
        assert r_plan.ok and r_plan.verified, f"T1 progress.plan failed: {r_plan.summary}"
        r_read1 = await _call(rt, ctx1, "project.read", {"path": "src/main.js"}, step=2)
        assert r_read1.ok, f"T1 project.read failed: {r_read1.summary}"
        ver_js_1 = r_read1.data["version"]
        r_patch1 = await _call(
            rt, ctx1, "project.patch",
            {
                "path": "src/main.js",
                "baseVersion": ver_js_1,
                "oldText": "export const PLAYER_SPEED = 120;",
                "newText": "export const PLAYER_SPEED = 180;",
                "startLine": 1,
                "endLine": 2,
            },
            step=3,
        )
        assert r_patch1.ok and r_patch1.verified, f"T1 project.patch failed: {r_patch1.summary}"
        ver_js_2 = r_patch1.data.get("version") or (await _call(rt, ctx1, "project.read", {"path": "src/main.js"}, step=4)).data["version"]
        r_upd1 = await _call(
            rt, ctx1, "progress.update",
            {"featureId": "f_core", "status": "verified", "evidence": {"operationId": str(r_patch1.operation_id or ""), "artifactPath": "src/main.js"}},
            step=5,
        )
        assert r_upd1.ok and r_upd1.verified, f"T1 progress.update failed: {r_upd1.summary}"
        _complete_turn(rt, ctx1, "Turn 1 done")
        record(1, "plan_and_code_patch", True, {"mainJsVersion": ver_js_2})

        # ── Turn 2: Create 32x32 4-frame sprite via ergonomic PixelSpec ──
        ctx2 = _begin_turn(
            rt, data_dir=data_dir, project_id=pid_web, session_id=sid_web,
            engine_kind="web", proj_dir=proj_web, prompt="Turn 2: create knight sprite",
        )
        r_sp1 = await _call(
            rt, ctx2, "sprite.render_spec",
            {
                "title": "Knight",
                "width": 16,
                "height": 16,
                "fps": 8,
                "loop": True,
                "palette": {"plume": "#e44", "armor": "#89a", "trim": "#334"},
                "layers": [
                    {
                        "name": "body",
                        "ops": [
                            {"type": "rect", "x": 5, "y": 5, "width": 6, "height": 8, "color": "armor"},
                            {"type": "rect", "x": 6, "y": 2, "width": 4, "height": 3, "color": "plume"},
                        ],
                    },
                    {
                        "name": "feet_idle",
                        "ops": [
                            {"op": "pixel_stamp", "x": 5, "y": 13, "rows": ["t..t"], "colorMap": {"t": "trim", ".": "transparent"}},
                        ],
                    },
                    {
                        "name": "feet_walk",
                        "ops": [
                            {"op": "pixel_stamp", "x": 5, "y": 13, "rows": [".tt."], "colorMap": {"t": "trim", ".": ""}},
                        ],
                    },
                ],
                "frames": [
                    {"name": "idle_0", "hideLayers": ["feet_walk"]},
                    {"name": "walk_1", "hideLayers": ["feet_idle"]},
                ],
                "runQa": True,
            },
            step=1,
        )
        assert r_sp1.ok and r_sp1.verified, f"T2 sprite.render_spec failed: {r_sp1.summary} | {r_sp1.data}"
        sprite_asset_id = str(r_sp1.data["assetId"])
        sprite_v1 = str(r_sp1.data["versionId"])
        sprite_export_dir = str(r_sp1.data["exportDir"])
        exported_pngs = list((proj_web / sprite_export_dir).rglob("*.png"))
        assert exported_pngs, f"T2 no exported PNGs in {sprite_export_dir}: {list((proj_web / sprite_export_dir).glob('*'))}"
        _complete_turn(rt, ctx2, "Turn 2 done")
        record(2, "sprite_create_ergonomic", True, {"assetId": sprite_asset_id, "v1": sprite_v1})

        # ── Turn 3: Generate layered procedural jump SFX WAV ──
        ctx3 = _begin_turn(
            rt, data_dir=data_dir, project_id=pid_web, session_id=sid_web,
            engine_kind="web", proj_dir=proj_web, prompt="Turn 3: generate jump sfx",
        )
        r_sfx = await _call(
            rt, ctx3, "sfx.generate",
            {
                "title": "KnightJump",
                "seed": 42,
                "voices": [
                    {"waveform": "square", "startHz": 240, "endHz": 620, "durationSec": 0.18, "gain": 0.55},
                    {"waveform": "noise", "durationSec": 0.06, "gain": 0.18},
                ],
            },
            step=1,
        )
        assert r_sfx.ok and r_sfx.verified, f"T3 sfx.generate failed: {r_sfx.summary} | {r_sfx.data}"
        sfx_asset_id = str(r_sfx.data["assetId"])
        sfx_export_dir = str(r_sfx.data.get("exportDir") or "")
        exported_wavs = sorted((proj_web / sfx_export_dir).rglob("*.wav")) if sfx_export_dir else []
        assert exported_wavs, f"T3 wav missing in {sfx_export_dir}: {r_sfx.data}"
        sfx_wav_rel = exported_wavs[0].relative_to(proj_web).as_posix()
        r_upd_sfx = await _call(
            rt, ctx3, "progress.update",
            {"featureId": "f_sfx", "status": "verified", "evidence": {"operationId": str(r_sfx.operation_id or ""), "artifactPath": sfx_wav_rel}},
            step=2,
        )
        assert r_upd_sfx.ok and r_upd_sfx.verified, f"T3 progress.update sfx failed: {r_upd_sfx.summary}"
        _complete_turn(rt, ctx3, "Turn 3 done")
        record(3, "sfx_generate_and_progress", True, {"sfxAssetId": sfx_asset_id})

        # ── Turn 4: In-place CAS recolor of sprite (preserves assetId, increments version) ──
        ctx4 = _begin_turn(
            rt, data_dir=data_dir, project_id=pid_web, session_id=sid_web,
            engine_kind="web", proj_dir=proj_web, prompt="Turn 4: recolor plume gold",
        )
        r_sp2 = await _call(
            rt, ctx4, "sprite.render_spec",
            {
                "assetId": sprite_asset_id,
                "baseVersion": sprite_v1,
                "palette": {"plume": "#ffd700"},
                "runQa": True,
            },
            step=1,
        )
        assert r_sp2.ok and r_sp2.verified, f"T4 sprite recolor failed: {r_sp2.summary} | {r_sp2.data}"
        assert r_sp2.data["assetId"] == sprite_asset_id
        sprite_v2 = str(r_sp2.data["versionId"])
        assert sprite_v2 != sprite_v1, "T4 versionId must advance"
        op_id_sp2 = str(r_sp2.operation_id or "")
        assert op_id_sp2, "T4 must record undoable operation_id"
        r_upd_sp = await _call(
            rt, ctx4, "progress.update",
            {"featureId": "f_sprite", "status": "verified", "evidence": {"operationId": op_id_sp2, "artifactPath": f"{sprite_export_dir}/atlas.png"}},
            step=2,
        )
        assert r_upd_sp.ok and r_upd_sp.verified
        _complete_turn(rt, ctx4, "Turn 4 done")
        record(4, "sprite_inplace_recolor", True, {"v2": sprite_v2, "operationId": op_id_sp2})

        # ── Turn 5: Human external edit + user extra file conflict guard ──
        human_marker = "// HUMAN_EDIT_KEEP_ME"
        js_path = proj_web / "src" / "main.js"
        js_path.write_text(human_marker + "\n" + js_path.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
        user_extra_file = proj_web / sprite_export_dir / "human_notes.txt"
        user_extra_file.write_text("do not delete user file on undo\n", encoding="utf-8", newline="\n")

        ctx5 = _begin_turn(
            rt, data_dir=data_dir, project_id=pid_web, session_id=sid_web,
            engine_kind="web", proj_dir=proj_web, prompt="Turn 5: stale patch must fail",
        )
        r_stale = await _call(
            rt, ctx5, "project.patch",
            {
                "path": "src/main.js",
                "baseVersion": ver_js_2,  # stale after human edit!
                "oldText": "export const PLAYER_SPEED = 180;",
                "newText": "export const PLAYER_SPEED = 999;",
            },
            step=1,
        )
        assert not r_stale.ok, "T5 stale patch must be rejected on human concurrent edit"
        assert human_marker in js_path.read_text(encoding="utf-8")
        assert "PLAYER_SPEED = 180" in js_path.read_text(encoding="utf-8")
        _complete_turn(rt, ctx5, "Turn 5 conflict protected")
        record(5, "human_edit_cas_conflict_guard", True, {"errorCode": r_stale.error_code})

        # ── Turn 6: Re-read latest file and patch cleanly preserving human edit ──
        ctx6 = _begin_turn(
            rt, data_dir=data_dir, project_id=pid_web, session_id=sid_web,
            engine_kind="web", proj_dir=proj_web, prompt="Turn 6: refresh and patch",
        )
        r_read6 = await _call(rt, ctx6, "project.read", {"path": "src/main.js"}, step=1)
        assert r_read6.ok and human_marker in str(r_read6.data.get("content") or ""), f"T6 read failed: {r_read6.data}"
        ver_js_human = r_read6.data["version"]
        assert ver_js_human != ver_js_2
        r_patch6 = await _call(
            rt, ctx6, "project.patch",
            {
                "path": "src/main.js",
                "baseVersion": ver_js_human,
                "oldText": "export const PLAYER_SPEED = 180;",
                "newText": "export const PLAYER_SPEED = 220;",
                "startLine": 1,
                "endLine": 4,
            },
            step=2,
        )
        assert r_patch6.ok and r_patch6.verified, f"T6 refreshed patch failed: {r_patch6.summary}"
        js_after_6 = js_path.read_text(encoding="utf-8")
        assert human_marker in js_after_6 and "PLAYER_SPEED = 220" in js_after_6
        _complete_turn(rt, ctx6, "Turn 6 done")
        record(6, "refresh_and_preserve_human_edit", True, {"version": r_patch6.data.get("version")})

        # ── Turn 7: Cold process restart recovery ──
        del rt  # drop all in-memory state
        rt = _make_runtime(data_dir)
        ctx7 = _begin_turn(
            rt, data_dir=data_dir, project_id=pid_web, session_id=sid_web,
            engine_kind="web", proj_dir=proj_web, prompt="Turn 7: cold restart recovery",
        )
        r_prog7 = await _call(rt, ctx7, "progress.read", {}, step=1)
        assert r_prog7.ok, f"T7 progress.read after restart failed: {r_prog7.summary}"
        counts7 = r_prog7.data.get("counts") or {}
        assert int(counts7.get("verified") or 0) == 3, f"T7 expected 3 verified features, got {counts7}"
        r_hist7 = await _call(rt, ctx7, "operation.history", {"limit": 20}, step=2)
        assert r_hist7.ok, f"T7 operation.history failed: {r_hist7.summary}"
        ops7 = r_hist7.data.get("operations") or []
        op_ids7 = {str(o.get("operationId") or o.get("id") or "") for o in ops7}
        assert op_id_sp2 in op_ids7, f"T7 op_id_sp2 {op_id_sp2} missing after restart: {op_ids7}"
        _complete_turn(rt, ctx7, "Turn 7 recovered")
        record(7, "cold_restart_recovery", True, {"verifiedFeatures": 3, "recoveredOps": len(ops7)})

        # ── Turn 8: Post-restart host undo protects user extra file, then succeeds cleanly once moved ──
        ctx8 = _begin_turn(
            rt, data_dir=data_dir, project_id=pid_web, session_id=sid_web,
            engine_kind="web", proj_dir=proj_web, prompt="Turn 8: undo sprite recolor safely",
        )
        r_undo8_blocked = await _call(
            rt, ctx8, "operation.undo",
            {"operationId": op_id_sp2, "scope": "operation"},
            step=1,
        )
        assert not r_undo8_blocked.ok, "T8 undo must refuse when unknown user file exists in sprite export dir"
        assert str(r_undo8_blocked.data.get("code") or r_undo8_blocked.error_code or "") == "undo_conflict", r_undo8_blocked.data
        assert user_extra_file.is_file(), "T8 refused undo must NEVER delete user-created extra file!"
        assert user_extra_file.read_text(encoding="utf-8") == "do not delete user file on undo\n"

        _complete_turn(rt, ctx8, "Turn 8A undo conflict protected")

        # User moves extra notes file out of export dir and starts follow-up turn; undo must succeed cleanly
        moved_notes = proj_web / "human_notes.txt"
        user_extra_file.rename(moved_notes)
        ctx8b = _begin_turn(
            rt, data_dir=data_dir, project_id=pid_web, session_id=sid_web,
            engine_kind="web", proj_dir=proj_web, prompt="Turn 8B: retry undo after moving human notes",
        )
        r_undo8 = await _call(
            rt, ctx8b, "operation.undo",
            {"operationId": op_id_sp2, "scope": "operation"},
            step=1,
        )
        assert r_undo8.ok and r_undo8.verified, f"T8 sprite undo failed after clearing extra file: {r_undo8.summary} | {r_undo8.data}"
        assert moved_notes.is_file()
        meta_file = proj_web / sprite_export_dir / "sprite_spec.json"
        if meta_file.is_file():
            restored_spec = json.loads(meta_file.read_text(encoding="utf-8"))
            assert str((restored_spec.get("palette") or {}).get("plume", "")).lower() != "#ffd700"
        _complete_turn(rt, ctx8b, "Turn 8B clean rollback verified")
        record(8, "post_restart_undo_conflict_and_rollback", True, {"conflictBlocked": True, "rollbackVerified": True})

        # ── Turn 9: Switch to Godot 4 Project B, CAS guard + cross-project isolation ──
        added_gd = rt["cfg"].add_project(str(proj_godot), "MarathonGodot", "godot")
        pid_gd = str(added_gd["activeProjectId"])
        rt["cfg"].save({**rt["cfg"].load(), "activeProjectId": pid_gd})
        sid_gd = rt["db"].create_session(pid_gd)["id"]
        ctx9 = _begin_turn(
            rt, data_dir=data_dir, project_id=pid_gd, session_id=sid_gd,
            engine_kind="godot", proj_dir=proj_godot, prompt="Turn 9: godot scene patch & isolation",
            scope_epoch="2",
        )
        # Cross-project undo attack: attempting to undo Project A's op from Project B must fail!
        r_cross_undo = await _call(
            rt, ctx9, "operation.undo",
            {"operationId": op_id_sp2, "scope": "operation"},
            step=1,
        )
        assert not r_cross_undo.ok, "T9 cross-project undo from Project B must be blocked!"

        r_g_insp = await _call(rt, ctx9, "godot.inspect", {}, step=2)
        assert r_g_insp.ok, f"T9 godot.inspect failed: {r_g_insp.summary}"
        r_g_read = await _call(rt, ctx9, "godot.read_scene", {"path": "scenes/main.tscn"}, step=3)
        assert r_g_read.ok, f"T9 godot.read_scene failed: {r_g_read.summary}"
        tscn_v1 = str(r_g_read.data["version"])

        # Human edits main.tscn externally before Agent writes
        tscn_path = proj_godot / "scenes" / "main.tscn"
        tscn_path.write_text(
            tscn_path.read_text(encoding="utf-8") + "\n# human godot tweak\n",
            encoding="utf-8",
        )
        r_g_stale = await _call(
            rt, ctx9, "godot.patch_scene",
            {
                "path": "scenes/main.tscn",
                "expectedVersion": tscn_v1,
                "ops": [{"op": "set_properties", "name": "Player", "properties": {"position": "Vector2(64, 0)"}}],
            },
            step=4,
        )
        assert not r_g_stale.ok, "T9 stale godot.patch_scene must be rejected after external edit!"
        _complete_turn(rt, ctx9, "Turn 9A godot CAS conflict protected")

        ctx9b = _begin_turn(
            rt, data_dir=data_dir, project_id=pid_gd, session_id=sid_gd,
            engine_kind="godot", proj_dir=proj_godot, prompt="Turn 9B: re-read godot scene, patch & undo",
            scope_epoch="2",
        )
        r_g_read2 = await _call(rt, ctx9b, "godot.read_scene", {"path": "scenes/main.tscn"}, step=1)
        assert r_g_read2.ok, f"T9B godot.read_scene failed: {r_g_read2.summary}"
        tscn_v2 = str(r_g_read2.data["version"])
        assert tscn_v2 != tscn_v1
        r_g_patch = await _call(
            rt, ctx9b, "godot.patch_scene",
            {
                "path": "scenes/main.tscn",
                "expectedVersion": tscn_v2,
                "ops": [{"op": "set_properties", "name": "Player", "properties": {"position": "Vector2(64, 0)"}}],
            },
            step=2,
        )
        assert r_g_patch.ok and r_g_patch.verified, f"T9B godot.patch_scene failed: {r_g_patch.summary}"
        assert "position = Vector2(64, 0)" in tscn_path.read_text(encoding="utf-8")
        gd_op_id = str(r_g_patch.operation_id or "")
        assert gd_op_id
        r_g_undo = await _call(
            rt, ctx9b, "operation.undo",
            {"operationId": gd_op_id, "scope": "operation"},
            step=3,
        )
        assert r_g_undo.ok and r_g_undo.verified, f"T9B godot undo failed: {r_g_undo.summary}"
        assert "position = Vector2(0, 0)" in tscn_path.read_text(encoding="utf-8")
        assert "# human godot tweak" in tscn_path.read_text(encoding="utf-8")
        _complete_turn(rt, ctx9b, "Turn 9B godot CAS & isolation verified")
        record(9, "godot4_cas_undo_and_cross_project_isolation", True, {"godotOpId": gd_op_id})

        # ── Turn 10: Final audit & redacted diagnostics ZIP zero-leak check ──
        # Plant a synthetic secret in a log file under data_dir to confirm diagnostics bundle redacts it
        synthetic_secret = "sk-proj-MARATHONSECRETKEY998877665544332211"
        logs_dir = data_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        (logs_dir / "marathon_probe.log").write_text(
            f"connected project={proj_web} key={synthetic_secret}\n",
            encoding="utf-8",
        )
        zip_bytes, _manifest = build_redacted_diagnostics_zip(
            rt["cfg"],
            data_dir,
            project_id=pid_web,
        )
        leaks: list[str] = []
        with zipfile.ZipFile(zip_bytes if hasattr(zip_bytes, "read") else __import__("io").BytesIO(zip_bytes), "r") as zf:
            file_count = len(zf.namelist())
            for name in zf.namelist():
                txt = zf.read(name).decode("utf-8", errors="replace")
                if synthetic_secret in txt:
                    leaks.append(f"secret:{name}")
                if str(proj_web) in txt or str(proj_godot) in txt or str(data_dir) in txt:
                    leaks.append(f"host_path:{name}")
        assert file_count > 0 and not leaks, f"T10 diagnostics redaction leaked: {leaks}"
        # Confirm recent_turn_references helper on Project B stays isolated from Project A handles
        binding_web = contracts.digest(rt["cfg"].get_project(pid_web))
        recent_gd, _writes_gd = turn_ledger.recent_turn_references(rt["journal"], ctx9, contracts.digest(rt["cfg"].get_project(pid_gd)))
        assert all(a.get("assetId") != sprite_asset_id for a in recent_gd), "T10 Project B leaked Project A asset handle!"
        # Confirm Project A's human edits remain intact after Project B operations
        assert human_marker in js_path.read_text(encoding="utf-8")
        assert moved_notes.is_file()
        record(10, "diagnostics_redaction_and_final_audit", True, {"zipEntries": file_count, "leaks": leaks, "webBindingPrefix": binding_web[:8]})

        passed_count = sum(1 for t in turns_report if t["passed"])
        return {
            "schemaVersion": "gamecraft.marathon.v1",
            "passed": passed_count == 10,
            "turnsPassed": passed_count,
            "turnsTotal": 10,
            "durationSec": round(time.perf_counter() - t_all, 3),
            "turns": turns_report,
        }
    finally:
        if owned_tmp:
            import shutil
            shutil.rmtree(root, ignore_errors=True)


def run_ten_turn_marathon(tmp_root: Path | None = None) -> dict[str, Any]:
    return asyncio.run(run_ten_turn_marathon_async(tmp_root))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="GameCraft 10-Turn Cross-Engine Marathon Eval Harness")
    parser.add_argument("--out", default="", help="Optional path to write JSON report")
    args = parser.parse_args(argv)
    rep = run_ten_turn_marathon()
    if args.out:
        Path(args.out).write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
