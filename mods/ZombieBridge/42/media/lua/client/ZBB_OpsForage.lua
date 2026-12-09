-- ===================================================================
-- ZOMBIE Bridge -- FORAGE op (#24, task 2.4c). Its own file and its own
-- test (tools/test_op_forage.py) so the routine is proven on its own.
--
-- How the game lays it out (PZwiki "Foraging", 42.18; checked against the
-- 42.22.2 Lua):
--   * Search Mode (the END key) is ISSearchManager:toggleSearchMode(true)
--     (client/Foraging/ISSearchManager.lua:1416). With it on, the manager
--     spawns forage icons around Tom and SPOTS one (spotIcon, :640) once he
--     has stood within its view distance for a moment; foraging XP comes then.
--   * Picking a spotted icon up is ISForageIcon:doForage
--     (client/Foraging/ISForageIcon.lua:9): walkAdj to its square, then
--     ISForageAction:new(character, iconID, itemDataList, targetContainer,
--     itemType). In MP the server's forageServer.onPickup gives the item.
--   * Running or sprinting turns Search Mode off by itself
--     (ISSearchManager:checkShouldDisable): walk while foraging.
--
-- The op mirrors doForage line for line with ONE change: walkAdj is called
-- with keepActions = true (doForage passes nil, which clears the queue --
-- see the RULE in ZBB_Ops.lua).
--
--   forage {radius?}     search mode on; pick up the nearest SPOTTED icon
--                        within radius (default 10). None spotted yet ->
--                        failed "nothing_spotted" (search mode stays on, so
--                        the agent walks a few tiles and asks again).
-- ===================================================================
ZBB = ZBB or {}
ZBB.Cmd = ZBB.Cmd or {}
ZBB.Cmd.IMPL = ZBB.Cmd.IMPL or {}
ZBB.Cmd.PENDING = ZBB.Cmd.PENDING or {}
ZBB.Forage = ZBB.Forage or {}
local F, IMPL = ZBB.Forage, ZBB.Cmd.IMPL

ZBB.Cmd.PENDING.forage = nil
F.RADIUS = 10                    -- PZwiki: the search radius tops out at 10 (15 with bonuses)

--- The local player's search manager (one per player).
function F.manager(p)
    if not ISSearchManager or not ISSearchManager.getManager then return nil end
    return ISSearchManager.getManager(p)
end

--- Turn Search Mode on (what the END key does). Returns the manager.
function F.searchOn(p)
    local m = F.manager(p)
    if m and not m.isSearchMode then m:toggleSearchMode(true) end
    return m
end

--- Spotted icons (seen and visible, as doForage requires) within r, nearest first.
function F.spotted(p, m, r)
    local out = {}
    if not m or not m.forageIcons then return out end
    local px, py = p:getX(), p:getY()
    for id, icon in pairs(m.forageIcons) do
        -- forage icons only (world-item and stash icons share the table but
        -- have no doForage); itemList is filled once the icon is seen
        if icon.doForage and icon.itemList and icon:getIsSeen() and icon:getAlpha() > 0
            and (icon.zCoord or 0) == math.floor(p:getZ()) then
            local d = math.sqrt((icon.xCoord + 0.5 - px) ^ 2 + (icon.yCoord + 0.5 - py) ^ 2)
            if d <= r then table.insert(out, { icon = icon, id = id, d = d }) end
        end
    end
    table.sort(out, function(a, b) return a.d < b.d end)
    return out
end

--- Why the game would not turn Search Mode on: the checks of
--- ISSearchManager:checkShouldDisable / doDisableCheck, named one by one.
function F.whyOff(p, m)
    if getCore and getCore():isTutorial() then return "tutorial" end
    if p:getVehicle() then return "in_vehicle" end
    local st = p:getStats()
    if st and st:getNumVeryCloseZombies() > 0 then return "zombie_very_close" end
    if st and st:getNumVisibleZombies() >= 3 and st:getNumChasingZombies() >= 3 then return "chased_by_3" end
    if p:isRunning() or p:isSprinting() then return "running" end
    if m.searchMode and m.searchMode.isOverrideSearchManager and m.searchMode:isOverrideSearchManager(m.player) then
        return "overridden"
    end
    if isClient() and SafeHouse and m.square and not SafeHouse.isSafehouseAllowLoot(m.square, p) then
        return "safehouse"
    end
    return "unknown"
end

--- One console line on why nothing is spotted (live probes read console.txt).
function F.diag(p, m)
    pcall(function()
        local all, fi, seen, near = 0, 0, 0, 999
        for _, icon in pairs(m.forageIcons or {}) do
            all = all + 1
            if icon.doForage then
                fi = fi + 1
                if icon:getIsSeen() then seen = seen + 1 end
                local d = math.sqrt((icon.xCoord - p:getX()) ^ 2 + (icon.yCoord - p:getY()) ^ 2)
                if d < near then near = d end
            end
        end
        print(string.format("ZBB forage: zone %s icons %d forage %d seen %d nearest %.1f queue %s active r %s at %d,%d",
            tostring(m.currentZoneName), all, fi, seen, near, tostring(m.iconQueue), tostring(m.activeIconRadius),
            math.floor(p:getX()), math.floor(p:getY())))
    end)
end

IMPL.forage = function(p, a)
    local m = F.searchOn(p)
    if not m then return nil, "failed", "no_search_manager" end
    if not m.isSearchMode then
        local ok, why = pcall(F.whyOff, p, m)
        return nil, "failed", "search_mode_off:" .. (ok and why or "unknown")
    end
    local found = F.spotted(p, m, a.radius or F.RADIUS)
    if #found == 0 then
        F.diag(p, m)
        return nil, "failed", "nothing_spotted"
    end
    local icon = found[1].icon
    local sq = getCell():getGridSquare(icon.xCoord, icon.yCoord, icon.zCoord)
    if not sq then return nil, "failed", "square_not_loaded" end
    local inv = p:getInventory()
    if not inv:isItemAllowed(icon.itemObj) then return nil, "failed", "not_allowed_in_inventory" end
    local iconID = icon.iconID
    local itemType = icon.itemType
    return { queued = ZBB.Cmd.newActionsFrom(p, function()
        if not luautils.walkAdj(p, sq, true) then error("unreachable") end
        local itemDataList = {}
        for i = 0, icon.itemList:size() - 1 do
            local item = icon.itemList:get(i)
            local data = { type = item:getFullType() }
            if instanceof(item, "Food") then
                data.poisonPower = item:getPoisonPower()
                data.poisonDetectionLevel = item:getPoisonDetectionLevel()
            end
            table.insert(itemDataList, data)
        end
        ISTimedActionQueue.add(ISForageAction:new(p, iconID, itemDataList, inv, itemType))
    end), primary = "ISForageAction",
    -- perform() removes the icon (client side); the item itself comes from the server
    verify = function() return m.forageIcons[iconID] == nil end }
end
