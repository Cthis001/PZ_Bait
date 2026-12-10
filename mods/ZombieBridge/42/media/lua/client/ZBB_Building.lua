-- ===================================================================
-- ZOMBIE Bridge -- vision.building: the house Tom is in, for the 6-room
-- loot trial (#9, tools/scenarios.py loot_house). Own file, own test
-- (tools/test_building.py).
--
-- From the game (javap 42.22.2): IsoGridSquare:getBuilding() -> IsoBuilding
-- :getDef() -> BuildingDef (getID, getX/getY/getX2/getY2, getW/getH,
-- getRooms -> RoomDef getName/getZ). Containers are counted on the squares
-- inside a room (sq:getRoom()), every floor that has a room: the yard bins
-- are not the house's.
--
--   vision.building   null outdoors / outside any building, else
--   {"id", "rooms", "room_names", "x", "y", "w", "h", "containers", "squares"}
--   plus "floors" {"<z>": container squares on that floor} and "up": a free
--   square in a room on the floor above the ground ({x,y,z} or null): live
--   loot trial (2026-12-09) Tom searched the ground floor only, 16 of the
--   house's 42 container squares are upstairs.
--   id = "x,y" of the footprint; squares = squares holding a container (one
--   search_container op searches a square); recounted at most every 5 s.
--   Not ItemContainer:isExplored(): live (loot trial 1, 2026-12-09) 44 of 49
--   were "explored" 10 s after Tom arrived -- the server rolls the loot when
--   the chunk loads, so it says nothing about what Tom looked in.
-- ===================================================================
ZBB = ZBB or {}
ZBB.Building = ZBB.Building or {}
local B = ZBB.Building
B.TTL_MS = 5000

local function word(s)
    return (tostring(s or "?"):gsub("[^%w_ ]", ""))
end

--- Room names, container count and how many of them are searched.
function B.scan(def)
    local rooms = def:getRooms()
    local names, z0, z1 = {}, 99, -1
    for i = 0, rooms:size() - 1 do
        local r = rooms:get(i)
        table.insert(names, '"' .. word(r:getName()) .. '"')
        local z = r:getZ()
        if z < z0 then z0 = z end
        if z > z1 then z1 = z end
    end
    local n, squares = 0, 0
    local floors, up = {}, nil
    local cell = getCell()
    for z = z0, z1 do
        for x = def:getX(), def:getX2() - 1 do
            for y = def:getY(), def:getY2() - 1 do
                local sq = cell:getGridSquare(x, y, z)
                if sq and sq:getRoom() then
                    local objs = sq:getObjects()
                    local here = 0
                    for i = 0, objs:size() - 1 do
                        if objs:get(i):getContainer() then here = here + 1 end
                    end
                    n = n + here
                    if here > 0 then
                        squares = squares + 1
                        floors[z] = (floors[z] or 0) + 1
                    elseif z > 0 and not up and sq:isFree(false) then
                        up = { x = x, y = y, z = z }
                    end
                end
            end
        end
    end
    return names, n, squares, floors, up
end

function B.vision(p, sq)
    local b = sq and sq:getBuilding()
    local def = b and b:getDef()
    if not def then return "null" end
    local now = getTimestampMs()
    local id = def:getX() .. "," .. def:getY()
    if not (B.cache and B.cache.id == id and now - B.cache.t < B.TTL_MS) then
        local names, n, s, floors, up = B.scan(def)
        local fl = {}
        for z, k in pairs(floors) do table.insert(fl, string.format('"%d":%d', z, k)) end
        table.sort(fl)
        B.cache = { id = id, t = now, json = string.format(
            '{"id":"%s","rooms":%d,"room_names":[%s],"x":%d,"y":%d,"w":%d,"h":%d,"containers":%d,"squares":%d,"floors":{%s},"up":%s}',
            id, #names, table.concat(names, ","), def:getX(), def:getY(), def:getW(), def:getH(), n, s,
            table.concat(fl, ","), up and string.format('{"x":%d,"y":%d,"z":%d}', up.x, up.y, up.z) or "null") }
    end
    return B.cache.json
end

ZBB.State = ZBB.State or {}
ZBB.State.EXTRA_VISION = ZBB.State.EXTRA_VISION or {}
ZBB.State.EXTRA_VISION.building = B.vision
