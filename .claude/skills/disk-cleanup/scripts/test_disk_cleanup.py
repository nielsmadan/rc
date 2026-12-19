import datetime as dt
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import disk_cleanup as dc

NOW = dt.datetime(2026, 11, 13, tzinfo=dt.timezone.utc)
GB = 1024**3


def days_ago(n):
    return NOW - dt.timedelta(days=n)


class ArtifactReasonTest(unittest.TestCase):
    def reason(self, name, siblings):
        return dc.artifact_reason(Path("/x") / name, set(siblings) | {name})

    def test_android_native_output_beside_gradle_file(self):
        self.assertEqual(self.reason(".cxx", ["build.gradle"]), "Android native build output")

    def test_xcode_build_beside_project(self):
        self.assertEqual(self.reason("build", ["App.xcworkspace"]), "Xcode build output")

    def test_flutter_and_swiftpm(self):
        self.assertEqual(self.reason(".dart_tool", ["pubspec.yaml"]), "Flutter build output")
        self.assertEqual(self.reason(".build", ["Package.swift"]), "SwiftPM build output")

    def test_plain_build_dir_is_left_alone(self):
        self.assertIsNone(self.reason("build", ["Makefile"]))


class GradleVersionTest(unittest.TestCase):
    def test_cache_and_dist_names_map_to_one_version(self):
        self.assertEqual(
            [dc.gradle_version(n) for n in ("8.13", "gradle-8.13-all", "gradle-9.4.1-bin", "gradle-8.0-rc-1-bin")],
            ["8.13", "8.13", "9.4.1", "8.0-rc-1"])

    def test_shared_cache_dirs_are_not_versions(self):
        self.assertEqual([dc.gradle_version(n) for n in ("modules-2", "jars-9", "build-cache-1")], [None] * 3)


class ClassifyWorkspaceArtifactsTest(unittest.TestCase):
    def artifact(self, age, checkout="app1", relative="target", repository="app", category="rust-targets",
                 automatic=True, obsolete=False):
        root = Path("/w") / checkout
        return dc.WorkspaceArtifact(root / relative, root, category, "generated output", days_ago(age),
                                    repository, automatic, obsolete)

    def classify(self, entries, procs=(), size=GB):
        return dc.classify_workspace_artifacts(entries, NOW, 7, procs, lambda paths: {str(p): size for p in paths})

    def test_old_idle_generated_output_is_deletable(self):
        artifact = self.artifact(8)
        [item] = self.classify([artifact], [("zsh", "/w/app1")])
        self.assertEqual((item.action, item.target, item.size, item.reason),
                         ("DELETE", str(artifact.path), GB, "generated output, untouched 8 days"))

    def test_recent_unique_output_is_kept_and_older_duplicate_is_listed(self):
        older = self.artifact(3)
        newer = self.artifact(1, checkout="app2")
        unrelated = self.artifact(2, checkout="other", repository="other")
        [item] = self.classify([newer, unrelated, older])
        self.assertEqual((item.action, item.target), ("DELETE", str(older.path)))
        self.assertIn("another copy at /w/app2/target", item.reason)

    def test_recent_unique_dependencies_are_kept(self):
        recent = self.artifact(2, relative="node_modules", category="idle-checkouts")
        stale = self.artifact(8, relative="ios/Pods", category="idle-checkouts")
        [item] = self.classify([recent, stale])
        self.assertEqual(item.target, str(stale.path))

    def test_active_checkout_and_open_artifact_require_review(self):
        artifact = self.artifact(12)
        procs = [("zsh", "/w/app1"), ("codex", "/w/app1"), ("vim", "/w/app10"), ("app", "/w/app1/target/debug/app")]
        [item] = self.classify([artifact], procs)
        self.assertEqual(item.action, "REVIEW")
        self.assertIn("in use by codex, app", item.reason)

    def test_mixed_scratch_requires_review(self):
        artifact = self.artifact(12, relative=".cache", category="stale-builds", automatic=False)
        [item] = self.classify([artifact])
        self.assertEqual(item.action, "REVIEW")

    def test_discarded_pytest_directory_is_eligible_even_when_recent_and_small(self):
        artifact = self.artifact(1, relative=".cache/tmp/pytest-of-user/garbage-1", category="stale-builds", obsolete=True)
        [item] = self.classify([artifact], size=1)
        self.assertEqual((item.action, item.target), ("DELETE", str(artifact.path)))

    def test_eligible_dependency_parent_covers_nested_build_dir(self):
        parent = self.artifact(8, relative="node_modules", category="idle-checkouts")
        nested = self.artifact(8, relative="node_modules/react-native/android/build", category="stale-builds")
        [item] = self.classify([parent, nested])
        self.assertEqual(item.target, str(parent.path))

    def test_active_dependency_parent_yields_to_specific_build_review(self):
        parent = self.artifact(8, relative="node_modules", category="idle-checkouts")
        nested = self.artifact(8, relative="node_modules/react-native/android/build", category="stale-builds")
        [item] = self.classify([parent, nested], [("codex", "/w/app1")])
        self.assertEqual((item.action, item.target), ("REVIEW", str(nested.path)))


class ClassifyPackageCachesTest(unittest.TestCase):
    def classify(self, **kw):
        args = {"caches": [], "gradle_dirs": [], "gradle_in_use": {"9.4.1"}, "pnpm_stores": []}
        return dc.classify_package_caches(**{**args, **kw})

    def test_large_tool_cache_runs_its_command(self):
        [item] = self.classify(caches=[("npm cache", 3 * GB, "r", "command", ("npm", "cache", "clean", "--force")),
                                       ("uv cache", GB // 2, "r", "command", ("uv", "cache", "prune"))])
        self.assertEqual((item.label, item.action, item.target), ("npm cache", "DELETE", ("npm", "cache", "clean", "--force")))

    def test_unused_gradle_version_groups_cache_and_dist(self):
        dirs = [(Path("/g/caches/8.13"), GB), (Path("/g/wrapper/dists/gradle-8.13-all"), GB),
                (Path("/g/caches/9.4.1"), GB)]
        [item] = self.classify(gradle_dirs=dirs)
        self.assertEqual((item.label, item.size), ("Gradle 8.13", 2 * GB))
        self.assertEqual(item.target, ("/g/caches/8.13", "/g/wrapper/dists/gradle-8.13-all"))

    def test_gradle_versions_are_kept_when_scan_found_none(self):
        self.assertEqual(self.classify(gradle_dirs=[(Path("/g/caches/8.13"), GB)], gradle_in_use=set()), [])

    def test_pnpm_prunes_current_layout_and_drops_older(self):
        root = Path("/s/.pnpm-store")
        items = self.classify(pnpm_stores=[(root, [(root / "v3", GB // 2), (root / "v11", 7 * GB)])])
        self.assertEqual([(i.kind, i.target) for i in items],
                         [("path", "/s/.pnpm-store/v3"),
                          ("command", ("pnpm", "store", "prune", "--store-dir", "/s/.pnpm-store"))])


class CheckoutScanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def git_repo(self, rel):
        repo = self.ws / rel
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        return repo

    def test_finds_checkouts_but_not_archive_or_nested(self):
        a = self.git_repo("proj/app1")
        self.git_repo("proj/app1/vendor/sub")
        self.git_repo("_archive/old")
        self.assertEqual(dc.find_checkouts(self.ws), [a])

    def test_tracked_artifacts_are_excluded(self):
        repo = self.git_repo("proj/app1")
        for d in ("node_modules/x", ".yarn/cache", "ios/Pods/Lib"):
            (repo / d).mkdir(parents=True)
            (repo / d / "f").write_text("x")
        (repo / "ios/Podfile").write_text("")
        (repo / ".yarn/cache/z.zip").write_text("")
        subprocess.run(["git", "-C", str(repo), "add", ".yarn/cache/z.zip"], check=True)
        found = dc.untracked(repo, dc.find_checkout_artifacts(repo)[0])
        self.assertEqual(sorted(str(p.relative_to(repo)) for p, _ in found), ["ios/Pods", "node_modules"])

    def test_symlinked_artifacts_are_not_listed(self):
        repo = self.git_repo("proj/app1")
        (repo / "node_modules/x").mkdir(parents=True)
        (repo / "sub").mkdir()
        (repo / "sub/node_modules").symlink_to(repo / "node_modules")
        self.assertEqual([p for p, _ in dc.find_checkout_artifacts(repo)[0]], [repo / "node_modules"])

    def test_stale_builds_finds_build_output_and_ignored_cache(self):
        repo = self.git_repo("proj/app1")
        (repo / ".gitignore").write_text(".cache/\n")
        (repo / "Package.swift").write_text("")
        for d in (".build/debug", ".cache/go", "node_modules/x"):
            (repo / d).mkdir(parents=True)
            (repo / d / "f").write_text("x")
        subprocess.run(["git", "-C", str(repo), "add", ".gitignore"], check=True)
        artifacts = dc.collect_workspace_artifacts(self.ws, {"stale-builds"})
        self.assertEqual(sorted((a.path.name, a.automatic) for a in artifacts), [(".build", True), (".cache", False)])

    def test_cache_dir_git_does_not_ignore_is_left_alone(self):
        repo = self.git_repo("proj/app1")
        (repo / ".cache").mkdir()
        self.assertEqual(dc.ignored_cache_dir(repo), [])

    def test_nested_repo_is_its_own_checkout_with_its_own_tracked_check(self):
        outer = self.git_repo("proj/app1")
        nested = self.git_repo("proj/app1/packages/lib")
        for d in (outer / "node_modules", nested / "node_modules", nested / ".yarn/cache"):
            d.mkdir(parents=True)
            (d / "f").write_text("x")
        subprocess.run(["git", "-C", str(nested), "add", ".yarn/cache/f"], check=True)
        entries = dc.collect_workspace_artifacts(self.ws, {"idle-checkouts"})
        self.assertEqual(sorted((a.checkout, a.path) for a in entries),
                         [(outer, outer / "node_modules"), (nested, nested / "node_modules")])

    def test_deep_rust_targets_and_managed_worktrees_are_found(self):
        tauri = self.git_repo("all/app") / "apps/desktop/src-tauri"
        worker = self.git_repo("cadet/city/.gc/worktrees/worker")
        for base in (tauri, worker):
            (base / "target").mkdir(parents=True)
            (base / "target/CACHEDIR.TAG").write_text("cache")
            (base / "Cargo.toml").write_text("")
        entries = dc.collect_workspace_artifacts(self.ws, {"rust-targets"})
        self.assertEqual({a.path for a in entries}, {tauri / "target", worker / "target"})

    def test_mixed_swift_and_xcode_folders_only_list_generated_parts(self):
        repo = self.git_repo("app/dev1")
        (repo / "Package.swift").write_text("")
        (repo / ".build/arm64-apple-macosx/debug").mkdir(parents=True)
        (repo / ".build/release-review").mkdir()
        (repo / ".build/release-review/report.md").write_text("evidence")
        (repo / "ios/App.xcodeproj").mkdir(parents=True)
        (repo / "ios/build/Build").mkdir(parents=True)
        (repo / "ios/build/dd/Build").mkdir(parents=True)
        (repo / "ios/build/dd/info.plist").write_text("")
        (repo / "ios/build/qa-evidence").mkdir()
        entries = dc.collect_workspace_artifacts(self.ws, {"stale-builds"})
        self.assertEqual({a.path.relative_to(repo).as_posix() for a in entries},
                         {".build/arm64-apple-macosx", "ios/build/Build", "ios/build/dd"})

    def test_native_dependency_builds_are_discovered_without_removing_dependencies(self):
        repo = self.git_repo("app/dev1")
        package = repo / "node_modules/@scope/native"
        (package / "android/build").mkdir(parents=True)
        (package / "android/.cxx").mkdir()
        (package / "package.json").write_text("{}")
        (package / "android/build.gradle").write_text("")
        entries = dc.collect_workspace_artifacts(self.ws, {"stale-builds"})
        self.assertEqual({a.path for a in entries}, {package / "android/build", package / "android/.cxx"})

    def test_local_caches_and_pytest_garbage_preserve_persistent_data_and_evidence(self):
        repo = self.git_repo("app/dev1")
        (repo / ".gitignore").write_text(".local/\n.cache/\n")
        temporary = repo / ".cache/tmp/pytest-of-user"
        for path in (repo / ".local/go-mod", repo / ".local/postgres", repo / ".local/cargo/registry",
                     repo / ".cache/research", temporary / "garbage-123", *(temporary / f"pytest-{i}" for i in range(1, 5))):
            path.mkdir(parents=True)
        (temporary / "pytest-current").symlink_to(temporary / "pytest-4")
        entries = dc.collect_workspace_artifacts(self.ws, {"stale-builds"})
        self.assertEqual({a.path for a in entries}, {repo / ".local/go-mod", repo / ".local/cargo/registry",
                         temporary / "garbage-123", *(temporary / f"pytest-{i}" for i in range(1, 4))})
        self.assertEqual({a.path.name for a in entries if a.obsolete}, {"garbage-123", "pytest-1"})

    def test_clones_with_ssh_and_https_origins_share_repository_identity(self):
        one, two = self.git_repo("app/dev1"), self.git_repo("all/app")
        for repo, url in ((one, "git@github.com:owner/app.git"), (two, "https://github.com/owner/app")):
            subprocess.run(["git", "-C", str(repo), "config", "remote.origin.url", url], check=True)
        self.assertEqual(dc.repository_identity(one), dc.repository_identity(two))

    def test_external_tool_dependencies_require_review(self):
        repo = self.git_repo("_external/tool")
        (repo / "package.json").write_text("{}")
        (repo / "node_modules").mkdir()
        [artifact] = dc.collect_workspace_artifacts(self.ws, {"idle-checkouts"})
        self.assertEqual((artifact.path, artifact.automatic), (repo / "node_modules", False))

    def test_path_symlink_protects_its_generated_install(self):
        repo = self.git_repo("app/dev1").resolve()
        venv = repo / ".venv"
        (venv / "bin").mkdir(parents=True)
        tool = venv / "bin/tool"
        tool.write_text("exec")
        bin_dir = self.ws / "bin"
        bin_dir.mkdir()
        (bin_dir / "tool").symlink_to(tool)
        artifact = dc.WorkspaceArtifact(venv, repo, "idle-checkouts", "Python virtualenv", days_ago(10))
        refs = dc.linked_tool_paths(self.ws, [str(bin_dir)])
        [item] = dc.classify_workspace_artifacts([artifact], NOW, 7, refs, lambda paths: {str(p): GB for p in paths})
        self.assertEqual(item.action, "REVIEW")
        self.assertIn("PATH link", item.reason)

    def test_archive_recent_unique_dependency_install_is_retained(self):
        repo = self.git_repo("_archive/project")
        now = dt.datetime.now(dt.timezone.utc)
        old = repo / "old/node_modules"
        recent = repo / "recent/node_modules"
        for directory in (old, recent):
            directory.mkdir(parents=True)
            (directory.parent / "package.json").write_text("{}")
            (directory / "dependency").write_text("x")
        stamp = (now - dt.timedelta(days=10)).timestamp()
        for path in (old / "dependency", old):
            os.utime(path, (stamp, stamp))
        entries = dc.collect_archive_artifacts(self.ws / "_archive", now, 7)
        [item] = dc.classify_archive_artifacts(entries, now, 7)
        self.assertEqual((item.action, item.target), ("DELETE", str(old)))


def item(action, label, kind="path", target="/t"):
    return dc.Item("c", action, label, 1, "r", kind, target)


class SelectItemsTest(unittest.TestCase):
    ITEMS = [item("DELETE", "a"), item("REVIEW", "b"), item("REVIEW", "c")]

    def test_apply_takes_deletes_and_named_reviews(self):
        chosen, unmatched = dc.select_items(self.ITEMS, True, {"c"})
        self.assertEqual(([i.label for i in chosen], unmatched), (["a", "c"], set()))

    def test_review_label_alone_takes_only_that_review(self):
        chosen, _ = dc.select_items(self.ITEMS, False, {"b"})
        self.assertEqual([i.label for i in chosen], ["b"])

    def test_unknown_or_delete_label_is_unmatched(self):
        chosen, unmatched = dc.select_items(self.ITEMS, False, {"a", "zzz"})
        self.assertEqual((chosen, unmatched), ([], {"a", "zzz"}))


class ReportAndDeleteTest(unittest.TestCase):
    def test_paths_items_print_every_path(self):
        out = dc.report([dc.Item("idle-checkouts", "REVIEW", "/w/app", 1, "idle", "paths", ("/w/app/a", "/w/app/b"))])
        self.assertIn("/w/app  -- idle\n" + " " * 17 + "/w/app/a\n" + " " * 17 + "/w/app/b", out)

    def test_delete_paths_and_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            dirs = [Path(tmp) / "a", Path(tmp) / "b"]
            for d in dirs:
                (d / "x").mkdir(parents=True)
            marker = Path(tmp) / "ran"
            dc.delete(item("DELETE", "p", "paths", tuple(map(str, dirs))))
            dc.delete(item("DELETE", "c", "command", ("touch", str(marker))))
            self.assertEqual(([d.exists() for d in dirs], marker.exists()), ([False, False], True))

    def test_delete_removes_read_only_trees(self):
        with tempfile.TemporaryDirectory() as tmp:
            locked = Path(tmp) / "go/mod/toolchain"
            locked.mkdir(parents=True)
            (locked / "go").write_text("x")
            locked.chmod(0o555)
            dc.delete(item("DELETE", "g", "path", str(Path(tmp) / "go")))
            self.assertFalse((Path(tmp) / "go").exists())

    def test_delete_removes_inaccessible_generated_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            locked = Path(tmp) / "garbage" / "locked"
            locked.mkdir(parents=True)
            (locked / "file").write_text("x")
            locked.chmod(0)
            dc.remove_tree(Path(tmp) / "garbage")
            self.assertFalse((Path(tmp) / "garbage").exists())

    def test_workspace_rename_preserves_new_build_created_during_removal(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "target"
            target.mkdir()
            (target / "old").write_text("old")
            remove = dc.remove_tree

            def rebuild(holding):
                target.mkdir()
                (target / "new").write_text("new")
                remove(holding)

            with patch.object(dc, "remove_tree", rebuild):
                dc.remove_workspace_tree(target)
            self.assertEqual(list(target.iterdir()), [target / "new"])

    def test_changed_workspace_artifact_is_retained(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "target"
            target.mkdir()
            (target / "output").write_text("fresh")
            with self.assertRaisesRegex(ValueError, "artifact changed since scan"):
                dc.remove_workspace_tree(target, "rust-targets", days_ago(10).isoformat())
            self.assertEqual((target / "output").read_text(), "fresh")


if __name__ == "__main__":
    unittest.main()
