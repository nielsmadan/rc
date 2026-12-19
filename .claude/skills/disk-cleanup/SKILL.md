---
name: disk-cleanup
description: Scan this Mac for obsolete developer leftovers and reclaim disk space — stale or duplicated Rust, Xcode, SwiftPM and Android build output in workspace checkouts, project-local tool caches, discarded pytest runs, idle dependencies, archived artifacts, obsolete iOS simulators and runtimes, Xcode DerivedData and DeviceSupport, and oversized npm, Yarn, uv, pnpm and Gradle caches. Retain recent unique artifacts, persistent data and currently used builds. Use when the user says "disk is full", "free up disk space", "reclaim space", "clean up caches", "clean up leftovers", "obsolete simulators", "DerivedData is huge", or a tool fails for lack of free space. Do NOT use for memory or CPU pressure (see docs/machine-triage.md).
---

# Disk Cleanup

The script sorts candidates into **DELETE** (verified obsolete or regenerable and idle) and
**REVIEW** (active checkout or mixed scratch requiring judgment). It uses seven days as the
default age threshold for workspace artifacts and finds copies across checkouts of the same repository.

## Instructions

### Step 1: Dry run

```bash
timeout 1800 python3 .claude/skills/disk-cleanup/scripts/disk_cleanup.py
```

For workspace-only cleanup, use the targeted scan. It prunes dependency/cache trees during
discovery and measures eligible paths, including nested native builds and managed worktrees.
Use `--workspace PATH` for one project or checkout. A large candidate can still take time to measure.

```bash
df -h ~
timeout 900 python3 .claude/skills/disk-cleanup/scripts/disk_cleanup.py --only rust-targets,stale-builds,idle-checkouts,archive-artifacts
```

`--only` accepts any combination of `simulators,runtimes,derived-data,device-support,rust-targets,archive-artifacts,idle-checkouts,stale-builds,package-caches`.
`--days N` governs obsolete runtimes and global DerivedData (default 30); `--build-days N`
governs unique workspace build output, caches and idle dependencies (default 7). Interactive
scans run at normal priority; `--background` uses `taskpolicy -b` for unattended scans. For a folder size audit, use `du -k -x -d 3 ~/wrksp` and
keep its measurements for the targeted checks; avoid repeating a whole-workspace measurement.

Workspace candidates report their measured sizes and age in days. Age uses the newest modification
timestamp found at the root and two levels down; dependencies also take the checkout's Git activity
into account. A recent unique artifact stays. For duplicates, the same relative generated path in
checkouts of the same Git origin (SSH and HTTPS normalized, or a shared Git worktree repository)
qualifies an older copy even within the week. The newest copy stays if recent. These copies are
replaceable builds and installs; their contents may differ with the checkout's revision and configuration.
Active checkouts, PATH-linked tools and open artifact paths reach REVIEW. The script checks that
selected directories contain no tracked files, and skips symlinks.

The rules behind each verdict:

| Category | DELETE when | Never touched |
|---|---|---|
| simulators | runtime not installed (cannot boot); name starts `pytest-N/` or `test_` (splashdown test leak); splashdown name `parent/dir/variant` whose checkout is not found under `~/wrksp` up to two levels deep | booted devices; hand-named devices on installed runtimes |
| runtimes | no surviving simulator uses it, a newer runtime of the same major version is installed, and it is unused for `--days` | the newest runtime of each major, e.g. iOS 18.5 kept as the old-OS test target |
| derived-data | `info.plist` missing, or its `WorkspacePath` no longer exists | Xcode's shared `*.noindex` and `SDKExplicitPrecompiledModules`; live projects only reach REVIEW (idle and over 5 GB) |
| device-support | an older OS folder for a device model that has a newer one | the newest folder per model |
| rust-targets | an idle `target/` with `CACHEDIR.TAG`, stale or duplicated, including nested Tauri projects and `.gc/worktrees`; orphaned caches without a living checkout or manifest | recent unique targets and tracked files; in-use and unverified non-Git live projects reach REVIEW |
| archive-artifacts | under `~/wrksp/_archive`: stale, idle, regenerable `node_modules`, `Pods`, Python environments, Gradle/Android, Xcode, Flutter, SwiftPM, Yarn and Next.js outputs | recent unique artifacts, tracked and unrelated source/data, mixed review evidence inside build folders |
| idle-checkouts | idle, stale or duplicated dependency installs (`node_modules`, `Pods`, `.venv`, `.yarn/cache`) of at least 100 MiB | recent unique dependencies, tracked dependencies, active checkouts, external and scratch tooling installs (REVIEW); nested repositories and worktrees are judged separately |
| stale-builds | idle, stale or duplicated generated build/cache directories of at least 100 MiB: Gradle/`.cxx`, Xcode including separate nested DerivedData (`dd`, `qa-dd`, etc.) and module caches, SwiftPM, Flutter, Next.js, Android builds inside real `node_modules` packages, and recognized Git-ignored project-local Go/Cargo/Bun/UV caches. Discarded `pytest-of-*/garbage-*` and older repeated pytest runs qualify regardless of age | recent unique build output, tracked files, mixed `.cache` contents, persistent `.local/postgres`, `.local/minio`, `.local/mailpit`, and arbitrary review evidence such as `.build/release-review`. Mixed SwiftPM and Xcode folders are split into recognized generated subdirs. The `pytest-current` target stays, as do the three newest runs while recent. Active and mixed scratch candidates reach REVIEW |
| package-caches | npm cache, Yarn 1 cache, `uv cache prune`, `pnpm store prune` per store, each over 1 GB; a pnpm store layout older than the current one; a Gradle version's `caches/<v>` and `wrapper/dists` when no `gradle-wrapper.properties` under `~/wrksp` names it | Yarn Berry's global cache (Plug'n'Play installs run from it); Gradle's shared `modules-2` and `jars-*`; every Gradle version when the scan finds no wrapper at all |

### Step 2: Sanity-check the DELETE list

Read every DELETE line before applying. If a reason looks wrong for this machine, rerun with
`--workspace PATH` or `--only`. Check the ages and the path of the newer copy for recent duplicates.
If a whole dependency directory covers nested native build paths, use `--only stale-builds` to
review the smaller build-only cleanup. Check tool wrappers that invoke a checkout's interpreter
and preserve dependencies in nested checkouts used by a running parent session. Inspect the contents of mixed scratch REVIEW items; they
may contain reports, notes, test evidence, or source snapshots. Never remove a whole mixed `.cache`,
`.local`, or `.build` tree based on its size alone. Apply only items the script lists.

### Step 3: Apply

When the user asked for a cleanup, applying the verified DELETE list is authorized:

```bash
timeout 1800 python3 .claude/skills/disk-cleanup/scripts/disk_cleanup.py --apply
```

It prints free space before and after, and lists any failure on stderr with a non-zero exit.
`--apply` never deletes REVIEW items. Use repeatable `--apply-review LABEL` for explicitly
authorized REVIEW items, with `--only` and `--workspace` to scope the rescan. When the user
authorizes old build-only cleanup in active checkouts, verify that the specific artifact is unused
and that no compiler or test runner is working in the checkout before selecting it. Prefer old
inactive DerivedData and native compiler output; preserve dependencies and recent active builds.
For example, an old FlowLab `ios/build/dd` can be removed independently of its current build,
and pytest `garbage-*` directories can be cleaned after checking for a running pytest process.

Workspace items are renamed within their parent before removal, so a later build creating the
original directory can use its fresh output. The apply step checks for recent changes, tracked files
and live use again. The next install or build regenerates the selected caches.

### Step 4: Report

Give free space before and after, and a per-category count and measured size of what was deleted.
Mention large recent unique artifacts, active checkouts and mixed evidence kept for review.
Filesystem free-space change can differ from directory allocations because of shared blocks and
concurrent activity. Runtime deletes finish in the background (`simctl
runtime list` shows `Deleting`), sometimes not until a reboot, so report their size as still
pending. The `uv cache prune` and `pnpm store prune` items list the whole cache's size but free
only its unused part, so report the free-space change rather than the DELETE total.

## Examples

### Example: "the disk is almost full, clean up the leftovers"

1. Dry run: 12 simulators on missing runtimes (31 GB), iOS 26.3.1/26.4/26.4.1 runtimes (25 GB),
   2 DeviceSupport folders (11 GB), 1 REVIEW DerivedData of 6 GB.
2. All DELETE reasons check out, so run `--apply`. Free space goes 155 → 197 GiB, with runtimes still pending.
3. Report, and ask whether the idle FlowLab DerivedData (6.3 GB, 33 days) can go.

### Example: "clear workspace build caches older than a week, including duplicates"

1. Scan `rust-targets,stale-builds,idle-checkouts`. Inspect the age and equivalent path in another
   checkout for each recent duplicate; protect recent unique and active artifacts.
2. Apply idle DELETE candidates. Inspect large REVIEW items for active build processes and mixed
   data, and apply only authorized unused generated directories. Report actual space reclaimed.

### Example: "just look, don't delete anything"

Run the dry run only and present its output grouped by category with the totals.

## Troubleshooting

### `xcrun: error` or `simctl` hangs

Xcode's command-line tools are missing or `xcode-select` points at an uninstalled Xcode. Run
with `--only derived-data,device-support,rust-targets` and tell the user.

### `Permission denied` deleting a Go or other module cache

Go and some other tools make their module caches read-only. The script makes the parent dir
writable and retries. For inaccessible directories left by tests, it restores owner access inside
the already selected tree without following symlinks and retries removal.

### A runtime stays in `Deleting`

CoreSimulator finishes the delete lazily. It is not a failure; it completes after
`killall -9 com.apple.CoreSimulator.CoreSimulatorService` or a reboot.

### A splashdown simulator was flagged but the checkout exists

The checkout sits more than two levels under `~/wrksp`, or outside it. Do not apply that
item. Pass the right `--workspace`, or apply with `--only` excluding `simulators` and delete the
correct ones by UDID.
