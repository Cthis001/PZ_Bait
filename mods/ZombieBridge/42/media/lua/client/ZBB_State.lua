-- ===================================================================
-- ZOMBIE Bridge -- state.json builder (PLAN 2.5, task 2.2)
--
-- Grown from the NV1 serialiser (mods/ZombieSpikeNV1/.../ZBPerf_State.lua),
-- which measured < 1 ms per build. Same rules:
--   * one reusable buffer + table.concat, never ".." in a loop
--   * bounded scan: 21x21 window, caps on every list, so payload size does not
--     track horde size
--   * every engine call that might be missing is pcall-guarded per FIELD, so
--     one broken API costs one null, not the whole document
--
-- Every call below was checked against the 42.22.2 jar (javap), 2026-11-27:
--   IsoGameCharacter: getDir getStats getMoodles getPerkLevel getPrimaryHandItem
--     getSecondaryHandItem getMaxWeight DistTo CanSee getCurrentSquare isOutside
--   Stats:get(CharacterStat.X)  Moodles:getMoodleLevel(MoodleType.X)
--   BodyDamage: getHealth getBodyParts IsInfected
--   BodyPart: getType bleeding bandaged deepWounded scratched bitten isCut
--     haveBullet getFractureTime ; BodyPartType.ToString
--   IsoZombie: getOnlineID getTarget isCrawling
--   IsoDoor/IsoWindow/IsoThumpable: IsOpen isLocked isBarricaded isSmashed isDoor
--   ItemContainer: getType getItems isExplored ; IsoObject:getContainer
--   ClimateManager.getInstance(): getTemperature getDayLightStrength isRaining
--     isSnowing getFogIntensity ; GameTime: getTimeOfDay getDay getMonth
-- ===================================================================
ZBB = ZBB or {}
ZBB.State = ZBB.State or {}
local S = ZBB.State
ZBB.Json = ZBB.Json or {}      -- shared table; see the load-order note in ZBB_Cmd
local J = ZBB.Json

S.VISION_RADIUS  = 10      -- 21x21 window (the plan's "20x20")
S.MAX_FAR = 24             -- vision.far: known zombies 10-FAR_R off
-- FAR_R (user, 2026-12-04: "Toms vision needs to be at least that of the zombies.
-- Player vision can zoom out and see a very large area"): the far list reaches 40
S.FAR_R = 40
S.MAX_ZOMBIES    = 40
S.MAX_CONTAINERS = 20
S.MAX_EXITS      = 20
-- live (Rosewood): a yard's fence pieces filled all 20 exit slots and no door
-- or window reached the agent. Fences get their own, smaller budget.
S.MAX_FENCES     = 8
S.MAX_PLAYERS    = 16
S.MAX_INVENTORY  = 80
S.MAX_EVENTS     = 16
S.MAX_PLANTS     = 20
S.MAX_WATER      = 10

S.buf, S.n, S.seq = {}, 0, 0
S.events = {}              -- pending events, flushed into the next document
S.lastHealth = nil

local function put(s) S.n = S.n + 1; S.buf[S.n] = s end
-- bound at the start of every build(), NOT at load time (load order)
local q, num, int, bool

local function safe(fn, default)
    local ok, v = pcall(fn)
    if ok then return v end
    return default
end

-- moodles: named constants (an index loop silently returns nothing -- NV1)
local MOODLES = { "HUNGRY", "THIRST", "TIRED", "PANIC", "PAIN", "INJURED", "BLEEDING",
    "SICK", "STRESS", "UNHAPPY", "BORED", "WET", "HEAVY_LOAD", "ENDURANCE", "DRUNK",
    "HYPERTHERMIA", "HYPOTHERMIA", "WINDCHILL", "ZOMBIE", "FOOD_EATEN", "CANT_SPRINT" }
-- 0..1 stats; hunger/thirst live here in B42, not only in moodles
local STATS = { "HUNGER", "THIRST", "FATIGUE", "ENDURANCE", "PANIC", "STRESS",
    "SICKNESS", "FOOD_SICKNESS", "POISON", "BOREDOM", "UNHAPPINESS", "ZOMBIE_INFECTION",
    "TEMPERATURE", "WETNESS" }
local SKILLS = { "Woodwork", "Farming", "Cooking", "Mechanics", "Aiming", "Reloading",
    "Nimble", "Lightfoot", "Sneak", "Fitness", "Strength", "Doctor", "Maintenance",
    "Carving", "Masonry", "Blacksmith", "Tailoring", "Trapping", "Fishing",
    "PlantScavenging", "Butchering", "Husbandry", "SmallBlade", "SmallBlunt",
    "LongBlade", "Blunt", "Axe", "Spear" }

function S.event(t, fields)
    if #S.events >= S.MAX_EVENTS then table.remove(S.events, 1) end
    fields = fields or {}
    fields.t = t
    fields.ms = getTimestampMs()
    table.insert(S.events, fields)
end

local function putEvents()
    put(',"events":[')
    for i, e in ipairs(S.events) do
        if i > 1 then put(',') end
        put('{"t":') put(q(e.t))
        for k, v in pairs(e) do
            if k ~= "t" then
                put(',') put(q(k)) put(':')
                if type(v) == "number" then put(num(v))
                elseif type(v) == "boolean" then put(bool(v))
                else put(q(v)) end
            end
        end
        put('}')
    end
    put(']')
    S.events = {}
end

local function putSelf(p, sq)
    local bd = p:getBodyDamage()
    local health = safe(function() return bd:getHealth() end)
    if health and S.lastHealth and health < S.lastHealth - 0.5 then
        S.event("took_damage", { amount = S.lastHealth - health })
    end
    S.lastHealth = health

    put(',"self":{"x":') put(num(p:getX()))
    put(',"y":') put(num(p:getY()))
    put(',"z":') put(int(p:getZ()))
    put(',"dir":') put(q(safe(function() return tostring(p:getDir()) end, "?")))
    put(',"health":') put(num(health))
    put(',"dead":') put(bool(p:isDead()))
    put(',"carry":') put(num(safe(function() return p:getInventory():getCapacityWeight() end)))
    put(',"carry_max":') put(num(safe(function() return p:getMaxWeight() end)))
    put(',"infected":') put(bool(safe(function() return bd:IsInfected() end, false)))

    -- Loops: ONE pcall per loop, items collected into a local list first and
    -- only then emitted -- an error mid-loop must never leave a half-open
    -- array in the document. Constants are checked for nil before use, so a
    -- name missing from this build skips that entry instead of failing the loop.
    local function section(open, close, fn)
        local out, n = {}, 0
        local ok, err = pcall(fn, function(s) n = n + 1; out[n] = s end)
        if not ok then
            S.sectionErrors = (S.sectionErrors or 0) + 1
            if S.sectionErrors <= 3 then print("ZBB ERROR: state section " .. open .. ": " .. tostring(err)) end
        end
        put(open) put(table.concat(out, ",")) put(close)
    end

    local stats = p:getStats()
    section(',"stats":{', '}', function(add)
        for _, name in ipairs(STATS) do
            local k = CharacterStat[name]
            if k then add(q(string.lower(name)) .. ':' .. num(stats:get(k))) end
        end
    end)

    local moodles = p:getMoodles()
    section(',"moodles":{', '}', function(add)
        for _, name in ipairs(MOODLES) do
            local k = MoodleType[name]
            if k then
                local lvl = moodles:getMoodleLevel(k)
                if lvl and lvl > 0 then add(q(name) .. ':' .. int(lvl)) end
            end
        end
    end)

    section(',"body":[', ']', function(add)
        local parts = bd:getBodyParts()
        for i = 0, parts:size() - 1 do
            local bp = parts:get(i)
            local bleed, scr, bit, deep = bp:bleeding(), bp:scratched(), bp:bitten(), bp:deepWounded()
            local frac = bp:getFractureTime() > 0
            -- 3-hour run 2 (20261130_233824_s1): health drained ~0.9/s to 0 with
            -- only "scratched" parts listed and none bleeding -- the cause was not
            -- in the document. Each part's own health, burns, glass, cuts and
            -- infected wounds too (javap 42.22.2 BodyPart), listed when hurt.
            local function g(fn, d) local ok, v = pcall(fn) if ok and v ~= nil then return v end return d end
            local php = g(function() return bp:getHealth() end, 100)
            local burnt = g(function() return bp:isBurnt() or bp:getBurnTime() > 0 end, false)
            local glass = g(function() return bp:haveGlass() end, false)
            local cut = g(function() return bp:isCut() end, false)
            local infw = g(function() return bp:isInfectedWound() end, false)
            local btime = g(function() return bp:getBleedingTime() end, 0)
            local open = ZBB.Ops and ZBB.Ops.woundOpen and ZBB.Ops.woundOpen(bp) or false
            -- listed when hurt OR bandaged: the agent must see its own bandages
            if bleed or scr or bit or deep or frac or cut or bp:haveBullet() or bp:bandaged()
                or php < 100 or burnt or glass or infw then
                add('{"part":' .. q(BodyPartType.ToString(bp:getType()))
                    .. ',"bleeding":' .. bool(bleed) .. ',"bandaged":' .. bool(bp:bandaged())
                    -- a dirty bandage (life 0) heals nothing: swap it for a clean one
                    .. ',"bandage_dirty":' .. bool(bp:bandaged() and (bp:isBandageDirty() or bp:getBandageLife() <= 0))
                    .. ',"bitten":' .. bool(bit) .. ',"scratched":' .. bool(scr)
                    .. ',"deep_wound":' .. bool(deep) .. ',"fracture":' .. bool(frac)
                    .. ',"hp":' .. string.format("%.1f", php) .. ',"burnt":' .. bool(burnt)
                    .. ',"glass":' .. bool(glass) .. ',"cut":' .. bool(cut) .. ',"infected_wound":' .. bool(infw)
                    .. ',"bleed_time":' .. string.format("%.2f", btime) .. ',"open":' .. bool(open) .. '}')
            end
        end
    end)

    section(',"skills":{', '}', function(add)
        for _, name in ipairs(SKILLS) do
            local perk = Perks[name]
            if perk then
                local lvl = p:getPerkLevel(perk)
                if lvl and lvl > 0 then add(q(name) .. ':' .. int(lvl)) end
            end
        end
    end)

    local prim = safe(function() return p:getPrimaryHandItem() end)
    local sec = safe(function() return p:getSecondaryHandItem() end)
    put(',"equipped":{"primary":') put(prim and q(prim:getFullType()) or "null")
    put(',"secondary":') put(sec and q(sec:getFullType()) or "null")
    put('}')

    -- what the queue is doing: the agent needs this to know whether its
    -- last command is still in flight
    put(',"action_queue":[')
    local qobj = safe(function() return ISTimedActionQueue.getTimedActionQueue(p) end)
    if qobj and qobj.queue then
        for i, a in ipairs(qobj.queue) do
            if i > 1 then put(',') end
            put(q(a.Type or "?"))
        end
    end
    put(']')
    put(',"busy":') put(bool(safe(function() return ISTimedActionQueue.isPlayerDoingAction(p) end, false)))
    put('}')
end

local function putInventory(p)
    -- aggregated by type: 30 nails is one line, not thirty
    local order, agg = {}, {}
    local function add(it, where)
        local ft = it:getFullType()
        -- worn clothing / held items listed apart: the agent must never drop them
        if where == "inv" and ZBB.Ops and ZBB.Ops.worn and ZBB.Ops.worn(p, it) then where = "worn" end
        local key = where .. "|" .. ft
        local a = agg[key]
        if not a then
            if #order >= S.MAX_INVENTORY then return end
            a = { id = ft, n = 0, w = 0, cond = nil, where = where, food = false }
            agg[key] = a
            table.insert(order, key)
        end
        a.n = a.n + 1
        a.w = a.w + it:getWeight()
        local c = it:getCondition()
        if c and (a.cond == nil or c < a.cond) then a.cond = c end
        -- food = SAFE to eat as it is; rotten/raw/poison food is junk to the agent
        -- no hunger value (cigarillo, cigarettes; #77) = not food at all, nor junk food
        if it:isFood() and not (ZBB.Ops and ZBB.Ops.nourishes and not ZBB.Ops.nourishes(it)) then
            if ZBB.Ops and ZBB.Ops.safeFood then
                if ZBB.Ops.safeFood(it) then a.food = true else a.unsafe_food = true end
            else a.food = true end
        end
        if ZBB.Ops and ZBB.Ops.realWeapon and ZBB.Ops.realWeapon(it) then a.weapon = true
        elseif ZBB.Ops and ZBB.Ops.makeshiftWeapon and ZBB.Ops.makeshiftWeapon(it) then a.makeshift = true end
        if ZBB.Ops and ZBB.Ops.wearableBag and ZBB.Ops.wearableBag(it) then a.bag = true end
        if it.isCanBandage and it:isCanBandage() then
            a.bandage = true
            if ZBB.Ops and ZBB.Ops.cleanBandage and not ZBB.Ops.cleanBandage(it) then a.dirty = true end
        end
        if where ~= "worn" and ZBB.Ops and ZBB.Ops.ragSource and ZBB.Ops.ragSource(it) then a.rag = true end
        -- #51: medicine (DisplayCategory FirstAid, not a bandage) and keys
        pcall(function()
            if not a.bandage and it:getDisplayCategory() == "FirstAid" then a.med = true end
            if instanceof(it, "Key") then a.key = true end
        end)
        -- worn cotton the strip op could take off and rip (#43 prep)
        if where == "worn" then
            local okC, cot = pcall(function() return it:hasTag(ItemTag.RIP_CLOTHING_COTTON) end)
            if okC and cot then a.cotton = true end
        end
        -- litres of drinkable water: getWeight() does not show a bottle's
        -- contents (live: a full bottle read 0.10), so report them directly
        if ZBB.Ops and ZBB.Ops.waterIn then
            local wl = ZBB.Ops.waterIn(it)
            if wl > 0 then a.water = (a.water or 0) + wl end
        end
        -- BOIL (#62, ZBB_OpsBoil.lua): tainted litres, and a pot that can boil them
        if ZBB.Boil and ZBB.Boil.taintedIn then
            local tl = ZBB.Boil.taintedIn(it)
            if tl > 0 then a.tainted = (a.tainted or 0) + tl end
            if ZBB.Boil.boils(it) then a.pot = true end
        end
    end
    -- one pcall for the whole walk (see the vision-scan note on cost); the
    -- aggregate is emitted afterwards, so an error loses entries, never JSON
    local okInv, invErr = pcall(function()
        local items = p:getInventory():getItems()
        for i = 0, items:size() - 1 do
            local it = items:get(i)
            add(it, "inv")
            if instanceof(it, "InventoryContainer") then       -- one level into bags
                local inner = it:getInventory():getItems()
                for k = 0, inner:size() - 1 do add(inner:get(k), it:getFullType()) end
            end
        end
    end)
    if not okInv then
        S.sectionErrors = (S.sectionErrors or 0) + 1
        if S.sectionErrors <= 3 then print("ZBB ERROR: inventory: " .. tostring(invErr)) end
    end
    put(',"inventory":[')
    for i, key in ipairs(order) do
        local a = agg[key]
        if i > 1 then put(',') end
        put('{"id":') put(q(a.id))
        put(',"n":') put(int(a.n))
        put(',"weight":') put(num(a.w))
        put(',"cond":') put(a.cond and int(a.cond) or "null")
        if a.food then put(',"food":true') end
        if a.unsafe_food then put(',"unsafe_food":true') end
        if a.weapon then put(',"weapon":true') end
        if a.makeshift then put(',"makeshift":true') end
        if a.bandage then put(',"bandage":true') end
        if a.dirty then put(',"dirty":true') end
        if a.rag then put(',"rag":true') end
        if a.cotton then put(',"cotton":true') end
        if a.water then put(',"water":') put(num(a.water)) end
        if a.tainted then put(',"tainted":') put(num(a.tainted)) end
        if a.pot then put(',"pot":true') end
        if a.bag then put(',"bag":true') end
        if a.med then put(',"med":true') end
        if a.key then put(',"key":true') end
        if a.where ~= "inv" then put(',"in":') put(q(a.where)) end
        put('}')
    end
    put(']')
end

--- T0 gave up on this zombie (no blow lands: ZBB.Reflex FUTILE_SWINGS):
-- the agent must not send its own attacks at it either
function S.fightBanned(z)
    local b = ZBB.Reflex and ZBB.Reflex.fightBan and ZBB.Reflex.fightBan[z:getOnlineID()]
    return b ~= nil and getTimestampMs() < b
end

local function exitInfo(o)
    if instanceof(o, "IsoDoor") then return "door" end
    if instanceof(o, "IsoWindow") then return "window" end
    if instanceof(o, "IsoThumpable") and safe(function() return o:isDoor() end, false) then
        return "door"
    end
    return nil
end

local function putVision(p, sq)
    put(',"vision":{"radius":') put(int(S.VISION_RADIUS))
    -- HOT LOOP: 441 squares x every object on them. ONE pcall around the whole
    -- scan and direct calls inside. A pcall+closure per call (the first
    -- version) measured a 16.7 ms mean build live, against NV1's 1.8-4.7 ms
    -- for the same scan written this way. Every method used here was
    -- verified in the 42.22.2 jar, so a failure is a real bug, logged once.
    local zs, cs, es, ps, ws = {}, {}, {}, {}, {}
    local nz, nc, ne, np, nw, nf = 0, 0, 0, 0, 0, 0
    local farm = CFarmingSystem and CFarmingSystem.instance
    if sq then
        local okScan, scanErr = pcall(function()
            local cell = getCell()
            local px, py, pz = sq:getX(), sq:getY(), sq:getZ()
            local r = S.VISION_RADIUS
            local maxZ, maxC, maxE = S.MAX_ZOMBIES, S.MAX_CONTAINERS, S.MAX_EXITS
            for dx = -r, r do
                for dy = -r, r do
                    local s = cell:getGridSquare(px + dx, py + dy, pz)
                    if s then
                        -- farm plots: a Java hash lookup per square (CGlobalObjectSystem)
                        if farm and np < S.MAX_PLANTS then
                            local pl = farm:getLuaObjectOnSquare(s)
                            if pl then
                                np = np + 1
                                ps[np] = string.format('{"x":%d,"y":%d,"z":%d,"state":%s,"seed":%s,"water":%s,"harvest":%s}',
                                    s:getX(), s:getY(), s:getZ(), q(pl.state or "?"),
                                    pl.typeOfSeed and q(pl.typeOfSeed) or "null", num(pl.waterLvl),
                                    bool(pl.canHarvest ~= nil and pl:canHarvest()))
                            end
                        end
                        if nz < maxZ then
                            local movers = s:getMovingObjects()
                            local nm = movers:size()
                            for mi = 0, nm - 1 do
                                local o = movers:get(mi)
                                if nz < maxZ and instanceof(o, "IsoZombie") and not o:isDead() then
                                    nz = nz + 1
                                    zs[nz] = '{"id":' .. int(o:getOnlineID())
                                        .. ',"x":' .. num(o:getX()) .. ',"y":' .. num(o:getY())
                                        .. ',"dist":' .. num(p:DistTo(o))
                                        .. ',"aware":' .. bool(o:getTarget() == p)
                                        .. ',"los":' .. bool(p:CanSee(o))
                                        .. ',"crawl":' .. bool(o:isCrawling())
                                        .. ',"prone":' .. bool(ZBB.Ops.prone(o))
                                        -- can Tom get at it (no wall / closed door between)? T0's rule too
                                        .. ',"reach":' .. bool((p:DistTo(o) > 8 or (ZBB.Ops.reach(p, o)) == true)
                                            and not S.fightBanned(o)) .. '}'
                                end
                            end
                        end
                        -- corpses: killed zombies' clothing rips into bandages
                        if nc < maxC then
                            local bodies = s:getDeadBodys()
                            for bi = 0, bodies:size() - 1 do
                                local bc = bodies:get(bi):getContainer()
                                if bc and nc < maxC then
                                    nc = nc + 1
                                    cs[nc] = string.format('{"x":%d,"y":%d,"z":%d,"type":"corpse","n":%d,"searched":false}',
                                        s:getX(), s:getY(), s:getZ(), bc:getItems():size())
                                end
                            end
                        end
                        local objs = s:getObjects()
                        local no = objs:size()
                        for oi = 0, no - 1 do
                            local o = objs:get(oi)
                            -- water sources (sinks, toilets, barrels): what drink/fill_water target
                            if nw < S.MAX_WATER and o:hasWater() then
                                nw = nw + 1
                                ws[nw] = string.format('{"x":%d,"y":%d,"z":%d,"litres":%s,"tainted":%s}',
                                    s:getX(), s:getY(), s:getZ(), num(o:getFluidAmount()), bool(o:isTaintedWater()))
                            end
                            if nc < maxC then
                                local c = o:getContainer()
                                if c then
                                    nc = nc + 1
                                    cs[nc] = string.format('{"x":%d,"y":%d,"z":%d,"type":%s,"n":%d,"searched":%s}',
                                        s:getX(), s:getY(), s:getZ(), q(c:getType()), c:getItems():size(),
                                        bool(c:isExplored()))
                                end
                            end
                            if ne < maxE then
                                local kind = nil
                                local okF = nf < S.MAX_FENCES
                                local curtains = false
                                if instanceof(o, "IsoDoor") then kind = "door"
                                elseif instanceof(o, "IsoWindow") then kind = "window"; curtains = o:HasCurtains() ~= nil
                                elseif instanceof(o, "IsoThumpable") and o:isDoor() then kind = "door" end
                                if kind == nil and o:isHoppable() then
                                  if okF then
                                    -- fences: what climb_fence targets
                                    nf = nf + 1
                                    ne = ne + 1
                                    es[ne] = string.format('{"x":%d,"y":%d,"z":%d,"type":"fence","north":%s,"tall":%s}',
                                        s:getX(), s:getY(), s:getZ(), bool(o:isNorthHoppable()), bool(o:isTallHoppable()))
                                  end
                                elseif kind then
                                    ne = ne + 1
                                    es[ne] = string.format(
                                        '{"x":%d,"y":%d,"z":%d,"type":%s,"open":%s,"locked":%s,"barricaded":%s%s}',
                                        s:getX(), s:getY(), s:getZ(), q(kind), bool(o:IsOpen()), bool(o:isLocked()),
                                        bool(o:isBarricaded()),
                                        kind == "window" and (',"smashed":' .. bool(o:isSmashed())
                                            .. ',"glass_removed":' .. bool(o:isGlassRemoved())
                                            .. ',"perma_locked":' .. bool(o:isPermaLocked())
                                            .. ',"curtains":' .. bool(curtains)) or "")
                                end
                            end
                        end
                    end
                end
            end
        end)
        if not okScan then
            S.scanErrors = (S.scanErrors or 0) + 1
            if S.scanErrors <= 3 then print("ZBB ERROR: vision scan: " .. tostring(scanErr)) end
        end
    end
    put(',"zombies":[') put(table.concat(zs, ",")) put(']')
    -- beyond the window: the nearest zombie the client knows of, and how many
    -- within 30 tiles (live: a spawned zombie 10+ tiles out was invisible to
    -- the agent, so nothing could approach or avoid it). One pass over the
    -- cell's zombie list, no per-square work.
    -- FAR (crowd loop c1, 20261204_105134_s1): a pack 10-30 off was counted here
    -- but placed nowhere, so fight_zombies won the goal, saw no one in the window,
    -- ended at once and was picked again -- ~60 times, Tom standing still. The
    -- ones the client knows of out to 30 are listed (MAX_FAR) as "far".
    local nb, nd, n30 = nil, 1e9, 0
    local far, nfar = {}, 0
    pcall(function()
        local list = getCell():getZombieList()
        for i = 0, list:size() - 1 do
            local z = list:get(i)
            if not z:isDead() then
                local d = p:DistTo(z)
                if d < nd then nb, nd = z, d end
                if d <= 30 then n30 = n30 + 1 end
                if d <= S.FAR_R then
                    if d > S.VISION_RADIUS and nfar < S.MAX_FAR then
                        nfar = nfar + 1
                        far[nfar] = '{"id":' .. int(z:getOnlineID()) .. ',"x":' .. num(z:getX())
                            .. ',"y":' .. num(z:getY()) .. ',"z":' .. int(z:getZ()) .. ',"dist":' .. num(d)
                            .. ',"aware":' .. bool(z:getTarget() == p) .. '}'
                    end
                end
            end
        end
    end)
    if nb then
        put(',"nearest_zombie":{"x":') put(num(nb:getX())) put(',"y":') put(num(nb:getY()))
        put(',"dist":') put(num(nd)) put('}')
    else
        put(',"nearest_zombie":null')
    end
    put(',"zombies_within_30":') put(int(n30))
    put(',"far":[') put(table.concat(far, ",")) put(']')

    put(',"players":[')
    local list = safe(function() return getOnlinePlayers() end)
    local np = 0
    if list then
        for i = 0, list:size() - 1 do
            local o = list:get(i)
            if o ~= p and np < S.MAX_PLAYERS then
                local d = p:DistTo(o)
                if np > 0 then put(',') end
                put('{"name":') put(q(safe(function() return o:getUsername() end, "?")))
                put(',"x":') put(num(o:getX())) put(',"y":') put(num(o:getY()))
                put(',"dist":') put(num(d)) put('}')
                np = np + 1
            end
        end
    end
    put(']')
    put(',"containers":[') put(table.concat(cs, ",")) put(']')
    put(',"plants":[') put(table.concat(ps, ",")) put(']')
    put(',"water":[') put(table.concat(ws, ",")) put(']')
    put(',"exits":[') put(table.concat(es, ",")) put(']')
    -- lists the per-routine op files add (vehicles: ZBB_OpsMechanic.lua);
    -- each in its own pcall, so one failing costs only its own list
    for key, fn in pairs(S.EXTRA_VISION or {}) do
        local okX, js = pcall(fn, p, sq)
        put(',') put(q(key)) put(':') put((okX and type(js) == "string") and js or "[]")
    end
    put('}')
end

local function putWorld(sq)
    local gt = getGameTime()
    local cm = safe(function() return getClimateManager() end)
    put(',"world":{"hour":') put(num(safe(function() return gt:getTimeOfDay() end)))
    put(',"day":') put(int(safe(function() return gt:getDay() end)))
    put(',"month":') put(int(safe(function() return gt:getMonth() end)))
    put(',"age_h":') put(num(safe(function() return gt:getWorldAgeHours() end)))
    put(',"temp_c":') put(num(cm and safe(function() return cm:getTemperature() end)))
    put(',"daylight":') put(num(cm and safe(function() return cm:getDayLightStrength() end)))
    put(',"raining":') put(bool(cm and safe(function() return cm:isRaining() end, false)))
    put(',"snowing":') put(bool(cm and safe(function() return cm:isSnowing() end, false)))
    put(',"fog":') put(num(cm and safe(function() return cm:getFogIntensity() end)))
    put(',"indoors":') put(bool(sq and not sq:isOutside()))
    local room = sq and safe(function() return sq:getRoom() end)
    put(',"room":') put(room and q(safe(function() return room:getName() end, "?")) or "null")
    put('}')
end

--- Build the whole document. Pure: reads game state, no I/O.
-- bridgeInfo: table of extra fields for the "bridge" object.
function S.build(p, bridgeInfo)
    q, num, int, bool = J.q, J.num, J.int, J.bool
    S.n = 0
    S.seq = S.seq + 1
    local t0 = getTimestampMs()
    local sq = p:getCurrentSquare()

    put('{"schema":') put(int(ZBB.SCHEMA or 1))
    put(',"seq":') put(int(S.seq))
    put(',"wall_ms":') put(tostring(getTimestampMs()))
    -- per-section cost, so a slow build says WHERE it is slow
    local t1 = getTimestampMs(); putSelf(p, sq)
    local t2 = getTimestampMs(); putInventory(p)
    local t3 = getTimestampMs(); putVision(p, sq)
    local t4 = getTimestampMs(); putWorld(sq)
    local t5 = getTimestampMs()
    putEvents()
    S.sections = { t_self = t2 - t1, t_inv = t3 - t2, t_vision = t4 - t3, t_world = t5 - t4 }
    put(',"bridge":{"version":') put(q(ZBB.VERSION or "?"))
    if bridgeInfo then
        for k, v in pairs(bridgeInfo) do
            put(',') put(q(k)) put(':')
            if type(v) == "number" then put(num(v))
            elseif type(v) == "boolean" then put(bool(v))
            else put(q(v)) end
        end
    end
    for k, v in pairs(S.sections) do put(',') put(q(k)) put(':') put(num(v)) end
    put(',"build_ms":') put(num(getTimestampMs() - t0))
    put('}}')
    return table.concat(S.buf, "", 1, S.n)
end
