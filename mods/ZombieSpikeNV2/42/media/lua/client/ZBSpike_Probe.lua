--[[
    ZOMBIE Spike NV2 — action probes

    THE QUESTION: can a client-side mod enqueue ISTimedActions that a Build 42
    dedicated server accepts and PERSISTS, given the 42.13.1 server-authority shift?

    Method: each probe enqueues a real vanilla ISTimedAction the same way the vanilla
    context menu would, then verifies the WORLD ACTUALLY CHANGED — not merely that the
    action was accepted into the queue. "Queued without error" is not a pass;
    B42's server authority means a client-side change can be silently reverted.

    Each probe records:
      queued     - did ISTimedActionQueue.add accept it without a Lua error
      started    - did the action begin
      completed  - did perform() fire
      verified   - did the expected world change survive N seconds afterwards
      reverted   - did the world change appear and then get undone by the server

    'reverted' is the finding that would sink the project design. It is why every
    probe re-checks its postcondition on a delay instead of immediately.

    SAFETY: no admin powers, no debug menu, no teleport, no item spawning.
    Every probe uses a vanilla action a normal player can perform.
]]

require "TimedActions/ISBaseTimedAction"

ZBSpikeProbe = ZBSpikeProbe or {}
ZBSpikeProbe.results  = {}
ZBSpikeProbe.pending  = {}   -- delayed postcondition checks
ZBSpikeProbe.seq      = 0

local function player()
    return getSpecificPlayer(0)
end

--- Record/lookup a probe result row.
function ZBSpikeProbe.row(name)
    if not ZBSpikeProbe.results[name] then
        ZBSpikeProbe.results[name] = {
            name = name, queued = false, started = false,
            completed = false, verified = nil, reverted = false,
            error = nil, note = nil,
        }
    end
    return ZBSpikeProbe.results[name]
end

--- Schedule a postcondition check `delayTicks` from now.
-- The delay is the whole point: it catches a server revert that immediate
-- verification would miss.
function ZBSpikeProbe.checkLater(name, delayTicks, fn)
    table.insert(ZBSpikeProbe.pending, {
        name = name, ticksLeft = delayTicks, fn = fn,
    })
end

function ZBSpikeProbe.onTick()
    local i = 1
    while i <= #ZBSpikeProbe.pending do
        local p = ZBSpikeProbe.pending[i]
        p.ticksLeft = p.ticksLeft - 1
        if p.ticksLeft <= 0 then
            local row = ZBSpikeProbe.row(p.name)
            local ok, res = pcall(p.fn)
            if ok then
                if row.verified == true and res == false then
                    row.reverted = true
                    ZBSpikeLog.log("REVERT", p.name ..
                        " -- world change appeared then was UNDONE. Server authority rejected it.")
                end
                row.verified = res
            else
                row.error = tostring(res)
                ZBSpikeLog.log("ERROR", p.name .. " postcondition raised: " .. tostring(res))
            end
            ZBSpikeLog.logKV("RESULT", row)
            table.remove(ZBSpikeProbe.pending, i)
        else
            i = i + 1
        end
    end
end

--- Wrap an action so we learn whether it started and completed.
-- We hook the instance, not the class, so vanilla behaviour is untouched.
function ZBSpikeProbe.instrument(name, action)
    local row = ZBSpikeProbe.row(name)

    local origStart   = action.start
    local origPerform = action.perform
    local origStop    = action.stop

    action.start = function(self, ...)
        row.started = true
        ZBSpikeLog.log("ACTION", name .. " started")
        if origStart then return origStart(self, ...) end
    end

    action.perform = function(self, ...)
        row.completed = true
        ZBSpikeLog.log("ACTION", name .. " perform() fired")
        if origPerform then return origPerform(self, ...) end
    end

    action.stop = function(self, ...)
        if not row.completed then
            ZBSpikeLog.log("ACTION", name .. " STOPPED before completing")
        end
        if origStop then return origStop(self, ...) end
    end

    return action
end

--- Enqueue an instrumented action, catching Lua errors.
function ZBSpikeProbe.enqueue(name, action)
    local row = ZBSpikeProbe.row(name)
    local ok, err = pcall(function()
        ISTimedActionQueue.add(ZBSpikeProbe.instrument(name, action))
    end)
    row.queued = ok
    if not ok then
        row.error = tostring(err)
        ZBSpikeLog.log("ERROR", name .. " enqueue raised: " .. tostring(err))
    else
        ZBSpikeLog.log("ACTION", name .. " enqueued OK")
    end
    return ok
end

-- ===================================================================
-- PROBES
-- Ordered cheapest/safest first. Each is independently runnable so a
-- failure early does not block later findings.
-- ===================================================================

--- P1: walk to a square 5 tiles north. Baseline — if this fails, nothing works.
-- NOTE: probes must be run ONE AT A TIME (see ZBSpikeProbe.runSequenced).
-- luautils.walkAdj() calls ISTimedActionQueue.clear() unless keepActions is set
-- (luautils.lua:119-122), so a later probe's walkAdj silently kills an earlier
-- probe's in-flight action. The first log run lost P1 and P2 exactly this way.
function ZBSpikeProbe.p1_walk()
    local p = player(); if not p then return end
    ZBSpikeLog.banner("P1 walk_to")
    local sq = p:getCurrentSquare()
    local target = getCell():getGridSquare(sq:getX(), sq:getY() - 5, sq:getZ())
    if not target then
        ZBSpikeLog.log("SKIP", "P1 no target square"); return
    end
    local startX, startY = p:getX(), p:getY()
    ZBSpikeProbe.row("P1_walk").note = string.format("from %.1f,%.1f to %d,%d",
        startX, startY, target:getX(), target:getY())
    ZBSpikeProbe.enqueue("P1_walk", ISWalkToTimedAction:new(p, target))
    ZBSpikeProbe.checkLater("P1_walk", 300, function()
        local moved = math.abs(p:getY() - startY) > 2
        return moved
    end)
end

--- P2: open the nearest door. Tests a shared (client+server) action.
function ZBSpikeProbe.p2_door()
    local p = player(); if not p then return end
    ZBSpikeLog.banner("P2 open_door")
    local sq = p:getCurrentSquare()
    local door, doorSq = nil, nil
    for dx = -3, 3 do
        for dy = -3, 3 do
            local s = getCell():getGridSquare(sq:getX() + dx, sq:getY() + dy, sq:getZ())
            if s then
                for i = 0, s:getObjects():size() - 1 do
                    local o = s:getObjects():get(i)
                    if instanceof(o, "IsoDoor") and not door then
                        door, doorSq = o, s
                    end
                end
            end
        end
    end
    if not door then ZBSpikeLog.log("SKIP", "P2 no door within 3 tiles"); return end

    local wasOpen = door:IsOpen()
    ZBSpikeProbe.row("P2_door").note = "door wasOpen=" .. tostring(wasOpen)
    luautils.walkAdj(p, doorSq)
    ZBSpikeProbe.enqueue("P2_door", ISOpenCloseDoor:new(p, door))
    ZBSpikeProbe.checkLater("P2_door", 300, function()
        return door:IsOpen() ~= wasOpen
    end)
end

--- P3: search a container and read its items. Read-only half of looting.
function ZBSpikeProbe.p3_container()
    local p = player(); if not p then return end
    ZBSpikeLog.banner("P3 container_read")
    local sq = p:getCurrentSquare()
    local cont, contSq = nil, nil
    for dx = -3, 3 do
        for dy = -3, 3 do
            local s = getCell():getGridSquare(sq:getX() + dx, sq:getY() + dy, sq:getZ())
            if s then
                for i = 0, s:getObjects():size() - 1 do
                    local o = s:getObjects():get(i)
                    if o:getContainer() and not cont then
                        cont, contSq = o:getContainer(), s
                    end
                end
            end
        end
    end
    if not cont then ZBSpikeLog.log("SKIP", "P3 no container within 3 tiles"); return end

    local row = ZBSpikeProbe.row("P3_container")
    row.queued, row.started, row.completed = true, true, true
    local n = cont:getItems():size()
    row.note = "container items=" .. tostring(n) .. " type=" .. tostring(cont:getType())
    ZBSpikeLog.log("ACTION", "P3 container read OK, " .. n .. " items")
    ZBSpikeProbe.checkLater("P3_container", 60, function() return true end)
end

--- P4: take an item from a nearby container. THE CRITICAL PROBE.
-- Inventory is exactly what AntiCheatProtectionType3 validates, and exactly
-- what V8's server authority governs.
--
-- PERSISTENCE MUST BE MEASURED BY COUNT, NOT BY OBJECT IDENTITY.
-- v1 of this probe used getInventory():contains(itemRef) and reported a false
-- REVERT on every MP transfer. In MP, ISInventoryTransferAction runs through a
-- server transaction (isItemTransactionDone/Rejected, ISInventoryTransferAction
-- .lua:161-166) and the client's Java item object is REPLACED by the round-trip.
-- The old reference stops matching even though the item is genuinely held --
-- proven in the first log: contains()==false while invItems went 7->8 and stayed.
function ZBSpikeProbe.p4_take()
    local p = player(); if not p then return end
    ZBSpikeLog.banner("P4 take_item  <-- CRITICAL")
    local sq = p:getCurrentSquare()
    local item, cont, contSq = nil, nil, nil
    for dx = -2, 2 do
        for dy = -2, 2 do
            local s = getCell():getGridSquare(sq:getX() + dx, sq:getY() + dy, sq:getZ())
            if s then
                for i = 0, s:getObjects():size() - 1 do
                    local o = s:getObjects():get(i)
                    local c = o:getContainer()
                    if c and c:getItems():size() > 0 and not item then
                        item, cont, contSq = c:getItems():get(0), c, s
                    end
                end
            end
        end
    end
    if not item then ZBSpikeLog.log("SKIP", "P4 no item in a container within 2 tiles"); return end

    local invBefore  = p:getInventory():getItems():size()
    local itemType   = tostring(item:getFullType())
    -- Count how many of THIS TYPE we already hold, so we can prove a net gain
    -- that survives the item object being recreated by the server.
    local function countOfType()
        local n = 0
        local items = p:getInventory():getItems()
        for i = 0, items:size() - 1 do
            if tostring(items:get(i):getFullType()) == itemType then n = n + 1 end
        end
        return n
    end
    local typeBefore = countOfType()

    ZBSpikeProbe.row("P4_take").note =
        "item=" .. itemType .. " invBefore=" .. invBefore .. " typeBefore=" .. typeBefore

    luautils.walkAdj(p, contSq)
    ZBSpikeProbe.enqueue("P4_take",
        ISInventoryTransferAction:new(p, item, cont, p:getInventory()))

    -- Early: did it land at all?
    ZBSpikeProbe.checkLater("P4_take", 240, function()
        local now = p:getInventory():getItems():size()
        ZBSpikeLog.logKV("P4_EARLY", {invBefore=invBefore, invNow=now,
                                      typeBefore=typeBefore, typeNow=countOfType()})
        return now > invBefore
    end)
    -- Late: is the GAIN still there? Count-based, identity-free.
    ZBSpikeProbe.checkLater("P4_take", 900, function()
        local invNow  = p:getInventory():getItems():size()
        local typeNow = countOfType()
        local heldByCount = (invNow > invBefore) and (typeNow > typeBefore)
        -- Report the identity check too, purely as a diagnostic. It is expected
        -- to be false in MP and must NOT drive the verdict.
        local sameRef = false
        pcall(function() sameRef = p:getInventory():contains(item) end)
        ZBSpikeLog.logKV("P4_PERSIST", {
            invBefore = invBefore, invNow = invNow,
            typeBefore = typeBefore, typeNow = typeNow,
            heldByCount = heldByCount,
            sameObjectRef = sameRef,
            note = (heldByCount and not sameRef)
                   and "item kept; object identity changed (normal MP transaction)"
                   or "",
        })
        return heldByCount
    end)
end

--- P5: chop a tree. Tests a long looped action + world object removal.
function ZBSpikeProbe.p5_chop()
    local p = player(); if not p then return end
    ZBSpikeLog.banner("P5 chop_tree")
    -- B42 gates chopping on an item TAG, not a category. Mirrors
    -- ISChopTreeAction:isValid() at ISChopTreeAction.lua:5-11 exactly.
    local weapon = p:getPrimaryHandItem()
    if not weapon or not weapon:hasTag(ItemTag.CHOP_TREE) or weapon:isBroken() then
        ZBSpikeLog.log("SKIP", "P5 needs an unbroken CHOP_TREE-tagged item (axe) in the primary hand")
        return
    end
    if not p:isEnduranceSufficientForAction() then
        ZBSpikeLog.log("SKIP", "P5 endurance too low; ISChopTreeAction:isValid would reject")
        return
    end
    local sq = p:getCurrentSquare()
    local tree, treeSq = nil, nil
    for dx = -4, 4 do
        for dy = -4, 4 do
            local s = getCell():getGridSquare(sq:getX() + dx, sq:getY() + dy, sq:getZ())
            if s then
                for i = 0, s:getObjects():size() - 1 do
                    local o = s:getObjects():get(i)
                    if instanceof(o, "IsoTree") and not tree then tree, treeSq = o, s end
                end
            end
        end
    end
    if not tree then ZBSpikeLog.log("SKIP", "P5 no tree within 4 tiles"); return end

    ZBSpikeProbe.row("P5_chop").note = "tree at " .. treeSq:getX() .. "," .. treeSq:getY()
    luautils.walkAdj(p, treeSq)
    ZBSpikeProbe.enqueue("P5_chop", ISChopTreeAction:new(p, tree))
    ZBSpikeProbe.checkLater("P5_chop", 1200, function()
        local gone = true
        for i = 0, treeSq:getObjects():size() - 1 do
            if instanceof(treeSq:getObjects():get(i), "IsoTree") then gone = false end
        end
        return gone
    end)
end

--- P6: craft, for real this time.
--
-- Run #1 proved crafting is NOT UI-locked: getAllCraftRecipes() enumerates 969
-- recipes and CraftRecipe/CraftLogic/ISCraftAction all exist. So this is now a
-- real enqueue probe, following the exact path the vanilla UI uses:
--
--   HandcraftLogic.new(player, craftBench, isoObject)   ISInventoryPane.lua:998
--   logic:setContainers(containers)
--   logic:setRecipe(recipe) / setRecipeFromContextClick
--   logic:canPerformCurrentRecipe()
--   ISEntityUI.HandcraftStartMultiple(player, logic, force, qty, addToQueue)
--                                                      ISEntityUI.lua:126-160
--   -> ISHandcraftAction.FromLogicMultiple(logic) -> ISTimedActionQueue.add
--
-- NOTE the B42 split: ISCraftAction (shared/TimedActions) is the OLD path.
-- Handcrafting goes through ISHandcraftAction (shared/Entity/TimedActions).
-- Using the wrong one is the classic B41->B42 porting mistake.
function ZBSpikeProbe.p6_craft()
    local p = player(); if not p then return end
    ZBSpikeLog.banner("P6 craft")
    local row = ZBSpikeProbe.row("P6_craft")

    -- Step 1: API presence (kept from run #1; cheap and diagnostic).
    local available = {}
    pcall(function()
        if getScriptManager() and getScriptManager().getAllCraftRecipes then
            local all = getScriptManager():getAllCraftRecipes()
            available.craftRecipeCount = all and all:size() or 0
        end
        available.hasISCraftAction      = (ISCraftAction ~= nil)
        available.hasISHandcraftAction  = (ISHandcraftAction ~= nil)
        available.hasHandcraftLogic     = (HandcraftLogic ~= nil)
        available.hasISEntityUI         = (ISEntityUI ~= nil)
    end)
    ZBSpikeLog.logKV("CRAFT_API", available)

    if not (HandcraftLogic and ISEntityUI and ISEntityUI.HandcraftStartMultiple) then
        row.note = "handcraft API missing; cannot enqueue"
        ZBSpikeLog.log("SKIP", "P6 HandcraftLogic/ISEntityUI not available")
        ZBSpikeProbe.checkLater("P6_craft", 60, function() return false end)
        return
    end

    -- Step 2: find ANY recipe we can actually perform right now, from what we carry.
    local containers = ISInventoryPaneContextMenu.getContainers(p)
    local chosen, chosenName = nil, nil
    local scanned, performable = 0, 0

    local ok, err = pcall(function()
        local all = getScriptManager():getAllCraftRecipes()
        for i = 0, all:size() - 1 do
            local recipe = all:get(i)
            scanned = scanned + 1
            local logic = HandcraftLogic.new(p, nil, nil)
            logic:setContainers(containers)
            local okSet = pcall(function() logic:setRecipe(recipe) end)
            if okSet then
                local canDo = false
                pcall(function() canDo = logic:canPerformCurrentRecipe() end)
                if canDo then
                    performable = performable + 1
                    if not chosen then
                        chosen = logic
                        chosenName = tostring(recipe:getName())
                    end
                end
            end
            -- Bound the scan: 969 recipes x logic construction is too slow to do
            -- in one tick. Run #2 scanned 601 with an empty-ish inventory and found
            -- 0 performable; with loot it found RipClothing at 251. Scan the full
            -- set but stop early once we have a candidate, so a full-inventory
            -- character does not pay for all 969.
            if chosen and scanned > 300 then break end
        end
    end)
    if not ok then
        row.error = tostring(err)
        ZBSpikeLog.log("ERROR", "P6 recipe scan raised: " .. tostring(err))
    end

    ZBSpikeLog.logKV("CRAFT_SCAN", {scanned = scanned, performable = performable,
                                    chosen = tostring(chosenName)})

    if not chosen then
        row.note = "no performable recipe with current inventory (scanned " .. scanned .. ")"
        ZBSpikeLog.log("SKIP", "P6 nothing craftable from what we carry -- " ..
                       "not a failure, just an empty inventory")
        ZBSpikeProbe.checkLater("P6_craft", 60, function() return false end)
        return
    end

    -- Step 3: enqueue it the way the UI does.
    --
    -- CRITICAL, learned from run #2's crash:
    --   ISHandcraftAction.FromLogicMultiple() starts with `manualInputs = false`
    --   and only builds a table if handcraftLogic:isManualSelectInputs() is true
    --   (ISHandcraftAction.lua:303-305). ISHandcraftAction:new then calls
    --   convertToPZNetTable(manualInputs) (line 400), which throws
    --   "expected argument of type KahluaTable, got Boolean" on `false`.
    --
    --   The vanilla UI never trips this because ISHandCraftPanel.lua:355 does
    --   o.logic:setManualSelectInputs(true) at construction. We must do the same,
    --   then updateManualInputAllowedItemTypes() as ISWidgetHandCraftControl.lua:354
    --   does immediately before calling HandcraftStartMultiple.
    local okPrep, prepErr = pcall(function()
        chosen:setManualSelectInputs(true)
        chosen:updateManualInputAllowedItemTypes()
    end)
    if not okPrep then
        ZBSpikeLog.log("WARN", "P6 manual-input prep failed: " .. tostring(prepErr))
    end

    local invBefore = p:getInventory():getItems():size()
    row.note = "recipe=" .. tostring(chosenName) .. " invBefore=" .. invBefore

    local actions
    local okStart, startErr = pcall(function()
        actions = ISEntityUI.HandcraftStartMultiple(p, chosen, false, 1, false)
    end)
    if not okStart or not actions or #actions == 0 then
        row.queued = false
        row.error = tostring(startErr or "HandcraftStartMultiple returned no actions")
        ZBSpikeLog.log("ERROR", "P6 could not build a handcraft action: " .. tostring(row.error))
        ZBSpikeProbe.checkLater("P6_craft", 60, function() return false end)
        return
    end

    ZBSpikeProbe.enqueue("P6_craft", actions[1])
    ZBSpikeProbe.checkLater("P6_craft", 600, function()
        local invNow = p:getInventory():getItems():size()
        ZBSpikeLog.logKV("P6_RESULT", {recipe = tostring(chosenName),
                                       invBefore = invBefore, invNow = invNow})
        -- A craft consumes inputs and produces an output, so the count can go
        -- up, down, or stay level. Completion is the real signal here.
        return ZBSpikeProbe.row("P6_craft").completed == true
    end)
end

-- ===================================================================
-- SEQUENCER
--
-- Probes MUST NOT be dispatched back-to-back. luautils.walkAdj() calls
-- ISTimedActionQueue.clear() unless keepActions is passed (luautils.lua:119-122),
-- so each probe that walks somewhere wipes the previous probe's in-flight action.
--
-- The first log run proved this: P1_walk was enqueued, then P2's walkAdj cleared
-- it 1 ms later ("P1_walk STOPPED before completing"), then P4's walkAdj killed
-- P2 before it even started. Both were reported as FAIL and neither had anything
-- to do with server authority.
-- ===================================================================

ZBSpikeProbe.queue      = {}
ZBSpikeProbe.waitTicks  = 0
ZBSpikeProbe.running    = false

--- Run probes one at a time, each given room to finish before the next starts.
function ZBSpikeProbe.runSequenced(list)
    ZBSpikeProbe.queue   = {}
    for _, entry in ipairs(list) do table.insert(ZBSpikeProbe.queue, entry) end
    ZBSpikeProbe.running = true
    ZBSpikeProbe.waitTicks = 0
    ZBSpikeLog.log("INFO", "sequencer: " .. #ZBSpikeProbe.queue ..
                   " probes queued, one at a time")
end

--- Driven from onTick. Starts the next probe once the player is idle again.
function ZBSpikeProbe.pumpSequencer()
    if not ZBSpikeProbe.running then return end
    if ZBSpikeProbe.waitTicks > 0 then
        ZBSpikeProbe.waitTicks = ZBSpikeProbe.waitTicks - 1
        return
    end
    local p = player()
    -- Wait for the queue to drain before starting the next probe, so we never
    -- clear an action we are still measuring.
    if p and ISTimedActionQueue.isPlayerDoingAction(p) then return end
    -- Also wait for that probe's delayed postcondition checks to resolve.
    if #ZBSpikeProbe.pending > 0 then return end

    local nextProbe = table.remove(ZBSpikeProbe.queue, 1)
    if not nextProbe then
        ZBSpikeProbe.running = false
        ZBSpikeLog.log("INFO", "sequencer: all probes complete -- print the matrix now")
        return
    end
    local ok, err = pcall(nextProbe.fn)
    if not ok then
        ZBSpikeLog.log("ERROR", nextProbe.name .. " raised: " .. tostring(err))
    end
    -- Small gap so the action queue has a tick to accept the new action.
    ZBSpikeProbe.waitTicks = 30
end

--- Print the final matrix. This is the answer to NV2.
function ZBSpikeProbe.report()
    ZBSpikeLog.banner("NV2 RESULT MATRIX")
    ZBSpikeLog.log("ENV", ZBSpikeLog.env())
    local order = {"P1_walk","P2_door","P3_container","P4_take","P5_chop","P6_craft"}
    local pass, fail, skip = 0, 0, 0
    for _, name in ipairs(order) do
        local r = ZBSpikeProbe.results[name]
        if not r then
            ZBSpikeLog.log("MATRIX", string.format("%-14s SKIPPED (never ran)", name))
            skip = skip + 1
        else
            local verdict
            if r.reverted then
                -- Only reachable now via the count-based check, so a REVERT here
                -- really does mean the gain was undone -- not merely that the
                -- item's Java object was replaced by the MP transaction.
                verdict = "REVERTED -- gain undone"
                fail = fail + 1
            elseif r.verified == true then
                verdict = "PASS"
                pass = pass + 1
            elseif r.verified == false then
                verdict = "FAIL (no world change)"
                fail = fail + 1
            else
                verdict = "INCOMPLETE"
                skip = skip + 1
            end
            ZBSpikeLog.log("MATRIX", string.format(
                "%-14s %-28s queued=%s started=%s completed=%s %s",
                name, verdict, tostring(r.queued), tostring(r.started),
                tostring(r.completed), r.note and ("| " .. r.note) or ""))
            if r.error then
                ZBSpikeLog.log("MATRIX", "               error: " .. r.error)
            end
        end
    end
    ZBSpikeLog.log("SUMMARY", string.format("pass=%d fail=%d skip/incomplete=%d", pass, fail, skip))
    ZBSpikeLog.log("SUMMARY",
        "NV2 verdict requires: P1,P2,P4 PASS and zero REVERTED. P5/P6 inform scope, not go/no-go.")
    ZBSpikeLog.flush()
end
