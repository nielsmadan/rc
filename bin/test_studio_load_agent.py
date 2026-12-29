import getpass
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("studio-load-agent")
LABEL = "com.nielsmadan.colima-watchdog"

LAUNCHCTL = """#!/bin/sh
echo "launchctl $*" >> "$STUB_LOG"
if [ "$1" = print ]; then
  [ -n "$STUB_LOADED" ] || exit 1
  printf '\tstate = running\n\n\texit timeout = %s\n' "${STUB_EXIT_TIMEOUT:-5}"
  [ -z "$STUB_GONE_AFTER" ] && exit 0
  [ "$(grep -c "^launchctl print" "$STUB_LOG")" -le "$STUB_GONE_AFTER" ]; exit
fi
[ "$1" = bootout ] && exit "${STUB_BOOTOUT_STATUS:-0}"
exit "${STUB_STATUS:-0}"
"""


class StudioLoadAgentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.plists = root / "launchd"
        self.plists.mkdir(mode=0o755)
        self.fleet_plists = root / "fleet-launchd"
        self.fleet_plists.mkdir(mode=0o755)
        self.slimemold_plists = root / "slimemold-launchd"
        self.slimemold_plists.mkdir(mode=0o755)
        self.plist = self.plists / f"{LABEL}.plist"
        self.plist.write_text("<plist/>\n")
        self.plist.chmod(0o644)
        self.log = root / "log"
        launchctl = root / "launchctl"
        launchctl.write_text(LAUNCHCTL)
        launchctl.chmod(0o755)
        self.uid = str(os.getuid())
        self.helper = root / "studio-load-agent"
        self.write_helper(trusted=f"root {getpass.getuser()}", launchctl=launchctl)
        self.env = {"PATH": "/usr/bin:/bin", "SUDO_UID": self.uid, "STUB_LOG": str(self.log)}

    def write_helper(self, trusted, launchctl):
        text = SCRIPT.read_text()
        for old, new in [
            ('PLIST_DIRS="/opt/rc/launchd /opt/fleet/launch/launchd /opt/slimemold/launchd"',
             f'PLIST_DIRS="{self.plists} {self.fleet_plists} {self.slimemold_plists}"'),
            ('TRUSTED_OWNERS="root deploy"', f'TRUSTED_OWNERS="{trusted}"'),
            ("LAUNCHCTL=/bin/launchctl", f"LAUNCHCTL={launchctl}"),
            ("REQUIRED_EUID=0", f"REQUIRED_EUID={os.getuid()}"),
            ("BOOTOUT_POLL=0.5", "BOOTOUT_POLL=0"),
            ("BOOTOUT_MARGIN=10", "BOOTOUT_MARGIN=1"),
        ]:
            self.assertEqual(text.count(old), 1, old)
            text = text.replace(old, new)
        self.helper.write_text(text)
        self.helper.chmod(0o755)

    def run_helper(self, *args):
        result = subprocess.run(
            ["/bin/bash", str(self.helper), *args],
            env=self.env, capture_output=True, text=True, timeout=15,
        )
        calls = self.log.read_text().splitlines() if self.log.exists() else []
        return result, calls

    def test_load_bootstraps_the_fixed_plist_into_the_callers_gui_domain(self):
        result, calls = self.run_helper("load", LABEL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [
            f"launchctl print gui/{self.uid}/{LABEL}",
            f"launchctl bootstrap gui/{self.uid} {self.plist}",
        ])

    def test_load_leaves_a_loaded_agent_alone(self):
        self.env["STUB_LOADED"] = "1"
        result, calls = self.run_helper("load", LABEL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already loaded", result.stdout)
        self.assertEqual(calls, [f"launchctl print gui/{self.uid}/{LABEL}"])

    def test_reload_bootstraps_only_once_the_bootout_has_finished(self):
        self.env["STUB_LOADED"] = "1"
        self.env["STUB_GONE_AFTER"] = "3"
        result, calls = self.run_helper("reload", LABEL)
        self.assertEqual(result.returncode, 0, result.stderr)
        printed = f"launchctl print gui/{self.uid}/{LABEL}"
        self.assertEqual(calls, [
            printed, printed,
            f"launchctl bootout gui/{self.uid}/{LABEL}",
            printed, printed, printed,
            f"launchctl bootstrap gui/{self.uid} {self.plist}",
        ])

    def test_reload_waits_as_long_as_the_service_may_take_to_stop(self):
        self.env.update(STUB_LOADED="1", STUB_GONE_AFTER="50", STUB_EXIT_TIMEOUT="30")
        result, calls = self.run_helper("reload", LABEL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[-1], f"launchctl bootstrap gui/{self.uid} {self.plist}")

    def test_reload_waits_when_the_bootout_is_still_in_progress(self):
        self.env.update(STUB_LOADED="1", STUB_GONE_AFTER="4", STUB_BOOTOUT_STATUS="36")
        result, calls = self.run_helper("reload", LABEL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[-1], f"launchctl bootstrap gui/{self.uid} {self.plist}")

    def test_reload_stops_when_the_bootout_fails(self):
        self.env.update(STUB_LOADED="1", STUB_BOOTOUT_STATUS="5")
        result, calls = self.run_helper("reload", LABEL)
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not boot out", result.stderr)
        self.assertEqual(calls[-1], f"launchctl bootout gui/{self.uid}/{LABEL}")

    def test_reload_gives_up_when_the_agent_never_unloads(self):
        self.env["STUB_LOADED"] = "1"
        result, calls = self.run_helper("reload", LABEL)
        self.assertEqual(result.returncode, 1)
        self.assertIn("still loaded after the bootout", result.stderr)
        self.assertEqual(calls[-1], f"launchctl print gui/{self.uid}/{LABEL}")

    def test_loads_the_slimemold_clock(self):
        label = "com.nielsmadan.slimemold-tick"
        plist = self.plists / f"{label}.plist"
        plist.write_text("<plist/>\n")
        plist.chmod(0o644)
        result, calls = self.run_helper("load", label)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [
            f"launchctl print gui/{self.uid}/{label}",
            f"launchctl bootstrap gui/{self.uid} {plist}",
        ])

    def test_loads_the_fleet_services(self):
        for label in ("com.nielsmadan.lightbooth", "com.nielsmadan.stagedoor-serve", "com.nielsmadan.stagedoor-relay"):
            with self.subTest(label):
                plist = self.plists / f"{label}.plist"
                plist.write_text("<plist/>\n")
                plist.chmod(0o644)
                result, calls = self.run_helper("load", label)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(calls[-1], f"launchctl bootstrap gui/{self.uid} {plist}")

    def test_loads_an_agent_that_the_fleet_repo_ships(self):
        plist = self.fleet_plists / self.plist.name
        self.plist.rename(plist)
        result, calls = self.run_helper("load", LABEL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[-1], f"launchctl bootstrap gui/{self.uid} {plist}")

    def test_loads_an_agent_that_slimemold_generated(self):
        plist = self.slimemold_plists / self.plist.name
        self.plist.rename(plist)
        result, calls = self.run_helper("reload", LABEL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[-1], f"launchctl bootstrap gui/{self.uid} {plist}")

    def test_refuses_an_agent_that_is_both_shipped_and_generated(self):
        self.plist.rename(self.fleet_plists / self.plist.name)
        (self.slimemold_plists / self.plist.name).write_text("<plist/>\n")
        self.assert_refused(["reload", LABEL], 1, "is in both")

    def test_works_when_the_fleet_repo_ships_no_agents(self):
        self.fleet_plists.rmdir()
        result, calls = self.run_helper("load", LABEL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[-1], f"launchctl bootstrap gui/{self.uid} {self.plist}")

    def test_unloads_an_agent_whose_plist_is_gone(self):
        self.plist.unlink()
        self.env.update(STUB_LOADED="1", STUB_GONE_AFTER="3")
        result, calls = self.run_helper("unload", LABEL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([call for call in calls if " print " not in call],
                         [f"launchctl bootout gui/{self.uid}/{LABEL}"])

    def test_unload_refuses_a_label_outside_the_namespace(self):
        self.assert_refused(["unload", "com.example.other"], 2, "usage:")

    def test_a_failed_bootstrap_exits_1(self):
        self.env["STUB_STATUS"] = "5"
        result, _ = self.run_helper("load", LABEL)
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not bootstrap", result.stderr)

    def assert_refused(self, args, status, message):
        result, calls = self.run_helper(*args)
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertIn(message, result.stderr)
        self.assertEqual(calls, [])

    def test_refuses_a_label_outside_rcs_namespace(self):
        self.assert_refused(["load", "com.example.evil"], 2, "usage:")

    def test_refuses_a_label_that_could_leave_the_plist_dir(self):
        self.assert_refused(["load", "com.nielsmadan.../evil"], 2, "usage:")

    def test_refuses_an_rc_label_without_a_plist(self):
        result, calls = self.run_helper("load", "com.nielsmadan.not-shipped")
        self.assertEqual(result.returncode, 1)
        self.assertIn("is missing", result.stderr)
        self.assertEqual(calls, [])

    def test_refuses_an_agent_that_both_repos_ship(self):
        (self.fleet_plists / self.plist.name).write_text("<plist/>\n")
        for action in ("load", "reload"):
            with self.subTest(action):
                self.assert_refused([action, LABEL], 1, "is in both")

    def test_refuses_a_fleet_plist_others_can_write(self):
        plist = self.fleet_plists / self.plist.name
        self.plist.rename(plist)
        plist.chmod(0o646)
        self.assert_refused(["load", LABEL], 1, "writable by group or others (646)")

    def test_refuses_a_fleet_plist_dir_the_group_can_write(self):
        self.plist.rename(self.fleet_plists / self.plist.name)
        self.fleet_plists.chmod(0o775)
        self.assert_refused(["load", LABEL], 1, "writable by group or others (775)")

    def test_refuses_a_path_given_as_the_label(self):
        self.assert_refused(["load", str(self.plist)], 2, "usage:")

    def test_refuses_an_unknown_action(self):
        self.assert_refused(["bootstrap", LABEL], 2, "usage:")

    def test_refuses_a_missing_sudo_uid(self):
        del self.env["SUDO_UID"]
        self.assert_refused(["load", LABEL], 1, "SUDO_UID is not a uid")

    def test_refuses_a_sudo_uid_that_is_not_a_number(self):
        self.env["SUDO_UID"] = "501; id"
        self.assert_refused(["load", LABEL], 1, "SUDO_UID is not a uid")

    def test_refuses_root(self):
        self.env["SUDO_UID"] = "0"
        self.assert_refused(["load", LABEL], 1, "root has no agents")

    def test_refuses_a_uid_with_no_user(self):
        self.env["SUDO_UID"] = "4242424"
        self.assert_refused(["load", LABEL], 1, "no user with uid 4242424")

    def test_refuses_a_plist_others_can_write(self):
        self.plist.chmod(0o646)
        self.assert_refused(["load", LABEL], 1, "writable by group or others (646)")

    def test_refuses_a_plist_dir_the_group_can_write(self):
        self.plists.chmod(0o775)
        self.assert_refused(["load", LABEL], 1, "writable by group or others (775)")

    def test_refuses_a_symlinked_plist(self):
        real = self.plists / "real.plist"
        self.plist.rename(real)
        self.plist.symlink_to(real)
        self.assert_refused(["load", LABEL], 1, "is a symlink")

    def test_refuses_a_symlink_to_a_plist_that_is_gone(self):
        self.plist.unlink()
        self.plist.symlink_to(self.plists / "gone.plist")
        self.assert_refused(["load", LABEL], 1, "is a symlink")

    def test_refuses_a_plist_owned_by_someone_untrusted(self):
        self.write_helper(trusted="root deploy", launchctl=self.helper.parent / "launchctl")
        self.assert_refused(["load", LABEL], 1, f"belongs to {getpass.getuser()}")

    def test_refuses_to_run_without_root(self):
        text = self.helper.read_text().replace(f"REQUIRED_EUID={os.getuid()}", "REQUIRED_EUID=0")
        self.helper.write_text(text)
        self.assert_refused(["load", LABEL], 1, "run it through sudo")


if __name__ == "__main__":
    unittest.main()
