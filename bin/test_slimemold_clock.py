import os
import plistlib
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class ClockTemplateTest(unittest.TestCase):
    def test_resources_plist_samples_every_minute_into_a_private_log(self):
        plist = plistlib.loads((ROOT / "launchd/com.nielsmadan.slimemold-resources.plist").read_bytes())
        self.assertEqual(plist["StartInterval"], 60)
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            fake = home / "slimemold"
            fake.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >&2\n')
            fake.chmod(0o700)
            command = plist["ProgramArguments"][2].replace("/opt/bin/slimemold", shlex.quote(str(fake)))
            p = subprocess.run(["/bin/sh", "-c", command], env={"HOME": str(home), "PATH": os.defpath}, timeout=5, check=False)
            log = home / "Library/Logs/slimemold/resources.log"
            self.assertEqual(p.returncode, 0)
            self.assertEqual(log.read_text(), "resources sample\n")
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)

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

    def run_with_poll(self, home, configured, sops_body):
        fake = home / "slimemold"
        fake.write_text('#!/bin/sh\nprintf "%s [%s] [%s]\\n" "$1" "${GH_TOKEN-unset}" "${GH_TOKEN_QUANTUMCRAFTIO-unset}"\n[ "$1" = poll ] && exit 7\nexit 0\n')
        sops = home / "sops"
        sops.write_text(sops_body)
        for stub in (fake, sops):
            stub.chmod(0o700)
        if configured:
            config = home / ".config/slimemold/poll.toml"
            config.parent.mkdir(parents=True)
            config.write_text("")
        script = home / "tick"
        script.write_text(
            (ROOT / "bin/slimemold-clock").read_text()
            .replace("/opt/bin/slimemold", shlex.quote(str(fake)))
            .replace("/usr/local/share/mise/installs/sops/latest/sops", shlex.quote(str(sops)))
        )
        p = subprocess.run(["/bin/sh", str(script)], env={"HOME": str(home), "PATH": os.defpath}, timeout=5, check=False)
        return p.returncode, (home / "Library/Logs/slimemold/tick.log").read_text()

    def test_only_a_configured_poll_runs_and_only_it_gets_the_tokens(self):
        sops = '#!/bin/sh\n[ "$1 $2" = "decrypt --extract" ] && printf "tok-%s" "$3"\n'
        with tempfile.TemporaryDirectory() as temp:
            status, log = self.run_with_poll(Path(temp), True, sops)
            self.assertEqual(status, 0)
            self.assertEqual(
                log,
                'tick [unset] [unset]\nnudge [unset] [unset]\n'
                'poll [tok-["GH_TOKEN"]] [tok-["GH_TOKEN_QUANTUMCRAFTIO"]]\n',
            )
        with tempfile.TemporaryDirectory() as temp:
            status, log = self.run_with_poll(Path(temp), False, sops)
            self.assertEqual(log, "tick [unset] [unset]\nnudge [unset] [unset]\n")

    def test_a_failed_token_read_still_runs_the_poll_without_that_token(self):
        with tempfile.TemporaryDirectory() as temp:
            status, log = self.run_with_poll(Path(temp), True, '#!/bin/sh\necho "no key" >&2\nexit 1\n')
            self.assertEqual(status, 0)
            self.assertEqual(log, "tick [unset] [unset]\nnudge [unset] [unset]\nno key\nno key\npoll [] []\n")


if __name__ == "__main__":
    unittest.main()
