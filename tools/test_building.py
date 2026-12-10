"""
vision.building on its own (#9 loot trial): mods/ZombieBridge/42/media/lua/client/ZBB_Building.lua
against stubs of the game's building API (IsoGridSquare:getBuilding,
IsoBuilding:getDef, BuildingDef, RoomDef; javap 42.22.2).

    python tools/test_building.py
"""
import json

from op_harness import Harness, X, Y

LUA = r"""
-- a 4 x 3 house at X..X+3, Y..Y+2: kitchen (2 squares) and bedroom (2) on the
-- ground floor, an attic upstairs; a garbage bin in the yard (no room)
function _list(t) return { size = function() return #t end, get = function(_, i) return t[i + 1] end } end
function _room(name, z) return { getName = function() return name end, getZ = function() return z end } end
_ROOMS = { _room("kitchen", 0), _room("bedroom", 0), _room("attic", 1) }
_DEF = { getID = function() return 4242 end, getRooms = function() return _list(_ROOMS) end,
    getX = function() return __X end, getY = function() return __Y end,
    getX2 = function() return __X + 4 end, getY2 = function() return __Y + 3 end,
    getW = function() return 4 end, getH = function() return 3 end }
_BLD = { getDef = function() return _DEF end }
function _cont() return { getContainer = function() return {} end } end
_HSQ = {}
function _hsq(x, y, z, room, objs)
    local o = objs or {}
    _HSQ[x .. "," .. y .. "," .. z] = { getRoom = function() return room end, getBuilding = function() return _BLD end,
        getObjects = function() return _list(o) end, isFree = function() return true end }
end
_NOC = { getContainer = function() return nil end }
"""

h = Harness(LUA)
L = h.lua
L.execute(f"__X, __Y = {X}, {Y}")
L.execute(f"""
_hsq({X}, {Y}, 0, "kitchen", {{ _cont(true), _cont(false), _NOC }})   -- fridge searched, counter not, a chair
_hsq({X} + 1, {Y}, 0, "kitchen", {{ _cont(false) }})
_hsq({X} + 2, {Y}, 0, "bedroom", {{ _cont(true) }})
_hsq({X} + 3, {Y} + 2, 0, nil, {{ _cont(false) }})                    -- the yard bin: no room
_hsq({X}, {Y}, 1, "attic", {{ _cont(false) }})
_hsq({X} + 1, {Y}, 1, "attic", {{}})                                   -- a free attic square
local cell0 = getCell
getCell = function()
    local c = cell0()
    c.getGridSquare = function(self, x, y, z) return _HSQ[x .. "," .. y .. "," .. z] end
    return c
end
""")
print("=== vision.building (ZBB_Building.lua) ===")
h.check("registered as ZBB.State.EXTRA_VISION.building", L.eval("ZBB.State.EXTRA_VISION.building == ZBB.Building.vision"))
js = L.eval(f"ZBB.Building.vision(_PLAYER, _HSQ['{X},{Y},0'])")
b = json.loads(js)
h.check("rooms 3 (both floors), with their names", b["rooms"] == 3 and b["room_names"] == ["kitchen", "bedroom", "attic"], js)
h.check("containers 5 inside rooms on both floors (the yard bin and the chair not counted), on 4 squares",
        b["containers"] == 5 and b["squares"] == 4, js)
h.check("floors: 3 container squares downstairs, 1 up; 'up' = the free attic square",
        b["floors"] == {"0": 3, "1": 1} and b["up"] == {"x": X + 1, "y": Y, "z": 1}, js)
h.check("id 'x,y' and footprint from the BuildingDef", b["id"] == f"{X},{Y}" and (b["x"], b["y"], b["w"], b["h"]) == (X, Y, 4, 3), js)
h.check("outdoors / no building -> null", L.eval("ZBB.Building.vision(_PLAYER, { getBuilding = function() return nil end })") == "null")
L.execute(f"_HSQ['{X + 1},{Y},0'] = nil")
js2 = L.eval(f"ZBB.Building.vision(_PLAYER, _HSQ['{X},{Y},0'])")
h.check("recounted at most every 5 s (cached)", json.loads(js2)["containers"] == 5, js2)
L.execute("_MS = _MS + 6000")
js3 = L.eval(f"ZBB.Building.vision(_PLAYER, _HSQ['{X},{Y},0'])")
h.check("...after 5 s a fresh count (a square unloaded -> 4)", json.loads(js3)["containers"] == 4, js3)
doc = json.loads(L.eval("(function() return ZBB.State.build(_PLAYER) end)()"))
h.check("state.vision has a 'building' key (null where Tom stands)", "building" in doc["vision"], str(list(doc["vision"])))
h.done("building vision")
