"""
FARM / HARVEST ops on their own (#23): till, plant, water_crop and harvest in
mods/ZombieBridge/42/media/lua/client/ZBB_Ops.lua, the whole plot cycle in
order, against stubs of the farming menu (ISFarmingMenu, farmingPlot,
CFarmingSystem; 42.22.2 client/Farming).

How the game lays it out (PZwiki "Farming"; checked against the 42.22.2 Lua):
dig a plot on natural dirt (farmingPlot cursor -> ISPlowAction, a shovel or
by hand), sow seeds (ISSeedActionNew), keep it watered (ISWaterPlantAction
from a carried water container), and once the plant canHarvest() pick it
(ISHarvestPlantAction). Growth takes in-game days, so the live proof (#23)
needs a grown plant; here the stub plant ripens on demand.

    python tools/test_op_farm.py
"""
from op_harness import Harness, X, Y

LUA = r"""
_PLAYER.getPlayerNum = function() return 0 end
_PLAYER.setIsFarming = function() end
_DIGGABLE = {}
ISFarmingMenu.canDigHereSquare = function(sq) return _DIGGABLE[sq] == true end
ISFarmingMenu.getShovel = function(p) return nil end
-- the plot object a dig makes; its state moves as the actions perform
function _plot(sq)
    local pl = { state = "plow", waterLvl = 0, _ripe = false }
    pl.canHarvest = function(self) return self._ripe end
    _PLANTS[sq] = pl
    return pl
end
farmingPlot = { new = function(self, item, ch) return {
    isValid = function(self, sq) return true end,
    create = function(self, x, y, z) ISTimedActionQueue.add(_mk("ISPlowAction", {
        perform = function() _plot(_sq(x, y, z)) end })) end } end }
ISSeedActionNew = { new = function(self, p, seed, kind, plant) return _mk("ISSeedActionNew", { _kind = kind,
    perform = function() plant.state = "seeded"; plant.typeOfSeed = kind end }) end }
ISWaterPlantAction = { new = function(self, p, can, use, sq, t) return _mk("ISWaterPlantAction", { _use = use,
    perform = function() _PLANTS[sq].waterLvl = _PLANTS[sq].waterLvl + 10 * use end }) end }
ISHarvestPlantAction = { new = function(self, p, plant, t) return _mk("ISHarvestPlantAction", {
    perform = function() plant._ripe = false; plant.state = "plow"; table.insert(_INV, _item("Base.Carrots", 0.3, true)) end }) end }
-- a watering can with 10 uses of water
function _can()
    local it = _item("Base.WateredCan", 1)
    it.getFluidContainer = function() return { isEmpty = function() return false end,
        getSpecificFluidAmount = function(_, f) return f == Fluid.Water and 4 or 0 end } end
    it.getCurrentUses = function() return 10 end
    return it
end
"""

h = Harness(LUA)
L = h.lua
print("=== farm cycle: till -> plant -> water -> harvest ===")
PX, PY = X + 3, Y + 3
L.execute(f"_DIGGABLE[_sq({PX}, {PY}, 0)] = true")

st = h.run([{"op": "till", "x": PX + 1, "y": PY}])
h.check("till on concrete -> failed 'cannot_dig_here'", st[0].startswith("failed|cannot_dig_here"), str(st))
h.run([{"op": "till", "x": PX, "y": PY}])
h.check("till on dirt -> walk, ISPlowAction", h.queue_types() == ["ISWalkToTimedAction", "ISPlowAction"], str(h.queue_types()))
h.finish(True)
h.finish(True)
h.check("...completed: a plowed plot", h.status() == ["completed|nil"] and L.eval(f"_PLANTS[_sq({PX}, {PY}, 0)].state") == "plow",
        str(h.status()))

st = h.run([{"op": "plant", "seed": "Base.CarrotSeed", "x": PX, "y": PY}])
h.check("plant with no seed carried -> failed 'not_carried:Base.CarrotSeed'", st == ["failed|not_carried:Base.CarrotSeed"], str(st))
st = h.run([{"op": "plant", "seed": "Base.Rock", "x": PX, "y": PY}])
h.check("plant a non-seed -> failed 'not_a_seed'", st == ["failed|not_a_seed:Base.Rock"], str(st))
L.execute("_INV = { _item('Base.CarrotSeed', 0.01) }")
h.run([{"op": "plant", "seed": "Base.CarrotSeed", "x": PX, "y": PY}])
h.check("plant -> walk, ISSeedActionNew (Carrots)", h.queue_types() == ["ISWalkToTimedAction", "ISSeedActionNew"]
        and L.eval("_QUEUE[2]._kind") == "Carrots", str(h.queue_types()))
h.finish(True)
h.finish(True)
h.check("...completed: the plot is seeded", h.status() == ["completed|nil"]
        and L.eval(f"_PLANTS[_sq({PX}, {PY}, 0)].state") == "seeded", str(h.status()))

st = h.run([{"op": "water_crop", "x": PX, "y": PY}])
h.check("water with nothing to pour -> failed 'no_water_carried'", st == ["failed|no_water_carried"], str(st))
L.execute("""
_SODA = _can(); _SODA._soda = true; table.insert(_INV, _SODA)
ISFarmingMenu.getWaterUsesInteger = function(it) return it._soda and 0 or it:getCurrentUses() end""")
st = h.run([{"op": "water_crop", "x": PX, "y": PY}])
h.check("a bottle of carbonated water only (the menu counts 0 waterings) -> 'no_water_carried' (live: dropped_mid_group)",
        st == ["failed|no_water_carried"], str(st))
L.execute("_INV = {}")
L.execute("table.insert(_INV, _can())")
h.run([{"op": "water_crop", "x": PX, "y": PY}])
h.check("water -> walk, equip the can, ISWaterPlantAction (10 uses for a dry plot)",
        h.queue_types() == ["ISWalkToTimedAction", "ISEquipWeaponAction", "ISWaterPlantAction"]
        and L.eval("_QUEUE[3]._use") == 10, str(h.queue_types()))
for _ in range(3):
    h.finish(True)
h.check("...completed: water 0 -> 100", h.status() == ["completed|nil"]
        and L.eval(f"_PLANTS[_sq({PX}, {PY}, 0)].waterLvl") == 100, str(h.status()))
st = h.run([{"op": "water_crop", "x": PX, "y": PY}])
h.check("...again -> completed 'already_watered'", st == ["completed|already_watered"], str(st))

st = h.run([{"op": "harvest", "x": PX, "y": PY}])
h.check("harvest a growing plant -> failed 'not_harvestable_yet'", st == ["failed|not_harvestable_yet"], str(st))
L.execute(f"_PLANTS[_sq({PX}, {PY}, 0)]._ripe = true")
h.run([{"op": "harvest", "x": PX, "y": PY}])
h.check("ripe -> walk, ISHarvestPlantAction", h.queue_types() == ["ISWalkToTimedAction", "ISHarvestPlantAction"], str(h.queue_types()))
h.finish(True)
h.finish(True)
h.check("...completed: the crop is in the inventory", h.status() == ["completed|nil"]
        and L.eval("_INV[#_INV]:getFullType()") == "Base.Carrots", str(h.status()))
L.execute(f"_PLANTS[_sq({PX}, {PY}, 0)]._ripe = true")
h.run([{"op": "harvest", "x": PX, "y": PY}])
L.execute(f"_PLANTS[_sq({PX}, {PY}, 0)]._ripe = false")      # the server harvested it
h.finish(True)
h.finish(False)
h.check("harvest stopped client-side after the server picked it -> completed 'done_despite_stop'",
        h.status() == ["completed|done_despite_stop"], str(h.status()))
st = h.run([{"op": "harvest", "x": PX + 5, "y": PY}])
h.check("harvest where there is no plot -> failed 'no_plant_there'", st == ["failed|no_plant_there"], str(st))

h.done("farm op")
