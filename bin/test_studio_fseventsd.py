import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import unittest


SCRIPT = Path(__file__).with_name("studio-fseventsd")
BINARY = re.search(r"^BINARY=(.*)$", SCRIPT.read_text(), re.M).group(1)
NEW_PID = "99999999"

# The old service is a real child process, so the helper's signal is a real one.
PGREP = """#!/bin/sh
if [ -e "$STUB_DIR/ended" ]; then
  [ -n "$STUB_NEW_PID" ] && echo "$STUB_NEW_PID" && exit 0
  exit 1
fi
printf '%s\\n' "$STUB_PIDS"
"""
PS = """#!/bin/sh
echo "$STUB_BINARY"
"""
TOP = """#!/bin/sh
memory="$STUB_MEMORY"
[ "$4" = "$STUB_NEW_PID" ] && memory=4096K
printf 'Processes: 1 total\\n\\nPID    MEM\\n%s  %s\\n' "$4" "$memory"
"""
SUDO = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB_DIR/sudo"
cat >> "$STUB_DIR/sudo"
exit "$STUB_SEND_EXIT"
"""


class StudioFseventsdTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        stubs = self.root / "stubs"
        stubs.mkdir()
        for name, text in (("pgrep", PGREP), ("ps", PS), ("top", TOP), ("sudo", SUDO)):
            (stubs / name).write_text(text)
            (stubs / name).chmod(0o755)
        self.service = subprocess.Popen(
            ["/bin/sh", "-c", f"trap 'touch {self.root}/ended; exit 0' TERM; echo ready; while :; do sleep 0.05; done"],
            stdout=subprocess.PIPE, text=True,
        )
        self.addCleanup(self.stop_service)
        self.service.stdout.readline()
        self.state = self.root / "state"
        self.env = {
            **os.environ,
            "STUDIO_FSEVENTSD_PATH": f"{stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
            "STUDIO_FSEVENTSD_STATE": str(self.state),
            "STUDIO_FSEVENTSD_WAIT": "2",
            "STUB_DIR": str(self.root),
            "STUB_PIDS": str(self.service.pid),
            "STUB_NEW_PID": NEW_PID,
            "STUB_BINARY": BINARY,
            "STUB_MEMORY": "21G",
            "STUB_SEND_EXIT": "0",
        }

    def stop_service(self):
        self.service.kill()
        self.service.wait()
        self.service.stdout.close()

    def run_helper(self, **env):
        return subprocess.run(
            ["/bin/bash", str(SCRIPT)], env={**self.env, **env}, capture_output=True, text=True, timeout=30,
        )

    def signalled(self):
        return (self.root / "ended").exists()

    def restarted_minutes_ago(self, minutes):
        self.state.mkdir()
        (self.state / "last-restart").write_text(f"{int(time.time()) - minutes * 60}\n")

    def told(self):
        path = self.root / "sudo"
        return path.read_text() if path.exists() else ""

    def test_leaves_the_service_alone_below_the_limit(self):
        result = self.run_helper(STUB_MEMORY="18G")
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        self.assertFalse(self.signalled())

    def test_restarts_the_service_above_the_limit_and_logs_both_sizes(self):
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertTrue(self.signalled())
        self.assertIn(
            f"PID {self.service.pid} with 22548578304 bytes, now PID {NEW_PID} with 4194304 bytes", result.stdout)

    def test_reads_a_size_that_top_marks_as_growing(self):
        self.run_helper(STUB_MEMORY="21G+")
        self.assertTrue(self.signalled())

    def test_a_second_growth_within_the_pause_is_reported_and_not_restarted(self):
        self.restarted_minutes_ago(30)
        result = self.run_helper()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertFalse(self.signalled())
        self.assertIn("30 minutes after its last restart; not restarted again", self.told())

    def test_the_message_is_sent_as_the_shared_user(self):
        self.restarted_minutes_ago(30)
        self.run_helper(STUDIO_SHARED_USER="someone", STUDIO_BELLHOP="/opt/bin/bellhop")
        self.assertRegex(self.told(), r"^-n -H -u someone /opt/bin/bellhop send --wake ")

    def test_a_reported_growth_is_not_reported_again(self):
        self.restarted_minutes_ago(30)
        self.run_helper()
        first = self.told()
        self.run_helper()
        self.assertEqual(self.told(), first)

    def test_a_message_that_failed_is_sent_by_the_next_run(self):
        self.restarted_minutes_ago(30)
        self.run_helper(STUB_SEND_EXIT="1")
        self.run_helper(STUB_MEMORY="1G")
        keys = re.findall(r"--key (\S+)", self.told())
        self.assertEqual(len(set(keys)), 2, keys)
        self.assertFalse((self.state / "unsent").exists())

    def test_an_unsent_message_and_a_new_one_in_the_same_run_have_their_own_keys(self):
        self.restarted_minutes_ago(30)
        (self.state / "unsent").write_text("an earlier message\n")
        date = self.root / "stubs/date"
        date.write_text(f'#!/bin/sh\n[ "$1" = +%s ] && echo {int(time.time())} && exit 0\nexec /bin/date "$@"\n')
        date.chmod(0o755)
        self.run_helper()
        keys = re.findall(r"--key (\S+)", self.told())
        self.assertEqual(len(set(keys)), 2, keys)

    def test_restarts_again_after_the_pause(self):
        self.restarted_minutes_ago(361)
        self.run_helper()
        self.assertTrue(self.signalled())

    def test_a_service_that_does_not_come_back_is_reported(self):
        result = self.run_helper(STUB_NEW_PID="")
        self.assertEqual(result.returncode, 1)
        self.assertIn("no new one was seen within 2 seconds", self.told())

    def test_does_nothing_when_the_process_is_not_the_system_service(self):
        for name, env in {
            "another program": {"STUB_BINARY": "/tmp/fseventsd"},
            "two candidates": {"STUB_PIDS": f"{self.service.pid}\n1"},
            "unreadable size": {"STUB_MEMORY": "N/A"},
        }.items():
            with self.subTest(name):
                self.assertEqual(self.run_helper(**env).returncode, 1)
                self.assertFalse(self.signalled())

    def test_does_not_restart_when_it_cannot_record_the_restart(self):
        self.state.write_text("a file in place of the directory")
        self.assertEqual(self.run_helper().returncode, 1)
        self.assertFalse(self.signalled())


if __name__ == "__main__":
    unittest.main()
