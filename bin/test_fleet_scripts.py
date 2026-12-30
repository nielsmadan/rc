import os
from pathlib import Path
import re
import tempfile
import unittest


ROOT = Path(__file__).resolve().parent.parent
FOLDERS = ("bin", "launchd", "studio")
SUFFIXES = {".plist", ".py", ".sh", ".zsh", ".js", ".ts", ".rb", ".swift"}
NAME = re.compile(r"(^|[._-])(fleet|slimemold|studio|usage)([._-]|$)")
MENTION = re.compile(rb"slimemold|fleet|spore|steward|bellhop|callboard|cadet|/opt/(bin|tools)/", re.I)

ALLOWED = {
    "bin/cadet-server-service": "Only ours: gives our Cadet server its private token.",
    "bin/fleet-service": "Only ours: starts our own services with a log in our log folder.",
    "bin/fleet-state-sync": "Only ours: commits and pushes our private state repository.",
    "bin/llm-install": "Only ours: sets up our own LLM machine.",
    "bin/studio-checkout": "Only ours for rc and ac; the definitions checkout moves under FLEET-730.",
    "bin/studio-deploy": "Only ours: deploys our tools to this Mac; the definitions part moves under FLEET-730.",
    "bin/studio-fleet": "Moves into Slime Mold under FLEET-728; only a thin command stays.",
    "bin/studio-load-agent": "Only ours: lets the shared user load this Mac's LaunchAgents.",
    "bin/studio-pf": "Only ours: this Mac's firewall rules.",
    "bin/studio-ship": "Only ours: pushes this Mac's clones, run from the MacBook.",
    "bin/studio-tool": "Only ours for the other tools; installing Slime Mold moves under FLEET-729.",
    "bin/studio-watchdog": "Only ours: installs the watchdog Slime Mold ships as a system service here.",
    "bin/system-install": "Only ours: the admin's setup of this Mac.",
    "bin/system-upgrade": "Only ours: the admin's upgrades of this Mac.",
    "bin/usage-account-refresh": "Moves to Ringleader and Slime Mold's clock under FLEET-673.",
    "launchd/com.nielsmadan.antigravity-usage.plist": "Moves to Slime Mold's clock under FLEET-673.",
    "launchd/com.nielsmadan.cadet-server.plist": "Only ours: runs our Cadet server.",
    "launchd/com.nielsmadan.callboard-federation.macbook.plist": "Only ours: links our two Macs' Callboards.",
    "launchd/com.nielsmadan.callboard-federation.plist": "Only ours: links our two Macs' Callboards.",
    "launchd/com.nielsmadan.callboard-tunnel.plist": "Only ours: the SSH tunnel between our two Macs.",
    "launchd/com.nielsmadan.codex-usage.plist": "Moves to Slime Mold's clock under FLEET-673.",
    "launchd/com.nielsmadan.fleet-state-sync.plist": "Only ours: runs bin/fleet-state-sync.",
    "launchd/com.nielsmadan.lightbooth.plist": "Only ours: runs our Lightbooth.",
    "launchd/com.nielsmadan.opencode-go-usage.plist": "Moves to Slime Mold's clock under FLEET-673.",
    "launchd/com.nielsmadan.stagedoor-relay.plist": "Only ours: runs our Stagedoor relay.",
    "launchd/com.nielsmadan.stagedoor-serve.plist": "Only ours: runs our Stagedoor.",
    "studio/callboard-federation/bellhop": "Only ours: the commands the other Mac may run here.",
    "studio/callboard-federation/callboard": "Only ours: the commands the other Mac may run here.",
    "studio/com.nielsmadan.studio-fleet-boot.plist": "Only ours: runs studio-fleet boot when this Mac starts.",
    "studio/com.nielsmadan.studio-pf.plist": "Only ours: loads this Mac's firewall rules.",
    "studio/com.nielsmadan.studio-upgrade.plist": "Only ours: runs bin/system-upgrade.",
    "studio/watchdog/alert": "Only ours: sends the watchdog's alerts to our phone.",
}


def is_program(path):
    if path.is_symlink() or path.suffix in SUFFIXES or os.access(path, os.X_OK):
        return True
    with path.open("rb") as handle:
        return handle.read(2) == b"#!"


def serves_the_fleet(path, name):
    return (name.startswith("studio/") or bool(NAME.search(path.name))
            or (path.is_file() and bool(MENTION.search(path.read_bytes()))))


def fleet_scripts(root):
    files = (path for folder in FOLDERS for path in (root / folder).rglob("*")
             if (path.is_symlink() or path.is_file()) and "__pycache__" not in path.parts)
    named = ((path, path.relative_to(root).as_posix()) for path in files)
    return {name for path, name in named
            if not name.startswith("bin/test_") and is_program(path) and serves_the_fleet(path, name)}


def problems(root, allowed):
    found = fleet_scripts(root)
    new = sorted(found - allowed.keys())
    gone = sorted(allowed.keys() - found)
    return ([f"New script for the fleet or Slime Mold: {', '.join(new)}. Read PROJECTS.md in the fleet repository "
             "(/opt/fleet/PROJECTS.md) and ask a steward which feature Slime Mold lacks before adding one here."]
            if new else []) + ([f"No longer there, take it off the list: {', '.join(gone)}"] if gone else [])


class FleetScriptsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def write(self, name, text, mode=0o644):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)

    def test_this_repository_has_only_the_listed_scripts(self):
        self.assertEqual(problems(ROOT, ALLOWED), [])

    def test_a_new_script_fails_and_says_where_to_ask(self):
        self.write("bin/fleet-helper", "#!/bin/sh\n", 0o755)
        self.write("bin/pause-agents", "#!/bin/sh\nslimemold pause\n", 0o755)
        self.write("launchd/com.example.job.plist", "<string>/opt/fleet/run</string>")
        self.write("studio/helper", "#!/bin/sh\n")
        self.write("bin/nudge", "#!/bin/sh\ncallboard dm someone hi\n", 0o755)
        self.write("bin/usage_refresh.py", "print()\n")
        (self.root / "bin/linked-usage").symlink_to("missing")
        [message] = problems(self.root, {})
        for name in ("bin/fleet-helper", "bin/pause-agents", "launchd/com.example.job.plist", "studio/helper",
                     "bin/linked-usage", "bin/nudge", "bin/usage_refresh.py", "PROJECTS.md", "ask a steward"):
            self.assertIn(name, message)

    def test_personal_scripts_settings_and_tests_need_no_entry(self):
        self.write("bin/img-sheet", "#!/bin/sh\n", 0o755)
        self.write("studio/slimemold-clock.toml", "interval = 300\n")
        self.write("bin/test_studio_fleet.py", "import unittest\n")
        self.assertEqual(problems(self.root, {}), [])

    def test_an_entry_without_its_script_fails(self):
        self.assertEqual(problems(self.root, {"bin/studio-old": "Only ours."}),
                         ["No longer there, take it off the list: bin/studio-old"])


if __name__ == "__main__":
    unittest.main()
