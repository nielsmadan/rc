local M = {}

local BUNDLE_ID = "com.apple.dt.Devices"
local COMPACT_BUTTON = "Switch to compact window"
local SCREEN_SUBROLE = "iOSContentGroup"
local TOLERANCE = 0.001
local MAX_STEPS = 8
local OVERSHOOT = 32
local MIN_DRAG = 2
local STILL_CHECKS = 10
local STILL_INTERVAL = 0.1
local NUDGES = { -1, 1, -2, 2 }
local SETTLE_SECONDS = 0.35
local MODIFIER_WAIT_SECONDS = 1.5
local TOO_BIG = "Point accurate: the device doesn't fit on this display; move it to a taller one or hide its bezel (View ▸ Hide Product Bezels)"

-- "haufe-dev1 iPhone 16 (26.5) – iOS 26.5" → name, runtime label.
function M.parseTitle(title)
  local name, runtime = (title or ""):match("^(.-) – (.+)$")
  return name or title, runtime
end

-- "com.apple.CoreSimulator.SimRuntime.iOS-26-5" → "iOS 26.5".
function M.runtimeLabel(key)
  local platform, version = key:match("SimRuntime%.(%a+)%-(.+)$")
  return platform and (platform .. " " .. version:gsub("%-", ".")) or key
end

function M.findUdid(devicesByRuntime, name, runtime)
  local matches = {}
  for key, devices in pairs(devicesByRuntime) do
    for _, d in ipairs(devices) do
      if d.state == "Booted" and d.name == name then
        matches[#matches + 1] = { udid = d.udid, runtime = M.runtimeLabel(key) }
      end
    end
  end
  for _, m in ipairs(matches) do
    if m.runtime == runtime then return m.udid end
  end
  return matches[1] and matches[1].udid
end

-- Short and long side of the device screen in iOS points.
function M.pointSize(env)
  local w, h, scale = tonumber(env.width), tonumber(env.height), tonumber(env.scale)
  if not (w and h and scale and scale > 0) then return nil end
  return { short = math.min(w, h) / scale, long = math.max(w, h) / scale }
end

-- Device Hub draws the screen at a slightly different aspect ratio than the
-- device (394.5 × 852.3 for a 393 × 852 iPhone), so no size makes both sides
-- exact; this averages the two scales to split the difference.
function M.scale(drawn, device)
  return (drawn.short / device.short + drawn.long / device.long) / 2
end

-- Window width that should give `target` content, by the secant through the
-- last two samples, or proportional scaling from a single one.
function M.nextWidth(samples, target)
  local last, prev = samples[#samples], samples[#samples - 1]
  local slope = last.content / last.win
  if prev and prev.win ~= last.win and prev.content ~= last.content then
    slope = (last.content - prev.content) / (last.win - prev.win)
  end
  return last.win + (target - last.content) / slope
end

-- Top-left that keeps a window of `size` on `screen`, preferring its current
-- spot; nil when it cannot fit at all.
function M.fitTopLeft(frame, size, screen)
  if size.w > screen.w or size.h > screen.h then return nil end
  return {
    x = math.max(screen.x, math.min(frame.x, screen.x + screen.w - size.w)),
    y = math.max(screen.y, math.min(frame.y, screen.y + screen.h - size.h)),
  }
end

-- `size` shrunk, aspect kept, until it fits on `display`, and whether that
-- was needed: macOS stops a window from growing taller than its display.
function M.fitSize(size, display)
  local k = math.min(1, display.w / size.w, display.h / size.h)
  return { w = size.w * k, h = size.h * k }, k < 1
end

function M.isStill(frames)
  for i = 2, #frames do
    if frames[i].w ~= frames[1].w or frames[i].h ~= frames[1].h then return false end
  end
  return true
end

local function contains(f, p)
  return p.x >= f.x and p.x < f.x + f.w and p.y >= f.y and p.y < f.y + f.h
end

local function findElement(root, pred, depth)
  depth = depth or 0
  if depth > 12 then return nil end
  if pred(root) then return root end
  for _, child in ipairs(root:attributeValue("AXChildren") or {}) do
    local hit = findElement(child, pred, depth + 1)
    if hit then return hit end
  end
end

local function deviceScreen(hs, win)
  local ax = hs.axuielement
  local el = findElement(ax.windowElement(win), function(e)
    return e:attributeValue("AXSubrole") == SCREEN_SUBROLE
  end)
  local f = el and el:attributeValue("AXFrame")
  return f and { short = math.min(f.w, f.h), long = math.max(f.w, f.h) }
end

local function compactButton(hs, win)
  return findElement(hs.axuielement.windowElement(win), function(e)
    return e:attributeValue("AXDescription") == COMPACT_BUTTON
  end)
end

-- After an Xcode update, the first xcrun call runs Xcode's first-launch
-- install, which restarts CoreSimulatorService and shuts down every booted
-- simulator. So this checks for that first and calls the tools directly.
local function simulatorPoints(hs, title)
  local name, runtime = M.parseTitle(title)
  local developer = (hs.execute("/usr/bin/xcode-select -p") or ""):match("%S+")
  if not developer then return nil, "xcode-select has no developer directory" end
  local _, ready = hs.execute(developer .. "/usr/bin/xcodebuild -checkFirstLaunchStatus")
  if not ready then
    return nil, "Xcode's first-launch install is pending and would shut down every simulator; run xcodebuild -runFirstLaunch first"
  end
  local simctl = developer .. "/usr/bin/simctl"
  local json = hs.execute(simctl .. " list devices booted -j")
  local ok, list = pcall(hs.json.decode, json)
  if not (ok and list and list.devices) then return nil, "simctl list failed" end
  local udid = M.findUdid(list.devices, name, runtime)
  if not udid then return nil, "no booted simulator named " .. tostring(name) end
  local function getenv(var)
    return (hs.execute(simctl .. " getenv " .. udid .. " SIMULATOR_MAINSCREEN_" .. var) or ""):match("%S+")
  end
  local size = M.pointSize({ width = getenv("WIDTH"), height = getenv("HEIGHT"), scale = getenv("SCALE") })
  if not size then return nil, "could not read the screen size of " .. name end
  return size
end

-- Resizing the compact window is the only continuous zoom Device Hub offers,
-- and it ignores programmatic resizes, so this drags the bottom-right corner.
-- The press is synthetic and lands on whatever is drawn there, so it only goes
-- ahead when that corner is on `display` and Device Hub is what's under it.
local function dragCorner(hs, win, dw, dh, display)
  local f = win:frame()
  local from = { x = f.x + f.w - 1, y = f.y + f.h - 1 }
  local focused = hs.window.focusedWindow()
  if not (focused and focused:id() == win:id()) then return "Device Hub lost focus" end
  if not contains(display, from) then return "the window's corner is off its display" end
  local hit = hs.axuielement.systemElementAtPosition(from.x, from.y)
  if not (hit and hit:pid() == win:application():pid()) then
    return "another window covers the window's corner"
  end
  local E = hs.eventtap.event
  local saved = hs.mouse.absolutePosition()
  local function post(kind, point)
    E.newMouseEvent(kind, point):setFlags({}):post()
  end
  post(E.types.leftMouseDown, from)
  hs.timer.usleep(40000)
  for i = 1, 4 do
    post(E.types.leftMouseDragged, { x = from.x + dw * i / 4, y = from.y + dh * i / 4 })
    hs.timer.usleep(15000)
  end
  post(E.types.leftMouseUp, { x = from.x + dw, y = from.y + dh })
  hs.mouse.absolutePosition(saved)
end

local function modifiersHeld(hs)
  local mods = hs.eventtap.checkKeyboardModifiers()
  return mods.cmd or mods.alt or mods.ctrl or mods.shift
end

local busy = false

function M.start(hs, log)
  log = log or print
  if busy then return end
  local app = hs.application.get(BUNDLE_ID)
  local focused = hs.window.focusedWindow()
  local win = focused and focused:application() == app and focused or (app and app:mainWindow())
  if not win then
    hs.alert.show("Point accurate: no Device Hub window")
    return
  end
  hs.axuielement.applicationElement(app):setTimeout(1)
  busy = true

  local function finish(message)
    busy = false
    log(message)
    hs.alert.show(message)
  end

  local target, display, samples = nil, nil, {}

  local function report()
    local screen = deviceScreen(hs, win)
    if not screen then return finish("Point accurate: no device screen in " .. win:title()) end
    finish(string.format("Point accurate: %.1f × %.1f pt (device %g × %g)",
      screen.short, screen.long, target.short, target.long))
  end

  local function resize(size)
    local frame = win:frame()
    local room = { w = math.max(frame.w, size.w), h = math.max(frame.h, size.h) }
    local topLeft = M.fitTopLeft(frame, { w = room.w + OVERSHOOT, h = room.h + OVERSHOOT }, display)
      or M.fitTopLeft(frame, room, display)
    if not topLeft then return TOO_BIG end
    if topLeft.x ~= frame.x or topLeft.y ~= frame.y then
      win:setTopLeft(topLeft)
      frame = win:frame()
    end
    local err = dragCorner(hs, win, size.w - frame.w, size.h - frame.h, display)
    if err then return "Point accurate: " .. err end
  end

  local function watchStill(callback)
    local frames = {}
    local timer
    timer = hs.timer.doEvery(STILL_INTERVAL, function()
      frames[#frames + 1] = win:frame()
      if #frames < STILL_CHECKS then return end
      timer:stop()
      callback(M.isStill(frames))
    end)
  end

  -- At some sizes Device Hub's aspect lock never settles and the window keeps
  -- flipping between two widths a pixel apart; a nearby size holds still.
  local function settle(base, attempt)
    watchStill(function(still)
      if still then return report() end
      if attempt == #NUDGES then return finish("Point accurate: Device Hub keeps resizing the window") end
      local frame = win:frame()
      local width = base + NUDGES[attempt + 1]
      log(string.format("win %.0fx%.0f won't hold still, nudging to width %d", frame.w, frame.h, width))
      local err = resize({ w = width, h = frame.h * width / frame.w })
      if err then return finish(err) end
      hs.timer.doAfter(SETTLE_SECONDS, function() settle(base, attempt + 1) end)
    end)
  end

  local function step()
    local screen = deviceScreen(hs, win)
    if not screen then return finish("Point accurate: no device screen in " .. win:title()) end
    local frame = win:frame()
    local scale = M.scale(screen, target)
    samples[#samples + 1] = { win = frame.w, content = scale }
    log(string.format("win %.0fx%.0f screen %.2fx%.2f scale %.4f", frame.w, frame.h, screen.short, screen.long, scale))
    local width = M.nextWidth(samples, 1)
    local size, capped = M.fitSize({ w = width, h = frame.h * width / frame.w }, display)
    if capped and size.w - frame.w < MIN_DRAG then return finish(TOO_BIG) end
    width = size.w
    local stalled = #samples > 1 and samples[#samples - 1].win == frame.w
    if math.abs(scale - 1) <= TOLERANCE or math.abs(width - frame.w) < 0.5 or stalled or #samples > MAX_STEPS then
      return settle(frame.w, 0)
    end
    -- A drag under about 2px never starts a resize.
    if math.abs(width - frame.w) < MIN_DRAG then
      width = frame.w + (width > frame.w and MIN_DRAG or -MIN_DRAG)
    end
    local err = resize({ w = width, h = frame.h * width / frame.w })
    if err then return finish(err) end
    hs.timer.doAfter(SETTLE_SECONDS, step)
  end

  local function begin()
    local button = compactButton(hs, win)
    local title = win:title()
    local size, err = simulatorPoints(hs, title)
    if not size then return finish("Point accurate: " .. err) end
    target = size
    if not button then
      win:focus()
      display = win:screen():frame()
      return hs.timer.doAfter(0.2, step)
    end
    button:performAction("AXPress")
    hs.timer.doAfter(0.8, function()
      win = hs.window.focusedWindow()
      if not (win and win:application() == app and win:title() == title) then
        return finish("Point accurate: compact window didn't open")
      end
      display = win:screen():frame()
      step()
    end)
  end

  local deadline = hs.timer.secondsSinceEpoch() + MODIFIER_WAIT_SECONDS
  hs.timer.waitUntil(
    function() return not modifiersHeld(hs) or hs.timer.secondsSinceEpoch() > deadline end,
    function()
      if modifiersHeld(hs) then return finish("Point accurate: release the modifiers and retry") end
      begin()
    end,
    0.02)
end

return M
