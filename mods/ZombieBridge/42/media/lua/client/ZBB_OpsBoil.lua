-- ===================================================================
-- ZOMBIE Bridge -- BOIL WATER (#62). Own file, own test
-- (tools/test_op_boil.py).
--
-- Why: around Rosewood the mains are off and nearly every source Tom sees
-- is tainted (#60). Tainted water's sickness is Poison (fluids.txt 42.22.2).
--
-- How the game does it (PZwiki "Water": "boil it in a container until the
-- tainted icon disappears"; the rule itself is Java, 42.22.2 javap -c):
--   InventoryItem.update(): an item with a FluidContainer warms while its
--   OUTERMOST container is hot (ItemContainer.getTemperature() > 1: a lit
--   campfire / fireplace / barbecue, a stove that is on). Once its itemHeat
--   passes 1.6 AND the item is COOKABLE (tag base:cookable: Pot, Saucepan,
--   Kettle ...), TaintedWater is swapped for Water, 0.6 a tick on the
--   server. A plastic bottle never boils: it is not cookable.
-- So boiling is: a cookable pot holding tainted water, put INTO a lit fire's
-- container (the inventory-pane drag = ISInventoryTransferAction), wait,
-- take it back.
--
-- A fire (Rosewood has no power, so a stove is off): the build op places
-- entity Campfire (3 stones, ZBB_OpsBuild.lua); then the campfire menu
-- (shared/Camping/ISCampingMenu.lua) adds fuel (ISCampingMenu.onAddFuel ->
-- ISAddFuelAction) and lights it: tinder + lighter/matches
-- (onLightFromLiterature -> ISLightFromLiterature), petrol + lighter
-- (onLightFromPetrol), or a perced wood + stick (onLightFromKindle).
--
--   fire {x, y, z?, act = "fuel" | "light"}   at the campfire on x,y
--   boil {x, y, z?}   x,y = the heat source. Carrying a cookable container
--                     of tainted water -> put it in (completed when it is in).
--                     Otherwise, a pot of ours in there: still tainted ->
--                     failed "still_tainted" (wait and ask again); clean ->
--                     take it back out (completed when carried).
-- ===================================================================
ZBB = ZBB or {}
ZBB.Cmd = ZBB.Cmd or {}
ZBB.Cmd.IMPL = ZBB.Cmd.IMPL or {}
ZBB.Boil = ZBB.Boil or {}
local W, IMPL = ZBB.Boil, ZBB.Cmd.IMPL

local XY = { x = { kind = "int", req = true, a = 0, b = 100000 }, y = { kind = "int", req = true, a = 0, b = 100000 },
             z = { kind = "int", req = false, a = 0, b = 7 } }
if ZBB.Cmd.OPS then
    ZBB.Cmd.OPS.fire = { x = XY.x, y = XY.y, z = XY.z, act = { kind = "enum", req = true, a = { fuel = 1, light = 1 } } }
    ZBB.Cmd.OPS.boil = { x = XY.x, y = XY.y, z = XY.z }
end

local function squareOf(a) return getCell():getGridSquare(a.x, a.y, a.z or 0) end

--- Litres of TAINTED water in an item (0 if none).
function W.taintedIn(it)
    local fc = it.getFluidContainer and it:getFluidContainer()
    if not fc or fc:isEmpty() then return 0 end
    local t = 0
    pcall(function() t = fc:getSpecificFluidAmount(Fluid.TaintedWater) end)
    return t or 0
end

--- Can this item boil water? A fluid container with the base:cookable TAG:
-- InventoryItem.update() tests hasTag(ItemTag.COOKABLE) (javap, 42.22.2), not
-- isCookable(). Live: a pet water dish (tag only) was refused by isCookable().
function W.boils(it)
    if not (it.getFluidContainer and it:getFluidContainer()) then return false end
    local ok, c = pcall(function() return it:hasTag(ItemTag.COOKABLE) end)
    return ok and c == true
end

--- The campfire Lua object on a square (CCampfireSystem, as the campfire menu finds it).
function W.campfireAt(sq)
    return CCampfireSystem and CCampfireSystem.instance and CCampfireSystem.instance:getLuaObjectOnSquare(sq)
end

--- The heat source on a square: { obj, container, lit }. A campfire, a
-- fireplace or barbecue (isLit), or a stove (Activated).
function W.heatAt(sq)
    local cf = W.campfireAt(sq)
    if cf then
        local iso = cf:getIsoObject()
        return { obj = iso, container = iso and iso:getContainer(), lit = cf.isLit == true, campfire = cf }
    end
    local objs = sq:getObjects()
    for i = 0, objs:size() - 1 do
        local o = objs:get(i)
        local c = o:getContainer()
        if c then
            if o.isLit then return { obj = o, container = c, lit = o:isLit() == true } end
            if o.Activated then return { obj = o, container = c, lit = o:Activated() == true } end
        end
    end
    return nil
end

IMPL.fire = function(p, a)
    local sq = squareOf(a)
    if not sq then return nil, "failed", "square_not_loaded" end
    local cf = W.campfireAt(sq)
    if not cf then return nil, "failed", "no_campfire_there" end
    local info = ISCampingMenu.getNearbyFuelInfo(p)
    local q
    if a.act == "fuel" then
        -- burn wood, keep the paper: the first fuel that is not also tinder
        -- (a newspaper is both; burning it leaves nothing to light with)
        local fuel = nil
        for _, it in ipairs(info.fuelList) do
            if not fuel and not ISCampingMenu.isValidTinder(it) then fuel = it end
        end
        fuel = fuel or info.fuelList[1]
        if not fuel then return nil, "failed", "no_fuel_carried" end
        local f0 = cf.fuelAmt or 0
        q = ZBB.Cmd.newActionsFrom(p, function()
            ISCampingMenu.onAddFuel(p, cf, fuel:getFullType(), ISAddFuelAction, f0)
        end)
        if #q == 0 then return nil, "failed", "unreachable" end
        return { queued = q, primary = "ISAddFuelAction",
                 verify = function() local c = W.campfireAt(sq); return c ~= nil and (c.fuelAmt or 0) > f0 end }
    end
    if cf.isLit then return nil, "completed", "already_lit" end
    if not cf.fuelAmt or cf.fuelAmt <= 0 then return nil, "failed", "no_fuel_in_fire" end
    local starter = info.starters[1]
    q = ZBB.Cmd.newActionsFrom(p, function()
        if starter and info.tinder[1] then
            ISCampingMenu.onLightFromLiterature(p, info.tinder[1]:getFullType(), starter, cf, ISLightFromLiterature)
        elseif starter and info.petrol then
            ISCampingMenu.onLightFromPetrol(p, starter, info.petrol, cf, ISLightFromPetrol)
        elseif info.percedWood and (info.stick or info.branch) then
            ISCampingMenu.onLightFromKindle(p, info.percedWood, info.stick or info.branch, cf, ISLightFromKindle)
        end
    end)
    if #q == 0 then
        if not starter and not info.percedWood then return nil, "failed", "no_lighter_or_matches" end
        return nil, "failed", "no_tinder (paper, a book, petrol or a perced wood and stick)"
    end
    local prim = "ISLightFromLiterature"
    for _, x in ipairs(q) do
        if x.Type == "ISLightFromPetrol" or x.Type == "ISLightFromKindle" then prim = x.Type end
    end
    return { queued = q, primary = prim,
             verify = function() local c = W.campfireAt(sq); return c ~= nil and c.isLit == true end }
end

IMPL.boil = function(p, a)
    local sq = squareOf(a)
    if not sq then return nil, "failed", "square_not_loaded" end
    local h = W.heatAt(sq)
    if not h or not h.container then return nil, "failed", "no_heat_source_there" end
    local pot = ZBB.Ops.findCarried(p, nil, function(x) return W.boils(x) and W.taintedIn(x) > 0 end)
    if pot then
        if not h.lit then return nil, "failed", "fire_not_lit" end
        local c = h.container
        local q = ZBB.Cmd.newActionsFrom(p, function()
            if not luautils.walkAdj(p, sq, true) then error("unreachable") end
            ISTimedActionQueue.add(ISInventoryTransferUtil.newInventoryTransferAction(p, pot, pot:getContainer(), c))
        end)
        return { queued = q, primary = "ISInventoryTransferAction",
                 verify = function() return pot:getContainer() == c end }
    end
    -- a pot of water already on the fire
    local items = h.container:getItems()
    local inFire = nil
    for i = 0, items:size() - 1 do
        local it = items:get(i)
        if W.boils(it) and it:getFluidContainer() and not it:getFluidContainer():isEmpty() then inFire = it; break end
    end
    if not inFire then return nil, "failed", "nothing_to_boil (no cookable container of tainted water carried)" end
    if W.taintedIn(inFire) > 0 then
        if not h.lit then return nil, "failed", "fire_went_out" end
        local heat = 0
        pcall(function() heat = inFire:getItemHeat() end)
        return nil, "failed", string.format("still_tainted (heat %.2f of 1.60)", heat)
    end
    local inv = p:getInventory()
    local q = ZBB.Cmd.newActionsFrom(p, function()
        if not luautils.walkAdj(p, sq, true) then error("unreachable") end
        ISTimedActionQueue.add(ISInventoryTransferUtil.newInventoryTransferAction(p, inFire, h.container, inv))
    end)
    return { queued = q, primary = "ISInventoryTransferAction",
             verify = function() return inFire:getContainer() == inv end }
end

--- vision.campfires: the campfires within W.VISION_R tiles, from the campfire
-- system itself (a campfire's container can fall past the 20-container cap of
-- vision.containers). [{x, y, z, lit, fuel}]
W.VISION_R = 15
function W.vision(p, sq)
    local sys = CCampfireSystem and CCampfireSystem.instance
    local out = {}
    local n = sys and sys:getLuaObjectCount() or 0
    for i = 1, (n or 0) do
        local cf = sys:getLuaObjectByIndex(i)
        if cf and cf.x and cf.z == sq:getZ()
            and math.abs(cf.x - sq:getX()) <= W.VISION_R and math.abs(cf.y - sq:getY()) <= W.VISION_R then
            table.insert(out, string.format('{"x":%d,"y":%d,"z":%d,"lit":%s,"fuel":%.1f}',
                cf.x, cf.y, cf.z, cf.isLit and "true" or "false", tonumber(cf.fuelAmt) or 0))
        end
    end
    return "[" .. table.concat(out, ",") .. "]"
end

ZBB.State = ZBB.State or {}
ZBB.State.EXTRA_VISION = ZBB.State.EXTRA_VISION or {}
ZBB.State.EXTRA_VISION.campfires = W.vision
