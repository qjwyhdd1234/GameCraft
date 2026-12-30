"""Unit and HTTP integration tests for Stage 4B environment health and redacted diagnostics bundle."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gas.api_stage4_onboarding import create_stage4_onboarding_router
from gas.engines.diagnostics_bundle import (
    build_redacted_diagnostics_zip,
    collect_environment_health,
    redact_diagnostics_text,
    sanitize_diagnostics_obj,
)

EXPECTED_CHECK_IDS = (
    "runtime",
    "ai_channels",
    "vision_voice",
    "browser",
    "cad_3d",
    "engines",
    "mcp",
    "workspace",
)

FAKE_OPENAI_KEY = "sk-proj1234567890abcdefXYZ"
FAKE_GEMINI_KEY = "AIzaSyD1234567890abcdefghijKLMNO"
FAKE_GHP_TOKEN = "ghp_1234567890abcdefghijKLMNO12345"
FAKE_GH_PAT = "github_pat_1234567890abcdefghij_KLMNOPQ"
FAKE_BEARER = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.testpayload"
FAKE_CLASH_SECRET = "my-ultra-clash-secret-9988"
FAKE_TUNNEL_TOKEN = "tunnel-secret-value-7766"
FAKE_MCP_SECRET = "mcp-env-secret-443322"


class _FakeConfigStore:
    def __init__(self, cfg: dict, path: Path) -> None:
        self._cfg = cfg
        self.path = path

    def load(self) -> dict:
        return json.loads(json.dumps(self._cfg))

    def get_project(self, project_id: str | None = None) -> dict | None:
        projects = self._cfg.get("projects") or []
        if project_id:
            for p in projects:
                if p.get("id") == project_id:
                    return p
            return None
        return projects[0] if projects else None


def _make_sample_config(project_root: Path) -> dict:
    return {
        "activeProjectId": "demo-game",
        "projects": [
            {
                "id": "demo-game",
                "name": "Demo Game",
                "root": str(project_root),
                "kind": "web",
            }
        ],
        "engine": {
            "provider": "openai_compat",
            "model": "gpt-4.1",
            "openaiApiKey": FAKE_OPENAI_KEY,
            "geminiApiKeys": [FAKE_GEMINI_KEY],
            "customProviders": [
                {"id": "custom1", "name": "MyCustom", "apiKey": "sk-customkey999999999999"},
            ],
            "agyBin": "",
            "codexBin": "",
        },
        "updater": {
            "token": FAKE_GHP_TOKEN,
        },
        "network": {
            "clashSecret": FAKE_CLASH_SECRET,
        },
        "mcpGateway": {
            "namedTunnelToken": FAKE_TUNNEL_TOKEN,
        },
    }


class TestStage4BHealthDiagnostics(unittest.TestCase):
    def test_redact_text_credentials_and_urls(self) -> None:
        sample = "\n".join(
            [
                f"openai={FAKE_OPENAI_KEY}",
                f"gemini={FAKE_GEMINI_KEY}",
                f"ghp={FAKE_GHP_TOKEN}",
                f"pat={FAKE_GH_PAT}",
                f"Authorization: Bearer {FAKE_BEARER}",
                "proxy=https://alice:superpass123@proxy.local:8080/path",
                "url=https://api.example.com/v1?api_key=querykey123&token=qtok456&secret=qsec789&password=qpass000&ok=1",
                "password=plain_password_value",
                'json={"apiKey": "jsonsecret123", "cookie": "sid=abc123", "authorization": "Token xyz"}',
                "custom=my-explicit-extra-secret-42",
            ]
        )
        out = redact_diagnostics_text(sample, extra_secrets=["my-explicit-extra-secret-42"])
        for leaked in (
            FAKE_OPENAI_KEY,
            FAKE_GEMINI_KEY,
            FAKE_GHP_TOKEN,
            FAKE_GH_PAT,
            FAKE_BEARER,
            "superpass123",
            "querykey123",
            "qtok456",
            "qsec789",
            "qpass000",
            "plain_password_value",
            "jsonsecret123",
            "sid=abc123",
            "my-explicit-extra-secret-42",
        ):
            self.assertNotIn(leaked, out, f"Secret leaked in redacted output: {leaked}")
        self.assertIn("ok=1", out)
        self.assertIn("Bearer [REDACTED]", out)

    def test_redact_text_home_directories(self) -> None:
        host_home = str(Path.home())
        sample = (
            f"host={host_home}/work/game "
            f"mac=/Users/alice_dev/.local/bin/codex "
            f"linux=/home/bob/projects/foo "
            f"win=C:\\Users\\charlie\\AppData\\Local\\GameCraft "
            f"win_json=C:\\\\Users\\\\diana\\\\Documents\\\\game"
        )
        out = redact_diagnostics_text(sample)
        self.assertNotIn(host_home, out)
        self.assertNotIn("/Users/alice_dev", out)
        self.assertNotIn("/home/bob", out)
        self.assertNotIn("C:\\Users\\charlie", out)
        self.assertNotIn("diana", out)
        self.assertGreaterEqual(out.count("<HOME>"), 5)

    def test_sanitize_diagnostics_obj_recursive_and_preserves_counts(self) -> None:
        raw = {
            "engine": {
                "openaiApiKey": FAKE_OPENAI_KEY,
                "geminiApiKeys": [FAKE_GEMINI_KEY],
                "model": "gpt-4.1",
            },
            "network": {"clashSecret": FAKE_CLASH_SECRET},
            "telemetry": {
                "inputTokens": 1200,
                "output_tokens": 340,
                "max_tokens": 8192,
                "allowWrites": False,
                "note": f"Called from /Users/tester/game with Bearer {FAKE_BEARER}",
            },
            "nested": [
                {"api_key": "abc123", "password": "pw", "cookie": "c=1", "ok": True},
                f"extra=top-secret-xyz-99",
            ],
        }
        cleaned = sanitize_diagnostics_obj(raw, extra_secrets=["top-secret-xyz-99"])
        self.assertEqual(cleaned["engine"]["openaiApiKey"], "[REDACTED]")
        self.assertEqual(cleaned["engine"]["geminiApiKeys"], "[REDACTED]")
        self.assertEqual(cleaned["engine"]["model"], "gpt-4.1")
        self.assertEqual(cleaned["network"]["clashSecret"], "[REDACTED]")
        self.assertEqual(cleaned["telemetry"]["inputTokens"], 1200)
        self.assertEqual(cleaned["telemetry"]["output_tokens"], 340)
        self.assertEqual(cleaned["telemetry"]["max_tokens"], 8192)
        self.assertFalse(cleaned["telemetry"]["allowWrites"])
        self.assertNotIn("/Users/tester", cleaned["telemetry"]["note"])
        self.assertNotIn(FAKE_BEARER, cleaned["telemetry"]["note"])
        self.assertEqual(cleaned["nested"][0]["api_key"], "[REDACTED]")
        self.assertEqual(cleaned["nested"][0]["password"], "[REDACTED]")
        self.assertEqual(cleaned["nested"][0]["cookie"], "[REDACTED]")
        self.assertTrue(cleaned["nested"][0]["ok"])
        self.assertNotIn("top-secret-xyz-99", cleaned["nested"][1])

    def test_collect_environment_health_8_dimensions_and_no_leaks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            proj_dir = Path(tmp) / "project"
            data_dir.mkdir(parents=True)
            (proj_dir / ".gamecraft").mkdir(parents=True)
            (proj_dir / ".gamecraft" / "progress_ledger.json").write_text("{}", encoding="utf-8")
            store = _FakeConfigStore(_make_sample_config(proj_dir), data_dir / "config.json")

            health = collect_environment_health(store, data_dir, project_id="demo-game")
            self.assertTrue(health["ok"])
            self.assertEqual(health["summary"]["total"], 8)
            ids = [c["id"] for c in health["checks"]]
            self.assertEqual(ids, list(EXPECTED_CHECK_IDS))
            for check in health["checks"]:
                self.assertIn(check["status"], ("ok", "warn", "missing"))
                self.assertTrue(check["label"])
                self.assertTrue(check["summary"])
                self.assertIn("fixHint", check)

            sum_counts = health["summary"]
            self.assertEqual(sum_counts["ok"] + sum_counts["warn"] + sum_counts["missing"], 8)
            self.assertGreaterEqual(health["readinessPct"], 0)
            self.assertLessEqual(health["readinessPct"], 100)

            serialized = json.dumps(health, ensure_ascii=False)
            for forbidden in (
                FAKE_OPENAI_KEY,
                FAKE_GEMINI_KEY,
                FAKE_GHP_TOKEN,
                FAKE_CLASH_SECRET,
                FAKE_TUNNEL_TOKEN,
                str(Path.home()),
            ):
                self.assertNotIn(forbidden, serialized)

    def test_collect_environment_health_low_disk_warns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            proj_dir = Path(tmp) / "project"
            data_dir.mkdir()
            proj_dir.mkdir()
            store = _FakeConfigStore(_make_sample_config(proj_dir), data_dir / "config.json")

            fake_usage = type("Usage", (), {"total": 100 * 1024**3, "used": 98 * 1024**3, "free": 1 * 1024**3})()
            with patch("gas.engines.diagnostics_bundle.shutil.disk_usage", return_value=fake_usage):
                health = collect_environment_health(store, data_dir)
            rt = next(c for c in health["checks"] if c["id"] == "runtime")
            self.assertEqual(rt["status"], "warn")
            self.assertIn("3GB", rt["fixHint"])

    def test_collect_environment_health_workspace_states(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            missing_dir = Path(tmp) / "does-not-exist"

            s_missing = _FakeConfigStore(_make_sample_config(missing_dir), data_dir / "config.json")
            ws_missing = next(c for c in collect_environment_health(s_missing, data_dir)["checks"] if c["id"] == "workspace")
            self.assertEqual(ws_missing["status"], "missing")

            existing_dir = Path(tmp) / "exists"
            existing_dir.mkdir()
            s_warn = _FakeConfigStore(_make_sample_config(existing_dir), data_dir / "config.json")
            ws_warn = next(c for c in collect_environment_health(s_warn, data_dir)["checks"] if c["id"] == "workspace")
            self.assertEqual(ws_warn["status"], "warn")

            (existing_dir / ".gamecraft").mkdir()
            (existing_dir / ".gamecraft" / "progress_ledger.json").write_text("{}", encoding="utf-8")
            ws_ok = next(c for c in collect_environment_health(s_warn, data_dir)["checks"] if c["id"] == "workspace")
            self.assertEqual(ws_ok["status"], "ok")

    def test_collect_environment_health_mcp_counts_without_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            proj_dir = Path(tmp) / "project"
            data_dir.mkdir()
            proj_dir.mkdir()
            mcp_cfg = {
                "mcpServers": {
                    "godot-bridge": {
                        "command": "node",
                        "args": ["server.js"],
                        "env": {"API_TOKEN": FAKE_MCP_SECRET},
                        "allowWrites": True,
                    },
                    "readonly-docs": {
                        "command": "python3",
                        "args": ["docs.py"],
                        "allowWrites": False,
                    },
                }
            }
            (data_dir / "mcp_servers.json").write_text(json.dumps(mcp_cfg), encoding="utf-8")
            store = _FakeConfigStore(_make_sample_config(proj_dir), data_dir / "config.json")

            health = collect_environment_health(store, data_dir)
            mcp_check = next(c for c in health["checks"] if c["id"] == "mcp")
            self.assertEqual(mcp_check["status"], "ok")
            self.assertEqual(mcp_check["details"]["total"], 2)
            self.assertEqual(mcp_check["details"]["enabled"], 2)
            self.assertEqual(mcp_check["details"]["allowWrites"], 1)
            self.assertNotIn(FAKE_MCP_SECRET, json.dumps(health))

    def test_collect_environment_health_engines_godot_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            proj_dir = Path(tmp) / "project"
            data_dir.mkdir()
            proj_dir.mkdir()
            store = _FakeConfigStore(_make_sample_config(proj_dir), data_dir / "config.json")

            with patch.dict(sys.modules, {"gas.engines.godot4.cli_runner": None}):
                with patch("gas.engines.diagnostics_bundle._probe_roblox_studio", return_value=False):
                    with patch(
                        "gas.engines.diagnostics_bundle._probe_godot4_fallback",
                        return_value={"installed": False, "path": "", "version": None, "major": None, "isGodot4": False},
                    ):
                        with patch("gas.engines.portable2d.target_probe._probe_ide", return_value={"installed": False}):
                            health = collect_environment_health(store, data_dir)
            eng_check = next(c for c in health["checks"] if c["id"] == "engines")
            self.assertEqual(eng_check["status"], "missing")

    def test_collect_environment_health_ai_channels_missing_honest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            proj_dir = Path(tmp) / "project"
            data_dir.mkdir()
            proj_dir.mkdir()
            cfg = {
                "activeProjectId": "p1",
                "projects": [{"id": "p1", "name": "P1", "root": str(proj_dir), "kind": "web"}],
                "engine": {
                    "provider": "cli_agy",
                    "openaiApiKey": "",
                    "geminiApiKeys": [],
                    "customProviders": [],
                },
            }
            store = _FakeConfigStore(cfg, data_dir / "config.json")
            with patch("gas.engines.diagnostics_bundle._find_cli_binary", return_value=False):
                health = collect_environment_health(store, data_dir)
            ai_check = next(c for c in health["checks"] if c["id"] == "ai_channels")
            self.assertEqual(ai_check["status"], "missing")

    def test_build_redacted_diagnostics_zip_full_redaction_and_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            proj_dir = Path(tmp) / "project"
            logs_dir = data_dir / "logs"
            logs_dir.mkdir(parents=True)
            proj_dir.mkdir(parents=True)

            # MCP secret
            (data_dir / "mcp_servers.json").write_text(
                json.dumps({"mcpServers": {"s1": {"command": "echo", "env": {"MY_SECRET": FAKE_MCP_SECRET}}}}),
                encoding="utf-8",
            )

            # Usage ledger with 70 lines -> only last 50 should be kept
            ledger_lines = []
            for i in range(70):
                ledger_lines.append(
                    json.dumps(
                        {
                            "idx": i,
                            "inputTokens": 100 + i,
                            "apiKey": FAKE_OPENAI_KEY,
                            "note": f"line {i} path=/Users/alice_dev/game secret={FAKE_GHP_TOKEN}",
                        }
                    )
                )
            (data_dir / "agent_usage_ledger.jsonl").write_text("\n".join(ledger_lines) + "\n", encoding="utf-8")

            # 7 log files -> only 5 most recent kept, large file truncated to 64KB
            for i in range(7):
                lp = logs_dir / f"app_{i}.log"
                if i == 6:
                    padding = "A" * (80 * 1024)
                    tail_secret = f"\nEND_LINE Bearer {FAKE_BEARER} key={FAKE_GEMINI_KEY} home={Path.home()}/secret\n"
                    lp.write_text(padding + tail_secret, encoding="utf-8")
                else:
                    lp.write_text(f"log {i} password=logpass_{i} token={FAKE_TUNNEL_TOKEN}\n", encoding="utf-8")
                ts = 1_700_000_000 + i * 100
                os.utime(lp, (ts, ts))

            store = _FakeConfigStore(_make_sample_config(proj_dir), data_dir / "config.json")
            zip_bytes, manifest = build_redacted_diagnostics_zip(store, data_dir, project_id="demo-game")

            self.assertTrue(manifest["redacted"])
            with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
                names = set(zf.namelist())
                self.assertIn("manifest.json", names)
                self.assertIn("environment_health.json", names)
                self.assertIn("config_sanitized.json", names)
                self.assertIn("usage_ledger_tail.jsonl", names)
                log_entries = sorted(n for n in names if n.startswith("logs/"))
                self.assertEqual(len(log_entries), 5)
                self.assertIn("logs/app_6.log", log_entries)
                self.assertNotIn("logs/app_0.log", log_entries)
                self.assertNotIn("logs/app_1.log", log_entries)

                # Verify ledger tail length
                tail_rows = [json.loads(ln) for ln in zf.read("usage_ledger_tail.jsonl").decode("utf-8").splitlines() if ln.strip()]
                self.assertEqual(len(tail_rows), 50)
                self.assertEqual(tail_rows[0]["idx"], 20)
                self.assertEqual(tail_rows[-1]["idx"], 69)
                self.assertEqual(tail_rows[-1]["apiKey"], "[REDACTED]")

                # Verify truncation on app_6.log
                app6_text = zf.read("logs/app_6.log").decode("utf-8")
                self.assertIn("truncated to last 65536 bytes", app6_text)
                self.assertIn("END_LINE", app6_text)

                # Verify config_sanitized.json redaction
                cfg_sanitized = json.loads(zf.read("config_sanitized.json").decode("utf-8"))
                self.assertEqual(cfg_sanitized["engine"]["openaiApiKey"], "[REDACTED]")
                self.assertEqual(cfg_sanitized["engine"]["geminiApiKeys"], "[REDACTED]")
                self.assertEqual(cfg_sanitized["updater"]["token"], "[REDACTED]")
                self.assertEqual(cfg_sanitized["network"]["clashSecret"], "[REDACTED]")
                self.assertEqual(cfg_sanitized["mcpGateway"]["namedTunnelToken"], "[REDACTED]")

                # Assert ZERO leaks across ALL archive members
                for member in names:
                    body = zf.read(member).decode("utf-8", errors="replace")
                    for forbidden in (
                        FAKE_OPENAI_KEY,
                        FAKE_GEMINI_KEY,
                        FAKE_GHP_TOKEN,
                        FAKE_GH_PAT,
                        FAKE_BEARER,
                        FAKE_CLASH_SECRET,
                        FAKE_TUNNEL_TOKEN,
                        FAKE_MCP_SECRET,
                        "sk-customkey999999999999",
                        "logpass_6",
                        "/Users/alice_dev",
                        str(Path.home()),
                        str(proj_dir),
                        str(data_dir),
                    ):
                        self.assertNotIn(forbidden, body, f"Leaked {forbidden!r} inside ZIP entry {member}")

    def test_build_redacted_diagnostics_zip_without_logs_or_ledger_and_skips_symlink_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            proj_dir = Path(tmp) / "project"
            data_dir.mkdir()
            proj_dir.mkdir()
            store = _FakeConfigStore(_make_sample_config(proj_dir), data_dir / "config.json")

            zip_bytes, _manifest = build_redacted_diagnostics_zip(store, data_dir)
            with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
                self.assertEqual(set(zf.namelist()), {"manifest.json", "environment_health.json", "config_sanitized.json"})

            # Symlink escaping logs dir must be skipped
            logs_dir = data_dir / "logs"
            logs_dir.mkdir()
            outside = Path(tmp) / "outside.log"
            outside.write_text("OUTSIDE_CANARY_VALUE", encoding="utf-8")
            link = logs_dir / "escape.log"
            try:
                link.symlink_to(outside)
            except OSError:
                return
            zip_bytes2, _ = build_redacted_diagnostics_zip(store, data_dir)
            with zipfile.ZipFile(io.BytesIO(zip_bytes2), "r") as zf2:
                self.assertNotIn("logs/escape.log", zf2.namelist())

    def test_http_health_and_diagnostics_export_routes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            proj_dir = Path(tmp) / "project"
            data_dir.mkdir()
            proj_dir.mkdir()
            store = _FakeConfigStore(_make_sample_config(proj_dir), data_dir / "config.json")

            app = FastAPI()
            app.include_router(create_stage4_onboarding_router(store, data_dir=data_dir))
            client = TestClient(app)

            r_health = client.get("/api/stage4/health/environment", params={"project_id": "demo-game"})
            self.assertEqual(r_health.status_code, 200)
            payload = r_health.json()
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["summary"]["total"], 8)
            self.assertNotIn(FAKE_OPENAI_KEY, r_health.text)
            self.assertNotIn(str(Path.home()), r_health.text)

            r_export = client.post("/api/stage4/diagnostics/export", json={"project_id": "demo-game"})
            self.assertEqual(r_export.status_code, 200)
            self.assertEqual(r_export.headers.get("content-type"), "application/zip")
            self.assertEqual(r_export.headers.get("x-gamecraft-redacted"), "true")
            disp = r_export.headers.get("content-disposition", "")
            self.assertIn("attachment; filename=\"gamecraft-diagnostics-", disp)
            self.assertTrue(disp.endswith('.zip"'))

            with zipfile.ZipFile(io.BytesIO(r_export.content), "r") as zf:
                self.assertIn("manifest.json", zf.namelist())
                self.assertIn("environment_health.json", zf.namelist())
                self.assertIn("config_sanitized.json", zf.namelist())
                for name in zf.namelist():
                    txt = zf.read(name).decode("utf-8", errors="replace")
                    self.assertNotIn(FAKE_OPENAI_KEY, txt)
                    self.assertNotIn(FAKE_CLASH_SECRET, txt)
                    self.assertNotIn(str(Path.home()), txt)

    def test_app_mounts_stage4_onboarding_routes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            proj_dir = Path(tmp) / "project"
            data_dir.mkdir()
            proj_dir.mkdir()
            from gas.app import create_app
            from gas.db import StudioDB

            store = _FakeConfigStore(_make_sample_config(proj_dir), data_dir / "config.json")
            db = StudioDB(data_dir / "studio.sqlite3")
            app = create_app(config_store=store, db=db, frontend_dist=data_dir / "no_dist")
            openapi_paths = set(app.openapi().get("paths", {}).keys())
            self.assertIn("/api/stage4/health/environment", openapi_paths)
            self.assertIn("/api/stage4/diagnostics/export", openapi_paths)
            self.assertIn("/api/stage4/godot/inspect", openapi_paths)


if __name__ == "__main__":
    unittest.main()
