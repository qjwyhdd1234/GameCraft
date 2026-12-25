"""Wave 1.4.3.1 permanent regressions: default export protection, non-hardlink safe publish, STALE_BUILD isolation, and export recovery identity."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import errno
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from fastapi.testclient import TestClient

import test_runtime_core_architecture as core
from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.web import initialize_web_project
from gas.engines.web.builder import build_web_project, export_web_project, verify_export_zip_integrity


def _call(tool: str, goal: str = "", **kw) -> dict:
    out = {"kind": "call", "tool": tool, "args": kw}
    if goal:
        out["goalId"] = goal
    return out


def _obs(tool: str, **kw) -> dict:
    return {"kind": "observe", "tool": tool, "args": kw}


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestWave1431ExportProtection(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        core.CoreArchitectureAcceptanceTests.setUp(self)

    def _script(self, items: list) -> None:
        core.CoreArchitectureAcceptanceTests._script(self, items)

    def _setup_web_project(self) -> tuple[str, Path, str]:
        root = self.root_b
        pid = self.cfg.add_project(str(root), "Wave1431QA", "web")["activeProjectId"]
        initialize_web_project(root, project_id=pid)
        built = build_web_project(root, project_id=pid)
        self.assertTrue(built["ok"], built)
        return pid, root, str(built["artifactId"])

    async def _trial(self, pid: str, steps: list, req_id: str, finish=None) -> dict:
        sid = self.db.create_session(pid)["id"]
        done = finish or core._finish("全部完成", outcome="completed")
        self._script(list(steps) + [done])
        return await self.agent.run_turn(
            session_id=sid,
            user_text="完成导出与版本核对",
            mode="agent",
            allow_studio=False,
            request_id=req_id,
        )

    async def test_cross_turn_existing_user_zip_preserved_recovery_and_replay_blocked(self) -> None:
        pid, root, aid = self._setup_web_project()
        exports_dir = root / "exports"
        exports_dir.mkdir(parents=True, exist_ok=True)

        # Pre-existing valuable user ZIP at the exact default export path.
        user_zip = exports_dir / f"{pid}-{aid}.zip"
        with zipfile.ZipFile(user_zip, "w") as zf:
            zf.writestr("mine.txt", "precious user work")
        user_zip_sha = _sha256_file(user_zip)

        # 1) Cross-turn export into directory with pre-existing default filename preserves user file.
        r1 = await self._trial(pid, [_call("web.export", artifactId=aid)], "w1431_cross_turn_existing")
        self.assertEqual(r1["status"], "completed")
        self.assertEqual(_sha256_file(user_zip), user_zip_sha)
        all_zips_1 = sorted(exports_dir.glob("*.zip"))
        self.assertEqual(len(all_zips_1), 2)
        new_zips_1 = [p for p in all_zips_1 if p != user_zip]
        self.assertEqual(len(new_zips_1), 1)
        self.assertTrue(verify_export_zip_integrity(new_zips_1[0])[0])
        # Receipt / tool summary points to the new path, not the preserved user file.
        ev1 = (r1.get("assistantMessage") or {}).get("tool_events") or []
        self.assertIn(str(new_zips_1[0]), str(ev1[-1].get("summary") or ""))

        # 2) Same-turn user modifies THIS turn's own exported ZIP -> recovery creates new file, preserves user edit.
        tampered_info: dict[str, str] = {}

        def _tamper_current_turn_zip(prompt, _imgs):
            le = ((prompt.get("ledger") or {}).get("webEvidence") or {}).get("latestExport") or {}
            zpath = Path(str(le.get("exportZipPath") or ""))
            self.assertTrue(zpath.is_file(), f"Expected latestExport path to exist: {le}")
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("user_override.txt", "manual replacement mid-turn")
            tampered_info["path"] = str(zpath)
            tampered_info["sha"] = _sha256_file(zpath)
            return _obs("project.list")

        r2 = await self._trial(
            pid,
            [_call("web.export", artifactId=aid), _tamper_current_turn_zip, _call("web.export", artifactId=aid)],
            "w1431_same_turn_tamper_recover",
        )
        self.assertEqual(r2["status"], "completed")
        self.assertEqual(r2["operationReceipt"]["hostVerification"]["unfinishedItems"], [])
        self.assertEqual(_sha256_file(Path(tampered_info["path"])), tampered_info["sha"])
        self.assertEqual(_sha256_file(user_zip), user_zip_sha)
        self.assertEqual(list(exports_dir.glob("*.tmp")), [])

        # 3) Direct recovery WITHOUT intermediate project.list ALSO completes cleanly and preserves tampered ZIP.
        direct_tamper: dict[str, str] = {}

        def _tamper_then_direct_recover(prompt, _imgs):
            le = ((prompt.get("ledger") or {}).get("webEvidence") or {}).get("latestExport") or {}
            zpath = Path(str(le.get("exportZipPath") or ""))
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("direct_user.txt", "direct manual edit")
            direct_tamper["path"] = str(zpath)
            direct_tamper["sha"] = _sha256_file(zpath)
            return _call("web.export", artifactId=aid)

        r3 = await self._trial(
            pid,
            [_call("web.export", artifactId=aid), _tamper_then_direct_recover],
            "w1431_direct_recover_no_obs",
        )
        self.assertEqual(r3["status"], "completed")
        self.assertEqual(r3["operationReceipt"]["hostVerification"]["unfinishedItems"], [])
        self.assertEqual(_sha256_file(Path(direct_tamper["path"])), direct_tamper["sha"])

        # 4) Replay right after recovery (3rd export while recovered ZIP is intact) MUST still be blocked!
        def _delete_latest_then_recover(prompt, _imgs):
            le = ((prompt.get("ledger") or {}).get("webEvidence") or {}).get("latestExport") or {}
            Path(str(le.get("exportZipPath") or "")).unlink()
            return _call("web.export", artifactId=aid)

        before_count = len(list(exports_dir.glob("*.zip")))
        r4 = await self._trial(
            pid,
            [
                _call("web.export", artifactId=aid),
                _delete_latest_then_recover,
                _call("web.export", artifactId=aid),
            ],
            "w1431_replay_after_recovery_blocked",
        )
        self.assertEqual(r4["status"], "partial")
        self.assertIn("禁止重复提交", str(r4.get("error") or r4.get("reply") or ""))
        # Only 1 net new ZIP added (1st deleted, 2nd recovered, 3rd blocked).
        self.assertEqual(len(list(exports_dir.glob("*.zip"))), before_count + 1)

    def test_four_way_concurrent_default_export_preserves_original_and_cleans_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            initialize_web_project(root, project_id="QA_CONC")
            aid = build_web_project(root, project_id="QA_CONC")["artifactId"]
            original = root / "exports" / f"QA_CONC-{aid}.zip"
            original.parent.mkdir(parents=True, exist_ok=True)
            original.write_bytes(b"user-owned-content")

            with ThreadPoolExecutor(max_workers=4) as pool:
                outs = list(
                    pool.map(lambda _: export_web_project(root, project_id="QA_CONC", artifact_id=aid), range(4))
                )

            self.assertTrue(all(o.get("ok") for o in outs), outs)
            self.assertEqual(original.read_bytes(), b"user-owned-content")
            paths = {Path(o["exportZipPath"]) for o in outs}
            self.assertEqual(len(paths), 4)
            self.assertNotIn(original, paths)
            for o in outs:
                ok, _, err = verify_export_zip_integrity(Path(o["exportZipPath"]), expected_sha256=o["zipSha256"])
                self.assertTrue(ok, err)
            self.assertEqual(list(original.parent.glob("*.tmp")), [])

    def test_non_hardlink_volume_uses_exclusive_directory_open_dir_and_never_overwrites(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            data_dir = Path(tmp) / "data"
            root.mkdir(parents=True, exist_ok=True)
            data_dir.mkdir(parents=True, exist_ok=True)
            initialize_web_project(root, project_id="QA_EXFAT")
            aid = build_web_project(root, project_id="QA_EXFAT")["artifactId"]
            original = root / "exports" / f"QA_EXFAT-{aid}.zip"
            original.parent.mkdir(parents=True, exist_ok=True)
            original.write_bytes(b"user-owned-exfat-bytes")

            # Simulate FAT32/exFAT/SMB where os.link raises EOPNOTSUPP.
            def _unsupported_link(_src, _dst):
                raise OSError(errno.EOPNOTSUPP, "Operation not supported")

            with patch("gas.engines.web.builder.os.link", side_effect=_unsupported_link):
                with ThreadPoolExecutor(max_workers=4) as pool:
                    outs = list(
                        pool.map(
                            lambda _: export_web_project(root, project_id="QA_EXFAT", artifact_id=aid),
                            range(4),
                        )
                    )

            self.assertTrue(all(o.get("ok") for o in outs), outs)
            self.assertEqual(original.read_bytes(), b"user-owned-exfat-bytes")
            paths = {Path(o["exportZipPath"]) for o in outs}
            self.assertEqual(len(paths), 4)
            for o in outs:
                zp = Path(o["exportZipPath"])
                self.assertEqual(o["exportDirPath"], str(zp.parent))
                self.assertEqual(zp.parent.parent.resolve(), original.parent.resolve())
                ok, _, err = verify_export_zip_integrity(zp, expected_sha256=o["zipSha256"])
                self.assertTrue(ok, err)
            self.assertEqual(list(original.parent.glob("*.tmp")), [])

            # Verify /api/web/export and /api/web/export/open-dir point to the new isolated directory.
            app = create_app(
                config_store=ConfigStore(data_dir / "config.json"),
                db=StudioDB(data_dir / "db.sqlite"),
            )
            client = TestClient(app)
            added = client.post("/api/projects", json={"root": str(root), "name": "ExFATQA", "kind": "web"}).json()
            pid = added["activeProjectId"]
            with patch("gas.engines.web.builder.os.link", side_effect=_unsupported_link):
                exp_resp = client.post("/api/web/export", json={"projectId": pid}).json()
            self.assertTrue(exp_resp["ok"], exp_resp)
            published_zip = Path(exp_resp["export"]["exportZipPath"])
            published_dir = Path(exp_resp["export"]["exportDirPath"])
            self.assertEqual(published_dir, published_zip.parent)
            self.assertEqual(exp_resp["state"]["lastExportZipPath"], str(published_zip))
            self.assertIn(str(published_zip), exp_resp["state"]["recentExports"])

            opened_targets: list[str] = []
            with (
                patch("gas.app.subprocess.Popen", side_effect=lambda cmd, **_kw: opened_targets.append(cmd[-1])),
                patch("gas.app.os.startfile", side_effect=lambda target: opened_targets.append(str(target)), create=True),
            ):
                open_resp = client.post("/api/web/export/open-dir", json={"projectId": pid}).json()
            self.assertTrue(open_resp["ok"])
            self.assertEqual(Path(open_resp["path"]).resolve(), published_dir.resolve())
            self.assertEqual(Path(opened_targets[-1]).resolve(), published_dir.resolve())

            # Path traversal attempt in open-dir body MUST be ignored (stays within exports_dir).
            with (
                patch("gas.app.subprocess.Popen", side_effect=lambda cmd, **_kw: opened_targets.append(cmd[-1])),
                patch("gas.app.os.startfile", side_effect=lambda target: opened_targets.append(str(target)), create=True),
            ):
                esc_resp = client.post(
                    "/api/web/export/open-dir",
                    json={"projectId": pid, "exportZipPath": str(root / "index.html")},
                ).json()
            self.assertTrue(esc_resp["ok"])
            self.assertEqual(Path(esc_resp["path"]).resolve(), (root / "exports").resolve())

            # Non-recoverable I/O error MUST return EXPORT_PUBLISH_FAILED and NEVER overwrite original file.
            def _eio_link(_src, _dst):
                raise OSError(errno.EIO, "Simulated disk I/O error")

            with patch("gas.engines.web.builder.os.link", side_effect=_eio_link):
                fail_out = export_web_project(root, project_id="QA_EXFAT", artifact_id=aid)
            self.assertFalse(fail_out["ok"])
            self.assertEqual(fail_out["code"], "EXPORT_PUBLISH_FAILED")
            self.assertEqual(original.read_bytes(), b"user-owned-exfat-bytes")
            self.assertEqual(list(original.parent.glob("*.tmp")), [])

    async def test_build_plus_pinned_export_and_mixed_recovery_and_pinned_idempotency(self) -> None:
        pid, root, aid = self._setup_web_project()
        src = root / "index.html"
        exports_dir = root / "exports"

        def _edit(_p, _imgs):
            src.write_text(src.read_text(encoding="utf-8") + "\n<!-- manual edit -->", encoding="utf-8")
            return _obs("project.list")

        seen_gaps: list = []

        def _capture_done(p, _imgs):
            seen_gaps.append([(g.get("code"), g.get("target")) for g in (p.get("ledger") or {}).get("evidenceGaps", [])])
            return core._finish("全部完成", outcome="completed")

        # P0-02: current web.build + pinned historical web.export + external source edit -> STALE_BUILD (partial)!
        r_bp = await self._trial(
            pid,
            [_call("web.build"), _call("web.export", artifactId=aid), _edit],
            "w1431_build_plus_pin_edit",
            finish=_capture_done,
        )
        self.assertEqual(r_bp["status"], "partial")
        self.assertIn(("STALE_BUILD", "web"), seen_gaps[-1])
        self.assertTrue(
            any(i.get("errorCode") == "STALE_BUILD" for i in r_bp["operationReceipt"]["hostVerification"]["unfinishedItems"])
        )

        # Control: standalone pinned historical export + source edit still completes.
        r_pin_only = await self._trial(
            pid,
            [_call("web.export", artifactId=aid), _edit],
            "w1431_pin_only_edit",
            finish=_capture_done,
        )
        self.assertEqual(r_pin_only["status"], "completed")

        # P1-01: normal export A intact + pinned export B deleted -> duplicate normal export A MUST be blocked!
        def _delete_pinned(_p, _imgs):
            for z in exports_dir.glob(f"*{aid}.zip"):
                z.unlink()
            return _obs("project.list")

        for z in exports_dir.glob("*.zip"):
            z.unlink()
        r_mix = await self._trial(
            pid,
            [
                _call("web.export"),
                _call("web.export", artifactId=aid),
                _delete_pinned,
                _call("web.export"),
            ],
            "w1431_mixed_exports_no_cross_match",
            finish=_capture_done,
        )
        self.assertEqual(r_mix["status"], "partial")
        normal_zips = [z for z in exports_dir.glob("*.zip") if not z.name.endswith(f"{aid}.zip")]
        self.assertEqual(len(normal_zips), 1)
        self.assertTrue(
            any(i.get("errorCode") == "EXPORT_CHANGED" for i in r_mix["operationReceipt"]["hostVerification"]["unfinishedItems"])
        )

        # P1-02: intact pinned historical export + unrelated source edit -> duplicate pinned export MUST be blocked!
        for z in exports_dir.glob("*.zip"):
            z.unlink()
        r_dup_pin = await self._trial(
            pid,
            [_call("web.export", artifactId=aid), _edit, _call("web.export", artifactId=aid)],
            "w1431_dup_pin_after_edit",
            finish=_capture_done,
        )
        self.assertNotEqual(r_dup_pin["status"], "completed")
        self.assertIn("禁止重复提交", str(r_dup_pin.get("error") or r_dup_pin.get("reply") or ""))
        self.assertEqual(len(list(exports_dir.glob(f"*{aid}.zip"))), 1)


if __name__ == "__main__":
    unittest.main()
