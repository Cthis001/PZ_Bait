"""
BUILD and DISMANTLE ops on their own (#25, #65):
mods/ZombieBridge/42/media/lua/client/ZBB_OpsBuild.lua against stubs of the
B42 build-entity cursor (ISBuildIsoEntity, ISBuildingObject.tryBuild) and the
Disassemble menu (ISMoveableSpriteProps, ISDisassembleMenu), 42.22.2.

    python tools/test_op_build.py
"""
from op_harness import Harness, X, Y

LUA = r"""
_PLAYER.getPlayerNum = function() return 0 end
-- squares: getObjects():contains (the dismantle verify uses it)
local sq0 = _sq
function _sq(x, y, z)
    local s = sq0(x, y, z)
    if not s._patched then
        s._patched = true
        local g = s.getObjects
        s.getObjects = function(self)
            local l = g(self)
            l.contains = function(_, o) for _, v in ipairs(self._objs) do if v == o then return true end end return false end
            return l
        end
    end
    return s
end

-- BUILD: ObjectInfo list and the cursor object (ISBuildIsoEntity:new)
_CAN, _VALID = true, true
local function info(name) return { getName = function() return name end } end
ISBuildIsoEntity = { GetAllBuildableEntities = function() return { info("Campfire"), info("Barricade Plank") } end }
function ISBuildIsoEntity:new(ch, objectInfo, n, containers)
    local bo = { _info = objectInfo, character = ch }
    bo.buildPanelLogic = { canPerformCurrentRecipe = function() return _CAN end }
    bo.isValid = function(self, sq) _LASTNORTH = self.north; return _VALID end
    -- ISBuildingObject.tryBuild: walkTo (no walk -> nothing queued), then ISBuildAction
    bo.tryBuild = function(self, x, y, z)
        if not _REACH then return end
        ISTimedActionQueue.add(_mk("ISWalkToTimedAction", { _sq = _sq(x, y, z) }))
        ISTimedActionQueue.add(_mk("ISBuildAction", { _x = x, _y = y, _name = self._info:getName(),
            perform = function() table.insert(_sq(x, y, z)._objs, { _built = self._info:getName() }) end }))
    end
    return bo
end

-- DISMANTLE: each object carries its moveable props and scrap result
ISMoveableSpriteProps = { fromObject = function(o) return o._mp end }
function _furniture(x, y, name, scrap)
    local o = { _name = name }
    o._mp = { name = name, isMultiSprite = false,
              canScrapObject = function(self, p) return scrap, 80, "Woodwork" end }
    o.getSquare = function() return _sq(x, y, 0) end
    table.insert(_sq(x, y, 0)._objs, o)
    return o
end
-- ISDisassembleMenu.disassemble: walkToAndEquip CLEARS the queue (keepActions false), then ISMoveablesAction scrap
ISDisassembleMenu = { disassemble = function(p, v)
    _DISV = v
    if not _REACH then return end
    ISTimedActionQueue.clear(p)
    ISTimedActionQueue.add(_mk("ISWalkToTimedAction", { _sq = v.square }))
    ISTimedActionQueue.add(_mk("ISMoveablesAction", { _mode = "scrap", perform = function()
        local objs = v.square._objs
        for i, o in ipairs(objs) do if o == v.object then table.remove(objs, i) break end end
    end }))
end }
"""

h = Harness(LUA)
L = h.lua
print("=== build op (ZBB_OpsBuild.lua) ===")
h.check("build is no longer pending", L.eval("ZBB.Cmd.PENDING.build == nil and ZBB.Cmd.IMPL.build ~= nil"))

st = h.run([{"op": "build", "recipe": "Wall", "x": X + 2, "y": Y}])
h.check("an unknown entity -> failed 'unknown_buildable:Wall'", st == ["failed|unknown_buildable:Wall"], str(st))
L.execute("_CAN = false")
st = h.run([{"op": "build", "recipe": "Campfire", "x": X + 2, "y": Y}])
h.check("no stones carried (the recipe can't run) -> failed 'missing_inputs_or_tools'",
        st == ["failed|missing_inputs_or_tools"], str(st))
L.execute("_CAN = true; _VALID = false")
st = h.run([{"op": "build", "recipe": "Campfire", "x": X + 2, "y": Y}])
h.check("the cursor's isValid refuses the square -> failed 'cannot_build_here'", st == ["failed|cannot_build_here"], str(st))
L.execute("_VALID = true")
st = h.run([{"op": "build", "recipe": "Campfire", "x": X + 2, "y": Y}])
h.check("Campfire at x+2: tryBuild walks there and queues ISBuildAction",
        h.queue_types() == ["ISWalkToTimedAction", "ISBuildAction"] and L.eval("_QUEUE[2]._x") == X + 2
        and L.eval("_QUEUE[2]._name") == "Campfire", str((st, h.queue_types())))
h.check("...north defaults to false", L.eval("_LASTNORTH") is False)
h.finish(True)
h.finish(True)
h.check("completed when ISBuildAction performs (a new object on the square)",
        h.status() == ["completed|nil"] and L.eval(f"_sq({X + 2}, {Y}, 0)._objs[1]._built") == "Campfire", str(h.status()))
h.run([{"op": "build", "recipe": "Barricade Plank", "x": X + 3, "y": Y, "north": True}])
h.check("north: true reaches the cursor", L.eval("_LASTNORTH") is True)
h.finish(True)
L.execute(f"table.insert(_sq({X + 3}, {Y}, 0)._objs, {{}})")    # the server placed it
h.finish(False)
h.check("ISBuildAction stopped but the object is there -> completed 'done_despite_stop'",
        h.status() == ["completed|done_despite_stop"], str(h.status()))
L.execute("_REACH = false")
st = h.run([{"op": "build", "recipe": "Campfire", "x": X + 4, "y": Y}])
h.check("no way there (walkTo fails, nothing queued) -> failed 'unreachable'", st == ["failed|unreachable"], str(st))
L.execute("_REACH = true")
st = h.run([{"op": "build", "recipe": "Campfire()", "x": X, "y": Y}])
h.check("a recipe with symbols -> rejected", st[0].startswith("rejected|") and "bad_format:recipe" in st[0], str(st))

print("=== dismantle op ===")
st = h.run([{"op": "dismantle", "x": X + 2, "y": Y + 5}])
h.check("an empty square -> failed 'nothing_to_dismantle'", st == ["failed|nothing_to_dismantle"], str(st))
L.execute(f"""
_FULL = _furniture({X + 2}, {Y + 6}, "Fridge", {{ craftValid = true, canScrap = false, containerFull = true }})
_NOTOOL = _furniture({X + 3}, {Y + 6}, "Wooden Chair", {{ craftValid = true, canScrap = false, haveTool = false, haveTool2 = true }})
_ROCK = _furniture({X + 4}, {Y + 6}, "Boulder", {{ craftValid = false }})
""")
st = h.run([{"op": "dismantle", "x": X + 2, "y": Y + 6}])
h.check("a fridge with food in it -> failed 'container_not_empty'", st == ["failed|container_not_empty"], str(st))
st = h.run([{"op": "dismantle", "x": X + 3, "y": Y + 6}])
h.check("a chair, no hammer or saw -> failed 'no_tool'", st == ["failed|no_tool"], str(st))
st = h.run([{"op": "dismantle", "x": X + 4, "y": Y + 6}])
h.check("no scrap definition for its material -> 'nothing_to_dismantle' (the menu would not list it)",
        st == ["failed|nothing_to_dismantle"], str(st))
L.execute(f"""
_A = _furniture({X + 5}, {Y + 6}, "Small Table", {{ craftValid = true, canScrap = true }})
_B = _furniture({X + 5}, {Y + 6}, "Wooden Chair", {{ craftValid = true, canScrap = true }})
""")
st = h.run([{"op": "dismantle", "x": X + 5, "y": Y + 6, "name": "Wooden Chair"}])
h.check("name picks that object: ISDisassembleMenu.disassemble with the chair -> walk, ISMoveablesAction scrap",
        h.queue_types() == ["ISWalkToTimedAction", "ISMoveablesAction"] and L.eval("_DISV.object == _B")
        and L.eval("_QUEUE[2]._mode") == "scrap", str((st, h.queue_types())))
h.finish(True)
h.finish(True)
h.check("completed when it performs; the chair is gone, the table stays",
        h.status() == ["completed|nil"] and L.eval(f"#_sq({X + 5}, {Y + 6}, 0)._objs") == 1, str(h.status()))
st = h.run([{"op": "dismantle", "x": X + 5, "y": Y + 6}])
h.check("no name -> the first scrappable object (the table)", L.eval("_DISV.object == _A"), str(st))
h.finish(True)
h.finish(False)
h.check("stopped and the table still there -> failed 'stopped'", h.status() == ["failed|stopped"], str(h.status()))

h.done("build op")
