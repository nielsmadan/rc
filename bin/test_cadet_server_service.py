import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "cadet-server-service"
FAKE_SERVER = '#!/bin/sh\nprintf "%s\\n" "token=$CADET_SERVER_TOKEN" "$@" "umask=$(umask)"\n'


class CadetServerServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve()
        self.server = self.home / "cadet-server"
        self.server.write_text(FAKE_SERVER)
        self.server.chmod(0o755)
        self.token = self.home / ".config/cadet-server/token"
        self.token.parent.mkdir(parents=True)

    def run_script(self):
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "CADET_SERVER_BIN": str(self.server)}
        return subprocess.run([str(SCRIPT)], env=env, capture_output=True, text=True)

    def test_starts_the_server_on_loopback_with_the_token_in_its_environment(self):
        self.token.write_text("s3cret\n")
        self.token.chmod(0o600)
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        config = SCRIPT.parent.parent / "studio/cadet-server.toml"
        self.assertEqual(result.stdout.splitlines(),
                         ["token=s3cret", "--bind", "127.0.0.1:7485", "--config", str(config), "umask=0022"])
        self.assertEqual(config.read_text(), 'projects = ["fleet", "cadet", "messaging", "lightbooth"]\n')

    def test_without_a_token_it_says_so_and_starts_nothing(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, f"cadet-server-service: no token at {self.token}; not starting\n")

    def test_a_token_others_can_read_starts_nothing(self):
        self.token.write_text("s3cret\n")
        self.token.chmod(0o644)
        result = self.run_script()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, f"cadet-server-service: {self.token} has mode 644, wants 600; not starting\n")


if __name__ == "__main__":
    unittest.main()
