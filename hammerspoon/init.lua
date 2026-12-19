-- Per-machine config (monitor names, app placements, window rules) is
-- loaded from ~/.hammerspoon/local.lua — see local.lua.example in this
-- directory for the API. That file is gitignored so each machine has
-- its own. Without it, no auto-placement happens; the Hyper hotkeys still
-- work fine. The screen watcher below posts an hs.alert listing
-- connected screen names on every screen-config change, so the right
-- name to put in local.lua appears on screen when monitors are plugged.

-- Fraction of each side left as empty margin around centered windows
-- (used by the centeredWithMargin helper passed to local.lua).
local MARGIN_FRAC = 0.1

-- Retries setFrame with workarounds for known macOS quirks; needed for
-- apps like Neovide that ignore the first AX position-set.
hs.window.setFrameCorrectness = true

-- Load the IPC message port so the `hs` command-line tool can query and drive
-- this running config from a shell (e.g. `hs -c "return hs.accessibilityState()"`,
-- inspect screens, trigger a homing pass). Without it the CLI can't attach —
-- which made "placement silently does nothing" much harder to diagnose.
require("hs.ipc")

_G.deviceHubRequest = hs.distributednotifications.new(function()
  if not hs.application.launchOrFocusByBundleID("com.apple.dt.Devices") then
    hs.application.open("/Applications/Xcode.app/Contents/Applications/DeviceHub.app")
  end
end, "com.nielsmadan.rc.show-device-hub"):start()

-- ─── Window-management hotkeys ─────────────────────────────────────
-- Trigger: the Hyper key (⌃⌥⌘⇧). The Hyperkey app (hyperkey.app) turns
-- Caps Lock into that real modifier chord; on the Moonlander, assign a
-- key in Oryx to send the same chord. Each binding below is a plain
-- hs.hotkey.bind on Hyper+<key> — real modifier combos keep dispatching
-- under Secure Input (only modifier-less character hotkeys get
-- suppressed), so these need no modal or entry/exit dance: holding
-- Hyper and tapping several keys in a row just works like any other
-- modifier shortcut.
--
--   f       = toggle fill (press again to restore previous frame)
--   1 / 2 / 3 = top / middle / bottom third (vertical = stacked rows)
--   q / w   = top / bottom half (vertical = stacked rows)
--   a / s   = left / right half (horizontal = side-by-side cols)
--   z / x   = left / right two-thirds (horizontal = side-by-side cols)
--   h       = home (re-run placement pass)
--   i       = arrange iTerm2 on its current displays, ladder beside Juggler on main and tile on the sides
--   j       = ladder all iTerm2 windows on the focused screen, most tabs widest, every title bar visible
--   v       = join the clipboard's wrapped lines into one line, then paste
--   p       = point accurate: zoom Device Hub's simulator so 1 iOS point = 1 Mac point

-- iTerm2 sometimes pins a window's minimum size at its current grid: every
-- smaller setFrame or edge drag snaps back while growing still works. Setting
-- the grid smaller over AppleScript clears the pin (the AX window id is also
-- iTerm2's AppleScript window id). "Stuck" = asked to shrink, didn't move at
-- all, and is still well over the request, so a window that merely hits its
-- real minimum on the way down doesn't trigger it.
local ITERM_APP = "iTerm2"
local UNSTICK_SLOP = 40   -- two text rows; char-grid snapping stays under this

local function stuckDims(before, want, got)
  local function stuck(b, w, g)
    return w < b - UNSTICK_SLOP and g > w + UNSTICK_SLOP and math.abs(g - b) <= UNSTICK_SLOP
  end
  return { rows = stuck(before.h, want.h, got.h), columns = stuck(before.w, want.w, got.w) }
end

local function unstickScript(id, stuck)
  local sets = {}
  if stuck.rows then sets[#sets + 1] = "set rows of s to 10" end
  if stuck.columns then sets[#sets + 1] = "set columns of s to 20" end
  return string.format([[
tell application "iTerm2"
  set s to current session of current tab of (first window whose id is %d)
  %s
end tell]], id, table.concat(sets, "\n  "))
end

-- Callers own setFrameCorrectness, as with a bare setFrame.
local function setFrameUnstuck(win, frame)
  local before = win:frame()
  win:setFrame(frame, 0)
  local app, id = win:application(), win:id()
  if not (app and id and app:name() == ITERM_APP) then return end
  local got = win:frame()
  local stuck = stuckDims(before, frame, got)
  if not (stuck.rows or stuck.columns) then return end
  local ok = hs.osascript.applescript(unstickScript(id, stuck))
  win:setFrame(frame, 0)
  local now = win:frame()
  print(string.format("unstick %q: wanted %.0fx%.0f, got %.0fx%.0f, after fix %.0fx%.0f (applescript ok=%s)",
    win:title(), frame.w, frame.h, got.w, got.h, now.w, now.h, tostring(ok)))
end

local function place(fx, fy, fw, fh)
  return function()
    local win = hs.window.focusedWindow()
    if not win or not win:isStandard() then return end
    local sf = win:screen():frame()
    local prev = hs.window.setFrameCorrectness
    hs.window.setFrameCorrectness = false
    setFrameUnstuck(win, {
      x = sf.x + sf.w * fx,
      y = sf.y + sf.h * fy,
      w = sf.w * fw,
      h = sf.h * fh,
    })
    hs.window.setFrameCorrectness = prev
  end
end

-- Hyper+f toggles fill: fill the screen, or — if the window is already filled
-- — restore whatever frame it had before. preFillFrame remembers that frame
-- per window id. "Already filled" = within FILL_SLOP of the screen frame
-- (iTerm2 snaps to char cells, so a filled window never lands exact), so if
-- you've since moved the window elsewhere, f fills again instead of restoring.
local preFillFrame = {}
local FILL_SLOP = 20

local function toggleFill()
  local win = hs.window.focusedWindow()
  if not win or not win:isStandard() then return end
  local id = win:id()
  local target, f = win:screen():frame(), win:frame()
  local filled = math.abs(f.x - target.x) <= FILL_SLOP
     and math.abs(f.y - target.y) <= FILL_SLOP
     and math.abs(f.w - target.w) <= FILL_SLOP
     and math.abs(f.h - target.h) <= FILL_SLOP
  local prev = hs.window.setFrameCorrectness
  hs.window.setFrameCorrectness = false
  if filled and id and preFillFrame[id] then
    setFrameUnstuck(win, preFillFrame[id])
    preFillFrame[id] = nil
  else
    if id then preFillFrame[id] = f end
    setFrameUnstuck(win, target)
  end
  hs.window.setFrameCorrectness = prev
end

-- Hyper+j gathers every iTerm2 window onto the focused window's screen and
-- lays them out as a staircase, ordered by tab count: the window with the
-- most tabs bottom-left at full width, the fewest flush with the top.
-- Steps move up and right, shrinking if space is tight. Ties keep their
-- current front-to-back order. The focused window is brought back to the
-- front after stacking.
local LADDER_STEP_Y = 32   -- iTerm2 title bar height (its tab bar starts 31px down, measured)
local LADDER_STEP_X = 120  -- wider than the traffic lights (~70px), so the strip has room to click

-- Rank 1 = frontmost (bottom-left), rank n = backmost (top-right).
local function ladderFrame(sf, n, rank)
  local stepX = math.min(LADDER_STEP_X, sf.w / n)
  local stepY = math.min(LADDER_STEP_Y, sf.h / n)
  return {
    x = sf.x + (rank - 1) * stepX,
    y = sf.y + (n - rank) * stepY,
    w = sf.w - (rank - 1) * stepX,
    h = sf.h - (n - rank) * stepY,
  }
end

-- iTerm2's AppleScript window id is the same number as hs.window:id().
-- "count of tabs of every window" sums across windows, hence the loop.
local function itermTabCounts()
  local ok, rows = hs.osascript.applescript([[tell application "iTerm2"
    set out to {}
    repeat with w in windows
      set end of out to {id of w, count of tabs of w}
    end repeat
    return out
  end tell]])
  local counts = {}
  for _, row in ipairs(ok and rows or {}) do counts[row[1]] = row[2] end
  return counts
end

-- Most tabs first; ties (and every window, if the AppleScript call failed)
-- keep the given front-to-back order.
local function byTabCount(wins, counts)
  local zorder = {}
  for i, win in ipairs(wins) do zorder[win:id()] = i end
  local sorted = hs.fnutils.copy(wins)
  table.sort(sorted, function(a, b)
    local ca, cb = counts[a:id()] or 0, counts[b:id()] or 0
    if ca ~= cb then return ca > cb end
    return zorder[a:id()] < zorder[b:id()]
  end)
  return sorted
end

local function orderedItermWindows()
  return hs.fnutils.filter(hs.window.orderedWindows(), function(win)
    local app = win:application()
    return win:isStandard() and app ~= nil and app:name() == ITERM_APP
  end)
end

local function ladderWindows()
  local focused = hs.window.focusedWindow()
  local screen = focused and focused:screen() or hs.screen.mainScreen()
  local wins = orderedItermWindows()
  if #wins == 0 then return end
  wins = byTabCount(wins, itermTabCounts())

  local sf = screen:frame()
  local prev = hs.window.setFrameCorrectness
  hs.window.setFrameCorrectness = false
  for rank, win in ipairs(wins) do
    setFrameUnstuck(win, ladderFrame(sf, #wins, rank))
  end
  hs.window.setFrameCorrectness = prev

  for i = #wins, 1, -1 do wins[i]:raise() end
  local stayIn = hs.fnutils.find(wins, function(win)
    return focused ~= nil and win:id() == focused:id()
  end)
  ;(stayIn or wins[1]):focus()
end

-- Forward-declared so the Hyper+H binding below can call it; the actual
-- definition lives further down with the rest of the placement code.
local homeAllManagedWindows

local HYPER = { "cmd", "alt", "ctrl", "shift" }

-- Wraps each action with the Accessibility check: placement goes through AX
-- setFrame, which silently no-ops without the Accessibility permission — the
-- hotkey still fires, the window just doesn't move, which reads identically
-- to "the binding is dead". Surface that real failure mode instead of
-- failing mute.
local function bindHyper(key, fn)
  hs.hotkey.bind(HYPER, key, function()
    if not hs.accessibilityState() then
      hs.alert.show("⚠︎ Accessibility is OFF — window placement won't work.\n" ..
                     "System Settings ▸ Privacy & Security ▸ Accessibility ▸ enable Hammerspoon.")
      return
    end
    fn()
  end)
end

bindHyper("f", toggleFill)

bindHyper("1", place(0, 0,     1, 1 / 3))
bindHyper("2", place(0, 1 / 3, 1, 1 / 3))
bindHyper("3", place(0, 2 / 3, 1, 1 / 3))

bindHyper("q", place(0, 0,     1, 1 / 2))
bindHyper("w", place(0, 1 / 2, 1, 1 / 2))

bindHyper("a", place(0,     0, 1 / 2, 1))
bindHyper("s", place(1 / 2, 0, 1 / 2, 1))

bindHyper("z", place(0,     0, 2 / 3, 1))
bindHyper("x", place(1 / 3, 0, 2 / 3, 1))

local homeShortcut = require("home_shortcut")
bindHyper("h", function() homeShortcut.run(hs, setFrameUnstuck, homeAllManagedWindows) end)

bindHyper("j", ladderWindows)

local pointAccurate = require("point_accurate")
bindHyper("p", function() pointAccurate.start(hs) end)

local joinClipboardText = require("clipboard_join").join
local PASTE_WAIT_SECONDS = 1.5
local pastePending = false

local function modifiersHeld()
  local mods = hs.eventtap.checkKeyboardModifiers()
  return mods.cmd or mods.alt or mods.ctrl or mods.shift
end

-- The synthesized ⌘V has to wait for Hyper to be released: with Hyper still
-- held it would arrive as Hyper+V and re-trigger this binding.
hs.hotkey.bind(HYPER, "v", function()
  if pastePending then return end
  local text = hs.pasteboard.getContents()
  if text then hs.pasteboard.setContents(joinClipboardText(text)) end
  if not hs.accessibilityState() then
    hs.alert.show("Clipboard joined — Accessibility off, paste with ⌘V")
    return
  end
  pastePending = true
  local deadline = hs.timer.secondsSinceEpoch() + PASTE_WAIT_SECONDS
  hs.timer.waitUntil(
    function() return not modifiersHeld() or hs.timer.secondsSinceEpoch() > deadline end,
    function()
      pastePending = false
      if modifiersHeld() then
        hs.alert.show("Clipboard joined — paste with ⌘V")
      else
        hs.eventtap.keyStroke({ "cmd" }, "v", 0)
      end
    end,
    0.02)
end)
-- ──────────────────────────────────────────────────────────────────────

-- Reload on save of any .lua under ~/.hammerspoon.
local configWatcher = hs.pathwatcher.new(os.getenv("HOME") .. "/.hammerspoon/", function(files)
  for _, f in ipairs(files) do
    if f:match("%.lua$") then hs.reload(); return end
  end
end):start()

local function findScreen(name)
  if not name or name == "" then return nil end
  for _, s in ipairs(hs.screen.allScreens()) do
    if s:name() == name then return s end
  end
  return nil
end

-- Placement helpers — each takes a screen frame and returns the target
-- window frame. Project convention: "vertical" = stacked rows, "horizontal"
-- = side-by-side cols.
local function centeredWithMargin(sf)
  return {
    x = sf.x + sf.w * MARGIN_FRAC,
    y = sf.y + sf.h * MARGIN_FRAC,
    w = sf.w * (1 - 2 * MARGIN_FRAC),
    h = sf.h * (1 - 2 * MARGIN_FRAC),
  }
end

local function leftDock(width)
  return function(sf)
    return { x = sf.x, y = sf.y, w = width, h = sf.h }
  end
end

-- The region to the right of a left dock of the given width — full height,
-- fills the remaining width. Pair with leftDock(width) to tile a screen.
local function rightOf(width)
  return function(sf)
    return { x = sf.x + width, y = sf.y, w = sf.w - width, h = sf.h }
  end
end

local function topThird(sf)
  return { x = sf.x, y = sf.y, w = sf.w, h = sf.h / 3 }
end

local function middleThird(sf)
  return { x = sf.x, y = sf.y + sf.h / 3, w = sf.w, h = sf.h / 3 }
end

local function bottomThird(sf)
  return { x = sf.x, y = sf.y + sf.h * 2 / 3, w = sf.w, h = sf.h / 3 }
end

local function topHalf(sf)
  return { x = sf.x, y = sf.y, w = sf.w, h = sf.h / 2 }
end

local function bottomHalf(sf)
  return { x = sf.x, y = sf.y + sf.h / 2, w = sf.w, h = sf.h / 2 }
end

local function leftHalf(sf)
  return { x = sf.x, y = sf.y, w = sf.w / 2, h = sf.h }
end

local function rightHalf(sf)
  return { x = sf.x + sf.w / 2, y = sf.y, w = sf.w / 2, h = sf.h }
end

local function fill(sf)
  return { x = sf.x, y = sf.y, w = sf.w, h = sf.h }
end

-- One step of the Hyper+j staircase, for homing a fixed set of windows into
-- a ladder: rank 1 of n is bottom-left at full width, rank n flush with the top.
local function ladder(n, rank)
  return function(sf) return ladderFrame(sf, n, rank), rank end
end

-- Load ~/.hammerspoon/local.lua for per-machine MAIN_SCREEN_NAME,
-- APP_PLACEMENTS and WINDOW_RULES. Missing file = empty config, no
-- auto-placement (modal still works). See local.lua.example for the API.
local function loadLocalConfig(helpers)
  local chunk = loadfile(hs.configdir .. "/local.lua")
  if not chunk then return {} end
  local ok, fn = pcall(chunk)
  if not ok or type(fn) ~= "function" then
    hs.alert.show("local.lua: expected function(helpers) → cfg, got " .. tostring(fn), 5)
    return {}
  end
  local ok2, cfg = pcall(fn, helpers)
  if not ok2 then
    hs.alert.show("local.lua threw: " .. tostring(cfg), 5)
    return {}
  end
  return cfg or {}
end

local localCfg = loadLocalConfig({
  centeredWithMargin = centeredWithMargin,
  leftDock           = leftDock,
  rightOf            = rightOf,
  topThird           = topThird,
  middleThird        = middleThird,
  bottomThird        = bottomThird,
  topHalf            = topHalf,
  bottomHalf         = bottomHalf,
  leftHalf           = leftHalf,
  rightHalf          = rightHalf,
  fill               = fill,
  ladder             = ladder,
})

local MAIN_SCREEN_NAME = localCfg.main_screen     or ""
local APP_PLACEMENTS   = localCfg.app_placements  or {}
local WINDOW_RULES     = localCfg.window_rules    or {}

-- Apps that take native macOS fullscreen (own Space, AXPosition reports
-- not-settable), where setFrame is a silent no-op — moving one means leaving
-- fullscreen, moving, and re-entering. Per-machine, so the names live in
-- local.lua; the placement function is ignored for these (fullscreen is the
-- whole screen), only its resolved screen is used.
local FULLSCREEN_TO_PLACE = {}
for _, name in ipairs(localCfg.fullscreen_apps or {}) do
  FULLSCREEN_TO_PLACE[name] = true
end

local function ruleMatches(rule, win)
  local app = win:application()
  if not app or app:name() ~= rule.app then return false end
  if rule.titlePattern and not (win:title() or ""):match(rule.titlePattern) then
    return false
  end
  return true
end

-- Apps that ignore AX setFrame unless their window is focused (winit-based —
-- macOS clamps the request otherwise). Their windows need the focus → setFrame
-- dance in Phase 2 of homeAllManagedWindows; every other app is placed
-- instantly and in parallel. Add an app here if its windows don't land on a
-- re-home.
local FOCUS_TO_PLACE = { Neovide = true }

local function appPlacementCandidates(appName)
  local entry = APP_PLACEMENTS[appName]
  if type(entry) == "function" then
    return { { screen = MAIN_SCREEN_NAME, placement = entry } }
  end
  return entry or {}
end

-- Build the ordered candidate list {screen=name, placement=fn} for a
-- window from its first matching WINDOW_RULE, else its APP_PLACEMENTS
-- entry. Each config form normalizes to a list: a window_rule supplies
-- either a `placements` list or a single screen+placement; an app entry
-- is either a bare function (single candidate on MAIN_SCREEN_NAME) or an
-- already-built candidate list.
local function candidatesFor(win)
  for _, rule in ipairs(WINDOW_RULES) do
    if ruleMatches(rule, win) then
      return rule.placements
        or { { screen = rule.screen, placement = rule.placement } }
    end
  end
  local app = win:application()
  return app and appPlacementCandidates(app:name()) or {}
end

-- Resolve which (screen, placement) to use for a given window: the first
-- candidate whose target screen is connected wins. A candidate with its
-- screen omitted/"" resolves to the primary screen (always connected), so
-- a trailing { placement = fill } acts as a catch-all fallback. Returns
-- nil if no candidate's screen is connected.
local function resolveCandidates(candidates)
  for _, c in ipairs(candidates) do
    local screen
    if c.screen and c.screen ~= "" then
      screen = findScreen(c.screen)        -- nil if monitor absent → try next
    else
      screen = hs.screen.primaryScreen()   -- catch-all
    end
    if screen and c.placement then return screen, c.placement end
  end
  return nil, nil
end

local function resolvePlacement(win)
  return resolveCandidates(candidatesFor(win))
end

local function mainLadderArea(screenId, sf)
  local dockScreen, placeDock = resolveCandidates(appPlacementCandidates("Juggler"))
  if not dockScreen or dockScreen:id() ~= screenId then return sf end
  local dock = placeDock(sf)
  if dock.x == sf.x and dock.w > 0 and dock.w < sf.w then
    return rightOf(dock.w)(sf)
  end
  return sf
end

local sideRows = {
  { fill },
  { topHalf, bottomHalf },
  { topThird, middleThird, bottomThird },
}
local thirdSlots = { [topThird] = 1, [middleThird] = 2, [bottomThird] = 3 }
local halfSlots = { [topHalf] = 1, [bottomHalf] = 3 }

local function homeItermSlot(win, screenId, sf, onMain)
  local home, placement = resolvePlacement(win)
  if not home or home:id() ~= screenId then return nil end
  if not onMain then return thirdSlots[placement] or halfSlots[placement] end

  local _, rank = placement(sf)
  if type(rank) == "number" and rank >= 1 and rank % 1 == 0 then return rank end
end

local function assignItermSlots(wins, slotCount, preferred)
  local slots, waiting, overflow = {}, {}, {}
  for _, win in ipairs(wins) do
    local slot = preferred[win]
    if slot and not slots[slot] then
      slots[slot] = win
    else
      waiting[#waiting + 1] = win
    end
  end

  local nextSlot = 1
  for _, win in ipairs(waiting) do
    while slots[nextSlot] do nextSlot = nextSlot + 1 end
    if nextSlot <= slotCount then
      slots[nextSlot] = win
    else
      overflow[#overflow + 1] = win
    end
  end
  return slots, overflow
end

local function itermDisplayLayout(group, screenId, onMain)
  local wins, sf = group.wins, group.frame
  local preferred, slotCount = {}, onMain and #wins or #sideRows
  for _, win in ipairs(wins) do
    local slot = homeItermSlot(win, screenId, sf, onMain)
    if slot then
      preferred[win] = slot
      slotCount = math.max(slotCount, slot)
    end
  end
  if onMain then
    wins = byTabCount(wins, itermTabCounts())
    sf = mainLadderArea(screenId, sf)
  end

  local slots, overflow = assignItermSlots(wins, slotCount, preferred)
  local occupied = {}
  for slot in pairs(slots) do occupied[#occupied + 1] = slot end
  table.sort(occupied)

  local items, rows = {}, sideRows[math.min(#wins, #sideRows)]
  for rank, slot in ipairs(occupied) do
    local frame = onMain and ladderFrame(sf, #wins, rank) or rows[rank](sf)
    items[#items + 1] = { win = slots[slot], frame = frame }
  end

  local nextRow = 1
  for _, win in ipairs(overflow) do
    local row = preferred[win]
    if not row then
      row = nextRow
      nextRow = row % #rows + 1
    end
    items[#items + 1] = { win = win, frame = rows[row](sf) }
  end
  return items
end

local function arrangeItermWindows()
  local focused = hs.window.focusedWindow()
  local main = findScreen(MAIN_SCREEN_NAME) or hs.screen.primaryScreen()
  if not main then return end
  local mainId = main:id()
  local groups = {}
  for _, win in ipairs(orderedItermWindows()) do
    local screen = not win:isFullScreen() and win:screen()
    if screen then
      local id = screen:id()
      local group = groups[id]
      if not group then
        group = { frame = screen:frame(), wins = {} }
        groups[id] = group
      end
      table.insert(group.wins, win)
    end
  end
  local items = {}
  for id, group in pairs(groups) do
    for _, item in ipairs(itermDisplayLayout(group, id, id == mainId)) do
      items[#items + 1] = item
    end
  end
  if #items == 0 then return end

  local prev = hs.window.setFrameCorrectness
  hs.window.setFrameCorrectness = false
  for _, item in ipairs(items) do
    setFrameUnstuck(item.win, item.frame)
  end
  hs.window.setFrameCorrectness = prev

  for i = #items, 1, -1 do items[i].win:raise() end
  if focused and focused:isStandard() then focused:focus() end
end

bindHyper("i", arrangeItermWindows)

-- Union of APP_PLACEMENTS keys and WINDOW_RULES app names. Both the
-- window filter (event subscription) and homeAllManagedWindows (initial /
-- screen-change pass) iterate this list.
local managedAppNames = {}
do
  local seen = {}
  for name in pairs(APP_PLACEMENTS) do
    if not seen[name] then table.insert(managedAppNames, name); seen[name] = true end
  end
  for _, rule in ipairs(WINDOW_RULES) do
    if not seen[rule.app] then table.insert(managedAppNames, rule.app); seen[rule.app] = true end
  end
end

-- Ids of windows already auto-placed, so the per-window path places each
-- once and leaves manual resizes / title changes alone. Bulk passes ignore
-- this (always re-home) but refresh it. Cleared on windowDestroyed.
local placedWindows = {}
local thirdsLayout = require("thirds_layout")
local fullscreenPlacer = require("fullscreen_placement").new(resolvePlacement, function(id)
  placedWindows[id] = true
end)

-- Sequenced focus → setFrame for FOCUS_TO_PLACE windows, then hand focus
-- back to `prev`. Async and one window at a time: focus() ends in an
-- asynchronous app activation, so concurrent calls race and a setFrame
-- fired in the same tick lands before the focus has taken effect. This is
-- the only path that touches focus at all, so it's the only one that has
-- anything to restore.
local function placeViaFocus(items, prev)
  local function step(i)
    if i > #items then
      if prev and prev:isStandard() then prev:focus() end
      return
    end
    local it = items[i]
    if not it.win:isStandard() then return step(i + 1) end
    it.win:focus()
    hs.timer.doAfter(0.05, function()
      if it.win:isStandard() then it.win:setFrame(it.frame, 0) end
      hs.timer.doAfter(0.05, function() step(i + 1) end)
    end)
  end
  step(1)
end

local function managedPlacementItems(extraWindow)
  -- Build a name → true set for O(1) exact matching. We can't use
  -- hs.application.get(name) here: it only takes one arg (the second,
  -- "exact", is silently dropped) and dispatches a substring search,
  -- so "Code" would also match "Xcode", and the empty-result/window-
  -- fallback path can return non-application objects that lack
  -- :allWindows.
  local wanted = {}
  for _, name in ipairs(managedAppNames) do wanted[name] = true end

  local allManaged, managedIds = {}, {}
  for _, app in ipairs(hs.application.runningApplications()) do
    local name = app:name()
    if name and wanted[name] then
      for _, win in ipairs(app:allWindows()) do
        local id = win:id()
        if win:isStandard() and id then
          table.insert(allManaged, win)
          managedIds[id] = true
        end
      end
    end
  end

  if extraWindow and not managedIds[extraWindow:id()] then
    allManaged[#allManaged + 1] = extraWindow
    managedIds[extraWindow:id()] = true
  end

  local orderedWindows = {}
  local handled = {}

  -- 1. Match WINDOW_RULES in specified rule order
  for _, rule in ipairs(WINDOW_RULES) do
    for _, win in ipairs(allManaged) do
      local id = win:id()
      if not handled[id] and ruleMatches(rule, win) then
        handled[id] = true
        table.insert(orderedWindows, win)
      end
    end
  end

  -- 2. Match APP_PLACEMENTS entries next
  for name in pairs(APP_PLACEMENTS) do
    for _, win in ipairs(allManaged) do
      local id = win:id()
      local app = win:application()
      if not handled[id] and app and app:name() == name then
        handled[id] = true
        table.insert(orderedWindows, win)
      end
    end
  end

  -- 3. Any remaining managed windows
  for _, win in ipairs(allManaged) do
    local id = win:id()
    if not handled[id] then
      handled[id] = true
      table.insert(orderedWindows, win)
    end
  end

  local items = {}
  for _, win in ipairs(orderedWindows) do
    local screen, placement = resolvePlacement(win)
    if screen and placement then
      local sf = screen:frame()
      local app = win:application()
      items[#items + 1] = {
        win = win, screenId = screen:id(), screenFrame = sf,
        frame = placement(sf),
        third = not (app and FULLSCREEN_TO_PLACE[app:name()]) and thirdSlots[placement] or nil,
      }
    end
  end
  return items, managedIds
end

-- Re-home every managed window in two phases:
--   1. Native apps — placed, then raised, in two loops. setFrameCorrectness
--      off + 0 duration = a single immediate AX set: no retry jitter, no
--      slide. raise() is kAXRaiseAction on its own — it brings a window
--      forward *without* activating its app, so focus normally stays put
--      and there's nothing to put back. The one exception is a non-managed
--      window holding focus, which raise() can't get past; see the comment
--      at the raise call. Windows are raised in orderedWindows order so the
--      last one ends up on top — but only approximately: each AXRaise is
--      handled on its target app's own run loop, so a burst of them doesn't
--      always settle in call order. Sequencing the raises on timers would
--      make it exact, at the cost of a visibly slower pass.
--   2. FOCUS_TO_PLACE apps — only honor setFrame on the focused window, so
--      these go through placeViaFocus (sequenced, async, focus restored at
--      the end). Usually 0-1 windows.
function homeAllManagedWindows()
  -- Read this FIRST, before any AX call: setFrame on an iTerm2 window can
  -- make that window key all by itself (measured — focus moved from `notes`
  -- to the first window the placement loop touched), so a focused window
  -- read any later is already the wrong one.
  local prev = hs.window.focusedWindow()

  local items, managedIds = managedPlacementItems()
  local frames = thirdsLayout.frames(items)

  -- Phase 1 — place everything, then raise in a second pass. The two loops
  -- can't be merged: interleaving setFrame with raise scrambles the
  -- resulting stack (measured), while a tight run of bare raises lands in
  -- call order. FOCUS_TO_PLACE windows are deferred to Phase 2.
  local deferred, raiseOrder = {}, {}
  local correctness = hs.window.setFrameCorrectness
  hs.window.setFrameCorrectness = false
  for i, item in ipairs(items) do
    local win, frame = item.win, frames[i]
    local id = win:id()
    local app = win:application()
    if app and FULLSCREEN_TO_PLACE[app:name()] then
      if id then placedWindows[id] = nil end
      fullscreenPlacer.start(win, false)
    elseif app and FOCUS_TO_PLACE[app:name()] then
      if id then placedWindows[id] = true end
      deferred[#deferred + 1] = { win = win, frame = frame }
    else
      if id then placedWindows[id] = true end
      setFrameUnstuck(win, frame)
      raiseOrder[#raiseOrder + 1] = win
    end
  end
  hs.window.setFrameCorrectness = correctness

  -- Where focus should end up: on the window that already had it if we
  -- manage that window, otherwise on the top of the stack we're about to
  -- build. The second case is a deliberate steal, and it's unavoidable:
  -- raise() cannot lift a window above the focused one — macOS keeps the
  -- frontmost app's key window on top, so a raised window lands directly
  -- underneath it (measured; focus-everything-then-restore doesn't beat
  -- this either, it just puts the blocker back on top). Leave focus on an
  -- unmanaged window and it goes on covering the whole layout.
  local keepFocus = prev and prev:id() and managedIds[prev:id()]
  local target = keepFocus and prev or raiseOrder[#raiseOrder]

  -- Raising a sibling window of the frontmost app hands key status to that
  -- sibling — focus moves with nothing here ever calling focus(). Don't
  -- fight that with a timer (a pin afterwards races the drift and loses
  -- about half the time, measured); steer it instead, by raising the target
  -- LAST so the window that ends up key is the one we wanted focused. It
  -- ends up on top too, which is right: the focused window belongs there.
  if target and target:id() then
    for i, win in ipairs(raiseOrder) do
      if win:id() == target:id() then
        table.remove(raiseOrder, i)
        raiseOrder[#raiseOrder + 1] = win
        break
      end
    end
  end

  local function pin()
    if target and target:isStandard() then target:focus() end
  end

  local function raiseAll()
    for _, win in ipairs(raiseOrder) do win:raise() end
    -- Claim focus in the same tick as the raises, not from a timer: these
    -- are all AX messages to the same app, so an in-tick focus is queued
    -- behind the raises and wins. A timer instead races the drift and loses
    -- about half the time (measured). The later pin is belt and braces for
    -- when the drift lands even later, or when the last-raised app can't
    -- take key status at all (Juggler doesn't).
    pin()
    hs.timer.doAfter(0.3, function()
      pin()
      if #deferred > 0 then placeViaFocus(deferred, target) end
    end)
  end

  -- Clear the blocker first when there is one: the raises only outrank it
  -- once its app has stopped being frontmost, and that activation is async.
  if target and not keepFocus then
    target:focus()
    hs.timer.doAfter(0.1, raiseAll)
  else
    raiseAll()
  end
end

-- Place a managed window once, then never again (placedWindows). Placing
-- once is what tames the old iTerm2 feedback loop (setFrame → char-grid snap
-- → redraw → title change → re-place → …): the re-fired event finds the
-- window already placed and returns. No id = untrackable, so leave it alone.
local function placeWindow(win)
  if not win or not win:isStandard() then return end
  local id = win:id()
  if not id or placedWindows[id] then return end
  local screen, placement = resolvePlacement(win)
  if not (screen and placement) then return end
  local app = win:application()
  if app and FULLSCREEN_TO_PLACE[app:name()] then
    fullscreenPlacer.start(win, true)
    return
  end
  local prev = hs.window.focusedWindow()
  local items = { { win = win, frame = placement(screen:frame()) } }
  if thirdSlots[placement] then
    items = {}
    for _, item in ipairs(managedPlacementItems(win)) do
      if item.third and item.screenId == screen:id() then
        items[#items + 1] = item
      end
    end
  end
  local frames = thirdsLayout.frames(items)
  -- Mark the whole group before resizing can emit another title event.
  for _, item in ipairs(items) do placedWindows[item.win:id()] = true end
  local deferred = {}
  local correctness = hs.window.setFrameCorrectness
  hs.window.setFrameCorrectness = false
  for i, item in ipairs(items) do
    local itemApp = item.win:application()
    if itemApp and FOCUS_TO_PLACE[itemApp:name()] then
      deferred[#deferred + 1] = { win = item.win, frame = frames[i] }
    else
      setFrameUnstuck(item.win, frames[i])
    end
  end
  hs.window.setFrameCorrectness = correctness
  if #deferred > 0 then
    placeViaFocus(deferred, prev)
  elseif thirdSlots[placement] and prev and prev:isStandard() then
    prev:focus()
  end
  -- Deliberately no raise() here. A window that just appeared is already in
  -- front, and this path also fires on the first title change of every
  -- existing window (so: for all of them right after a reload) — raising
  -- there hands key status to whichever window went last, which stole focus
  -- out from under the bulk pass. Bringing the layout forward is the bulk
  -- pass's job.
end

-- Bulk placement (every managed window at once) runs on three triggers:
--   1. The 0.5s post-load timer below (initial pass).
--   2. screen.watcher (monitor connected/disconnected/reconfigured).
--   3. caffeinate.watcher systemDidWake (after sleep).
-- Per-window placement (placeWindow) additionally runs as windows appear
-- and get titled, via the window filter further below.
local wakeWatcher = hs.caffeinate.watcher.new(function(event)
  if event == hs.caffeinate.watcher.systemDidWake then
    homeAllManagedWindows()
  end
end):start()

local screenWatcher = hs.screen.watcher.new(function()
  local names = {}
  for _, s in ipairs(hs.screen.allScreens()) do
    table.insert(names, s:name())
  end
  local joined = table.concat(names, " | ")
  print("screens: " .. joined)
  hs.alert.show("screens: " .. joined, 3)
  homeAllManagedWindows()
end):start()

-- Place windows as they appear. Also on titleChanged: title-pattern rules
-- only match after iTerm2 sets the title (post-windowCreated). placeWindow's
-- once-only guard keeps these frequent events from re-homing resized windows.
-- Local to avoid GC, like the watchers. No config → no filter.
local managedFilter
if #managedAppNames > 0 then
  managedFilter = hs.window.filter.new(managedAppNames)
  local function onManagedWindow(win) placeWindow(win) end
  managedFilter:subscribe(hs.window.filter.windowCreated,      onManagedWindow)
  managedFilter:subscribe(hs.window.filter.windowVisible,      onManagedWindow)
  managedFilter:subscribe(hs.window.filter.windowTitleChanged, onManagedWindow)
  managedFilter:subscribe(hs.window.filter.windowDestroyed, function(win)
    local id = win and win:id()
    if id then
      placedWindows[id] = nil
      fullscreenPlacer.cancel(id)
    end
  end)
end

-- Defer initial pass so hs.application's registry is fully populated.
-- Exposed as a global for hs.ipc, so a re-home can be triggered from a
-- shell (`hs -c "homeWindows()"`) without the Hyper chord. Testing any of
-- this through hs.reload() instead is misleading: a reload empties
-- placedWindows, so every managed window re-places on its next title
-- change, and that burst moves focus around before the bulk pass runs.
_G.homeWindows = homeAllManagedWindows

hs.timer.doAfter(0.5, homeAllManagedWindows)

-- Placement is all AX setFrame, which silently no-ops without the Accessibility
-- permission — a common post-update / post-reboot regression where hotkeys keep
-- firing but nothing moves. Announce it on load instead of failing mute; this
-- (not Secure Input) is the actual "auto-layout stopped working" cause. Plain
-- hs.accessibilityState() only reads the state — it does not prompt.
if not hs.accessibilityState() then
  hs.alert.show("⚠︎ Hammerspoon lacks Accessibility — window placement disabled.\n" ..
                "System Settings ▸ Privacy & Security ▸ Accessibility ▸ enable Hammerspoon.", 6)
else
  hs.alert.show("Hammerspoon loaded")
end
