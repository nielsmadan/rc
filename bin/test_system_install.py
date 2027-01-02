import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("system-install")

# Logs every call; runs only `tee` (the profile write), unless STUB_TEE_FAILS is set.
SUDO = """#!/bin/sh
echo "sudo $*" >> "$STUB_LOG"
if [ "$1" = tee ] && [ -z "$STUB_TEE_FAILS" ]; then exec "$@"; fi
exit 1
"""


def brew_is_ours():
    brew = shutil.which("brew") or "/opt/homebrew/bin/brew"
    if not os.access(brew, os.X_OK):
        return False
    prefix = subprocess.run([brew, "--prefix"], capture_output=True, text=True).stdout.strip()
    return bool(prefix) and os.stat(prefix).st_uid == os.getuid()


@unittest.skipUnless(brew_is_ours(), "needs a Homebrew this user owns")
class SystemInstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.home = root / "home"
        self.home.mkdir()
        self.opt = root / "opt"
        self.opt.mkdir()
        self.profile = root / "rc-profile"
        self.log = root / "log"
        self.mise = root / "mise"
        self.upgrade_state = root / "upgrade"
        self.fleet_program = root / "slimemold-fleet"
        stubs = root / "stubs"
        stubs.mkdir()
        (stubs / "sudo").write_text(SUDO)
        (stubs / "sudo").chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": f"{stubs}:{os.environ['PATH']}",
            "HOME": str(self.home),
            "RC_DEPLOY_ROOT": str(self.opt),
            "RC_PROFILE_FILE": str(self.profile),
            "MISE_SYSTEM_DATA_DIR": str(self.mise),
            "STUDIO_UPGRADE_STATE": str(self.upgrade_state),
            "STUDIO_FLEET_PROGRAM": str(self.fleet_program),
            "STUB_LOG": str(self.log),
            "HOMEBREW_NO_AUTO_UPDATE": "1",
        }

    def run_script(self, *args):
        result = subprocess.run(
            ["/bin/bash", str(SCRIPT), *args],
            env=self.env, capture_output=True, text=True, timeout=120,
        )
        calls = self.log.read_text().splitlines() if self.log.exists() else []
        return result, calls

    def test_check_links_a_missing_zshrc_and_passes_the_profile_to_brew(self):
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"+ ln -s {self.opt}/rc/zsh/admin.zshrc {self.home}/.zshrc", result.stdout)
        self.assertIn("+ env HOMEBREW_RC_PROFILE=studio brew bundle install", result.stdout)

    def test_check_gives_deploy_the_tool_dirs_and_links_the_update_locks(self):
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ("fleet", "tools", "bin", "slimemold", "slimemold/launchd"):
            self.assertIn(f"+ sudo install -d -o deploy -g staff -m 755 {self.opt}/{name}\n", result.stdout)
        self.assertIn(f"+ sudo ln -sfn {self.opt}/rc/studio/codex-requirements.toml /etc/codex/requirements.toml",
                      result.stdout)
        self.assertIn(
            f"+ sudo ln -sfn {self.opt}/rc/studio/droid-settings.json "
            "/Library/Application\\ Support/Factory/settings.json",
            result.stdout,
        )

    def test_check_keeps_an_existing_zshrc(self):
        (self.home / ".zshrc").write_text("# admin's own\n")
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertIn(f"skip {self.home}/.zshrc (exists; move it aside", result.stdout)

    def test_check_skips_a_zshrc_already_linked(self):
        (self.home / ".zshrc").symlink_to(self.opt / "rc/zsh/admin.zshrc")
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertIn(f"skip {self.home}/.zshrc (already linked)", result.stdout)

    def test_check_gives_admin_the_system_mise_dir_and_installs_without_sudo(self):
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"+ sudo chown -R {os.environ['USER']}:staff {self.mise}", result.stdout)
        self.assertIn(
            f"+ env MISE_CARGO_HOME={self.mise}/cargo MISE_SYSTEM_PACKAGES_SUDO=false mise install --system",
            result.stdout,
        )

    def test_check_makes_agent_browser_native_binaries_executable(self):
        bin_dir = (self.mise / "installs/npm-agent-browser/0.41.2/node_modules/.mise"
                   / "agent-browser@0.41.2/node_modules/agent-browser/bin")
        bin_dir.mkdir(parents=True)
        native = bin_dir / "agent-browser-darwin-arm64"
        native.write_text("binary")
        native.chmod(0o644)
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"+ chmod 755 {native}", result.stdout)

    def test_check_compiles_the_standard_library_of_each_system_python(self):
        home = self.mise / "installs/python/3.14.7"
        (home / "bin").mkdir(parents=True)
        python = home / "bin/python3"
        python.write_text("#!/bin/sh\n")
        python.chmod(0o755)
        (self.mise / "installs/python/latest").symlink_to("3.14.7")
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            [line for line in result.stdout.splitlines() if "compileall" in line],
            [f"+ {python} -m compileall -q {home}/lib"],
        )

    def test_check_removes_group_write_from_the_system_mise_installs(self):
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        install = result.stdout.index("mise install --system")
        locked = result.stdout.index(f"+ chmod -R go-w {self.mise}/installs")
        self.assertLess(install, locked)

    def test_check_skips_a_system_mise_dir_admin_owns(self):
        (self.mise / "installs").mkdir(parents=True)
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertIn(f"skip {self.mise} (owned by {os.environ['USER']})", result.stdout)

    def test_check_installs_a_root_owned_load_agent_helper_and_its_sudoers_rule(self):
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"+ sudo install -o root -g wheel -m 755 {self.opt}/rc/bin/studio-load-agent "
            "/usr/local/libexec/studio-load-agent",
            result.stdout,
        )
        self.assertIn(
            f"NOPASSWD: {self.opt}/rc/bin/studio-checkout\n"
            "nielsmadan ALL=(root) NOPASSWD: /usr/local/libexec/studio-load-agent\n",
            result.stdout,
        )
        self.assertIn(
            'Defaults!STUDIO_RC secure_path="/usr/bin:/bin:/usr/sbin:/sbin", always_set_home\n',
            result.stdout,
        )

    def test_check_installs_a_root_owned_sshd_terminal_env_drop_in(self):
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"+ sudo install -o root -g wheel -m 644 {self.opt}/rc/studio/sshd-terminal-env.conf "
            "/etc/ssh/sshd_config.d/200-terminal-env.conf",
            result.stdout,
        )

    def test_check_installs_a_root_owned_sshd_keepalive_drop_in(self):
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"+ sudo install -o root -g wheel -m 644 {self.opt}/rc/studio/sshd-keepalive.conf "
            "/etc/ssh/sshd_config.d/210-keepalive.conf",
            result.stdout,
        )

    def test_check_installs_the_root_owned_clock_policy(self):
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"+ sudo install -o root -g wheel -m 644 {self.opt}/rc/studio/slimemold-clock.toml "
            "/etc/slimemold/clock.toml",
            result.stdout,
        )

    def test_check_installs_root_owned_callboard_federation_wrappers(self):
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        for tool in ("callboard", "bellhop"):
            self.assertIn(
                f"+ sudo install -o root -g wheel -m 755 {self.opt}/rc/studio/callboard-federation/{tool} "
                f"/usr/local/libexec/callboard-federation/{tool}",
                result.stdout,
            )

    def test_check_installs_and_loads_the_weekly_upgrade_daemon(self):
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"+ sudo install -o root -g wheel -m 755 {self.opt}/rc/bin/system-upgrade /usr/local/libexec/studio-upgrade",
            result.stdout,
        )
        self.assertIn(
            f"+ sudo install -d -o {os.environ['USER']} -g staff -m 755 {self.upgrade_state}", result.stdout
        )
        self.assertIn(
            "+ sudo launchctl bootstrap system /Library/LaunchDaemons/com.nielsmadan.studio-upgrade.plist",
            result.stdout,
        )

    def test_check_installs_and_loads_the_fseventsd_helper_and_its_daemon(self):
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"+ sudo install -o root -g wheel -m 755 {self.opt}/rc/bin/studio-fseventsd "
            "/usr/local/libexec/studio-fseventsd",
            result.stdout,
        )
        self.assertIn(
            "+ sudo launchctl bootstrap system /Library/LaunchDaemons/com.nielsmadan.studio-fseventsd.plist",
            result.stdout,
        )

    def test_check_installs_and_loads_the_pf_rules_and_their_daemon(self):
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"+ sudo install -o root -g wheel -m 755 {self.opt}/rc/bin/studio-pf /usr/local/libexec/studio-pf",
            result.stdout,
        )
        self.assertIn(
            f"+ sudo install -o root -g wheel -m 644 {self.opt}/rc/studio/pf-isolation.conf "
            "/etc/pf.anchors/com.nielsmadan.studio-isolation",
            result.stdout,
        )
        self.assertIn(
            "+ sudo launchctl bootstrap system /Library/LaunchDaemons/com.nielsmadan.studio-pf.plist",
            result.stdout,
        )

    def test_check_links_the_fleet_command_after_checking_it_and_loads_its_boot_daemon(self):
        self.fleet_program.write_text("")
        self.fleet_program.chmod(0o755)
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        steps = [
            f"+ sudo {self.fleet_program} check\n",
            f"+ sudo ln -sfn {self.fleet_program} /usr/local/bin/slimemold-fleet\n",
            f"+ sudo ln -sfn {self.fleet_program} /usr/local/bin/studio-fleet\n",
            "+ sudo launchctl bootstrap system /Library/LaunchDaemons/com.nielsmadan.studio-fleet-boot.plist\n",
        ]
        self.assertEqual([step for step in steps if step not in result.stdout], [])
        self.assertEqual(steps, sorted(steps, key=result.stdout.index))

    def test_check_keeps_the_fleet_command_while_its_program_is_missing(self):
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"skip studio-fleet ({self.fleet_program} is missing)", result.stdout)
        self.assertIn(f"run {self.opt}/rc/bin/studio-watchdog install, then this again", result.stdout)
        self.assertNotIn("/usr/local/bin/studio-fleet\n", result.stdout)
        self.assertNotIn("com.nielsmadan.studio-fleet-boot", result.stdout)

    def test_a_fleet_program_that_fails_its_check_is_not_linked(self):
        self.fleet_program.write_text("")
        self.fleet_program.chmod(0o755)
        names = ("run", "sudo_link", "sudo_install", "load_daemon", "install_fleet_daemon")
        functions = "".join(
            re.search(rf"^{name}\(\) {{\n.*?^}}\n", SCRIPT.read_text(), re.M | re.S)[0] for name in names)
        settings = "".join(re.findall(r"^FLEET_\w+=.*\n", SCRIPT.read_text(), re.M))
        result = subprocess.run(
            ["/bin/bash", "-uc", f"CHECK=0 FAILURES=() DEPLOYED_RC={self.opt}/rc\n{settings}{functions}"
             "install_fleet_daemon\necho \"${FAILURES[@]}\""],
            env=self.env, capture_output=True, text=True, timeout=60,
        )
        check = f"sudo {self.fleet_program} check"
        self.assertEqual(self.log.read_text().splitlines(), [check], result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], check)

    def test_check_installs_the_resource_cleanup_grant(self):
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"+ sudo install -o root -g wheel -m 644 {self.opt}/rc/studio/slimemold-resource-cleanup.toml"
            " /etc/slimemold/resource-cleanup.toml",
            result.stdout,
        )

    def test_check_installs_the_restart_grant(self):
        result, _ = self.run_script("--check", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            f"+ sudo install -o root -g wheel -m 644 {self.opt}/rc/studio/slimemold-restart.toml"
            " /etc/slimemold/restart.toml",
            result.stdout,
        )

    def test_check_upgrade_runs_system_upgrade_after_the_mise_install(self):
        result, _ = self.run_script("--check", "--upgrade", "--profile", "studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        upgrade = (f"+ env STUDIO_UPGRADE_LOCKED=1 STUDIO_UPGRADE_STATE={self.upgrade_state} "
                   f"{self.opt}/rc/bin/system-upgrade")
        self.assertIn(upgrade, result.stdout)
        self.assertLess(result.stdout.index("mise install --system"), result.stdout.index(upgrade))

    def test_a_failed_profile_write_stops_before_anything_else(self):
        self.env["STUB_TEE_FAILS"] = "1"
        result, calls = self.run_script("--profile", "studio")
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"could not write studio to {self.profile}", result.stderr)
        self.assertEqual(calls, [f"sudo tee {self.profile}"])

    def test_a_failed_step_stops_the_steps_after_it(self):
        result, calls = self.run_script("--profile", "studio")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.profile.read_text(), "studio\n")
        self.assertIn("system-install: stopped before the", result.stderr)
        self.assertEqual(len(calls), 2, calls)


if __name__ == "__main__":
    unittest.main()
