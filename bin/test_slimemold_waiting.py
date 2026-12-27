import os
import plistlib
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class WaitingServiceTest(unittest.TestCase):
    def test_the_job_keeps_serve_running_with_the_token_script(self):
        plist = plistlib.loads((ROOT / "launchd/com.nielsmadan.slimemold-waiting.plist").read_bytes())
        self.assertEqual(
            plist["ProgramArguments"],
            ["/opt/rc/bin/fleet-service", "slimemold-waiting", "/opt/bin/slimemold", "waiting", "serve",
             "--as-clock", "--", "/opt/rc/bin/slimemold-waiting"],
        )
        self.assertTrue(plist["KeepAlive"] and plist["RunAtLoad"])

    def test_the_script_hands_both_tokens_to_the_collector_and_returns_its_status(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            slimemold, sops, script = home / "slimemold", home / "sops", home / "waiting"
            slimemold.write_text(
                '#!/bin/sh\nprintf "%s [%s] [%s]\\n" "$*" "$GH_TOKEN" "$GH_TOKEN_QUANTUMCRAFTIO"\nexit 7\n'
            )
            sops.write_text(
                '#!/bin/sh\n[ ! -e "$HOME/broken" ] || { echo "no key" >&2; exit 1; }\nprintf "tok-%s" "$3"\n'
            )
            script.write_text(
                (ROOT / "bin/slimemold-waiting").read_text()
                .replace("/opt/bin/slimemold", shlex.quote(str(slimemold)))
                .replace("/usr/local/share/mise/installs/sops/latest/sops", shlex.quote(str(sops)))
            )
            script.chmod((ROOT / "bin/slimemold-waiting").stat().st_mode)
            for stub in (slimemold, sops):
                stub.chmod(0o700)
            log = home / "Library/Logs/slimemold/waiting-collect.log"

            def run_script():
                run = subprocess.run(
                    [str(script)],
                    env={"HOME": str(home), "PATH": os.defpath, "LANG": "en_US.UTF-8"},
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=10,
                )
                self.assertEqual((run.returncode, run.stdout, run.stderr), (7, b"", b""))

            (home / "broken").touch()
            run_script()
            self.assertEqual(log.read_text(), "no key\nno key\nwaiting collect --as-clock [] []\n")
            (home / "broken").unlink()
            run_script()
            self.assertEqual(
                log.read_text(),
                'waiting collect --as-clock [tok-["GH_TOKEN"]] [tok-["GH_TOKEN_QUANTUMCRAFTIO"]]\n',
            )
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
