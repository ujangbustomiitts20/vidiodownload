import base64
import hashlib
import json
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import offline
from server import create_app


class DeploymentTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.app = create_app(self.root / "data", self.root / "downloads")
        self.manager = self.app.extensions["manager"]
        self.client = self.app.test_client()

    def tearDown(self):
        self.manager.close()
        self.temp.cleanup()

    def test_lan_requires_password_and_explicit_host_while_csrf_still_applies(self):
        offline.protect_access(self.app, ["192.168.1.20"], "test-password")
        host = "http://192.168.1.20:8765"
        self.assertEqual(self.client.get("/api/state", base_url=host).status_code, 401)
        basic = "Basic " + base64.b64encode(b"ambil:test-password").decode()
        headers = {"Authorization": basic}
        state = self.client.get("/api/state", base_url=host, headers=headers)
        self.assertEqual(state.status_code, 200)
        self.assertEqual(self.client.get("/api/state", base_url="http://unexpected.example", headers=headers).status_code, 403)
        self.assertEqual(self.client.post("/api/jobs", base_url=host, headers=headers, json={}).status_code, 403)
        headers.update({"X-App-Token": state.get_json()["token"], "Origin": "https://unexpected.example"})
        self.assertEqual(self.client.post("/api/jobs", base_url=host, headers=headers, json={}).status_code, 403)

    def test_offline_entry_checks_without_running_pip_or_network(self):
        with patch.object(offline, "configure_bundle"), patch.object(offline, "check") as check, patch.object(offline.subprocess, "Popen") as start:
            self.assertEqual(offline.main(["--check"]), 0)
            check.assert_called_once()
            start.assert_not_called()

    def test_bundle_integrity_detects_changed_files(self):
        path = self.root / "example.txt"
        path.write_bytes(b"original")
        info = {"files": {path.name: hashlib.sha256(path.read_bytes()).hexdigest()}}
        with patch.object(offline, "ROOT", self.root):
            offline.verify_bundle(info)
            path.write_bytes(b"changed")
            with self.assertRaisesRegex(SystemExit, "berubah"):
                offline.verify_bundle(info)

    def test_bundle_rejects_different_platform_before_imports(self):
        (self.root / "bundle.json").write_text(json.dumps({"system": "Unsupported", "machine": "other", "python": "3.11"}))
        with patch.object(offline, "ROOT", self.root), self.assertRaisesRegex(SystemExit, "Gunakan paket yang sesuai"):
            offline.configure_bundle()

    @unittest.skipUnless(os.name == "posix" and importlib.util.find_spec("gunicorn"), "Gunicorn is the Unix deployment server")
    def test_replacement_worker_loads_current_database_and_closes_its_manager(self):
        def run(application):
            self.assertFalse(application.cfg.preload_app)
            first = application.load().extensions["manager"]
            first.close()
            from server import Manager
            writer = Manager(self.root / "runtime-data", self.root / "runtime-downloads")
            try:
                writer.persist("job", {"id": "new-job", "status": "completed", "created": 1, "items": []})
            finally:
                writer.close()
            app = application.load()
            second = app.extensions["manager"]
            try:
                self.assertIsNot(first, second)
                self.assertIn("new-job", second.jobs)
                application.cfg.worker_exit(None, SimpleNamespace(wsgi=app))
                self.assertTrue(second.closed)
            finally:
                second.close()
        with patch.object(offline, "configure_bundle"), patch("gunicorn.app.base.BaseApplication.run", autospec=True, side_effect=run):
            self.assertEqual(offline.main(["--no-browser", "--data-dir", str(self.root / "runtime-data"), "--download-dir", str(self.root / "runtime-downloads")]), 0)


if __name__ == "__main__":
    unittest.main()
