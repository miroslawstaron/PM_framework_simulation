import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

import start_simulation as launcher


class LauncherTests(unittest.TestCase):
    def test_reuses_existing_simulator_without_starting_another_server(self):
        with patch("sys.argv", ["start_simulation.py", "--port", "8133"]), \
             patch.object(launcher, "simulator_running", return_value=True), \
             patch.object(launcher, "environment_python") as prepare, \
             patch.object(launcher.webbrowser, "open") as browser:
            self.assertEqual(launcher.main(), 0)
            prepare.assert_not_called()
            browser.assert_called_once_with("http://127.0.0.1:8133")

    def test_other_services_are_not_identified_as_the_simulator(self):
        for description in [[], {"info": []}, {"info": {"title": "Other app"}}]:
            response = MagicMock()
            response.__enter__.return_value.read.return_value = json.dumps(description)
            with patch.object(launcher, "urlopen", return_value=response):
                self.assertFalse(launcher.simulator_running("http://127.0.0.1:8133"))

    def test_occupied_port_reports_a_clear_error_before_environment_setup(self):
        with patch("sys.argv", ["start_simulation.py", "--no-browser"]), \
             patch.object(launcher, "simulator_running", return_value=False), \
             patch.object(launcher.socket, "socket") as socket, \
             patch.object(launcher, "environment_python") as prepare:
            socket.return_value.__enter__.return_value.connect_ex.return_value = 0
            with self.assertRaisesRegex(RuntimeError, "Port 8000 is in use"):
                launcher.main()
            prepare.assert_not_called()

    def test_ctrl_c_stops_the_child_created_by_the_launcher(self):
        with patch("sys.argv", ["start_simulation.py", "--no-browser"]), \
             patch.object(launcher, "simulator_running", side_effect=[False, True]), \
             patch.object(launcher.socket, "socket") as socket, \
             patch.object(launcher, "environment_python", return_value=Path("python")), \
             patch.object(launcher.subprocess, "Popen") as popen:
            socket.return_value.__enter__.return_value.connect_ex.return_value = 1
            server = popen.return_value
            server.poll.return_value = None
            server.wait.side_effect = [KeyboardInterrupt, 0]
            self.assertEqual(launcher.main(), 0)
            server.terminate.assert_called_once()
            self.assertEqual(popen.call_args.kwargs["cwd"], launcher.ROOT)

    def test_prepared_environment_skips_installation_and_repairs_missing_imports(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "requirements.txt").write_text("fastapi>=0.115\n")
            executable = root / ".venv" / ("Scripts/python.exe" if launcher.sys.platform == "win32" else "bin/python")
            executable.parent.mkdir(parents=True)
            executable.touch()
            stamp = root / ".venv" / ".simulator-requirements.sha256"
            fingerprint = hashlib.sha256((root / "requirements.txt").read_bytes()).hexdigest()
            stamp.write_text(fingerprint)
            with patch.object(launcher, "ROOT", root), patch.object(launcher.subprocess, "run") as run:
                run.return_value.returncode = 0
                self.assertEqual(launcher.environment_python(), executable)
                self.assertEqual(run.call_count, 1)
                run.reset_mock()
                run.return_value.returncode = 1
                launcher.environment_python()
                self.assertEqual(run.call_count, 2)
                self.assertIn("pip", run.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
