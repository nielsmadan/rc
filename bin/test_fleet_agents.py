from pathlib import Path
import re
import subprocess
import tempfile
import unittest


INSTALL = Path(__file__).resolve().parent.parent / "install.sh"
NAME = "com.nielsmadan.clock.plist"


class FleetAgentsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.agents = root / "fleet/launch/launchd"
        self.agents.mkdir(parents=True)
        self.generated = root / "slimemold/launchd"
        self.generated.mkdir(parents=True)
        self.link = root / "home/Library/LaunchAgents" / NAME
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(root / "home")}

    def run_install(self, check=0):
        text = INSTALL.read_text()
        functions = [re.search(rf"^{name}\(\) {{\n.*?^}}\n", text, re.M | re.S).group()
                     for name in ("pending", "link_fleet_agents")]
        script = "\n".join(["set -e", f"CHECK={check}; PENDING=0; FLEET_AGENTS_DIR={self.agents}",
                            f"GENERATED_AGENTS_DIR={self.generated}",
                            'say() { :; }', 'load_agent() { echo "load $1 $2"; }', *functions,
                            "link_fleet_agents", 'echo "pending=$PENDING"'])
        result = subprocess.run(["/bin/bash", "-c", script], env=self.env,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    def test_links_and_loads_an_agent_and_is_then_clean(self):
        plist = self.agents / NAME
        plist.touch()
        self.assertEqual(self.run_install(), [
            f"link {self.link} -> {plist}", f"load com.nielsmadan.clock {self.link}", "pending=1"])
        self.assertEqual(self.link.readlink(), plist)
        self.assertEqual(self.run_install(), [f"load com.nielsmadan.clock {self.link}", "pending=0"])

    def test_replaces_the_dangling_link_to_a_plist_that_rc_no_longer_has(self):
        (self.agents / NAME).touch()
        self.link.parent.mkdir(parents=True)
        self.link.symlink_to("/opt/rc/launchd/com.nielsmadan.gone.plist")
        self.run_install()
        self.assertEqual(self.link.readlink(), self.agents / NAME)

    def test_links_a_generated_agent(self):
        (self.generated / NAME).touch()
        self.run_install()
        self.assertEqual(self.link.readlink(), self.generated / NAME)

    def test_the_fleets_own_agent_counts_before_a_generated_one(self):
        (self.generated / NAME).touch()
        (self.agents / NAME).touch()
        self.assertEqual(self.run_install(), [
            f"link {self.link} -> {self.agents / NAME}", f"load com.nielsmadan.clock {self.link}", "pending=1"])

    def test_check_leaves_the_link_alone(self):
        (self.agents / NAME).touch()
        self.assertIn(f"would link {self.link} -> {self.agents / NAME}", self.run_install(check=1))
        self.assertFalse(self.link.is_symlink())

    def test_a_fleet_checkout_without_agents_changes_nothing(self):
        self.assertEqual(self.run_install(), ["pending=0"])


if __name__ == "__main__":
    unittest.main()
