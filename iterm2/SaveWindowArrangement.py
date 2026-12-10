"""iTerm2 window-arrangement daemon.

Runs as an AutoLaunch script. Two jobs:

1. Registers the `save_window_arrangement` RPC, bound to Cmd+S in the `rc`
   dynamic profile. On an untitled window it prompts for a name, sets that as
   the window title, then saves; on a titled window it saves silently.

2. Auto-saves any "known" window — one with an iTerm2 window title set — as a
   named arrangement (name = the title) whenever it changes: tabs/splits added
   or removed, tabs renamed, window moved/resized, or agent bindings change.
   Untitled windows are ignored.
"""

import asyncio
import fcntl
import logging
from logging.handlers import RotatingFileHandler
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from arrangement_iterm import ArrangementAgents

import iterm2

logger = logging.getLogger(__name__)


DEBOUNCE_SECONDS = 1.5
RETRY_SECONDS = 2
MAX_RETRY_SECONDS = 30
MAX_SAVE_DELAY_SECONDS = 5
HEARTBEAT_SECONDS = 30

STATE_DIR = Path.home() / ".local/state/iterm-agent-resume"
# .zshrc warns when this goes stale, so keep the path and interval in step with it.
HEARTBEAT_FILE = STATE_DIR / "saver.heartbeat"

connection = None
app = None
agents = None

_debounce = {}  # window_id -> asyncio.Task
_tab_monitors = {}  # tab_id    -> asyncio.Task
_rpc_saves = {}
_save_requests = {}
_save_errors = {}
_first_requests = {}
_urgent = set()
_layouts = {}
_wakeups = {}


async def save_window(window, *, allow_prompt):
    name = await window.async_get_variable("titleOverride")
    if not name:
        if not allow_prompt:
            return
        alert = iterm2.TextInputAlert(
            "Save Window as Arrangement",
            "Enter a name for this arrangement:",
            "My Arrangement",
            "",
        )
        name = await alert.async_run(connection)
        if not name:
            return
        # Title doubles as the arrangement name and marks the window "known",
        # so it auto-saves from here on. async_set_variable can't write
        # titleOverride (API allows only user.* vars) — async_set_title is the
        # equivalent of the "Edit Window Title" menu item.
        await window.async_set_title(name)

    await agents.save(window, name)


async def _save_from_rpc(window):
    # Nothing is awaiting this task, so a failure would otherwise vanish.
    try:
        await save_window(window, allow_prompt=True)
    except Exception as exc:
        logger.exception("save failed for window %s", window.window_id)
        await iterm2.Alert("Arrangement was not saved", str(exc)).async_run(connection)


async def _delayed_save(window_id):
    retry = RETRY_SECONDS
    try:
        while window_id in _save_requests:
            now = asyncio.get_running_loop().time()
            delay = min(
                _save_requests[window_id] + DEBOUNCE_SECONDS,
                _first_requests[window_id] + MAX_SAVE_DELAY_SECONDS,
            ) - now
            if window_id in _urgent:
                delay = 0
            if delay > 0:
                wakeup = _wakeups[window_id]
                wakeup.clear()
                try:
                    await asyncio.wait_for(wakeup.wait(), delay)
                except TimeoutError:
                    pass
                continue
            del _save_requests[window_id]
            _first_requests.pop(window_id, None)
            _urgent.discard(window_id)
            window = next((w for w in app.windows if w.window_id == window_id), None)
            if window:
                try:
                    await save_window(window, allow_prompt=False)
                    _save_errors.pop(window_id, None)
                    retry = RETRY_SECONDS
                except Exception as exc:
                    message = str(exc)
                    if _save_errors.get(window_id) != message:
                        logger.exception("auto-save failed for window %s", window_id)
                        _save_errors[window_id] = message
                    now = asyncio.get_running_loop().time()
                    _save_requests.setdefault(window_id, now)
                    _first_requests.setdefault(window_id, now)
                    await asyncio.sleep(retry)
                    retry = min(retry * 2, MAX_RETRY_SECONDS)
            else:
                logger.warning("save dropped: window %s closed before save", window_id)
    finally:
        _debounce.pop(window_id, None)
        _wakeups.pop(window_id, None)
        if not any(w.window_id == window_id for w in app.windows):
            _save_errors.pop(window_id, None)


def schedule_save(window_id, *, immediate=False, reason="agent binding"):
    now = asyncio.get_running_loop().time()
    if window_id not in _save_requests:
        logger.info("save queued: window=%s reason=%s", window_id, reason)
    _save_requests[window_id] = now
    _first_requests.setdefault(window_id, now)
    if immediate:
        _urgent.add(window_id)
    _wakeups.setdefault(window_id, asyncio.Event()).set()
    if window_id not in _debounce:
        _debounce[window_id] = asyncio.create_task(_delayed_save(window_id))


def window_layout(window):
    return (
        iterm2.util.frame_str(window.frame),
        tuple(
            (
                tab.tab_id,
                tab.root.to_protobuf().SerializeToString(),
                tuple((s.session_id, iterm2.util.frame_str(s.frame)) for s in tab.sessions),
            )
            for tab in window.tabs
        ),
    )


def schedule_layout_changes():
    current = {w.window_id: window_layout(w) for w in app.windows}
    for window_id, layout in current.items():
        if _layouts.get(window_id) != layout:
            schedule_save(window_id, immediate=True, reason="layout changed")
    _layouts.clear()
    _layouts.update(current)


def _window_for_tab(tab_id):
    for w in app.windows:
        if any(t.tab_id == tab_id for t in w.tabs):
            return w
    return None


async def _watch_tab_title(tab_id):
    # Tab renames are not reported by LayoutChangeMonitor — watch each tab's
    # titleOverride directly.
    try:
        async with iterm2.VariableMonitor(
            connection, iterm2.VariableScopes.TAB, "titleOverride", tab_id
        ) as mon:
            while True:
                await mon.async_get()
                window = _window_for_tab(tab_id)
                if window:
                    schedule_save(window.window_id, reason="tab title changed")
    except asyncio.CancelledError:
        return
    except Exception:
        # Ends the task cleanly (no unobserved-exception warning); reconcile
        # prunes the dead task and respawns a monitor on the next layout change.
        logger.exception("tab-title monitor error for tab %s", tab_id)


def reconcile_tab_monitors():
    """Spawn a title monitor for new tabs, cancel it for closed ones."""
    # Drop crashed/finished monitors first, so their tabs get re-monitored.
    for tab_id in [t for t, task in _tab_monitors.items() if task.done()]:
        del _tab_monitors[tab_id]
    current = {t.tab_id for w in app.windows for t in w.tabs}
    for tab_id in current - _tab_monitors.keys():
        _tab_monitors[tab_id] = asyncio.create_task(_watch_tab_title(tab_id))
    for tab_id in list(_tab_monitors.keys() - current):
        _tab_monitors.pop(tab_id).cancel()


# A transient iTerm2 API error must not kill a monitor loop — that would
# silently stop auto-saving with no visible signal. Log and carry on; the
# short sleep keeps a persistent failure from becoming a tight error loop.
async def _layout_loop(monitor_type):
    async with monitor_type(connection) as mon:
        pending = False
        retry = RETRY_SECONDS
        while True:
            try:
                if not pending:
                    await mon.async_get()
                    pending = True
                await app.async_refresh()
                reconcile_tab_monitors()
                schedule_layout_changes()
                pending = False
                retry = RETRY_SECONDS
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("layout monitor error; retrying")
                await asyncio.sleep(retry)
                retry = min(retry * 2, MAX_RETRY_SECONDS)


async def _focus_loop():
    # Catch-all: any window focus change gets saved. Also covers move/resize
    # (e.g. Hammerspoon re-homing), which LayoutChangeMonitor does not report.
    async with iterm2.FocusMonitor(connection) as mon:
        while True:
            try:
                update = await mon.async_get_next_update()
                changed = update.window_changed
                if changed is not None:
                    schedule_save(changed.window_id, reason="window focus changed")
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("focus monitor error")
                await asyncio.sleep(1)


async def _heartbeat_loop():
    failing = False
    while True:
        try:
            await app.async_get_variable("pid")
            HEARTBEAT_FILE.touch()
            if failing:
                logger.info("heartbeat recovered")
            failing = False
        except asyncio.CancelledError:
            raise
        except Exception:
            if not failing:
                logger.exception("heartbeat failed")
            failing = True
        await asyncio.sleep(HEARTBEAT_SECONDS)


async def main(_connection):
    global connection, app, agents
    connection = _connection
    app = await iterm2.async_get_app(connection)
    agents = ArrangementAgents(connection, app, schedule_save)

    @iterm2.RPC
    async def save_window_arrangement():
        # Hand off so the RPC returns immediately: the untitled-window path
        # awaits a text-input alert, and iTerm2 fails the call after 5s.
        window = app.current_window
        if window and window.window_id not in _rpc_saves:
            task = asyncio.create_task(_save_from_rpc(window))
            _rpc_saves[window.window_id] = task
            task.add_done_callback(lambda _: _rpc_saves.pop(window.window_id, None))

    await save_window_arrangement.async_register(connection)

    reconcile_tab_monitors()
    _layouts.update({w.window_id: window_layout(w) for w in app.windows})
    logger.info("arrangement saver started: windows=%d", len(app.windows))
    await asyncio.gather(
        _layout_loop(iterm2.LayoutChangeMonitor),
        _layout_loop(iterm2.NewSessionMonitor),
        _layout_loop(iterm2.SessionTerminationMonitor),
        _focus_loop(),
        _heartbeat_loop(),
        agents.watch(),
    )


if __name__ == "__main__":
    STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        STATE_DIR / "saver.log", maxBytes=2_000_000, backupCount=3
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    logging.basicConfig(
        level=logging.WARNING, handlers=[handler, logging.StreamHandler()]
    )
    logger.setLevel(logging.INFO)
    logging.getLogger("arrangement_iterm").setLevel(logging.INFO)
    # "a+" so a blocked instance can read the holder's pid instead of erasing it.
    with open(STATE_DIR / "saver.lock", "a+") as daemon_lock:
        try:
            fcntl.flock(daemon_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            daemon_lock.seek(0)
            holder = daemon_lock.read().strip() or "unknown"
            logger.warning("saver not started: pid %s already holds the lock", holder)
            sys.exit("Arrangement saver is already running.")
        daemon_lock.truncate(0)
        daemon_lock.write(f"{os.getpid()}\n")
        daemon_lock.flush()
        try:
            iterm2.run_until_complete(main)
        except Exception:
            logger.exception("arrangement saver crashed")
            raise
        finally:
            logger.warning("arrangement saver stopped")
