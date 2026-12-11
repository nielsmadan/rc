import os
import plistlib
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class ClockTemplateTest(unittest.TestCase):
    def test_plist_dispatches_with_bounded_logs(self):
        plist = plistlib.loads((ROOT / "launchd/com.nielsmadan.slimemold-tick.plist").read_bytes())
        self.assertEqual(plist["StartInterval"], 300)
        self.assertEqual(plist["ProgramArguments"], ["/opt/rc/bin/slimemold-clock"])
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            log = home / "Library/Logs/slimemold/tick.log"
            log.parent.mkdir(parents=True)
            fake = home / "slimemold"
            fake.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\nprintf "diagnostic\\n" >&2\nexit 3\n')
            fake.chmod(0o700)
            script = home / "tick"
            script.write_text((ROOT / "bin/slimemold-clock").read_text().replace("/opt/bin/slimemold", shlex.quote(str(fake))))
            for i in range(5):
                log.write_text(str(i) * 1048576)
                p = subprocess.run(["/bin/sh", str(script)], env={"HOME": str(home), "PATH": os.defpath}, timeout=5, check=False)
                self.assertEqual(p.returncode, 3)
                self.assertEqual(log.read_text(), "tick --as-clock --apply\ndiagnostic\nnudge --as-clock --apply\ndiagnostic\n")
            self.assertEqual(sorted(p.name for p in log.parent.iterdir()), ["tick.log", "tick.log.1", "tick.log.2", "tick.log.3"])
            self.assertEqual([log.with_suffix(f".log.{i}").read_text()[0] for i in (1, 2, 3)], ["4", "3", "2"])


    def test_reports_the_tick_status_whatever_the_nudge_does(self):
        for tick_status, nudge_status in ((0, 5), (3, 0)):
            with self.subTest(tick=tick_status, nudge=nudge_status), tempfile.TemporaryDirectory() as temp:
                home = Path(temp)
                fake = home / "slimemold"
                fake.write_text(f'#!/bin/sh\n[ "$1" = tick ] && exit {tick_status}\nexit {nudge_status}\n')
                fake.chmod(0o700)
                script = home / "tick"
                script.write_text((ROOT / "bin/slimemold-clock").read_text().replace("/opt/bin/slimemold", shlex.quote(str(fake))))
                p = subprocess.run(["/bin/sh", str(script)], env={"HOME": str(home), "PATH": os.defpath}, timeout=5, check=False)
                self.assertEqual(p.returncode, tick_status)

if __name__ == "__main__":
    unittest.main()
