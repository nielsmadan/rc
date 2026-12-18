local directory = (debug.getinfo(1, "S").source:match("^@(.*/)") or "./")
local M = dofile(directory .. "point_accurate.lua")

local count = 0
local function check(name, ok)
  assert(ok, "FAIL " .. name)
  count = count + 1
  print("PASS " .. name)
end

local name, runtime = M.parseTitle("haufe-dev1 iPhone 16 (26.5) – iOS 26.5")
check("splits the window title into device name and runtime",
  name == "haufe-dev1 iPhone 16 (26.5)" and runtime == "iOS 26.5")

check("turns a runtime key into its label",
  M.runtimeLabel("com.apple.CoreSimulator.SimRuntime.iOS-27-2") == "iOS 27.2")

local devices = {
  ["com.apple.CoreSimulator.SimRuntime.iOS-26-5"] = {
    { name = "iPhone 17", udid = "A", state = "Booted" },
  },
  ["com.apple.CoreSimulator.SimRuntime.iOS-27-2"] = {
    { name = "iPhone 17", udid = "B", state = "Booted" },
    { name = "iPad Air", udid = "C", state = "Shutdown" },
  },
}
check("picks the booted device whose runtime matches the title",
  M.findUdid(devices, "iPhone 17", "iOS 27.2") == "B")
check("falls back to the only booted device with that name",
  M.findUdid(devices, "iPhone 17", nil) ~= nil)
check("finds no device that is not booted",
  M.findUdid(devices, "iPad Air", "iOS 27.2") == nil)

local size = M.pointSize({ width = "2622", height = "1206", scale = "3.000000" })
check("converts the simulator's pixel size to points, short side first",
  size.short == 402 and size.long == 874)
check("rejects a missing scale", M.pointSize({ width = "1206", height = "2622" }) == nil)

check("averages the two axis scales",
  M.scale({ short = 396, long = 852 }, { short = 393, long = 852 }) == (396 / 393 + 1) / 2)

check("scales proportionally from a single sample",
  M.nextWidth({ { win = 250, content = 200 } }, 400) == 500)
local secant = M.nextWidth({ { win = 250, content = 206.5 }, { win = 265, content = 219.3 } }, 393)
check("follows the secant through the last two samples",
  math.abs(secant - (265 + (393 - 219.3) / (12.8 / 15))) < 1e-9)

local display = { x = 0, y = 25, w = 1000, h = 800 }
local moved = M.fitTopLeft({ x = 700, y = 300 }, { w = 400, h = 600 }, display)
check("moves a growing window back onto its display", moved.x == 600 and moved.y == 225)
local kept = M.fitTopLeft({ x = 100, y = 100 }, { w = 400, h = 600 }, display)
check("keeps a window that already fits", kept.x == 100 and kept.y == 100)
check("refuses a window taller than the display",
  M.fitTopLeft({ x = 0, y = 25 }, { w = 400, h = 900 }, display) == nil)

local fitted, capped = M.fitSize({ w = 1000, h = 1600 }, display)
check("shrinks a size taller than its display to the display's height, aspect kept",
  capped and fitted.h == 800 and fitted.w == 500)
fitted, capped = M.fitSize({ w = 400, h = 640 }, display)
check("keeps a size that fits", not capped and fitted.w == 400 and fitted.h == 640)

check("treats identical frames as still",
  M.isStill({ { w = 461, h = 990 }, { w = 461, h = 990 }, { w = 461, h = 990 } }))
check("sees a window flipping between two widths",
  not M.isStill({ { w = 462, h = 991 }, { w = 463, h = 991 }, { w = 462, h = 991 } }))

return count .. " point accurate tests passed"
