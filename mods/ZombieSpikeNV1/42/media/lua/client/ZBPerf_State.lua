--[[
    ZOMBIE — state serialiser

    THIS IS NOT THROWAWAY BENCHMARK CODE. It builds the real state.json defined in
    PLAN.md section 2.5. If NV1 passes, this file becomes task 2.2's deliverable.
    Measuring a fake payload and writing the real one later would leave the NV1
    result unfounded.

    DESIGN CONSTRAINTS, all verified against the 42.20.4 install:

    1. NO JSON ENCODER EXISTS IN PZ LUA. Zero hits for json.encode/toJSON across
       media/lua. So encoding is hand-rolled string building, and that cost is OURS,
       not the engine's -- which is exactly why ZBPerf_Main times "build" separately
       from "write".

    2. USE table.concat, NEVER REPEATED ".." IN A LOOP. Repeated concatenation is
       O(n^2) in Lua because each .. allocates a new string. Vanilla uses concat for
       this reason (ModSelectorModel.lua:354). Getting this wrong would make the
       benchmark measure my own bug instead of the engine.

    3. BOUNDED SCAN. 20x20 vision window, hard cap of 40 zombies (PLAN.md 2.2 risk
       mitigation). An unbounded scan in a town would produce a payload whose cost
       varies with the horde, destroying reproducibility.

    4. NO ALLOCATION PER FIELD. One reusable buffer table, cleared by resetting the
       length counter rather than creating a new table, to keep GC pressure off the
       render thread.
]]

ZBState = ZBState or {}

-- Reusable output buffer. Index-based reuse avoids allocating a fresh table 4x/sec.
ZBState.buf = {}
ZBState.n   = 0
ZBState.seq = 0

ZBState.VISION_RADIUS = 10   -- 10 => a 21x21 window, i.e. "20x20" in the plan's terms
ZBState.MAX_ZOMBIES   = 40
ZBState.MAX_CONTAINERS = 20

local function put(s)
    ZBState.n = ZBState.n + 1
    ZBState.buf[ZBState.n] = s
end

--- Escape a string for JSON. Kept minimal: item/room names in PZ are ASCII and do
--- not contain control characters, so a full escaper would cost more than it earns.
local function q(s)
    s = tostring(s)
    if string.find(s, '"', 1, true) then
        s = string.gsub(s, '"', '\\"')
    end
    if string.find(s, '\\', 1, true) then
        s = string.gsub(s, '\\', '\\\\')
    end
    return '"' .. s .. '"'
end

local function num(v)
    if v == nil then return "null" end
    -- %.4g was WRONG: it rendered 10712.4 as "1.071e+04", silently destroying
    -- coordinate precision (caught by tools/test_state_build.py, not by the JSON
    -- parser -- scientific notation is valid JSON, just useless for pathing).
    -- %.2f keeps sub-tile precision without float noise.
    return string.format("%.2f", v)
end

--- Integer-valued fields: no decimal point, smaller payload.
local function int(v)
    if v == nil then return "null" end
    return string.format("%d", v)
end

-- MOODLES USE NAMED CONSTANTS, NOT INTEGER INDICES.
-- Verified: getMoodles():getMoodleLevel(MoodleType.ENDURANCE) -- ISFitnessUI.lua:215
-- An index-based loop (my first draft) silently returns nothing, which would have
-- produced a valid-looking payload with every moodle missing.
local MOODLES = {
    { "Tired",        function() return MoodleType.TIRED end },
    { "Panic",        function() return MoodleType.PANIC end },
    { "Pain",         function() return MoodleType.PAIN end },
    { "Stress",       function() return MoodleType.STRESS end },
    { "Unhappy",      function() return MoodleType.UNHAPPY end },
    { "Drunk",        function() return MoodleType.DRUNK end },
    { "HeavyLoad",    function() return MoodleType.HEAVY_LOAD end },
    { "Endurance",    function() return MoodleType.ENDURANCE end },
    { "Hyperthermia", function() return MoodleType.HYPERTHERMIA end },
    { "Hypothermia",  function() return MoodleType.HYPOTHERMIA end },
    { "FoodEaten",    function() return MoodleType.FOOD_EATEN end },
}

-- Hunger/Thirst are STATS (0..1 floats), not moodles, in B42.
-- Verified: getStats():get(CharacterStat.ENDURANCE) -- forageSystem.lua:1812
local STATS = {
    { "hunger",    function() return CharacterStat.HUNGER end },
    { "thirst",    function() return CharacterStat.THIRST end },
    { "fatigue",   function() return CharacterStat.FATIGUE end },
    { "endurance", function() return CharacterStat.ENDURANCE end },
    { "panic",     function() return CharacterStat.PANIC end },
    { "sickness",  function() return CharacterStat.SICKNESS end },
    { "boredom",   function() return CharacterStat.BOREDOM end },
}

local SKILL_NAMES = {
    "Woodwork", "Farming", "Cooking", "Mechanics", "Aiming", "Reloading",
    "Nimble", "Lightfoot", "Sneak", "Fitness", "Strength", "Doctor",
    "Maintenance", "Carving", "Masonry", "Blacksmith", "Tailoring",
    "Trapping", "Fishing", "PlantScavenging", "Butchering", "Husbandry",
}

--- Build the full state document. Returns a string.
-- Pure: reads game state, allocates nothing beyond the buffer, performs NO I/O.
function ZBState.build(player)
    ZBState.n = 0
    ZBState.seq = ZBState.seq + 1

    local sq = player:getCurrentSquare()
    local bd = player:getBodyDamage()

    put('{"schema":1,"seq":')
    put(tostring(ZBState.seq))
    put(',"tick":')
    put(tostring(getGameTime() and getGameTime():getWorldAgeHours() or 0))
    put(',"wall_ms":')
    put(tostring(getTimestampMs()))

    -- ---------------- self ----------------
    put(',"self":{"x":')      put(num(player:getX()))
    put(',"y":')              put(num(player:getY()))
    put(',"z":')              put(int(player:getZ()))
    put(',"health":')         put(num(bd:getHealth()))
    put(',"carry":')          put(num(player:getInventory():getCapacityWeight()))
    put(',"carry_max":')      put(num(player:getMaxWeight()))

    -- stats: 0..1 floats. Hunger and thirst live here, NOT in moodles.
    local stats = player:getStats()
    put(',"stats":{')
    local firstST = true
    if stats then
        for i = 1, #STATS do
            local v
            local okV = pcall(function() v = stats:get(STATS[i][2]()) end)
            if okV and v then
                if not firstST then put(',') end
                put(q(STATS[i][1])) put(':') put(num(v))
                firstST = false
            end
        end
    end
    put('}')

    -- The engine already tracks these, so we do NOT scan for them ourselves.
    -- getStats():getNumVisibleZombies() / getNumChasingZombies() are free compared
    -- with iterating 441 squares, and they see further than our vision window.
    put(',"threat":{')
    local okThreat = pcall(function()
        put('"visible":') put(tostring(stats:getNumVisibleZombies()))
        put(',"chasing":') put(tostring(stats:getNumChasingZombies()))
        put(',"very_close":') put(tostring(stats:getNumVeryCloseZombies()))
    end)
    if not okThreat then put('"err":1') end
    put('}')

    -- moodles: only non-zero levels. Sparse is smaller AND more useful to a planner
    -- than eleven mostly-zero fields.
    put(',"moodles":{')
    local moodles = player:getMoodles()
    local firstM = true
    if moodles then
        for i = 1, #MOODLES do
            local lvl
            local okLvl = pcall(function() lvl = moodles:getMoodleLevel(MOODLES[i][2]()) end)
            if okLvl and lvl and lvl > 0 then
                if not firstM then put(',') end
                put(q(MOODLES[i][1])) put(':') put(tostring(lvl))
                firstM = false
            end
        end
    end
    put('}')

    -- skills: only non-zero, same reasoning.
    put(',"skills":{')
    local firstS = true
    for i = 1, #SKILL_NAMES do
        local lvl = 0
        local okS = pcall(function()
            local perk = Perks[SKILL_NAMES[i]]
            if perk then lvl = player:getPerkLevel(perk) end
        end)
        if okS and lvl and lvl > 0 then
            if not firstS then put(',') end
            put(q(SKILL_NAMES[i])) put(':') put(tostring(lvl))
            firstS = false
        end
    end
    put('}')

    local prim = player:getPrimaryHandItem()
    put(',"equipped":{"primary":')
    put(prim and q(prim:getFullType()) or "null")
    put('}')

    put(',"busy":')
    put(tostring(ISTimedActionQueue.isPlayerDoingAction(player) and true or false))
    put('}')

    -- ---------------- inventory ----------------
    put(',"inventory":[')
    local items = player:getInventory():getItems()
    local nItems = items:size()
    for i = 0, nItems - 1 do
        local it = items:get(i)
        if i > 0 then put(',') end
        put('{"id":') put(q(it:getFullType()))
        put(',"w":')  put(num(it:getWeight()))
        put('}')
    end
    put(']')

    -- ---------------- vision ----------------
    -- Bounded window, bounded zombie list. Both caps exist so payload size does not
    -- track horde size, which would make every measurement incomparable.
    put(',"vision":{"radius":') put(tostring(ZBState.VISION_RADIUS))
    put(',"zombies":[')
    local zCount, cCount = 0, 0
    local containersBuf = {}
    local cn = 0

    if sq then
        local cell = getCell()
        local px, py, pz = sq:getX(), sq:getY(), sq:getZ()
        local r = ZBState.VISION_RADIUS
        for dx = -r, r do
            for dy = -r, r do
                local s = cell:getGridSquare(px + dx, py + dy, pz)
                if s then
                    -- zombies
                    if zCount < ZBState.MAX_ZOMBIES then
                        local movers = s:getMovingObjects()
                        if movers then
                            for mi = 0, movers:size() - 1 do
                                local o = movers:get(mi)
                                if instanceof(o, "IsoZombie") and zCount < ZBState.MAX_ZOMBIES then
                                    if zCount > 0 then put(',') end
                                    put('{"x":') put(num(o:getX()))
                                    put(',"y":') put(num(o:getY()))
                                    put(',"d":') put(num(player:DistTo(o)))
                                    put('}')
                                    zCount = zCount + 1
                                end
                            end
                        end
                    end
                    -- containers, collected now and emitted after the zombie array
                    if cn < ZBState.MAX_CONTAINERS then
                        local objs = s:getObjects()
                        for oi = 0, objs:size() - 1 do
                            local o = objs:get(oi)
                            local c = o:getContainer()
                            if c and cn < ZBState.MAX_CONTAINERS then
                                cn = cn + 1
                                containersBuf[cn] = string.format(
                                    '{"x":%d,"y":%d,"t":%s,"n":%d}',
                                    s:getX(), s:getY(), q(c:getType()), c:getItems():size())
                            end
                        end
                    end
                end
            end
        end
    end
    put(']')
    put(',"containers":[')
    for i = 1, cn do
        if i > 1 then put(',') end
        put(containersBuf[i])
    end
    put(']}')

    -- ---------------- world ----------------
    local gt = getGameTime()
    put(',"world":{"hour":')
    put(num(gt and gt:getTimeOfDay() or 0))
    put(',"day":')
    put(tostring(gt and gt:getDay() or 0))
    put(',"indoors":')
    put(tostring((sq and not sq:isOutside()) and true or false))
    local room = sq and sq:getRoom()
    put(',"room":')
    put(room and q(room:getName()) or "null")
    put('}}')

    return table.concat(ZBState.buf, "", 1, ZBState.n)
end

--- Stats about the last build, for the benchmark report.
function ZBState.lastStats()
    return { fragments = ZBState.n, seq = ZBState.seq }
end
