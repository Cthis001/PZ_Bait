--[[
    ZOMBIE — acquisition ledger instrumentation

    Feeds learning/metrics/acquisition.py. Implements docs/ACQUISITION_SPEC.md.

    THE ARCHITECTURAL PROBLEM, AND WHY THIS IS NOT A PILE OF EVENT HOOKS
    --------------------------------------------------------------------
    I enumerated every event in the 42.20.4 Lua tree (167 of them). There is
    NO generic "item acquired" event. What exists:

        OnItemFound(character, itemType, distance)   -- FORAGING ONLY
        OnMakeItem                                   -- commented out in vanilla
        OnContainerUpdate(container)                 -- fires constantly, no delta
        OnProcessAction                              -- only 2 registered actions

    Looting, fishing, butchering and harvesting have no event at all. Hooking
    ISGrabItemAction:perform would work but means monkey-patching vanilla
    classes -- brittle across patches, and it silently stops firing when TIS
    refactors, which would zero out 17.5% of the score with no error.

    SO: INVENTORY DIFFING IS THE GROUND TRUTH, EVENTS ARE ONLY ATTRIBUTION.

        what was acquired  <- diff of inventory contents (cannot be missed)
        how it was acquired <- recent-context flag set by the hooks that exist

    This inverts the usual design and it is deliberate. A missed event now
    costs us a SOURCE LABEL (degrading to the conservative "looted" weight of
    1.0), not a missed acquisition. The metric degrades gracefully instead of
    silently reading zero.

    It also means acquisition.py's reconcile() has something real to check:
    the ledger's event sum versus the independently measured inventory delta.
    That is the PLAN 4.3 success criterion, and this design is what makes it
    a genuine test rather than a tautology.
]]

ZBAcq = ZBAcq or {}

-- MUST end in .ini/.cfg/.txt/.json -- the only extensions getFileWriter accepts
-- (LuaManager ALLOWED_FILE_EXTENSIONS, verified in the 42.22.2 jar). The first
-- live run used ".jsonl": every write was refused and the ledger stayed empty.
-- Content is still one JSON object per line.
ZBAcq.LEDGER_FILE = "zombie/acquisition_ledger.txt"
ZBAcq.DIFF_HZ     = 0.5          -- every 2s; acquisition is not a fast event
ZBAcq.CONTEXT_TTL = 8000         -- ms a source attribution stays valid

ZBAcq.prev        = nil          -- last snapshot: {key -> fullType}, see snapshot()
ZBAcq.knownIds    = {}           -- key -> true: held at some point THIS LIFE
ZBAcq.dead        = false        -- between death and respawn: no diffing
ZBAcq.life        = 1
ZBAcq.BAG_DEPTH   = 3            -- bags inside bags inside bags; vanilla nests 2 at most
ZBAcq.context     = nil          -- {source=..., until_ms=...}
ZBAcq.seq         = 0
ZBAcq.running     = false
ZBAcq.nextDiffMs  = 0
ZBAcq.lastRotDay  = -1
ZBAcq.stats       = { acquired = 0, lost = 0, water = 0, rot = 0, writeErrors = 0 }
ZBAcq.writeFailed = false        -- set on the first failed write; reported once
ZBAcq.ROT_RADIUS  = 6            -- tiles; still unverified -- every sweep logs it
ZBAcq.rottedIds   = {}           -- item ID -> true: each rotten item is reported ONCE

local function P() return getSpecificPlayer(0) end

-- ===================================================================
-- ledger output: one JSON object per line, append-only
-- ===================================================================
local function esc(s)
    s = tostring(s or "")
    s = string.gsub(s, '\\', '\\\\')
    s = string.gsub(s, '"', '\\"')
    return s
end

function ZBAcq.emit(kind, item, count, extra)
    ZBAcq.seq = ZBAcq.seq + 1
    local gt = getGameTime()
    local day = gt and math.floor(gt:getWorldAgeHours() / 24) or 0
    local parts = {
        '{"seq":', tostring(ZBAcq.seq),
        ',"day":', tostring(day),
        ',"ms":', tostring(getTimestampMs()),
        ',"kind":"', esc(kind), '"',
        ',"item":"', esc(item), '"',
        ',"count":', string.format("%.3f", count or 1),
        -- world-age hours: days survived per life = (last h - first h) / 24
        ',"h":', string.format("%.2f", gt and gt:getWorldAgeHours() or 0),
    }
    if extra then table.insert(parts, ',' .. extra) end
    table.insert(parts, '}')
    local line = table.concat(parts)
    local ok, err = pcall(function()
        local w = getFileWriter(ZBAcq.LEDGER_FILE, true, true) -- append
        if not w then error("getFileWriter returned nil") end
        w:write(line .. "\r\n"); w:close()
    end)
    if not ok then
        -- NEVER fail silently: an empty ledger reads as "Tom found nothing",
        -- which is indistinguishable from a healthy zero. Count every failure,
        -- shout about the first one.
        ZBAcq.stats.writeErrors = ZBAcq.stats.writeErrors + 1
        if not ZBAcq.writeFailed then
            ZBAcq.writeFailed = true
            print("ZBACQ ERROR: ledger write failed -> " .. ZBAcq.LEDGER_FILE
                  .. " : " .. tostring(err))
            local p = P()
            if p then p:Say("LEDGER WRITE FAILED - see console.txt") end
        end
    end
end

-- ===================================================================
-- SOURCE ATTRIBUTION
-- A hook fires -> we set a short-lived context. The next inventory diff
-- attributes its gains to that source. Expired context => "looted",
-- the conservative 1.0-weight default.
-- ===================================================================
function ZBAcq.setContext(source, ttl)
    ZBAcq.context = { source = source,
                      until_ms = getTimestampMs() + (ttl or ZBAcq.CONTEXT_TTL) }
end

function ZBAcq.currentSource()
    local c = ZBAcq.context
    if c and getTimestampMs() <= c.until_ms then return c.source end
    return "looted"
end

--- Foraging: the ONE real acquisition event vanilla provides.
--- Signature verified at forageSystem.lua:2166.
function ZBAcq.onItemFound(character, itemType, distance)
    if character ~= P() then return end
    ZBAcq.setContext("foraged")
end

--- Fishing / butchering / harvesting have no events. We detect them by the
--- timed action currently running -- read-only, no monkey-patching, so a
--- vanilla refactor degrades the label rather than breaking the mod.
--- Every name below is a real ISBaseTimedAction:derive("...") in 42.22.2,
--- checked against the install (2026-11-27). The first version listed eight
--- names and six did not exist (ISFishingAction, ISCutMeatAction,
--- ISPickCropAction...), so fish and game would silently have scored as 1.0x
--- loot. If TIS renames one, the label degrades to "looted"; re-run the check.
local ACTION_SOURCE = {
    ISPickupFishAction      = "fished",   -- rod catch (FishingStates.lua:303)
    ISCheckFishingNetAction = "fished",
    ISCheckTrapAction       = "hunted",   -- trapping is hunting
    ISButcherAnimal         = "hunted",   -- carcass on the ground / hook
    ISHarvestPlantAction    = "farmed",
    ISHutchGrabEgg          = "farmed",
    ISForageAction          = "foraged",  -- backs up OnItemFound
    -- CRAFTING TRANSFORMS existing food into new food; it acquires nothing.
    -- Opening a can is a craftRecipe (recipes_cannedFood.txt) run by
    -- ISHandcraftAction: TinnedBeans out, OpenBeans in. Diffed naively that
    -- was "eaten" + a fresh 170 kcal loot -- every can credited twice.
    ISHandcraftAction       = "crafted",
    ISCraftAction           = "crafted",
    ISAddItemInRecipe       = "crafted",  -- adding an ingredient to a dish
}
ZBAcq.CRAFT_TTL = 2500   -- ms: just over one diff interval, so loot grabbed
                         -- right after a craft is not mistaken for its output

--- Called EVERY TICK (cheap: one table lookup). Sampling only on the 2 s diff
--- could miss an action shorter than that -- a quick can-opening would then
--- read as loot again.
function ZBAcq.pollAction()
    local p = P(); if not p then return end
    pcall(function()
        local q = ISTimedActionQueue.getTimedActionQueue(p)
        if not q or not q.queue or #q.queue == 0 then return end
        local act = q.queue[1]
        if not act or not act.Type then return end
        local src = ACTION_SOURCE[act.Type]
        if src == "crafted" then ZBAcq.setContext(src, ZBAcq.CRAFT_TTL)
        elseif src then ZBAcq.setContext(src) end
    end)
end

-- ===================================================================
-- INVENTORY DIFFING -- the ground truth
-- ===================================================================
-- BAGS ARE PART OF THE INVENTORY.
-- The second live run (2026-11-27) found a fanny pack. getItems() lists only
-- the top level, so moving crisps INTO the pack read as "removed" (scored as
-- eaten) and taking them back OUT read as a fresh loot: the same 720 kcal
-- credited twice, repeatable forever. Walk into every bag (worn, held or
-- carried), the way vanilla reads one: InventoryContainer:getInventory()
-- (ISInventoryPaneContextMenu.lua:2891).
local function walkItems(container, fn, depth)
    depth = depth or 0
    local items = container:getItems()
    for i = 0, items:size() - 1 do
        local it = items:get(i)
        fn(it)
        if depth < ZBAcq.BAG_DEPTH and instanceof(it, "InventoryContainer") then
            local inner = nil
            pcall(function() inner = it:getInventory() end)
            if inner then walkItems(inner, fn, depth + 1) end
        end
    end
end
ZBAcq.walkItems = walkItems

--- Snapshot keyed by ITEM ID, not by type.
--- Type counts cannot tell "the crisps I put down and picked back up" from
--- "new crisps". The ID can. An item with no ID (should not happen) gets a
--- positional key, which behaves exactly like the old type-count diff.
function ZBAcq.snapshot()
    local p = P(); if not p then return nil end
    local snap = {}
    local pos = {}
    local ok = pcall(function()
        walkItems(p:getInventory(), function(it)
            local ft = it:getFullType()
            local id = nil
            pcall(function() id = it:getID() end)
            local key
            if id ~= nil then
                key = tostring(id)
            else
                pos[ft] = (pos[ft] or 0) + 1
                key = "n:" .. ft .. "#" .. pos[ft]
            end
            snap[key] = ft
        end)
    end)
    if not ok then return nil end
    return snap
end

local function idList(keys)
    local q = {}
    for _, k in ipairs(keys) do table.insert(q, '"' .. esc(k) .. '"') end
    return '"ids":[' .. table.concat(q, ",") .. ']'
end

-- group keys by fullType, emit one line per type
local function emitGrouped(kind, byType)
    for ft, keys in pairs(byType) do
        ZBAcq.emit(kind, ft, #keys, idList(keys))
    end
end

local function isDead(p)
    local d = false
    pcall(function() d = p:isDead() end)
    return d
end

-- ===================================================================
-- DEATH AND RESPAWN
-- The second live run ended with Tom dying. The diff saw his whole
-- inventory vanish at once and logged it as "removed" -- which the scorer
-- reads as EATING, so every credit survived death. That is exploit E in the
-- spec's sweep (3,750 vs 750: death-loss revocation is load-bearing). Then
-- the new character's starting clothes were logged as LOOT.
-- Now: death emits lost_on_death for everything in the last snapshot (bags
-- included), and the respawned character is baselined silently.
-- Both are triggered from the events AND from polling isDead(), so a missed
-- or reordered event cannot reopen the hole; each is idempotent.
-- ===================================================================
function ZBAcq.onDeath(player)
    if not ZBAcq.running or ZBAcq.dead then return end
    if player then
        local num = 0
        pcall(function() num = player:getPlayerNum() end)
        if num ~= 0 then return end
    end
    ZBAcq.dead = true
    ZBAcq.emit("death", "", 1, '"life":' .. ZBAcq.life)
    -- the last snapshot is <= 2 s old; the inventory itself may already be
    -- on the corpse by the time this runs
    local byType = {}
    for key, ft in pairs(ZBAcq.prev or {}) do
        byType[ft] = byType[ft] or {}
        table.insert(byType[ft], key)
    end
    emitGrouped("lost_on_death", byType)
    ZBAcq.prev = nil
    ZBAcq.knownIds = {}       -- re-looting the corpse is new loot: it was revoked
    ZBAcq.lastWater = nil
    print("ZBACQ: death recorded, life " .. ZBAcq.life)
end

function ZBAcq.onRespawn()
    if not ZBAcq.running or not ZBAcq.dead then return end
    local p = P(); if not p or isDead(p) then return end
    ZBAcq.dead = false
    ZBAcq.life = ZBAcq.life + 1
    ZBAcq.prev = ZBAcq.snapshot()                 -- starting kit is NOT loot
    for key in pairs(ZBAcq.prev or {}) do ZBAcq.knownIds[key] = true end
    ZBAcq.lastWater = nil
    ZBAcq.emit("respawn", "", 1, '"life":' .. ZBAcq.life)
end

function ZBAcq.onCreatePlayer(playerNum, playerObj)
    if playerNum == 0 then ZBAcq.onRespawn() end
end

function ZBAcq.diff()
    local p = P(); if not p then return end
    if isDead(p) then ZBAcq.onDeath(p); return end
    if ZBAcq.dead then ZBAcq.onRespawn(); return end

    local now = ZBAcq.snapshot()
    if not now then return end
    local prev = ZBAcq.prev
    ZBAcq.prev = now
    if not prev then                -- first snapshot establishes the baseline
        for key in pairs(now) do ZBAcq.knownIds[key] = true end
        return
    end

    local source = ZBAcq.currentSource()
    local crafting = (source == "crafted")
    ZBAcq.diffN = (ZBAcq.diffN or 0) + 1
    local gained, returned, removed = {}, {}, {}
    local typeIn, typeOut = {}, {}      -- same ID, new type: an in-place transform
    for key, ft in pairs(now) do
        local was = prev[key]
        if was ~= nil and was ~= ft then
            typeOut[was] = typeOut[was] or {}; table.insert(typeOut[was], key)
            typeIn[ft] = typeIn[ft] or {};     table.insert(typeIn[ft], key)
        elseif was == nil then
            -- held before this life -> it is coming BACK (put down, stored,
            -- handed over and returned), not being acquired
            local bucket = ZBAcq.knownIds[key] and returned or gained
            bucket[ft] = bucket[ft] or {}
            table.insert(bucket[ft], key)
            ZBAcq.knownIds[key] = true
        end
    end
    for key, ft in pairs(prev) do
        if now[key] == nil then
            removed[ft] = removed[ft] or {}
            table.insert(removed[ft], key)
        end
    end
    -- A transform tick: inputs are "consumed", outputs "crafted", and both
    -- carry the same "tick" so the parser can pass credit from one to the
    -- other. An item that kept its ID but changed type is always a transform.
    local tickTag = '"tick":' .. ZBAcq.diffN
    local function emitT(kind, byType)
        for ft, keys in pairs(byType) do
            ZBAcq.emit(kind, ft, #keys, idList(keys) .. ',' .. tickTag)
        end
    end
    emitT("crafted", typeIn)
    emitT("consumed", typeOut)
    if crafting then
        emitT("crafted", gained)
        emitT("consumed", removed)
        emitGrouped("returned", returned)
        return
    end
    for ft, keys in pairs(gained) do
        ZBAcq.emit(source, ft, #keys, idList(keys))
        ZBAcq.stats.acquired = ZBAcq.stats.acquired + 1
    end
    emitGrouped("returned", returned)
    for ft, keys in pairs(removed) do
        -- A decrease is ambiguous: eaten, dropped, crafted away, stored.
        -- We emit "removed" with the IDs and let the Python side classify --
        -- it can see whether the same ID comes back later (= storage, not
        -- use). Guessing here would bake a wrong assumption into the raw
        -- ledger, which is unrecoverable.
        ZBAcq.emit("removed", ft, #keys, idList(keys))
        ZBAcq.stats.lost = ZBAcq.stats.lost + 1
    end
end

-- ===================================================================
-- ROT SWEEP -- load-bearing, see the exploit sweep in the spec
-- Rot happens passively in containers nobody opens, so no event will ever
-- fire. Without this the metric cannot tell hoarding from honest play.
-- item:isRotten() is the game's own flag (CFarming_Interact.lua:7).
-- ===================================================================
-- ONCE PER ITEM, NOT ONCE PER SWEEP.
-- The first live run (2026-11-26) swept the same rotten CannedMilkOpen three
-- times and revoked it three times (1,416 kcal for one 472 kcal can). The
-- daily sweep would do the same every in-game day, so one forgotten can would
-- drain the score for the rest of the run. Each item ID is reported the first
-- time it is seen rotten and never again this session.
-- Known limit: if MP gives an item a new ID when it moves between containers,
-- a moved rotten item is reported once more. Bounded, and visible in the log.
function ZBAcq.rotSweep(day)
    local p = P(); if not p then return 0 end
    local n = 0
    local ok = pcall(function()
        local seen = {}       -- fullType -> newly-rotten count
        local maxDist = {}    -- fullType -> farthest tile distance it was found at
        local seenCont = {}   -- container identity -> already swept
        local R = ZBAcq.ROT_RADIUS
        -- player inventory (distance 0)
        local containers = { { c = p:getInventory(), d = 0 } }
        -- plus every container on nearby squares: a hoard is usually NOT
        -- carried, so sweeping only the player would miss the whole point
        local sq = p:getCurrentSquare()
        local cx, cy, cz = 0, 0, 0
        if sq then
            cx, cy, cz = sq:getX(), sq:getY(), sq:getZ()
            local cell = getCell()
            for dx = -R, R do
                for dy = -R, R do
                    local s = cell:getGridSquare(cx+dx, cy+dy, cz)
                    if s then
                        local objs = s:getObjects()
                        for i = 0, objs:size() - 1 do
                            local c = objs:get(i):getContainer()
                            if c then
                                table.insert(containers,
                                    { c = c, d = math.max(math.abs(dx), math.abs(dy)) })
                            end
                        end
                    end
                end
            end
        end
        for _, entry in ipairs(containers) do
            local cont, dist = entry.c, entry.d
            -- DEDUPE BY CONTAINER IDENTITY.
            -- A 13x13 square scan can return the SAME container object many
            -- times (one object spanning tiles, or overlapping geometry), and
            -- every duplicate would re-count its rotten contents. Caught by
            -- tools/test_acq_pipeline.py: a 2-apple container reported 4.
            -- Over-counting rot silently deflates the score, which is the
            -- hardest kind of error to notice in a tuning campaign.
            if not seenCont[cont] then
                seenCont[cont] = true
                -- into bags too: food rotting in a backpack on a shelf, or in
                -- the fanny pack Tom is wearing, is still rotting
                walkItems(cont, function(it)
                    -- isRotten() exists only on Food. Calling it on anything
                    -- else throws; pcall catches it, but Kahlua still dumps a
                    -- full stack trace per call (924 of them in the first live
                    -- run). Guard the same way vanilla does at
                    -- CFarming_Interact.lua:5.
                    local rotten = false
                    if instanceof(it, "Food") then
                        pcall(function() rotten = it:isRotten() end)
                    end
                    if rotten then
                        local id = nil
                        pcall(function() id = it:getID() end)
                        -- no ID (should not happen) -> fall back to counting it,
                        -- the pre-fix behaviour, rather than silently dropping rot
                        if id == nil or not ZBAcq.rottedIds[id] then
                            if id ~= nil then ZBAcq.rottedIds[id] = true end
                            local ft = it:getFullType()
                            seen[ft] = (seen[ft] or 0) + 1
                            maxDist[ft] = math.max(maxDist[ft] or 0, dist)
                        end
                    end
                end)
            end
        end
        for ft, cnt in pairs(seen) do
            -- position + distance answer the open question "is 6 tiles enough?"
            ZBAcq.emit("rotted", ft, cnt, string.format(
                '"sweep":true,"cx":%d,"cy":%d,"cz":%d,"radius":%d,"dist":%d',
                cx, cy, cz, R, maxDist[ft] or 0))
            n = n + 1
        end
    end)
    ZBAcq.stats.rot = ZBAcq.stats.rot + n
    return n
end

-- ===================================================================
-- WATER
-- ===================================================================
-- WATER ONLY. The first version summed EVERY fluid, so filling a can with
-- petrol or bleach scored as drinking water. Units are litres: a WaterBottle
-- has Capacity = 1.0, so 1 L = the spec's "bottle-unit".
-- Tainted water counts: it is water acquired (boiling makes it safe), and
-- vanilla treats both as water (ISWashVehicle.lua:6, ISFarmingMenu.lua:80).
-- Signature verified in the 42.22.2 jar: getSpecificFluidAmount(Fluid) -> float,
-- Fluid.Water / Fluid.TaintedWater are static Fluid fields. If it still fails
-- live, latch to the fallback: Kahlua logs a stack trace per caught error, and
-- this runs every 2 s per container.
ZBAcq.specificWaterBroken = false
local function waterLitres(fc)
    -- preferred: exact water volume, correct even for a mixed container
    if not ZBAcq.specificWaterBroken then
        local ok, amt = pcall(function()
            return fc:getSpecificFluidAmount(Fluid.Water)
                 + fc:getSpecificFluidAmount(Fluid.TaintedWater)
        end)
        if ok and type(amt) == "number" then return amt, "specific" end
        ZBAcq.specificWaterBroken = true
        print("ZBACQ WARN: getSpecificFluidAmount failed, using contains() fallback")
    end
    -- fallback: vanilla's own predicate (ISWashVehicle.lua:6); whole amount
    local ok2, has = pcall(function()
        return fc:contains(Fluid.Water) or fc:contains(Fluid.TaintedWater)
    end)
    if ok2 and has then return fc:getAmount(), "contains" end
    return 0, ok2 and "none" or "error"
end

function ZBAcq.pollWater()
    local p = P(); if not p then return end
    pcall(function()
        -- ZBAcq.lastWater is {container key -> litres}, nil until seeded.
        -- Per container, and REMEMBERED while the container is away: a glass
        -- set down with 0.2 L and picked back up with 0.2 L is +0, not +0.2
        -- (live run 2026-11-27 credited the same glass twice that way).
        -- Present containers are netted together, so pouring one into
        -- another is +0. A container never seen before counts from 0:
        -- looting a full bottle is acquiring water.
        local now = {}
        local pos = {}
        local method = "none"
        -- into bags: otherwise stowing a full bottle reads as drinking it and
        -- taking it back out reads as filling it -- free water every time
        walkItems(p:getInventory(), function(it)
            local fc = nil
            pcall(function() fc = it:getFluidContainer() end)
            if fc then
                local amt, m = waterLitres(fc)
                local id = nil
                pcall(function() id = it:getID() end)
                local key
                if id ~= nil then
                    key = tostring(id)
                else
                    local ft = it:getFullType()
                    pos[ft] = (pos[ft] or 0) + 1
                    key = "n:" .. ft .. "#" .. pos[ft]
                end
                now[key] = (now[key] or 0) + amt
                if m ~= "none" then method = m end
            end
        end)
        local mem = ZBAcq.lastWater
        if mem then
            local net = 0
            for key, amt in pairs(now) do net = net + amt - (mem[key] or 0) end
            if net > 0.01 then
                -- "method" records which API path worked, so the next live run
                -- verifies getSpecificFluidAmount instead of assuming it
                ZBAcq.emit("water", "Water", net, '"method":"' .. method .. '"')
                ZBAcq.stats.water = ZBAcq.stats.water + 1
            end
        else
            mem = {}
            ZBAcq.lastWater = mem
        end
        for key, amt in pairs(now) do mem[key] = amt end
    end)
end

-- ===================================================================
-- DRIVER
-- ===================================================================
function ZBAcq.onTick()
    if not ZBAcq.running then return end
    ZBAcq.pollAction()                 -- every tick, see pollAction
    local now = getTimestampMs()
    if now < ZBAcq.nextDiffMs then return end
    ZBAcq.nextDiffMs = now + (1000.0 / ZBAcq.DIFF_HZ)

    ZBAcq.diff()
    ZBAcq.pollWater()

    local gt = getGameTime()
    if gt then
        local day = math.floor(gt:getWorldAgeHours() / 24)
        if day > ZBAcq.lastRotDay then
            ZBAcq.lastRotDay = day
            local n = ZBAcq.rotSweep(day)
            if n > 0 then
                ZBAcq.emit("rot_sweep_done", "", n, '"day":' .. day)
            end
        end
    end
end

function ZBAcq.start()
    ZBAcq.running = true
    ZBAcq.prev = nil
    ZBAcq.nextDiffMs = 0
    ZBAcq.writeFailed = false
    ZBAcq.rottedIds = {}
    ZBAcq.lastWater = nil
    ZBAcq.knownIds = {}
    ZBAcq.dead = false
    ZBAcq.life = 1
    ZBAcq.emit("session_start", "", 1)
    if ZBAcq.writeFailed then
        print("ZBACQ started but the FIRST WRITE FAILED -> " .. ZBAcq.LEDGER_FILE)
        return   -- keep running so the error count grows, but don't claim success
    end
    local p = P()
    if p then p:Say("Acquisition ledger ON") end
    print("ZBACQ started -> " .. ZBAcq.LEDGER_FILE)
end

function ZBAcq.stop()
    ZBAcq.running = false
    ZBAcq.emit("session_end", "", 1)
    local p = P()
    if p then
        p:Say(string.format("Ledger OFF: %d acq, %d rem, %d water, %d rot, %d write errors",
            ZBAcq.stats.acquired, ZBAcq.stats.lost,
            ZBAcq.stats.water, ZBAcq.stats.rot, ZBAcq.stats.writeErrors))
    end
end

function ZBAcq.onFillMenu(playerIdx, context, worldobjects, test)
    if test then return true end
    local p = getSpecificPlayer(playerIdx); if not p then return end
    local root = context:addOption("ZOMBIE Acquisition", nil, nil)
    local sub = ISContextMenu:getNew(context)
    context:addSubMenu(root, sub)
    sub:addOption(ZBAcq.running and "STOP ledger" or "START ledger", p,
        function() if ZBAcq.running then ZBAcq.stop() else ZBAcq.start() end end)
    sub:addOption("Force rot sweep now", p, function()
        local n = ZBAcq.rotSweep(-1)
        p:Say("rot sweep: " .. n .. " item types rotten")
    end)
    sub:addOption("Stats", p, function()
        p:Say(string.format("%d acq / %d rem / %d water / %d rot / %d WRITE ERR",
            ZBAcq.stats.acquired, ZBAcq.stats.lost,
            ZBAcq.stats.water, ZBAcq.stats.rot, ZBAcq.stats.writeErrors))
    end)
end

Events.OnItemFound.Add(ZBAcq.onItemFound)
Events.OnTick.Add(ZBAcq.onTick)
-- signatures from vanilla: ChallengeData.lua:34 (playerNum, playerObj), :38 (playerObj)
Events.OnPlayerDeath.Add(ZBAcq.onDeath)
Events.OnCreatePlayer.Add(ZBAcq.onCreatePlayer)
Events.OnFillWorldObjectContextMenu.Add(ZBAcq.onFillMenu)
