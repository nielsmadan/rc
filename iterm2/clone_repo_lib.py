"""Checkout selection and setup for CloneRepoToTab.py."""

import base64
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


_TRAILING_DIGITS = re.compile(r"(\d+)$")


def sibling_base(basename: str) -> str:
    """The family base name: `basename` with its trailing digit-run stripped
    (`"project2" -> "project"`, `"rc" -> "rc"`)."""
    m = _TRAILING_DIGITS.search(basename)
    return basename[: m.start()] if m else basename


def sibling_number(basename: str) -> int:
    """Ordering key within a family: the trailing digits as an int, or 0 when
    there are none (so bare `rc` < `rc2` < `rc3`)."""
    m = _TRAILING_DIGITS.search(basename)
    return int(m.group()) if m else 0


def is_sibling(repo_root_a: str, repo_root_b: str) -> bool:
    """True iff the two repo roots are members of the same checkout family:
    same parent directory AND same base name (trailing digits stripped)."""
    a, b = repo_root_a.rstrip("/"), repo_root_b.rstrip("/")
    if os.path.dirname(a) != os.path.dirname(b):
        return False
    return sibling_base(os.path.basename(a)) == sibling_base(os.path.basename(b))


def _sibling_slot(basename: str) -> int:
    """The family *slot* a member occupies: its trailing number, but a bare
    name (no digits, so `sibling_number` == 0) counts as slot 1 — the first
    checkout is "the first" whether it's named `foo` or `foo1`."""
    n = sibling_number(basename)
    return n if n >= 1 else 1


def select_sibling_slot(
    current_repo_root: str, candidate_repo_roots: list, *, reserved_repo_roots=()
):
    """Pick the target checkout, filling the lowest gap in the open family.

    Considers `current_repo_root` plus every sibling in `candidate_repo_roots`
    (same parent dir + same base name), maps each to a *slot* (its trailing
    number; a bare name is slot 1), then targets the smallest slot >= 1 that
    is unoccupied. With no gap this is just highest-slot + 1 (the old
    behaviour); with a hole — e.g. `foo1, foo3, foo4` — it fills it (`foo2`).
    Reserved roots occupy slots during planning. Placement anchors come from open panes.

    Returns `(name, anchor_repo_root, side)` where `name` is the target folder
    name (`base` + slot number), `anchor_repo_root` is the open sibling to
    position the new tab against, and `side` is "right" (place just after the
    anchor — the highest open sibling *below* the gap) or "left" (place just
    before it — used when filling below the lowest open sibling, e.g.
    `foo2, foo3` -> `foo1` left of `foo2`). Deterministic: independent of which
    sibling triggered it.
    """
    base = sibling_base(os.path.basename(current_repo_root.rstrip("/")))

    members = []  # [(slot, repo_root), ...] for the open family
    seen = set()
    for rr in [current_repo_root, *candidate_repo_roots]:
        key = rr.rstrip("/")
        if key in seen:
            continue
        if key != current_repo_root.rstrip("/") and not is_sibling(current_repo_root, rr):
            continue
        seen.add(key)
        members.append((_sibling_slot(os.path.basename(key)), rr))

    occupied = {slot for slot, _ in members} | {
        _sibling_slot(os.path.basename(root.rstrip("/")))
        for root in reserved_repo_roots
        if is_sibling(current_repo_root, root)
    }
    target = 1
    while target in occupied:
        target += 1
    name = base + str(target)

    below = [m for m in members if m[0] < target]
    if below:
        anchor = max(below, key=lambda m: m[0])[1]
        side = "right"
    else:
        anchor = min(members, key=lambda m: m[0])[1]
        side = "left"
    return name, anchor, side


def tab_title_for_destination(
    current_title: "str | None", destination_name: str
) -> str:
    slot = sibling_number(destination_name)
    if not current_title or slot < 1:
        return destination_name
    return sibling_base(current_title) + str(slot)


def resolve_repo_root(path: str) -> "str | None":
    """Return the absolute repo root for `path`, or None if `path` isn't in a repo."""
    result = subprocess.run(
        ["git", "-C", path, "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def resolve_origin_url(repo_root: str) -> "str | None":
    """Return the URL of the `origin` remote, or None if there isn't one."""
    result = subprocess.run(
        ["git", "-C", repo_root, "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def compute_destination(repo_root: str, name: str) -> str:
    """Where the new clone goes: sibling of `repo_root` named `name`."""
    return os.path.join(os.path.dirname(repo_root.rstrip("/")), name)


def checkout_root_at(directory: str) -> "str | None":
    root = resolve_repo_root(directory)
    return root if root and os.path.samefile(directory, root) else None


def is_empty_directory(directory: str) -> bool:
    if os.path.islink(directory) or not os.path.isdir(directory):
        return False
    with os.scandir(directory) as entries:
        return next(entries, None) is None


def existing_checkout_update_command() -> str:
    return (
        "git fetch --no-write-fetch-head && git rebase --fork-point '@{upstream}'"
        f" && {lefthook_install_clause(only_if_missing=True)}"
    )


def checkout_setup_command(
    python: str,
    helper: str,
    source_root: str,
    destination: str,
    existing_root: "str | None",
    origin: "str | None",
) -> str:
    fingerprint = hashlib.sha256(origin.encode()).hexdigest() if origin else None
    arguments = json.dumps([source_root, destination, existing_root, fingerprint]).encode()
    encoded = base64.urlsafe_b64encode(arguments).decode("ascii")
    if any(
        ord(character) < 32 or 127 <= ord(character) <= 159
        for character in destination
    ):
        escapes = "".join(f"\\{byte:03o}" for byte in os.fsencode(destination))
        shell_directory = f"$'{escapes}'"
    else:
        shell_directory = shlex.quote(destination)
    return f"cd -- {shell_directory} && {shlex.join([python, '-B', helper, encoded])}"


def origin_label(origin: str) -> str:
    if "://" not in origin:
        return origin
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return "the configured origin"
    host = parsed.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parsed.scheme, host, parsed.path, "", ""))


_ENV_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__"}


def _git_ignored(repo_root: str, rel_paths: list) -> set:
    """The subset of `rel_paths` that git ignores, empty when it can't tell.

    Index-aware, so a tracked path matching an ignore rule is not reported.
    """
    if not rel_paths:
        return set()
    result = subprocess.run(
        ["git", "-C", repo_root, "check-ignore", "-z", "--stdin"],
        input="\0".join(rel_paths) + "\0",
        capture_output=True,
        text=True,
    )
    # 1 means nothing matched; 128 means no repo, so prune nothing.
    if result.returncode not in (0, 1):
        return set()
    return {p for p in result.stdout.split("\0") if p}


def find_env_files(repo_root: str) -> list:
    """Return relative paths of every `.env` file under `repo_root`.

    Prunes `_ENV_SKIP_DIRS` and every git-ignored directory: build output and
    test scratch trees accumulate throwaway `.env` files that have no business
    in a fresh clone. Only directories are tested against gitignore — `.env`
    itself is normally ignored, which is the whole reason it needs copying.
    Returned paths are POSIX-relative to `repo_root` (e.g. `".env"`,
    `"server/.env"`), sorted for stable output.
    """
    out = []
    level = [""]  # relative dir prefixes, "" being repo_root itself
    while level:
        children = []
        for prefix in level:
            try:
                entries = os.scandir(os.path.join(repo_root, prefix))
            except OSError:
                continue
            with entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name not in _ENV_SKIP_DIRS:
                            children.append(prefix + entry.name)
                    elif entry.name == ".env" and entry.is_file(follow_symlinks=False):
                        out.append(prefix + ".env")
        # One check-ignore per depth, not per directory: git's startup cost
        # dominates, and a wide repo has far more directories than levels.
        ignored = _git_ignored(repo_root, children)
        level = [c + "/" for c in children if c not in ignored]
    return sorted(out)


# Repo-relative config paths Lefthook recognises (name × extension).
LEFTHOOK_CONFIG_NAMES = tuple(
    f"{prefix}.{extension}"
    for prefix in ("lefthook", ".lefthook", ".config/lefthook")
    for extension in ("yml", "yaml", "json", "jsonc", "toml")
)


def lefthook_install_clause(*, only_if_missing: bool = False) -> str:
    """Shell snippet that runs `lefthook install` iff a lefthook config exists.

    The clone dir doesn't exist when the command is assembled, so detection
    has to happen at runtime in the typed shell command. A non-Lefthook repo
    simply skips the install without leaving a non-zero exit.
    """
    test = " || ".join(f"[ -f {name} ]" for name in LEFTHOOK_CONFIG_NAMES)
    install = "lefthook install"
    if only_if_missing:
        install = "lefthook check-install >/dev/null 2>&1 || lefthook install"
    return f"if {test}; then {install}; fi"


def _copy_env_files(source_root: str, destination: str):
    destination_root = Path(destination)
    for path in find_env_files(source_root):
        relative = Path(path)
        target = destination_root / relative
        if any(
            (destination_root / part).is_symlink()
            for part in (relative, *relative.parents)
        ):
            print(f"Skipped linked .env destination {str(target)!r}.", file=sys.stderr)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        source = os.open(
            Path(source_root) / relative, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        )
        with os.fdopen(source, "rb") as source_file:
            mode = os.fstat(source_file.fileno()).st_mode
            if not stat.S_ISREG(mode):
                raise ValueError(f"Expected a regular .env file at {source_root}/{relative}")
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as copy:
                try:
                    shutil.copyfileobj(source_file, copy)
                    copy.flush()
                    os.replace(copy.name, target)
                finally:
                    Path(copy.name).unlink(missing_ok=True)


def _run_checkout_setup(source_root, destination, existing_root, origin_fingerprint):
    flags = os.O_RDONLY | os.O_DIRECTORY
    if existing_root is None:
        flags |= os.O_NOFOLLOW
    directory = os.open(destination, flags)
    try:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f"Setup is already running in {destination}.")
        os.fchdir(directory)
        if not os.path.samefile(destination, "."):
            raise ValueError(f"Directory changed at {destination}.")
        if existing_root is not None:
            if checkout_root_at(".") != existing_root:
                raise ValueError(f"Git checkout changed at {destination}.")
            subprocess.run(
                ["/bin/sh", "-c", existing_checkout_update_command()],
                check=True,
            )
            return

        origin = resolve_origin_url(source_root)
        if (
            origin is None
            or hashlib.sha256(origin.encode()).hexdigest() != origin_fingerprint
        ):
            raise ValueError(f"The origin for {source_root} changed after confirmation.")
        subprocess.run(["git", "clone", "--", origin, "."], check=True)
        subprocess.run(["mise", "trust", "."], check=True)
        _copy_env_files(source_root, ".")
        subprocess.run(["/bin/sh", "-c", lefthook_install_clause()], check=True)
    finally:
        os.close(directory)


if __name__ == "__main__":
    try:
        _run_checkout_setup(*json.loads(base64.urlsafe_b64decode(sys.argv[1])))
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode)
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
