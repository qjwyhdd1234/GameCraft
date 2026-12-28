"""Batch R1-B unit tests: runtime_policy effort/binding, intake freeze, and telemetry R1 fields."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from gas.agent.runtime import intake
from gas.agent.runtime.telemetry import TurnTelemetry
from gas.agent.runtime_policy import (
    SPEED_TO_EFFORT,
    AgentRuntimePolicy,
    resolve_effective_effort,
    resolve_model_binding,
    resolve_protocol_for_provider,
)
from gas.config import ConfigStore
from gas.db import StudioDB


class _NoopSteerBroker:
    def has_pending(self, _sid: str) -> bool:
        return False


class TestR1PolicyIntakeTelemetry(unittest.TestCase):
    def test_speed_to_effort_four_tier_priority(self) -> None:
        self.assertEqual(
            SPEED_TO_EFFORT,
            {"fast": "low", "balanced": "medium", "quality": "high", "deep": "high"},
        )
        # 1. effort_override beats everything
        self.assertEqual(
            resolve_effective_effort(
                effort_override="high",
                explicit_effort="low",
                speed="fast",
                provider_default="medium",
            ),
            ("high", "effort_override"),
        )
        # 2. explicit_effort beats speed and provider_default
        self.assertEqual(
            resolve_effective_effort(
                effort_override=None,
                explicit_effort="low",
                speed="quality",
                provider_default="medium",
            ),
            ("low", "explicit_effort"),
        )
        # 3. speed mapping beats provider_default
        for sp, expected in SPEED_TO_EFFORT.items():
            self.assertEqual(
                resolve_effective_effort(speed=sp, provider_default="medium"),
                (expected, "speed"),
            )
        # 4. provider_default fallback
        self.assertEqual(
            resolve_effective_effort(speed="unknown_mode", provider_default="medium"),
            ("medium", "default"),
        )

    def test_resolve_protocol_for_provider(self) -> None:
        self.assertEqual(resolve_protocol_for_provider("cli_codex"), "cli_session")
        self.assertEqual(resolve_protocol_for_provider("cli_agy"), "cli_session")
        self.assertEqual(resolve_protocol_for_provider("cli_claude"), "cli_session")
        self.assertEqual(resolve_protocol_for_provider("gemini_api", prefer_native=True), "gemini_native")
        self.assertEqual(resolve_protocol_for_provider("gemini_api", prefer_native=False), "json_compat")
        self.assertEqual(resolve_protocol_for_provider("anthropic_api", prefer_native=True), "anthropic_messages")
        self.assertEqual(resolve_protocol_for_provider("openai_compat", prefer_native=True), "openai_chat")
        self.assertEqual(
            resolve_protocol_for_provider(
                "custom:p1",
                channel_cfg={"wireApi": "responses"},
                prefer_native=True,
            ),
            "openai_responses",
        )
        self.assertEqual(
            resolve_protocol_for_provider(
                "custom:p2",
                channel_cfg={"protocol": "anthropic_messages"},
                prefer_native=False,
            ),
            "anthropic_messages",
        )
        # Legacy AgentRuntimePolicy.resolve_model remains unchanged
        pol = AgentRuntimePolicy(tiered_routing_enabled=True, fast_model_override="fast-m", strong_model_override="strong-m")
        self.assertEqual(pol.resolve_model("base-m", read_only=True), "fast-m")
        self.assertEqual(pol.resolve_model("base-m", read_only=False), "strong-m")

    def test_binding_fingerprint_changes_on_effort_project_and_engine(self) -> None:
        eng_cfg = {"provider": "openai_compat", "model": "gpt-test"}
        b_low, c_low = resolve_model_binding(eng_cfg, speed="fast", session_id="s1", prefer_native=False)
        b_high, _ = resolve_model_binding(eng_cfg, effort_override="high", speed="fast", session_id="s1", prefer_native=False)
        self.assertEqual(b_low.effort, "low")
        self.assertEqual(b_low.effort_source, "speed")
        self.assertEqual(b_low.speed, "fast")
        self.assertEqual(b_high.effort, "high")
        self.assertEqual(b_high.effort_source, "effort_override")
        self.assertEqual(b_low.tool_mode, "compat_json")
        self.assertIsInstance(c_low.to_dict(), dict)

        fp_base = b_low.fingerprint(project_id="p_a", session_id="s1", engine_kind="web")
        fp_eff = b_high.fingerprint(project_id="p_a", session_id="s1", engine_kind="web")
        fp_proj = b_low.fingerprint(project_id="p_b", session_id="s1", engine_kind="web")
        fp_eng = b_low.fingerprint(project_id="p_a", session_id="s1", engine_kind="roblox")
        self.assertNotEqual(fp_base, fp_eff)
        self.assertNotEqual(fp_base, fp_proj)
        self.assertNotEqual(fp_base, fp_eng)

    def test_intake_freezes_model_binding_caps_and_speed_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            root_web = data / "web_proj"
            root_web.mkdir()
            cfg = ConfigStore(data / "config.json")
            cfg.save(
                {
                    **cfg.load(),
                    "engine": {
                        "provider": "openai_compat",
                        "model": "gpt-test",
                        "openaiModel": "gpt-test",
                    },
                }
            )
            added = cfg.add_project(str(root_web), "web", "web")
            pid = added["activeProjectId"]
            db = StudioDB(data / "studio.db")
            sid = db.create_session(pid)["id"]
            agent = SimpleNamespace(
                db=db,
                config_store=cfg,
                steer_broker=_NoopSteerBroker(),
                get_active_session=lambda: sid,
            )

            ctx_fast, cli_fast = intake.resolve(
                agent,
                {
                    "session_id": sid,
                    "project_id": pid,
                    "user_text": "Inspect project",
                    "mode": "agent",
                    "speed": "fast",
                },
            )
            ctx_ovr, cli_ovr = intake.resolve(
                agent,
                {
                    "session_id": sid,
                    "project_id": pid,
                    "user_text": "Inspect project",
                    "mode": "agent",
                    "speed": "fast",
                    "effortOverride": "high",
                },
            )
            self.assertEqual(ctx_fast["speed"], "fast")
            self.assertEqual(ctx_fast["resolvedEffort"], "low")
            self.assertEqual(ctx_fast["effortSource"], "speed")
            self.assertEqual(cli_fast.binding.effort, "low")
            self.assertEqual(ctx_fast["modelBinding"]["effort"], "low")
            self.assertIn("nativeToolCalls", ctx_fast["providerCapabilities"])

            self.assertEqual(ctx_ovr["resolvedEffort"], "high")
            self.assertEqual(ctx_ovr["effortSource"], "effort_override")
            self.assertEqual(cli_ovr.binding.effort, "high")
            self.assertNotEqual(ctx_fast["bindingFingerprint"], ctx_ovr["bindingFingerprint"])

            # Explicit request effort beats speed; omitting both uses cfg_engine.effort
            ctx_exp, _ = intake.resolve(
                agent,
                {
                    "session_id": sid,
                    "project_id": pid,
                    "user_text": "Inspect project",
                    "mode": "agent",
                    "speed": "fast",
                    "effort": "medium",
                },
            )
            self.assertEqual(ctx_exp["resolvedEffort"], "medium")
            self.assertEqual(ctx_exp["effortSource"], "explicit_effort")
            ctx_def, _ = intake.resolve(
                agent,
                {
                    "session_id": sid,
                    "project_id": pid,
                    "user_text": "Inspect project",
                    "mode": "agent",
                },
            )
            self.assertEqual(ctx_def["resolvedEffort"], "high")
            self.assertEqual(ctx_def["effortSource"], "explicit_effort")

            # Telemetry reflects bound effort/protocol/stage timings without dropping legacy keys
            tel = TurnTelemetry(turn_id="t1", project_id=pid, request_id="r1", run_id="run1")
            tel.record_model_binding(ctx_fast["modelBinding"], ctx_fast["providerCapabilities"], session_reused=True)
            tel.record_stage_ms("adapterInitMs", 1.25)
            tel.record_stage_ms("ttftMs", 42.5)
            tel.record_stage_ms("unknownIgnoredKey", 99.0)
            tel.record_error_category("PROVIDER_TIMEOUT")
            tel.mark_completed()
            snap = tel.to_dict()
            self.assertEqual(snap["effort"], "low")
            self.assertEqual(snap["effortSource"], "speed")
            self.assertEqual(snap["protocol"], ctx_fast["modelBinding"]["protocol"])
            self.assertEqual(snap["toolMode"], "compat_json")
            self.assertIs(snap["sessionReused"], True)
            self.assertEqual(snap["extraModelRoundTrips"], 0)
            self.assertEqual(snap["errorCategory"], "PROVIDER_TIMEOUT")
            self.assertEqual(snap["adapterInitMs"], 1.25)
            self.assertEqual(snap["ttftMs"], 42.5)
            self.assertIsNone(snap["cancelToStoppedMs"])
            self.assertNotIn("unknownIgnoredKey", snap["stageMs"])
            for legacy_key in ("turnId", "projectId", "completionMs", "toolUnionMs", "modelUnionMs", "usage", "eventsMs"):
                self.assertIn(legacy_key, snap)


if __name__ == "__main__":
    unittest.main()
