"""
MECHANIC op on its own (#64): mods/ZombieBridge/42/media/lua/client/ZBB_OpsMechanic.lua
against stubs of the vehicle part menu (ISVehiclePartMenu.onUninstallPart /
onInstallPart, BaseVehicle:canUninstallPart / canInstallPart), 42.22.2.

    python tools/test_op_mechanic.py
"""
import json

from op_harness import Harness, X, Y

LUA = r"""
_PLAYER.getPlayerNum = function() return 0 end
_CANU, _CANI = true, true
function _part(id, item, types, removable)
    local pt = { _id = id, _item = item }
    pt.getId = function() return id end
    pt.getInventoryItem = function(self) return self._item end
    pt.getItemType = function() return _list(types or {}) end
    pt.getTable = function(_, k)
        if removable == false then return nil end
        return { area = "Engine" }
    end
    return pt
end
_BATT = _part("Battery", _item("Base.CarBattery1", 10), { "Base.CarBattery1", "Base.CarBattery2" })
_TIRE = _part("TireFrontLeft", nil, { "Base.OldTire1" })
_SEAT = _part("SeatFrontLeft", _item("Base.NormalCarSeat1", 15), {}, false)
_CAR = { _parts = { _BATT, _TIRE, _SEAT } }
_CAR.getPartById = function(self, id) for _, p in ipairs(self._parts) do if p._id == id then return p end end return nil end
_CAR.getPartCount = function(self) return #self._parts end
_CAR.getPartByIndex = function(self, i) return self._parts[i + 1] end
_CAR.canUninstallPart = function() return _CANU end
_CAR.canInstallPart = function() return _CANI end
_CAR.getX = function() return _X + 4.2 end
_CAR.getY = function() return _Y + 1.6 end
_CAR.getScriptName = function() return "Base.CarNormal" end
for i, p in ipairs(_CAR._parts) do p.getVehicle = function() return _CAR end end
-- the car covers 2 x 4 squares east of Tom
local CAR_SQ = {}
for dx = 4, 5 do for dy = 0, 3 do CAR_SQ[(math.floor(_X) + dx) .. "," .. (math.floor(_Y) + dy)] = true end end
local sq0 = _sq
function _sq(x, y, z)
    local s = sq0(x, y, z)
    s.getVehicleContainer = function(self) return CAR_SQ[self._x .. "," .. self._y] and _CAR or nil end
    return s
end
-- ISVehiclePartMenu: tools to hand, path to the part's area, then the action
ISVehiclePartMenu = {
    onUninstallPart = function(p, part)
        if not _REACH then return end
        ISTimedActionQueue.add(_mk("ISPathFindAction"))
        ISTimedActionQueue.add(_mk("ISUninstallVehiclePart", { _part = part,
            perform = function() part._item = nil end }))
    end,
    onInstallPart = function(p, part, item)
        if not _REACH then return end
        ISTimedActionQueue.add(_mk("ISPathFindAction"))
        ISTimedActionQueue.add(_mk("ISInstallVehiclePart", { _part = part, _it = item,
            perform = function() part._item = item end }))
    end }
"""

h = Harness(LUA)
L = h.lua
print("=== mechanic op (ZBB_OpsMechanic.lua) ===")
CX, CY = X + 4, Y + 1           # a square the car covers

st = h.run([{"op": "mechanic", "x": X - 6, "y": Y, "part": "Battery", "act": "uninstall"}])
h.check("no car there -> failed 'no_vehicle_there'", st == ["failed|no_vehicle_there"], str(st))
st = h.run([{"op": "mechanic", "x": CX, "y": CY, "part": "Wings", "act": "uninstall"}])
h.check("a part the car lacks -> failed 'no_part:Wings'", st == ["failed|no_part:Wings"], str(st))
st = h.run([{"op": "mechanic", "x": X + 2, "y": Y, "part": "Battery", "act": "uninstall"}])
h.check("x,y two squares off the car -> the nearest car within 3 is used", st and st[0].split("|")[0] in ("queued", "running"), str(st))
L.execute("_CANU = false")
st = h.run([{"op": "mechanic", "x": CX, "y": CY, "part": "Battery", "act": "uninstall"}])
h.check("no screwdriver / skill / manual (canUninstallPart false) -> failed 'cannot_uninstall'",
        st[0].startswith("failed|cannot_uninstall"), str(st))
L.execute("_CANU = true")
st = h.run([{"op": "mechanic", "x": CX, "y": CY, "part": "SeatFrontLeft", "act": "uninstall"}])
h.check("a part with no uninstall table -> failed 'not_removable'", st == ["failed|not_removable"], str(st))
st = h.run([{"op": "mechanic", "x": CX, "y": CY, "part": "Battery", "act": "uninstall"}])
h.check("battery: ISVehiclePartMenu.onUninstallPart -> path to the part, ISUninstallVehiclePart",
        h.queue_types() == ["ISPathFindAction", "ISUninstallVehiclePart"]
        and L.eval("_QUEUE[2]._part == _BATT"), str((st, h.queue_types())))
h.finish(True)
h.finish(True)
h.check("completed when it performs; the battery is off the car",
        h.status() == ["completed|nil"] and L.eval("_BATT._item == nil"), str(h.status()))
st = h.run([{"op": "mechanic", "x": CX, "y": CY, "part": "Battery", "act": "uninstall"}])
h.check("again -> completed 'already_removed' (nothing queued)", st == ["completed|already_removed"], str(st))

st = h.run([{"op": "mechanic", "x": CX, "y": CY, "part": "Battery", "act": "install"}])
h.check("install with no battery carried -> failed 'no_part_item_carried'", st == ["failed|no_part_item_carried"], str(st))
L.execute("_INV = { _item('Base.CarBattery2', 10) }")
L.execute("_CANI = false")
st = h.run([{"op": "mechanic", "x": CX, "y": CY, "part": "Battery", "act": "install"}])
h.check("canInstallPart false -> failed 'cannot_install'", st[0].startswith("failed|cannot_install"), str(st))
L.execute("_CANI = true")
st = h.run([{"op": "mechanic", "x": CX, "y": CY, "part": "Battery", "act": "install", "item": "Base.CarBattery1"}])
h.check("item names a type not carried -> failed 'no_part_item_carried'", st == ["failed|no_part_item_carried"], str(st))
st = h.run([{"op": "mechanic", "x": CX, "y": CY, "part": "Battery", "act": "install"}])
h.check("install: the first carried item the part accepts (CarBattery2) -> ISInstallVehiclePart",
        h.queue_types() == ["ISPathFindAction", "ISInstallVehiclePart"]
        and L.eval("_QUEUE[2]._it:getFullType()") == "Base.CarBattery2", str((st, h.queue_types())))
h.finish(True)
L.execute("_BATT._item = _QUEUE[1]._it")    # the server fitted it
h.finish(False)
h.check("stopped, but the part is fitted -> completed 'done_despite_stop'",
        h.status() == ["completed|done_despite_stop"], str(h.status()))
L.execute("_REACH = false")
st = h.run([{"op": "mechanic", "x": CX, "y": CY, "part": "Battery", "act": "uninstall"}])
h.check("no path to the car -> failed 'unreachable'", st == ["failed|unreachable"], str(st))
L.execute("_REACH = true")
st = h.run([{"op": "mechanic", "x": CX, "y": CY, "part": "Battery", "act": "steal"}])
h.check("act 'steal' -> rejected", st[0].startswith("rejected|") and "bad_value:act" in st[0], str(st))
st = h.run([{"op": "repair_vehicle"}])
h.check("repair_vehicle (driving cut) is still out of scope", st[0].startswith("rejected|") and "out_of_scope" in st[0], str(st))

print("=== vision.vehicles ===")
js = L.eval("ZBB.State.EXTRA_VISION.vehicles(_PLAYER, _PLAYER:getCurrentSquare())")
v = json.loads(js)
h.check("the car is listed once, with its script and its parts (fitted or not)",
        len(v) == 1 and v[0]["script"] == "Base.CarNormal"
        and {p["id"]: p["on"] for p in v[0]["parts"]} == {"Battery": True, "TireFrontLeft": False}, js)

h.done("mechanic op")
