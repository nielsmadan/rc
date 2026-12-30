import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("studio-checkout")


def git(*args, cwd=None):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"},
    ).stdout.strip()


class StudioCheckoutTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.opt = root / "opt"
        (self.opt / "ac").mkdir(parents=True)
        (self.opt / "rc").mkdir(parents=True)
        origins = self.origins = root / "origins"
        work = self.work = root / "work"
        git("init", "--quiet", "--bare", "--initial-branch=main", str(origins / "agentic-coding.git"))
        git("clone", "--quiet", str(origins / "agentic-coding.git"), str(work))
        git("config", "user.email", "t@example.com", cwd=work)
        git("config", "user.name", "t", cwd=work)
        self.main = []
        for n in range(2):
            (work / "file").write_text(f"{n}\n")
            git("add", "file", cwd=work)
            git("commit", "--quiet", "-m", f"main {n}", cwd=work)
            self.main.append(git("rev-parse", "HEAD", cwd=work))
        git("push", "--quiet", "origin", "main", cwd=work)
        git("checkout", "--quiet", "-b", "side", cwd=work)
        (work / "file").write_text("side\n")
        git("commit", "--quiet", "-am", "side", cwd=work)
        self.side = git("rev-parse", "HEAD", cwd=work)
        git("push", "--quiet", "origin", "side", cwd=work)
        self.script = SCRIPT
        self.env = {
            **os.environ,
            "RC_DEPLOY_ROOT": str(self.opt),
            "STUDIO_DEPLOY_ORIGIN_BASE": f"file://{origins}",
        }

    def make_rc_origin(self, prepare_exit=0, pinned=True):
        git("init", "--quiet", "--bare", "--initial-branch=master", str(self.origins / "rc.git"))
        work = Path(self.temp.name) / "rc-work"
        git("clone", "--quiet", str(self.origins / "rc.git"), str(work))
        git("config", "user.email", "t@example.com", cwd=work)
        git("config", "user.name", "t", cwd=work)
        (work / "bin").mkdir()
        (work / "bin/studio-tool").write_text('#!/bin/sh\necho "studio-tool $*"\nexit PREPARE\n'.replace("PREPARE", str(prepare_exit)))
        (work / "bin/studio-tool").chmod(0o755)
        if pinned:
            (work / "studio").mkdir()
            (work / "studio/slimemold-installer").write_text("0" * 40 + "\n")
        git("add", "-A", cwd=work)
        git("commit", "--quiet", "-m", "master", cwd=work)
        master = git("rev-parse", "HEAD", cwd=work)
        git("push", "--quiet", "origin", "master", cwd=work)
        git("checkout", "--quiet", "-b", "main", cwd=work)
        git("commit", "--quiet", "--allow-empty", "-m", "main", cwd=work)
        main = git("rev-parse", "HEAD", cwd=work)
        git("push", "--quiet", "origin", "main", cwd=work)
        return master, main

    def make_clock(self, writer='echo "$*" > "${12}"'):
        for folder in ("fleet/launch/launchd", "slimemold/launchd", "bin"):
            (self.opt / folder).mkdir(parents=True)
        (self.opt / "fleet/launch/clock-service.toml").touch()
        program = self.opt / "bin/slimemold"
        program.write_text(f"#!/bin/sh\n{writer}\n")
        program.chmod(0o755)
        return self.opt / "slimemold/launchd/com.nielsmadan.slimemold-tick.plist"

    def test_the_clock_entry_is_written_from_fixed_paths(self):
        entry = self.make_clock()
        result = self.run_script("--clock-entry")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(entry.read_text().split(), [
            "clock", "plist", "--config", f"{self.opt}/fleet/launch/clock-service.toml",
            "--home", "/Users/nielsmadan", "--program", f"{self.opt}/bin/slimemold",
            "--label", "com.nielsmadan.slimemold-tick", "--out", str(entry)])

    def test_the_clock_entry_takes_nothing_from_the_caller(self):
        entry = self.make_clock()
        self.assertEqual(self.run_script("--clock-entry", "other").returncode, 2)
        self.assertFalse(entry.exists())

    def test_a_clock_entry_in_the_fleet_checkout_removes_the_written_one(self):
        entry = self.make_clock()
        entry.write_text("old\n")
        (self.opt / "fleet/launch/launchd" / entry.name).touch()
        result = self.run_script("--clock-entry")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(entry.exists())

    def test_a_refused_clock_entry_fails_and_keeps_the_one_before(self):
        entry = self.make_clock("exit 1")
        entry.write_text("old\n")
        result = self.run_script("--clock-entry")
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"could not write {entry}", result.stderr)
        self.assertEqual(entry.read_text(), "old\n")

    def test_a_refused_first_clock_entry_names_the_way_back(self):
        self.make_clock("exit 1")
        result = self.run_script("--clock-entry")
        self.assertEqual(result.returncode, 1)
        self.assertIn("run studio-deploy --rollback fleet", result.stderr)

    def run_script(self, *args):
        return subprocess.run(
            ["/bin/bash", str(self.script), *args],
            env=self.env, capture_output=True, text=True, timeout=30,
        )

    def head(self):
        return git("rev-parse", "HEAD", cwd=self.opt / "ac")

    def test_deploys_origin_main_by_default(self):
        result = self.run_script("ac")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.head(), self.main[1])
        self.assertEqual((self.opt / "ac" / "file").read_text(), "1\n")
        self.assertEqual(result.stderr, "")

    def test_rollback_returns_to_the_replaced_commit(self):
        self.run_script("ac", self.main[0])
        self.run_script("ac")
        result = self.run_script("--rollback", "ac")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.head(), self.main[0])

    def test_refuses_a_commit_from_another_branch(self):
        self.run_script("ac")
        result = self.run_script("ac", self.side)
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"no commit '{self.side}'", result.stderr)
        self.assertEqual(self.head(), self.main[1])

    def test_refuses_a_fetched_commit_that_main_no_longer_contains(self):
        self.run_script("ac")
        git("push", "--quiet", "--force", "origin", f"{self.main[0]}:main", cwd=self.work)
        result = self.run_script("ac", self.main[1])
        self.assertEqual(result.returncode, 1)
        self.assertIn("is not on origin/main", result.stderr)

    def test_deploys_rc_from_its_master_branch(self):
        master, main = self.make_rc_origin()
        result = self.run_script("rc")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.opt / "rc"), master)
        self.assertIn("studio-tool prepare\n", result.stdout)
        self.assertEqual(result.stderr, "")
        refused = self.run_script("rc", main)
        self.assertEqual(refused.returncode, 1)
        self.assertIn(f"no commit '{main}'", refused.stderr)

    def test_an_rc_deploy_succeeds_when_the_slimemold_installer_cannot_be_unpacked(self):
        master, _ = self.make_rc_origin(prepare_exit=1)
        result = self.run_script("rc")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.opt / "rc"), master)
        self.assertIn("the next slimemold deploy tries again", result.stderr)

    def test_an_rc_deploy_from_before_the_installer_pin_prepares_nothing(self):
        self.make_rc_origin(prepare_exit=1, pinned=False)
        result = self.run_script("rc")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertNotIn("studio-tool", result.stdout)

    def test_runs_no_command_from_the_callers_path(self):
        stubs = Path(self.temp.name) / "stubs"
        stubs.mkdir()
        ran = stubs / "ran"
        (stubs / "git").write_text(f'#!/bin/sh\ntouch "{ran}"\n')
        (stubs / "git").chmod(0o755)
        self.env["PATH"] = f"{stubs}:{self.env['PATH']}"
        result = self.run_script("ac")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.head(), self.main[1])
        self.assertFalse(ran.exists())

    def test_ignores_git_attributes_in_the_callers_home(self):
        home = Path(self.temp.name) / "home"
        (home / ".config/git").mkdir(parents=True)
        (home / ".config/git/attributes").write_text("* working-tree-encoding=UTF-16\n")
        self.env["HOME"] = str(home)
        self.env.pop("XDG_CONFIG_HOME", None)
        result = self.run_script("ac")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.opt / "ac" / "file").read_bytes(), b"1\n")

    def use_fleet_origin(self):
        (self.opt / "fleet").mkdir()
        root = Path(self.temp.name)
        self.key, self.ssh_log = root / "key", root / "ssh.log"
        ssh = root / "stubs/ssh"
        ssh.parent.mkdir()
        ssh.write_text(f"""#!/bin/sh
printf '%s\\n' "$@" > "{self.ssh_log}"
for command; do :; done
exec sh -c "$command"
""")
        ssh.chmod(0o755)
        path = "PATH=/usr/bin:"
        text = SCRIPT.read_text()
        self.assertEqual(text.count(path), 1)
        self.script = root / "rc/bin/studio-checkout"
        self.script.parent.mkdir(parents=True)
        self.script.write_text(text.replace(path, f"PATH={ssh.parent}:/usr/bin:"))
        shutil.copytree(SCRIPT.parents[1] / "studio", root / "rc/studio")
        self.env.update({
            "STUDIO_DEPLOY_FLEET_ORIGIN": f"git@github.com:{self.origins}/agentic-coding.git",
            "STUDIO_DEPLOY_FLEET_KEY": str(self.key),
        })

    def test_fetches_fleet_with_only_its_own_key_and_the_pinned_host_key(self):
        self.use_fleet_origin()
        self.key.write_text("key\n")
        result = self.run_script("fleet")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.opt / "fleet"), self.main[1])
        used = self.ssh_log.read_text().splitlines()
        self.assertEqual(used[used.index("-F") + 1], "/dev/null")
        self.assertEqual(used[used.index("-i") + 1], str(self.key))
        self.assertLessEqual({"IdentitiesOnly=yes", "IdentityAgent=none", "StrictHostKeyChecking=yes"}, set(used))
        [hosts] = [a.split("=", 1)[1] for a in used if a.startswith("UserKnownHostsFile=")]
        self.assertRegex(Path(hosts).read_text(), r"\Agithub\.com ssh-ed25519 \S+\n\Z")

    def test_refuses_fleet_without_a_key_and_a_commit_not_on_its_main(self):
        self.use_fleet_origin()
        missing = self.run_script("fleet")
        self.assertEqual(missing.returncode, 1)
        self.assertIn(f"no readable key at {self.key}", missing.stderr)
        self.assertFalse(self.ssh_log.exists())
        self.key.write_text("key\n")
        refused = self.run_script("fleet", self.side)
        self.assertEqual(refused.returncode, 1)
        self.assertIn(f"no commit '{self.side}'", refused.stderr)

    def test_ac_is_fetched_without_ssh(self):
        self.use_fleet_origin()
        self.assertEqual(self.run_script("ac").returncode, 0)
        self.assertFalse(self.ssh_log.exists())

    def test_refuses_option_like_refs_and_unknown_repos(self):
        self.assertIn("invalid ref", self.run_script("ac", "--upload-pack=x").stderr)
        self.assertIn("unknown repo or tool 'notes'", self.run_script("notes", "1.2.3").stderr)

    def test_hands_tools_to_studio_tool(self):
        self.assertIn("'latest' is not an exact version", self.run_script("claude", "latest").stderr)
        self.assertIn("claude is not deployed", self.run_script("--rollback", "claude").stderr)

    def test_hands_restores_and_pins_to_studio_tool(self):
        self.assertIn("admin creates them with bin/system-install",
                      self.run_script("--restore", "slimemold", "abc1234").stderr)
        self.assertIn("'latest' is not an exact version",
                      self.run_script("claude", "latest", "--keep=2.1.0").stderr)

    def test_hands_pins_on_with_every_change_of_a_tool(self):
        self.script = Path(self.temp.name) / "studio-checkout"
        shutil.copy(SCRIPT, self.script)
        self.script.with_name("studio-tool").write_text('#!/bin/sh\necho "$@"\n')
        self.script.with_name("studio-tool").chmod(0o755)
        for args, handed in ((("slimemold", "0.2.0"), "install slimemold 0.2.0"),
                             (("--restore", "slimemold", "0.2.0"), "restore slimemold 0.2.0"),
                             (("--rollback", "slimemold"), "rollback slimemold")):
            with self.subTest(args):
                self.assertEqual(self.run_script(*args, "--keep=0.1.0").stdout, f"{handed} --keep=0.1.0\n")

    def test_refuses_a_malformed_pin_or_restoring_a_repo(self):
        for args in (("claude", "2.1.0", "--keep=../x"), ("--restore", "ac", "abc1234")):
            with self.subTest(args=args):
                result = self.run_script(*args)
                self.assertEqual(result.returncode, 2)
                self.assertIn("usage: studio-checkout", result.stderr)

    def test_hands_slimemold_and_lightbooth_without_a_version_to_studio_tool(self):
        self.assertIn("or studio-deploy <tool built from main> [<commit>]", self.run_script("claude").stderr)
        for tool in ("slimemold", "lightbooth"):
            with self.subTest(tool):
                self.assertIn("admin creates them with bin/system-install", self.run_script(tool).stderr)

    def test_status_lists_the_repos_then_the_tools(self):
        self.run_script("ac")
        result = self.run_script("--status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "rc: not deployed", "ac: " + git("log", "-1", "--format=%h %s", cwd=self.opt / "ac"),
            "fleet: not deployed",
            *(f"{tool}: not deployed"
              for tool in ("loadout", "pratfall", "bellhop", "callboard", "slimemold", "ringleader",
                           "hooklinesinker", "claude", "codex", "pi", "droid", "opencode", "devin", "antigravity",
                       "stagedoor", "lightbooth", "curtaincall", "slimetrail", "cadet")),
        ])

    def test_removes_untracked_files_on_deploy(self):
        self.run_script("ac", self.main[0])
        (self.opt / "ac" / "stray").write_text("x")
        self.run_script("ac")
        self.assertEqual(sorted(p.name for p in (self.opt / "ac").iterdir()), [".git", "file"])


if __name__ == "__main__":
    unittest.main()
