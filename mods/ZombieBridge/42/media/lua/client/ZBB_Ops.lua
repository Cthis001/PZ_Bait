-- ===================================================================
-- ZOMBIE Bridge -- op implementations (PLAN task 2.4)
--
-- RULE: every op goes through the SAME vanilla code a human's click goes
-- through -- the context-menu functions where they exist
-- (ISInventoryPaneContextMenu.eatItem / applyBandage / equipWeapon /
-- dropItem / onDrinkFluid, ISFarmingMenu.walkToPlant), otherwise the timed
-- action those menus queue (ISOpenCloseDoor, ISClimbThroughWindow,
-- ISClimbOverFence, ISHarvestPlantAction, ISSeedActionNew, ...). Never a
-- synthetic click, never a teleport, never a direct inventory edit: the
-- server must see an ordinary player (PLAN section 3, decision A).
--
-- Walking: luautils.walkAdj* CLEAR THE QUEUE unless keepActions=true
-- (luautils.lua:120). NV2's first run lost two probes to exactly that. Every
-- call here passes true.
--
-- Every call below was checked against the 42.22.2 Lua or jar on 2026-11-27.
-- Ops not built yet are listed in ZBB.Cmd.PENDING with the reason.
-- ===================================================================
ZBB = ZBB or {}
ZBB.Cmd = ZBB.Cmd or {}
ZBB.Cmd.IMPL = ZBB.Cmd.IMPL or {}
ZBB.Cmd.PENDING = ZBB.Cmd.PENDING or {}
ZBB.Ops = ZBB.Ops or {}
local O, IMPL = ZBB.Ops, ZBB.Cmd.IMPL

O.SAY_MIN_GAP_MS = 3000          -- server slow mode (V40): >= 3 s between messages
O.EMOTES = { ceasefire = 1, clap = 1, comefront = 1, comehere = 1, followbehind = 1,
    followme = 1, freeze = 1, insult = 1, moveout = 1, no = 1, salute = 1, shrug = 1,
    signalfire = 1, signalok = 1, stop = 1, surrender = 1, thankyou = 1, thumbsdown = 1,
    thumbsup = 1, undecided = 1, wavebye = 1, wavehi = 1, yes = 1 }   -- ISEmoteRadialMenu
O.PORTION = { all = 1, half = 0.5, quarter = 0.25 }

ZBB.Cmd.PENDING.forage = "foraging works through the search-mode icon system (ISSearchManager); next batch"
ZBB.Cmd.PENDING.build = "building goes through ISBuildingObject placement cursors; next batch"

-- ----------------------------------------------------------------- helpers
local function newActions(p, fn) return ZBB.Cmd.newActionsFrom(p, fn) end

local function squareOf(a)
    return getCell():getGridSquare(a.x, a.y, a.z or 0)
end

--- Items in Tom's inventory, one level into bags, as a Lua list.
function O.carried(p)
    local out = {}
    local items = p:getInventory():getItems()
    for i = 0, items:size() - 1 do
        local it = items:get(i)
        table.insert(out, it)
        if instanceof(it, "InventoryContainer") then
            local inner = it:getInventory():getItems()
            for k = 0, inner:size() - 1 do table.insert(out, inner:get(k)) end
        end
    end
    return out
end

function O.realWeapon(it)
    if not instanceof(it, "HandWeapon") then return false end
    local ok, v = pcall(function()
        return not it:isRanged() and it:getMaxDamage() >= 0.7 and it:getConditionMax() >= 8
    end)
    return ok and v == true
end

--- Cloth Tom can rip into bandages BY HAND (recipes.txt 42.22.2): RipSheets
-- (tag base:sheet -> 10 RippedSheets) and RipClothing (base:ripclothingcotton,
-- IsNotWorn -> RippedSheets, or RippedSheetsDirty from bloody/dirty clothing;
-- both CanBandage). Denim/leather need scissors or a knife: not counted.
-- Curtains come down as a Sheet (take_curtain). Soak 4: Tom bled out over 10
-- minutes with 0 bandages.
function O.ragSource(it)
    local ok, v = pcall(function()
        -- worn by a LIVE character only. #51 arm 20261206_194547: 87 body searches,
        -- 0 rags taken -- InventoryItem.isEquipped() is also true for what a corpse
        -- wears (its container's parent an IsoDeadBody, javap 42.22.2)
        local c = it.getContainer and it:getContainer()
        local par = c and c.getParent and c:getParent()
        if par and instanceof(par, "IsoDeadBody") then
            return it:hasTag(ItemTag.SHEET) or it:hasTag(ItemTag.RIP_CLOTHING_COTTON)
        end
        if it:isWorn() or it:isEquipped() then return false end
        return it:hasTag(ItemTag.SHEET) or it:hasTag(ItemTag.RIP_CLOTHING_COTTON)
    end)
    return ok and v == true
end

--- Worn cotton clothing Tom could take off and rip (what IMPL.strip takes).
function O.wornRagSource(p)
    local ok, v = pcall(function()
        local worn = p:getWornItems()
        for i = 0, worn:size() - 1 do
            local it = worn:get(i):getItem()
            if it and it:hasTag(ItemTag.RIP_CLOTHING_COTTON) then return true end
        end
        return false
    end)
    return ok and v == true
end

local function isSheet(it)
    local ok, v = pcall(function() return it:hasTag(ItemTag.SHEET) end)
    return ok and v == true
end

--- A STAND-IN weapon, for when Tom has nothing better (loop check 5: unarmed
-- all run, 6 deaths, 119 shoves). Scripts 42.22.2: plank 0.6 / 10 (reach
-- 1.3), pan 0.5 / 10, rolling pin 0.5 / 8, pocket knife 0.6 / 10. Not
-- spoons, butter knives, brooms (condition 3) or rakes (4).
function O.makeshiftWeapon(it)
    if not instanceof(it, "HandWeapon") or O.realWeapon(it) then return false end
    local ok, v = pcall(function()
        return not it:isRanged() and it:getMaxDamage() >= 0.5 and it:getConditionMax() >= 8
    end)
    return ok and v == true
end

function O.wearableBag(it)
    if not instanceof(it, "InventoryContainer") then return false end
    local ok, v = pcall(function() return it:canBeEquipped() ~= nil end)
    return ok and v == true
end

--- Worn or held: never dropped by drop_items.
function O.worn(p, it)
    local ok, v = pcall(function()
        return p:isEquipped(it) or (it.isWorn and it:isWorn()) or false
    end)
    return ok and v == true
end

--- Food that feeds: it lowers hunger. A cigarillo or cigarettes are Food to the
-- game (isFood) but have no hunger value (#77: point 9 proof run, the eat reflex
-- "ate" a Base.Cigarillo 324 times in 130 min while hunger rose to 0.92, and
-- find_food stayed damped because food_n was 1). javap 42.23 Food.getHungChange():
-- negative = less hungry. A getter error keeps the old behaviour (counts as food).
function O.nourishes(it)
    local ok, h = pcall(function() return it:getHungChange() end)
    if not ok or type(h) ~= "number" then return true end
    return h < 0
end

--- Food Tom may eat as it is: it feeds (O.nourishes), not rotten, not raw "DangerousUncooked" food
-- (sausage, chicken, dead mouse: food sickness), not poison. Live (food-cap
-- check): Tom died of a slow health drain with no zombie near, carrying raw
-- sausage, a dead mouse and bugs, after the eat reflex had run 6 times.
function O.safeFood(it)
    if not it or not it:isFood() then return false end
    if not O.nourishes(it) then return false end
    local ok, bad = pcall(function()
        if it:isRotten() then return true end
        if it:isbDangerousUncooked() and not it:isCooked() then return true end
        if it:isPoison() or (it:getPoisonPower() or 0) > 0 then return true end
        return false
    end)
    return ok and not bad
end

--- Bugs and such: safe but miserable (UnhappyChange 20+); eaten last.
function O.grimFood(it)
    local ok, u = pcall(function() return it:getUnhappyChange() end)
    return ok and (u or 0) >= 10
end

--- An OPEN wound: not bandaged, and draining. javap 42.22.2 BodyPart.DamageUpdate:
-- each of scratchTime / cutTime / biteTime / deepWoundTime > 0 on an unbandaged
-- part applies damage every tick, bleedingTime > 0 also ReduceGeneralHealth --
-- the bleeding() flag alone is not the drain (crowd c8 s1, 20261204_172158_s1:
-- an unbandaged neck scratch took the part 85 -> 3 and health 92 -> 32 in 70 s
-- with 10 bandages carried and bleeding() false; then he died).
function O.woundOpen(bp)
    local ok, res = pcall(function()
        if bp:bandaged() then return false end
        return bp:bleeding() or bp:getBleedingTime() > 0 or bp:getScratchTime() > 0 or bp:getCutTime() > 0
            or bp:getBiteTime() > 0 or bp:getDeepWoundTime() > 0
    end)
    return ok and res or false
end

--- Bleeding proper (blood loss to general health): the flag or bleedingTime.
function O.bleedsNow(bp)
    local ok, res = pcall(function() return bp:bleeding() or bp:getBleedingTime() > 0 end)
    return ok and res or false
end

function O.findCarried(p, fullType, pred)
    for _, it in ipairs(O.carried(p)) do
        if (fullType == nil or it:getFullType() == fullType) and (pred == nil or pred(it)) then return it end
    end
    return nil
end

local function waterIn(it)
    local fc = it.getFluidContainer and it:getFluidContainer()
    if not fc or fc:isEmpty() then return 0 end
    local w = 0
    pcall(function() w = fc:getSpecificFluidAmount(Fluid.Water) end)
    local t = 0
    pcall(function() t = fc:getSpecificFluidAmount(Fluid.TaintedWater) end)
    -- spawned water bottles pick Water OR CarbonatedWater at random
    -- (items/normal.txt WaterBottle: PickRandomFluid); both quench thirst
    local c = 0
    pcall(function() if Fluid.CarbonatedWater then c = fc:getSpecificFluidAmount(Fluid.CarbonatedWater) end end)
    local sum = (w or 0) + (t or 0) + (c or 0)
    -- DRINKS (#60, Clay: "What about soda and juice?"): cola, pop and juice are
    -- Beverage fluids (scripts/generated/fluids_Beverages.txt, 42.22.2: Cola
    -- thirst -30, hunger -12) that this never counted, so loot left them and
    -- drink never used them. O.DRINKS (run_session --water drinks): a container
    -- of nothing but Beverage that quenches, not poisonous, no alcohol, counts.
    if O.DRINKS and sum == 0 then
        pcall(function()
            local pr = fc:getProperties()
            if fc:isAllCategory(FluidCategory.Beverage) and not fc:isPoisonous()
                and pr:getAlcohol() <= 0 and pr:getThirstChange() < 0 then
                sum = fc:getAmount()
            end
        end)
    end
    return sum
end
O.waterIn = waterIn
O.DRINKS = false

--- Filter tags for take/drop. Anything not listed matches DisplayCategory.
O.TAGS = {
    Food    = function(it) return O.safeFood(it) and not O.grimFood(it) end,
    Water   = function(it) return waterIn(it) > 0 end,
    -- a REAL melee weapon. Live: "any HandWeapon" filled Tom's bags with
    -- spoons (MaxDamage 0.1, ConditionMax 3) and pans (0.5). Scripts 42.22.2:
    -- kitchen knife 0.7/10, hammer 1.0/10, bat 1.1/15, crowbar 1.15/15.
    Weapon  = function(it) return O.realWeapon(it) end,
    Bandage = function(it) return it:isCanBandage() end,
    -- a bag Tom can WEAR (CanBeEquipped, e.g. base:back). Live: "any
    -- container" took sewing kits and toolboxes, full of thread and tools.
    Bag     = function(it) return O.wearableBag(it) end,
    Rag     = function(it) return O.ragSource(it) end,
    Makeshift = function(it) return O.makeshiftWeapon(it) end,
    -- #51 (loot the kills): pills, disinfectant, splints -- scripts 42.22.2
    -- DisplayCategory FirstAid (Pills, PillsVitamins, ...); keys are ItemType base:key
    Medicine = function(it) return it:getDisplayCategory() == "FirstAid" and not it:isCanBandage() end,
    Key     = function(it) return instanceof(it, "Key") end,
}

function O.matches(it, filter)
    if not filter then return true end
    local J = ZBB.Json
    if filter.items and filter.items.__n > 0 then
        local hit = false
        for i = 1, filter.items.__n do if it:getFullType() == filter.items[i] then hit = true end end
        if not hit then return false end
    end
    if filter.tags and filter.tags.__n > 0 then
        local hit = false
        for i = 1, filter.tags.__n do
            local tag = filter.tags[i]
            local fn = O.TAGS[tag]
            local ok, v = pcall(function()
                if fn then return fn(it) end
                return it:getDisplayCategory() == tag
            end)
            if ok and v then hit = true end
        end
        if not hit then return false end
    end
    return true
end

local function containersOn(sq)
    local out = {}
    local objs = sq:getObjects()
    for i = 0, objs:size() - 1 do
        local o = objs:get(i)
        for k = 0, o:getContainerCount() - 1 do table.insert(out, o:getContainerByIndex(k)) end
    end
    -- corpses (killed zombies): their clothing is cloth for bandages
    pcall(function()
        local bodies = sq:getDeadBodys()
        for i = 0, bodies:size() - 1 do
            local c = bodies:get(i):getContainer()
            if c then table.insert(out, c) end
        end
    end)
    return out
end

local function doorOrWindowOn(sq)
    local objs = sq:getObjects()
    for i = 0, objs:size() - 1 do
        local o = objs:get(i)
        if instanceof(o, "IsoDoor") then return o, "door" end
        if instanceof(o, "IsoThumpable") and o:isDoor() then return o, "door" end
        if instanceof(o, "IsoWindow") then return o, "window" end
    end
    return nil
end

local function playerNum(p) return p:getPlayerNum() end

-- ----------------------------------------------------------------- movement
--- What Tom's body is doing, for failure reasons. Live (no-clear check):
-- 10+ swings in a row "never started" and a 15 s flee moved 0.1 tiles while
-- health drained 100 -> 0; the melee gates were all true, so something else
-- (a hit reaction, a knockdown, a grapple) held him.
function O.pose(p)
    local function flag(fn) local ok, v = pcall(fn) return ok and tostring(v) or "?" end
    return "hitReact=" .. flag(function() return p:hasHitReaction() and p:getHitReaction() or false end)
        .. " knocked=" .. flag(function() return p:isKnockedDown() end)
        .. " bumped=" .. flag(function() return p:isBumped() and p:getBumpType() or false end)
        .. " gettingUp=" .. flag(function() return p:isGettingUp() end)
        .. " sitGround=" .. flag(function() return p:isSitOnGround() end)
        .. " grappled=" .. flag(function() return p:isBeingGrappled() end)
        .. " state=" .. flag(function() local s = p:getCurrentState(); return s and s:getClass():getSimpleName() or "none" end)
        .. " endur=" .. flag(function() return p:getMoodles():getMoodleLevel(MoodleType.ENDURANCE) end)
        .. " surr=" .. tostring(O.surrounding(p))
end

--- Zombies attacking Tom from the squares around him, as the game counts them
-- for the DRAG-DOWN (javap 42.22.2, BodyDamage.AddRandomDamageFromZombie): a
-- bite that lands with this many >= 3 (Zombie Strength 2; 2 if superhuman, 6
-- if weak) is instant death (hit reaction EndDeath, ZombiesDragDown=true).
-- IsoGameCharacter.getSurroundingAttackingZombies(false): standing ones on
-- the 3x3 squares, targeting him, within 0.9 tiles; crawlers left out. -1 if
-- the call fails.
function O.surrounding(p)
    local ok, v = pcall(function() return p:getSurroundingAttackingZombies(false) end)
    return ok and v or -1
end

-- B42 resets setRunning/setSprinting from the keyboard EVERY tick
-- (IsoPlayer.update: setRunning(false), setSprinting(false), then from
-- InputState), so a flag set once did nothing: every run_to / sprint_to so
-- far was a WALK (live: Tom "fled" fast shamblers and lost 97 health in 20 s).
-- UpdateInputState copies isForceRun / isForceSprint (CharacterInputComponent,
-- default methods on IsoPlayer) into the input state, but update() clears
-- both on a tick with no move direction -- so O.applyBoost (ZBB_Main, every
-- tick) re-asserts them while the walk lasts. BOOST_MS is a safety net.
O.BOOST_MS = 20000
O.boost = nil
local function setForce(p, mode)
    pcall(function() p:setForceRun(mode == "run") end)
    pcall(function() p:setForceSprint(mode == "sprint") end)
end
-- FACING (user: never turn Tom's back on a zombie): PathFindBehavior2.update
-- (javap 42.22.2) skips turning the walker toward the path while
-- chr.isAiming() -- so a walk made while aiming is a strafe / backpedal, and
-- applyBoost keeps the aim up and Tom facing `face` every tick.
local function setFacing(p, z)
    if z then
        pcall(function() p:setForceAim(true) end)
        pcall(function() p:setIsAiming(true) end)
        pcall(function() p:faceThisObject(z) end)
    else
        pcall(function() p:setForceAim(false) end)
        pcall(function() p:setIsAiming(false) end)
    end
end
O.STEP_MS = 4000
local function walkWith(mode)
    return function(p, a)
        local sq = squareOf(a)
        if not sq then return nil, "failed", "square_not_loaded" end
        -- sitting (IMPL.sit): get up first -- a flee or a new goal's walk from the ground
        pcall(function() if p:isSitOnGround() then p:setVariable("forceGetUp", true) end end)
        -- an agent run / sprint goes round fences too (see routeFor); a step does not
        local wps, rt = nil, nil
        if mode ~= "walk" and not a.face then wps, rt = O.routeFor(p, a) end
        local acts = {}
        for _, wsq in ipairs(wps or { sq }) do table.insert(acts, ISWalkToTimedAction:new(p, wsq)) end
        local act = acts[#acts]
        local face = nil
        if a.face then face = O.nearestZombie(p, a.face) end      -- defined further down; resolved at call time
        local b = { mode = mode, act = act, face = face,
                    untilMs = getTimestampMs() + (mode == "walk" and O.STEP_MS
                        or math.max(O.BOOST_MS, rt and rt.len * 1000 or 0)) }
        O.boost = b
        if face then O.lastStep = b end
        setForce(p, mode)
        if face then setFacing(p, face) end
        local function done()
            if O.boost == b then O.boost = nil; setForce(p, nil); if b.face then setFacing(p, nil) end end
        end
        local oPerform = act.perform
        act.perform = function(self, ...) done(); return oPerform(self, ...) end
        for _, x in ipairs(acts) do
            local oStop = x.stop
            x.stop = function(self, ...) done(); return oStop(self, ...) end
        end
        if #acts == 1 then return act end
        return { actions = acts }
    end
end
-- ----------------------------------------------------------------- routes
-- FENCES (user, 2026-12-02: "Tom hops a lot of fences. This leads to muscle
-- fatigue and strains ... walk around obstructions unless a threat is blocking
-- his path"). The game's pathfinder sets canClimbFences = true for every player
-- (PMMover.set, javap 42.22.2) and Lua cannot turn it off; and a low fence is
-- not "blocked" (IsoGridSquare.isBlockedTo = wall / window / door / stairs), it
-- is HOPPABLE (isHoppableTo). So Tom routes himself: A* over the squares around
-- him, a fence edge costing FENCE_COST steps, and the game gets short
-- waypoints with no fence between them. A route that still needs a fence (none
-- round within ROUTE_MAX_NODES) is left to the game, as before.
O.FENCE_COST = 40
O.ROUTE_MAX_NODES = 2500
O.ROUTE_MIN = 4               -- shorter walks go straight
O.ROUTE_MAX_DIST = 60         -- longer ones (Manhattan) too: the agent walks far in legs
O.WAYPOINT_MAX = 14           -- the longest straight piece handed to the game
O.HOP_PROBE = 0.5             -- a hop's price in the "would the game hop?" probe (see routeFor)
local function edgeCost(a, b)
    if not b then return nil end
    if b.isFree and not b:isFree(false) then return nil end
    if a:isWindowTo(b) then return nil end
    local d = a:getDoorTo(b)
    if d then
        local okL, locked = pcall(function() return (not d:IsOpen()) and (d:isLocked() or d:isLockedByKey() or d:isBarricaded()) end)
        if okL and locked then return nil end
        return 2, false
    end
    -- HOPPABLE BEFORE BLOCKED (sprint s6, fence_hop diagnostics: a low fence
    -- reads isHoppableTo true AND isBlockedTo true -- isBlockedTo is isWallTo
    -- first, javap 42.22.2, and a fence's collide edge is a "wall". Checked
    -- the other way round, every fence was a wall to the router: the probe
    -- never saw a hop, nothing was routed, and the game hopped.)
    local okH, hop = pcall(function() return a:isHoppableTo(b) end)
    if okH and hop then return O.fenceCostNow or O.FENCE_COST, true end
    if a:isBlockedTo(b) then return nil end
    return 1, false
end
O.edgeCost = edgeCost

--- Straight piece a -> b crossing no wall and no fence (see lineClear).
function O.lineNoHop(sx, sy, tx, ty, zz)
    local cell = getCell()
    local x, y = sx, sy
    local cur = cell:getGridSquare(x, y, zz)
    if not cur then return false end
    for _ = 1, 40 do
        if x == tx and y == ty then return true end
        local dx, dy = tx - x, ty - y
        local sx1 = dx > 0 and 1 or (dx < 0 and -1 or 0)
        local sy1 = dy > 0 and 1 or (dy < 0 and -1 or 0)
        local first, second
        if math.abs(dx) >= math.abs(dy) then first, second = { x + sx1, y }, (sy1 ~= 0) and { x, y + sy1 } or nil
        else first, second = { x, y + sy1 }, (sx1 ~= 0) and { x + sx1, y } or nil end
        local moved = false
        for _, c in ipairs({ first, second }) do
            if c and not moved then
                local nxt = cell:getGridSquare(c[1], c[2], zz)
                local cost, hop = edgeCost(cur, nxt)
                if cost and not hop then x, y, cur, moved = c[1], c[2], nxt, true end
            end
        end
        if not moved then return false end
    end
    return false
end

--- A* from Tom's square to (tx, ty). Returns { waypoints = {{x,y},...}, hops =,
-- len =, nodes = } or nil (target unloaded, or not found within the budget).
-- near: end on any square within this many steps (Manhattan) of the target --
-- a container's own square is usually solid (a counter), so a search ends next to it.
-- goal(x, y): with near, end only on a square within near that it accepts (see approach).
function O.route(p, tx, ty, zz, fenceCost, near, goal)
    near = near or 0
    local cell = getCell()
    local sx, sy = math.floor(p:getX()), math.floor(p:getY())
    zz = zz or math.floor(p:getZ())
    if not cell:getGridSquare(tx, ty, zz) then return nil end
    local function key(x, y) return x * 100000 + y end
    -- (scaled by a sub-1 hop price, or it would overestimate and miss the hop way)
    local hw = math.min(1, fenceCost or 1)
    local function h(x, y) return hw * math.max(0, math.abs(x - tx) + math.abs(y - ty) - near) end
    local heap, g, from, closed = {}, {}, {}, {}
    local function push(f, x, y)
        local n = { f = f, x = x, y = y }
        table.insert(heap, n)
        local i = #heap
        while i > 1 do
            local pi = math.floor(i / 2)
            if heap[pi].f <= heap[i].f then break end
            heap[pi], heap[i] = heap[i], heap[pi]; i = pi
        end
    end
    local function pop()
        local top = heap[1]
        local last = table.remove(heap)
        if #heap > 0 then
            heap[1] = last
            local i = 1
            while true do
                local l, r, m = i * 2, i * 2 + 1, i
                if heap[l] and heap[l].f < heap[m].f then m = l end
                if heap[r] and heap[r].f < heap[m].f then m = r end
                if m == i then break end
                heap[m], heap[i] = heap[i], heap[m]; i = m
            end
        end
        return top
    end
    O.fenceCostNow = fenceCost
    g[key(sx, sy)] = 0
    push(h(sx, sy), sx, sy)
    local nodes, found = 0, false
    local goalKey = key(tx, ty)
    while #heap > 0 do
        local n = pop()
        local k = key(n.x, n.y)
        if not closed[k] then
            closed[k] = true
            nodes = nodes + 1
            if math.abs(n.x - tx) + math.abs(n.y - ty) <= near and (not goal or goal(n.x, n.y)) then
                found = true; goalKey = k; break
            end
            if nodes >= O.ROUTE_MAX_NODES then break end
            local a = cell:getGridSquare(n.x, n.y, zz)
            if a then
                for _, d in ipairs({ { 1, 0 }, { -1, 0 }, { 0, 1 }, { 0, -1 } }) do
                    local x, y = n.x + d[1], n.y + d[2]
                    local kk = key(x, y)
                    if not closed[kk] then
                        local cost = edgeCost(a, cell:getGridSquare(x, y, zz))
                        if cost then
                            local ng = g[k] + cost
                            if g[kk] == nil or ng < g[kk] then
                                g[kk], from[kk] = ng, k
                                push(ng + h(x, y), x, y)
                            end
                        end
                    end
                end
            end
        end
    end
    O.fenceCostNow = nil
    if not found then return nil end
    local path, k = {}, goalKey
    while k do
        table.insert(path, 1, { math.floor(k / 100000), k % 100000 })
        k = from[k]
    end
    -- hops on the way, and waypoints: the farthest point reachable in a
    -- straight, fence-free line, at most WAYPOINT_MAX path steps on
    local hops = 0
    for i = 2, #path do
        local a = cell:getGridSquare(path[i - 1][1], path[i - 1][2], zz)
        local _, hop = edgeCost(a, cell:getGridSquare(path[i][1], path[i][2], zz))
        if hop then hops = hops + 1 end
    end
    local wps, i = {}, 1
    while i < #path do
        local j = math.min(#path, i + O.WAYPOINT_MAX)
        while j > i + 1 and not O.lineNoHop(path[i][1], path[i][2], path[j][1], path[j][2], zz) do j = j - 1 end
        table.insert(wps, path[j])
        i = j
    end
    return { waypoints = wps, hops = hops, len = #path - 1, nodes = nodes }
end

O.ROUTE_THREAT = 6            -- a zombie this close: no detour (a fence may be the way out)
--- The waypoint squares for an AGENT walk / run to a.x, a.y (see route), or nil
-- for a plain one: short or long walks, other floors, a reflex order (flee
-- legs keep the game's own path -- planning must not delay them), a zombie
-- within ROUTE_THREAT, no fence-free way round, or one piece is enough.
function O.routeFor(p, a)
    if ZBB.Cmd and ZBB.Cmd.internalCall then return nil end
    O.lastRouteMs = getTimestampMs()
    local zz = a.z or 0
    local dx, dy = a.x - math.floor(p:getX()), a.y - math.floor(p:getY())
    local man = math.abs(dx) + math.abs(dy)
    if man < O.ROUTE_MIN or man > O.ROUTE_MAX_DIST or math.floor(p:getZ()) ~= zz then
        O.lastRoute = { legs = 1, op = a.op, why = "dist" }; return nil
    end
    local okT, threat = pcall(function()
        local zl = getCell():getZombieList()
        for i = 0, zl:size() - 1 do
            local z = zl:get(i)
            if not z:isDead() and p:DistTo(z) <= O.ROUTE_THREAT then return true end
        end
        return false
    end)
    if okT and threat then O.lastRoute = { legs = 1, op = a.op, why = "threat" }; return nil end
    -- sprint s2: 32 routes, all straight lines cut into legs (a stop at each
    -- waypoint, for nothing). Route only when the SHORTEST way hops a fence --
    -- the way the game would likely take. The probe prices a hop at
    -- HOP_PROBE steps (sprint s3: priced at 1, a hop-free way of the SAME
    -- length won the tie, nothing was routed, and the game's any-angle path
    -- hopped 14 times): a hop that is no longer than going round counts.
    local near = a.adj or 0
    local okS, short = pcall(O.route, p, a.x, a.y, zz, O.HOP_PROBE, near)
    O.fenceCostNow = nil
    if not (okS and short and short.hops > 0) then O.lastRoute = { legs = 1, op = a.op, straight = true }; return nil end
    local okR, rt = pcall(O.route, p, a.x, a.y, zz, nil, near)
    O.fenceCostNow = nil
    O.lastRoute = { legs = 1, len = okR and rt and rt.len or nil, hops = okR and rt and rt.hops or nil,
        nodes = okR and rt and rt.nodes or nil, op = a.op }
    if not (okR and rt) then return nil end
    if rt.hops > 0 then
        pcall(function() ZBB.State.event("route", { legs = 1, hops = rt.hops, len = rt.len, nodes = rt.nodes, op = a.op }) end)
        return nil
    end
    if #rt.waypoints < 2 then return nil end
    local out = {}
    for _, w in ipairs(rt.waypoints) do
        local wsq = getCell():getGridSquare(w[1], w[2], zz)
        if wsq then table.insert(out, wsq) end
    end
    if #out < 2 then return nil end
    O.lastRoute.legs = #out
    pcall(function() ZBB.State.event("route", { legs = #out, len = rt.len, nodes = rt.nodes, direct = man, op = a.op }) end)
    return out, rt
end

-- FURNITURE (live 20261205_122849_s2, docs/AGENT.md "Walking round furniture"):
-- a bait "go" walk_to the zombie's own square, the zombie behind a couch, was
-- "stopped" in ~0.5 s every time and Tom never moved. ISWalkToTimedAction.update
-- forceStops when PathFindBehavior2.update returns Failed (javap 42.22.2): the
-- game's path to that square failed, and routeFor leaves any walk with a zombie
-- within ROUTE_THREAT to the game. An ENGAGE walk (walk_to adj, or a target Tom
-- cannot stand on) instead goes to a STANDABLE square within adj (Chebyshev) of
-- the target, routed by Tom's own A* -- edgeCost refuses a square that is not
-- isFree(false), which is false on solid / solidtrans (couch, table, counter)
-- and no-floor squares (javap 42.22.2) -- so the way goes round the furniture.
--- Waypoint squares to there; {} = already there; nil, why when there is no
-- way ("no_route") or the target is not loaded / on another floor.
function O.approach(p, tx, ty, zz, adj)
    adj = adj or 1
    local cell = getCell()
    if not cell:getGridSquare(tx, ty, zz) then return nil, "square_not_loaded" end
    if math.floor(p:getZ()) ~= zz then return nil, "other_floor" end
    local function goal(x, y)
        if math.max(math.abs(x - tx), math.abs(y - ty)) > adj then return false end
        if adj > 0 and x == tx and y == ty then return false end   -- not onto it
        local s = cell:getGridSquare(x, y, zz)
        return s ~= nil and ZBB.Cmd.standable(s)
    end
    local px, py = math.floor(p:getX()), math.floor(p:getY())
    if goal(px, py) then return {} end
    local okR, rt = pcall(O.route, p, tx, ty, zz, nil, 2 * adj, goal)
    O.fenceCostNow = nil
    O.lastRoute = { legs = 0, op = "approach", len = okR and rt and rt.len or nil,
        hops = okR and rt and rt.hops or nil, nodes = okR and rt and rt.nodes or nil }
    if not (okR and rt) then
        pcall(function() ZBB.State.event("route", { op = "approach", why = "no_route", x = tx, y = ty }) end)
        return nil, "no_route"
    end
    local out = {}
    for _, w in ipairs(rt.waypoints) do
        local wsq = cell:getGridSquare(w[1], w[2], zz)
        if wsq then table.insert(out, wsq) end
    end
    if #out == 0 then return nil, "no_route" end
    O.lastRoute.legs = #out
    pcall(function() ZBB.State.event("route", { op = "approach", legs = #out, len = rt.len, hops = rt.hops, nodes = rt.nodes }) end)
    return out, rt
end

--- What a fence hop crossed, for the fence_hop event (sprint s4: an agent walk_to
-- of 25 tiles, nothing within 27, hopped -- yet the probe saw no hop on any
-- shortest way). The edge ahead of Tom's facing: hoppable / blocked / free as
-- the router reads them, the sprites on both squares, and the last routing
-- decision (op, why, age) -- so the next run names what the router misses.
function O.hopDiag(p)
    local out = {}
    pcall(function()
        local a = p:getCurrentSquare()
        local v = p:getForwardDirection()
        local fx, fy = v:getX(), v:getY()
        local dx, dy = 0, 0
        if math.abs(fx) >= math.abs(fy) then dx = fx > 0 and 1 or -1 else dy = fy > 0 and 1 or -1 end
        local b = getCell():getGridSquare(a:getX() + dx, a:getY() + dy, a:getZ())
        out.dir = dx .. "," .. dy
        local function names(s)
            if not s then return "" end
            local t, os = {}, s:getObjects()
            for i = 0, math.min(os:size(), 5) - 1 do
                local o = os:get(i)
                local okS, nm = pcall(function() local sp = o:getSprite(); return sp and sp:getName() end)
                table.insert(t, (okS and nm) or tostring(o:getObjectName()))
            end
            return table.concat(t, "|")
        end
        out.sa, out.sb = names(a), names(b)
        if b then
            out.cost = edgeCost(a, b)
            out.hop = a:isHoppableTo(b) == true
            out.blk = a:isBlockedTo(b) == true
            if b.isFree then out.free = b:isFree(false) == true end
        end
    end)
    local lr = O.lastRoute
    if lr then
        out.r_op, out.r_why, out.r_legs, out.r_hops = lr.op, lr.why or (lr.straight and "no_hop_probe") or nil, lr.legs, lr.hops
        out.r_age = O.lastRouteMs and (getTimestampMs() - O.lastRouteMs) or nil
    end
    return out
end

--- Fence-free waypoints to NEXT TO square sq for a walkAdj op (sprint s3: 6 of
-- 8 agent fence hops were walks to a container, which never went through
-- routeFor). All but the last: walkAdj takes the final step. {} = walk as before.
function O.adjRoute(p, sq, op)
    local okR, wps = pcall(O.routeFor, p, { x = sq:getX(), y = sq:getY(), z = sq:getZ(), op = op, adj = 1 })
    if not (okR and wps) then return {} end
    table.remove(wps)
    return wps
end

IMPL.run_to = walkWith("run")
IMPL.sprint_to = walkWith("sprint")
-- a short step that keeps facing zombie `face` (sidestep, back off, dodge)
IMPL.step_to = walkWith("walk")

function O.applyBoost(p)
    local b = O.boost
    if not b or not p then return end
    if getTimestampMs() > b.untilMs then
        O.boost = nil; setForce(p, nil); if b.face then setFacing(p, nil) end
        return
    end
    setForce(p, b.mode)
    if b.face then
        if b.face:isDead() then b.face = nil; setFacing(p, nil)
        else
            -- the worst facing during the walk, BEFORE re-facing this tick
            pcall(function()
                local fd = p:getForwardDirection()
                local dx, dy = b.face:getX() - p:getX(), b.face:getY() - p:getY()
                local l = math.sqrt(dx * dx + dy * dy)
                if l > 0.01 then
                    local d = (fd:getX() * dx + fd:getY() * dy) / l
                    if b.faceMin == nil or d < b.faceMin then b.faceMin = d end
                end
            end)
            setFacing(p, b.face)
        end
    end
end

--- Facing only, from Events.OnPlayerUpdate (fires inside IsoPlayer.update).
-- Live (loop check 4): even 1.4-tile back-offs hit face_min -0.93..-1.0 --
-- the OnTick re-face loses to the pathfinder turning him. A second re-face
-- from inside the player's own update may land after it.
function O.refaceInUpdate(p)
    local b = O.boost
    if b and b.face and p and not b.face:isDead() then
        b.facedInUpdate = (b.facedInUpdate or 0) + 1
        setFacing(p, b.face)
    end
end

function O.clearBoost(p)
    local b = O.boost
    if b then O.boost = nil; if p then setForce(p, nil); if b.face then setFacing(p, nil) end end end
end

IMPL.face = function(p, a)
    p:faceLocation(a.x, a.y)
    return nil, "completed"
end

-- see ZBB_Reflex HOLD
IMPL.hold = function(p, a)
    if not ZBB.Reflex then return nil, "failed", "no_reflex" end
    if (a.seconds or 0) <= 0 then ZBB.Reflex.holdAt = nil
    else ZBB.Reflex.holdAt = { x = a.x, y = a.y, untilMs = getTimestampMs() + a.seconds * 1000 } end
    return nil, "completed"
end

-- ----------------------------------------------------------------- combat
-- MELEE goes through IsoPlayer:pressedAttack() -> CombatManager.pressedAttack,
-- the exact Java path a mouse click takes (javap, 42.22.2). It refuses unless
-- isDoShove() or isWeaponReady() (aiming with the weapon raised), then starts
-- the animation-driven swing whose hit is synced to the server.
-- The first version called DoAttack(0) directly: live, it returned false
-- every time -- DoAttack returns false for bare hands (no HandWeapon) and
-- skips the input/animation path entirely.
-- These are TICKERS (see ZBB_Cmd.tickAll), not timed actions: vanilla's
-- attack hook clears the action queue when a swing starts.
O.MELEE_REACH = 2.0          -- swing only inside this
O.ENGAGE_RANGE = 4.0         -- accept a target this far and wait for it to close
O.READY_TIMEOUT_MS = 1500
O.SWING_START_TIMEOUT_MS = 1000
-- crowd sprint c3: shoves pressed straight out of a sprint "completed" in
-- 99-217 ms with hits -1 (the collision check never ran). Stop running first.
O.SETTLE_MS = 400

O.STOMP_REACH = 1.2          -- a stomp / ground hit lands inside this
O.STOMP_APPROACH_MS = 4000
-- live (user, footwork check): Tom stepped out of a door with a zombie on his
-- left and swung straight ahead; 24 of 27 shoves missed (hits = 0). T0 shoved
-- at anything within 3 tiles while the shove only targeted one within 2 --
-- so most shoves went at the air, wherever Tom faced. Now every swing has a
-- target, gets within reach of it, and waits until Tom FACES it.
O.SHOVE_REACH = 1.4          -- a bare-hand shove lands inside this
O.FACE_DOT = 0.87            -- facing = within ~30 degrees
O.FACE_TIMEOUT_MS = 800      -- turn this long at most, then swing anyway
O.STOMP_WALK_TRIES = 3
O.BACK_MARGIN = 0.1          -- armed: step back when within MinRange + this (see swingTicker)
O.BACK_TO = 0.35             -- ... to MinRange + this from the target
O.BACK_MS = 1200             -- ... for this long at most, then swing anyway
O.NO_BACK_AIMED = true       -- not for a ground hit (armed verification 1: backed 10 of 71 landed, not 29 of 54)
O.SHOVE_APPROACH_MS = 2500

--- How far the held weapon reaches. Live (2nd footwork check): 7 of 9
-- weapon swings missed -- Tom swung from up to MELEE_REACH (2.0) tiles while
-- the weapons reach 0.9-1.3 (scripts 42.22.2: kitchen knife 0.9, hammer 1.1,
-- bat / crowbar 1.25, plank 1.3). Swing from inside 90 % of the real range.
function O.weaponReach(p)
    local ok, r = pcall(function() return p:getPrimaryHandItem():getMaxRange(p) end)
    if ok and type(r) == "number" and r > 0 then return math.max(0.7, math.min(O.MELEE_REACH, r * 0.9)) end
    return 1.1
end

--- Is Tom facing z (forward vector within ~30 degrees of the way to it)?
function O.facing(p, z)
    local ok, v = pcall(function()
        local fd = p:getForwardDirection()
        local dx, dy = z:getX() - p:getX(), z:getY() - p:getY()
        local l = math.sqrt(dx * dx + dy * dy)
        if l < 0.01 then return true end
        return (fd:getX() * dx + fd:getY() * dy) / l >= O.FACE_DOT
    end)
    return (not ok) or v == true      -- no way to tell: do not block the swing
end

local function busySwinging(p)
    local ok, v = pcall(function()
        return p:isPerformingAttackAnimation() or p:isPerformingShoveAnimation() or p:isPerformingStompAnimation()
            or p:getMeleeDelay() > 0 or p:hasHitReaction()
    end)
    return ok and v == true
end

--- Is a zombie down (knocked over, lying, crawling)? Vanilla's
-- CombatManager.calculateAttackVars (javap 42.22.2) sorts targets into
-- targetsProne / targetsStanding and, when the prone one is better, sets
-- aimAtFloor: a shove becomes a STOMP and a weapon swing a ground hit. So
-- the bridge only has to get Tom in reach and press attack.
function O.prone(z)
    local ok, v = pcall(function() return z:isProne() or z:isKnockedDown() or z:isOnFloor() end)
    return ok and v == true
end

--- Is the straight 4-connected grid line from (sx,sy) to (tx,ty) on floor
-- zz free of walls, closed doors and windows? Each step asks
-- IsoGridSquare:isBlockedTo / getDoorTo / isWindowTo (javap 42.22.2). On a
-- diagonal it tries the other axis before giving up. Returns clear, and the
-- first closed door in the way if a door is what blocks.
function O.lineClear(sx, sy, tx, ty, zz)
    local cell = getCell()
    local x, y = sx, sy
    local cur = cell:getGridSquare(x, y, zz)
    if not cur then return false, nil end
    local function stepBlocked(a, b)
        if not b then return true, nil end
        local d = a:getDoorTo(b)
        if d and not d:IsOpen() then return true, d end
        if a:isWindowTo(b) or a:isBlockedTo(b) then return true, nil end
        return false, nil
    end
    local door = nil
    for _ = 1, 24 do
        if x == tx and y == ty then return true, nil end
        local dx, dy = tx - x, ty - y
        local sx1 = dx > 0 and 1 or (dx < 0 and -1 or 0)
        local sy1 = dy > 0 and 1 or (dy < 0 and -1 or 0)
        local first, second
        if math.abs(dx) >= math.abs(dy) then first, second = { x + sx1, y }, (sy1 ~= 0) and { x, y + sy1 } or nil
        else first, second = { x, y + sy1 }, (sx1 ~= 0) and { x + sx1, y } or nil end
        local moved = false
        for _, c in ipairs({ first, second }) do
            if c and not moved then
                local nxt = cell:getGridSquare(c[1], c[2], zz)
                local blocked, d = stepBlocked(cur, nxt)
                if not blocked then x, y, cur, moved = c[1], c[2], nxt, true
                elseif d and not door then door = d end
            end
        end
        if not moved then return false, door end
    end
    return false, door
end

--- Can Tom get at this zombie in a straight line? Live: Tom swung at the
-- air for minutes at a zombie banging on the other side of a closed door.
function O.reach(p, z)
    local zz = math.floor(p:getZ())
    if math.floor(z:getZ()) ~= zz then return false, nil end
    return O.lineClear(math.floor(p:getX()), math.floor(p:getY()), math.floor(z:getX()), math.floor(z:getY()), zz)
end

--- Nearest live zombie. id >= 0 picks that one. `filter(z, d)` may reject.
local function nearestZombie(p, id, filter)
    local best, bestD = nil, 999
    local list = getCell():getZombieList()
    for i = 0, list:size() - 1 do
        local z = list:get(i)
        if not z:isDead() then
            local d = p:DistTo(z)
            if (id == nil or id < 0 or z:getOnlineID() == id) and d < bestD
                and (filter == nil or filter(z, d)) then best, bestD = z, d end
        end
    end
    return best, bestD
end
O.nearestZombie = nearestZombie

local function swingTicker(p0, z, shove, why, reachOverride, aim, faceAt)
    local phase, t0, started, approached, faceT, settleT = "ready", nil, false, false, nil, nil
    local backT, backing = nil, false
    -- aim (stomps): a function giving the point to face and measure reach to --
    -- a downed zombie's HEAD, not its root (the feet end). faceAt (armed ground
    -- hit): face this point instead, while reach is measured to aim
    local function dist(p)
        if aim then local ax, ay = aim(); local dx, dy = p:getX() - ax, p:getY() - ay; return math.sqrt(dx * dx + dy * dy) end
        return p:DistTo(z)
    end
    return function(p, r, now)
        t0 = t0 or now
        if z and z:isDead() then p:setDoShove(false); return "completed", "target_dead" end
        if faceAt then local fx, fy = faceAt(); p:faceLocation(fx, fy)
        elseif aim then local ax, ay = aim(); p:faceLocation(ax, ay)
        elseif z then p:faceThisObject(z) end
        if phase == "ready" then
            if not shove then p:setIsAiming(true) end
            -- out of reach: wait for it to close, then step to it (shove and weapon alike)
            local reach = reachOverride or (shove and O.SHOVE_REACH or O.weaponReach(p))
            if z and dist(p) > reach then
                if not approached and now - t0 > 500 then
                    approached = true
                    local zs = z:getCurrentSquare()
                    if zs then
                        local okW = pcall(function() ISTimedActionQueue.add(ISWalkToTimedAction:new(p, zs)) end)
                        if not okW then approached = "failed" end
                    end
                end
                -- live (loop check 10): 48 shoves waited the full 4.5 s for a
                -- zombie that never came (3.6 min): a shove gives up sooner, and
                -- the failure counts as a MISS (T0 sidesteps, then gives up on it)
                if now - t0 > (shove and O.SHOVE_APPROACH_MS or O.READY_TIMEOUT_MS * 3) then
                    pcall(function() ISTimedActionQueue.clear(p) end)
                    r.hits = 0
                    return "failed", "target_never_in_reach"
                end
                return nil
            end
            if approached == true then
                pcall(function() ISTimedActionQueue.clear(p) end)   -- stop walking; swing now
                approached = "done"
            end
            -- TURN FIRST: swing only once Tom faces it (or after FACE_TIMEOUT_MS)
            if z and not aim and not O.facing(p, z) then
                faceT = faceT or now
                if now - faceT < O.FACE_TIMEOUT_MS then return nil end
            end
            if shove then
                -- out of a run / sprint: drop it and let him stop (see SETTLE_MS)
                local okM, moving = pcall(function() return p:isSprinting() or p:isRunning() end)
                if okM and moving then
                    O.clearBoost(p)
                    pcall(function() p:setSprinting(false); p:setRunning(false) end)
                    settleT = settleT or now
                    if now - settleT < O.SETTLE_MS then return nil end
                end
                -- the SHOVE KEY's own path (IsoPlayer update, javap 42.22.2):
                -- authorized + no attack animation + melee delay elapsed ->
                -- setDoShove(true), setIsAiming(false), AttemptAttack(charge).
                -- First live try used pressedAttack with doShove set: refused,
                -- because doShove is recomputed from input every frame.
                if p:isPerformingAttackAnimation() or p:getMeleeDelay() > 0 then
                    if now - t0 > O.READY_TIMEOUT_MS then return "failed", "still_recovering_from_last_swing" end
                    return nil
                end
                if not p:isAuthorizedHandToHand() then return "failed", "hand_to_hand_not_authorized" end
                p:setIsAiming(false)
                p:setDoShove(true)
                pcall(function() p:setLastHitCount(-1) end)
                -- pressedAttack is the path that WORKS for attacks (live run 3);
                -- AttemptAttack alone runs vanilla's attackHook, which returns
                -- unless isAuthorizeMeleeAction() -- set only by the input/anim
                -- path (live run 4: refused). Fall back only if no swing began.
                p:pressedAttack()
                if not p:isAttackStarted() then p:AttemptAttack(0) end
                phase, t0 = "swing", now
                return nil
            end
            -- (weapon) a target slightly out of reach is usually closing in
            -- (live: the zombie sat at 2.0x tiles); an unaware one never comes
            -- (target_never_closed_in): both handled above, for shoves too
            -- TOO CLOSE = A SHOVE (armed trial a1: 16 bat swings landed for 0.0
            -- damage). CombatManager (javap 42.22.2): a target nearer than the
            -- weapon's MinRange (distSq < MinRange^2; bat 0.61) sets doShove --
            -- the swing becomes a shove. Step back first; after BACK_MS swing anyway.
            if z and not (aim and O.NO_BACK_AIMED) then
                local okR, minR = pcall(function() return p:getPrimaryHandItem():getMinRange() end)
                local dz = p:DistTo(z)
                r.d0 = math.floor(dz * 100 + 0.5) / 100
                if okR and type(minR) == "number" and dz < minR + O.BACK_MARGIN then
                    backT = backT or now
                    if now - backT < O.BACK_MS then
                        if not backing then
                            backing = true
                            r.backed = (r.backed or 0) + 1
                            local ux, uy = p:getX() - z:getX(), p:getY() - z:getY()
                            local l = math.max(0.05, math.sqrt(ux * ux + uy * uy))
                            local to = minR + O.BACK_TO
                            pcall(function() ISTimedActionQueue.add(ISPathFindAction:pathToLocationF(p,
                                z:getX() + ux / l * to, z:getY() + uy / l * to, p:getZ())) end)
                        end
                        return nil
                    end
                end
                if backing then pcall(function() ISTimedActionQueue.clear(p) end); backing = false end
            end
            if p:isWeaponReady() then
                pcall(function() p:setLastHitCount(-1) end)
                -- BOTH HANDS AT THE SWING (user 2026-12-04: one- or two-handed?).
                -- CombatManager.getDamage (javap 42.22.2) checks isItemInBothHands.
                pcall(function() local w = p:getPrimaryHandItem(); r.both = w ~= nil and p:isItemInBothHands(w) end)
                p:pressedAttack()
                phase, t0 = "swing", now
                return nil
            end
            if now - t0 > O.READY_TIMEOUT_MS then return "failed", "weapon_never_ready" end
            return nil
        end
        local busy = p:isAttackStarted() or p:isPerformingAttackAnimation() or p:isPerformingShoveAnimation()
            or p:isPerformingStompAnimation()
        if busy then started = true; return nil end
        if started then
            p:setDoShove(false)
            -- DID IT CONNECT? CombatManager.attackCollisionCheck (javap 42.22.2)
            -- runs on the attacking client, also in MP, and ends with
            -- setLastHitCount(<targets hit>). Set to -1 before the swing:
            -- -1 = the collision check never ran, 0 = a miss, >= 1 = a hit.
            -- (OnWeaponHitXp would say it too, but it is skipped on an MP client.)
            local okH, n = pcall(function() return p:getLastHitCount() end)
            if okH and type(n) == "number" then r.hits = n end
            return "completed", why
        end
        if now - t0 > O.SWING_START_TIMEOUT_MS then
            p:setDoShove(false)
            -- say WHICH gate refused, so the next live run is diagnostic
            local function flag(fn) local ok, v = pcall(fn) return ok and tostring(v) or "?" end
            return "failed", "swing_never_started (authMelee=" .. flag(function() return p:isAuthorizeMeleeAction() end)
                .. " h2h=" .. flag(function() return p:canPerformHandToHandCombat() end)
                .. " h2hAuth=" .. flag(function() return p:isAuthorizedHandToHand() end)
                .. " shove=" .. tostring(shove) .. " " .. O.pose(p) .. ")"
        end
        return nil
    end
end

IMPL.attack = function(p, a)
    -- no id: the nearest zombie Tom can actually get at
    local z, d = nearestZombie(p, a.target, (a.target == nil or a.target < 0)
        and function(zz) return (O.reach(p, zz)) end or nil)
    if not z then return nil, "failed", "no_target" end
    if d > O.ENGAGE_RANGE then return nil, "failed", string.format("target_out_of_reach (%.1f tiles)", d) end
    local w = p:getPrimaryHandItem()
    local armed = w ~= nil and instanceof(w, "HandWeapon")
    -- pressing attack with empty hands is a shove in B42
    return { ticker = swingTicker(p, z, not armed, (not armed) and "no_weapon_shoved_instead" or nil) }
end

IMPL.shove = function(p, a)
    O.clearBoost(p)               -- a flee's run / sprint boost must not outlive it (SETTLE_MS)
    local z, d = nearestZombie(p, nil, function(zz) return (O.reach(p, zz)) end)
    if z and d > O.ENGAGE_RANGE then z = nil end
    return { ticker = swingTicker(p, z, true, nil) }
end

--- STOMP: finish a zombie that is down. Live: Tom knocked zombies over and
-- then stood off while they got back up. Walk into reach of the downed
-- zombie, then press attack (armed: a ground hit) or shove (unarmed: a
-- stomp); vanilla aims at the floor by itself (see O.prone). One blow per
-- command; the reflex layer re-issues while it is still down.
--- Where a DOWNED zombie's head is (user, live: after a shove Tom stepped in
-- to its FEET in open ground and the stomps never landed; after a few he ran).
-- The root is the feet end; the body lies along its facing -- ahead if it
-- fell on its front (isFallOnFront, javap 42.22.2), behind if on its back --
-- with the head HEAD_DIST tiles out. Returns hx, hy and the unit axis feet->head.
O.HEAD_DIST = 1.1
-- AIM (user, 2026-12-02: "if they don't fall directly in front of him ... he
-- misses"; 454 of 1287 stomps hit nothing). The game aims a stomp at the HEAD
-- BONE (CombatManager.getNearestTargetPosAndDot: Bip01_Head/HeadNub midpoint,
-- javap 42.22.2), which Lua cannot read (CombatManager, Model, AnimationPlayer
-- are not exposed; IsoZombie.getHeadSquare is nil outside a window climb). The
-- head is GUESSED, and a miss moves the guess: aim 0 = along the fall (as
-- before), 1 = the other end, 2 / 3 = either side (fell sideways, slid).
O.AIMS = 4
O.SIDE_DIST = 0.8
function O.headOf(z, aim)
    local ok, fx, fy, front = pcall(function()
        local v = z:getForwardDirection()
        return v:getX(), v:getY(), z:isFallOnFront()
    end)
    if not ok or not fx then return z:getX(), z:getY(), 0, 0 end
    local l = math.sqrt(fx * fx + fy * fy)
    if l < 0.01 then return z:getX(), z:getY(), 0, 0 end
    local s = front and 1 or -1
    local ux, uy = s * fx / l, s * fy / l
    aim = (aim or 0) % O.AIMS
    if aim == 1 then ux, uy = -ux, -uy
    elseif aim == 2 then ux, uy = -uy * O.SIDE_DIST / O.HEAD_DIST, ux * O.SIDE_DIST / O.HEAD_DIST
    elseif aim == 3 then ux, uy = uy * O.SIDE_DIST / O.HEAD_DIST, -ux * O.SIDE_DIST / O.HEAD_DIST end
    local hx, hy = z:getX() + ux * O.HEAD_DIST, z:getY() + uy * O.HEAD_DIST
    local ul = math.sqrt(ux * ux + uy * uy)
    if ul > 0.01 then ux, uy = ux / ul, uy / ul end
    return hx, hy, ux, uy
end

-- SIDE STANCE (a.side; the reflex sets it under KILL_FOCUS). What decides a
-- stomp (CombatManager.calcValidTarget, javap 42.22.2): the target's HEAD BONE
-- (getNearestTargetPosAndDot) must be in front of Tom (dot >= 0) and within
-- max(ignoreProneZombieRange, BareHands MaxRange 1.1 * rangeMod + 1), then the
-- MinAngle 0.5 cone. Unarmed baseline 2: 43 % of stomps (177 of 410) hit
-- nothing, standing just past a GUESSED head and facing the guess -- a wrong
-- guess puts the head behind him. Beside the waist, SIDE_MIN-SIDE_MAX off its
-- middle and facing the middle, the head is ~30-55 degrees off his facing and
-- under ~2 tiles away WHICHEVER end it is: no guess needed.
O.SIDE_MIN, O.SIDE_MAX, O.SIDE_STAND = 0.45, 1.2, 0.8
-- WAIST STANCE (a.waist; user, 2026-12-03: "walking onto waist and aiming at
-- 'head square'"). On its middle (within WAIST_R), facing the head guess: the
-- head is ~1.1 off, in front if the guess is right (lands), straight BEHIND if
-- it is wrong (calcValidTarget dot < 0: hits 0) -- so a miss says turn round,
-- and the reflex flips aim 0 <-> 1 on it. Past the head (the old stance) a
-- wrong guess put the head ~2.8 off, out of range, and said nothing.
O.WAIST_R, O.WAIST_REACH = 0.75, 2.0
-- t5 (20261203_221731_s1): 77 of 80 landed, 0.04 each -- he stopped 0.45-0.73
-- off its root on the FEET side (head guess 1.44-1.8 off): a walk to a SQUARE
-- ends anywhere in it. t2's strong stomps (0.51-1.06) had him 0.24-0.39 off the
-- root on the HEAD side, head guess 0.77-1.19 ahead. So stand on the exact
-- point WAIST_FWD from the root toward the head guess (within WAIST_TOL),
-- walked to with ISPathFindAction:pathToLocationF (a float goal, vanilla).
O.WAIST_FWD, O.WAIST_TOL = 0.3, 0.3
-- SETTLED FIRST (trials t3 + t4, stomps by zombie state): ZombieOnGroundState
-- 0.32-0.48 a landing; ZombieHitReactionState (still falling / flinching) 0.03
-- -- t3 stomped from the waist at once, 62 of 80 stomps in hit reaction, and
-- each stomp re-started it. On-ground stomps from the waist (sd <= 0.25, head
-- guess 1.0-1.25 ahead): 0.4-0.67 a stomp. A waist stomp waits for the
-- on-ground state, SETTLE_WAIT_MS at most.
O.SETTLE_WAIT_MS = 2000
-- STOMP REACH (user, c15 validation 2026-12-05: "failing to stomp and move a
-- half step then stomp the ground"). The armed stance is ARM_RADIAL (0.65) from
-- the root, but the swing gated on the HEAD guess within STOMP_REACH + 0.3: from
-- that stance the head is often 1.6+ off, so it walked to the zombie's own
-- square and failed target_never_in_reach after 4.5 s -- 86 of 367 armed stomps
-- that day, 72 of them in StaggerBackState. Landed ground hits by head distance:
-- < 1.5 45 %, 1.5-1.8 81 %, > 1.8 91 % -- the head gate was wrong. Armed: reach
-- is measured to the ROOT (STOMP_REACH, the stance is well inside), facing the
-- head; a zombie still staggering back is waited out, STAGGER_WAIT_MS at most.
O.STAGGER_WAIT_MS = 800
-- ARMED SIDE STANCE (armed verification 1, 20261204_044940: 213 ground hits,
-- 126 hit nothing). On the ground, from 0.2-0.5 tiles of the root: 5 of 65
-- landed; from 0.6+: 31 of 56. Stepping straight back from the root (MinRange)
-- carried the head out of the bat's 1.25 reach: 10 of 71 landed. Stand BESIDE
-- the body: ARM_ALONG up the axis from the root, ARM_OUT to Tom's side --
-- root ~0.94, head guess ~1.0, both inside MinRange..MaxRange.
-- a5 (0.5, 0.8): 9 of 27 landed. What counts is the HEAD BONE
-- (CombatManager.getNearestMeleeTargetPosAndDot + IsoGameCharacter.isMeleeAttackRange,
-- javap 42.22.2): prone -> dot >= MinAngle / 1.5 (bat 0.5) and the bone within
-- MaxRange * rangeMod (bat 1.25). At 1.0-1.2 from the GUESS the real head was
-- often past 1.25. a6: beside the head, ~0.87 from the guess (mid 0.61..1.25).
O.ARM_ALONG, O.ARM_OUT, O.ARM_TOL = 0.9, 0.85, 0.3
-- a6 (beside the head guess, 0.87 from it): 2 of 9 landed -- the guess is not
-- where the bone is. Armed verification 1, NOT stepped back, by distance to
-- the ROOT: 0.6 -> 14 of 21 landed. a7: RADIAL stance -- ARM_RADIAL from the
-- root on whatever side Tom is, and no MinRange step-back for a ground hit.
O.ARM_RADIAL, O.ARM_RADIAL_TOL = 0.65, 0.15
-- GROUND TACTIC (#4, A/B behind run_session --ground; user 2026-12-06: "first hit
-- lands but then the aim shift happens, misses next few and tom moves over and
-- misses again only to walk away"). Six arms that day, 307 bat ground hits: the
-- first hit good (0.2+) 34 %, later ones 22-25 %, and he does not move after the
-- first (moved 0). Follow-ups with the head guess under 1.6 off: 1 of 25 did
-- damage (under 1.3: 0 of 15); 1.6-1.9 off: 32 %. Hits while it is still
-- falling (ZombieFallDownState): 8 % good, 0.06 a hit.
--   orig    as above
--   far     the radial stance is also wrong when the head guess is under
--           ARM_HEAD_MIN off: walk round to the point ARM_RADIAL from the root
--           whose direction has cosine ARM_HEAD_COS with the head axis (the feet
--           side, ~1.68 from the guess), on the side he already is
--   settle  wait out ZombieFallDownState, SETTLE_WAIT_MS at most
-- A/B 2026-12-06 (6 lives each, packs 5-9, bat, 9 min, same-day control 20261206_141318):
-- kills per life orig 5.3, far 6.0, settle 4.0; deaths 1 / 0 / 0; health lost per life
-- 19.2 / 0.7 / 7.9. Ground hits per kill finished on the ground: orig 3.6 (90 for 25),
-- far 1.8 (56 for 31, 36 re-stands); no-damage give-ups 8 / 3 / 6. Waiting out the
-- fall let them get up (settle: 0.07 a first hit). far is the default.
O.GROUND_TACTIC = "far"
O.ARM_HEAD_MIN, O.ARM_HEAD_COS = 1.6, -0.8
function O.zstate(z)
    local ok, n = pcall(function() return (tostring(z:getCurrentState()):gsub("^.*%.", ""):gsub("@.*$", "")) end)
    return ok and n or "?"
end
local function sideStand(pp, z)
    local cx, cy = z:getX(), z:getY()
    local ok, fx, fy = pcall(function() local v = z:getForwardDirection(); return v:getX(), v:getY() end)
    local l = ok and fx and math.sqrt(fx * fx + fy * fy) or 0
    local px, py
    if l > 0.01 then px, py = -fy / l, fx / l else px, py = 1, 0 end
    if (pp:getX() - cx) * px + (pp:getY() - cy) * py < 0 then px, py = -px, -py end
    return cx + px * O.SIDE_STAND, cy + py * O.SIDE_STAND
end

IMPL.stomp = function(p, a)
    local z, d = nearestZombie(p, a.target, function(zz) return O.prone(zz) and (O.reach(p, zz)) end)
    if not z then return nil, "failed", "no_downed_target" end
    -- see ZBB_Reflex NO-DAMAGE BAN: one whose ground hits do nothing is refused
    local nb = ZBB.Reflex and ZBB.Reflex.noDmgBan and ZBB.Reflex.noDmgBan[z:getOnlineID()]
    if nb and getTimestampMs() < nb then return nil, "failed", "no_damage_target" end
    if d > O.ENGAGE_RANGE + 1 then return nil, "failed", string.format("target_out_of_reach (%.1f tiles)", d) end
    local w = p:getPrimaryHandItem()
    local armed = w ~= nil and instanceof(w, "HandWeapon")
    local swing, t0, walking, tries, settleT = nil, nil, false, 0, nil
    return { ticker = function(pp, r, now)
        t0 = t0 or now
        if z:isDead() then
            if walking then pcall(function() ISTimedActionQueue.clear(pp) end) end
            return "completed", "target_dead"
        end
        if swing then return swing(pp, r, now) end
        if not O.prone(z) then
            if walking then pcall(function() ISTimedActionQueue.clear(pp) end) end
            return "completed", "target_stood_up"
        end
        local hx, hy, ux, uy = O.headOf(z, a.aim)
        r.aim = (a.aim or 0) % O.AIMS
        local cdx, cdy = pp:getX() - z:getX(), pp:getY() - z:getY()
        local cd = math.sqrt(cdx * cdx + cdy * cdy)
        local far
        local waistGoal = nil
        -- armed (trial a1): the waist puts the root inside the weapon's MinRange,
        -- and the ground hit becomes a shove-stomp (0.01-0.14). Head stance instead.
        if a.waist and armed then
            r.armside = true
            local l = math.max(0.05, cd)
            local wx = z:getX() + cdx / l * O.ARM_RADIAL
            local wy = z:getY() + cdy / l * O.ARM_RADIAL
            pp:faceLocation(hx, hy)
            far = math.abs(cd - O.ARM_RADIAL) > O.ARM_RADIAL_TOL
            if O.GROUND_TACTIC == "far" and (ux ~= 0 or uy ~= 0) then
                local edx, edy = pp:getX() - hx, pp:getY() - hy
                if math.sqrt(edx * edx + edy * edy) < O.ARM_HEAD_MIN then
                    -- his direction from the root, turned to the feet side
                    local vx, vy = cdx / l, cdy / l
                    local along = vx * ux + vy * uy
                    local qx, qy = vx - along * ux, vy - along * uy
                    local ql = math.sqrt(qx * qx + qy * qy)
                    if ql < 0.01 then qx, qy, ql = -uy, ux, 1 end
                    local side = math.sqrt(1 - O.ARM_HEAD_COS * O.ARM_HEAD_COS)
                    vx = O.ARM_HEAD_COS * ux + side * qx / ql
                    vy = O.ARM_HEAD_COS * uy + side * qy / ql
                    wx, wy = z:getX() + vx * O.ARM_RADIAL, z:getY() + vy * O.ARM_RADIAL
                    far, r.restand = true, true
                end
            end
            if far then waistGoal = { wx, wy } end
        elseif a.waist and not armed then
            r.waist = true
            local wx, wy = z:getX() + ux * O.WAIST_FWD, z:getY() + uy * O.WAIST_FWD
            local wdx, wdy = pp:getX() - wx, pp:getY() - wy
            pp:faceLocation(hx, hy)
            far = math.sqrt(wdx * wdx + wdy * wdy) > O.WAIST_TOL
            if far then waistGoal = { wx, wy } end
        elseif a.side then
            r.side = true
            pp:faceLocation(z:getX(), z:getY())
            far = cd < O.SIDE_MIN or cd > O.SIDE_MAX
            if far then
                local sx, sy = sideStand(pp, z)
                hx, hy, ux, uy = sx, sy, 0, 0          -- the walk below goes to the stand point
            end
        else
            pp:faceLocation(hx, hy)
            local hdx, hdy = pp:getX() - hx, pp:getY() - hy
            far = math.sqrt(hdx * hdx + hdy * hdy) > O.STOMP_REACH
        end
        if far then
            -- live (user): Tom shoved a zombie down, then never stepped in to
            -- stomp it (moved 0.1 tiles in 4 s, it stood up). The walk was
            -- queued while the shove was still playing -- such a walk dies on
            -- its first tick -- and never retried. Wait out the swing, then
            -- step next to it; walk again if the step ended short.
            if busySwinging(pp) then
                t0 = now                         -- the approach clock starts once he CAN move
                return nil
            end
            local moving = false
            pcall(function() moving = ISTimedActionQueue.isPlayerDoingAction(pp) end)
            if (not walking or not moving) and tries < O.STOMP_WALK_TRIES then
                walking, tries = true, tries + 1
                local okF = false
                if waistGoal then
                    okF = pcall(function()
                        ISTimedActionQueue.add(ISPathFindAction:pathToLocationF(pp, waistGoal[1], waistGoal[2], z:getZ()))
                    end)
                end
                if not okF then
                -- stand just past the head, on the body's axis; that square
                -- blocked -> next to the zombie as before
                local hs = getCell():getGridSquare(math.floor(hx + ux * 0.6), math.floor(hy + uy * 0.6), z:getZ())
                local free = hs and (not hs.isFree or hs:isFree(false))
                if free and (ux ~= 0 or uy ~= 0 or a.side or a.waist) then
                    pcall(function() ISTimedActionQueue.add(ISWalkToTimedAction:new(pp, hs)) end)
                else
                    local zs = z:getCurrentSquare()
                    if zs then
                        local okA = false
                        pcall(function() okA = luautils.walkAdj(pp, zs, true) end)
                        if not okA then pcall(function() ISTimedActionQueue.add(ISWalkToTimedAction:new(pp, zs)) end) end
                    end
                end
                end
            end
            if now - t0 > O.STOMP_APPROACH_MS then
                pcall(function() ISTimedActionQueue.clear(pp) end)
                return "failed", "never_reached_downed_target"
            end
            return nil
        end
        if walking then pcall(function() ISTimedActionQueue.clear(pp) end); walking = false end
        if a.waist and not armed and O.zstate(z) ~= "ZombieOnGroundState" then
            settleT = settleT or now
            if now - settleT < O.SETTLE_WAIT_MS then return nil end
        end
        if a.waist and armed and O.zstate(z) == "StaggerBackState" then
            settleT = settleT or now
            if now - settleT < O.STAGGER_WAIT_MS then return nil end
        end
        if armed and O.GROUND_TACTIC == "settle" and O.zstate(z) == "ZombieFallDownState" then
            settleT = settleT or now
            if now - settleT < O.SETTLE_WAIT_MS then return nil end
        end
        if settleT then r.settle_ms = now - settleT end
        r.sd = math.floor(cd * 100 + 0.5) / 100           -- Tom to its middle at the swing
        do local gx, gy = O.headOf(z, a.aim); local ex, ey = pp:getX() - gx, pp:getY() - gy
            r.hd = math.floor(math.sqrt(ex * ex + ey * ey) * 100 + 0.5) / 100 end   -- ... and to the head guess
        -- its state at the swing (hits -1 / 0 right after a knockdown: still falling?)
        pcall(function() r.zst = tostring(z:getCurrentState()):gsub("^.*%.", ""):gsub("@.*$", "") end)
        pcall(function() r.zfl = (z:isOnFloor() and 1 or 0) + (z:isKnockedDown() and 2 or 0) + (z:isProne() and 4 or 0) end)
        if a.waist and not armed then
            swing = swingTicker(pp, z, not armed, armed and "ground_hit" or "stomp", O.WAIST_REACH,
                function() local ax, ay = O.headOf(z, a.aim); return ax, ay end)
        elseif a.side then
            swing = swingTicker(pp, z, not armed, armed and "ground_hit" or "stomp", O.SIDE_MAX + 0.3,
                function() return z:getX(), z:getY() end)
        elseif a.waist and armed then
            swing = swingTicker(pp, z, false, "ground_hit", O.STOMP_REACH,
                function() return z:getX(), z:getY() end,
                function() local ax, ay = O.headOf(z, a.aim); return ax, ay end)
        else
            swing = swingTicker(pp, z, not armed, armed and "ground_hit" or "stomp", O.STOMP_REACH + 0.3,
                function() local ax, ay = O.headOf(z, a.aim); return ax, ay end)
        end
        return swing(pp, r, now)
    end }
end

IMPL.aim = function(p, a)
    if a.x and a.y then p:faceLocation(a.x, a.y) end
    p:setIsAiming(true)
    return nil, "completed"
end

-- ----------------------------------------------------------------- equipment
local SLOT = { primary = { true, false }, secondary = { false, false }, both = { true, true } }

IMPL.equip = function(p, a)
    local it = O.findCarried(p, a.item)
    if not it then return nil, "failed", "not_carried:" .. a.item end
    local s = SLOT[a.slot or "primary"]
    -- TWO-HANDED IN ONE HAND (armed trial a2: bat hits did 0.00-0.12).
    -- CombatManager.getDamage (javap 42.22.2): a two-hand weapon not in both
    -- hands deals Rand(min, max) - min -- a bat 0-0.3 instead of 0.8-1.1.
    if (a.slot or "primary") == "primary" then
        local ok2, two = pcall(function() return instanceof(it, "HandWeapon") and it:isTwoHandWeapon() end)
        if ok2 and two then s = SLOT.both end
    end
    return { queued = newActions(p, function()
        ISInventoryPaneContextMenu.equipWeapon(it, s[1], s[2], playerNum(p))
    end), primary = "ISEquipWeaponAction",
    -- MP: the action can end with stop() after the server did the work
    verify = function() local h = p:getPrimaryHandItem() or p:getSecondaryHandItem(); return h ~= nil and h:getFullType() == a.item end }
end

IMPL.unequip = function(p, a)
    local items = {}
    if a.slot ~= "secondary" and p:getPrimaryHandItem() then table.insert(items, p:getPrimaryHandItem()) end
    if a.slot ~= "primary" and p:getSecondaryHandItem() and p:getSecondaryHandItem() ~= p:getPrimaryHandItem() then
        table.insert(items, p:getSecondaryHandItem())
    end
    if #items == 0 then return nil, "completed", "already_empty" end
    return { queued = newActions(p, function()
        for _, it in ipairs(items) do ISInventoryPaneContextMenu.unequipItem(it, playerNum(p)) end
    end), primary = "ISUnequipAction",
    -- MP: the action can end with stop() after the server did the work
    verify = function() return (a.slot == "secondary" or p:getPrimaryHandItem() == nil) and (a.slot == "primary" or p:getSecondaryHandItem() == nil) end }
end

-- ----------------------------------------------------------------- needs
--- The recipe that opens a sealed item (a sealed bottle, a tin), resolved the
-- way ISInventoryPaneContextMenu.doDrinkFluidMenu does: getOpeningRecipe()
-- only counts while isSealed(), then getScriptManager():getCraftRecipe().
-- Returns recipe-or-nil, or false when sealed but no usable recipe exists.
-- (Live: a spawned WaterBottle is SEALED; drinking it without the recipe
-- started and was stopped, bottle untouched.)
local function openingRecipeFor(p, it)
    local sealed = false
    pcall(function() sealed = it:isSealed() end)
    if not sealed then return nil end
    local name = nil
    pcall(function() name = it:getOpeningRecipe() end)
    local recipe = name and getScriptManager():getCraftRecipe(name)
    if not recipe then return false end
    local logic = HandcraftLogic.new(p, nil, nil)
    logic:setContainers(ISInventoryPaneContextMenu.getContainers(p))
    logic:setRecipeFromContextClick(recipe, it)
    if not logic:canPerformCurrentRecipe() then return false end
    return recipe
end

IMPL.eat = function(p, a)
    local it = O.findCarried(p, a.item, O.safeFood)
    if not it then
        if O.findCarried(p, a.item, function(x) return x:isFood() end) then
            return nil, "failed", "unsafe_food (rotten, raw or poison): " .. a.item
        end
        return nil, "failed", "not_carried:" .. a.item
    end
    local pct = O.PORTION[a.portion or "all"]
    local recipe = openingRecipeFor(p, it)
    if recipe == false then return nil, "failed", "sealed_and_cannot_open (missing tool, e.g. a can opener)" end
    local id = it:getID()
    return { queued = newActions(p, function()
        ISInventoryPaneContextMenu.transferIfNeeded(p, it)
        if recipe then
            ISInventoryPaneContextMenu.eatItem(it, pct, playerNum(p), recipe, pct)   -- "Open and eat"
        else
            ISInventoryPaneContextMenu.eatItem(it, pct, playerNum(p))
        end
    end), primary = "ISEatFoodAction",
    -- eaten whole = no carried item has that ID any more (IDs survive MP
    -- transfers, ledger-verified); a partial portion cannot be verified this way
    verify = function() return pct >= 1 and O.findCarried(p, nil, function(x) return x:getID() == id end) == nil end }
end

local function waterSourceAt(a)
    local sq = squareOf(a)
    if not sq then return nil, "square_not_loaded" end
    local objs = sq:getObjects()
    for i = 0, objs:size() - 1 do
        local o = objs:get(i)
        if o:hasWater() then return o end
    end
    return nil, "no_water_source_there"
end

local function thirstOf(p)
    local ok, v = pcall(function() return p:getStats():get(CharacterStat.THIRST) end)
    return ok and v or 0
end

--- Drink straight from a sink / barrel: vanilla's ISWorldObjectContextMenu.onDrink
-- (walkAdjObject with keepActions, then ISTakeWaterAction with no item).
local function drinkFromWorld(p, a)
    local o, why = waterSourceAt(a)
    if not o then return nil, "failed", why end
    if o:isTaintedWater() and not a.allow_tainted then return nil, "failed", "tainted (set allow_tainted)" end
    if o:getFluidAmount() <= 0 then return nil, "failed", "source_empty" end
    local t0 = thirstOf(p)
    return { queued = newActions(p, function()
        ISWorldObjectContextMenu.onDrink(nil, o, playerNum(p))
    end), primary = "ISTakeWaterAction",
    verify = function() return thirstOf(p) < t0 - 0.01 end }
end

IMPL.fill_water = function(p, a)
    local o, why = waterSourceAt(a)
    if not o then return nil, "failed", why end
    if o:isTaintedWater() and not a.allow_tainted then return nil, "failed", "tainted (set allow_tainted)" end
    if o:getFluidAmount() <= 0 then return nil, "failed", "source_empty" end
    local it = O.findCarried(p, a.item, function(x)
        local fc = x.getFluidContainer and x:getFluidContainer()
        if not fc then return false end
        local okC, cap = pcall(function() return fc:getCapacity() end)
        return okC and cap and cap > 0 and cap <= 20 and waterIn(x) < cap - 0.05
    end)
    if not it then return nil, "failed", "no_container_with_room" end
    local w0 = waterIn(it)
    return { queued = newActions(p, function()
        ISWorldObjectContextMenu.onTakeWater(nil, o, { it }, it, playerNum(p))
    end), primary = "ISTakeWaterAction",
    verify = function() return waterIn(it) > w0 + 0.05 end }
end

IMPL.drink = function(p, a)
    if a.x and a.y then return drinkFromWorld(p, a) end
    local it = O.findCarried(p, a.item, function(x) return waterIn(x) > 0 end)
    if not it then return nil, "failed", a.item and ("no_water_in:" .. a.item) or "no_water_carried" end
    -- vanilla's own refusals (doDrinkFluidMenu): over 3 L can't be drunk from
    local okCap, cap = pcall(function() return it:getFluidContainer():getCapacity() end)
    if okCap and cap and cap > 3.0 then return nil, "failed", "cant_drink_from_this (over 3 L)" end
    local recipe = openingRecipeFor(p, it)
    if recipe == false then return nil, "failed", "sealed_and_cannot_open" end
    local function carriedWater()
        local t = 0
        for _, x in ipairs(O.carried(p)) do t = t + waterIn(x) end
        return t
    end
    local w0 = carriedWater()
    return { queued = newActions(p, function()
        if recipe then
            ISInventoryPaneContextMenu.onDrinkFluid(it, 1, p, recipe, it)          -- "Open and drink"
        else
            ISInventoryPaneContextMenu.onDrinkFluid(it, 1, p)
        end
    end), primary = "ISDrinkFluidAction",
    verify = function() return carriedWater() < w0 - 0.05 end }
end

--- A bandage that heals: ISApplyBandage:complete (42.22.2) gives one whose
-- type has "Dirty" in it a bandage LIFE OF 0 -- it stops the bleeding and
-- heals nothing. User (live): Tom wore a dirty rag while carrying clean ones.
function O.cleanBandage(it)
    local ok, v = pcall(function() return it:isCanBandage() and not string.find(it:getType(), "Dirty", 1, true) end)
    return ok and v == true
end

local function bandageUseless(bp)
    local ok, v = pcall(function() return bp:bandaged() and (bp:isBandageDirty() or bp:getBandageLife() <= 0) end)
    return ok and v == true
end

IMPL.bandage = function(p, a)
    local bd = p:getBodyDamage()
    local parts = bd:getBodyParts()
    local part = nil
    for i = 0, parts:size() - 1 do
        local bp = parts:get(i)
        local name = BodyPartType.ToString(bp:getType())
        if a.part then
            if name == a.part then part = bp end
        elseif a.replace then
            if not part and bandageUseless(bp) then part = bp end
        elseif not bp:bandaged()
            and (O.woundOpen(bp) or bp:scratched() or bp:bitten() or bp:deepWounded() or bp:isCut()) then
            -- a BLEEDING part first (crowd loop c4, 20261204_113412_s1: the first two
            -- bandages went on a forearm and an upper arm that did not bleed, in
            -- body-part order, while the lower torso bled 85 -> 31; ~30 health lost)
            if not part or (O.bleedsNow(bp) and not O.bleedsNow(part))
                or (O.woundOpen(bp) and not O.woundOpen(part) and not O.bleedsNow(part)) then part = bp end
        end
    end
    if not part then
        if a.replace then return nil, "failed", "no_dirty_bandage" end
        return nil, "failed", a.part and ("no_such_part:" .. a.part) or "no_unbandaged_wound"
    end
    -- a CLEAN one first; a dirty one only to stop a bleed (it heals nothing)
    local it = O.findCarried(p, a.item, O.cleanBandage)
    if not it and not a.replace and O.bleedsNow(part) then
        it = O.findCarried(p, a.item, function(x) return x:isCanBandage() end)
    end
    if not it then return nil, "failed", a.replace and "no_clean_bandage" or "no_bandage_carried" end
    local swap = a.replace or part:bandaged()
    return { queued = newActions(p, function()
        if swap then
            -- off with the old one (vanilla health panel: item nil, doIt false)
            ISTimedActionQueue.add(ISApplyBandage:new(p, p, nil, part, false))
        end
        ISInventoryPaneContextMenu.applyBandage(it, part, playerNum(p))
    end), primary = "ISApplyBandage",
    -- MP: the action can end with stop() after the server did the work
    verify = function() return part:bandaged() and not bandageUseless(part) end }
end

-- ----------------------------------------------------------------- items
IMPL.search_container = function(p, a)
    local sq = squareOf(a)
    if not sq then return nil, "failed", "square_not_loaded" end
    local conts = containersOn(sq)
    if #conts == 0 then return nil, "failed", "no_container_there" end
    local look = ZBBSearchAction:new(p, sq, conts)
    local wps = O.adjRoute(p, sq, "search_container")
    return { queued = newActions(p, function()
        for _, w in ipairs(wps) do ISTimedActionQueue.add(ISWalkToTimedAction:new(p, w)) end
        if not luautils.walkAdj(p, sq, true) then error("unreachable") end
        ISTimedActionQueue.add(look)
    end) , primary = "ZBBSearchAction" }
end

IMPL.take_items = function(p, a)
    if not a.x then return nil, "failed", "need_container_x_y" end
    local sq = squareOf(a)
    if not sq then return nil, "failed", "square_not_loaded" end
    local conts = containersOn(sq)
    if #conts == 0 then return nil, "failed", "no_container_there" end
    local f = a.filter
    local maxCount = (f and f.max_count) or 20
    local room = p:getMaxWeight() - p:getInventory():getCapacityWeight()
    local maxW = math.min((f and f.max_weight) or room, room)
    local picks, w = {}, 0
    for _, c in ipairs(conts) do
        local items = c:getItems()
        for i = 0, items:size() - 1 do
            local it = items:get(i)
            if #picks < maxCount and O.matches(it, f) and w + it:getWeight() <= maxW then
                table.insert(picks, { it = it, c = c })
                w = w + it:getWeight()
            end
        end
    end
    if #picks == 0 then return nil, "failed", "nothing_matched (or no room: " .. string.format("%.1f", room) .. " free)" end
    local wps = O.adjRoute(p, sq, "take_items")
    return { queued = newActions(p, function()
        for _, w in ipairs(wps) do ISTimedActionQueue.add(ISWalkToTimedAction:new(p, w)) end
        if not luautils.walkAdj(p, sq, true) then error("unreachable") end
        for _, x in ipairs(picks) do
            ISTimedActionQueue.add(ISInventoryTransferUtil.newInventoryTransferAction(p, x.it, x.c, p:getInventory()))
        end
    end) }
end

IMPL.drop_items = function(p, a)
    local f = a.filter
    local maxCount = (f and f.max_count) or 20
    local picks = {}
    for _, it in ipairs(O.carried(p)) do
        if #picks < maxCount and not it:isFavorite() and not O.worn(p, it) and O.matches(it, f) then
            table.insert(picks, it)
        end
    end
    if #picks == 0 then return nil, "failed", "nothing_matched" end
    return { queued = newActions(p, function()
        for _, it in ipairs(picks) do ISInventoryPaneContextMenu.dropItem(it, playerNum(p)) end
    end) }
end

IMPL.transfer = function(p, a)
    local n = a.count or 1
    local picks = {}
    for _, it in ipairs(O.carried(p)) do
        if #picks < n and it:getFullType() == a.item then table.insert(picks, it) end
    end
    if #picks == 0 then return nil, "failed", "not_carried:" .. a.item end
    if a.dest == "floor" then
        return { queued = newActions(p, function()
            for _, it in ipairs(picks) do ISInventoryPaneContextMenu.dropItem(it, playerNum(p)) end
        end) }
    elseif a.dest == "inventory" then
        return { queued = newActions(p, function()
            for _, it in ipairs(picks) do ISInventoryPaneContextMenu.transferIfNeeded(p, it) end
        end) }
    elseif a.dest == "bag" then
        local bag = O.findCarried(p, nil, function(x) return instanceof(x, "InventoryContainer") end)
        if not bag then return nil, "failed", "no_bag_carried" end
        return { queued = newActions(p, function()
            for _, it in ipairs(picks) do
                ISTimedActionQueue.add(ISInventoryTransferUtil.newInventoryTransferAction(p, it, it:getContainer(), bag:getInventory()))
            end
        end) }
    else -- container at x,y,z
        if not a.x then return nil, "failed", "need_container_x_y" end
        local sq = squareOf(a)
        if not sq then return nil, "failed", "square_not_loaded" end
        local c = containersOn(sq)[1]
        if not c then return nil, "failed", "no_container_there" end
        return { queued = newActions(p, function()
            if not luautils.walkAdj(p, sq, true) then error("unreachable") end
            for _, it in ipairs(picks) do
                ISTimedActionQueue.add(ISInventoryTransferUtil.newInventoryTransferAction(p, it, it:getContainer(), c))
            end
        end) }
    end
end

-- ----------------------------------------------------------------- doors, windows, fences
local function openClose(wantOpen)
    return function(p, a)
        local sq = squareOf(a)
        if not sq then return nil, "failed", "square_not_loaded" end
        local o, kind = doorOrWindowOn(sq)
        if not o then return nil, "failed", "no_door_or_window_there" end
        if o:IsOpen() == wantOpen then return nil, "completed", wantOpen and "already_open" or "already_closed" end
        if o:isBarricaded() then return nil, "failed", "barricaded" end
        if wantOpen and kind == "door" and o:isLocked() then return nil, "failed", "locked" end
        -- a locked window will not open (IsoWindow.isLocked / isPermaLocked,
        -- javap 42.22.2): smash_window it instead
        if wantOpen and kind == "window" and (o:isLocked() or o:isPermaLocked()) then
            return nil, "failed", "locked (smash_window it)"
        end
        if kind == "window" and o:isSmashed() then return nil, "failed", "smashed" end
        return { queued = newActions(p, function()
            if not luautils.walkAdjWindowOrDoor(p, sq, o, true) then error("unreachable") end
            if kind == "door" then ISTimedActionQueue.add(ISOpenCloseDoor:new(p, o))
            else ISTimedActionQueue.add(ISOpenCloseWindow:new(p, o)) end
        end) , primary = (kind == "door") and "ISOpenCloseDoor" or "ISOpenCloseWindow",
            verify = function() return o:IsOpen() == wantOpen end }
    end
end
IMPL.open_door = openClose(true)
IMPL.close_door = openClose(false)

--- The two squares an exterior IsoDoor joins, (outside, inside); nil if it is
-- not a door between a room and the outdoors. IsoDoor.getOtherSideOfDoor
-- (javap 42.22.2): a NORTH door on square (x,y) joins it to (x,y-1), a west
-- door to (x-1,y); the side with a room is inside.
function O.doorSides(door)
    local sq = door:getSquare()
    if not sq then return nil end
    local north = false
    pcall(function() north = door:isNorth() end)
    local ox, oy = sq:getX() - (north and 0 or 1), sq:getY() - (north and 1 or 0)
    local other = getCell():getGridSquare(ox, oy, sq:getZ())
    if not other then return nil end
    local inA, inB = sq:getRoom() ~= nil, other:getRoom() ~= nil
    if inA == inB then return nil end
    if inA then return other, sq end
    return sq, other
end

--- SHELTER (scenario #1): outrun a horde into a building. Sprint to the
-- outside square of an exterior door, open it if shut, step in, shut it
-- behind him. A closed door ends the chase: zombies cannot open doors, only
-- break them down, and lose sight of him. x,y,z = the door's square.
-- leave=true is the reverse (SLIP OUT): from inside, out through this door,
-- shut it behind him -- the horde is left thumping the door he came in by.
IMPL.shelter = function(p, a)
    local sq = squareOf(a)
    if not sq then return nil, "failed", "square_not_loaded" end
    local o, kind = doorOrWindowOn(sq)
    if not o or kind ~= "door" or not instanceof(o, "IsoDoor") then return nil, "failed", "no_door_there" end
    if o:isBarricaded() then return nil, "failed", "barricaded" end
    if not o:IsOpen() and (o:isLocked() or o:isLockedByKey()) then return nil, "failed", "locked" end
    local out, inside = O.doorSides(o)
    if not out then return nil, "failed", "not_an_exterior_door" end
    local from, to = out, inside
    if a.leave then from, to = inside, out end
    local acts = { IMPL.sprint_to(p, { x = from:getX(), y = from:getY(), z = from:getZ() }) }
    if not o:IsOpen() then table.insert(acts, ISOpenCloseDoor:new(p, o)) end
    table.insert(acts, ISWalkToTimedAction:new(p, to))
    -- ISOpenCloseDoor toggles: open now (or just opened) -> this one shuts it
    table.insert(acts, ISOpenCloseDoor:new(p, o))
    return { actions = acts,
             verify = function() return not o:IsOpen() and p:getCurrentSquare() == to end }
end

--- REST (user, 2026-12-04: "If fatigued he needs to find a safe place to sit and
-- recover"). IsoPlayer.updateEndurance (javap 42.22.2): sitting or resting runs
-- updateEnduranceWhileSitting, x ZomboidGlobals.sittingEnduranceMultiplier = 5.0.
-- The sit key does reportEvent("EventSitOnGround") (ISSitOnGround.lua); getting
-- up is setVariable("forceGetUp", true). T0 stands him up when one comes (SIT_ALERT).
IMPL.sit = function(p, a)
    if p:isSitOnGround() then return nil, "completed", "already_sitting" end
    pcall(function() p:setAutoWalk(false) end)
    p:reportEvent("EventSitOnGround")
    return nil, "completed", nil
end

IMPL.stand = function(p, a)
    if not p:isSitOnGround() then return nil, "completed", "not_sitting" end
    pcall(function() p:StopAllActionQueue() end)
    p:setVariable("forceGetUp", true)
    return nil, "completed", nil
end

IMPL.climb_window = function(p, a)
    local sq = squareOf(a)
    if not sq then return nil, "failed", "square_not_loaded" end
    local o, kind = doorOrWindowOn(sq)
    if not o or kind ~= "window" then return nil, "failed", "no_window_there" end
    if o:isBarricaded() then return nil, "failed", "barricaded" end
    if not (o:IsOpen() or o:isSmashed()) then return nil, "failed", "window_closed (open_door it first)" end
    local from = p:getCurrentSquare()
    return { queued = newActions(p, function()
        if not luautils.walkAdjWindowOrDoor(p, sq, o, true) then error("unreachable") end
        -- user: clear the glass first -- climbing over shards cuts Tom
        -- (ISRemoveBrokenGlass is valid only while smashed and not cleared)
        if o:isSmashed() and not o:isGlassRemoved() then
            ISTimedActionQueue.add(ISRemoveBrokenGlass:new(p, o))
        end
        ISTimedActionQueue.add(ISClimbThroughWindow:new(p, o, 0))
    end) , primary = "ISClimbThroughWindow",
        verify = function() return p:getCurrentSquare() ~= from end }
end

--- SMASH a closed window Tom cannot open (locked). Loud: zombies hear it.
-- Vanilla's own menu path: ISWorldObjectContextMenu.onSmashWindow.
IMPL.smash_window = function(p, a)
    local sq = squareOf(a)
    if not sq then return nil, "failed", "square_not_loaded" end
    local o, kind = doorOrWindowOn(sq)
    if not o or kind ~= "window" then return nil, "failed", "no_window_there" end
    if o:isSmashed() then return nil, "completed", "already_smashed" end
    if o:isBarricaded() then return nil, "failed", "barricaded" end
    if o:IsOpen() then return nil, "completed", "already_open" end
    return { queued = newActions(p, function()
        if not luautils.walkAdjWindowOrDoor(p, sq, o, true) then error("unreachable") end
        ISTimedActionQueue.add(ISSmashWindow:new(p, o))
    end), primary = "ISSmashWindow", verify = function() return o:isSmashed() end }
end

--- CLEAR the broken glass from a smashed window frame.
-- Vanilla's own menu path: ISWorldObjectContextMenu.onRemoveBrokenGlass.
IMPL.clear_glass = function(p, a)
    local sq = squareOf(a)
    if not sq then return nil, "failed", "square_not_loaded" end
    local o, kind = doorOrWindowOn(sq)
    if not o or kind ~= "window" then return nil, "failed", "no_window_there" end
    if not o:isSmashed() then return nil, "failed", "not_smashed" end
    if o:isGlassRemoved() then return nil, "completed", "already_clear" end
    return { queued = newActions(p, function()
        if not luautils.walkAdjWindowOrDoor(p, sq, o, true) then error("unreachable") end
        ISTimedActionQueue.add(ISRemoveBrokenGlass:new(p, o))
    end), primary = "ISRemoveBrokenGlass", verify = function() return o:isGlassRemoved() end }
end

IMPL.climb_fence = function(p, a)
    local sq = squareOf(a)
    if not sq then return nil, "failed", "square_not_loaded" end
    local fence = nil
    local objs = sq:getObjects()
    for i = 0, objs:size() - 1 do
        local o = objs:get(i)
        if not fence and (o:isHoppable() or o:isTallHoppable()) then fence = o end
    end
    if not fence then return nil, "failed", "no_fence_there" end
    -- a north-edge fence separates y-1 from y; a west-edge one x-1 from x
    local dir
    if fence:isNorthHoppable() then
        dir = (p:getY() < sq:getY()) and IsoDirections.S or IsoDirections.N
    else
        dir = (p:getX() < sq:getX()) and IsoDirections.E or IsoDirections.W
    end
    return { queued = newActions(p, function()
        if not luautils.walkAdjFence(p, sq, fence, true) then error("unreachable") end
        ISTimedActionQueue.add(ISClimbOverFence:new(p, fence, dir))
    end) , primary = "ISClimbOverFence" }
end

-- WEAPON DROPPED (#59, 3-hour baseline 20261207_064336_s1): a run or sprint
-- vault that trips drops what is in his hands. ClimbOverFenceState.enter rolls
-- shouldFallAfterVaultOver only for VaultOverRun / VaultOverSprint: 10 in 100
-- a sprint, +10 a level of tiredness, heavy load or pain, less with Fitness
-- (javap 42.22.2); the landing (OnAnimEvent_VaultSprintFallLanded) calls
-- dropHandItems. The bat lay by the fence and Tom went 75 min unarmed:
-- nothing picked a floor item up. The floor item within r tiles of (x, y, z)
-- that `match` accepts, nearest first: { sq, wo, it }.
function O.findFloorItem(x, y, z, match, r)
    local cell = getCell()
    x, y, z = math.floor(x), math.floor(y), math.floor(z or 0)
    local best, bd = nil, 1e9
    for dx = -r, r do
        for dy = -r, r do
            local sq = cell:getGridSquare(x + dx, y + dy, z)
            local wos = sq and sq.getWorldObjects and sq:getWorldObjects()
            if wos and dx * dx + dy * dy < bd then
                for i = 0, wos:size() - 1 do
                    local wo = wos:get(i)
                    local okI, it = pcall(function() return wo:getItem() end)
                    if okI and it and match(it) then
                        best, bd = { sq = sq, wo = wo, it = it }, dx * dx + dy * dy
                        break
                    end
                end
            end
        end
    end
    return best
end

--- Pick a floor item up: `item` (full type) on or next to (x, y, z), the one
-- with `id` first. As the vanilla grab in MP (ISWorldObjectContextMenu.onGrabWItem):
-- walk next to it, then a transfer from its container into the inventory.
IMPL.take_floor = function(p, a)
    if not squareOf(a) then return nil, "failed", "square_not_loaded" end
    local f = a.id and O.findFloorItem(a.x, a.y, a.z, function(it) return it:getID() == a.id end, 1)
    f = f or O.findFloorItem(a.x, a.y, a.z, function(it) return it:getFullType() == a.item end, 1)
    if not f then return nil, "failed", "no_item_there" end
    local it = f.it
    return { queued = newActions(p, function()
        if not luautils.walkAdj(p, f.sq, true) then error("unreachable") end
        ISTimedActionQueue.add(ISInventoryTransferUtil.newInventoryTransferAction(p, it, it:getContainer(), p:getInventory()))
    end) }
end

-- ----------------------------------------------------------------- farming
local function plantAt(sq)
    return CFarmingSystem and CFarmingSystem.instance and CFarmingSystem.instance:getLuaObjectOnSquare(sq)
end

--- Dig a plot: the same farmingPlot object the vanilla dig cursor places
-- (ISFarmingMenu.onPlow), checked with its own isValid, then its create()
-- queues ISPlowAction (with a shovel if carried, else by hand).
IMPL.till = function(p, a)
    local sq = squareOf(a)
    if not sq then return nil, "failed", "square_not_loaded" end
    if not ISFarmingMenu.canDigHereSquare(sq) then
        return nil, "failed", "cannot_dig_here (needs free natural dirt, no plant)"
    end
    local shovel = ISFarmingMenu.getShovel(p)
    local bo = farmingPlot:new(shovel, p)
    bo.player = p:getPlayerNum()
    if not bo:isValid(sq) then return nil, "failed", "cannot_dig (hands injured and no shovel)" end
    return { queued = newActions(p, function()
        if not ISFarmingMenu.walkToPlant(p, sq) then error("unreachable") end
        bo:create(sq:getX(), sq:getY(), sq:getZ(), false, nil)
    end), primary = "ISPlowAction",
    -- MP: the action can end with stop() after the server did the work
    verify = function() local pl = CFarmingSystem.instance:getLuaObjectOnSquare(sq); return pl ~= nil and pl.state == "plow" end }
end

IMPL.harvest = function(p, a)
    local sq = squareOf(a)
    if not sq then return nil, "failed", "square_not_loaded" end
    local plant = plantAt(sq)
    if not plant then return nil, "failed", "no_plant_there" end
    if not plant:canHarvest() then return nil, "failed", "not_harvestable_yet" end
    return { queued = newActions(p, function()
        if not ISFarmingMenu.walkToPlant(p, sq) then error("unreachable") end
        p:setIsFarming(true)
        ISTimedActionQueue.add(ISHarvestPlantAction:new(p, plant, 100))
    end), primary = "ISHarvestPlantAction",
    -- MP: the action can end with stop() after the server did the work
    verify = function() local pl = CFarmingSystem.instance:getLuaObjectOnSquare(sq); return pl == nil or not pl:canHarvest() end }
end

--- Waterings an item holds, as the farming menu counts them
-- (ISFarmingMenu.getWaterUsesInteger, 42.22.2): only Water or TaintedWater as
-- the PRIMARY fluid. Live (harvest probe 2026-12-09): a spawned water bottle
-- of carbonated water passed waterIn, then ISWaterPlantAction:isValid refused
-- it -- dropped_mid_group on every try.
local function waterUses(it)
    if ISFarmingMenu and ISFarmingMenu.getWaterUsesInteger then
        local ok, n = pcall(ISFarmingMenu.getWaterUsesInteger, it)
        if ok then return n or 0 end
    end
    return waterIn(it) > 0 and it:getCurrentUses() or 0
end

IMPL.water_crop = function(p, a)
    local sq = squareOf(a)
    if not sq then return nil, "failed", "square_not_loaded" end
    local plant = plantAt(sq)
    if not plant or plant.state ~= "seeded" then return nil, "failed", "no_seeded_plant_there" end
    if (plant.waterLvl or 0) >= 100 then return nil, "completed", "already_watered" end
    local can = O.findCarried(p, nil, function(x) return waterUses(x) > 0 end)
    if not can then return nil, "failed", "no_water_carried" end
    local use = math.min(10, math.ceil((100 - (plant.waterLvl or 0)) / 10), waterUses(can))
    local w0 = plant.waterLvl or 0
    if use < 1 then return nil, "failed", "container_empty" end
    return { queued = newActions(p, function()
        if not ISFarmingMenu.walkToPlant(p, sq) then error("unreachable") end
        if p:getPrimaryHandItem() ~= can then
            ISInventoryPaneContextMenu.transferIfNeeded(p, can)
            ISTimedActionQueue.add(ISEquipWeaponAction:new(p, can, 50, true))
        end
        p:setIsFarming(true)
        ISTimedActionQueue.add(ISWaterPlantAction:new(p, can, use, sq, 20 + (6 * use)))
    end), primary = "ISWaterPlantAction",
    -- MP: the action can end with stop() after the server did the work
    verify = function() local pl = CFarmingSystem.instance:getLuaObjectOnSquare(sq); return pl ~= nil and (pl.waterLvl or 0) > w0 end }
end

IMPL.plant = function(p, a)
    local sq = squareOf(a)
    if not sq then return nil, "failed", "square_not_loaded" end
    local plant = plantAt(sq)
    if not plant or plant.state ~= "plow" then return nil, "failed", "not_plowed" end
    local typeOfSeed = nil
    for k, prop in pairs(farming_vegetableconf.props) do
        if prop.seedName == a.seed then typeOfSeed = k end
    end
    if not typeOfSeed then return nil, "failed", "not_a_seed:" .. a.seed end
    local seed = O.findCarried(p, a.seed)
    if not seed then return nil, "failed", "not_carried:" .. a.seed end
    return { queued = newActions(p, function()
        if not ISFarmingMenu.walkToPlant(p, sq) then error("unreachable") end
        ISInventoryPaneContextMenu.transferIfNeeded(p, seed)
        ISTimedActionQueue.add(ISSeedActionNew:new(p, seed, typeOfSeed, plant))
    end), primary = "ISSeedActionNew",
    -- MP: the action can end with stop() after the server did the work
    verify = function() local pl = CFarmingSystem.instance:getLuaObjectOnSquare(sq); return pl ~= nil and pl.state == "seeded" end }
end

-- ----------------------------------------------------------------- crafting
-- The B42 handcraft path NV2 proved live (P6): HandcraftLogic ->
-- setManualSelectInputs(true) + updateManualInputAllowedItemTypes() (V30) ->
-- ISEntityUI.HandcraftStartMultiple(addToQueue=false) -> we queue them.
O.recipes = nil
local function recipeNamed(name)
    if not O.recipes then
        O.recipes = {}
        local all = getScriptManager():getAllCraftRecipes()
        for i = 0, all:size() - 1 do
            local r = all:get(i)
            O.recipes[r:getName()] = r
            local ok, tn = pcall(function() return r:getTranslationName() end)
            if ok and tn and not O.recipes[tn] then O.recipes[tn] = r end
        end
    end
    return O.recipes[name]
end

IMPL.craft = function(p, a)
    local recipe = recipeNamed(a.recipe)
    if not recipe then return nil, "failed", "unknown_recipe:" .. a.recipe end
    if recipe:isAnySurfaceCraft() then return nil, "failed", "needs_a_workstation (not supported yet)" end
    local logic = HandcraftLogic.new(p, nil, nil)
    logic:setContainers(ISInventoryPaneContextMenu.getContainers(p))
    logic:setRecipe(recipe)
    if not logic:canPerformCurrentRecipe() then return nil, "failed", "missing_inputs_or_tools" end
    logic:setManualSelectInputs(true)
    logic:updateManualInputAllowedItemTypes()
    local actions = ISEntityUI.HandcraftStartMultiple(p, logic, false, a.count or 1, false)
    if not actions or #actions == 0 then return nil, "failed", "cannot_craft_that_many" end
    return { actions = actions }
end

--- Rip carried cloth into bandages: a sheet first (10 rags), else a piece
-- of unworn cotton clothing.
IMPL.rip = function(p, a)
    local recipe = nil
    if O.findCarried(p, nil, function(x) return O.ragSource(x) and isSheet(x) end) then recipe = "RipSheets"
    elseif O.findCarried(p, nil, O.ragSource) then recipe = "RipClothing" end
    if not recipe then return nil, "failed", "nothing_to_rip (no sheet or unworn cotton clothing carried)" end
    return IMPL.craft(p, { recipe = recipe, count = 1 })
end

--- WASH dirty rags (user, 2026-12-01: "Tom has 41 dirty rags he is carrying.
-- Better if they were 41 clean rags" -- "it is wash rags under a context menu
-- when clicking on the sink").
--   AT A SINK (a.x, a.y): the sink's Wash menu -> ISWorldObjectContextMenu.
--   onWashClothing (walks adjacent, then one ISWashClothing per item). For a
--   non-clothing item ISWashClothing:complete swaps it for getItemAfterCleaning
--   (a dirty rag -> a clean one) and takes ceil(4 + blood*3) water units from
--   the sink; >= 100 ticks each without soap (javap-free: shared/TimedActions/
--   ISWashClothing.lua 42.22.2). Capped by the sink's water and a.max.
--   FROM A BOTTLE (no x, y; user: "only if it's extra water and he isn't near a
--   clean water source"): craft CleanBandage, 0.5 L of carried water a rag
--   (recipes_medical.txt), using only water above a.keep litres (default 1.0,
--   kept for drinking).
O.DIRTY_RAGS = { BandageDirty = true, RippedSheetsDirty = true, DenimStripsDirty = true, LeatherStripsDirty = true }
O.WASH_SINK_WATER = 4            -- ISWashClothing.GetRequiredWater for a clean-of-blood rag
function O.dirtyRagCount(p)
    local n = 0
    for _, x in ipairs(O.carried(p)) do
        local ok, t = pcall(function() return x:getType() end)
        if ok and O.DIRTY_RAGS[t] then n = n + 1 end
    end
    return n
end

local function dirtyRags(p)
    local out = {}
    for _, x in ipairs(O.carried(p)) do
        local ok, t = pcall(function() return x:getType() end)
        if ok and O.DIRTY_RAGS[t] then table.insert(out, x) end
    end
    return out
end

IMPL.wash_rags = function(p, a)
    local dirty = dirtyRags(p)
    if #dirty == 0 then return nil, "failed", "nothing_dirty" end
    if a.x and a.y then
        local o, why = waterSourceAt(a)
        if not o then return nil, "failed", why end
        if o:isTaintedWater() then return nil, "failed", "tainted (washing needs clean water)" end
        local okW, units = pcall(function() return o:getFluidAmount() end)
        units = okW and units or 0
        local n = math.min(#dirty, math.floor(units / O.WASH_SINK_WATER), a.max or 20)
        if n < 1 then return nil, "failed", string.format("source_low (%.1f; %d a rag)", units, O.WASH_SINK_WATER) end
        local list = {}
        for i = 1, n do list[i] = dirty[i] end
        local before = #dirty
        local soaps = nil
        pcall(function() soaps = p:getInventory():getSoapList(nil, true) end)
        return { queued = newActions(p, function()
            ISWorldObjectContextMenu.onWashClothing(p, o, soaps, list)
        end), primary = "ISWashClothing",
        verify = function() return O.dirtyRagCount(p) < before end }
    end
    local water = 0
    for _, x in ipairs(O.carried(p)) do water = water + waterIn(x) end
    local spare = water - (a.keep or 1.0)
    local n = math.min(#dirty, math.floor(spare / 0.5 + 1e-6), a.max or 10)
    if n < 1 then return nil, "failed", string.format("no_spare_water (%.2f L carried, %.1f kept; 0.5 a rag)", water, a.keep or 1.0) end
    return IMPL.craft(p, { recipe = "CleanBandage", count = n })
end

--- Take off a WORN cotton garment so it can be ripped (RipClothing needs
-- IsNotWorn). Live (3rd footwork check): a fresh spawn has no bandages and no
-- spare cloth, and bled out at ~2 health a second while fleeing. The agent
-- uses this only when bleeding with nothing else to bandage with -- clothing
-- also protects against bites. Underwear last; vanilla ISUnequipAction.
IMPL.strip = function(p, a)
    local best, bestScore = nil, nil
    local ok = pcall(function()
        local worn = p:getWornItems()
        for i = 0, worn:size() - 1 do
            local it = worn:get(i):getItem()
            if it and it:hasTag(ItemTag.RIP_CLOTHING_COTTON) then
                local loc = tostring(it:getBodyLocation() or "")
                local score = (loc:find("Under") or loc:find("Socks")) and 2 or 1
                if not best or score < bestScore then best, bestScore = it, score end
            end
        end
    end)
    if not ok or not best then return nil, "failed", "nothing_to_strip (no worn cotton clothing)" end
    local it = best
    return { queued = newActions(p, function()
        ISTimedActionQueue.add(ISUnequipAction:new(p, it, 50))
    end), primary = "ISUnequipAction",
    verify = function() local okW, w = pcall(function() return it:isWorn() end); return okW and w == false end }
end

--- Take the curtains down from the window at x,y: a Sheet, the best rag
-- source there is. Vanilla ISWorldObjectContextMenu.onRemoveCurtain.
IMPL.take_curtain = function(p, a)
    local sq = squareOf(a)
    if not sq then return nil, "failed", "square_not_loaded" end
    local win, cur = nil, nil
    local objs = sq:getObjects()
    for i = 0, objs:size() - 1 do
        local o = objs:get(i)
        if instanceof(o, "IsoWindow") and o:HasCurtains() then win, cur = o, o:HasCurtains() end
        if not cur and instanceof(o, "IsoCurtain") then cur = o end
    end
    if not cur then return nil, "failed", "no_curtains_there" end
    local room = p:getMaxWeight() - p:getInventory():getCapacityWeight()
    if room < 1.0 then return nil, "failed", "no_room (a sheet weighs 1.0)" end
    return { queued = newActions(p, function()
        local csq = cur:getSquare()
        if csq and csq:isFree(false) then
            ISTimedActionQueue.add(ISWalkToTimedAction:new(p, csq))
        elseif not luautils.walkAdjWindowOrDoor(p, csq, cur, true) then
            error("unreachable")
        end
        ISTimedActionQueue.add(ISRemoveSheetAction:new(p, cur))
    end), primary = "ISRemoveSheetAction",
    verify = function() return cur:getObjectIndex() == -1 or (win ~= nil and win:HasCurtains() == nil) end }
end

-- ----------------------------------------------------------------- social
IMPL.say = function(p, a)
    local now = getTimestampMs()
    if O.lastSay and now - O.lastSay < O.SAY_MIN_GAP_MS then
        return nil, "failed", "rate_limited (server slow mode: one message per 3 s)"
    end
    O.lastSay = now
    processSayMessage(a.text)             -- NV3: works outside the chat UI, 1-2 ms
    return nil, "completed"
end

IMPL.emote = function(p, a)
    if not O.EMOTES[a.name] then return nil, "failed", "unknown_emote:" .. a.name end
    p:playEmote(a.name)
    return nil, "completed"
end

-- ----------------------------------------------------------------- search action
-- A short timed action at the container: on perform, report what is inside
-- as a "container" event in the next state.json and mark it explored.
ZBBSearchAction = ISBaseTimedAction:derive("ZBBSearchAction")
function ZBBSearchAction:isValid() return true end
function ZBBSearchAction:start() end
function ZBBSearchAction:update() end
function ZBBSearchAction:stop() ISBaseTimedAction.stop(self) end
function ZBBSearchAction:perform()
    for _, c in ipairs(self.conts) do
        local counts, order, weapons, makeshift = {}, {}, 0, 0
        local items = c:getItems()
        for i = 0, items:size() - 1 do
            local ft = items:get(i):getFullType()
            if O.realWeapon(items:get(i)) then weapons = weapons + 1
            elseif O.makeshiftWeapon(items:get(i)) then makeshift = makeshift + 1 end
            if not counts[ft] then counts[ft] = 0; table.insert(order, ft) end
            counts[ft] = counts[ft] + 1
        end
        local parts = {}
        for _, ft in ipairs(order) do table.insert(parts, ft .. ":" .. counts[ft]) end
        pcall(function() c:setExplored(true) end)
        ZBB.State.event("container", { x = self.sq:getX(), y = self.sq:getY(), z = self.sq:getZ(),
            type = c:getType(), n = items:size(), items = table.concat(parts, ","), weapons = weapons,
            makeshift = makeshift })
    end
    ISBaseTimedAction.perform(self)
end
function ZBBSearchAction:new(character, sq, conts)
    local o = ISBaseTimedAction.new(self, character)
    o.sq, o.conts = sq, conts
    o.maxTime = 30
    o.stopOnWalk = true
    o.stopOnRun = true
    return o
end
