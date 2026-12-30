import errno
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import bootstrap


class BootstrapTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.runtime = self.root / ".venv" / ("Scripts/python.exe" if bootstrap.sys.platform == "win32" else "bin/python")
        self.runtime.parent.mkdir(parents=True)
        self.runtime.touch()
        (self.root / "requirements-engines.txt").write_text("test requirements\n")
        self.root_patch = patch.object(bootstrap, "ROOT", self.root)
        self.root_patch.start()

    def tearDown(self):
        self.root_patch.stop()
        self.temp.cleanup()

    def test_health_requires_matching_application(self):
        with patch.object(bootstrap.http.client, "HTTPConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"app":"ambil","status":"ready"}'
            self.assertTrue(bootstrap.healthy())
            response.read.return_value = b'{"app":"another-service","status":"ready"}'
            self.assertFalse(bootstrap.healthy())
            response.read.return_value = b'[]'
            self.assertFalse(bootstrap.healthy())

    def test_permission_failure_happens_before_dependency_installation(self):
        with patch.object(bootstrap, "healthy", return_value=False), patch.object(bootstrap.socket, "socket") as socket, patch.object(bootstrap.subprocess, "run") as run:
            socket.return_value.__enter__.return_value.bind.side_effect = PermissionError(errno.EPERM, "not permitted")
            with self.assertRaisesRegex(SystemExit, "menolak pembukaan port"):
                bootstrap.main(["--no-browser"])
            run.assert_not_called()

    def test_startup_does_not_open_browser_when_server_exits(self):
        process = MagicMock()
        process.poll.return_value = 1
        with patch.object(bootstrap, "healthy", return_value=False), self.assertRaisesRegex(SystemExit, "Server berhenti sebelum siap"):
            bootstrap.wait_until_ready(process)

    def test_page_starts_before_optional_engines_are_installed(self):
        events = []
        server = MagicMock()
        server.wait.return_value = 0
        server.poll.return_value = 0
        installer = MagicMock()
        installer.poll.return_value = 0
        with patch.object(bootstrap, "check_port", return_value=True), \
             patch.object(bootstrap.subprocess, "run", return_value=MagicMock(returncode=0)), \
             patch.object(bootstrap, "engines_needed", return_value=True), \
             patch.object(bootstrap.subprocess, "Popen", side_effect=lambda *a, **kw: events.append("server") or server), \
             patch.object(bootstrap, "wait_until_ready", side_effect=lambda *a: events.append("healthy")), \
             patch.object(bootstrap, "install_engines", side_effect=lambda *a: events.append("install") or (installer,None)), \
             patch.object(bootstrap.webbrowser, "open", side_effect=lambda *a: events.append("browser")):
            self.assertEqual(bootstrap.main([]),0)
        self.assertEqual(events,["server","healthy","install","browser"])

    def test_failed_optional_install_does_not_terminate_server(self):
        server = MagicMock()
        server.wait.return_value = 0
        server.poll.return_value = 0
        with patch.object(bootstrap, "check_port", return_value=True), \
             patch.object(bootstrap.subprocess, "run", return_value=MagicMock(returncode=0)), \
             patch.object(bootstrap, "engines_needed", return_value=True), \
             patch.object(bootstrap.subprocess, "Popen", return_value=server), \
             patch.object(bootstrap, "wait_until_ready"), \
             patch.object(bootstrap, "install_engines", return_value=(None,None)), \
             patch.object(bootstrap.webbrowser, "open") as browser:
            self.assertEqual(bootstrap.main([]),0)
            browser.assert_called_once()
            server.wait.assert_called_once()

    def test_failed_installer_writes_visible_status_and_no_success_stamp(self):
        process=MagicMock()
        process.wait.return_value=1
        with patch.object(bootstrap.subprocess,"Popen",return_value=process):
            _, watcher=bootstrap.install_engines(self.runtime,"signature")
            watcher.join(timeout=2)
        status=json.loads((self.root / ".local" / "setup-status.json").read_text())
        self.assertEqual(status["status"],"failed")
        self.assertFalse((self.root / ".venv" / ".ambil-engines").exists())
        self.assertTrue((self.root / ".local" / "setup.log").is_file())

    def test_ready_server_is_reused(self):
        with patch.object(bootstrap, "check_port",return_value=False), patch.object(bootstrap.subprocess,"Popen") as start:
            self.assertEqual(bootstrap.main(["--no-browser"]),0)
            start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
