import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest


BIN = Path(__file__).resolve().parent
LABEL = "com.nielsmadan.slimemold-tick"

# Writes the entry its settings file holds, and leaves an identical one alone.
SLIMEMOLD = """#!/bin/sh
cmp -s "$4" "${12}" || cp "$4" "${12}"
"""

CHECKOUT = """#!/bin/sh
echo "studio-checkout $*" >> "$STUDIO_TEST_LOG"
[ "$1" = --clock-entry ] || exit 0
exec /bin/bash "$STUDIO_TEST_BIN/studio-checkout" "$@"
"""

# The root helper and launchd: a reload takes the entry from whichever folder has it.
SUDO = f"""#!{sys.executable}
import os, pathlib, plistlib, subprocess, sys
args = sys.argv[1:]
if args[1] == "-u":
    sys.exit(subprocess.run(args[3:]).returncode)
with open(os.environ["STUDIO_TEST_LOG"], "a") as log:
    print("helper", *args[2:], file=log)
loaded, opt = pathlib.Path(os.environ["STUDIO_TEST_LOADED"]), pathlib.Path(os.environ["RC_DEPLOY_ROOT"])
if os.environ.get("STUDIO_TEST_BOOTOUT_FAILS"):
    sys.exit(args[2] == "reload")
loaded.unlink(missing_ok=True)
if os.environ.get("STUDIO_TEST_RELOAD_FAILS"):
    sys.exit(1)
entry, = [path for folder in ("fleet/launch/launchd", "slimemold/launchd")
          if (path := opt / folder / (args[3] + ".plist")).exists()]
asked = plistlib.loads(entry.read_bytes())
block = lambda name, lines: [f"\\t{{name}} = {{{{", *(f"\\t\\t{{line}}" for line in lines), "\\t}}", ""]
loaded.write_text("\\n".join([
    f"gui/501/{{args[3]}} = {{{{", f"\\tpath = {{entry}}", "\\tstate = running", "",
    *block("arguments", asked["ProgramArguments"]),
    f"\\tstdout path = {{asked['StandardOutPath']}}", f"\\tstderr path = {{asked['StandardErrorPath']}}",
    *block("default environment", ["PATH => /usr/bin:/bin"]),
    *block("environment", ["OSLogRateLimit => 64", f"XPC_SERVICE_NAME => {{args[3]}}",
                           *(f"{{k}} => {{v}}" for k, v in asked["EnvironmentVariables"].items())]),
    f"\\tminimum runtime = {{asked['ThrottleInterval']}}", f"\\texit timeout = {{min(asked['ExitTimeOut'], 60)}}",
    f"\\tspawn type = {{asked['ProcessType'].lower().replace('standard', 'daemon')}} (4)", "",
    "\\tproperties = keepalive | runatload | inferred program", "}}", ""]))
"""

LAUNCHCTL = """#!/bin/sh
[ "$1" = print ] && cat "$STUDIO_TEST_LOADED" 2>/dev/null
"""


class StudioDeployClockTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.opt, self.log, self.loaded = root / "opt", root / "log", root / "loaded"
        for path, body in [
            (self.opt / "rc/bin/studio-checkout", CHECKOUT),
            (self.opt / "fleet/bin/fleet-sync", "#!/bin/sh\n"),
            (self.opt / "bin/slimemold", SLIMEMOLD),
            (self.opt / "tools/slimemold/1.0.0/bin/slimemold", "#!/bin/sh\necho slimemold 1.0.0\n"),
            (root / "stubs/sudo", SUDO),
            (root / "stubs/launchctl", LAUNCHCTL),
        ]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)
            path.chmod(0o755)
        (self.opt / "tools/slimemold/current").symlink_to("1.0.0")
        self.own = self.opt / f"fleet/launch/launchd/{LABEL}.plist"
        self.written = self.opt / f"slimemold/launchd/{LABEL}.plist"
        self.settings = self.opt / "fleet/launch/clock-service.toml"
        for path in (self.own, self.written):
            path.parent.mkdir(parents=True)
        self.link = root / f"home/Library/LaunchAgents/{LABEL}.plist"
        self.remembered = root / "home/.local/state/studio-deploy/clock-entry"
        self.env = {
            "PATH": f"{root / 'stubs'}:/usr/bin:/bin", "HOME": str(root / "home"),
            "RC_DEPLOY_ROOT": str(self.opt), "STUDIO_TEST_LOG": str(self.log),
            "STUDIO_TEST_LOADED": str(self.loaded), "STUDIO_TEST_BIN": str(BIN),
        }
        self.ask()

    def ask(self, **changes):
        self.settings.write_bytes(plistlib.dumps({
            "Label": LABEL, "ProgramArguments": ["/opt/bin/slimemold", "clock", "run"],
            "EnvironmentVariables": {"LANG": "en_US.UTF-8", "PATH": "/opt/bin:/usr/bin"},
            "StandardOutPath": "/logs/out.log", "StandardErrorPath": "/logs/err.log",
            "ExitTimeOut": 330, "ThrottleInterval": 5, "ProcessType": "Interactive",
            "LimitLoadToSessionType": "Aqua", "KeepAlive": True, "RunAtLoad": True, **changes}))

    def deploy(self, *args, status=0):
        self.log.unlink(missing_ok=True)
        result = subprocess.run(["/bin/bash", str(BIN / "studio-deploy"), *(args or ("slimemold", "abc123"))],
                                env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stderr)
        calls = [line for line in self.log.read_text().splitlines() if line.startswith("helper")]
        return result, calls

    def test_a_version_that_does_not_start_leaves_the_clock_alone(self):
        (self.opt / "tools/slimemold/1.0.0/bin/slimemold").write_text("#!/bin/sh\nexit 1\n")
        result, calls = self.deploy(status=1)
        self.assertIn("slimemold 1.0.0 does not start (exit 1)", result.stderr)
        self.assertEqual((calls, self.written.exists()), ([], False))

    def test_a_first_install_writes_links_and_loads_the_entry(self):
        _, calls = self.deploy()
        self.assertEqual(self.written.read_bytes(), self.settings.read_bytes())
        self.assertEqual(self.link.readlink(), self.written)
        self.assertEqual(calls, [f"helper reload {LABEL}"])

    def test_an_unchanged_repeat_leaves_the_running_clock_alone(self):
        self.deploy()
        for args in (("slimemold", "abc123"), ("fleet",), ("--rollback", "slimemold")):
            with self.subTest(args=args):
                self.assertEqual(self.deploy(*args)[1], [])

    def test_each_setting_is_compared_with_what_launchd_has_loaded(self):
        self.deploy()
        for change in (
            {"EnvironmentVariables": {"LANG": "en_US.UTF-8", "PATH": "/opt/bin"}},
            {"StandardOutPath": "/other/out.log"},
            {"StandardErrorPath": "/other/err.log"},
            {"ExitTimeOut": 40},
            {"ThrottleInterval": 9},
            {"ProcessType": "Standard"},
            {"ProgramArguments": ["/opt/bin/slimemold", "run", "clock"]},
        ):
            with self.subTest(change=change):
                self.remembered.unlink()
                self.ask(**change)
                self.assertEqual(self.deploy("fleet")[1], [f"helper reload {LABEL}"])

    def test_a_standard_process_is_recognised_in_what_launchd_has_loaded(self):
        self.ask(ProcessType="Standard")
        self.deploy()
        self.assertEqual(self.deploy()[1], [])

    def test_a_failed_reload_fails_the_deploy_and_the_next_one_tries_again(self):
        self.env["STUDIO_TEST_RELOAD_FAILS"] = "1"
        result, calls = self.deploy(status=1)
        self.assertIn(f"could not reload {LABEL}", result.stderr)
        self.assertEqual(calls, [f"helper reload {LABEL}", f"helper load {LABEL}"])
        del self.env["STUDIO_TEST_RELOAD_FAILS"]
        self.assertEqual(self.deploy()[1], [f"helper reload {LABEL}"])

    def test_a_clock_that_could_not_be_booted_out_fails_the_deploy(self):
        self.deploy()
        self.ask(StandardOutPath="/other/out.log")
        self.env["STUDIO_TEST_BOOTOUT_FAILS"] = "1"
        result, calls = self.deploy(status=1)
        self.assertIn(f"could not reload {LABEL}", result.stderr)
        self.assertEqual(calls, [f"helper reload {LABEL}"])

    def test_a_change_that_launchd_does_not_show_reloads_until_it_worked(self):
        self.deploy()
        self.ask(ExitTimeOut=430)
        self.env["STUDIO_TEST_BOOTOUT_FAILS"] = "1"
        self.deploy(status=1)
        del self.env["STUDIO_TEST_BOOTOUT_FAILS"]
        self.assertEqual(self.deploy()[1], [f"helper reload {LABEL}"])
        self.assertEqual(self.deploy()[1], [])

    def test_a_clock_loaded_before_the_first_deploy_is_left_alone(self):
        self.deploy()
        self.remembered.unlink()
        self.assertEqual(self.deploy()[1], [])

    def test_another_session_type_is_refused_before_the_clock_is_touched(self):
        self.deploy()
        self.ask(LimitLoadToSessionType="Background")
        result, calls = self.deploy(status=1)
        self.assertIn("session_type is not Aqua", result.stderr)
        self.assertEqual(calls, [])

    def test_the_fleets_own_entry_counts_and_the_link_follows_there_and_back(self):
        self.own.write_bytes(self.settings.read_bytes())
        self.assertEqual(self.deploy("fleet")[1], [f"helper reload {LABEL}"])
        self.assertEqual(self.link.readlink(), self.own)

        self.own.unlink()
        self.assertEqual(self.deploy("fleet")[1], [f"helper reload {LABEL}"])
        self.assertEqual(self.link.resolve(strict=True), self.written.resolve())

        self.own.write_bytes(self.settings.read_bytes())
        self.assertEqual(self.deploy("fleet")[1], [f"helper reload {LABEL}"])
        self.assertEqual(self.link.resolve(strict=True), self.own.resolve())
        self.assertFalse(self.written.exists())


if __name__ == "__main__":
    unittest.main()
