import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("studio-deploy")

LOGGER = """#!/bin/sh
echo "$(basename "$0") $*" >> "$STUDIO_TEST_LOG"
exit "${STUDIO_TEST_STATUS:-0}"
"""

SUDO = """#!/bin/sh
echo "sudo $*" >> "$STUDIO_TEST_LOG"
[ "$3" = reload ] && exit "${STUDIO_TEST_RELOAD_STATUS:-0}"
[ "$3" = load ] && exit "${STUDIO_TEST_LOAD_STATUS:-0}"
[ "$2" = -u ] || exit 0
shift 3
exec "$@"
"""

# Loaded agents, outside the console session.
LAUNCHCTL = """#!/bin/sh
echo "launchctl $*" >> "$STUDIO_TEST_LOG"
[ "$1" = managername ] && echo Background
case "$1 $2" in "print user/"*) 
  [ -n "$STUDIO_TEST_USER_DOMAIN_PRINTS" ] || exit 1
  [ "$(grep -c "^launchctl print user/" "$STUDIO_TEST_LOG")" -le "$STUDIO_TEST_USER_DOMAIN_PRINTS" ]; exit ;;
esac
exit 0
"""

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]

# Stands in for a checkout that changes the watchdog's program.
CHANGING_CHECKOUT = """#!/bin/sh
echo "studio-checkout $*" >> "$STUDIO_TEST_LOG"
cd "$RC_DEPLOY_ROOT/rc" && echo "# changed" >> bin/colima-watchdog &&
  git -c user.name=t -c user.email=t@example.com commit --quiet -am change
"""


# Switches slimemold's links as studio-tool does: to $STUDIO_TEST_NEXT, or back.
SWITCHING_CHECKOUT = """#!/bin/sh
echo "studio-checkout $*" >> "$STUDIO_TEST_LOG"
cd "$RC_DEPLOY_ROOT/tools/slimemold" || exit 1
was=$(readlink current)
next=$STUDIO_TEST_NEXT
[ "$1" = --restore ] && exit 0
if [ "$1" = --rollback ]; then
  [ -z "$STUDIO_TEST_LOCKED" ] || exit 1
  next=$(readlink previous)
fi
[ "$was" = "$next" ] && exit 0
rm -f current previous
ln -s "$next" current
[ -z "$was" ] || ln -s "$was" previous
[ "$1" = --rollback ] || exit "${STUDIO_TEST_SWITCH_STATUS:-0}"
"""


class StudioDeployTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.opt = root / "opt"
        self.log = root / "log"
        stubs = root / "stubs"
        for path, body in [
            (self.opt / "rc/bin/studio-checkout", LOGGER),
            (self.opt / "rc/install.sh", LOGGER),
            (self.opt / "ac/sync.sh", LOGGER),
            (self.opt / "fleet/bin/fleet-sync", LOGGER),
            (stubs / "sudo", SUDO),
            (stubs / "launchctl", LAUNCHCTL),
        ]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)
            path.chmod(0o755)
        self.env = {
            "PATH": f"{stubs}:/usr/bin:/bin",
            "HOME": str(root / "home"),
            "RC_DEPLOY_ROOT": str(self.opt),
            "STUDIO_TEST_LOG": str(self.log),
        }

    def run_script(self, *args):
        result = subprocess.run(
            ["/bin/bash", str(SCRIPT), *args],
            env=self.env, capture_output=True, text=True, timeout=15,
        )
        calls = self.log.read_text().splitlines() if self.log.exists() else []
        return result, calls

    def test_ac_checks_out_as_deploy_then_renders_both_profiles(self):
        result, calls = self.run_script("ac", "abc123")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [
            f"sudo -n -u deploy {self.opt}/rc/bin/studio-checkout ac abc123",
            "studio-checkout ac abc123",
            "sync.sh --profile studio",
            "fleet-sync ",
        ])

    def test_the_checkout_runs_from_the_root_folder(self):
        checkout = self.opt / "rc/bin/studio-checkout"
        checkout.write_text('#!/bin/sh\necho "studio-checkout in $(pwd)" >> "$STUDIO_TEST_LOG"\n')
        result = subprocess.run(
            ["/bin/bash", str(SCRIPT), "ac", "abc123"],
            env=self.env, capture_output=True, text=True, timeout=15, cwd=self.temp.name,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("studio-checkout in /", self.log.read_text().splitlines())

    def test_a_fleet_deploy_renders_only_the_fleet(self):
        result, calls = self.run_script("fleet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[1:], ["studio-checkout fleet", "fleet-sync "])

    def test_a_deploy_without_the_fleets_sync_fails_and_names_it(self):
        (self.opt / "fleet/bin/fleet-sync").unlink()
        for repo, rendered in (("fleet", []), ("ac", ["sync.sh --profile studio"])):
            with self.subTest(repo=repo):
                self.log.unlink(missing_ok=True)
                result, calls = self.run_script(repo)
                self.assertEqual(result.returncode, 1)
                self.assertIn("no " + str(self.opt / "fleet/bin/fleet-sync"), result.stderr)
                self.assertEqual(calls[1:], [f"studio-checkout {repo}", *rendered])

    def test_a_fleet_sync_that_fails_fails_the_deploy(self):
        (self.opt / "fleet/bin/fleet-sync").write_text(LOGGER.replace("STATUS:-0", "STATUS:-1"))
        result, _ = self.run_script("fleet")
        self.assertEqual(result.returncode, 1)
        self.assertIn("fleet is deployed, but re-rendering failed", result.stderr)

    def test_loadout_installs_as_deploy_then_renders_both_profiles(self):
        result, calls = self.run_script("loadout", "0.9.4")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[1:], ["studio-checkout loadout 0.9.4", "sync.sh --profile studio", "fleet-sync "])

    def run_hooklinesinker(self, report, *args):
        binary = self.opt / "bin/hooklinesinker"
        binary.parent.mkdir(exist_ok=True)
        binary.write_text(LOGGER.replace("exit ", f"[ \"$1\" = doctor ] && printf '%s' '{report}' && exit 1\nexit ", 1))
        binary.chmod(0o755)
        self.log.unlink(missing_ok=True)
        result, calls = self.run_script(*(args or ("hooklinesinker", "1.4.1")))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("hooklinesinker doctor --json", calls)
        return result, [call for call in calls if call.startswith("hooklinesinker install")]

    def executable_report(self, detail, ok=True):
        return json.dumps({"checks": [{"name": "version", "ok": True, "detail": "1.8.0"},
                                      {"name": "active_executable", "ok": ok, "detail": detail}]})

    def test_hooklinesinker_registers_juggler_and_keeps_a_declared_executable(self):
        for detail, ok in (
            ("/opt/bin/hooklinesinker (declared with install --executable)", True),
            ("/opt/bin/hooklinesinker (declared with install --executable, owner deploy (UID 401))", True),
            ("/opt/bin/hooklinesinker (declared with install --executable, but its owner changed)", False),
            ("failed to resolve the active executable", False),
            ("cannot use /opt/x (private copy; no executable declared)", False),
        ):
            for args in (("hooklinesinker", "1.4.1"), ("--rollback", "hooklinesinker")):
                with self.subTest(detail=detail, args=args):
                    result, installs = self.run_hooklinesinker(self.executable_report(detail, ok), *args)
                    self.assertEqual(installs, [
                        "hooklinesinker install --consumer juggler --sink http://127.0.0.1:7483/hook"])
                    self.assertEqual(result.stderr, "")

    def test_hooklinesinker_declares_its_stable_path_when_none_is_declared(self):
        _, installs = self.run_hooklinesinker(self.executable_report(
            "/home/u/.local/share/hooklinesinker/bin/hooklinesinker (private copy; no executable declared)"))
        self.assertEqual(installs, [
            "hooklinesinker install --consumer juggler --sink http://127.0.0.1:7483/hook"
            f" --executable {self.opt}/bin/hooklinesinker"])

    def test_hooklinesinker_registers_without_declaring_when_the_report_is_unreadable(self):
        for report in ("", "no json", '{"checks": []}'):
            with self.subTest(report=report):
                result, installs = self.run_hooklinesinker(report)
                self.assertEqual(installs, [
                    "hooklinesinker install --consumer juggler --sink http://127.0.0.1:7483/hook"])
                self.assertIn("registering without declaring one", result.stderr)

    def run_adapters(self, *args, refused=""):
        binary = self.opt / "bin/hooklinesinker"
        binary.parent.mkdir(exist_ok=True)
        binary.write_text(
            '#!/bin/sh\n[ "$1" = hooks ] || exit 0\ncat >/dev/null\n'
            'folder="$PI_CODING_AGENT_DIR"; [ "$4" = opencode ] && folder="$OPENCODE_CONFIG_DIR"\n'
            'echo "$* in $folder" >> "$STUDIO_TEST_LOG"\n'
            f'[ "$folder" != "{refused}" ]\n')
        binary.chmod(0o755)
        self.log.unlink(missing_ok=True)
        result, calls = self.run_script(*args)
        return result, [call for call in calls if call.startswith("hooks ")]

    def adapters(self):
        home = self.env["HOME"]
        return [f"hooks install --agent pi in {home}/.pi/agent",
                f"hooks install --agent opencode in {home}/.config/opencode",
                f"hooks install --agent pi in {home}/fleet/harness/pi/agent",
                f"hooks install --agent opencode in {home}/fleet/harness/opencode/.config/opencode"]

    def test_hooklinesinker_refreshes_every_adapter_from_inside_an_agent_session(self):
        self.env["PI_CODING_AGENT_DIR"] = self.env["OPENCODE_CONFIG_DIR"] = "/somewhere/else"
        for args in (("hooklinesinker", "1.4.1"), ("--rollback", "hooklinesinker")):
            with self.subTest(args=args):
                result, calls = self.run_adapters(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls, self.adapters())

    def test_a_refused_adapter_fails_the_deploy_after_the_others_are_refreshed(self):
        folder = f"{self.env['HOME']}/.pi/agent"
        result, calls = self.run_adapters("hooklinesinker", "1.4.1", refused=folder)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls, self.adapters())
        self.assertIn(f"could not refresh the pi adapter in {folder}", result.stderr)

    def test_a_tool_deploy_pins_the_versions_running_sessions_use(self):
        ps = Path(self.temp.name) / "stubs/ps"
        ps.write_text(f"""#!/bin/sh
echo "{self.opt}/tools/slimemold/main-0123456789ab/bin/python -I -m slimemold.claude_host"
echo "pi -e {self.opt}/tools/slimemold/main-ba9876543210/lib/python3.14/site-packages/slimemold/adapters/pi.ts"
echo "{self.opt}/tools/claude/2.1.0/bin/claude"
""")
        ps.chmod(0o755)
        result, calls, _ = self.run_slimemold(
            {"0.1.0": "echo slimemold 0.1.0"}, "0.1.0", "slimemold", "abc1234", deploys="0.1.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["studio-checkout slimemold abc1234 --keep=main-0123456789ab --keep=main-ba9876543210"])

    def test_a_harness_deploy_renders_nothing(self):
        result, calls = self.run_script("claude", "2.1.319")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[1:], ["studio-checkout claude 2.1.319"])

    def test_rc_rollback_reruns_install(self):
        result, calls = self.run_script("--rollback", "rc")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[1:], ["studio-checkout --rollback rc", "install.sh "])

    def test_failed_checkout_renders_nothing(self):
        self.env["STUDIO_TEST_STATUS"] = "1"
        result, calls = self.run_script("ac")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls[-1], "studio-checkout ac")

    def test_rc_reloads_a_loaded_agent_whose_program_changed_through_the_helper(self):
        rc = self.opt / "rc"
        for name in ["launchd/com.nielsmadan.colima-watchdog.plist",
                     "launchd/com.nielsmadan.resource-log.plist", "bin/colima-watchdog"]:
            (rc / name).parent.mkdir(parents=True, exist_ok=True)
            (rc / name).write_text("v1\n")
        (rc / "bin/studio-checkout").write_text(CHANGING_CHECKOUT)
        subprocess.run(["git", "init", "--quiet", str(rc)], check=True)
        subprocess.run([*GIT, "-C", str(rc), "add", "-A"], check=True)
        subprocess.run([*GIT, "-C", str(rc), "commit", "--quiet", "-m", "v1"], check=True)
        result, calls = self.run_script("rc")
        self.assertEqual(result.returncode, 0, result.stderr)
        uid = os.getuid()
        self.assertEqual(calls[1:], [
            "studio-checkout rc",
            "install.sh ",
            f"launchctl print user/{uid}/com.nielsmadan.colima-watchdog",
            f"launchctl print gui/{uid}/com.nielsmadan.colima-watchdog",
            "launchctl managername",
            "sudo -n /usr/local/libexec/studio-load-agent reload com.nielsmadan.colima-watchdog",
        ])

    def deploy_fleet_with_a_changed_clock(self):
        fleet = self.opt / "fleet"
        (fleet / "launch/launchd").mkdir(parents=True)
        for name in ("clock", "other"):
            (fleet / f"launch/launchd/com.nielsmadan.{name}.plist").write_text("v1\n")
        subprocess.run(["git", "init", "--quiet", str(fleet)], check=True)
        subprocess.run([*GIT, "-C", str(fleet), "add", "-A"], check=True)
        subprocess.run([*GIT, "-C", str(fleet), "commit", "--quiet", "-m", "v1"], check=True)
        (self.opt / "rc/bin/studio-checkout").write_text(
            '#!/bin/sh\ncd "$RC_DEPLOY_ROOT/fleet" && echo v2 > launch/launchd/com.nielsmadan.clock.plist &&\n'
            "git -c user.name=t -c user.email=t@example.com commit --quiet -am v2\n")
        return self.run_script("fleet")

    def test_fleet_reloads_only_the_agent_whose_plist_changed(self):
        result, calls = self.deploy_fleet_with_a_changed_clock()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([call for call in calls if "load-agent" in call or "fleet-sync" in call], [
            "fleet-sync ",
            "sudo -n /usr/local/libexec/studio-load-agent reload com.nielsmadan.clock",
        ])

    def test_a_failed_reload_of_a_fleet_agent_names_the_command_that_repairs_it(self):
        self.env["STUDIO_TEST_RELOAD_STATUS"] = self.env["STUDIO_TEST_LOAD_STATUS"] = "1"
        result, _ = self.deploy_fleet_with_a_changed_clock()
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not reload com.nielsmadan.clock", result.stderr)
        self.assertIn("run: sudo -n /usr/local/libexec/studio-load-agent reload com.nielsmadan.clock ", result.stderr)

    def test_callboard_reloads_the_federation_worker_through_the_helper(self):
        result, calls = self.run_script("callboard", "0.4.1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[1:], [
            "studio-checkout callboard 0.4.1",
            f"launchctl print user/{os.getuid()}/com.nielsmadan.callboard-federation",
            f"launchctl print gui/{os.getuid()}/com.nielsmadan.callboard-federation",
            "launchctl managername",
            "sudo -n /usr/local/libexec/studio-load-agent reload com.nielsmadan.callboard-federation",
        ])

    def test_an_agent_in_the_user_domain_is_reloaded_there_once_it_is_gone(self):
        self.env["STUDIO_TEST_USER_DOMAIN_PRINTS"] = "3"
        self.env["RC_BOOTOUT_POLL"] = "0"
        result, calls = self.run_script("lightbooth", "abc123")
        self.assertEqual(result.returncode, 0, result.stderr)
        domain = f"user/{os.getuid()}"
        label = "com.nielsmadan.lightbooth"
        self.assertEqual(calls[2:], [
            f"launchctl print {domain}/{label}",
            f"launchctl bootout {domain}/{label}",
            *[f"launchctl print {domain}/{label}"] * 3,
            f"launchctl bootstrap {domain} {self.env['HOME']}/Library/LaunchAgents/{label}.plist",
        ])

    def test_lightbooth_restarts_its_service_through_the_helper(self):
        result, calls = self.run_script("lightbooth", "abc123")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[-1], "sudo -n /usr/local/libexec/studio-load-agent reload com.nielsmadan.lightbooth")

    def test_cadet_restarts_its_server_through_the_helper(self):
        result, calls = self.run_script("cadet", "abc123")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[-1], "sudo -n /usr/local/libexec/studio-load-agent reload com.nielsmadan.cadet-server")

    def test_a_refused_reload_loads_the_agent_again(self):
        self.env["STUDIO_TEST_RELOAD_STATUS"] = "1"
        result, calls = self.run_script("lightbooth", "abc123")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[-2:], [
            "sudo -n /usr/local/libexec/studio-load-agent reload com.nielsmadan.lightbooth",
            "sudo -n /usr/local/libexec/studio-load-agent load com.nielsmadan.lightbooth",
        ])

    def run_slimemold(self, versions, live, *args, deploys=None):
        """Runs a command with these installed versions (name: script body); returns the result, the calls and what is live."""
        tool = self.opt / "tools/slimemold"
        for name, body in versions.items():
            command = tool / name / "bin/slimemold"
            command.parent.mkdir(parents=True)
            command.write_text(f"#!/bin/sh\n{body}\n")
            command.chmod(0o755)
        if live:
            (tool / "current").symlink_to(live)
        (self.opt / "bin").mkdir()
        (self.opt / "bin/slimemold").symlink_to("../tools/slimemold/current/bin/slimemold")
        (self.opt / "rc/bin/studio-checkout").write_text(SWITCHING_CHECKOUT)
        self.env.update(STUDIO_TEST_NEXT=deploys or "", RC_START_LIMIT="1")
        result, calls = self.run_script(*args)
        checkouts = [call for call in calls if call.startswith("studio-checkout")]
        self.assertEqual([call for call in calls if call.startswith("sudo")],
                         [f"sudo -n -u deploy {self.opt}/rc/bin/{call}" for call in checkouts])
        return result, checkouts, os.readlink(tool / "current")

    def test_a_slimemold_that_starts_stays_live(self):
        result, calls, live = self.run_slimemold(
            {"0.1.0": "echo slimemold 0.1.0", "main-0123456789ab": 'echo "slimemold 0.2.0+0123456789ab"'},
            "0.1.0", "slimemold", deploys="main-0123456789ab")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual((calls, live), (["studio-checkout slimemold"], "main-0123456789ab"))

    def test_goes_back_from_a_slimemold_that_is_broken_or_another_version(self):
        for name, body, fault in (
            ("0.2.0", "echo no module >&2; exit 1", "slimemold 0.2.0 does not start (exit 1): no module"),
            ("0.2.0", "sleep 20 & wait", "slimemold 0.2.0 does not start (exit 124)"),
            ("0.2.0", "echo slimemold 0.2.1", "slimemold 0.2.0 reports 'slimemold 0.2.1'"),
            ("main-0123456789ab", "echo slimemold 0.2.0", "slimemold main-0123456789ab reports 'slimemold 0.2.0'"),
        ):
            with self.subTest(fault):
                self.setUp()
                result, calls, live = self.run_slimemold(
                    {"0.1.0": "echo slimemold 0.1.0", name: body}, "0.1.0", "slimemold", name, deploys=name)
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"studio-deploy: {fault}", result.stderr)
                self.assertEqual((calls, live),
                                 ([f"studio-checkout slimemold {name}", "studio-checkout --rollback slimemold"], "0.1.0"))

    def test_a_slimemold_that_warns_on_stderr_stays_live(self):
        self.env["LANG"] = "xx_XX.UTF-8"
        result, _, live = self.run_slimemold(
            {"0.1.0": "echo slimemold 0.1.0", "0.2.0": "echo careful >&2; echo slimemold 0.2.0"},
            "0.1.0", "slimemold", "0.2.0", deploys="0.2.0")
        self.assertEqual((result.returncode, live), (0, "0.2.0"), result.stderr)

    def test_a_broken_slimemold_is_undone_when_the_checkout_fails_after_switching(self):
        for case, body, live, code in (("broken", "exit 1", "0.1.0", 1), ("good", "echo slimemold 0.2.0", "0.2.0", 7)):
            with self.subTest(case):
                self.setUp()
                self.env["STUDIO_TEST_SWITCH_STATUS"] = "7"
                result, _, now = self.run_slimemold(
                    {"0.1.0": "echo slimemold 0.1.0", "0.2.0": body}, "0.1.0", "slimemold", "0.2.0", deploys="0.2.0")
                self.assertEqual((result.returncode, now), (code, live), result.stderr)

    def test_a_deploy_that_came_in_between_is_not_undone(self):
        switch = "ln -sfn 0.3.0 ../../current; ln -sfn 0.2.0 ../../previous"
        result, calls, live = self.run_slimemold(
            {"0.1.0": "echo slimemold 0.1.0", "0.2.0": f'cd "$(dirname "$0")"; {switch}; exit 1',
             "0.3.0": "echo slimemold 0.3.0"}, "0.1.0", "slimemold", "0.2.0", deploys="0.2.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("not going back to 0.1.0: slimemold's links are not as this deploy left them; 0.3.0 is live", result.stderr)
        self.assertEqual((calls, live), (["studio-checkout slimemold 0.2.0"], "0.3.0"))

    def test_says_when_going_back_failed_or_the_older_slimemold_is_broken_too(self):
        for locked, live, message in (("1", "0.2.0", "going back to 0.1.0 failed"),
                                      ("", "0.1.0", "slimemold 0.1.0 does not start (exit 3)")):
            with self.subTest(message):
                self.setUp()
                self.env["STUDIO_TEST_LOCKED"] = locked
                result, _, now = self.run_slimemold(
                    {"0.1.0": "exit 3", "0.2.0": "exit 1"}, "0.1.0", "slimemold", "0.2.0", deploys="0.2.0")
                self.assertEqual((result.returncode, now), (1, live))
                self.assertIn(message, result.stderr)

    def test_a_restore_does_not_start_slimemold(self):
        result, calls, _ = self.run_slimemold({"0.1.0": "exit 1"}, "0.1.0", "--restore", "slimemold", "0.2.0")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(calls, ["studio-checkout --restore slimemold 0.2.0"])

    def test_a_broken_slimemold_stays_when_there_is_nothing_to_go_back_from(self):
        for case, live, args in (("first install", None, ("slimemold", "0.2.0")),
                                 ("already live", "0.2.0", ("slimemold", "0.2.0"))):
            with self.subTest(case):
                self.setUp()
                result, calls, now = self.run_slimemold({"0.2.0": "exit 1"}, live, *args, deploys="0.2.0")
                self.assertEqual(result.returncode, 1)
                self.assertIn("it stays live", result.stderr)
                self.assertEqual((calls, now), (["studio-checkout slimemold 0.2.0"], "0.2.0"))

    def test_a_rollback_to_a_broken_slimemold_is_reported_and_not_undone(self):
        (self.opt / "tools/slimemold").mkdir(parents=True)
        (self.opt / "tools/slimemold/previous").symlink_to("0.1.0")
        result, calls, live = self.run_slimemold(
            {"0.1.0": "exit 1", "0.2.0": "echo slimemold 0.2.0"}, "0.2.0", "--rollback", "slimemold")
        self.assertEqual(result.returncode, 1)
        self.assertIn("slimemold 0.1.0 does not start", result.stderr)
        self.assertEqual((calls, live), (["studio-checkout --rollback slimemold"], "0.1.0"))

    def test_status_only_asks_the_checkout(self):
        result, calls = self.run_script("--status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[1:], ["studio-checkout --status"])


if __name__ == "__main__":
    unittest.main()
