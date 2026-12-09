"""
FORAGE op on its own (#24): mods/ZombieBridge/42/media/lua/client/ZBB_OpsForage.lua
against stubs of the game's search-mode API (ISSearchManager, ISForageIcon,
ISForageAction; 42.22.2 client/Foraging).

    python tools/test_op_forage.py
"""
from op_harness import Harness, X, Y

LUA = r"""
_INVOBJ = nil
local inv0 = _PLAYER.getInventory
_ALLOWED = true
_PLAYER.getInventory = function()
    if not _INVOBJ then
        _INVOBJ = inv0()
        _INVOBJ.isItemAllowed = function(self, it) return _ALLOWED end
    end
    return _INVOBJ
end
_PLAYER.getPlayerNum = function() return 0 end
_PLAYER.getVehicle = function() return nil end
_PLAYER.isRunning = function() return _DISABLE end
_PLAYER.isSprinting = function() return false end
_PLAYER.getStats = function() return { getNumVeryCloseZombies = function() return 0 end,
    getNumVisibleZombies = function() return 0 end, getNumChasingZombies = function() return 0 end } end

-- ISSearchManager: one per player, with the fields the op reads
_DISABLE = false
_MGR = { isSearchMode = false, forageIcons = {} }
function _MGR:toggleSearchMode(on)
    self.isSearchMode = on
    if _DISABLE then self.isSearchMode = false end        -- checkShouldDisable (running...)
end
ISSearchManager = { getManager = function(p) return _MGR end }

-- an icon: seen, alpha, coords, its item list (ArrayList) and doForage (forage icons only)
function _icon(id, x, y, z, seen, kind)
    local items = { _item("Base.Blackberries", 0.1, true) }
    local o = { iconID = id, xCoord = x, yCoord = y, zCoord = z or 0, itemType = "Base.Blackberries",
        itemObj = items[1], itemList = _list(items),
        getIsSeen = function() return seen end, getAlpha = function() return seen and 1 or 0 end }
    if kind ~= "world" then o.doForage = function() error("the op must not call doForage (it clears the queue)") end end
    _MGR.forageIcons[id] = o
    return o
end

ISForageAction = { new = function(self, ch, iconID, list, cont, itemType)
    return _mk("ISForageAction", { _id = iconID, _list = list, _cont = cont, _type = itemType,
        perform = function(a) _MGR.forageIcons[iconID] = nil end }) end }
"""

h = Harness(LUA)
L = h.lua
print("=== forage op (ZBB_OpsForage.lua) ===")

h.check("forage is no longer pending", L.eval("ZBB.Cmd.PENDING.forage == nil and ZBB.Cmd.IMPL.forage ~= nil"))

st = h.run([{"op": "forage"}])
h.check("search mode off, nothing about -> turns Search Mode ON and fails 'nothing_spotted'",
        st == ["failed|nothing_spotted"] and L.eval("_MGR.isSearchMode") is True, str(st))

L.execute("_MGR.isSearchMode = false; _DISABLE = true")
st = h.run([{"op": "forage"}])
h.check("running (the game turns Search Mode straight off) -> failed 'search_mode_off'",
        st == ["failed|search_mode_off:running"], str(st))
L.execute("_DISABLE = false")

L.execute(f"""
_icon(1, {X + 2}, {Y}, 0, false)          -- not spotted yet
_icon(2, {X + 14}, {Y}, 0, true)          -- spotted, beyond 10
_icon(3, {X + 1}, {Y + 1}, 1, true)       -- spotted, upstairs
_icon(4, {X + 1}, {Y}, 0, true, "world")  -- a world-item icon (no doForage)
_icon(5, {X + 4}, {Y}, 0, true)           -- spotted, 4 tiles: the one to take
_icon(6, {X + 6}, {Y}, 0, true)           -- spotted, further
""")
st = h.run([{"op": "forage"}])
qt = h.queue_types()
h.check("picks the NEAREST spotted forage icon on Tom's floor: walk there, then ISForageAction",
        qt == ["ISWalkToTimedAction", "ISForageAction"] and L.eval("_QUEUE[2]._id") == 5, str((st, qt)))
h.check("...the walk goes to the icon's square (walkAdj with keepActions; the stub raises otherwise)",
        L.eval("_QUEUE[1]._sq._x") == X + 4)
h.check("...ISForageAction gets the item list's types, the inventory and the item type, as doForage passes",
        L.eval("_QUEUE[2]._list[1].type") == "Base.Blackberries" and L.eval("_QUEUE[2]._cont == _INVOBJ")
        and L.eval("_QUEUE[2]._type") == "Base.Blackberries")
h.finish(True)
h.finish(True)
h.check("completed when ISForageAction performs (the icon leaves the manager)",
        h.status() == ["completed|nil"] and L.eval("_MGR.forageIcons[5] == nil"), str(h.status()))

st = h.run([{"op": "forage", "radius": 3}])
h.check("radius 3: the next spotted icon is 6 tiles off -> 'nothing_spotted'", st == ["failed|nothing_spotted"], str(st))

st = h.run([{"op": "forage"}])
L.execute("_MGR.forageIcons[6] = nil")          # the server already picked it up
h.finish(True)                                    # the walk
h.finish(False)                                   # ISForageAction stops client-side
h.check("stopped, but the icon is gone (the server did the pickup) -> completed 'done_despite_stop'",
        h.status() == ["completed|done_despite_stop"], str(h.status()))

L.execute(f"_icon(7, {X + 3}, {Y}, 0, true)")
h.run([{"op": "forage"}])
h.finish(True)
h.finish(False)
h.check("stopped and the icon still there -> failed 'stopped'", h.status() == ["failed|stopped"], str(h.status()))

L.execute("_ALLOWED = false")
st = h.run([{"op": "forage"}])
h.check("the inventory refuses the item -> failed 'not_allowed_in_inventory'",
        st == ["failed|not_allowed_in_inventory"], str(st))
L.execute("_ALLOWED = true; _REACH = false")
st = h.run([{"op": "forage"}])
h.check("no free tile next to it -> failed 'unreachable'", st[0].startswith("failed|unreachable"), str(st))
L.execute("_REACH = true")

st = h.run([{"op": "forage", "radius": 99}])
h.check("radius 99 -> rejected by the validator", st[0].startswith("rejected|"), str(st))

h.done("forage op")
