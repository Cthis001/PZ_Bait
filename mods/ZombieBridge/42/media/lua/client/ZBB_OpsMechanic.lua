-- ===================================================================
-- ZOMBIE Bridge -- MECHANIC op (#64, task 2.4e). Own file, own test
-- (tools/test_op_mechanic.py).
--
-- SCOPE_TRIM_v3 cut driving (enter_vehicle, drive_to, repair_vehicle stay
-- out of scope). This brings back only the Mechanics work a survivor does
-- standing at a car: take parts off, put parts on.
--
-- How the game lays it out (PZwiki "Mechanics", 42.18; checked 42.22.2):
--   * E at the hood opens the mechanics window (ISVehicleMechanics). Its
--     part menu (ISVehicleMechanics:doPartContextMenu) offers Uninstall when
--     the part has an item and a "uninstall" table, greyed out unless
--     BaseVehicle:canUninstallPart(player, part) (tools, skill, recipe
--     magazine); Install lists carried items of part:getItemType().
--   * The options call ISVehiclePartMenu.onUninstallPart(player, part) and
--     onInstallPart(player, part, item)
--     (client/Vehicles/ISUI/ISVehiclePartMenu.lua:163, :201): fetch the tools,
--     ISPathFindAction:pathToVehicleArea, equip, open the hood if needed, then
--     ISUninstallVehiclePart / ISInstallVehiclePart.
--   * Tools: screwdriver for small parts (battery, radio, windows), wrench
--     for big ones (hood, doors, trunk lid), jack + lug wrench for tires.
--     XP comes from success or failure; the same part on the same car gives
--     XP once every 24 in-game hours.
--
--   mechanic {x, y, z?, part, act = "uninstall" | "install", item?}
--     x, y = any square of the car; part = the part id ("Battery",
--     "TireFrontLeft", "GasTank", "Radio" ...); item = what to install
--     (default: the first carried item the part accepts).
-- ===================================================================
ZBB = ZBB or {}
ZBB.Cmd = ZBB.Cmd or {}
ZBB.Cmd.IMPL = ZBB.Cmd.IMPL or {}
ZBB.Mechanic = ZBB.Mechanic or {}
local M, IMPL = ZBB.Mechanic, ZBB.Cmd.IMPL

if ZBB.Cmd.OPS then
    ZBB.Cmd.OPS.mechanic = {
        x = { kind = "int", req = true, a = 0, b = 100000 }, y = { kind = "int", req = true, a = 0, b = 100000 },
        z = { kind = "int", req = false, a = 0, b = 7 },
        part = { kind = "str", req = true, a = 32, b = "^[%w_]+$" },
        act = { kind = "enum", req = true, a = { uninstall = 1, install = 1 } },
        item = { kind = "str", req = false, a = 64, b = "^[%w_]+%.[%w_%-]+$" } }
end

M.FIND_R = 3                     -- the car is the one covering x,y or the nearest within this

--- The vehicle covering (x, y, z), else the nearest one within FIND_R.
function M.vehicleAt(x, y, z)
    local cell = getCell()
    local sq = cell:getGridSquare(x, y, z)
    if sq and sq:getVehicleContainer() then return sq:getVehicleContainer() end
    local best, bd = nil, 1e9
    for dx = -M.FIND_R, M.FIND_R do
        for dy = -M.FIND_R, M.FIND_R do
            local s = cell:getGridSquare(x + dx, y + dy, z)
            local v = s and s:getVehicleContainer()
            if v then
                local d = dx * dx + dy * dy
                if d < bd then best, bd = v, d end
            end
        end
    end
    return best
end

--- The first carried item this part accepts (part:getItemType(), as the Install submenu lists).
function M.installable(p, part, want)
    local types = part:getItemType()
    if not types then return nil end
    for i = 0, types:size() - 1 do
        local t = types:get(i)
        if not want or want == t then
            local it = ZBB.Ops.findCarried(p, t)
            if it then return it end
        end
    end
    return nil
end

--- Which of Vehicles.UninstallTest.Default's / InstallTest's checks fails,
-- named (server/Vehicles/Vehicles.lua:932, 42.22.2). Seats and most body
-- parts need the "Basic Mechanics" recipe (the auto manual); a battery only a
-- screwdriver; a tyre a jack and a lug wrench.
function M.whyNot(p, v, part, which)
    local ok, why = pcall(function()
        local kv = part:getTable(which)
        if not kv then return "no_" .. which .. "_table" end
        if not VehicleUtils then return "unknown" end
        if kv.professions and not VehicleUtils.testProfession(p, kv.professions) then return "needs_profession" end
        if kv.recipes and not VehicleUtils.testRecipes(p, kv.recipes) then return "needs_recipe:" .. tostring(kv.recipes) end
        if kv.traits and not VehicleUtils.testTraits(p, kv.traits) then return "needs_trait" end
        local typeToItem, tagToItem = VehicleUtils.getItems(p:getPlayerNum())
        if kv.items and not VehicleUtils.testItems(p, kv.items, typeToItem, tagToItem) then return "missing_tools" end
        if which == "uninstall" and kv.requireEmpty and part:getItemContainer() and not part:getItemContainer():isEmpty() then
            return "part_not_empty"
        end
        if which == "uninstall" and kv.requireUninstalled then
            local other = v:getPartById(kv.requireUninstalled)
            if other and other:getInventoryItem() then return "remove_first:" .. kv.requireUninstalled end
        end
        if VehicleUtils.RequiredKeyNotFound and VehicleUtils.RequiredKeyNotFound(part, p) then return "locked_needs_key" end
        if v:isEngineStarted() or v:isEngineRunning() then return "engine_running" end
        return "unknown"
    end)
    return ok and why or "unknown"
end

IMPL.mechanic = function(p, a)
    local v = M.vehicleAt(a.x, a.y, a.z or 0)
    if not v then return nil, "failed", "no_vehicle_there" end
    local part = v:getPartById(a.part)
    if not part then return nil, "failed", "no_part:" .. a.part end
    local q
    if a.act == "uninstall" then
        if not part:getInventoryItem() then return nil, "completed", "already_removed" end
        if not part:getTable("uninstall") then return nil, "failed", "not_removable" end
        if not v:canUninstallPart(p, part) then
            return nil, "failed", "cannot_uninstall:" .. M.whyNot(p, v, part, "uninstall")
        end
        q = ZBB.Cmd.newActionsFrom(p, function() ISVehiclePartMenu.onUninstallPart(p, part) end)
        if #q == 0 then return nil, "failed", "unreachable" end
        return { queued = q, primary = "ISUninstallVehiclePart",
                 verify = function() return part:getInventoryItem() == nil end }
    end
    if part:getInventoryItem() then return nil, "completed", "already_installed" end
    if not part:getTable("install") then return nil, "failed", "not_installable" end
    local item = M.installable(p, part, a.item)
    if not item then return nil, "failed", "no_part_item_carried" end
    if not v:canInstallPart(p, part) then
        return nil, "failed", "cannot_install:" .. M.whyNot(p, v, part, "install")
    end
    q = ZBB.Cmd.newActionsFrom(p, function() ISVehiclePartMenu.onInstallPart(p, part, item) end)
    if #q == 0 then return nil, "failed", "unreachable" end
    return { queued = q, primary = "ISInstallVehiclePart",
             verify = function() return part:getInventoryItem() ~= nil end }
end

--- vision.vehicles: cars within the 21x21 window, each once (a coarse 2-tile
-- grid: a car covers 2 x 4 or more squares). Parts listed so the agent knows
-- what it could take: id, and whether the part is fitted.
M.MAX = 6
function M.vision(p, sq)
    local seen, out = {}, {}
    local cell = getCell()
    local px, py, pz = sq:getX(), sq:getY(), sq:getZ()
    for dx = -10, 10, 2 do
        for dy = -10, 10, 2 do
            local s = cell:getGridSquare(px + dx, py + dy, pz)
            local v = s and s:getVehicleContainer()
            if v and not seen[v] and #out < M.MAX then
                seen[v] = true
                local parts = {}
                for i = 0, v:getPartCount() - 1 do
                    local pt = v:getPartByIndex(i)
                    if pt:getTable("uninstall") or pt:getTable("install") then
                        table.insert(parts, string.format('{"id":"%s","on":%s}', pt:getId(),
                            pt:getInventoryItem() and "true" or "false"))
                    end
                end
                table.insert(out, string.format('{"x":%d,"y":%d,"z":%d,"script":"%s","parts":[%s]}',
                    math.floor(v:getX()), math.floor(v:getY()), pz, tostring(v:getScriptName()),
                    table.concat(parts, ",")))
            end
        end
    end
    return "[" .. table.concat(out, ",") .. "]"
end

ZBB.State = ZBB.State or {}
ZBB.State.EXTRA_VISION = ZBB.State.EXTRA_VISION or {}
ZBB.State.EXTRA_VISION.vehicles = M.vision
