-- ===================================================================
-- ZOMBIE Bridge -- BUILD and DISMANTLE ops (#25 task 2.4d, #65 task 2.4f).
-- Own file, own test (tools/test_op_build.py).
--
-- How the game lays it out (PZwiki "Carpentry"; checked against 42.22.2):
--   * B42 builds everything (walls, barricades, campfires, furniture) through
--     BUILD ENTITIES: a SpriteConfig + CraftRecipe script
--     (scripts/generated/entities/...). The build menu places one with an
--     ISBuildIsoEntity cursor (server/BuildingObjects/ISBuildIsoEntity.lua);
--     a click calls its tryBuild(x, y, z) -> ISBuildingObject.tryBuild, which
--     walks Tom there (walkTo) and queues ISBuildAction; create() then spends
--     the recipe's inputs. Even "Barricade" is now an entity
--     (ISWorldObjectContextMenu.onBarricade -> ISBuildIsoEntity); the old
--     ISBarricadeAction is only reached from the game's own action tests.
--   * Example: entity Campfire = 3 x Base.Stone2, time 100
--     (entities/outdoors/entity_campfire.txt) -- the fire boil water needs.
--   * DISASSEMBLE (right-click furniture -> Disassemble) is
--     ISDisassembleMenu.disassemble (client/ISUI/ISDisassembleMenu.lua):
--     ISMoveableSpriteProps.fromObject -> canScrapObject (tools, an empty
--     container) -> walkToAndEquip -> ISMoveablesAction "scrap". It gives
--     planks, nails and scrap and trains Carpentry (or the material's skill).
--     NOTE walkToAndEquip walks with keepActions = false, which CLEARS the
--     queue: send dismantle as its own command.
--
--   build {recipe, x, y, z?, north?}   recipe = the entity name ("Campfire")
--   dismantle {x, y, z?, name?}        the first scrappable object on the
--                                       square (or the one whose name matches)
-- ===================================================================
ZBB = ZBB or {}
ZBB.Cmd = ZBB.Cmd or {}
ZBB.Cmd.IMPL = ZBB.Cmd.IMPL or {}
ZBB.Cmd.PENDING = ZBB.Cmd.PENDING or {}
ZBB.Build = ZBB.Build or {}
local B, IMPL = ZBB.Build, ZBB.Cmd.IMPL

ZBB.Cmd.PENDING.build = nil
local XYZ = { x = { kind = "int", req = true, a = 0, b = 100000 }, y = { kind = "int", req = true, a = 0, b = 100000 },
              z = { kind = "int", req = false, a = 0, b = 7 } }
if ZBB.Cmd.OPS then
    ZBB.Cmd.OPS.build = { recipe = { kind = "str", req = true, a = 64, b = "^[%w_ %-]+$" },
        x = XYZ.x, y = XYZ.y, z = XYZ.z, north = { kind = "bool", req = false } }
    ZBB.Cmd.OPS.dismantle = { x = XYZ.x, y = XYZ.y, z = XYZ.z, name = { kind = "str", req = false, a = 64, b = "^[%w_ %-%.]+$" } }
end

local function squareOf(a) return getCell():getGridSquare(a.x, a.y, a.z or 0) end

--- The buildable entity named `name` (ISBuildIsoEntity.GetAllBuildableEntities:
-- every SpriteConfig ObjectInfo with a script and a recipe).
function B.objectInfo(name)
    for _, info in ipairs(ISBuildIsoEntity.GetAllBuildableEntities()) do
        if info:getName() == name then return info end
    end
    return nil
end

local function objectCount(sq) return sq:getObjects():size() end

IMPL.build = function(p, a)
    local sq = squareOf(a)
    if not sq then return nil, "failed", "square_not_loaded" end
    local info = B.objectInfo(a.recipe)
    if not info then return nil, "failed", "unknown_buildable:" .. a.recipe end
    local bo = ISBuildIsoEntity:new(p, info, 1, ISInventoryPaneContextMenu.getContainers(p))
    bo.player = p:getPlayerNum()
    bo.north = a.north == true
    if bo.buildPanelLogic and not bo.buildPanelLogic:canPerformCurrentRecipe() then
        return nil, "failed", "missing_inputs_or_tools"
    end
    if not bo:isValid(sq) then return nil, "failed", "cannot_build_here" end
    local n0 = objectCount(sq)
    local q = ZBB.Cmd.newActionsFrom(p, function() bo:tryBuild(a.x, a.y, a.z or 0) end)
    if #q == 0 then return nil, "failed", "unreachable" end
    return { queued = q, primary = "ISBuildAction",
             verify = function() return objectCount(sq) > n0 end }
end

--- Scrappable objects on a square, as ISDisassembleMenu.createMenu lists them.
function B.scrappable(p, sq)
    local out, done = {}, {}
    local objs = sq:getObjects()
    for i = 0, objs:size() - 1 do
        local object = objs:get(i)
        if not done[object] then
            done[object] = true
            local moveProps = ISMoveableSpriteProps.fromObject(object)
            if moveProps and moveProps.isMultiSprite then
                local grid = moveProps:getSpriteGridInfo(object:getSquare(), true)
                if not grid then moveProps = nil end
            end
            if moveProps then
                local resultScrap, chance, perkName = moveProps:canScrapObject(p)
                if resultScrap.craftValid then
                    table.insert(out, { object = object, moveProps = moveProps, square = sq, chance = chance,
                                        perkName = perkName, resultScrap = resultScrap })
                end
            end
        end
    end
    return out
end

IMPL.dismantle = function(p, a)
    local sq = squareOf(a)
    if not sq then return nil, "failed", "square_not_loaded" end
    local list = B.scrappable(p, sq)
    local v = nil
    for _, c in ipairs(list) do
        if not a.name or c.moveProps.name == a.name then v = c; break end
    end
    if not v then return nil, "failed", "nothing_to_dismantle" end
    local rs = v.resultScrap
    if not rs.canScrap then
        if rs.containerFull then return nil, "failed", "container_not_empty" end
        if rs.haveTool == false or rs.haveTool2 == false then return nil, "failed", "no_tool" end
        return nil, "failed", "cannot_scrap"
    end
    local obj = v.object
    local q = ZBB.Cmd.newActionsFrom(p, function() ISDisassembleMenu.disassemble(p, v) end)
    if #q == 0 then return nil, "failed", "unreachable" end
    return { queued = q, primary = "ISMoveablesAction",
             verify = function() return not sq:getObjects():contains(obj) end }
end
