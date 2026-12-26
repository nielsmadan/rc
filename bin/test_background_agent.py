import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest


INSTALL = Path(__file__).resolve().parent.parent / "install.sh"
LABEL = "com.nielsmadan.antigravity-usage"
UID = os.getuid()

# A loaded agent is a file named after its domain and label.
LAUNCHCTL = """#!/bin/sh
echo "launchctl $*" >> "$STUB/log"
state="$STUB/$(echo "$2" | cut -d/ -f1)"
case "$1" in
  print) [ -e "$state" ] ;;
  bootout) [ -z "$STUB_REFUSE_BOOTOUT" ] && rm "$state" ;;
  bootstrap) touch "$state" ;;
esac
"""
SUDO = """#!/bin/sh
echo "sudo $*" >> "$STUB/log"
rm "$STUB/gui"
"""


class BackgroundAgentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.stub = Path(temp.name)
        for name, body in [("launchctl", LAUNCHCTL), ("sudo", SUDO)]:
            (self.stub / name).write_text(body)
            (self.stub / name).chmod(0o755)
        self.env = {"PATH": f"{self.stub}:/usr/bin:/bin", "STUB": str(self.stub)}

    def load(self, check=0):
        (self.stub / "log").unlink(missing_ok=True)
        text = INSTALL.read_text()
        functions = [re.search(rf"^{name}\(\) {{\n.*?^}}\n", text, re.M | re.S).group()
                     for name in ("pending", "load_background_agent")]
        script = "\n".join(["set -e", f"CHECK={check}; PENDING=0; LOAD_AGENT_HELPER=helper",
                            'say() { echo "$@"; }', *functions,
                            f"load_background_agent {LABEL} the.plist", 'echo "pending=$PENDING"'])
        result = subprocess.run(["/bin/bash", "-c", script], env=self.env,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = (self.stub / "log").read_text().splitlines()
        return result.stdout, [call for call in calls if " print " not in call]

    def test_moves_an_agent_out_of_the_desktop_session_and_is_then_clean(self):
        (self.stub / "gui").touch()
        _, calls = self.load()
        self.assertEqual(calls, [f"launchctl bootout gui/{UID}/{LABEL}",
                                 f"launchctl bootstrap user/{UID} the.plist"])
        output, calls = self.load()
        self.assertEqual(calls, [])
        self.assertIn("pending=0", output)

    def test_a_refused_unload_goes_through_the_helper(self):
        (self.stub / "gui").touch()
        self.env["STUB_REFUSE_BOOTOUT"] = "1"
        _, calls = self.load()
        self.assertEqual(calls[1:], [f"sudo -n helper unload {LABEL}",
                                     f"launchctl bootstrap user/{UID} the.plist"])

    def test_check_counts_both_steps_and_does_neither(self):
        (self.stub / "gui").touch()
        output, calls = self.load(check=1)
        self.assertEqual(calls, [])
        self.assertIn("pending=2", output)


if __name__ == "__main__":
    unittest.main()
