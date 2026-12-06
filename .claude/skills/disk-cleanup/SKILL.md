---
name: disk-cleanup
description: Scan this Mac for obsolete developer leftovers and reclaim disk space — iOS simulators that cannot boot or whose checkout is gone, superseded simulator runtimes, Xcode DerivedData for deleted projects, outdated iOS DeviceSupport, stale Rust target dirs, build output and git-ignored .cache scratch left untouched for a week in active checkouts, regenerable dependencies and build output in archived projects and in checkouts idle for a month, and oversized npm, Yarn, uv, pnpm and Gradle caches. Use when the user says "disk is full", "free up disk space", "reclaim space", "clean up caches", "clean up leftovers", "obsolete simulators", "DerivedData is huge", or a tool fails for lack of free space. Do NOT use for memory or CPU pressure (see docs/machine-triage.md).
---

# Disk Cleanup

One script scans every category earlier cleanups covered and sorts each finding into
**DELETE** (provably obsolete or regenerable) or **REVIEW** (live but idle; the user decides).

## Instructions

### Step 1: Dry run

```bash
python3 .claude/skills/disk-cleanup/scripts/disk_cleanup.py
```

It takes several minutes, mostly `du` over the idle checkouts' `node_modules`; run it with a
`timeout 1800`. It lowers itself to background priority (`taskpolicy -b`), so it does not slow
other sessions on a loaded machine; expect it to take longer then. Narrow it with
`--only simulators,runtimes,derived-data,device-support,rust-targets,archive-artifacts,idle-checkouts,stale-builds,package-caches`;
`--days N` sets the idle threshold for runtimes, DerivedData and checkouts (default 30), and
`--build-days N` the one for build output (default 7). Also run `df -h ~ | tail -1` to record free space beforehand.

The rules behind each verdict:

| Category | DELETE when | Never touched |
|---|---|---|
| simulators | runtime not installed (cannot boot); name starts `pytest-N/` or `test_` (splashdown test leak); splashdown name `parent/dir/variant` whose checkout is not found under `~/wrksp` up to two levels deep | booted devices; hand-named devices on installed runtimes |
| runtimes | no surviving simulator uses it, a newer runtime of the same major version is installed, and it is unused for `--days` | the newest runtime of each major, e.g. iOS 18.5 kept as the old-OS test target |
| derived-data | `info.plist` missing, or its `WorkspacePath` no longer exists | Xcode's shared `*.noindex` and `SDKExplicitPrecompiledModules`; live projects only reach REVIEW (idle and over 5 GB) |
| device-support | an older OS folder for a device model that has a newer one | the newest folder per model |
| rust-targets | `target/` with no `Cargo.toml` beside it | live checkouts only reach REVIEW (not built for `--build-days` and over 1 GB) |
| archive-artifacts | under `~/wrksp/_archive`: `node_modules`, `Pods` beside a `Podfile`, `build` or `.cxx` beside a `build.gradle(.kts)`, `build` beside an `.xcodeproj`/`.xcworkspace`, `build` or `.dart_tool` beside a `pubspec.yaml`, `.build` beside a `Package.swift`, `.gradle`, `.yarn/cache`, `.next`, `.venv` | anything outside `_archive`; other `build` dirs (PHP `vendor/**/build` holds code, PlatformIO `.pio/build`); `.git` |
| idle-checkouts | never: a git checkout under `~/wrksp` with no git activity and no artifact touched for `--days`, holding over 1 GB of the archive-artifacts dirs, reaches REVIEW as one item | dirs holding git-tracked files (committed `.yarn/cache` or `Pods`); `target/` (rust-targets owns it); `_archive`. A nested repo, submodule or worktree inside an idle checkout is judged as its own checkout, by its own git activity and tracked files |
| stale-builds | never: in any checkout under `~/wrksp`, the build-output dirs from the archive-artifacts list (Xcode, Gradle, `.cxx`, Flutter, SwiftPM `.build`, `.next`) and a git-ignored `.cache` at the checkout root, each untouched for `--build-days`, reach REVIEW as one `builds:<checkout>` item when they total over 1 GB | dependencies (`node_modules`, `Pods`, `.venv`); a `.cache` git does not ignore; git-tracked files; `target/` (rust-targets owns it); in a checkout idle for `--days`, everything but `.cache` (idle-checkouts owns it). "Untouched" reads modification times three levels down, so it can miss a recent write deeper in |
| package-caches | npm cache, Yarn 1 cache, `uv cache prune`, `pnpm store prune` per store, each over 1 GB; a pnpm store layout older than the current one; a Gradle version's `caches/<v>` and `wrapper/dists` when no `gradle-wrapper.properties` under `~/wrksp` names it | Yarn Berry's global cache (Plug'n'Play installs run from it); Gradle's shared `modules-2` and `jars-*`; every Gradle version when the scan finds no wrapper at all |

### Step 2: Sanity-check the DELETE list

Read every DELETE line before applying. If a reason looks wrong for this machine, such as a
checkout that lives outside `~/wrksp`, rerun with `--workspace PATH` or `--only` to exclude that
category. Never delete an item by hand that the script did not list.

### Step 3: Apply

When the user asked for a cleanup, applying the DELETE list is authorized:

```bash
python3 .claude/skills/disk-cleanup/scripts/disk_cleanup.py --apply
```

It prints free space before and after, and lists any failure on stderr with a non-zero exit.
`--apply` never deletes REVIEW items. List those with sizes and ask; delete only the ones the
user names, by passing each printed label to `--apply-review LABEL` (repeatable, works with or
without `--apply`; add `--only` with the item's category to skip the other scans). An idle
checkout's or stale build's item deletes all of its listed dirs; the next install or build there
restores them. A `.cache` can hold an agent's notes and logs besides caches, so name what is in
it before asking.

A checkout item ending `in use by …` has processes whose working directory is inside it. Idle
shells are harmless; for an agent or build tool, say which one and let the user decide, since
deleting under a running build breaks it.

### Step 4: Report

Give free space before and after, and a per-category count and size of what was deleted.
Then give the REVIEW list as a question. Runtime deletes finish in the background (`simctl
runtime list` shows `Deleting`), sometimes not until a reboot, so report their size as still
pending. The `uv cache prune` and `pnpm store prune` items list the whole cache's size but free
only its unused part, so report the free-space change rather than the DELETE total.

## Examples

### Example: "the disk is almost full, clean up the leftovers"

1. Dry run: 12 simulators on missing runtimes (31 GB), iOS 26.3.1/26.4/26.4.1 runtimes (25 GB),
   2 DeviceSupport folders (11 GB), 1 REVIEW DerivedData of 6 GB.
2. All DELETE reasons check out, so run `--apply`. Free space goes 155 → 197 GiB, with runtimes still pending.
3. Report, and ask whether the idle FlowLab DerivedData (6.3 GB, 33 days) can go.

### Example: "just look, don't delete anything"

Run the dry run only and present its output grouped by category with the totals.

## Troubleshooting

### `xcrun: error` or `simctl` hangs

Xcode's command-line tools are missing or `xcode-select` points at an uninstalled Xcode. Run
with `--only derived-data,device-support,rust-targets` and tell the user.

### `Permission denied` deleting a Go or other module cache

Go and some other tools make their module caches read-only. The script makes the parent dir
writable and retries, so this only appears when deleting by hand: `chmod -R u+w <dir>` first.

### A runtime stays in `Deleting`

CoreSimulator finishes the delete lazily. It is not a failure; it completes after
`killall -9 com.apple.CoreSimulator.CoreSimulatorService` or a reboot.

### A splashdown simulator was flagged but the checkout exists

The checkout sits more than two levels under `~/wrksp`, or outside it. Do not apply that
item. Pass the right `--workspace`, or apply with `--only` excluding `simulators` and delete the
correct ones by UDID.
