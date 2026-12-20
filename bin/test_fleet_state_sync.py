import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "fleet-state-sync"


def git(*args, cwd=None, env=None):
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


class FleetStateSyncTests(unittest.TestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.remote = temp / "remote.git"
        self.work = temp / "state"
        self.gitdir = temp / "state.git"
        config = temp / "gitconfig"
        config.write_text("[user]\n\tname = dev\n\temail = dev@example.com\n[init]\n\tdefaultBranch = main\n")
        self.env = {"PATH": os.environ["PATH"], "HOME": str(temp), "GIT_CONFIG_GLOBAL": str(config),
                    "GIT_CONFIG_NOSYSTEM": "1"}
        git("init", "--quiet", "--bare", str(self.remote), env=self.env)
        self.work.mkdir()
        self.repo = {**self.env, "GIT_DIR": str(self.gitdir), "GIT_WORK_TREE": str(self.work)}
        git("init", "--quiet", env=self.repo)
        for path in ("README.md", "backlog.md", "stewards/enki/memory.md", "stewards/brigid/state/current.md",
                     "incidents/old.md"):
            self.write(path, "first\n")
        git("add", "-A", env=self.repo, cwd=self.work)
        git("commit", "--quiet", "-m", "Start", env=self.repo, cwd=self.work)
        git("remote", "add", "origin", str(self.remote), env=self.repo, cwd=self.work)
        git("push", "--quiet", "-u", "origin", "main", env=self.repo, cwd=self.work)
        self.config = config

    def write(self, path, text):
        target = self.work / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def run_sync(self, refresh=None):
        env = {**self.env, "FLEET_STATE_DIR": str(self.work), "FLEET_STATE_GIT": str(self.gitdir),
               "FLEET_STATE_GITCONFIG": str(self.config), **({"FLEET_STATE_REFRESH": str(refresh)} if refresh else {})}
        return subprocess.run(["/bin/bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=30)

    def pushed(self):
        return git("--git-dir", str(self.remote), "log", "--format=%s", "main", env=self.env).splitlines()

    def files_of(self, message):
        log = git("--git-dir", str(self.remote), "log", "--format=%x00%s", "--name-only", "main", env=self.env)
        return sorted(
            name
            for block in log.split("\x00")[1:]
            for subject, *names in [block.strip().splitlines()]
            if subject == message
            for name in names
            if name
        )

    def test_commits_in_groups_and_pushes(self):
        self.write("stewards/enki/memory.md", "second\n")
        self.write("stewards/brigid/state/current.md", "second\n")
        self.write("proposals/2026-12-12-plan-abc.md", "new\n")
        self.write("deploys/2026-12-12-x-abc.md", "new\n")
        self.write("incidents/2026-12-12-oops-abc.md", "new\n")
        self.write("incidents/old.md", "changed\n")
        self.write("backlog.md", "second\n")
        self.write("README.md", "second\n")
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(self.pushed()), sorted([
            "Start", "Save memory and state", "Save memory and state", "Add a record", "Add a record",
            "Add an incident", "Update an incident", "Update the backlog", "Update the state directory",
        ]))
        self.assertEqual(self.files_of("Save memory and state"),
                         ["stewards/brigid/state/current.md", "stewards/enki/memory.md"])
        self.assertEqual(git("status", "--porcelain", env=self.repo, cwd=self.work), "")
        self.assertIn("pushed 8 commit(s)", result.stdout)

    def test_commits_task_files_with_the_backlog(self):
        self.write("backlog.md", "generated\n")
        self.write("tasks/project.toml", "[workflow]\n")
        self.write("tasks/fleet-1-first.md", "---\nstate: inbox\n---\n")
        self.write("tasks/fleet-2-second.md.tmp", "half written\n")
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pushed(), ["Update the backlog", "Start"])
        self.assertEqual(self.files_of("Update the backlog"),
                         ["backlog.md", "tasks/fleet-1-first.md", "tasks/project.toml"])
        self.assertEqual(git("status", "--porcelain", "--untracked-files=all", env=self.repo, cwd=self.work),
                         "?? tasks/fleet-2-second.md.tmp")

    def refresh_script(self, body):
        script = self.work.parent / "refresh"
        script.write_text("#!/bin/bash\n" + body)
        script.chmod(0o755)
        return script

    def test_regenerates_the_view_with_changed_task_files(self):
        self.write("tasks/fleet-1-first.md", "---\nstate: doing\n---\n")
        result = self.run_sync(self.refresh_script('ls "$1" > "$2"\n'))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.files_of("Update the backlog"), ["backlog.md", "tasks/fleet-1-first.md"])
        self.assertEqual((self.work / "backlog.md").read_text(), "fleet-1-first.md\n")

    def test_commits_task_files_when_the_refresh_fails(self):
        self.write("tasks/fleet-1-first.md", "---\nstate: doing\n---\n")
        result = self.run_sync(self.refresh_script("exit 1\n"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.files_of("Update the backlog"), ["tasks/fleet-1-first.md"])
        self.assertIn("backlog refresh failed", result.stderr)

    def test_does_nothing_when_nothing_changed(self):
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(self.pushed(), ["Start"])

    def test_pushes_commits_made_by_hand(self):
        self.write("backlog.md", "by hand\n")
        git("commit", "--quiet", "-am", "Move an item", env=self.repo, cwd=self.work)
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pushed(), ["Move an item", "Start"])


if __name__ == "__main__":
    unittest.main()
