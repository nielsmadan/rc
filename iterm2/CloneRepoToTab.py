# iterm2/CloneRepoToTab.py
"""Open sibling checkouts in a new iTerm2 tab with the source tab's split layout."""

import asyncio
import os
import re
import subprocess
import sys
import termios
from contextlib import asynccontextmanager
from dataclasses import dataclass

# AutoLaunch runs each script as a stand-alone file, so import-from-sibling
# needs the script's own dir on sys.path.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import iterm2  # noqa: E402

import clone_repo_lib as lib  # noqa: E402


connection = None


# Internal snapshot of a tab's split tree. We capture before creating the new
# tab so the original's structure can't shift under us mid-recreate.
class _SplitNode:
    __slots__ = ("vertical", "children")

    def __init__(self, vertical: bool, children: list):
        self.vertical = vertical
        self.children = children  # list[_SplitNode | _LeafNode]


class _LeafNode:
    __slots__ = ("session_id",)

    def __init__(self, session_id: str):
        self.session_id = session_id


@dataclass(frozen=True)
class _Checkout:
    destination: str
    existing_root: "str | None"
    origin: "str | None"
    create_directory: bool
    anchor_root: str
    side: str


def _snapshot_tab(tab) -> "_SplitNode | _LeafNode":
    """Capture the split tree and its pane IDs."""
    return _snapshot(tab.root)


def _snapshot(node):
    if isinstance(node, iterm2.Session):
        return _LeafNode(node.session_id)
    return _SplitNode(node.vertical, [_snapshot(c) for c in node.children])


def _leaf_ids(node):
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, _LeafNode):
            yield current.session_id
        else:
            stack.extend(reversed(current.children))


async def _recreate(node, target_session, profiles):
    recreated = {}
    stack = [(node, target_session)]
    while stack:
        current, session = stack.pop()
        if isinstance(current, _LeafNode):
            recreated[current.session_id] = session
            continue
        sessions = [session]
        for child in current.children[1:]:
            next_session = await sessions[-1].async_split_pane(
                vertical=current.vertical,
                before=False,
                profile_customizations=profiles[next(_leaf_ids(child))],
            )
            if next_session is None:
                raise ValueError("A recreated split closed during startup.")
            sessions.append(next_session)
        stack.extend(zip(reversed(current.children), reversed(sessions)))
    return recreated


async def _alert(message: str):
    """Show an iTerm2 alert with a single OK button."""
    await iterm2.Alert("Clone repo to new tab", message).async_run(connection)


async def _confirm(message: str) -> bool:
    """Show an OK/Cancel modal; return True iff OK was clicked.

    `Alert.async_run` returns the selected button's index + 1000, so the first
    button ("OK") is 1000. OK is the default (Enter); Cancel maps to Esc.
    """
    alert = iterm2.Alert("Clone repo to new tab", message)
    alert.add_button("OK")
    alert.add_button("Cancel")
    return await alert.async_run(connection) == 1000


async def _get_local_path(session):
    try:
        path = await session.async_get_variable("path")
        if isinstance(path, str) and os.path.isabs(path):
            if await session.async_get_variable("isLocalhost") is not False:
                return path
    except iterm2.RPCException as exc:
        if str(exc) != "SESSION_NOT_FOUND":
            raise
    return None


def _resolve_directory(path):
    if path is None or not os.path.isdir(path):
        return None, None
    return path, lib.resolve_repo_root(path)


async def _read_panes(panes, known_paths=None):
    locations = {}
    resolved = dict(known_paths or {})
    for start in range(0, len(panes), 8):
        batch = panes[start : start + 8]
        paths = await asyncio.gather(*(_get_local_path(session) for session in batch))
        unseen = [path for path in dict.fromkeys(paths) if path not in resolved]
        resolved_locations = await asyncio.gather(
            *(asyncio.to_thread(_resolve_directory, path) for path in unseen)
        )
        resolved.update(zip(unseen, resolved_locations))
        locations.update(
            (session.session_id, resolved[path]) for session, path in zip(batch, paths)
        )
    return locations, resolved


def _plan_checkouts(source_roots, open_roots):
    checkouts = {}
    claimed_roots = set(open_roots)
    reserved_destinations = set()
    for source in source_roots:
        while True:
            name, anchor_root, side = lib.select_sibling_slot(
                source, open_roots, reserved_repo_roots=reserved_destinations
            )
            destination = lib.compute_destination(source, name)
            reserved_destinations.add(destination)
            create_directory = not os.path.lexists(destination)
            existing_root = None
            if not create_directory and not lib.is_empty_directory(destination):
                existing_root = lib.checkout_root_at(destination)
                if existing_root is None:
                    raise ValueError(f"{destination} exists but isn't the root of a Git checkout.")
            if existing_root not in claimed_roots:
                break
        origin = None
        if existing_root is not None:
            claimed_roots.add(existing_root)
        else:
            origin = lib.resolve_origin_url(source)
            if not origin:
                raise ValueError(f"No 'origin' remote configured for {source}.")
        checkouts[source] = _Checkout(
            destination, existing_root, origin, create_directory, anchor_root, side
        )
    return checkouts


def _describe_checkout(source, checkout):
    if checkout.origin is not None:
        return (
            f"Clone {lib.origin_label(checkout.origin)}\n"
            f"from {source}\ninto {checkout.destination}"
        )
    description = f"Open and update {checkout.destination}"
    if checkout.existing_root != checkout.destination:
        description += f"\nCheckout at {checkout.existing_root}"
    return description


def _remove_empty_directories(directories):
    for directory in reversed(directories):
        try:
            os.rmdir(directory)
        except OSError as exc:
            print(f"clone_repo_to_tab cleanup error: {exc}")


def _prepare_directories(checkouts):
    created = []
    try:
        for checkout in checkouts:
            if checkout.create_directory:
                os.mkdir(checkout.destination)
                created.append(checkout.destination)
            elif checkout.existing_root is not None:
                if lib.checkout_root_at(checkout.destination) != checkout.existing_root:
                    raise ValueError(f"Git checkout changed at {checkout.destination}.")
            elif not lib.is_empty_directory(checkout.destination):
                raise ValueError(f"{checkout.destination} is no longer an empty directory.")
    except (OSError, ValueError):
        _remove_empty_directories(created)
        raise
    return created


@asynccontextmanager
async def _prepared_directories(checkouts):
    reservation = asyncio.create_task(asyncio.to_thread(_prepare_directories, checkouts))
    try:
        created = await asyncio.shield(reservation)
    except asyncio.CancelledError:
        await asyncio.to_thread(_remove_empty_directories, await reservation)
        raise
    try:
        yield
    except (Exception, asyncio.CancelledError):
        await asyncio.to_thread(_remove_empty_directories, created)
        raise


def _directory_profile(directory):
    if directory is None:
        return None
    profile = iterm2.LocalWriteOnlyProfile()
    profile.set_custom_directory(directory)
    profile.set_initial_directory_mode(
        iterm2.InitialWorkingDirectory.INITIAL_WORKING_DIRECTORY_CUSTOM
    )
    return profile


async def _open_tab(window, index, title, snapshot, profiles, active_session_id):
    profile = profiles[next(_leaf_ids(snapshot))]
    creation = asyncio.create_task(
        window.async_create_tab(profile_customizations=profile, index=index)
    )
    tab = None
    try:
        try:
            tab = await asyncio.shield(creation)
        except asyncio.CancelledError:
            tab = await creation
            raise
        if tab is None:
            raise ValueError("The new tab's first pane closed during startup.")
        first_session = tab.current_session
        if first_session is None:
            raise ValueError("The new tab has no active pane.")
        sessions = await _recreate(snapshot, first_session, profiles)
        await tab.async_set_title(title)
        await tab.async_select()
        await sessions.get(active_session_id, first_session).async_activate()
        return sessions
    except (Exception, asyncio.CancelledError):
        if tab is not None:
            try:
                await tab.async_close(force=True)
            except Exception as exc:
                print(f"clone_repo_to_tab partial tab cleanup error: {exc}")
        raise


async def _wait_for_prompt(session):
    default_shell = os.path.basename(os.environ.get("SHELL", "/bin/zsh"))
    while True:
        prompt = await iterm2.async_get_last_prompt(
            session.connection, session.session_id
        )
        if prompt and prompt.state == iterm2.PromptState.EDITING:
            return
        if prompt is None or prompt.state == iterm2.PromptState.UNKNOWN:
            tty = await session.async_get_variable("session.tty")
            if await asyncio.to_thread(_terminal_is_editing, tty, default_shell):
                return
        await asyncio.sleep(0.1)


def _terminal_is_editing(tty, default_shell):
    if not isinstance(tty, str) or not re.fullmatch(r"/dev/ttys[0-9a-z]+", tty):
        return False
    try:
        descriptor = os.open(tty, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            # Zsh's line editor disables local echo and canonical input when ready.
            flags = termios.tcgetattr(descriptor)[3]
        finally:
            os.close(descriptor)
    except (OSError, termios.error):
        return False
    if flags & (termios.ECHO | termios.ICANON):
        return False
    try:
        processes = subprocess.run(
            ["/bin/ps", "-t", os.path.basename(tty), "-o", "pgid=,tpgid=,comm="],
            capture_output=True,
            text=True,
            timeout=1,
        )
    except subprocess.TimeoutExpired:
        return False
    for process in processes.stdout.splitlines():
        group, foreground, command = process.split(maxsplit=2)
        if group == foreground and os.path.basename(command).lstrip("-") == default_shell:
            return True
    return False


async def _send_setup(source, checkout, session):
    try:
        await asyncio.wait_for(_wait_for_prompt(session), timeout=12)
    except asyncio.TimeoutError:
        raise ValueError("The shell prompt did not become ready.")
    command = lib.checkout_setup_command(
        sys.executable,
        os.path.realpath(lib.__file__),
        source,
        checkout.destination,
        checkout.existing_root,
        checkout.origin,
    )
    response = await iterm2.rpc.async_send_text(
        session.connection, session.session_id, command + "\n", suppress_broadcast=True
    )
    status = iterm2.api_pb2.SendTextResponse.Status
    response_status = response.send_text_response.status
    if response_status != status.Value("OK"):
        raise ValueError(f"The pane rejected setup input ({status.Name(response_status)}).")


async def _start_setups(checkouts, first_pane_by_root, new_sessions):
    results = await asyncio.gather(
        *(
            _send_setup(source, checkout, new_sessions[first_pane_by_root[source]])
            for source, checkout in checkouts.items()
        ),
        return_exceptions=True,
    )
    failures = [
        f"{checkout.destination}: {error}"
        for checkout, error in zip(checkouts.values(), results)
        if isinstance(error, BaseException)
    ]
    if failures:
        await _alert("Couldn't start setup for:\n" + "\n".join(failures))


async def _do_clone_to_tab(window, tab, active_session_id):
    try:
        snapshot = _snapshot_tab(tab)
        pane_ids = list(_leaf_ids(snapshot))
        source_locations, resolved_paths = await _read_panes(tab.sessions)
        first_pane_by_root = {}
        for pane_id in pane_ids:
            _, root = source_locations.get(pane_id, (None, None))
            if root:
                first_pane_by_root.setdefault(root, pane_id)
        if not first_pane_by_root:
            await _alert("No local Git checkouts in this tab.")
            return

        window_panes = [
            (owner, pane) for owner in window.tabs for pane in owner.all_sessions
        ]
        other_panes = [
            pane for _, pane in window_panes if pane.session_id not in source_locations
        ]
        other_locations, _ = await _read_panes(other_panes, resolved_paths)
        locations = source_locations | other_locations
        tabs_by_root = {}
        for owner, pane in window_panes:
            _, root = locations[pane.session_id]
            if root:
                tabs_by_root.setdefault(root, owner)
        for root in first_pane_by_root:
            tabs_by_root.setdefault(root, tab)

        checkouts = await asyncio.to_thread(
            _plan_checkouts, first_pane_by_root, list(tabs_by_root)
        )
        messages = [_describe_checkout(source, checkout) for source, checkout in checkouts.items()]
        title = await tab.async_get_variable("titleOverride")
        if not await _confirm("\n\n".join(messages)):
            return

        _, active_root = source_locations.get(active_session_id, (None, None))
        primary = checkouts.get(
            active_root, next(iter(checkouts.values()))
        )
        anchor_tab = tabs_by_root[primary.anchor_root]
        new_title = lib.tab_title_for_destination(
            title, os.path.basename(primary.destination)
        )
        profiles = {}
        for pane_id in pane_ids:
            directory, root = source_locations.get(pane_id, (None, None))
            profiles[pane_id] = _directory_profile(
                checkouts[root].destination if root else directory
            )
        async with _prepared_directories(checkouts.values()):
            tabs = window.tabs
            if tab not in tabs:
                raise ValueError("The source tab closed before setup started.")
            anchor_index = tabs.index(anchor_tab if anchor_tab in tabs else tab)
            new_tab_index = anchor_index + 1 if primary.side == "right" else anchor_index
            new_sessions = await _open_tab(
                window, new_tab_index, new_title, snapshot, profiles, active_session_id
            )
        await _start_setups(checkouts, first_pane_by_root, new_sessions)
    except (ValueError, OSError) as exc:
        await _alert(str(exc))
    except Exception as exc:
        print(f"clone_repo_to_tab error: {exc}")
        await _alert(f"Couldn't open the new tab: {exc}")


async def main(_connection):
    global connection
    connection = _connection
    app = await iterm2.async_get_app(connection)
    pending_clones = {}

    @iterm2.RPC
    async def clone_repo_to_tab():
        # Capture the active window/tab/session now, before the user can
        # switch focus, then fire-and-forget so the RPC returns immediately.
        window = app.current_window
        if window is None or window.window_id in pending_clones:
            return
        tab = window.current_tab
        if tab is None:
            return
        session = tab.current_session
        active_session_id = session.session_id if session else None
        window_id = window.window_id
        task = asyncio.create_task(_do_clone_to_tab(window, tab, active_session_id))
        pending_clones[window_id] = task
        task.add_done_callback(lambda _: pending_clones.pop(window_id, None))

    await clone_repo_to_tab.async_register(connection)
    # Keep the daemon alive forever — AutoLaunch scripts are long-lived.
    await asyncio.Event().wait()


if __name__ == "__main__":
    iterm2.run_until_complete(main)
