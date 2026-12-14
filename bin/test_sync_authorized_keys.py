from pathlib import Path
import stat
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("sync-authorized-keys")

OWN = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOwnKeyOwnKeyOwnKeyOwnKeyOwnKeyOwnKey000 niels@mbp"
PEER_OLD = ('restrict,command="exec /usr/bin/true" '
            "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPeerOldPeerOldPeerOldPeerOldPeerOld000 callboard-studio")
PEER_NEW = ('from="127.0.0.1",restrict,command="exec /usr/bin/env -i /bin/echo receive" '
            "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPeerNewPeerNewPeerNewPeerNewPeerNew000 callboard-studio")
TUNNEL = ('restrict,port-forwarding,permitlisten="127.0.0.1:2201",command="/usr/bin/true" '
          "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITunnelTunnelTunnelTunnelTunnelTunnel00 callboard tunnel mbp->studio")


class SyncAuthorizedKeysTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.managed = self.root / "managed"
        self.target = self.root / "ssh/authorized_keys"

    def run_script(self, *args):
        return subprocess.run(
            ["/bin/bash", str(SCRIPT), *args, str(self.managed), str(self.target)],
            capture_output=True, text=True, timeout=15,
        )

    def write_target(self, *lines):
        self.target.parent.mkdir(exist_ok=True)
        self.target.write_text("".join(f"{line}\n" for line in lines))

    def test_appends_a_missing_line_after_the_others_with_mode_600(self):
        self.managed.write_text(f"# the Studio's keys\n{PEER_NEW}\n")
        self.write_target(OWN)
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.target.read_text(), f"{OWN}\n{PEER_NEW}\n")
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o600)
        self.assertEqual((self.root / "ssh/authorized_keys.bak").read_text(), f"{OWN}\n")

    def test_replaces_the_line_with_the_same_comment_in_place(self):
        self.managed.write_text(f"{PEER_NEW}\n")
        self.write_target(PEER_OLD, OWN)
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.target.read_text(), f"{PEER_NEW}\n{OWN}\n")
        self.assertEqual(result.stdout, f"{self.target}: replace 'callboard-studio'\n")

    def test_matches_a_comment_with_spaces_and_drops_a_second_copy(self):
        self.managed.write_text(f"{TUNNEL}\n")
        self.write_target(TUNNEL, OWN, TUNNEL)
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.target.read_text(), f"{TUNNEL}\n{OWN}\n")

    def test_creates_the_file_and_a_private_directory(self):
        self.managed.write_text(f"{PEER_NEW}\n{TUNNEL}\n")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.target.read_text(), f"{PEER_NEW}\n{TUNNEL}\n")
        self.assertEqual(stat.S_IMODE(self.target.parent.stat().st_mode), 0o700)

    def test_check_reports_pending_changes_and_writes_nothing(self):
        self.managed.write_text(f"{PEER_NEW}\n{TUNNEL}\n")
        self.write_target(PEER_OLD)
        result = self.run_script("--check")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            f"would replace 'callboard-studio' in {self.target}",
            f"would add 'callboard tunnel mbp->studio' in {self.target}",
        ])
        self.assertEqual(self.target.read_text(), f"{PEER_OLD}\n")

    def test_an_up_to_date_file_is_left_untouched(self):
        self.managed.write_text(f"{PEER_NEW}\n")
        self.write_target(OWN, PEER_NEW)
        before = self.target.stat().st_mtime_ns
        for args in [("--check",), ()]:
            result = self.run_script(*args)
            self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
        self.assertEqual(self.target.stat().st_mtime_ns, before)
        self.assertFalse((self.root / "ssh/authorized_keys.bak").exists())

    def test_refuses_a_managed_line_without_a_comment(self):
        self.managed.write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINoComment\n")
        self.write_target(OWN)
        result = self.run_script()
        self.assertEqual(result.returncode, 2)
        self.assertIn("no key comment", result.stderr)
        self.assertEqual(self.target.read_text(), f"{OWN}\n")

    def test_an_unreadable_target_is_an_error_not_a_pending_change(self):
        self.managed.write_text(f"{PEER_NEW}\n")
        self.write_target(OWN)
        self.target.chmod(0)
        self.addCleanup(self.target.chmod, 0o600)
        result = self.run_script("--check")
        self.assertEqual(result.returncode, 2)
        self.assertIn("cannot read", result.stderr)


if __name__ == "__main__":
    unittest.main()
