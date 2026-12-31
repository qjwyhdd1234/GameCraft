"""Tests for workspace attachment upload & import endpoints (archives & arbitrary files)."""

from __future__ import annotations

import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from gas import app as app_mod
from gas.config import ConfigStore, get_local_auth_token


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


class WorkspaceAttachmentEndpointsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.proj_root = self.base / "demo_project"
        self.proj_root.mkdir(parents=True, exist_ok=True)
        self.external_dir = self.base / "desktop"
        self.external_dir.mkdir(parents=True, exist_ok=True)

        cfg_path = self.base / "config.json"
        store = ConfigStore(cfg_path)
        store.save({
            "activeProjectId": "proj_zip_test",
            "projects": [
                {
                    "id": "proj_zip_test",
                    "name": "ZipTest",
                    "root": str(self.proj_root),
                    "kind": "web",
                }
            ],
        })
        self._patches = [
            patch.object(app_mod, "ConfigStore", lambda *a, **kw: ConfigStore(cfg_path)),
        ]
        for p in self._patches:
            p.start()

        self.app = app_mod.create_app()
        self.client = TestClient(self.app)
        self.headers = {"X-GameCraft-Token": get_local_auth_token()}

    def tearDown(self) -> None:
        self.client.close()
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def test_upload_zip_attachment_dedupes_renames_and_sanitizes(self) -> None:
        z1 = _make_zip_bytes({"hello.txt": b"version 1"})
        resp1 = self.client.post(
            "/api/workspace/upload-attachment",
            headers=self.headers,
            data={"project_id": "proj_zip_test"},
            files={"file": ("../../素材包.zip", z1, "application/zip")},
        )
        self.assertEqual(resp1.status_code, 200, resp1.text)
        body1 = resp1.json()
        self.assertTrue(body1["ok"])
        self.assertEqual(body1["path"], "attachments/素材包.zip")
        self.assertEqual(body1["ext"], ".zip")
        self.assertEqual(body1["bytes"], len(z1))
        self.assertFalse(body1["reused"])
        self.assertTrue((self.proj_root / "attachments" / "素材包.zip").is_file())

        # Re-uploading identical bytes reuses existing file without creating a copy
        resp2 = self.client.post(
            "/api/workspace/upload-attachment",
            headers=self.headers,
            data={"project_id": "proj_zip_test"},
            files={"file": ("素材包.zip", z1, "application/zip")},
        )
        self.assertEqual(resp2.status_code, 200)
        self.assertTrue(resp2.json()["reused"])
        self.assertEqual(resp2.json()["path"], "attachments/素材包.zip")

        # Different content with same filename gets a collision-safe suffix
        z2 = _make_zip_bytes({"hello.txt": b"version 2 updated"})
        resp3 = self.client.post(
            "/api/workspace/upload-attachment",
            headers=self.headers,
            data={"project_id": "proj_zip_test"},
            files={"file": ("素材包.zip", z2, "application/zip")},
        )
        self.assertEqual(resp3.status_code, 200)
        self.assertEqual(resp3.json()["path"], "attachments/素材包_2.zip")
        self.assertFalse(resp3.json()["reused"])

        # Empty file rejected cleanly
        resp_empty = self.client.post(
            "/api/workspace/upload-attachment",
            headers=self.headers,
            data={"project_id": "proj_zip_test"},
            files={"file": ("empty.zip", b"", "application/zip")},
        )
        self.assertEqual(resp_empty.status_code, 400)

    def test_import_attachment_handles_external_inproject_dir_and_secrets(self) -> None:
        ext_zip = self.external_dir / "pack.zip"
        ext_zip.write_bytes(_make_zip_bytes({"a.json": b"{}"}))
        r_ext = self.client.post(
            "/api/workspace/import-attachment",
            headers=self.headers,
            json={"project_id": "proj_zip_test", "source_path": str(ext_zip)},
        )
        self.assertEqual(r_ext.status_code, 200, r_ext.text)
        self.assertEqual(r_ext.json()["path"], "attachments/pack.zip")
        self.assertTrue((self.proj_root / "attachments" / "pack.zip").is_file())

        # In-project file returns its existing relative path without copying into attachments/
        in_proj = self.proj_root / "src" / "main.js"
        in_proj.parent.mkdir(parents=True, exist_ok=True)
        in_proj.write_text("console.log(1);", encoding="utf-8")
        r_in = self.client.post(
            "/api/workspace/import-attachment",
            headers=self.headers,
            json={"project_id": "proj_zip_test", "source_path": str(in_proj)},
        )
        self.assertEqual(r_in.status_code, 200)
        self.assertEqual(r_in.json()["path"], "src/main.js")
        self.assertTrue(r_in.json()["reused"])

        # Directory rejected cleanly
        r_dir = self.client.post(
            "/api/workspace/import-attachment",
            headers=self.headers,
            json={"project_id": "proj_zip_test", "source_path": str(self.external_dir)},
        )
        self.assertEqual(r_dir.status_code, 400)

        # Sensitive credential files rejected cleanly
        secret_pem = self.external_dir / "server.pem"
        secret_pem.write_text("PRIVATE KEY", encoding="utf-8")
        r_sec = self.client.post(
            "/api/workspace/import-attachment",
            headers=self.headers,
            json={"project_id": "proj_zip_test", "source_path": str(secret_pem)},
        )
        self.assertEqual(r_sec.status_code, 403)


if __name__ == "__main__":
    unittest.main()
