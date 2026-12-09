"""
BOIL WATER on its own (#62): the fire and boil ops of
mods/ZombieBridge/42/media/lua/client/ZBB_OpsBoil.lua, against stubs of the
campfire menu (ISCampingMenu, CCampfireSystem) and a cookable pot's fluid
container, 42.22.2. Plus the state fields the routine reads (inventory
"tainted" litres and "pot").

    python tools/test_op_boil.py
"""
import json

from op_harness import Harness, X, Y

LUA = r"""
_PLAYER.getPlayerNum = function() return 0 end
local inv0 = _PLAYER.getInventory
_INVOBJ = nil
_PLAYER.getInventory = function()
    if not _INVOBJ then _INVOBJ = inv0() end
    return _INVOBJ
end
ItemTag = ItemTag or {}
ItemTag.COOKABLE = "COOKABLE"
-- a fluid item: litres of tainted / clean water; cookable true (tag and
-- IsCookable), "tag" (the base:cookable tag only, as Base.WaterDish), false
function _fluid(ft, tainted, clean, cookable)
    local it = _item(ft, 1.0)
    it._t, it._w, it._heat = tainted, clean or 0, 0
    it.getFluidContainer = function(self) return {
        isEmpty = function() return self._t + self._w <= 0 end,
        getSpecificFluidAmount = function(_, f)
            if f == Fluid.TaintedWater then return self._t end
            if f == Fluid.Water then return self._w end
            return 0 end } end
    it.isCookable = function() return cookable == true end         -- IsCookable (not what Java tests)
    it.hasTag = function(_, t) return t == ItemTag.COOKABLE and cookable ~= false end
    it.getItemHeat = function(self) return self._heat end
    it.getContainer = function(self) return self._cont or _INVOBJ end
    return it
end
-- transfers really move the item (the boil verify reads getContainer)
ISInventoryTransferUtil = { newInventoryTransferAction = function(p, it, src, dst)
    return _mk("ISInventoryTransferAction", { _it = it, _dst = dst,
        perform = function()
            it._cont = dst
            if dst._items then
                local found = false
                for _, x in ipairs(dst._items) do if x == it then found = true end end
                if not found then table.insert(dst._items, it) end
                for i, x in ipairs(_INV) do if x == it then table.remove(_INV, i) break end end
            end
            if dst == _INVOBJ then
                table.insert(_INV, it)
                for _, c in pairs(_CONTS) do for i, x in ipairs(c._items) do if x == it then table.remove(c._items, i) end end end
            end
        end }) end }
-- campfires
_CONTS = {}
function _container(name)
    local c = { _items = {} }
    c.getItems = function(self) return _list(self._items) end
    _CONTS[name] = c
    return c
end
_FIRES = {}
_FIRELIST = {}
function _campfire(x, y, lit, fuel)
    local c = _container("fire" .. x)
    local iso = { getContainer = function() return c end }
    local cf = { x = x, y = y, z = 0, isLit = lit, fuelAmt = fuel, getIsoObject = function() return iso end,
                 getSquare = function() return _sq(x, y, 0) end, _c = c }
    _FIRES[_sq(x, y, 0)] = cf
    table.insert(_FIRELIST, cf)
    return cf
end
CCampfireSystem = { instance = { getLuaObjectOnSquare = function(self, sq) return _FIRES[sq] end,
    getLuaObjectCount = function(self) return #_FIRELIST end,
    getLuaObjectByIndex = function(self, i) return _FIRELIST[i] end } }
ISAddFuelAction, ISLightFromLiterature, ISLightFromPetrol, ISLightFromKindle =
    { Type = "ISAddFuelAction" }, { Type = "ISLightFromLiterature" }, { Type = "ISLightFromPetrol" }, { Type = "ISLightFromKindle" }
_FUEL = { starters = {}, fuelList = {}, tinder = {}, itemCount = {} }
ISCampingMenu = {
    getNearbyFuelInfo = function(p) return _FUEL end,
    isValidTinder = function(it) return it:getFullType() == "Base.Newspaper" end,
    onAddFuel = function(p, target, fuelType, action, cur)
        _ADDED = fuelType
        ISTimedActionQueue.add(_mk("ISPathFindAction"))
        ISTimedActionQueue.add(_mk(action.Type, { perform = function() target.fuelAmt = (target.fuelAmt or 0) + 2 end }))
    end,
    onLightFromLiterature = function(p, itemType, lighter, target, action)
        _LIT_WITH = itemType
        ISTimedActionQueue.add(_mk("ISPathFindAction"))
        ISTimedActionQueue.add(_mk(action.Type, { perform = function() target.isLit = true end }))
    end,
    onLightFromPetrol = function(p, lighter, petrol, target, action)
        ISTimedActionQueue.add(_mk(action.Type, { perform = function() target.isLit = true end }))
    end,
    onLightFromKindle = function(p, perced, stick, target, action)
        ISTimedActionQueue.add(_mk(action.Type, { perform = function() target.isLit = true end }))
    end }
"""

h = Harness(LUA)
L = h.lua
print("=== fire op (ZBB_OpsBoil.lua) ===")
FX, FY = X + 3, Y + 2

st = h.run([{"op": "fire", "x": FX, "y": FY, "act": "fuel"}])
h.check("no campfire there -> failed 'no_campfire_there'", st == ["failed|no_campfire_there"], str(st))
L.execute(f"_CF = _campfire({FX}, {FY}, false, 0)")
st = h.run([{"op": "fire", "x": FX, "y": FY, "act": "fuel"}])
h.check("no fuel carried -> failed 'no_fuel_carried'", st == ["failed|no_fuel_carried"], str(st))
st = h.run([{"op": "fire", "x": FX, "y": FY, "act": "light"}])
h.check("lighting an empty fire -> failed 'no_fuel_in_fire'", st == ["failed|no_fuel_in_fire"], str(st))
L.execute("_FUEL.fuelList = { _item('Base.Newspaper', 0.1), _item('Base.Plank', 1) }")
st = h.run([{"op": "fire", "x": FX, "y": FY, "act": "fuel"}])
h.check("fuel: the plank, not the newspaper (keep the tinder) -> ISCampingMenu.onAddFuel -> ISAddFuelAction",
        h.queue_types() == ["ISPathFindAction", "ISAddFuelAction"] and L.eval("_ADDED") == "Base.Plank", str((st, h.queue_types())))
h.finish(True)
h.finish(True)
h.check("completed when ISAddFuelAction performs (fuel 0 -> 2)", h.status() == ["completed|nil"] and L.eval("_CF.fuelAmt") == 2, str(h.status()))
st = h.run([{"op": "fire", "x": FX, "y": FY, "act": "light"}])
h.check("no lighter, matches or perced wood -> failed 'no_lighter_or_matches'", st == ["failed|no_lighter_or_matches"], str(st))
L.execute("_FUEL.starters = { _item('Base.Lighter', 0.1) }")
st = h.run([{"op": "fire", "x": FX, "y": FY, "act": "light"}])
h.check("a lighter but nothing to catch -> failed 'no_tinder'", st[0].startswith("failed|no_tinder"), str(st))
L.execute("_FUEL.tinder = { _item('Base.Newspaper', 0.1) }")
st = h.run([{"op": "fire", "x": FX, "y": FY, "act": "light"}])
h.check("lighter + newspaper: onLightFromLiterature -> ISLightFromLiterature",
        h.queue_types() == ["ISPathFindAction", "ISLightFromLiterature"] and L.eval("_LIT_WITH") == "Base.Newspaper", str(h.queue_types()))
h.finish(True)
h.finish(True)
h.check("completed when the fire is lit", h.status() == ["completed|nil"] and L.eval("_CF.isLit") is True, str(h.status()))
st = h.run([{"op": "fire", "x": FX, "y": FY, "act": "light"}])
h.check("already burning -> completed 'already_lit'", st == ["completed|already_lit"], str(st))

print("=== boil op ===")
st = h.run([{"op": "boil", "x": X + 9, "y": Y}])
h.check("no fire or stove there -> failed 'no_heat_source_there'", st == ["failed|no_heat_source_there"], str(st))
L.execute("_BOTTLE = _fluid('Base.WaterBottle', 0.8, 0, false); _INV = { _BOTTLE }")
st = h.run([{"op": "boil", "x": FX, "y": FY}])
h.check("only a PLASTIC bottle of tainted water (not cookable) -> failed 'nothing_to_boil'",
        st[0].startswith("failed|nothing_to_boil"), str(st))
L.execute("_DISH = _fluid('Base.WaterDish', 0.2, 0, 'tag'); _INV = { _BOTTLE, _DISH }; _CF.isLit = false")
st = h.run([{"op": "boil", "x": FX, "y": FY}])
h.check("a pet water dish (base:cookable tag, no IsCookable) is boilable, as Java's update() tests the tag -> 'fire_not_lit'",
        st == ["failed|fire_not_lit"], str(st))
L.execute("_INV = { _BOTTLE }")
L.execute("_POT = _fluid('Base.Pot', 1.5, 0, true); table.insert(_INV, _POT); _CF.isLit = false")
st = h.run([{"op": "boil", "x": FX, "y": FY}])
h.check("a pot of tainted water, the fire out -> failed 'fire_not_lit'", st == ["failed|fire_not_lit"], str(st))
L.execute("_CF.isLit = true")
st = h.run([{"op": "boil", "x": FX, "y": FY}])
h.check("lit: walk to the fire, then the pot into the fire's container (ISInventoryTransferAction)",
        h.queue_types() == ["ISWalkToTimedAction", "ISInventoryTransferAction"]
        and L.eval("_QUEUE[2]._it == _POT and _QUEUE[2]._dst == _CF._c"), str((st, h.queue_types())))
h.finish(True)
h.finish(True)
h.check("completed when the pot is in the fire", h.status() == ["completed|nil"] and L.eval("_POT:getContainer() == _CF._c"),
        str(h.status()))
L.execute("_POT._heat = 0.9")
st = h.run([{"op": "boil", "x": FX, "y": FY}])
h.check("asked again while it heats -> failed 'still_tainted (heat 0.90 of 1.60)' (the routine waits)",
        st == ["failed|still_tainted (heat 0.90 of 1.60)"], str(st))
L.execute("_CF.isLit = false")
st = h.run([{"op": "boil", "x": FX, "y": FY}])
h.check("the fire went out with the pot still tainted -> failed 'fire_went_out'", st == ["failed|fire_went_out"], str(st))
L.execute("_CF.isLit = true; _POT._t = 0; _POT._w = 1.5; _POT._heat = 1.8")
st = h.run([{"op": "boil", "x": FX, "y": FY}])
h.check("boiled clean (Java swapped TaintedWater for Water) -> take the pot back to the inventory",
        h.queue_types() == ["ISWalkToTimedAction", "ISInventoryTransferAction"]
        and L.eval("_QUEUE[2]._dst == _INVOBJ"), str((st, h.queue_types())))
h.finish(True)
h.finish(True)
h.check("completed when the pot is carried again", h.status() == ["completed|nil"] and L.eval("_POT:getContainer() == _INVOBJ"),
        str(h.status()))

print("=== state: inventory tainted / pot ===")
L.execute("_POT._t = 1.0; _POT._w = 0.5")
doc = json.loads(L.eval("(function() return ZBB.State.build(_PLAYER) end)()") or "{}") if L.eval(
    "ZBB.State.build ~= nil") else None
if doc is None:
    h.check("ZBB.State.build exists", False)
else:
    inv = {i["id"]: i for i in doc.get("inventory", [])}
    pot = inv.get("Base.Pot", {})
    h.check("the pot is reported with tainted 1.0 L and pot: true; the bottle with tainted 0.8, no pot",
            pot.get("tainted") == 1.0 and pot.get("pot") is True
            and inv.get("Base.WaterBottle", {}).get("tainted") == 0.8 and not inv["Base.WaterBottle"].get("pot"),
            str((pot, inv.get("Base.WaterBottle"))))

    fires = doc.get("vision", {}).get("campfires")
    h.check("vision.campfires lists the campfire with lit and fuel (from the campfire system)",
            isinstance(fires, list) and any(f["x"] == FX and f["y"] == FY and f["lit"] is True for f in fires), str(fires))

h.done("boil op")
