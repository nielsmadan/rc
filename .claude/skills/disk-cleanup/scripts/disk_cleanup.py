#!/usr/bin/env python3
"""Find obsolete developer caches and leftovers, and optionally delete them.

Default is a dry run that prints the plan. --apply deletes every DELETE item;
a REVIEW item is deleted only when its label is passed to --apply-review.
"""

import argparse
import datetime as dt
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

HOME = Path.home()
DERIVED_DATA = HOME / "Library/Developer/Xcode/DerivedData"
SIM_DEVICES = HOME / "Library/Developer/CoreSimulator/Devices"
DEVICE_SUPPORT_ROOT = HOME / "Library/Developer/Xcode"
GRADLE_HOME = HOME / ".gradle"
YARN_V1_CACHE = HOME / "Library/Caches/Yarn"
NPM_CACHE = HOME / ".npm/_cacache"
CATEGORIES = ("simulators", "runtimes", "derived-data", "device-support", "rust-targets", "archive-artifacts",
              "idle-checkouts", "stale-builds", "package-caches")
REVIEW_MIN_BYTES = 5 * 1024**3
CACHE_MIN_BYTES = 1024**3
WORKSPACE_MIN_BYTES = 100 * 1024**2
SOURCE_SKIP = frozenset({".git", "node_modules", "Pods", ".venv", "venv", "target", "build", "dist",
                         ".build", ".gradle", ".cxx", ".next", ".dart_tool", ".cache", ".local",
                         ".dryheave", ".pnpm-store", ".yarn"})
WORKTREE_CONTAINERS = frozenset({".gc", ".claude", ".codex"})
IDLE_PROCESSES = frozenset({"zsh", "bash", "sh", "fish", "tmux", "ssh", "limactl", "sops", "nono", "log"})
DEPENDENCY_DIRS = frozenset({"node_modules", "Pods", ".venv"})
XCODE_CACHE_DIRS = frozenset({"ModuleCache.noindex", "SDKExplicitPrecompiledModules", "CompilationCache.noindex",
                              "Index.noindex", "SDKStatCaches.noindex", "SourcePackages"})
XCODE_DIRS = XCODE_CACHE_DIRS | {"Build", "Intermediates.noindex", "Products", "Logs", "generated"}
SWIFT_DIRS = frozenset({"artifacts", "checkouts", "repositories", "plugins", "out", "index-build",
                        "debug", "release", "ModuleCache"})
LOCAL_CACHES = (".local/go-mod", ".local/go-build", ".local/bun-cache", ".local/uv-cache",
                ".local/cargo/registry", ".local/cargo/git", ".cache/go/build", ".cache/go/mod",
                ".cache/go/lint", ".cache/uv", ".cache/bun", ".cache/cargo-home/registry",
                ".cache/cargo-home/git")


@dataclass(frozen=True)
class Item:
    category: str
    action: str
    label: str
    size: int
    reason: str
    kind: str
    target: object
    touched: str | None = None
    obsolete: bool = False


@dataclass(frozen=True)
class WorkspaceArtifact:
    path: Path
    checkout: Path | None
    category: str
    reason: str
    touched: dt.datetime
    repository: str | None = None
    automatic: bool = True
    obsolete: bool = False


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout


def sizes_of(paths):
    existing = [str(p) for p in paths if Path(p).exists()]
    chunks = [existing[i:i + 500] for i in range(0, len(existing), 500)]
    results = [subprocess.run(["du", "-sk", "-x", *c], capture_output=True, text=True) for c in chunks]
    for result in results:
        if result.returncode:
            diagnostics = result.stderr.splitlines()
            reasons = Counter(line.rsplit(": ", 1)[-1] for line in diagnostics)
            detail = ", ".join(f"{count} {reason}" for reason, count in reasons.items())
            print(f"du returned {result.returncode}; some sizes are partial ({detail})", file=sys.stderr)
    out = "".join(result.stdout for result in results)
    return {
        line.split("\t", 1)[1]: int(line.split("\t", 1)[0]) * 1024
        for line in out.splitlines()
        if "\t" in line
    }


def version_tuple(text):
    return tuple(int(p) for p in re.findall(r"\d+", text))


def parse_time(text):
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00")) if text else None


def human(n):
    for unit in ("B", "K", "M", "G", "T"):
        if n < 1024 or unit == "T":
            return f"{n:.1f}{unit}" if unit in ("G", "T") else f"{n:.0f}{unit}"
        n /= 1024


def checkout_exists(workspace, parent, name):
    patterns = [f"{parent}/{name}", f"*/{parent}/{name}", f"*/*/{parent}/{name}"]
    return any(any(workspace.glob(p)) for p in patterns)


def classify_devices(devices, workspace, sizes):
    def decide(d):
        name = d["name"]
        parts = name.split("/")
        if d["state"] != "Shutdown":
            return None
        if not d.get("isAvailable", True):
            return f"runtime {d['runtime'].split('.')[-1]} not installed; cannot boot"
        if re.match(r"^(pytest-\d+/|test_)", name):
            return "leaked by a test run"
        if len(parts) == 3 and not checkout_exists(workspace, parts[0], parts[1]):
            return f"splashdown checkout {parts[0]}/{parts[1]} no longer exists"
        return None

    return [
        Item("simulators", "DELETE", f"{d['name']} [{d['udid'][:8]}]",
             sizes.get(str(SIM_DEVICES / d["udid"]), 0), reason, "simctl-device", d["udid"])
        for d in devices
        if (reason := decide(d))
    ]


def classify_runtimes(images, surviving_devices, now, stale_days):
    used_idents = {d["runtime"] for d in surviving_devices}
    ready = [i for i in images if i.get("state") == "Ready" and i.get("deletable")]

    def platform(img):
        return img["runtimeIdentifier"].rsplit(".", 1)[-1].split("-")[0]

    def newest_for_ident(img):
        same = [i for i in ready if i["runtimeIdentifier"] == img["runtimeIdentifier"]]
        return max(same, key=lambda i: version_tuple(i["version"])) is img

    def superseded(img):
        v = version_tuple(img["version"])
        return any(platform(o) == platform(img) and version_tuple(o["version"])[0] == v[0]
                   and version_tuple(o["version"]) > v for o in ready)

    def stale(img):
        last = parse_time(img.get("lastUsedAt"))
        return last is None or (now - last).days >= stale_days

    def in_use(img):
        return img["runtimeIdentifier"] in used_idents and newest_for_ident(img)

    return [
        Item("runtimes", "DELETE", f"{platform(i)} {i['version']} ({i['build']})", i["sizeBytes"],
             f"no simulators use it, newer {platform(i)} {version_tuple(i['version'])[0]}.x installed, "
             f"last used {(i.get('lastUsedAt') or 'never')[:10]}",
             "simctl-runtime", i["identifier"])
        for i in ready
        if not in_use(i) and superseded(i) and stale(i)
    ]


def classify_derived_data(entries, now, stale_days):
    def decide(e):
        if e["workspace"] is None:
            return "DELETE", "no info.plist; orphaned build folder"
        if not e["workspace_exists"]:
            return "DELETE", f"project gone: {e['workspace']}"
        idle = (now - e["mtime"]).days
        if idle >= stale_days and e["size"] >= REVIEW_MIN_BYTES:
            return "REVIEW", f"live project, not built for {idle} days: {e['workspace']}"
        return None

    return [
        Item("derived-data", action, e["path"].name, e["size"], reason, "path", str(e["path"]))
        for e in entries
        if (verdict := decide(e)) and (action := verdict[0]) and (reason := verdict[1])
    ]


def classify_device_support(entries):
    def key(e):
        m = re.match(r"^(?:(\S+,\d+) )?(\d+(?:\.\d+)*)", e["path"].name)
        return (e["path"].parent.name, m.group(1) or "") if m else None, version_tuple(m.group(2)) if m else ()

    keyed = [(key(e), e) for e in entries]
    newest = {}
    for (group, ver), _ in keyed:
        if group is not None and ver > newest.get(group, ()):
            newest[group] = ver
    return [
        Item("device-support", "DELETE", f"{e['path'].parent.name}/{e['path'].name}", e["size"],
             "a newer OS version exists for this device", "path", str(e["path"]))
        for (group, ver), e in keyed
        if group is not None and ver < newest[group]
    ]


def artifact_reason(path, siblings):
    name = path.name
    gradle_project = bool({"build.gradle", "build.gradle.kts"} & siblings)
    if name == "node_modules":
        return "npm dependencies"
    if name == "Pods" and "Podfile" in siblings:
        return "CocoaPods dependencies; pod install restores them"
    if name == "build" and gradle_project:
        return "Gradle build output"
    if name == ".cxx" and gradle_project:
        return "Android native build output"
    if name == "build" and any(s.endswith((".xcodeproj", ".xcworkspace")) for s in siblings):
        return "Xcode build output"
    if name in XCODE_CACHE_DIRS and any(s.endswith((".xcodeproj", ".xcworkspace")) for s in siblings):
        return "Xcode build output"
    if name in ("build", ".dart_tool") and "pubspec.yaml" in siblings:
        return "Flutter build output"
    if name == ".build" and "Package.swift" in siblings:
        return "SwiftPM build output"
    if name == ".gradle":
        return "Gradle cache"
    if name == "cache" and path.parent.name == ".yarn":
        return "Yarn cache; yarn install restores it"
    if name == ".next" and "package.json" in siblings:
        return "Next.js build output"
    if name == ".venv":
        return "Python virtualenv"
    return None


def matched_artifacts(parent, dirs, siblings):
    return {d: reason for d in dirs
            if not (parent / d).is_symlink() and (reason := artifact_reason(parent / d, siblings))}


def classify_archive_artifacts(entries, now, build_days, procs=()):
    artifacts = [WorkspaceArtifact(e["path"], checkout_of(e["path"]), "archive-artifacts", e["reason"], e["touched"])
                 for e in entries]
    sizes = {str(e["path"]): e["size"] for e in entries}
    return classify_workspace_artifacts(artifacts, now, build_days, procs, lambda paths: sizes, minimum=0)


def under(path, root):
    return path == str(root) or path.startswith(str(root) + "/")


def artifact_users(artifact, procs):
    return Counter(cmd for cmd, path in procs if under(path, artifact.path)
                   or (artifact.checkout is not None and cmd not in IDLE_PROCESSES
                       and under(path, artifact.checkout)))


def duplicate_artifacts(artifacts):
    groups = {}
    for artifact in artifacts:
        if artifact.repository and artifact.checkout and artifact.automatic and not artifact.obsolete:
            key = (artifact.repository, artifact.category, artifact.reason, artifact.path.relative_to(artifact.checkout))
            groups.setdefault(key, []).append(artifact)
    copies = {}
    for group in groups.values():
        keeper = max(group, key=lambda a: (a.touched, str(a.path)))
        copies.update({a.path: keeper.path for a in group if a.path != keeper.path})
    return copies


def workspace_item_reason(artifact, duplicates, now, build_days):
    age = (now - artifact.touched).days
    if artifact.obsolete:
        return f"{artifact.reason}, {age} days old"
    if artifact.path in duplicates:
        return f"{artifact.reason}, {age} days old; another copy at {duplicates[artifact.path]}"
    if age >= build_days:
        return f"{artifact.reason}, untouched {age} days"
    return None


def classify_workspace_artifacts(artifacts, now, build_days, procs=(), measure=sizes_of, minimum=WORKSPACE_MIN_BYTES):
    duplicates = duplicate_artifacts(artifacts)
    eligible = [(a, reason, artifact_users(a, procs)) for a in artifacts
                if (reason := workspace_item_reason(a, duplicates, now, build_days))]
    deletable = {a.path for a, _, users in eligible if a.automatic and not users}
    descendants = {p for a, _, _ in eligible for p in a.path.parents}
    eligible = [(a, r, users) for a, r, users in eligible
                if not any(p in deletable for p in a.path.parents)
                and (a.path in deletable or a.path not in descendants)]
    sizes = measure(a.path for a, _, _ in eligible)
    items = []
    for artifact, reason, users in eligible:
        size = sizes.get(str(artifact.path), 0)
        if size < minimum and not artifact.obsolete:
            continue
        action = "DELETE" if artifact.automatic and not users else "REVIEW"
        if users:
            reason += "; in use by " + ", ".join(f"{c} x{n}" if n > 1 else c for c, n in users.most_common())
        items.append(Item(artifact.category, action, str(artifact.path), size, reason, "path", str(artifact.path),
                          artifact.touched.isoformat(), artifact.obsolete))
    return items


def gradle_version(name):
    version = re.sub(r"-(?:bin|all)$", "", name.removeprefix("gradle-"))
    return version if re.fullmatch(r"\d+\.\d+(?:\.\d+)?(?:-[\w.-]+)?", version) else None


def classify_package_caches(caches, gradle_dirs, gradle_in_use, pnpm_stores):
    tools = [
        Item("package-caches", "DELETE", name, size, reason, kind, target)
        for name, size, reason, kind, target in caches
        if size >= CACHE_MIN_BYTES
    ]
    by_version = {}
    for path, size in gradle_dirs:
        version = gradle_version(path.name)
        if version:
            paths, total = by_version.get(version, ((), 0))
            by_version[version] = (paths + (str(path),), total + size)
    gradle = [
        Item("package-caches", "DELETE", f"Gradle {version}", total,
             "no gradle-wrapper.properties under the workspace uses it", "paths", paths)
        for version, (paths, total) in sorted(by_version.items())
        if gradle_in_use and version not in gradle_in_use
    ]
    pnpm = []
    for root, layouts in pnpm_stores:
        current = max(layouts, key=lambda l: version_tuple(l[0].name))[0].name if layouts else None
        pnpm += [
            Item("package-caches", "DELETE", f"pnpm store {path}", size,
                 f"store layout {path.name}; the installed pnpm uses {current}, an older pinned pnpm re-downloads",
                 "path", str(path))
            for path, size in layouts if path.name != current
        ]
        pnpm += [
            Item("package-caches", "DELETE", f"pnpm store prune {root}", size,
                 "pnpm store prune; frees only packages no project links to", "command",
                 ("pnpm", "store", "prune", "--store-dir", str(root)))
            for path, size in layouts if path.name == current and size >= CACHE_MIN_BYTES
        ]
    return tools + gradle + pnpm


def collect_simulators(workspace, now, stale_days):
    raw = json.loads(run(["xcrun", "simctl", "list", "devices", "-j"]))["devices"]
    devices = [{**d, "runtime": rt} for rt, devs in raw.items() for d in devs]
    sizes = sizes_of(SIM_DEVICES / d["udid"] for d in devices)
    device_items = classify_devices(devices, workspace, sizes)
    doomed = {i.target for i in device_items}
    surviving = [d for d in devices if d["udid"] not in doomed]
    images = list(json.loads(run(["xcrun", "simctl", "runtime", "list", "-j"])).values())
    return device_items, classify_runtimes(images, surviving, now, stale_days)


def collect_derived_data():
    if not DERIVED_DATA.is_dir():
        return []
    dirs = [p for p in DERIVED_DATA.iterdir()
            if p.is_dir() and not p.name.endswith(".noindex") and p.name != "SDKExplicitPrecompiledModules"]
    sizes = sizes_of(dirs)

    def workspace_of(p):
        try:
            return plistlib.loads((p / "info.plist").read_bytes()).get("WorkspacePath")
        except (OSError, plistlib.InvalidFileException):
            return None

    return [
        {"path": p, "workspace": (ws := workspace_of(p)), "workspace_exists": bool(ws) and Path(ws).exists(),
         "size": sizes.get(str(p), 0),
         "mtime": dt.datetime.fromtimestamp(p.stat().st_mtime, dt.timezone.utc)}
        for p in dirs
    ]


def collect_device_support():
    dirs = [p for root in DEVICE_SUPPORT_ROOT.glob("* DeviceSupport") for p in root.iterdir() if p.is_dir()]
    sizes = sizes_of(dirs)
    return [{"path": p, "size": sizes.get(str(p), 0)} for p in dirs]


def source_dirs(here, dirs, skip=SOURCE_SKIP):
    if here.name in WORKTREE_CONTAINERS:
        return [d for d in dirs if d == "worktrees" and not (here / d).is_symlink()]
    return [d for d in dirs if d not in skip and (not d.startswith(".") or d in WORKTREE_CONTAINERS or d == ".yarn")
            and not (here / d).is_symlink()]


def find_rust_targets(workspace, max_depth=12):
    found = []
    for root, dirs, _ in os.walk(workspace):
        here = Path(root)
        depth = len(here.relative_to(workspace).parts)
        target = here / "target"
        if "target" in dirs and not target.is_symlink() and (target / "CACHEDIR.TAG").is_file():
            found.append(target)
        dirs[:] = [] if depth >= max_depth else source_dirs(here, dirs)
    return found


def walk_artifacts(root, max_depth=None, stop_at_repos=False):
    found, repos = [], []
    for parent, dirs, files in os.walk(root):
        here = Path(parent)
        siblings = set(dirs) | set(files)
        nested = [d for d in dirs if stop_at_repos and not (here / d).is_symlink() and (here / d / ".git").exists()]
        repos += [here / d for d in nested]
        candidates = [d for d in dirs if d not in nested]
        matched = matched_artifacts(here, candidates, siblings)
        found += [(here / d, reason) for d, reason in matched.items()]
        depth = len(here.relative_to(root).parts)
        dirs[:] = [] if max_depth is not None and depth >= max_depth else source_dirs(
            here, [d for d in candidates if d not in matched], SOURCE_SKIP - {".yarn"})
    return found, repos


def find_archive_artifacts(root):
    return walk_artifacts(root)[0]


def collect_archive_artifacts(archive, now, build_days):
    found = []
    for path, reason in find_archive_artifacts(archive):
        checkout = checkout_of(path)
        if path.name in DEPENDENCY_DIRS and not verified_dependency(path, checkout or archive):
            continue
        parts = [(p, reason) for p in split_build(path, reason) if real_dir(p, checkout or archive)]
        found += untracked(checkout, parts) if checkout else parts
    dated = [(p, r, touched) for p, r in found if (now - (touched := last_touched(p, depth=2))).days >= build_days]
    sizes = sizes_of(path for path, _, _ in dated)
    return [{"path": path, "reason": reason, "size": sizes.get(str(path), 0), "touched": touched}
            for path, reason, touched in dated]


def find_checkouts(workspace, max_depth=6):
    found = []
    for root, dirs, files in os.walk(workspace):
        rel = Path(root).relative_to(workspace)
        if ".git" in dirs or ".git" in files:
            found.append(Path(root))
            dirs[:] = []
            continue
        dirs[:] = [] if len(rel.parts) >= max_depth else source_dirs(
            Path(root), [d for d in dirs if rel.parts or d != "_archive"])
    return found


def git_dir(checkout):
    dot_git = checkout / ".git"
    if dot_git.is_file():
        line = dot_git.read_text().strip()
        return (checkout / line.split(":", 1)[1].strip()).resolve() if line.startswith("gitdir:") else dot_git
    return dot_git


def mtime(path):
    return dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc)


def last_git_activity(checkout):
    gd = git_dir(checkout)
    stamps = [mtime(p) for p in (gd / "index", gd / "logs" / "HEAD", gd / "HEAD") if p.exists()]
    return max(stamps) if stamps else mtime(checkout)


def find_checkout_artifacts(checkout, max_depth=8):
    return walk_artifacts(checkout, max_depth=max_depth, stop_at_repos=True)


def untracked(checkout, artifacts):
    rels = [str(path.relative_to(checkout)) for path, _ in artifacts]
    if not rels:
        return []
    out = subprocess.run(["git", "--literal-pathspecs", "-C", str(checkout), "ls-files", "-z", "--", *rels],
                         capture_output=True, text=True)
    if out.returncode != 0:
        return []
    tracked = [t for t in out.stdout.split("\0") if t]
    return [a for a, rel in zip(artifacts, rels) if not any(t == rel or t.startswith(rel + "/") for t in tracked)]


def last_touched(path, depth=3, limit=20000):
    newest, frontier, seen = path.lstat().st_mtime, [path], 0
    for _ in range(depth):
        below = []
        for d in frontier:
            try:
                with os.scandir(d) as entries:
                    for e in entries:
                        newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
                        below += [e.path] if e.is_dir(follow_symlinks=False) else []
                        seen += 1
            except OSError:
                continue
        if seen >= limit:
            break
        frontier = below
    return dt.datetime.fromtimestamp(newest, dt.timezone.utc)


def ignored_cache_dir(checkout):
    cache = checkout / ".cache"
    if not cache.is_dir() or cache.is_symlink():
        return []
    check = subprocess.run(["git", "-C", str(checkout), "check-ignore", "-q", ".cache"], capture_output=True)
    return [(cache, "git-ignored tool scratch")] if check.returncode == 0 else []


def checkout_of(path):
    return next((p for p in path.parents if (p / ".git").exists()), None)


def repository_identity(checkout):
    result = subprocess.run(["git", "-C", str(checkout), "config", "--get", "remote.origin.url"],
                            capture_output=True, text=True)
    if result.returncode == 0:
        url = result.stdout.strip()
        if "://" in url:
            try:
                parsed = urlsplit(url)
                if parsed.hostname:
                    port = f":{parsed.port}" if parsed.port is not None else ""
                    return f"{parsed.hostname.lower()}{port}/{parsed.path.strip('/').removesuffix('.git')}"
            except ValueError:
                return str(checkout)
        match = re.fullmatch(r"(?:[^@]+@)?([^:/]+):(.+)", url)
        if match:
            return f"{match[1].lower()}/{match[2].strip('/').removesuffix('.git')}"
        return str((checkout / url).resolve())
    common = subprocess.run(["git", "-C", str(checkout), "rev-parse", "--git-common-dir"],
                            capture_output=True, text=True)
    return str((checkout / common.stdout.strip()).resolve()) if common.returncode == 0 else str(checkout)


def real_dir(path, checkout):
    try:
        return (path.is_dir() and not path.is_symlink()
                and path.resolve() == checkout.resolve() / path.relative_to(checkout))
    except OSError:
        return False


def ignored_paths(checkout, paths):
    rels = [str(p.relative_to(checkout)) for p in paths]
    if not rels:
        return set()
    result = subprocess.run(["git", "-C", str(checkout), "check-ignore", "-z", "--stdin"],
                            input="\0".join(rels) + "\0", capture_output=True, text=True)
    return {checkout / p for p in result.stdout.split("\0") if p} if result.returncode == 0 else set()


def xcode_derived_data(path):
    return (not path.is_symlink() and path.is_dir() and (path / "info.plist").is_file()
            and any((path / name).is_dir() for name in ("Build", "ModuleCache.noindex", "Index.noindex")))


def split_build(path, reason):
    if reason not in {"SwiftPM build output", "Xcode build output"} or path.name not in {".build", "build"}:
        return [path]
    if reason == "Xcode build output":
        files = {"info.plist", "CACHEDIR.TAG", ".DS_Store"}
        result, pending = [], [path]
        while pending:
            directory = pending.pop()
            try:
                children = list(directory.iterdir())
            except OSError:
                continue
            known = [p for p in children if p.name in XCODE_DIRS and p.is_dir() and not p.is_symlink()]
            nested = [p for p in children if p not in known and xcode_derived_data(p)]
            if not nested and all(p in known or p.name in files for p in children):
                result.append(directory)
            else:
                result += known
                pending += nested
        return result
    try:
        children = list(path.iterdir())
    except OSError:
        return []
    known = [p for p in children if not p.is_symlink() and p.is_dir()
             and (p.name in SWIFT_DIRS or re.fullmatch(r"[\w]+-(?:apple|unknown|pc)-[\w.-]+", p.name))]
    files = {"CACHEDIR.TAG", "build.db", "build.db-journal", "workspace-state.json", "manifest.pif",
             "debug.yaml", "release.yaml", "plugin-tools.yaml", ".DS_Store"}
    if all(p in known or p.name in files or (p.name in {"debug", "release"} and p.is_symlink()) for p in children):
        return [path]
    return known


def native_dependency_builds(modules):
    def package_dir(p):
        return p.is_dir() and not p.is_symlink() and not p.name.startswith(".")

    try:
        packages = [p for p in modules.iterdir() if package_dir(p)]
        packages = [p for p in packages if not p.name.startswith("@")] + [
            p for scope in packages if scope.name.startswith("@") for p in scope.iterdir() if package_dir(p)]
    except OSError:
        return []
    result = []
    for p in packages:
        android = p / "android"
        if ((p / "package.json").is_file() and not (p / ".git").exists() and not android.is_symlink()
                and ((android / "build.gradle").is_file() or (android / "build.gradle.kts").is_file())):
            result += [(android / name, "Android dependency build output") for name in ("build", ".cxx")
                       if (android / name).is_dir() and not (android / name).is_symlink()]
    return result


def verified_dependency(path, checkout):
    if path.name == "node_modules":
        return any((p / "package.json").is_file() for p in path.parents if p.is_relative_to(checkout))
    if path.name == ".venv":
        return (path / "pyvenv.cfg").is_file()
    return True


def pytest_artifacts(checkout):
    found = []
    for relative in (".cache/tmp", ".local/tmp", ".tmp", "tmp"):
        parent = checkout / relative
        if not real_dir(parent, checkout):
            continue
        for root in parent.glob("pytest-of-*"):
            if not real_dir(root, checkout):
                continue
            try:
                children = [p for p in root.iterdir() if real_dir(p, checkout)]
            except OSError:
                continue
            runs = sorted((p for p in children if re.fullmatch(r"pytest-\d+", p.name)),
                          key=lambda p: int(p.name.split("-")[1]))
            current = (root / "pytest-current").resolve() if (root / "pytest-current").is_symlink() else None
            found += [(p, "discarded pytest temporary directory", True) for p in children if p.name.startswith("garbage-")]
            found += [(p, "older pytest temporary run", p in runs[:-3]) for p in runs if p.resolve() != current]
    return found


def checkout_candidates(checkout, artifacts, categories):
    candidates = []
    for path, reason in artifacts:
        if path.name in DEPENDENCY_DIRS or (path.name == "cache" and path.parent.name == ".yarn"):
            if "idle-checkouts" in categories:
                candidates.append((path, "idle-checkouts", reason, verified_dependency(path, checkout), False))
            if path.name == "node_modules" and "stale-builds" in categories:
                candidates += [(p, "stale-builds", r, True, False) for p, r in native_dependency_builds(path)]
        elif "stale-builds" in categories:
            candidates += [(p, "stale-builds", reason, True, False) for p in split_build(path, reason)]
    if "stale-builds" in categories:
        cache_paths = [checkout / relative for relative in LOCAL_CACHES if real_dir(checkout / relative, checkout)]
        tests = pytest_artifacts(checkout)
        ignored = ignored_paths(checkout, [*cache_paths, *(p for p, _, _ in tests)])
        candidates += [(p, "stale-builds", "project-local tool cache", True, False) for p in cache_paths if p in ignored]
        candidates += [(p, "stale-builds", reason, True, obsolete) for p, reason, obsolete in tests if p in ignored]
        cache = checkout / ".cache"
        if not any(p.is_relative_to(cache) for p, _, _, _, _ in candidates):
            candidates += [(p, "stale-builds", reason, False, False) for p, reason in ignored_cache_dir(checkout)]
    return candidates


def artifact_activity(path, category, checkout, obsolete):
    touched = mtime(path) if obsolete else last_touched(path, depth=2)
    return max(touched, last_git_activity(checkout)) if category == "idle-checkouts" and checkout else touched


def collect_workspace_artifacts(workspace, categories):
    candidates = {}
    if {"idle-checkouts", "stale-builds"} & categories:
        queue = find_checkouts(workspace)
        visited = set()
        while queue:
            checkout = queue.pop()
            if checkout in visited:
                continue
            visited.add(checkout)
            artifacts, nested = find_checkout_artifacts(checkout)
            queue += nested
            candidates[checkout] = checkout_candidates(checkout, artifacts, categories)
    if "rust-targets" in categories:
        for target in find_rust_targets(workspace):
            checkout = checkout_of(target)
            orphan = checkout is None and not (target.parent / "Cargo.toml").is_file()
            candidates.setdefault(checkout, []).append((target, "rust-targets", "Rust build output",
                                                        checkout is not None or orphan, orphan))
    found = []
    for checkout, dirs in candidates.items():
        paths = {p for p, _, _, _, _ in dirs}
        if checkout is not None:
            real = [(p, "") for p in paths if real_dir(p, checkout)]
            paths = {p for p, _ in untracked(checkout, real)}
        if not paths:
            continue
        repository = repository_identity(checkout) if checkout is not None else None
        for p, category, reason, automatic, obsolete in dirs:
            if p not in paths:
                continue
            try:
                touched = artifact_activity(p, category, checkout, obsolete)
            except OSError:
                continue
            if (category == "idle-checkouts" and p.is_relative_to(workspace)
                    and p.relative_to(workspace).parts[0] in {"_external", "_scratch"}):
                automatic = False
            found.append(WorkspaceArtifact(p, checkout, category, reason, touched, repository, automatic, obsolete))
    return found


def processes_by_path(workspace, all_files=False):
    fields = ["lsof", "-nP", "-Fcn"] if all_files else ["lsof", "-nP", "-d", "cwd,txt", "-Fcn"]
    out = subprocess.run(fields, capture_output=True, text=True)
    if out.returncode != 0 and not out.stdout:
        raise RuntimeError(f"could not inspect processes using {workspace}")
    procs, cmd = [], None
    for line in out.stdout.splitlines():
        if line.startswith("c"):
            cmd = line[1:]
        elif line.startswith("n") and cmd and under(line[1:], workspace):
            procs.append((cmd, line[1:]))
    return procs


def linked_tool_paths(workspace, path_dirs):
    workspace = workspace.resolve()
    references = set()
    for folder in map(Path, path_dirs):
        try:
            paths = [folder, *(p for p in folder.iterdir() if p.is_symlink())]
        except OSError:
            continue
        for path in paths:
            try:
                target = path.resolve()
            except (OSError, RuntimeError):
                continue
            if target.is_relative_to(workspace):
                references.add(("PATH link", str(target)))
    return sorted(references)


def gradle_versions_in_use(workspace, max_depth=7):
    found = set()
    for root, dirs, files in os.walk(workspace):
        if "gradle-wrapper.properties" in files:
            text = (Path(root) / "gradle-wrapper.properties").read_text(errors="replace")
            found |= set(re.findall(r"gradle-(\d+\.\d+(?:\.\d+)?(?:-[\w.-]+?)?)-(?:bin|all)\.zip", text))
        depth = len(Path(root).relative_to(workspace).parts)
        dirs[:] = [] if depth >= max_depth else source_dirs(Path(root), dirs)
    return found


def command_output(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, check=True, cwd=HOME).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def collect_package_caches(workspace):
    uv_dir = command_output(["uv", "cache", "dir"])
    pnpm_path = command_output(["pnpm", "store", "path"])
    store_roots = {Path(pnpm_path).parent} if pnpm_path else set()
    store_roots |= {workspace / ".pnpm-store"}
    layouts = {root: [p for p in root.glob("v*") if p.is_dir() and re.fullmatch(r"v\d+", p.name)]
               for root in store_roots if root.is_dir()}
    gradle_dirs = [p for p in (GRADLE_HOME / "caches").glob("*") if p.is_dir() and gradle_version(p.name)]
    gradle_dirs += [p for p in (GRADLE_HOME / "wrapper/dists").glob("gradle-*") if p.is_dir()]
    tool_paths = [NPM_CACHE, YARN_V1_CACHE] + ([Path(uv_dir)] if uv_dir else [])
    sizes = sizes_of(tool_paths + gradle_dirs + [p for ps in layouts.values() for p in ps])

    def size(p):
        return sizes.get(str(p), 0)

    caches = [("npm cache", size(NPM_CACHE), "npm cache clean --force; installs re-download", "command",
               ("npm", "cache", "clean", "--force"))]
    caches += [("Yarn v1 cache", size(YARN_V1_CACHE), "Yarn 1 download cache; installs re-download", "path",
                str(YARN_V1_CACHE))] if YARN_V1_CACHE.is_dir() else []
    caches += [("uv cache", size(uv_dir), "uv cache prune; frees only unused entries", "command",
                ("uv", "cache", "prune"))] if uv_dir else []
    return {
        "caches": caches,
        "gradle_dirs": [(p, size(p)) for p in gradle_dirs],
        "gradle_in_use": gradle_versions_in_use(workspace),
        "pnpm_stores": [(root, [(p, size(p)) for p in ps]) for root, ps in sorted(layouts.items())],
    }


def scan(categories, workspace, now, stale_days, build_days):
    items = []
    if {"simulators", "runtimes"} & categories:
        devices, runtimes = collect_simulators(workspace, now, stale_days)
        items += devices if "simulators" in categories else []
        items += runtimes if "runtimes" in categories else []
    if "derived-data" in categories:
        items += classify_derived_data(collect_derived_data(), now, stale_days)
    if "device-support" in categories:
        items += classify_device_support(collect_device_support())
    if "archive-artifacts" in categories and (workspace / "_archive").is_dir():
        entries = collect_archive_artifacts(workspace / "_archive", now, build_days)
        procs = processes_by_path(workspace, all_files=True) + linked_tool_paths(workspace, os.get_exec_path())
        items += classify_archive_artifacts(entries, now, build_days, procs)
    workspace_categories = categories & {"rust-targets", "idle-checkouts", "stale-builds"}
    if workspace_categories and workspace.is_dir():
        artifacts = collect_workspace_artifacts(workspace, workspace_categories)
        procs = processes_by_path(workspace, all_files=True) + linked_tool_paths(workspace, os.get_exec_path())
        items += classify_workspace_artifacts(artifacts, now, build_days, procs)
    if "package-caches" in categories:
        items += classify_package_caches(**collect_package_caches(workspace))
    return items


def report(items):
    lines = []
    for category in CATEGORIES:
        group = sorted((i for i in items if i.category == category), key=lambda i: (i.action, -i.size))
        if not group:
            continue
        lines.append(f"== {category} ==")
        lines += [line for i in group for line in [f"{i.action:<7}{human(i.size):>8}  {i.label}  -- {i.reason}"]
                  + ([f"{'':17}{path}" for path in i.target] if i.kind == "paths" else [])]
        lines.append("")
    delete = [i for i in items if i.action == "DELETE"]
    review = [i for i in items if i.action == "REVIEW"]
    lines.append(f"DELETE: {len(delete)} items, {human(sum(i.size for i in delete))}")
    lines.append(f"REVIEW: {len(review)} items, {human(sum(i.size for i in review))} (never deleted by --apply)")
    return "\n".join(lines)


def make_parent_writable(func, path, exc):
    if func not in (os.unlink, os.rmdir, os.remove):
        raise exc[1] if isinstance(exc, tuple) else exc
    parent = os.path.dirname(path)
    os.chmod(parent, os.stat(parent).st_mode | stat.S_IRWXU)
    func(path)


def make_tree_writable(path):
    pending = [Path(path)]
    while pending:
        directory = pending.pop()
        mode = directory.lstat().st_mode
        if not stat.S_ISDIR(mode):
            continue
        if mode & stat.S_IRWXU != stat.S_IRWXU:
            os.chmod(directory, mode | stat.S_IRWXU, follow_symlinks=False)
        with os.scandir(directory) as entries:
            pending += [Path(e.path) for e in entries if e.is_dir(follow_symlinks=False)]


def remove_tree(path):
    handler = {"onexc": make_parent_writable} if sys.version_info >= (3, 12) else {"onerror": make_parent_writable}
    try:
        shutil.rmtree(path, **handler)
    except PermissionError:
        make_tree_writable(path)
        shutil.rmtree(path, **handler)


def remove_workspace_tree(path, category=None, touched=None, obsolete=False):
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return
    checkout = checkout_of(path)
    if not path.is_dir() or path.is_symlink() or (checkout is not None and not real_dir(path, checkout)):
        raise ValueError(f"artifact path changed: {path}")
    if checkout is not None and not untracked(checkout, [(path, "")]):
        raise ValueError(f"artifact now contains tracked files: {path}")
    if touched and artifact_activity(path, category, checkout, obsolete) > dt.datetime.fromisoformat(touched):
        raise ValueError(f"artifact changed since scan: {path}")
    holding = Path(tempfile.mkdtemp(prefix=".disk-cleanup-", dir=path.parent))
    try:
        path.rename(holding / path.name)
    except OSError:
        holding.rmdir()
        raise
    try:
        remove_tree(holding)
    except OSError as exc:
        raise OSError(f"cleanup incomplete, generated files remain under {holding}: {exc}") from exc


def delete(item):
    if item.kind == "simctl-device":
        run(["xcrun", "simctl", "delete", item.target])
    elif item.kind == "simctl-runtime":
        run(["xcrun", "simctl", "runtime", "delete", item.target])
    elif item.kind == "command":
        subprocess.run(list(item.target), capture_output=True, text=True, check=True, cwd=HOME)
    elif item.kind == "paths":
        for path in item.target:
            remove_tree(path)
    elif item.category in {"rust-targets", "stale-builds", "idle-checkouts", "archive-artifacts"}:
        remove_workspace_tree(item.target, item.category, item.touched, item.obsolete)
    else:
        remove_tree(item.target)


def select_items(items, apply, review_labels):
    unmatched = set(review_labels) - {i.label for i in items if i.action == "REVIEW"}
    chosen = [i for i in items
              if (apply and i.action == "DELETE") or (i.action == "REVIEW" and i.label in review_labels)]
    return chosen, unmatched


def free_space():
    return shutil.disk_usage(HOME).free


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="delete every DELETE item")
    ap.add_argument("--apply-review", action="append", default=[], metavar="LABEL",
                    help="also delete the REVIEW item with this label, as printed (repeatable)")
    ap.add_argument("--only", default=",".join(CATEGORIES), help=f"comma list from: {', '.join(CATEGORIES)}")
    ap.add_argument("--days", type=int, default=30,
                    help="idle days before a runtime or global DerivedData is stale (default 30)")
    ap.add_argument("--build-days", type=int, default=7,
                    help="days untouched before unique workspace artifacts or idle dependencies are stale (default 7)")
    ap.add_argument("--workspace", type=Path, default=HOME / "wrksp", help="root holding project checkouts")
    ap.add_argument("--background", action="store_true", help="lower I/O priority for an unattended scan")
    args = ap.parse_args()

    categories = set(args.only.split(","))
    unknown = categories - set(CATEGORIES)
    if unknown:
        ap.error(f"unknown category: {', '.join(sorted(unknown))}")

    if args.background and shutil.which("taskpolicy"):
        subprocess.run(["taskpolicy", "-b", "-p", str(os.getpid())], capture_output=True)
    workspace = args.workspace.expanduser().resolve()
    items = scan(categories, workspace, dt.datetime.now(dt.timezone.utc), args.days, args.build_days)
    print(report(items))
    chosen, unmatched = select_items(items, args.apply, set(args.apply_review))
    if unmatched:
        print(f"no REVIEW item labelled: {', '.join(sorted(unmatched))}", file=sys.stderr)
        return 2
    if not chosen:
        return 0

    before = free_space()
    failures = []
    linked = linked_tool_paths(workspace, os.get_exec_path())
    for item in chosen:
        try:
            if item.category in {"rust-targets", "stale-builds", "idle-checkouts", "archive-artifacts"} and item.kind == "path":
                path = Path(item.target)
                procs = processes_by_path(workspace) + linked
                artifact = WorkspaceArtifact(path, checkout_of(path), item.category, item.reason, dt.datetime.now(dt.timezone.utc))
                if (item.action == "DELETE" and artifact_users(artifact, procs)
                        or any(under(p, path) for _, p in procs)):
                    print(f"KEPT {item.label}: now in use", flush=True)
                    continue
            delete(item)
        except (subprocess.CalledProcessError, OSError, ValueError, RuntimeError) as e:
            failures.append(f"{item.label}: {getattr(e, 'stderr', '') or e}")
    print(f"\nfree space: {human(before)} -> {human(free_space())}")
    print("runtime deletes finish in the background; their space appears later.")
    for f in failures:
        print(f"FAILED {f}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
