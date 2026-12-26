import importlib.machinery
import importlib.util
from pathlib import Path
import unittest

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


if __name__ == "__main__":
    unittest.main()
