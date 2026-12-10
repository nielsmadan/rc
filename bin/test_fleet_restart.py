import os
from pathlib import Path
import pty
import select
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("fleet-restart")
NIGHTLY = (
    '{"agent": "brigid", "action": "restart", "cron": "20 4 * * *"}\n'
    '{"agent": "enki", "action": "restart", "cron": "0 4 * * *"}\n'
)

FAKE_BELLHOP = """#!/bin/sh
[ -n "$FAKE_INSIDE" ]
"""

# tick fires every restart slot sync didn't write; sync writes the nightly schedule back.
FAKE_SLIMEMOLD = """#!/usr/bin/env python3
import json, os, sys, time
home = os.environ["HOME"]
schedule = os.path.join(home, ".config/slimemold/jobs.schedule")
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
if sys.argv[1] == "sync":
    with open(schedule, "w") as f:
        f.write(os.environ["FAKE_NIGHTLY"])
elif sys.argv[1] == "tick" and not os.environ.get("FAKE_NEVER_FIRES"):
    nightly = os.environ["FAKE_NIGHTLY"].splitlines()
    fired = os.path.join(home, ".local/state/slimemold/clock/fired")
    os.makedirs(fired, exist_ok=True)
    for line in open(schedule).read().splitlines():
        if line in nightly:
            continue
        job = json.loads(line)
        minute, hour = job["cron"].split()[:2]
        key = f"{job['agent']}__{time.strftime('%Y%m%d')}-{int(hour):02d}{int(minute):02d}.json"
        open(os.path.join(fired, key), "w").close()
    print('{"event": "tick", "apply": true}')
"""


class FleetRestartTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.home = root / "home"
        config = self.home / ".config/slimemold"
        config.mkdir(parents=True)
        (config / "config.toml").write_text('schedule_file = "jobs.schedule"\n')
        self.schedule = config / "jobs.schedule"
        self.schedule.write_text(NIGHTLY)
        stubs = root / "bin"
        stubs.mkdir()
        for name, body in (("bellhop", FAKE_BELLHOP), ("slimemold", FAKE_SLIMEMOLD)):
            (stubs / name).write_text(body)
            (stubs / name).chmod(0o755)
        self.log = root / "calls.log"
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "FLEET_RESTART_BIN": str(stubs),
            "FLEET_RESTART_WAIT": "0",
            "FLEET_RESTART_PAUSE": "0",
            "FAKE_LOG": str(self.log),
            "FAKE_NIGHTLY": NIGHTLY,
        }

    # A real controlling terminal; the answer is typed once the prompt shows.
    def run_in_terminal(self, *args, typed="restart\n", **env):
        pid, fd = pty.fork()
        if pid == 0:
            os.execve("/bin/bash", ["/bin/bash", str(SCRIPT), *args], {**self.env, **env})
        output, sent = b"", False
        while select.select([fd], [], [], 30)[0]:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            output += chunk
            if not sent and b"Type restart to go on:" in output:
                os.write(fd, typed.encode())
                sent = True
        os.close(fd)
        _, status = os.waitpid(pid, 0)
        return subprocess.CompletedProcess(SCRIPT, os.waitstatus_to_exitcode(status),
                                           output.decode().replace("\r\n", "\n"), "")

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def fired(self):
        directory = self.home / ".local/state/slimemold/clock/fired"
        return sorted(p.name.split("__")[0] for p in directory.iterdir()) if directory.exists() else []

    def test_restarts_every_scheduled_agent_and_restores_the_schedule(self):
        result = self.run_in_terminal()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("fresh sessions for brigid enki", result.stdout)
        self.assertEqual(self.fired(), ["brigid", "enki"])
        self.assertEqual(self.calls(), ["tick --as-clock --apply", "sync"])
        self.assertEqual(self.schedule.read_text(), NIGHTLY)

    def test_restarts_only_the_named_agent(self):
        result = self.run_in_terminal("enki")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.fired(), ["enki"])

    def test_records_who_asked_in_the_restart_log(self):
        self.run_in_terminal("enki")
        record = (self.home / "Library/Logs/slimemold/restart.log").read_text()
        self.assertRegex(record, r"restart enki from /dev/tty")

    def test_refuses_without_a_terminal(self):
        result = subprocess.run(["/bin/bash", str(SCRIPT)], input="restart\n", env=self.env,
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 1)
        self.assertIn("run it yourself from a terminal", result.stderr)
        self.assertEqual(self.calls(), [])

    def test_refuses_inside_an_agent_session(self):
        result = self.run_in_terminal(FAKE_INSIDE="1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("refusing inside an agent session", result.stdout)
        self.assertEqual(self.calls(), [])

    def test_changes_nothing_without_the_typed_confirmation(self):
        result = self.run_in_terminal(typed="yes\n")
        self.assertEqual(result.returncode, 1)
        self.assertIn("not confirmed", result.stdout)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.schedule.read_text(), NIGHTLY)

    def test_refuses_an_agent_without_a_restart_slot(self):
        result = self.run_in_terminal("hestia")
        self.assertEqual(result.returncode, 1)
        self.assertIn("no restart slot for 'hestia' (known: brigid enki)", result.stdout)
        self.assertEqual(self.calls(), [])

    def test_restores_the_schedule_when_a_restart_never_fires(self):
        result = self.run_in_terminal("enki", FAKE_NEVER_FIRES="1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("still waiting for enki", result.stdout)
        self.assertEqual(self.calls(), ["tick --as-clock --apply", "sync"])
        self.assertEqual(self.schedule.read_text(), NIGHTLY)


if __name__ == "__main__":
    unittest.main()
