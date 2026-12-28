import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parent / "usage-account-refresh"
loader = importlib.machinery.SourceFileLoader("usage_account_refresh", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
refresh = importlib.util.module_from_spec(spec)
loader.exec_module(refresh)

ACCOUNTS = [
    {"id": "codex-1", "label": "Codex", "provider": "codex"},
    {"id": "abc", "label": "fleet", "provider": "codex"},
    {"id": "claude-1", "label": "fleet", "provider": "claude"},
]


class AccountIdTests(unittest.TestCase):
    def test_finds_the_one_account_with_that_provider_and_label(self):
        self.assertEqual(refresh.account_id(ACCOUNTS, "codex", "fleet"), "abc")

    def test_an_unknown_label_is_an_error_that_names_it(self):
        with self.assertRaisesRegex(LookupError, "0 usage accounts match provider 'codex' and label 'nosuch'"):
            refresh.account_id(ACCOUNTS, "codex", "nosuch")

    def test_two_accounts_with_the_same_label_are_an_error(self):
        twice = ACCOUNTS + [{"id": "def", "label": "fleet", "provider": "codex"}]
        with self.assertRaisesRegex(LookupError, "2 usage accounts match"):
            refresh.account_id(twice, "codex", "fleet")


class EnvironmentTests(unittest.TestCase):
    def test_passes_on_only_the_named_key(self):
        env = {"HOME": "/h", "PATH": "/bin", "GO_KEY": "a", "OTHER_KEY": "b"}
        self.assertEqual(refresh.environment(env, "GO_KEY"), {"HOME": "/h", "PATH": "/bin", "GO_KEY": "a"})

    def test_a_missing_key_is_an_error_that_names_it(self):
        with self.assertRaisesRegex(LookupError, "GO_KEY is not set"):
            refresh.environment({"HOME": "/h"}, "GO_KEY")

    def passed_on(self, *arguments):
        listing = SimpleNamespace(stdout=json.dumps({"accounts": ACCOUNTS}), returncode=0)
        env = {"HOME": "/h", "PATH": "/bin", "GO_KEY": "a", "OTHER_KEY": "b"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            refresh.subprocess, "run", return_value=listing
        ) as run:
            self.assertEqual(refresh.main(["usage-account-refresh", "codex", "fleet", *arguments]), 0)
        return [call.kwargs["env"] for call in run.call_args_list]

    def test_every_call_of_rl_gets_only_the_named_key(self):
        self.assertEqual(self.passed_on("GO_KEY"), [{"HOME": "/h", "PATH": "/bin", "GO_KEY": "a"}] * 2)

    def test_without_a_key_name_rl_keeps_the_whole_environment(self):
        self.assertEqual(self.passed_on(), [None, None])


if __name__ == "__main__":
    unittest.main()
