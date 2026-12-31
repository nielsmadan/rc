import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib
import unittest


SCRIPT = Path(__file__).with_name("studio-watchdog")
FILES = SCRIPT.parent.parent / "studio" / "watchdog"
LABEL = "com.nielsmadan.watchdog"
FLEET_PROGRAM = "usr/local/libexec/slimemold/slimemold-fleet"

SUDO = """#!/bin/bash
echo "$*" >> "$STUB_LOG"
if [ "$1" = -u ]; then
  pwd >> "$STUB_DIR/folders"
  case "$3" in
    */alert) cat > "$STUB_DIR/alert"; exit "${STUB_ALERT_STATUS:-0}" ;;
    *) echo "${STUB_POLL:-healthy so far}"; exit "${STUB_POLL_STATUS:-0}" ;;
  esac
fi
case "$1" in
  install)
    shift; args=()
    while [ $# -gt 0 ]; do
      case "$1" in -o|-g) shift 2 ;; *) args+=("$1"); shift ;; esac
    done
    exec /usr/bin/install "${args[@]}" ;;
  rm) shift; exec /bin/rm "$@" ;;
  launchctl)
    case "$2" in
      print) [ -f "$STUB_DIR/loaded" ] && echo "	state = ${STUB_STATE:-running}" ;;
      bootstrap) touch "$STUB_DIR/loaded" ;;
      bootout) /bin/rm "$STUB_DIR/loaded" ;;
    esac ;;
  dscl)
    case "$3" in
      -create) touch "$STUB_DIR/user"; [ -z "$5" ] || echo "$5: ${*:6}" >> "$STUB_DIR/user" ;;
      -delete) /bin/rm "$STUB_DIR/user" ;;
    esac ;;
  dseditgroup)
    case "$4" in
      create) [ ! -e "$STUB_DIR/group" ] || exit 98; echo "PrimaryGroupID: $6" > "$STUB_DIR/group" ;;
      delete) /bin/rm "$STUB_DIR/group" ;;
    esac ;;
  *) exit 99 ;;
esac
"""

DSCL = """#!/bin/bash
case "$2 $3" in
  "-list /Users") echo "deploy 401" ;;
  "-list /Groups") echo "_other 402" ;;
  "-read /Users/_watchdog") [ -f "$STUB_DIR/user" ] || exit 56; grep "^$4: " "$STUB_DIR/user" || echo "No such key: $4" ;;
  "-read /Groups/_watchdog") [ -f "$STUB_DIR/group" ] || exit 56; cat "$STUB_DIR/group" ;;
  *) exit 99 ;;
esac
"""

CARGO = """#!/bin/bash
[ -z "$STUB_BUILD_FAILS" ] || exit 1
[ ! -e ../.cargo ] || exit 1
pwd > "$STUB_DIR/built-in"
cp source.rs "$STUB_DIR/built-from"
mkdir -p target/release
cat > target/release/watchdog <<'EOF'
#!/bin/bash
echo '{"deploy_version": "0.5.0+abc"}'
EOF
chmod 755 target/release/watchdog
echo fleet > target/release/slimemold-fleet
"""


def executable(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


class StudioWatchdogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.root = self.dir / "root"
        for name in ("etc/slimemold", "etc/sudoers.d", "Library/LaunchDaemons"):
            (self.root / name).mkdir(parents=True)
        self.rc = self.dir / "rc"
        shutil.copytree(FILES, self.rc / "studio" / "watchdog")
        (self.rc / "bin").mkdir()
        shutil.copy(SCRIPT, self.rc / "bin")
        self.source = self.dir / "slimemold"
        plist = self.source / "watchdog" / "launchd" / f"{LABEL}.plist"
        plist.parent.mkdir(parents=True)
        plist.write_text("the plist")
        self.git("init", "-q", "-b", "main")
        self.reviewed = self.commit("reviewed")
        self.pin("HEAD:watchdog")
        executable(self.dir / "bin" / "dscl", DSCL)
        executable(self.dir / "sudo", SUDO)
        executable(self.dir / "rust" / "cargo" / "bin" / "cargo", CARGO)
        self.log = self.dir / "log"
        self.log.write_text("")
        (self.dir / "tmp").mkdir()
        self.env = {
            "PATH": f"{self.dir / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(self.dir),
            "STUDIO_WATCHDOG_BUILD": str(self.dir / "tmp"),
            "STUDIO_WATCHDOG_SETTLE": "0",
            "STUDIO_WATCHDOG_ROOT": str(self.root),
            "STUDIO_WATCHDOG_SOURCE": str(self.source),
            "STUDIO_WATCHDOG_SUDO": str(self.dir / "sudo"),
            "STUDIO_WATCHDOG_RUST": str(self.dir / "rust"),
            "STUB_LOG": str(self.log),
            "STUB_DIR": str(self.dir),
        }

    def git(self, *args):
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.dir)}
        return subprocess.check_output(["git", "-C", str(self.source), *args], env=env, text=True)

    def commit(self, text):
        (self.source / "watchdog" / "source.rs").write_text(text)
        self.git("add", ".")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", text)
        return self.git("rev-parse", "HEAD").strip()

    def pin(self, tree):
        (self.rc / "studio" / "watchdog" / "source").write_text(self.git("rev-parse", tree))

    def run_watchdog(self, *args, **env):
        return subprocess.run(
            ["/bin/bash", str(self.rc / "bin" / "studio-watchdog"), *args],
            env={**self.env, **env},
            capture_output=True,
            text=True,
            timeout=60,
        )

    def installed(self):
        return {str(p.relative_to(self.root)) for p in self.root.rglob("*") if p.is_file()}

    def test_install_puts_everything_in_place_and_says_how_to_remove_it(self):
        result = self.run_watchdog("install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.installed(),
            {
                FLEET_PROGRAM,
                "usr/local/libexec/watchdog/watchdog",
                "usr/local/libexec/watchdog/alert",
                "etc/watchdog/config.toml",
                "etc/sudoers.d/watchdog",
                f"Library/LaunchDaemons/{LABEL}.plist",
            },
        )
        self.assertEqual((self.root / FLEET_PROGRAM).read_text(), "fleet\n")
        for path in self.installed():
            self.assertIn(path, result.stdout)
        self.assertIn(self.reviewed, result.stdout)
        self.assertIn("bin/studio-watchdog remove", result.stdout)
        self.assertIn("Test:", json.loads((self.dir / "alert").read_text())["message"])
        self.assertTrue((self.dir / "loaded").exists())
        self.assertEqual(list((self.dir / "tmp").iterdir()), [])

    def test_only_root_can_change_what_the_service_runs(self):
        self.run_watchdog("install")
        log = self.log.read_text()
        for mode, target in (
            ("755", FLEET_PROGRAM),
            ("755", "usr/local/libexec/watchdog/watchdog"),
            ("755", "usr/local/libexec/watchdog/alert"),
            ("644", "etc/watchdog/config.toml"),
            ("440", "etc/sudoers.d/watchdog"),
            ("644", f"Library/LaunchDaemons/{LABEL}.plist"),
        ):
            self.assertRegex(log, rf"install -o root -g wheel -m {mode} \S+ {self.root}/{target}\n")
        self.assertRegex(log, r"install -d -o root -g wheel -m 755 \S+/usr/local/libexec/slimemold\n")
        self.assertRegex(log, r"install -d -o _watchdog -g wheel -m 755 \S+/var/db/watchdog \S+/var/log/watchdog\n")

    def test_the_user_gets_an_id_no_user_or_group_has(self):
        self.run_watchdog("install")
        log = self.log.read_text()
        self.assertIn("dseditgroup -q -o create -i 403 _watchdog", log)
        self.assertIn("dscl . -create /Users/_watchdog UniqueID 403", log)
        self.assertIn("dscl . -create /Users/_watchdog UserShell /usr/bin/false", log)
        self.assertIn("dscl . -create /Users/_watchdog RealName Slime Mold watchdog", log)

    def test_only_the_reviewed_source_is_built(self):
        self.commit("not reviewed")
        result = self.run_watchdog("install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.dir / "built-from").read_text(), "reviewed")
        self.assertIn(self.reviewed, result.stdout)

    def test_a_reviewed_source_that_main_does_not_have_changes_nothing(self):
        self.git("checkout", "-q", "-b", "elsewhere")
        self.commit("only on a branch")
        self.pin("HEAD:watchdog")
        result = self.run_watchdog("install")
        self.assertEqual(result.returncode, 1)
        self.assertIn("is it merged?", result.stderr)
        self.assertEqual((self.installed(), self.log.read_text()), (set(), ""))

    def test_the_build_ignores_tmpdir_and_what_surrounds_the_watchdog(self):
        cargo = self.source / ".cargo" / "config.toml"
        cargo.parent.mkdir()
        cargo.write_text("[build]")
        self.commit("reviewed again")
        self.pin("HEAD:watchdog")
        shared = self.dir / "shared"
        shared.mkdir()
        env = {key: value for key, value in self.env.items() if key != "STUDIO_WATCHDOG_BUILD"}
        self.env = {**env, "TMPDIR": str(shared)}
        self.assertEqual(self.run_watchdog("install").returncode, 0)
        built = Path((self.dir / "built-in").read_text().strip())
        private = subprocess.check_output(["getconf", "DARWIN_USER_TEMP_DIR"], text=True).strip()
        self.assertEqual(built.parent.parent.resolve(), Path(private).resolve())
        self.assertFalse(built.exists())

    def test_a_half_made_user_is_completed(self):
        cases = (("user", ""), ("user", "UniqueID: 450\n"), ("group", "PrimaryGroupID: 450\n"))
        for name, text in cases:
            with self.subTest(name=name, text=text):
                (self.dir / name).write_text(text)
                result = self.run_watchdog("install")
                self.assertEqual(result.returncode, 0, result.stderr)
                user = (self.dir / "user").read_text()
                self.assertIn(f"UniqueID: {'450' if text else '403'}\n", user)
                self.assertIn("UserShell: /usr/bin/false\n", user)
                self.assertIn("IsHidden: 1\n", user)
                self.assertTrue((self.dir / "group").exists())
                self.assertEqual(self.run_watchdog("remove").returncode, 0)

    def test_a_watchdog_that_does_not_work_is_not_called_installed(self):
        self.run_watchdog("install")
        for env, message in (
            ({"STUB_POLL": "can't judge: cannot read the installed version: exit 1"}, "its first poll as _watchdog failed"),
            ({"STUB_POLL_STATUS": "1"}, "its first poll as _watchdog failed"),
            ({"STUB_STATE": "spawn scheduled"}, "does not stay running"),
        ):
            with self.subTest(env=env):
                result = self.run_watchdog("install", **env)
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                self.assertNotIn("installed:", result.stdout)
                self.assertTrue((self.dir / "loaded").exists())
        self.assertEqual(self.run_watchdog("install").returncode, 0)
        self.run_watchdog("install", STUB_POLL_STATUS="1")
        self.assertEqual(self.run_watchdog("remove").returncode, 0)
        self.assertEqual(self.installed(), {FLEET_PROGRAM})

    def test_other_users_run_from_a_folder_they_can_read(self):
        self.run_watchdog("install")
        self.assertEqual((self.dir / "folders").read_text(), "/\n/\n")

    def test_a_second_install_updates_and_keeps_the_user_and_the_state(self):
        self.run_watchdog("install")
        state = self.root / "var/db/watchdog/state.json"
        state.write_text("{}")
        self.log.write_text("")
        result = self.run_watchdog("install")
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.log.read_text()
        self.assertLess(log.index("launchctl bootout"), log.index("launchctl bootstrap"))
        self.assertNotIn("dseditgroup", log)
        self.assertIn("UniqueID 403", log)
        self.assertTrue(state.exists())

    def test_a_failed_build_leaves_the_machine_as_it_was(self):
        result = self.run_watchdog("install", STUB_BUILD_FAILS="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.installed(), self.log.read_text()), (set(), ""))

    def test_a_test_message_that_fails_is_reported(self):
        result = self.run_watchdog("install", STUB_ALERT_STATUS="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("could not be sent", result.stderr)

    def test_install_without_the_pause_policy_directory_stops(self):
        (self.root / "etc/slimemold").rmdir()
        result = self.run_watchdog("install")
        self.assertEqual(result.returncode, 1)
        self.assertIn("run system-install first", result.stderr)

    def test_remove_leaves_only_the_fleet_command_and_can_be_repeated(self):
        self.run_watchdog("install")
        (self.root / "var/db/watchdog/state.json").write_text("{}")
        for _ in range(2):
            result = self.run_watchdog("remove")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.installed(), {FLEET_PROGRAM})
            self.assertIn(f"left {self.root}/{FLEET_PROGRAM}", result.stdout)
            left = [name for name in ("loaded", "user", "group") if (self.dir / name).exists()]
            self.assertEqual(left, [])
        self.assertFalse((self.root / "var/db/watchdog").exists())

    def test_unknown_arguments_print_the_usage(self):
        for args in ((), ("start",), ("install", "main"), ("install", "--help"), ("remove", "x")):
            with self.subTest(args=args):
                result = self.run_watchdog(*args)
                self.assertEqual(result.returncode, 2)
                self.assertIn("usage: studio-watchdog", result.stderr)


class WatchdogFilesTests(unittest.TestCase):
    def test_the_source_is_a_full_git_tree_id(self):
        self.assertRegex((FILES / "source").read_text(), r"\A[0-9a-f]{40}\n\Z")

    def test_the_sudo_rules_allow_exactly_what_the_service_runs(self):
        subprocess.run(["/usr/sbin/visudo", "-cqf", str(FILES / "sudoers")], check=True)
        config = tomllib.loads((FILES / "config.toml").read_text())
        prefix = ["/usr/bin/sudo", "-n", "-H", "-u", "nielsmadan"]
        commands = {name: config["commands"][name] for name in ("version", "health", "selfcheck")}
        for command in commands.values():
            self.assertEqual(command[: len(prefix)], prefix)
        wanted = {" ".join(command[len(prefix) :]) for command in commands.values()}
        wanted.add("/opt/bin/stagedoor send alerts --from watchdog")
        rule = (FILES / "sudoers").read_text().split("NOPASSWD:")[1]
        self.assertEqual({part.strip() for part in rule.split(",")}, wanted)
        self.assertIn(" ".join([*prefix, "/opt/bin/stagedoor"]), (FILES / "alert").read_text())

    def run_alert(self, text, status=0):
        with tempfile.TemporaryDirectory() as temp:
            sudo = Path(temp) / "sudo"
            executable(sudo, f'#!/bin/sh\necho "$*" > {temp}/args\ncat > {temp}/text\nexit {status}\n')
            script = Path(temp) / "alert"
            executable(script, (FILES / "alert").read_text().replace("/usr/bin/sudo", str(sudo)))
            result = subprocess.run([str(script)], input=text, capture_output=True, text=True, env={})
            sent = Path(temp) / "text"
            return result.returncode, sent.read_text() if sent.exists() else None

    def test_an_alert_sends_its_message_and_nothing_else(self):
        message = 'job "clock-tick" is unhealthy; it\'s $(id) ü'
        self.assertEqual(
            self.run_alert(json.dumps({"schema_version": 1, "kind": "cant_judge", "message": message})),
            (0, message + "\n"),
        )

    def test_an_alert_that_is_not_accepted_fails(self):
        self.assertNotEqual(self.run_alert('{"message": "x"}', status=1)[0], 0)
        for text in ("", "{}", "not json", '{"message": ""}'):
            with self.subTest(text=text):
                code, sent = self.run_alert(text)
                self.assertNotEqual(code, 0)
                self.assertIsNone(sent)


if __name__ == "__main__":
    unittest.main()
