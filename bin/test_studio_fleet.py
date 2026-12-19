import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("studio-fleet")

LAUNCHCTL = """#!/bin/sh
echo "launchctl $*" >> "$STUB_LOG"
exit "${STUB_STATUS:-0}"
"""

SYSCTL = """#!/bin/sh
echo "{ sec = $STUB_BOOT, usec = 0 } Wed Dec 16 11:49:00 2026"
"""


class StudioFleetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.marker = root / "etc" / "paused"
        self.marker.parent.mkdir()
        self.log = root / "log"
        for name, text in (("launchctl", LAUNCHCTL), ("sysctl", SYSCTL)):
            stub = root / name
            stub.write_text(text)
            stub.chmod(0o755)
        self.env = {
            "PATH": "/usr/bin:/bin",
            "STUDIO_FLEET_MARKER": str(self.marker),
            "STUDIO_FLEET_LAUNCHCTL": str(root / "launchctl"),
            "STUDIO_FLEET_SYSCTL": str(root / "sysctl"),
            "STUDIO_FLEET_EUID": str(os.getuid()),
            "STUDIO_SHARED_USER": subprocess.check_output(["id", "-un"], text=True).strip(),
            "SUDO_USER": "admin",
            "STUB_LOG": str(self.log),
            "STUB_BOOT": "2000",
        }

    def run_fleet(self, *args, **env):
        return subprocess.run(
            ["/bin/bash", str(SCRIPT), *args],
            env={**self.env, **env},
            capture_output=True,
            text=True,
        )

    def write_marker(self, **fields):
        self.marker.write_text(json.dumps(fields))

    def test_stop_writes_a_marker_with_the_request_and_runs_the_clock(self):
        result = self.run_fleet("stop", 'move "the" Studio')
        self.assertEqual(result.returncode, 0, result.stderr)
        marker = json.loads(self.marker.read_text())
        self.assertEqual(
            {key: marker[key] for key in ("by", "reason", "request")},
            {"by": "admin", "reason": 'move "the" Studio', "request": "shutdown"},
        )
        self.assertEqual(sorted(marker), ["at", "by", "id", "reason", "request"])
        self.assertRegex(marker["id"], r"^[0-9a-f]{32}$")
        self.assertIsInstance(marker["at"], int)
        self.assertEqual(self.marker.stat().st_mode & 0o777, 0o644)
        self.assertIn(f"kickstart gui/{os.getuid()}/com.nielsmadan.slimemold-tick", self.log.read_text())
        self.assertIn("sudo studio-fleet start", result.stdout)

    def test_stop_until_boot_marks_the_pause(self):
        result = self.run_fleet("stop", "--until-boot")
        self.assertEqual(result.returncode, 0, result.stderr)
        marker = json.loads(self.marker.read_text())
        self.assertEqual((marker["until"], marker["reason"]), ("boot", None))
        self.assertIn("removed at the next boot", result.stdout)

    def test_each_stop_names_a_new_request(self):
        self.run_fleet("stop")
        first = json.loads(self.marker.read_text())["id"]
        self.run_fleet("stop")
        self.assertNotEqual(json.loads(self.marker.read_text())["id"], first)

    def test_stop_still_pauses_when_the_clock_cannot_be_run(self):
        result = self.run_fleet("stop", STUB_STATUS="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())
        self.assertIn("within five minutes", result.stdout)

    def test_start_removes_the_marker_and_runs_the_clock(self):
        self.run_fleet("stop")
        self.log.unlink()
        result = self.run_fleet("start")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.marker.exists())
        self.assertIn("kickstart", self.log.read_text())

    def test_refuses_without_root(self):
        result = self.run_fleet("stop", STUDIO_FLEET_EUID="0" if os.getuid() else "1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("run it through sudo", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_refuses_a_reason_that_would_outgrow_the_marker(self):
        result = self.run_fleet("stop", "x" * 501)
        self.assertEqual(result.returncode, 1)
        self.assertIn("longer than 500", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_boot_removes_a_pause_set_until_boot_before_this_boot(self):
        self.write_marker(by="admin", at=1999, reason=None, until="boot")
        result = self.run_fleet("boot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.marker.exists())

    def test_boot_keeps_a_pause_set_after_this_boot(self):
        self.write_marker(by="admin", at=2000, reason=None, until="boot")
        self.run_fleet("boot")
        self.assertTrue(self.marker.exists())

    def test_boot_keeps_a_plain_pause(self):
        self.write_marker(by="admin", at=1999, reason=None)
        self.run_fleet("boot")
        self.assertTrue(self.marker.exists())

    def test_boot_keeps_an_empty_marker(self):
        self.marker.write_text("")
        result = self.run_fleet("boot")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())

    def test_boot_keeps_a_marker_without_a_usable_time(self):
        self.write_marker(by="admin", at="soon", reason=None, until="boot")
        self.run_fleet("boot")
        self.assertTrue(self.marker.exists())


if __name__ == "__main__":
    unittest.main()
