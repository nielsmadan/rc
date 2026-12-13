import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest


ZSHENV = Path(__file__).resolve().parent.parent / "zsh" / "studio.zshenv"


class AgentSocketTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.fixed = self.home / ".local/state/ssh-agent/current"
        self.live = self.listen("a")

    def listen(self, name):
        path = self.home / name
        server = socket.socket(socket.AF_UNIX)
        server.bind(str(path))
        self.addCleanup(server.close)
        return path

    def source(self, shell="sh", **env):
        done = subprocess.run(
            [shell, "-c", '. "$1" && printf %s "${SSH_AUTH_SOCK:-}"', shell, str(ZSHENV)],
            env={"HOME": str(self.home), "PATH": "/usr/bin:/bin", **env},
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout

    def test_terminal_login_uses_the_fixed_path(self):
        for shell in ("sh", "bash", "zsh"):
            with self.subTest(shell=shell):
                seen = self.source(shell, SSH_TTY="/dev/ttys001", SSH_AUTH_SOCK=str(self.live))
                self.assertEqual(seen, str(self.fixed))
                self.assertEqual(os.readlink(self.fixed), str(self.live))

    def test_next_login_repoints_the_fixed_path(self):
        self.source(SSH_TTY="/dev/ttys001", SSH_AUTH_SOCK=str(self.live))
        later = self.listen("b")
        self.source(SSH_TTY="/dev/ttys002", SSH_AUTH_SOCK=str(later))
        self.assertEqual(os.readlink(self.fixed), str(later))

    def test_shell_inside_the_login_keeps_the_link(self):
        self.source(SSH_TTY="/dev/ttys001", SSH_AUTH_SOCK=str(self.live))
        seen = self.source(SSH_TTY="/dev/ttys001", SSH_AUTH_SOCK=str(self.fixed))
        self.assertEqual(seen, str(self.fixed))
        self.assertEqual(os.readlink(self.fixed), str(self.live))

    def test_command_without_a_terminal_leaves_the_link(self):
        self.source(SSH_TTY="/dev/ttys001", SSH_AUTH_SOCK=str(self.live))
        other = self.listen("b")
        seen = self.source(SSH_AUTH_SOCK=str(other))
        self.assertEqual(seen, str(other))
        self.assertEqual(os.readlink(self.fixed), str(self.live))

    def test_tmux_pane_leaves_the_link(self):
        self.source(SSH_TTY="/dev/ttys001", SSH_AUTH_SOCK=str(self.live))
        other = self.listen("b")
        seen = self.source(SSH_TTY="/dev/ttys001", TMUX="/tmp/tmux-501/default,1,0", SSH_AUTH_SOCK=str(other))
        self.assertEqual(seen, str(other))
        self.assertEqual(os.readlink(self.fixed), str(self.live))

    def test_dead_socket_is_not_linked(self):
        seen = self.source(SSH_TTY="/dev/ttys001", SSH_AUTH_SOCK=str(self.home / "gone"))
        self.assertEqual(seen, str(self.home / "gone"))
        self.assertFalse(self.fixed.is_symlink())


if __name__ == "__main__":
    unittest.main()
