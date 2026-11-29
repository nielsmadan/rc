import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from test_clone_repo_lib import make_repo


class Profile:
    def set_custom_directory(self, directory):
        self.directory = directory

    def set_initial_directory_mode(self, mode):
        assert mode == "custom"


class Session:
    def __init__(self, session_id, directory, window=None, *, local=True):
        self.session_id = session_id
        self.directory = directory
        self.window = window
        self.connection = self
        self.local = local
        self.commands = []

    async def async_get_variable(self, name):
        if name == "isLocalhost":
            return self.local
        if name == "session.tty":
            return None
        assert name == "path"
        return self.directory

    async def async_split_pane(self, *, vertical, before, profile_customizations):
        assert not before
        if self.window.fail_split:
            self.window.fail_split = False
            raise RuntimeError("iTerm2 couldn't split the pane")
        session = Session(
            f"split-{len(self.window.splits)}",
            getattr(profile_customizations, "directory", None),
            self.window,
        )
        self.window.splits.append((self, vertical, session))
        return session

    async def async_activate(self):
        self.window.active = self


async def last_prompt(session, session_id):
    assert session.session_id == session_id
    return SimpleNamespace(state="editing")


async def send_text(session, session_id, text, *, suppress_broadcast):
    assert session.session_id == session_id
    assert suppress_broadcast
    if session.directory in session.window.rejected_directories:
        return SimpleNamespace(send_text_response=SimpleNamespace(status="SESSION_NOT_FOUND"))
    session.commands.append(text)
    return SimpleNamespace(send_text_response=SimpleNamespace(status="OK"))


def split(vertical, *children):
    return SimpleNamespace(vertical=vertical, children=children)


class Tab:
    def __init__(self, sessions, *, root=None, active=0, title="combined1", hidden=()):
        self.sessions = sessions
        self.all_sessions = [*sessions, *hidden]
        self.root = root or split(True, *sessions)
        self.current_session = sessions[active]
        self.title = title

    async def async_get_variable(self, name):
        assert name == "titleOverride"
        return self.title

    async def async_set_title(self, title):
        self.title = title

    async def async_select(self):
        pass

    async def async_close(self, *, force):
        assert force
        self.current_session.window.tabs.remove(self)


class Window:
    def __init__(self, *tabs):
        self.tabs = list(tabs)
        self.splits = []
        self.created = []
        self.fail_split = False
        self.rejected_directories = set()

    async def async_create_tab(self, *, profile_customizations, index):
        root = Session("new-root", getattr(profile_customizations, "directory", None), self)
        tab = Tab([root])
        self.tabs.insert(index, tab)
        self.created.append(tab)
        return tab


with patch.dict(
    sys.modules,
    {
        "iterm2": SimpleNamespace(
            Session=Session,
            LocalWriteOnlyProfile=Profile,
            InitialWorkingDirectory=SimpleNamespace(INITIAL_WORKING_DIRECTORY_CUSTOM="custom"),
            RPCException=RuntimeError,
            PromptState=SimpleNamespace(EDITING="editing", UNKNOWN="unknown"),
            async_get_last_prompt=last_prompt,
            rpc=SimpleNamespace(async_send_text=send_text),
            api_pb2=SimpleNamespace(SendTextResponse=SimpleNamespace(
                Status=SimpleNamespace(Value=str, Name=str),
            )),
        ),
    },
):
    import CloneRepoToTab as daemon


class CloneToTabTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()
        confirm = patch.object(daemon, "_confirm", AsyncMock(return_value=True))
        alert = patch.object(daemon, "_alert", AsyncMock())
        self.confirm = confirm.start()
        self.alert = alert.start()
        self.addCleanup(confirm.stop)
        self.addCleanup(alert.stop)

    def repo(self, family, name="dev1", **kwargs):
        parent = self.root / family
        parent.mkdir(exist_ok=True)
        return make_repo(str(parent), name, **kwargs)

    async def test_nested_splits_route_mixed_checkouts_once(self):
        alpha = self.repo("alpha project")
        beta = self.repo("beta", with_origin=False)
        alpha_dest = str(self.root / "alpha project" / "dev2")
        beta_dest = str(self.root / "beta" / "dev2")
        subprocess.run(["git", "clone", "-q", beta, beta_dest], check=True)
        subprocess.run(
            [
                "git", "-C", beta,
                "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
                "commit", "--allow-empty", "-qm", "Advance upstream",
            ],
            check=True,
        )
        beta_head = subprocess.check_output(["git", "-C", beta, "rev-parse", "HEAD"])
        (Path(beta_dest) / ".env").write_text("KEEP=beta\n")
        (Path(alpha) / ".env").write_text("ROOT=alpha\n")
        (Path(alpha) / ".env").chmod(0o644)
        subdir = Path(alpha) / "feature flags"
        subdir.mkdir()
        (subdir / ".env").write_text("SOURCE=alpha\n")
        plain = Session("plain", str(self.scratch))
        first = Session("alpha", alpha)
        second = Session("beta", beta)
        duplicate = Session("alpha-subdir", str(subdir))
        source = Tab(
            [plain, first, second, duplicate],
            root=split(True, plain, first, split(False, second, duplicate)),
        )
        window = Window(source)

        await daemon._do_clone_to_tab(window, source, plain.session_id)

        self.confirm.assert_awaited_once_with(
            f"Clone file://{alpha}\nfrom {alpha}\ninto {alpha_dest}\n\n"
            f"Open and update {beta_dest}"
        )
        (new_tab,) = window.created
        new_plain = new_tab.current_session
        self.assertEqual(new_plain.directory, str(self.scratch))
        self.assertEqual(new_tab.title, "combined2")
        self.assertEqual(
            [(parent.directory, vertical, child.directory)
             for parent, vertical, child in window.splits],
            [(str(self.scratch), True, alpha_dest), (alpha_dest, True, beta_dest),
             (beta_dest, False, alpha_dest)],
        )
        new_alpha, new_beta, new_duplicate = [child for _, _, child in window.splits]
        self.assertEqual(
            [len(session.commands) for session in [new_plain, new_alpha, new_beta, new_duplicate]],
            [0, 1, 1, 0],
        )
        self.alert.assert_not_awaited()
        stub_bin = self.root / "fake-bin"
        stub_bin.mkdir()
        mise = stub_bin / "mise"
        mise.write_text('#!/bin/sh\n[ "$*" = "trust ." ] && touch mise-trusted\n')
        mise.chmod(0o755)
        for session in (new_alpha, new_beta):
            await daemon.asyncio.to_thread(
                subprocess.run,
                ["/bin/sh", "-c", session.commands[0]],
                cwd=self.scratch,
                env={**os.environ, "PATH": f"{stub_bin}:{os.environ['PATH']}"},
                check=True,
                capture_output=True,
                timeout=15,
            )
        self.assertEqual((Path(alpha_dest) / ".env").read_text(), "ROOT=alpha\n")
        self.assertEqual(stat.S_IMODE((Path(alpha_dest) / ".env").stat().st_mode), 0o600)
        self.assertEqual(
            (Path(alpha_dest) / "feature flags" / ".env").read_text(), "SOURCE=alpha\n"
        )
        self.assertTrue((Path(alpha_dest) / "mise-trusted").is_file())
        self.assertEqual((Path(beta_dest) / ".env").read_text(), "KEEP=beta\n")
        self.assertEqual(
            subprocess.check_output(["git", "-C", beta_dest, "rev-parse", "HEAD"]),
            beta_head,
        )

    async def test_unfocused_panes_occupy_slots_and_same_family_gets_distinct_targets(self):
        alpha_first = Session("alpha1", self.repo("alpha"))
        alpha_fourth = Session("alpha4", self.repo("alpha", "dev4"))
        beta_first = Session("beta1", self.repo("beta"))
        beta_second = Session("beta2", self.repo("beta", "dev2"))
        source = Tab([alpha_first, alpha_fourth, beta_first], active=1)
        other = Tab([Session("scratch", str(self.scratch))], hidden=[beta_second])
        window = Window(source, other)

        await daemon._do_clone_to_tab(window, source, alpha_fourth.session_id)

        (new_tab,) = window.created
        self.assertEqual(window.tabs, [source, new_tab, other])
        self.assertEqual(new_tab.title, "combined3")
        self.assertEqual(window.active.directory, str(self.root / "alpha" / "dev3"))
        self.assertEqual(
            [new_tab.current_session.directory] + [child.directory for _, _, child in window.splits],
            [str(self.root / family / name)
             for family, name in [("alpha", "dev2"), ("alpha", "dev3"), ("beta", "dev3")]],
        )
        self.alert.assert_not_awaited()

    async def test_missing_origin_in_second_repo_aborts_preflight(self):
        alpha = Session("alpha", self.repo("alpha"))
        beta = Session("beta", self.repo("beta", with_origin=False))
        source = Tab([alpha, beta])
        window = Window(source)

        await daemon._do_clone_to_tab(window, source, alpha.session_id)

        self.alert.assert_awaited_once_with(f"No 'origin' remote configured for {beta.directory}.")
        self.confirm.assert_not_awaited()
        self.assertEqual(window.tabs, [source])
        self.assertEqual(os.listdir(self.root / "alpha"), ["dev1"])

    async def test_destination_created_during_confirmation_rolls_back_owned_directory(self):
        alpha = Session("alpha", self.repo("alpha"))
        beta = Session("beta", self.repo("beta"))
        beta_dest = self.root / "beta" / "dev2"
        source = Tab([alpha, beta])
        window = Window(source)

        async def confirm(_):
            beta_dest.write_text("occupied\n")
            return True

        self.confirm.side_effect = confirm

        await daemon._do_clone_to_tab(window, source, alpha.session_id)

        self.alert.assert_awaited_once()
        self.assertIn(str(beta_dest), self.alert.await_args.args[0])
        self.assertEqual(window.tabs, [source])
        self.assertEqual(os.listdir(self.root / "alpha"), ["dev1"])
        self.assertEqual(beta_dest.read_text(), "occupied\n")

    async def test_failed_split_can_retry_and_preserves_a_preexisting_empty_directory(self):
        alpha = Session("alpha", self.repo("alpha"))
        beta = Session("beta", self.repo("beta"))
        beta_dest = self.root / "beta" / "dev2"
        beta_dest.mkdir()
        source = Tab([alpha, beta])
        window = Window(source)
        window.fail_split = True

        await daemon._do_clone_to_tab(window, source, alpha.session_id)

        self.alert.assert_awaited_once_with("Couldn't open the new tab: iTerm2 couldn't split the pane")
        self.assertEqual(window.tabs, [source])
        self.assertEqual(os.listdir(self.root / "alpha"), ["dev1"])
        self.assertEqual(os.listdir(beta_dest), [])

        self.alert.reset_mock()
        await daemon._do_clone_to_tab(window, source, beta.session_id)

        self.alert.assert_not_awaited()
        self.assertEqual(len(window.tabs), 2)
        self.assertEqual(window.active.directory, str(beta_dest))
        self.assertEqual(len(window.active.commands), 1)

    async def test_remote_pane_uses_default_directory_and_does_not_change_slots(self):
        alpha = Session("alpha", self.repo("alpha"))
        alpha2 = self.repo("alpha", "dev2")
        remote = Session("remote", alpha2, local=False)
        source = Tab([remote, alpha])
        window = Window(source)

        await daemon._do_clone_to_tab(window, source, remote.session_id)

        (new_tab,) = window.created
        (new_split,) = [child for _, _, child in window.splits]
        self.confirm.assert_awaited_once_with(f"Open and update {alpha2}")
        self.assertIsNone(new_tab.current_session.directory)
        self.assertEqual(new_split.directory, alpha2)
        self.assertEqual(len(new_split.commands), 1)

    async def test_rejected_setup_input_reports_path_and_other_checkout_starts(self):
        alpha = Session("alpha", self.repo("alpha"))
        beta = Session("beta", self.repo("beta"))
        alpha_dest = str(self.root / "alpha" / "dev2")
        source = Tab([alpha, beta])
        window = Window(source)
        window.rejected_directories.add(alpha_dest)

        await daemon._do_clone_to_tab(window, source, alpha.session_id)

        (_, _, new_beta), = window.splits
        self.assertEqual(len(new_beta.commands), 1)
        self.alert.assert_awaited_once_with(
            f"Couldn't start setup for:\n{alpha_dest}: The pane rejected setup input (SESSION_NOT_FOUND)."
        )

    async def test_open_symlink_sibling_advances_to_next_slot(self):
        alpha = Session("alpha", self.repo("alpha"))
        actual = self.repo("elsewhere", "checkout")
        symlink = self.root / "alpha" / "dev2"
        symlink.symlink_to(actual, target_is_directory=True)
        source = Tab([alpha])
        first_window = Window(source)

        await daemon._do_clone_to_tab(first_window, source, alpha.session_id)

        self.confirm.assert_awaited_once_with(f"Open and update {symlink}\nCheckout at {actual}")
        self.confirm.reset_mock()
        second_window = Window(source, Tab([Session("open-alias", str(symlink))]))

        await daemon._do_clone_to_tab(second_window, source, alpha.session_id)

        (tab,) = second_window.created
        self.assertEqual(tab.current_session.directory, str(symlink.with_name("dev3")))
        self.alert.assert_not_awaited()

    async def test_setup_waits_until_the_prompt_accepts_input(self):
        alpha = Session("alpha", self.repo("alpha"))
        source = Tab([alpha])
        window = Window(source)
        prompts = AsyncMock(side_effect=[
            SimpleNamespace(state="unknown"),
            SimpleNamespace(state="editing"),
        ])

        with patch.object(daemon.iterm2, "async_get_last_prompt", prompts):
            await daemon._do_clone_to_tab(window, source, alpha.session_id)

        (tab,) = window.created
        self.assertEqual(prompts.await_count, 2)
        self.assertEqual(len(tab.current_session.commands), 1)
        self.alert.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
