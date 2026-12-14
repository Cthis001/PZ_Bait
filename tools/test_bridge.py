"""
Run the REAL ZombieBridge Lua files against a stubbed PZ API.

  1. JSON decoder: 300 random documents round-trip against Python's json;
     malformed input returns (nil, reason), never raises
  2. Validator fuzz (PLAN 2.3 success test): a 200-case corpus of bad
     commands, every one rejected WITH a reason, zero Lua errors
  3. Command lifecycle: walk_to queued -> running -> completed, stop ->
     failed, never-started timeout, replace/abort, old seq ignored,
     not_implemented ops, all-or-nothing rejection
  4. state.json: parses, required fields present, caps hold, events flow
  5. Driver: inert until enabled; kill switch clears the queue and refuses
"""
import json, os, random, sys
from lupa import LuaRuntime

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOD = os.path.join(HERE, "mods", "ZombieBridge", "42", "media", "lua")
# THE GAME'S load order: shared/ first, then client/ ALPHABETICALLY. The first
# live run died on exactly this -- ZBB_Cmd.lua loads before ZBB_Json.lua, so a
# load-time "local J = ZBB.Json" captured nil. Never hand-order these.
def _lua_files(d):          # the game loads only *.lua, alphabetically
    return [os.path.join(MOD, d, n) for n in sorted(os.listdir(os.path.join(MOD, d))) if n.endswith(".lua")]
FILES = _lua_files("shared") + _lua_files("client")

FAILS = []


def check(name, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f"  -- {detail}" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


STUBS = r"""
_MS = 1000000000
function getTimestampMs() return _MS end
_PRINTS = {}
function print(s) table.insert(_PRINTS, tostring(s)) end
function isServer() return false end

-- in-memory file system shared with Python through _FS
_FS = {}
function getFileReader(path, create)
    local s = _FS[path]; if s == nil then return nil end
    local lines, i = {}, 0
    for l in string.gmatch(s .. "\n", "([^\n]*)\n") do table.insert(lines, l) end
    if lines[#lines] == "" then table.remove(lines) end
    return { readLine = function() i = i + 1; return lines[i] end, close = function() end }
end
_WRITES = {}
function getFileWriter(path, create, append)
    local buf = {}
    return { write = function(self, s) table.insert(buf, s) end,
             close = function() _FS[path] = table.concat(buf); _WRITES[path] = (_WRITES[path] or 0) + 1 end }
end

function instanceof(o, cls) return type(o) == "table" and o._class == cls end

-- the timed-action queue, with the REAL semantics that matter
-- (ISTimedActionQueue.lua:9-19): add() to an EMPTY queue begins the action
-- at once, so start() runs inside add(); finishing pops it and begins the next
_QUEUE = {}
_QOBJ = { queue = nil, current = nil }
ISTimedActionQueue = {}
function ISTimedActionQueue.add(a)
    table.insert(_QUEUE, a)
    if #_QUEUE == 1 then _QOBJ.current = a; if a.start then a:start() end end
    return a
end
function _finish(ok)                        -- test helper: current action ends
    local a = table.remove(_QUEUE, 1)
    if not a then return end
    if ok then a:perform() else a:stop() end
    _QOBJ.current = _QUEUE[1]
    if _QUEUE[1] and _QUEUE[1].start then _QUEUE[1]:start() end
end
function ISTimedActionQueue.clear(p)
    local old = _QUEUE
    _QUEUE = {}
    _QOBJ.current = nil
    for _, a in ipairs(old) do if a.stop then a:stop() end end
end
function ISTimedActionQueue.getTimedActionQueue(p) _QOBJ.queue = _QUEUE; return _QOBJ end
function ISTimedActionQueue.isPlayerDoingAction(p) return #_QUEUE > 0 end
local function mkAction(t, extra)
    local o = { Type = t }
    o.start = function(self) end
    o.perform = function(self) end
    o.stop = function(self) end
    for k, v in pairs(extra or {}) do o[k] = v end
    return o
end
_mk = mkAction
ISBaseTimedAction = {}
function ISBaseTimedAction:derive(name)
    local cls = { Type = name }
    cls.__index = cls
    setmetatable(cls, { __index = self })
    return cls
end
function ISBaseTimedAction.new(cls, character)
    local o = setmetatable({ character = character, Type = cls.Type }, cls)
    return o
end
function ISBaseTimedAction.perform(self) end
function ISBaseTimedAction.stop(self) end
ISWalkToTimedAction = { Type = "ISWalkToTimedAction" }
function ISWalkToTimedAction:new(p, sq) return mkAction("ISWalkToTimedAction", { _sq = sq }) end
-- vanilla helpers the ops call; each queues what the real one queues
_REACH = true
luautils = {}
local function walkStub(p, sq, keep)
    if not _REACH then return false end
    if keep ~= true then error("walkAdj called WITHOUT keepActions -- would clear the queue") end
    ISTimedActionQueue.add(mkAction("ISWalkToTimedAction", { _sq = sq })); return true
end
function luautils.walkAdj(p, sq, keep) return walkStub(p, sq, keep) end
function luautils.walkAdjWindowOrDoor(p, sq, o, keep) return walkStub(p, sq, keep) end
function luautils.walkAdjFence(p, sq, o, keep) return walkStub(p, sq, keep) end
ISInventoryPaneContextMenu = {}
function ISInventoryPaneContextMenu.transferIfNeeded(p, it)
    if it._inBag then ISTimedActionQueue.add(mkAction("ISInventoryTransferAction", { _it = it })) end
end
function ISInventoryPaneContextMenu.eatItem(it, pct, pn) ISTimedActionQueue.add(mkAction("ISEatFoodAction", { _it = it, _pct = pct })) end
function ISInventoryPaneContextMenu.onDrinkFluid(it, pct, p) ISTimedActionQueue.add(mkAction("ISDrinkFluidAction", { _it = it })) end
function ISInventoryPaneContextMenu.applyBandage(it, part, pn) ISTimedActionQueue.add(mkAction("ISApplyBandage", { _it = it, _part = part })) end
function ISInventoryPaneContextMenu.equipWeapon(it, prim, two, pn) ISTimedActionQueue.add(mkAction("ISEquipWeaponAction", { _it = it, _prim = prim, _two = two })) end
function ISInventoryPaneContextMenu.unequipItem(it, pn) ISTimedActionQueue.add(mkAction("ISUnequipAction", { _it = it })) end
function ISInventoryPaneContextMenu.dropItem(it, pn) ISTimedActionQueue.add(mkAction("ISInventoryTransferAction", { _it = it, _drop = true })) end
function ISInventoryPaneContextMenu.getContainers(p) return {} end
ISInventoryTransferUtil = { newInventoryTransferAction = function(p, it, src, dst) return mkAction("ISInventoryTransferAction", { _it = it, _dst = dst }) end }
ISOpenCloseDoor = { new = function(self, p, o) return mkAction("ISOpenCloseDoor", { _o = o }) end }
ISOpenCloseWindow = { new = function(self, p, o) return mkAction("ISOpenCloseWindow", { _o = o }) end }
ISClimbThroughWindow = { new = function(self, p, o, t) return mkAction("ISClimbThroughWindow", { _o = o }) end }
ISClimbOverFence = { new = function(self, p, o, d) return mkAction("ISClimbOverFence", { _o = o, _dir = d }) end }
ISSmashWindow = { new = function(self, p, o) return mkAction("ISSmashWindow", { _o = o }) end }
ISRemoveBrokenGlass = { new = function(self, p, o) return mkAction("ISRemoveBrokenGlass", { _o = o }) end }
ISHarvestPlantAction = { new = function(self, p, pl, t) return mkAction("ISHarvestPlantAction") end }
ISWaterPlantAction = { new = function(self, p, it, u, sq, t) return mkAction("ISWaterPlantAction", { _use = u }) end }
ISSeedActionNew = { new = function(self, p, s, k, pl) return mkAction("ISSeedActionNew", { _kind = k }) end }
ISEquipWeaponAction = { new = function(self, p, it) return mkAction("ISEquipWeaponAction", { _it = it }) end }
ISFarmingMenu = { walkToPlant = function(p, sq) return walkStub(p, sq, true) end }
_PLANTS = {}
CFarmingSystem = { instance = { getLuaObjectOnSquare = function(self, sq) return _PLANTS[sq] end } }
farming_vegetableconf = { props = { Carrots = { seedName = "Base.CarrotSeed" } } }
IsoDirections = { N = "N", S = "S", E = "E", W = "W" }
Fluid = { Water = "Water", TaintedWater = "TaintedWater" }
_SAID = {}
function processSayMessage(t) table.insert(_SAID, t) end
_RECIPES = {}
function getScriptManager() return { getAllCraftRecipes = function() return _list(_RECIPES) end } end
HandcraftLogic = { new = function(p) return {
    setContainers = function() end, setRecipe = function(self, r) self._r = r end,
    canPerformCurrentRecipe = function(self) return self._r._can end,
    setManualSelectInputs = function() end, updateManualInputAllowedItemTypes = function() end } end }
ISEntityUI = { HandcraftStartMultiple = function(p, logic, force, n, addq)
    local out = {} for i = 1, n do table.insert(out, mkAction("ISHandcraftAction")) end return out end }

-- world
-- every real IsoObject has these; a stub object lacking one would make the
-- scan raise and silently drop data (caught once already)
local ISO_DEFAULTS = { getContainer = function() return nil end, getContainerCount = function() return 0 end,
    isHoppable = function() return false end, isNorthHoppable = function() return false end,
    isTallHoppable = function() return false end, hasWater = function() return false end }
function _iso(o)
    if o and not o._isoWrapped then
        o._isoWrapped = true
        for k, fn in pairs(ISO_DEFAULTS) do if o[k] == nil then o[k] = fn end end
    end
    return o
end
_SQUARES = {}       -- "x,y,z" -> square
_WALLS, _DOORS, _HOPS = {}, {}, {}
function _sq(x, y, z)
    local k = x .. "," .. y .. "," .. (z or 0)
    if not _SQUARES[k] then
        _SQUARES[k] = { _x = x, _y = y, _z = z or 0, _movers = {}, _objs = {}, _bodies = {}, _outside = true,
            getX = function(s) return s._x end, getY = function(s) return s._y end,
            getZ = function(s) return s._z end,
            -- edges: _walls["x,y"] = true blocks the step into that square;
            -- _doors["x,y"] = door object on the edge into it
            getDoorTo = function(s, o) return _DOORS[o._x .. "," .. o._y] or _DOORS[s._x .. "," .. s._y .. ">" .. o._x .. "," .. o._y] end,
            isWindowTo = function(s, o) return false end,
            -- as the game (sprint s6): a hoppable fence edge is ALSO blocked (isWallTo)
            isBlockedTo = function(s, o) return _WALLS[o._x .. "," .. o._y] == true or _HOPS[o._x .. "," .. o._y] == true end,
            isHoppableTo = function(s, o) return _HOPS[o._x .. "," .. o._y] == true end,
            isOutside = function(s) return s._outside end,
            getRoom = function(s) return s._room end,
            getMovingObjects = function(s) local l = s._movers
                return { size = function() return #l end, get = function(_, i) return l[i + 1] end } end,
            getDeadBodys = function(s) local l = s._bodies
                return { size = function() return #l end, get = function(_, i) return l[i + 1] end } end,
            getObjects = function(s) local l = s._objs
                return { size = function() return #l end, get = function(_, i) return _iso(l[i + 1]) end } end }
    end
    return _SQUARES[k]
end
_LOADED = true
function getCell() return { getGridSquare = function(_, x, y, z)
    if not _LOADED then return nil end
    if x > 20000 then return nil end
    return _sq(x, y, z) end } end

local function list(t) return { size = function() return #t end, get = function(_, i) return t[i + 1] end } end
_list = list

CharacterStat = { HUNGER = "HUNGER", THIRST = "THIRST", FATIGUE = "FATIGUE", ENDURANCE = "ENDURANCE",
    PANIC = "PANIC", STRESS = "STRESS", SICKNESS = "SICKNESS", BOREDOM = "BOREDOM",
    UNHAPPINESS = "UNHAPPINESS", ZOMBIE_INFECTION = "ZOMBIE_INFECTION", TEMPERATURE = "TEMPERATURE",
    WETNESS = "WETNESS" }
MoodleType = { HUNGRY = "HUNGRY", THIRST = "THIRST", PANIC = "PANIC", TIRED = "TIRED", ENDURANCE = "ENDURANCE" }
Perks = { Cooking = "Cooking", Nimble = "Nimble", Lightfoot = "Lightfoot" }
BodyPartType = { ToString = function(t) return t end }
_HEALTH = 100
_X, _Y, _Z = 10770.5, 10271.5, 0
_DEAD = false
_INV = {}
_NEXT_ID = 5000
function _item(ft, w, food)
    _NEXT_ID = _NEXT_ID + 1
    local id = _NEXT_ID
    return { _ft = ft, getFullType = function() return ft end, getWeight = function() return w or 0.5 end,
        getCondition = function() return 10 end, isFood = function() return food == true end,
        getID = function() return id end,
        isRotten = function() return false end, isbDangerousUncooked = function() return false end,
        isCooked = function() return false end, isPoison = function() return false end,
        getPoisonPower = function() return 0 end, getUnhappyChange = function() return 0 end,
        getHungChange = function() return food == true and -0.1 or 0 end }
end
_PARTS = {}
_PLAYER = {
    getX = function() return _X end, getY = function() return _Y end, getZ = function() return _Z end,
    getDir = function() return "SE" end, isDead = function() return _DEAD end,
    getCurrentSquare = function() return _sq(math.floor(_X), math.floor(_Y), _Z) end,
    getBodyDamage = function() return {
        getHealth = function() return _HEALTH end, IsInfected = function() return false end,
        getBodyParts = function() return list(_PARTS) end } end,
    getInventory = function() return { getCapacityWeight = function() return 4.5 end,
        getItems = function() return list(_INV) end } end,
    getMaxWeight = function() return 8 end,
    getStats = function() return { get = function(_, k) return ({ HUNGER = 0.25, THIRST = 0.1 })[k] or 0 end } end,
    getMoodles = function() return { getMoodleLevel = function(_, k) return ({ HUNGRY = 1 })[k] or 0 end } end,
    getPerkLevel = function(_, k) return ({ Cooking = 3, Nimble = 1 })[k] or 0 end,
    getPrimaryHandItem = function() return nil end, getSecondaryHandItem = function() return nil end,
    DistTo = function(_, o) local dx, dy = o:getX() - _X, o:getY() - _Y return math.sqrt(dx*dx + dy*dy) end,
    CanSee = function() return true end, getUsername = function() return "Tom" end,
}
function getPlayer() return _PLAYER end
function getOnlinePlayers() return list({ _PLAYER }) end
function getGameTime() return { getTimeOfDay = function() return 14.5 end, getDay = function() return 5 end,
    getMonth = function() return 6 end, getWorldAgeHours = function() return 139.8 end } end
function getClimateManager() return { getTemperature = function() return 21 end,
    getDayLightStrength = function() return 0.9 end, isRaining = function() return false end,
    isSnowing = function() return false end, getFogIntensity = function() return 0 end } end

_EV = {}
Events = setmetatable({}, { __index = function(t, k)
    local e = { Add = function(fn) _EV[k] = fn end }; rawset(t, k, e); return e end })
ZBAuto = nil
"""


def fresh():
    lua = LuaRuntime(unpack_returned_tuples=True)
    lua.execute(STUBS)
    for p in FILES:
        lua.execute(open(p, encoding="utf-8").read())
    return lua


def to_py(lua, v):
    """Lua value from ZBB.Json.decode -> Python, honouring __n arrays and NULL."""
    if lua.eval("function(v) return v == ZBB.Json.NULL end")(v):
        return None
    if lua_type(v) == "table":
        n = v["__n"]
        if n is not None:
            return [to_py(lua, v[i]) for i in range(1, int(n) + 1)]
        return {k: to_py(lua, v[k]) for k in v.keys()}
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


from lupa import lua_type  # noqa: E402

# ------------------------------------------------------------------ 1 json
print("=== 1. JSON decoder ===")
lua = fresh()
dec = lua.eval("function(s) local v, e = ZBB.Json.decode(s) return v, e end")
rnd = random.Random(42)


def rand_doc(d=0):
    k = rnd.choice(["int", "float", "str", "bool", "null"] + (["list", "dict"] if d < 4 else []))
    if k == "int": return rnd.randint(-10**6, 10**6)
    if k == "float": return round(rnd.uniform(-1e4, 1e4), 3)
    if k == "str": return "".join(rnd.choice('ab Z09_"\\/\n\t-é') for _ in range(rnd.randint(0, 12)))
    if k == "bool": return rnd.choice([True, False])
    if k == "null": return None
    if k == "list": return [rand_doc(d + 1) for _ in range(rnd.randint(0, 4))]
    return {f"k{i}_{rnd.randint(0, 99)}": rand_doc(d + 1) for i in range(rnd.randint(0, 4))}


bad_rt = 0
for _ in range(300):
    doc = rand_doc()
    txt = json.dumps(doc, ensure_ascii=rnd.choice([True, False]))
    v, e = dec(txt)
    got = to_py(lua, v) if e is None else ("ERR", e)
    want = json.loads(txt)

    def norm(x):
        if isinstance(x, float) and x.is_integer(): return int(x)
        if isinstance(x, str): return "".join(c if ord(c) < 128 else "?" for c in x)
        if isinstance(x, list): return [norm(i) for i in x]
        if isinstance(x, dict): return {k: norm(i) for k, i in x.items()}
        return x
    if norm(got) != norm(want):
        bad_rt += 1
        if bad_rt <= 3: print("    mismatch:", txt[:80], got)
check("300 random documents round-trip (non-ASCII -> '?')", bad_rt == 0, f"{bad_rt} mismatches")

BAD_JSON = ['', '{', '{"a":1,}', '[1,2', '{"a" 1}', '{"a":1}{', '{"a":01x}', '"\x01"', '{"a":"\\q"}',
            '{"a":1,"a":2}', '{"__n":1}', '[' * 20 + ']' * 20, 'nul', 'tru', '+1', '.5', '{"a":NaN}',
            '{"a":"\\u12"}', "{'a':1}", '{"a":1}  x']
raised = 0
all_reasoned = True
for b in BAD_JSON:
    try:
        v, e = dec(b)
        if v is not None or not e or not str(e).startswith("json:"):
            all_reasoned = False
            print("    accepted or no reason:", repr(b), v, e)
    except Exception as ex:
        raised += 1
check(f"{len(BAD_JSON)} malformed inputs -> (nil, 'json: ...'), never raise", all_reasoned and raised == 0)
v, e = dec("x" * 20000)
check("oversize input refused", v is None and "too large" in str(e))

# ------------------------------------------------------------------ 2 fuzz
print("=== 2. validator fuzz corpus (PLAN 2.3: 200 cases, all rejected with a reason) ===")
NOW = 1_000_000_000
X, Y = 10770, 10271


def env(actions=None, **kw):
    d = {"schema": 1, "seq": None, "issued_ms": NOW, "ttl_ms": 15000, "mode": "enqueue",
         "actions": actions if actions is not None else [{"op": "walk_to", "x": X + 3, "y": Y}]}
    d.update(kw)
    return d


corpus = []
# envelope damage
for k in ["schema", "issued_ms", "ttl_ms", "mode", "actions"]:
    d = env(); d.pop(k); corpus.append(("missing " + k, d))
for k, v in [("schema", 2), ("schema", "1"), ("issued_ms", -5), ("issued_ms", 1.5), ("ttl_ms", 0),
             ("ttl_ms", 999999), ("ttl_ms", "x"), ("mode", "run"), ("mode", None), ("actions", {}),
             ("actions", "walk"), ("extra", 1)]:
    corpus.append((f"envelope {k}={v!r}", env(**{k: v})))
corpus.append(("too many actions", env([{"op": "idle"}] * 17)))
corpus.append(("enqueue with no actions", env([])))
corpus.append(("abort with actions", env(mode="abort")))
corpus.append(("expired", env(issued_ms=NOW - 20000)))
corpus.append(("from the future", env(issued_ms=NOW + 60000)))
corpus.append(("not an object", [1, 2, 3]))
corpus.append(("a string", "walk_to"))
# op damage
for op in ["teleport", "spawn_item", "give_admin", "", "WALK_TO", "walk to", "x" * 200]:
    corpus.append(("unknown op " + op[:12], env([{"op": op}])))
for op in ["repair_vehicle", "enter_vehicle", "drive_to", "sleep"]:
    corpus.append(("out of scope " + op, env([{"op": op}])))
corpus.append(("action not object", env([5])))
corpus.append(("action missing op", env([{"x": 1}])))
corpus.append(("op not string", env([{"op": 7}])))
# field damage for every op with fields
OPS_FIELDS = {
    "walk_to": {"x": X, "y": Y}, "run_to": {"x": X, "y": Y}, "sprint_to": {"x": X, "y": Y},
    "face": {"x": X, "y": Y}, "equip": {"item": "Base.Axe"}, "unequip": {"slot": "primary"},
    "search_container": {"x": X, "y": Y}, "open_door": {"x": X, "y": Y}, "close_door": {"x": X, "y": Y},
    "climb_fence": {"x": X, "y": Y}, "climb_window": {"x": X, "y": Y}, "smash_window": {"x": X, "y": Y}, "clear_glass": {"x": X, "y": Y}, "eat": {"item": "Base.Apple"},
    "craft": {"recipe": "Make Plank"}, "build": {"recipe": "Wall", "x": X, "y": Y},
    "plant": {"seed": "Base.CarrotSeed", "x": X, "y": Y}, "water_crop": {"x": X, "y": Y},
    "harvest": {"x": X, "y": Y}, "say": {"text": "hi"}, "emote": {"name": "wave"},
    "transfer": {"item": "Base.Axe", "dest": "floor"}, "drop_items": {"filter": {"tags": ["Food"]}},
}
for op, good in OPS_FIELDS.items():
    for k in good:                                     # each required field missing
        a = dict(good); a.pop(k); a["op"] = op
        corpus.append((f"{op} missing {k}", env([a])))
    a = dict(good); a["op"] = op; a["bogus"] = 1
    corpus.append((f"{op} unknown field", env([a])))
    k0 = next(iter(good))
    a = dict(good); a["op"] = op; a[k0] = [1] if isinstance(good[k0], (int, str)) else 3
    corpus.append((f"{op} {k0} wrong type", env([a])))
    a = dict(good); a["op"] = op; a[k0] = None
    corpus.append((f"{op} {k0} null", env([a])))
for name, a in [
    ("walk_to x float", {"op": "walk_to", "x": X + 0.5, "y": Y}),
    ("walk_to z 9", {"op": "walk_to", "x": X, "y": Y, "z": 9}),
    ("walk_to far away", {"op": "walk_to", "x": X + 5000, "y": Y}),
    ("walk_to negative", {"op": "walk_to", "x": -3, "y": Y}),
    ("walk_to string coords", {"op": "walk_to", "x": "10770", "y": Y}),
    ("say too long", {"op": "say", "text": "a" * 201}),
    ("say empty", {"op": "say", "text": ""}),
    ("say channel shout", {"op": "say", "text": "hi", "channel": "shout"}),
    ("say channel admin", {"op": "say", "text": "hi", "channel": "admin"}),
    ("equip bad item format", {"op": "equip", "item": "Axe"}),
    ("equip item injection", {"op": "equip", "item": "Base.Axe; getCore():quit()"}),
    ("equip slot bad", {"op": "equip", "item": "Base.Axe", "slot": "head"}),
    ("craft recipe symbols", {"op": "craft", "recipe": "Make()Plank"}),
    ("craft count 0", {"op": "craft", "recipe": "Make Plank", "count": 0}),
    ("craft count 999", {"op": "craft", "recipe": "Make Plank", "count": 999}),
    ("idle 600s", {"op": "idle", "seconds": 600}),
    ("forage radius 99", {"op": "forage", "radius": 99}),
    ("take filter not object", {"op": "take_items", "filter": [1]}),
    ("take filter unknown key", {"op": "take_items", "filter": {"all": True}}),
    ("take filter tags too many", {"op": "take_items", "filter": {"tags": ["a"] * 9}}),
    ("take filter weight 500", {"op": "take_items", "filter": {"max_weight": 500}}),
    ("take filter tags not strings", {"op": "take_items", "filter": {"tags": [1, 2]}}),
    ("emote bad name", {"op": "emote", "name": "wave!"}),
    ("bandage part bad", {"op": "bandage", "part": "Hand L"}),
    ("transfer dest bad", {"op": "transfer", "item": "Base.Axe", "dest": "space"}),
    ("eat portion bad", {"op": "eat", "item": "Base.Apple", "portion": "most"}),
]:
    corpus.append((name, env([a])))
# all-or-nothing: one good action then a bad one
corpus.append(("good then bad action", env([{"op": "walk_to", "x": X + 1, "y": Y}, {"op": "teleport"}])))
corpus.append(("good then out of scope", env([{"op": "idle"}, {"op": "sleep"}])))
# raw malformed text
RAW = ['{', 'null', '[]', '{"schema":1', 'walk_to 10 10', '{"schema":1,"seq":5,"seq":6}', '\x00\x01',
       '{"schema":1,"seq":1e400}', '{"schema":1,"seq":-1,"issued_ms":1,"ttl_ms":1,"mode":"abort","actions":[]}']
while len(corpus) + len(RAW) < 200:                   # pad with random type damage
    op, good = rnd.choice(list(OPS_FIELDS.items()))
    a = dict(good); a["op"] = op
    a[rnd.choice(list(good))] = rnd.choice([True, {}, [], -1.5, "", "x" * 300])
    corpus.append((f"random damage {op}", env([a])))

lua = fresh()
lua.execute(f"_MS = {NOW}")
process = lua.eval("function(t, stop) return ZBB.Cmd.process(_PLAYER, t, stop) end")
last_reason = lua.eval("""function()
    local c = ZBB.Cmd.recent[#ZBB.Cmd.recent]
    if not c then return nil end
    local r = c.results[1]; return r.status, r.reason end""")
seq = 100
rejected, unreasoned, errors, total = 0, [], 0, 0
for name, d in corpus:
    seq += 1
    if isinstance(d, dict) and d.get("seq", 0) is None:
        d["seq"] = seq
    txt = json.dumps(d)
    total += 1
    try:
        out = process(txt, False)
        st, reason = last_reason()
        if out == "rejected" and st == "rejected" and reason:
            rejected += 1
        else:
            unreasoned.append((name, out, st, reason))
    except Exception as ex:
        errors += 1
        unreasoned.append((name, "LUA ERROR", str(ex)[:80], None))
for raw in RAW:
    total += 1
    try:
        out = process(raw, False)
        st, reason = last_reason()
        if out in ("rejected",) and st == "rejected" and reason:
            rejected += 1
        elif out == "ignored_old":
            rejected += 1                        # a negative/old seq is dropped, also safe
        else:
            unreasoned.append((repr(raw)[:30], out, st, reason))
    except Exception as ex:
        errors += 1
        unreasoned.append((repr(raw)[:30], "LUA ERROR", str(ex)[:80], None))
for u in unreasoned[:8]:
    print("    NOT REJECTED:", u)
check(f"corpus size >= 200 (have {total})", total >= 200)
check(f"every case rejected with a reason ({rejected}/{total})", rejected == total)
check("zero Lua errors", errors == 0, str(errors))
check("nothing reached the action queue", lua.eval("#_QUEUE") == 0, str(lua.eval("#_QUEUE")))

# the reasons must be the RIGHT reasons: the agent learns from them
for op, want in [("sleep", "out_of_scope:sleep"), ("drive_to", "out_of_scope:drive_to"),
                 ("teleport", "unknown_op:teleport")]:
    seq += 1
    process(json.dumps(env([{"op": op}], seq=seq)), False)
    got = last_reason()[1] or ""
    check(f"{op} -> '{want}...'", want in got, got)
seq += 1
process(json.dumps(env([{"op": "walk_to", "x": X + 5000, "y": Y}], seq=seq)), False)
check("far walk_to -> out_of_range", "out_of_range" in (last_reason()[1] or ""), str(last_reason()))
seq += 1
process(json.dumps(env([{"op": "idle"}, {"op": "teleport"}], seq=seq)), False)
check("all-or-nothing names the bad action index", (last_reason()[1] or "").startswith("action[1] "),
      str(last_reason()))

# kill switch rejection is a reason too
seq += 1
process(json.dumps(env(seq=seq)), True)
check("kill switch -> rejected 'kill_switch'", last_reason()[1] == "kill_switch", str(last_reason()))

# ------------------------------------------------------------------ 3 lifecycle
print("=== 3. command lifecycle ===")
lua = fresh()
lua.execute(f"_MS = {NOW}")
process = lua.eval("function(t, stop) return ZBB.Cmd.process(_PLAYER, t, stop) end")
res = lua.eval("""function(seq)
    for _, c in ipairs(ZBB.Cmd.recent) do if c.seq == seq then
        local out = {}
        for i, r in ipairs(c.results) do out[i] = r.status .. "|" .. tostring(r.reason) end
        return table.concat(out, ";") end end
    return nil end""")


def st(seq_):
    s = res(seq_)
    return s.split(";") if s else None


out = process(json.dumps(env([{"op": "walk_to", "x": X + 3, "y": Y}], seq=1)), False)
check("valid walk_to dispatched", out == "dispatched", out)
check("walk_to queued an ISWalkToTimedAction", lua.eval("#_QUEUE == 1 and _QUEUE[1].Type == 'ISWalkToTimedAction'"))
check("square passed through", lua.eval("_QUEUE[1]._sq._x") == X + 3)
check("empty queue: add() began it at once -> running (real queue semantics)",
      st(1) == ["running|nil"], str(st(1)))
lua.execute("_MS = _MS + 2000; _finish(true)")
check("perform() -> completed", st(1) == ["completed|nil"], str(st(1)))
lua.execute("ZBB.Cmd.writeAck()")
ack = json.loads(lua.eval("_FS['zombie/ack.json']"))
check("ack.json parses, ack_seq=1, result carries ms",
      ack["ack_seq"] == 1 and ack["results"][0]["status"] == "completed" and ack["results"][0]["ms"] == 2000, str(ack))
out = process(json.dumps(env([{"op": "walk_to", "x": X + 3, "y": Y}], seq=1)) + " ", False)
check("same seq again (file changed) is ignored, not re-run", out == "ignored_old", out)
lua.execute("_QUEUE = {}")

process(json.dumps(env([{"op": "walk_to", "x": X + 4, "y": Y}], seq=2)), False)
lua.execute("_finish(false)")
check("stop() before perform -> failed 'stopped'", st(2) == ["failed|stopped"], str(st(2)))
lua.execute("_QUEUE = {}")

lua.execute("ISTimedActionQueue.add(_mk('Busy'))")          # something ahead in the queue
process(json.dumps(env([{"op": "walk_to", "x": X + 5, "y": Y}], seq=3)), False)
lua.execute("_MS = _MS + 60000; ZBB.Cmd.sweep(_PLAYER)")
check("waiting behind other actions for 60 s is NOT a failure (long walks are legit)",
      st(3) == ["queued|nil"], str(st(3)))
lua.execute("table.remove(_QUEUE, 2); ZBB.Cmd.sweep(_PLAYER)")   # vanilla isValid() dropped it
lua.execute("_MS = _MS + 2000; ZBB.Cmd.sweep(_PLAYER)")            # (past the verify grace)
check("left the queue without starting -> failed 'dropped_from_queue'",
      st(3) == ["failed|dropped_from_queue"], str(st(3)))
lua.execute("_QUEUE = {}; _QOBJ.current = nil")

process(json.dumps(env([{"op": "walk_to", "x": X + 6, "y": Y}, {"op": "walk_to", "x": X + 7, "y": Y}],
                       seq=4, issued_ms=NOW + 62000)), False)
process(json.dumps(env([{"op": "walk_to", "x": X - 2, "y": Y}], seq=5, mode="replace", issued_ms=NOW + 62000)), False)
check("replace: earlier command's actions -> aborted 'superseded'",
      st(4) == ["aborted|superseded", "aborted|superseded"], str(st(4)))
check("replace: queue now holds only the new walk", lua.eval("#_QUEUE == 1 and _QUEUE[1]._sq._x") == X - 2)
process(json.dumps(env([], seq=6, mode="abort", issued_ms=NOW + 62000)), False)
check("abort: in-flight -> aborted, queue empty", st(5) == ["aborted|abort"] and lua.eval("#_QUEUE") == 0, str(st(5)))

process(json.dumps(env([{"op": "idle"}, {"op": "say", "text": "hi"}], seq=7, issued_ms=NOW + 62000)), False)
s7 = st(7)
check("idle and say complete at once", s7 == ["completed|nil", "completed|nil"], str(s7))
lua.execute("_LOADED = false")
process(json.dumps(env([{"op": "walk_to", "x": X + 2, "y": Y}], seq=8, issued_ms=NOW + 62000)), False)
check("unloaded square -> failed 'square_not_loaded'", st(8) == ["failed|square_not_loaded"], str(st(8)))
lua.execute("_LOADED = true; _DEAD = true")
process(json.dumps(env([{"op": "idle"}], seq=9, issued_ms=NOW + 62000)), False)
check("dead player -> rejected 'no_live_player'", st(9) == ["rejected|no_live_player"], str(st(9)))
lua.execute("_DEAD = false")
for s_ in range(10, 20):
    process(json.dumps(env([{"op": "idle"}], seq=s_, issued_ms=NOW + 62000)), False)
lua.execute("ZBB.Cmd.dirty = true; ZBB.Cmd.writeAck()")
ack = json.loads(lua.eval("_FS['zombie/ack.json']"))
check("ack.json keeps the last 8 commands", len(ack["recent"]) == 8 and ack["recent"][-1]["seq"] == 19,
      str([c["seq"] for c in ack["recent"]]))

# ------------------------------------------------------------------ 4 state
print("=== 4. state.json ===")
lua = fresh()
lua.execute(f"""
_MS = {NOW}
for i = 1, 100 do                                   -- a horde: caps must hold
    local z = {{ _class = "IsoZombie", getX = function() return _X + (i % 9) - 4 end,
        getY = function() return _Y + 2 end, isDead = function() return false end, getZ = function() return 0 end, _prone = false, isProne = function(s) return s._prone end, isKnockedDown = function() return false end, isOnFloor = function() return false end,
        getOnlineID = function() return i end, getTarget = function() return (i % 2 == 0) and _PLAYER or nil end,
        isCrawling = function() return false end }}
    table.insert(_sq(math.floor(_X) + (i % 9) - 4, math.floor(_Y) + 2, 0)._movers, z)
end
table.insert(_sq(math.floor(_X) + 1, math.floor(_Y), 0)._objs, {{ getContainer = function() return {{
    getType = function() return "fridge" end, getItems = function() return _list({{1, 2, 3}}) end,
    isExplored = function() return true end }} end }})
table.insert(_sq(math.floor(_X) - 1, math.floor(_Y), 0)._objs, {{ _class = "IsoDoor",
    getContainer = function() return nil end, IsOpen = function() return false end,
    isLocked = function() return true end, isBarricaded = function() return false end }})
_INV = {{ _item("Base.Apple", 0.2, true), _item("Base.Apple", 0.2, true), _item("Base.Axe", 3) }}
_PARTS = {{ {{ getType = function() return "ForeArm_L" end, bleeding = function() return true end,
    bandaged = function() return false end, scratched = function() return true end,
    bitten = function() return false end, deepWounded = function() return false end,
    isCut = function() return false end, haveBullet = function() return false end,
    getFractureTime = function() return 0 end }} }}
""")
build = lua.eval("function(info) return ZBB.State.build(_PLAYER, info) end")
doc1 = json.loads(build(None))
check("clean world -> the vision scan raised nothing (a silent scan error drops data)",
      (lua.eval("ZBB.State.scanErrors") or 0) == 0, str(lua.eval("_PRINTS[#_PRINTS]")))
lua.execute("_HEALTH = 90")
doc2 = json.loads(build(None))
check("parses as JSON", isinstance(doc1, dict))
for path in ["schema", "seq", "wall_ms", "self.x", "self.y", "self.health", "self.stats.hunger",
             "self.moodles.HUNGRY", "self.skills.Cooking", "self.equipped", "self.action_queue",
             "self.body", "inventory", "vision.zombies", "vision.players", "vision.containers",
             "vision.exits", "world.hour", "world.temp_c", "events", "bridge.version", "bridge.build_ms"]:
    cur = doc1
    for part in path.split("."):
        cur = cur.get(part) if isinstance(cur, dict) else None
    check(f"field {path}", cur is not None, str(cur)[:60])
check("zombie list capped at 40 of 100", len(doc1["vision"]["zombies"]) == 40, str(len(doc1["vision"]["zombies"])))
check("each zombie carries prone and reach (T0's rule, for the agent)",
      all("prone" in z and z.get("reach") in (True, False) for z in doc1["vision"]["zombies"]))
check("zombie 'aware' = targeting Tom", any(z["aware"] for z in doc1["vision"]["zombies"])
      and not all(z["aware"] for z in doc1["vision"]["zombies"]))
check("inventory aggregated (2 apples -> n=2, food flag)",
      any(i["id"] == "Base.Apple" and i["n"] == 2 and i.get("food") for i in doc1["inventory"]), str(doc1["inventory"]))
check("container: fridge, 3 items, searched", doc1["vision"]["containers"][0] == {
    "x": 10771, "y": 10271, "z": 0, "type": "fridge", "n": 3, "searched": True}, str(doc1["vision"]["containers"]))
check("door: locked, closed", doc1["vision"]["exits"][0]["type"] == "door" and doc1["vision"]["exits"][0]["locked"])
check("injured part reported", doc1["self"]["body"][0]["part"] == "ForeArm_L" and doc1["self"]["body"][0]["bleeding"])
check("self excluded from players", doc1["vision"]["players"] == [])
check("coordinates keep precision (no 1.07e+04)", doc1["self"]["x"] == 10770.5)
check("health drop -> took_damage event, then cleared",
      any(e["t"] == "took_damage" and abs(e["amount"] - 10) < 1e-6 for e in doc2["events"])
      and json.loads(build(None))["events"] == [], str(doc2["events"]))
check("seq increments", doc2["seq"] == doc1["seq"] + 1)
# an engine error mid-loop costs entries, never valid JSON
lua.execute("""
local z = _sq(math.floor(_X) + 2, math.floor(_Y) - 3, 0)
table.insert(z._movers, { _class = "IsoZombie", getX = function() error("boom") end,
    isDead = function() return false end })
_PARTS[1].bleeding = function() error("bad part") end
_INV[2].getWeight = function() error("bad item") end
""")
try:
    doc3 = json.loads(build(None))
    check("errors inside scan/body/inventory loops -> document still parses", True)
    check("...and the broken loops are emitted empty or partial, not dropped",
          isinstance(doc3["vision"]["zombies"], list) and doc3["self"]["body"] == []
          and isinstance(doc3["inventory"], list), str(doc3["self"]["body"]))
except Exception as ex:
    check("errors inside scan/body/inventory loops -> document still parses", False, str(ex)[:80])
check("errors are printed (at most 3 per kind)",
      any("ZBB ERROR" in str(lua.eval(f"_PRINTS[{i}]") or "") for i in range(1, int(lua.eval("#_PRINTS")) + 1)))
check("per-section timings in bridge block", all(k in doc1["bridge"] for k in ("t_self", "t_inv", "t_vision", "t_world")))

# ------------------------------------------------------------------ 5 driver
print("=== 5. driver: gate and kill switch ===")
lua = fresh()
lua.execute(f"_MS = {NOW}")
tick = lua.eval("function() ZBB.onTick() end")
for _ in range(20):
    lua.execute("_MS = _MS + 300"); tick()
check("disabled by default: no state, no ack written", lua.eval("_WRITES['zombie/state.json']") is None)
lua.execute("_FS['zombie/bridge_enable.txt'] = 'on'; _MS = _MS + 6000")
tick()
for _ in range(8):
    lua.execute("_MS = _MS + 260"); tick()
n_writes = lua.eval("_WRITES['zombie/state.json']") or 0
check("enable file -> state written at ~4 Hz (8 polls -> >= 8 writes)", n_writes >= 8, str(n_writes))
lua.execute(f"_FS['zombie/cmd.json'] = '{json.dumps(env([{'op': 'walk_to', 'x': X + 3, 'y': Y}], seq=50, issued_ms=NOW + 6000))}'")
lua.execute("_MS = _MS + 260"); tick()
check("command picked up from cmd.json by the driver", lua.eval("#_QUEUE") == 1)
lua.execute("_QUEUE[1]:start(); _FS['zombie/bridge_stop.txt'] = 'stop'; _MS = _MS + 260")
tick()
s50 = json.loads(lua.eval("_FS['zombie/ack.json']"))["recent"][-1]["results"][0]
check("kill switch within one poll: queue cleared, action aborted 'kill_switch'",
      lua.eval("#_QUEUE") == 0 and s50["status"] == "aborted" and s50["reason"] == "kill_switch", str(s50))
stj = json.loads(lua.eval("_FS['zombie/state.json']"))
check("state shows stopped=true and a kill_switch event",
      stj["bridge"]["stopped"] is True and any(e["t"] == "kill_switch" for e in stj["events"]), str(stj["bridge"]))
lua.execute(f"_FS['zombie/cmd.json'] = '{json.dumps(env([{'op': 'idle'}], seq=51, issued_ms=NOW + 6000))}'")
lua.execute("_MS = _MS + 260"); tick()
s51 = json.loads(lua.eval("_FS['zombie/ack.json']"))["recent"][-1]
check("while stopped, new commands rejected 'kill_switch'",
      s51["seq"] == 51 and s51["results"][0]["reason"] == "kill_switch", str(s51))
lua.execute("_FS['zombie/bridge_stop.txt'] = nil; _MS = _MS + 260")
tick()
check("removing the stop file releases it", json.loads(lua.eval("_FS['zombie/state.json']"))["bridge"]["stopped"] is False)
lua.execute("_FS['zombie/bridge_enable.txt'] = nil; ZBAuto = { cfg = { bridge = '1' } }; _MS = _MS + 6000")
tick()
check("autorun cfg bridge=1 also enables it", lua.eval("ZBB.enabled") is True)
lua.execute("ZBAuto = nil; _MS = _MS + 6000"); tick()
check("and it switches off again when that goes away", lua.eval("ZBB.enabled") is False)
check("version line printed on load", any("ZOMBIE Bridge" in str(lua.eval(f"_PRINTS[{i}]") or "")
                                          for i in range(1, int(lua.eval("#_PRINTS")) + 1)))

# ------------------------------------------------------------------ 6 ops
print("=== 6. op implementations (task 2.4) ===")
lua = fresh()
lua.execute(f"""
_MS = {NOW}
_PLAYER.getPlayerNum = function() return 0 end
_FACED = nil
_PLAYER.faceLocation = function(self, x, y) _FACED = x .. "," .. y end
_PLAYER.faceThisObject = function(self, o) _FACED = "obj" end
_PLAYER.setDoShove = function(self, v) _SHOVE = v end
_ATTACKS = 0
_PLAYER.DoAttack = function(self, c) error("DoAttack must not be used: it bypasses the input path") end
-- CombatManager stand-in: refuses unless shoving or the weapon is ready,
-- then the swing runs for a few ticks
_READY_AFTER = 2; _AIMTICKS = 0; _SWING = 0
_PLAYER.setIsAiming = function(self, v) _AIM = v; if v then _AIMTICKS = _AIMTICKS + 1 end end
_PLAYER.isWeaponReady = function() return _AIMTICKS >= _READY_AFTER end
_PLAYER.isDoShove = function() return _SHOVE == true end
_PLAYER.pressedAttack = function(self)
    if not (_SHOVE or _AIMTICKS >= _READY_AFTER) then return end
    _ATTACKS = _ATTACKS + 1; _SWING = 3
end
_PLAYER.isAttackStarted = function() return _SWING > 0 end
_PLAYER.isPerformingAttackAnimation = function() return _SWING > 0 end
_PLAYER.isPerformingShoveAnimation = function() return _SWING > 0 and _SHOVE == true end
_PLAYER.isPerformingStompAnimation = function() return false end
function _gameTick() if _SWING > 0 then _SWING = _SWING - 1 end end
_MELEE_DELAY = 0
_PLAYER.getMeleeDelay = function() return _MELEE_DELAY end
_PLAYER.isAuthorizedHandToHand = function() return _NO_H2H ~= true end
-- the shove key's path: AttemptAttack with doShove set (pressedAttack is the aimed-attack path)
_PLAYER.AttemptAttack = function(self, c) if _SHOVE then _ATTACKS = _ATTACKS + 1; _SWING = 3 end return true end
-- the game overwrites these from the keyboard every tick: only the FORCE
-- flags (re-asserted by ZBB.Ops.applyBoost) make Tom run
_PLAYER.setRunning = function(self, v) _RAWRUN = v end
_PLAYER.setSprinting = function(self, v) _RAWSPRINT = v end
_PLAYER.setForceRun = function(self, v) _RUN = v end
_PLAYER.setForceSprint = function(self, v) _SPRINT = v end
_PLAYER.playEmote = function(self, n) _EMOTE = n end
_PLAYER.setIsFarming = function() end
_PRIM = nil
_PLAYER.getPrimaryHandItem = function() return _PRIM end
_ZOMBIES = {{}}
local cellf = getCell
function getCell() local c = cellf(); c.getZombieList = function() return _list(_ZOMBIES) end; return c end
function _food(ft, inBag) local it = _item(ft, 0.3, true); it._inBag = inBag
    it.getDisplayCategory = function() return "Food" end; it.isCanBandage = function() return false end
    it.isFavorite = function() return false end; it.getFluidContainer = function() return nil end; return it end
function _thing(ft, opts) local it = _item(ft, 1); opts = opts or {{}}
    it.getDisplayCategory = function() return opts.cat or "Junk" end
    it.isCanBandage = function() return opts.bandage == true end
    it.isFavorite = function() return false end
    it.getMaxRange = function() return opts.range or 2.3 end
    it.getCurrentUses = function() return 5 end
    it.getFluidContainer = function() if not opts.water then return nil end
        return {{ isEmpty = function() return false end,
                 getSpecificFluidAmount = function(_, f) return f == "Water" and opts.water or 0 end }} end
    return it end
""")
proc = lua.eval("function(t) return ZBB.Cmd.process(_PLAYER, t, false) end")
SEQ = [1000]


def run(actions, mode="enqueue"):
    SEQ[0] += 1
    lua.execute("_QUEUE = {}; _QOBJ.current = nil")
    proc(json.dumps(env(actions, seq=SEQ[0], issued_ms=NOW, mode=mode)))
    return st_of(SEQ[0])


res_of = lua.eval("""function(seq)
    for _, c in ipairs(ZBB.Cmd.recent) do if c.seq == seq then
        local out = {}
        for i, r in ipairs(c.results) do out[i] = r.status .. "|" .. tostring(r.reason) end
        return table.concat(out, ";") end end
    return nil end""")


def st_of(seq_):
    s_ = res_of(seq_)
    return s_.split(";") if s_ else None


def queue_types():
    return [lua.eval(f"_QUEUE[{i}].Type") for i in range(1, int(lua.eval("#_QUEUE")) + 1)]


# Issue 3 (user, 2026-12-02): walk round fences instead of hopping them
lua.execute(f"_HOPS = {{}}; for y = {Y} - 3, {Y} + 3 do _HOPS[({X} + 5) .. ',' .. y] = true end")
run([{"op": "walk_to", "x": X + 10, "y": Y}])
_qt = queue_types()
_wp = [(lua.eval(f"_QUEUE[{i}]._sq._x"), lua.eval(f"_QUEUE[{i}]._sq._y")) for i in range(1, len(_qt) + 1)]
check("ROUTE: a 7-square fence across the way -> walks ROUND it: 2+ waypoints, none crossing it, ending at the target",
      len(_qt) >= 2 and set(_qt) == {"ISWalkToTimedAction"} and _wp[-1] == (X + 10, Y)
      and any(abs(y - Y) >= 4 for _, y in _wp) and lua.eval("ZBB.Ops.lastRoute.len") >= 14, str((_qt, _wp)))
lua.execute(f"_HOPS = {{}}; for y = {Y} - 60, {Y} + 60 do _HOPS[({X} + 5) .. ',' .. y] = true end")
run([{"op": "walk_to", "x": X + 10, "y": Y}])
check("...a fence too long to go round (121 squares) -> one plain walk (the game hops it, as before)",
      queue_types() == ["ISWalkToTimedAction"] and lua.eval("_QUEUE[1]._sq._x") == X + 10, str(queue_types()))
lua.execute("_HOPS = {}")
run([{"op": "walk_to", "x": X + 10, "y": Y}])
check("...no fence -> one straight walk", queue_types() == ["ISWalkToTimedAction"], str(queue_types()))
run([{"op": "run_to", "x": X + 30, "y": Y}])
check("...no fence, 30 tiles (s2: straight walks cut into legs, a stop at each) -> ONE walk", queue_types() == ["ISWalkToTimedAction"],
      str(queue_types()))
lua.execute(f"_HOPS = {{}}; for y = {Y} - 3, {Y} + 3 do _HOPS[({X} + 5) .. ',' .. y] = true end")
run([{"op": "run_to", "x": X + 10, "y": Y}])
check("...an AGENT run_to goes round it too (the agent travels by run_to)", len(queue_types()) >= 2, str(queue_types()))
lua.execute("_QUEUE = {}; _QOBJ.current = nil")
lua.execute(f"ZBB.Cmd.runInternal(_PLAYER, {{ op = 'run_to', x = {X} + 10, y = {Y} }})")
check("...a REFLEX run_to (a flee leg) is not routed: one walk, no planning delay", queue_types() == ["ISWalkToTimedAction"],
      str(queue_types()))
lua.execute("_QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}")
lua.execute("_HOPS = {}; _QUEUE = {}; _QOBJ.current = nil")
lua.execute("_QUEUE = {}; _QOBJ.current = nil")
# sprint s3: 0 routes, 14 hops. (1) A TIE: a short fence (y-1..y+1) at x+3, the
# target diagonal (x+6, y+6): over the fence and a hop-free way are the same
# length; the probe priced a hop at 1, took the hop-free way, routed nothing,
# and the game hopped
lua.execute(f"_HOPS = {{}}; for y = {Y} - 1, {Y} + 1 do _HOPS[({X} + 3) .. ',' .. y] = true end")
lua.execute(f"_r = ZBB.Ops.route(_PLAYER, {X} + 6, {Y} + 6, 0, ZBB.Ops.HOP_PROBE)")
check("ROUTE probe: a hop as short as going round -> the probe finds the HOP way (the game's likely pick)",
      lua.eval("_r.hops") >= 1, str(lua.eval("_r.hops")))
_miss = []
for _tx in range(X + 4, X + 9):
    for _ty in range(Y - 6, Y + 7):
        lua.execute(f"_r = ZBB.Ops.route(_PLAYER, {_tx}, {_ty}, 0, ZBB.Ops.HOP_PROBE)")
        if lua.eval("_r.hops") < 1:
            _miss.append((_tx - X, _ty - Y))
check("...for EVERY target past that fence (65; a hop way at most as long as going round), the probe finds the hop",
      _miss == [], str(_miss))
lua.execute(f"_r = ZBB.Ops.route(_PLAYER, {X} + 6, {Y} + 6, 0)")
check("...and the costed route takes the hop-free way, same length", lua.eval("_r.hops") == 0 and lua.eval("_r.len") == 12,
      str((lua.eval("_r.hops"), lua.eval("_r.len"))))
# (2) a CONTAINER behind a fence: search_container walked by walkAdj, never routed
lua.execute(f"_HOPS = {{}}; for y = {Y} - 3, {Y} + 3 do _HOPS[({X} + 5) .. ',' .. y] = true end")
lua.execute(f"""_CR = {{ getType = function() return "crate" end, getItems = function() return _list({{}}) end,
    setExplored = function() end }}
_sq({X} + 10, {Y})._objs = {{ {{ getContainerCount = function() return 1 end, getContainerByIndex = function() return _CR end }} }}""")
run([{"op": "search_container", "x": X + 10, "y": Y}])
_qt = queue_types()
_wp = [(lua.eval(f"_QUEUE[{i}]._sq._x"), lua.eval(f"_QUEUE[{i}]._sq._y")) for i in range(1, len(_qt))]
check("ROUTE: search_container behind a fence -> walks ROUND it first (waypoints), then the walkAdj, then the search",
      len(_qt) >= 3 and _qt[-1] == "ZBBSearchAction" and any(abs(y - Y) >= 4 for _, y in _wp[:-1]),
      str((_qt, _wp, res_of(seq - 1) if False else "")))
lua.execute("_HOPS = {}; _QUEUE = {}; _QOBJ.current = nil")
run([{"op": "search_container", "x": X + 10, "y": Y}])
check("...no fence -> walkAdj and search only, as before", queue_types() == ["ISWalkToTimedAction", "ZBBSearchAction"],
      str(queue_types()))
lua.execute(f"_sq({X} + 10, {Y})._objs = {{}}; _QUEUE = {{}}; _QOBJ.current = nil")
# sprint s4: an agent walk hopped with no route logged -> fence_hop carries what the router read
lua.execute(f"""_HOPS = {{}}; _HOPS[(math.floor(_X) + 1) .. ',' .. math.floor(_Y)] = true
_PLAYER.getForwardDirection = function() return {{ getX = function() return 1 end, getY = function() return 0.1 end }} end
ZBB.Ops.routeFor(_PLAYER, {{ x = math.floor(_X) + 20, y = math.floor(_Y), z = 0, op = 'walk_to' }})
_dg = ZBB.Ops.hopDiag(_PLAYER)""")
check("hopDiag: the edge ahead (east) read as the router reads it (hop, cost 40) + the last routing decision",
      lua.eval("_dg.dir") == "1,0" and lua.eval("_dg.hop") is True and lua.eval("_dg.cost") == 40
      and lua.eval("_dg.r_op") == "walk_to" and lua.eval("_dg.r_age") is not None,
      str([lua.eval(f"_dg.{k}") for k in ("dir", "hop", "blk", "free", "cost", "r_op", "r_why", "r_age")]))
lua.execute("_HOPS = {}; _PLAYER.getForwardDirection = nil; _QUEUE = {}; _QOBJ.current = nil")
# FURNITURE (live 20261205_122849_s2): a bait 'go' walk to a zombie behind a couch
# 'stopped' every time, Tom never moved. A couch (5 squares, not isFree) at x+3 between
# Tom and the zombie's square (x+5): an ENGAGE walk (adj 1) goes ROUND it to a square
# next to the zombie.
lua.execute(f"for y = {Y} - 2, {Y} + 2 do _sq({X} + 3, y).isFree = function() return false end end")
_couch = {(X + 3, y) for y in range(Y - 2, Y + 3)}
_st = run([{"op": "walk_to", "x": X + 5, "y": Y, "adj": 1}])
_qt = queue_types()
_wp = [(lua.eval(f"_QUEUE[{i}]._sq._x"), lua.eval(f"_QUEUE[{i}]._sq._y")) for i in range(1, len(_qt) + 1)]
check("FURNITURE: a couch between Tom and the zombie -> walk_to adj 1 goes ROUND it (waypoints off the couch, "
      "one past its end) and ends next to the zombie's square, not on it",
      _wp and set(_qt) == {"ISWalkToTimedAction"} and not (set(_wp) & _couch)
      and any(abs(y - Y) >= 3 for _, y in _wp) and max(abs(_wp[-1][0] - X - 5), abs(_wp[-1][1] - Y)) == 1,
      str((_st, _qt, _wp)))
# the zombie's own square is couch too (it leans on it from the far side): no adj -> the
# same engage walk, never a walk onto the couch
lua.execute(f"_sq({X} + 5, {Y}).isFree = function() return false end")
_st = run([{"op": "walk_to", "x": X + 5, "y": Y}])
_qt = queue_types()
_wp = [(lua.eval(f"_QUEUE[{i}]._sq._x"), lua.eval(f"_QUEUE[{i}]._sq._y")) for i in range(1, len(_qt) + 1)]
check("...a walk_to whose target square is furniture (not standable) -> engages next to it, round the couch",
      _wp and not (set(_wp) & (_couch | {(X + 5, Y)})) and max(abs(_wp[-1][0] - X - 5), abs(_wp[-1][1] - Y)) == 1,
      str((_st, _wp)))
# boxed in: every square round the zombie is furniture -> failed no_route, nothing queued
lua.execute(f"for dx = -1, 1 do for dy = -1, 1 do _sq({X} + 5 + dx, {Y} + dy).isFree = function() return false end end end")
_st = run([{"op": "walk_to", "x": X + 5, "y": Y, "adj": 1}])
check("...no standable square next to it that Tom can reach -> failed 'no_route' (not 'stopped'), nothing queued",
      _st == ["failed|no_route"] and queue_types() == [], str((_st, queue_types())))
lua.execute(f"for dx = -2, 2 do for dy = -2, 2 do _sq({X} + 5 + dx, {Y} + dy).isFree = nil end end")
_st = run([{"op": "walk_to", "x": X + 1, "y": Y + 1, "adj": 1}])
check("...already next to it -> completed 'adjacent' at once", _st == ["completed|adjacent"], str(_st))
_st = run([{"op": "walk_to", "x": X + 5, "y": Y}])
check("...couch gone, a plain walk_to (no adj) to a free square -> one plain walk, as before",
      queue_types() == ["ISWalkToTimedAction"] and lua.eval("_QUEUE[1]._sq._x") == X + 5, str((_st, queue_types())))
lua.execute("_QUEUE = {}; _QOBJ.current = nil")

# coverage: every whitelisted op is implemented or has a stated reason
missing = lua.eval("""function()
    local out = {}
    for op in pairs(ZBB.Cmd.OPS) do
        if not ZBB.Cmd.IMPL[op] and not ZBB.Cmd.PENDING[op] then table.insert(out, op) end
    end
    table.sort(out); return table.concat(out, ",") end""")()
check("every whitelisted op is implemented or listed as pending with a reason", missing == "", missing)
n_impl = lua.eval("function() local n = 0 for op in pairs(ZBB.Cmd.OPS) do if ZBB.Cmd.IMPL[op] then n = n + 1 end end return n end")()
# + forage, build, dismantle, mechanic, fire, boil: each in its own ZBB_Ops<Routine>.lua with its own test (tools/test_op_*.py)
check(f"48 of 48 ops implemented (29 trimmed plan + till, fill_water, stomp, smash_window, clear_glass, rip, take_curtain, step_to, strip, shelter, wash_rags, sit, stand, hold, take_floor, dismantle, mechanic, fire, boil; have {n_impl})", n_impl == 48)

# eat: food in a bag -> transfer then eat, completed only after the LAST action
lua.execute("_INV = { _food('Base.Apple', true) }")
r = run([{"op": "eat", "item": "Base.Apple", "portion": "half"}])
check("eat: bagged food -> transfer then eat, in that order",
      queue_types() == ["ISInventoryTransferAction", "ISEatFoodAction"], str(queue_types()))
check("eat: portion half -> 0.5", lua.eval("_QUEUE[2]._pct") == 0.5)
check("eat: running while the transfer runs", r == ["running|nil"], str(r))
lua.execute("_finish(true)")
check("eat: still running after the transfer", st_of(SEQ[0]) == ["running|nil"], str(st_of(SEQ[0])))
lua.execute("_finish(true)")
check("eat: completed when the eat action performs", st_of(SEQ[0]) == ["completed|nil"], str(st_of(SEQ[0])))
# live 2026-11-28 (MP): eat acked "stopped" but the apple was gone -- the
# server did the work, the client action ended with stop()
lua.execute("_INV = { _food('Base.Apple') }")
run([{"op": "eat", "item": "Base.Apple"}])
lua.execute("_INV = {}; _finish(false)")
check("eat: primary stopped BUT the item is gone -> completed 'done_despite_stop'",
      st_of(SEQ[0]) == ["completed|done_despite_stop"], str(st_of(SEQ[0])))
lua.execute("_INV = { _food('Base.Apple') }")
run([{"op": "eat", "item": "Base.Apple"}])
lua.execute("_finish(false)")
check("eat: primary stopped and the item still there -> failed 'stopped'",
      st_of(SEQ[0]) == ["failed|stopped"], str(st_of(SEQ[0])))
r = run([{"op": "eat", "item": "Base.Steak"}])
check("eat: not carried -> failed 'not_carried'", r and r[0].startswith("failed|not_carried"), str(r))
lua.execute("_INV = { _food('Base.Steak') }; _INV[1].isbDangerousUncooked = function() return true end")
r = run([{"op": "eat", "item": "Base.Steak"}])
check("eat: a RAW steak -> failed 'unsafe_food' (food sickness)", r and r[0].startswith("failed|unsafe_food"), str(r))
lua.execute("_INV = {}")

# drink
lua.execute("_INV = { _thing('Base.WaterBottle', { water = 0.5 }) }")
r = run([{"op": "drink"}])
check("drink: finds the water bottle", queue_types() == ["ISDrinkFluidAction"] and r == ["running|nil"], str(r))
lua.execute("_INV = { _thing('Base.WaterBottle') }")
check("drink: empty bottle -> failed 'no_water_carried'", run([{"op": "drink"}]) == ["failed|no_water_carried"])
# #60 DRINKS: a can of cola counts only with DRINKS on; beer never
lua.execute("""
FluidCategory = FluidCategory or { Beverage = "Beverage" }
function _can(alc) local it = _thing('Base.Pop')
    it.getFluidContainer = function() return { isEmpty = function() return false end,
        getSpecificFluidAmount = function() return 0 end, getAmount = function() return 0.3 end,
        isAllCategory = function(_, c) return c == "Beverage" end, isPoisonous = function() return false end,
        getProperties = function() return { getAlcohol = function() return alc end,
                                            getThirstChange = function() return -30 end } end } end
    return it end
_INV = { _can(0) }""")
r0 = run([{"op": "drink"}])
lua.execute("ZBB.Ops.DRINKS = true")
r1 = run([{"op": "drink"}])
lua.execute("_INV = { _can(0.5) }")
r2 = run([{"op": "drink"}])
lua.execute("ZBB.Ops.DRINKS = false; _INV = {}")
check("DRINKS: cola -- off: no_water_carried; on: drunk; beer: no", r0 == ["failed|no_water_carried"]
      and r1 == ["running|nil"] and r2 == ["failed|no_water_carried"], str((r0, r1, r2)))
# live 2026-11-28: a spawned bottle is SEALED; vanilla opens it with a recipe first
lua.execute("""
_HL_SAVE, _SM_SAVE, _DF_SAVE = HandcraftLogic.new, getScriptManager, ISInventoryPaneContextMenu.onDrinkFluid
_OPENED_WITH = nil
_INV = { _thing('Base.WaterBottle', { water = 1.0 }) }
_INV[1].isSealed = function() return true end
_INV[1].getOpeningRecipe = function() return "OpenBottle" end
local sm = getScriptManager
function getScriptManager() local m = sm(); m.getCraftRecipe = function(_, n) return n == "OpenBottle" and { _name = n } or nil end; return m end
HandcraftLogic.new = function(p) return { setContainers = function() end,
    setRecipeFromContextClick = function(self, r) self._r = r end,
    canPerformCurrentRecipe = function() return _CAN_OPEN ~= false end } end
ISInventoryPaneContextMenu.onDrinkFluid = function(it, pct, p, recipe, real)
    if recipe then _OPENED_WITH = recipe._name; ISTimedActionQueue.add(_mk("ISHandcraftAction")) end
    ISTimedActionQueue.add(_mk("ISDrinkFluidAction"))
end""")
run([{"op": "drink"}])
check("drink: sealed bottle -> opening recipe passed, then drink (vanilla 'Open and drink')",
      lua.eval("_OPENED_WITH") == "OpenBottle" and queue_types() == ["ISHandcraftAction", "ISDrinkFluidAction"], str(queue_types()))
lua.execute("_finish(true); _finish(true)")
check("drink: open recipe + drink performed -> completed", st_of(SEQ[0]) == ["completed|nil"], str(st_of(SEQ[0])))
# vanilla's onDrinkFluid ends with ISDryMyself, which STOPS itself when Tom is dry
lua.execute("""local f = ISInventoryPaneContextMenu.onDrinkFluid
ISInventoryPaneContextMenu.onDrinkFluid = function(...) f(...); ISTimedActionQueue.add(_mk("ISDryMyself")) end""")
run([{"op": "drink"}])
lua.execute("_finish(true); _finish(true); _finish(false); ZBB.Cmd.sweep(_PLAYER)")
check("drink: trailing ISDryMyself stopping as a no-op does NOT fail the drink (live bug)",
      st_of(SEQ[0]) == ["completed|nil"], str(st_of(SEQ[0])))
run([{"op": "drink"}])
lua.execute("_finish(true); _finish(false); ZBB.Cmd.sweep(_PLAYER)")
check("drink: but the DRINK itself stopping fails it", st_of(SEQ[0]) == ["failed|stopped"], str(st_of(SEQ[0])))
lua.execute("_CAN_OPEN = false")
check("drink: sealed and cannot open -> failed", run([{"op": "drink"}]) == ["failed|sealed_and_cannot_open"])
lua.execute("_CAN_OPEN = nil; HandcraftLogic.new, getScriptManager, ISInventoryPaneContextMenu.onDrinkFluid = _HL_SAVE, _SM_SAVE, _DF_SAVE")

# live 2026-11-28: B42 merges consecutive transfers into the first action
lua.execute("_INV = { _thing('Base.Nails'), _thing('Base.Nails') }")
run([{"op": "transfer", "item": "Base.Nails", "count": 2, "dest": "floor"}])
lua.execute("_finish(true); table.remove(_QUEUE, 1); _QOBJ.current = nil; ZBB.Cmd.sweep(_PLAYER)")
check("transfer: second action merged away by vanilla -> completed 'merged_by_vanilla', not failed",
      st_of(SEQ[0]) == ["completed|merged_by_vanilla"], str(st_of(SEQ[0])))
run([{"op": "transfer", "item": "Base.Nails", "count": 2, "dest": "floor"}])
lua.execute("_finish(false); ZBB.Cmd.sweep(_PLAYER)")
check("...but a STOPPED first action still fails", st_of(SEQ[0]) == ["failed|stopped"], str(st_of(SEQ[0])))

# bandage
lua.execute("""_INV = { _thing('Base.Bandage', { bandage = true }) }
_PARTS = { { getType = function() return "Hand_L" end, bleeding = function() return true end,
    bandaged = function() return false end, scratched = function() return false end,
    bitten = function() return false end, deepWounded = function() return false end,
    isCut = function() return false end, haveBullet = function() return false end,
    getFractureTime = function() return 0 end } }""")
r = run([{"op": "bandage"}])
check("bandage: picks the bleeding part and the bandage", queue_types() == ["ISApplyBandage"]
      and lua.eval("_QUEUE[1]._part.getType()") == "Hand_L", str(r))
# crowd loop c4: a scratched forearm BEFORE a bleeding torso in part order -> the torso first
lua.execute("""_QUEUE = {}; _QOBJ.current = nil; _INV = { _thing('Base.Bandage', { bandage = true }) }
local function _p(n, bl, sc) return { getType = function() return n end, bleeding = function() return bl end,
    bandaged = function() return false end, scratched = function() return sc end,
    bitten = function() return false end, deepWounded = function() return false end,
    isCut = function() return false end, haveBullet = function() return false end,
    getFractureTime = function() return 0 end } end
_PARTS = { _p("ForeArm_L", false, true), _p("UpperArm_R", false, true), _p("Torso_Lower", true, false) }""")
r = run([{"op": "bandage"}])
check("bandage (c4): a scratched forearm and arm come first in part order -> the BLEEDING torso is bandaged",
      lua.eval("_QUEUE[#_QUEUE]._part.getType()") == "Torso_Lower", str((r, lua.eval("_QUEUE[#_QUEUE]._part.getType()"))))
lua.execute("_PARTS = {}")
check("bandage: no wound -> failed 'no_unbandaged_wound'", run([{"op": "bandage"}]) == ["failed|no_unbandaged_wound"])
# user (live): Tom wore a DIRTY rag with clean ones in his bag -- ISApplyBandage
# gives a "Dirty" bandage a life of 0: it heals nothing
lua.execute('''
ISApplyBandage = ISApplyBandage or {}
function ISApplyBandage:new(c, o, it, part, doIt) return _mk("ISApplyBandage", { _it = it, _part = part, _doIt = doIt }) end
function _band(ft) local t = _thing(ft, { bandage = true }); local ty = ft:gsub("^Base%.", ""); t.getType = function() return ty end; return t end
function _bpart(o) return { getType = function() return "Hand_L" end, bleeding = function() return o.bleed == true end,
    bandaged = function() return o.bandaged == true end, scratched = function() return o.scr == true end,
    bitten = function() return false end, deepWounded = function() return false end,
    isCut = function() return false end, haveBullet = function() return false end,
    getFractureTime = function() return 0 end, isBandageDirty = function() return o.dirty == true end,
    getBandageLife = function() return o.dirty and 0 or 3 end } end
_INV = { _band('Base.RippedSheetsDirty'), _band('Base.RippedSheets') }
_PARTS = { _bpart({ scr = true }) }
_QUEUE = {}; _QOBJ.current = nil''')
run([{"op": "bandage"}])
check("bandage a scratch: a dirty and a clean rag carried -> uses the CLEAN one",
      queue_types() == ["ISApplyBandage"] and lua.eval("_QUEUE[1]._it.getFullType()") == "Base.RippedSheets",
      str(lua.eval("_QUEUE[1] and _QUEUE[1]._it.getFullType()")))
lua.execute("_QUEUE = {}; _QOBJ.current = nil; _INV = { _band('Base.RippedSheetsDirty') }")
r = run([{"op": "bandage"}])
check("...only a dirty one and NOT bleeding -> refuses (it would heal nothing)", r == ["failed|no_bandage_carried"], str(r))
lua.execute("_QUEUE = {}; _QOBJ.current = nil; _PARTS = { _bpart({ bleed = true }) }")
run([{"op": "bandage"}])
check("...only a dirty one but BLEEDING -> uses it (it still stops the bleed)", queue_types() == ["ISApplyBandage"])
lua.execute("_QUEUE = {}; _QOBJ.current = nil; _INV = { _band('Base.RippedSheets') }; _PARTS = { _bpart({ scr = true, bandaged = true, dirty = true }) }")
doc = json.loads(lua.eval("ZBB.State.build(_PLAYER)"))
check("state: the part says bandage_dirty", any(b.get("bandage_dirty") for b in doc["self"]["body"]), str(doc["self"]["body"]))
lua.execute("_INV = { _band('Base.RippedSheetsDirty') }")
inv = json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["inventory"]
check("state: a dirty rag in the bag says dirty", inv and inv[0].get("dirty") is True, str(inv))
lua.execute("_INV = { _band('Base.RippedSheets') }")
run([{"op": "bandage", "replace": True}])
check("bandage replace: the dirty one comes OFF, then the clean one goes on",
      queue_types() == ["ISApplyBandage", "ISApplyBandage"] and lua.eval("_QUEUE[1]._doIt") is False
      and lua.eval("_QUEUE[1]._it") is None and lua.eval("_QUEUE[2]._it.getFullType()") == "Base.RippedSheets",
      str(queue_types()))
lua.execute("_QUEUE = {}; _QOBJ.current = nil; _INV = { _band('Base.RippedSheetsDirty') }")
r = run([{"op": "bandage", "replace": True}])
check("...no clean one carried -> failed no_clean_bandage", r == ["failed|no_clean_bandage"], str(r))
lua.execute("_QUEUE = {}; _QOBJ.current = nil; _INV = { _band('Base.RippedSheets') }; _PARTS = { _bpart({ scr = true, bandaged = true }) }")
r = run([{"op": "bandage", "replace": True}])
check("...the bandage is clean -> failed no_dirty_bandage", r == ["failed|no_dirty_bandage"], str(r))
lua.execute("_QUEUE = {}; _QOBJ.current = nil; _PARTS = {}")

# equip / unequip
lua.execute("_INV = { _thing('Base.Axe', { cat = 'Weapon' }) }")
run([{"op": "equip", "item": "Base.Axe", "slot": "both"}])
check("equip both -> equipWeapon(primary=true, twoHands=true)",
      lua.eval("_QUEUE[1]._prim == true and _QUEUE[1]._two == true") is True)
check("unequip with empty hands -> completed 'already_empty'",
      run([{"op": "unequip", "slot": "primary"}]) == ["completed|already_empty"])

# doors
lua.execute(f"""
DOOR = {{ _class = "IsoDoor", getContainerCount = function() return 0 end, _open = false, _locked = false,
    IsOpen = function(self) return self._open end, isLocked = function(self) return self._locked end,
    isBarricaded = function() return false end }}
table.insert(_sq({X + 2}, {Y}, 0)._objs, DOOR)
""")
r = run([{"op": "open_door", "x": X + 2, "y": Y}])
check("open_door: walk adjacent (keepActions) then ISOpenCloseDoor",
      queue_types() == ["ISWalkToTimedAction", "ISOpenCloseDoor"], str(queue_types()))
lua.execute("DOOR._open = true")
check("open_door on an open door -> completed 'already_open'",
      run([{"op": "open_door", "x": X + 2, "y": Y}]) == ["completed|already_open"])
lua.execute("DOOR._open = false; DOOR._locked = true")
check("open_door on a locked door -> failed 'locked'", run([{"op": "open_door", "x": X + 2, "y": Y}]) == ["failed|locked"])
lua.execute("DOOR._locked = false; _REACH = false")
r = run([{"op": "open_door", "x": X + 2, "y": Y}])
check("unreachable door -> failed 'unreachable', nothing queued",
      r and r[0].startswith("failed|unreachable") and queue_types() == [], str(r))
lua.execute("_REACH = true")
check("no door there -> failed", run([{"op": "close_door", "x": X + 9, "y": Y}]) == ["failed|no_door_or_window_there"])

# shelter (scenario #1): run to an exterior door, step in, shut it
lua.execute(f"""
SDOOR = {{ _class = "IsoDoor", _open = false, _locked = false, _north = false,
    IsOpen = function(self) return self._open end, isLocked = function(self) return self._locked end,
    isLockedByKey = function() return false end, isBarricaded = function() return false end,
    isNorth = function(self) return self._north end, getSquare = function() return _sq({X - 5}, {Y}, 0) end }}
table.insert(_sq({X - 5}, {Y}, 0)._objs, SDOOR)
_sq({X - 6}, {Y}, 0)._room = {{}}   -- west door on (X-5): joins it to (X-6), the room
""")
run([{"op": "shelter", "x": X - 5, "y": Y}])
check("shelter at a shut exterior door: sprint to its outside square, open, step in, shut",
      queue_types() == ["ISWalkToTimedAction", "ISOpenCloseDoor", "ISWalkToTimedAction", "ISOpenCloseDoor"]
      and lua.eval("_QUEUE[1]._sq._x") == X - 5 and lua.eval("_QUEUE[3]._sq._x") == X - 6, str(queue_types()))
lua.execute("SDOOR._open = true")
run([{"op": "shelter", "x": X - 5, "y": Y}])
check("...an open one: sprint, step in, shut (no opening)",
      queue_types() == ["ISWalkToTimedAction", "ISWalkToTimedAction", "ISOpenCloseDoor"], str(queue_types()))
lua.execute("SDOOR._open = false; SDOOR._locked = true")
check("...a locked one -> failed 'locked'", run([{"op": "shelter", "x": X - 5, "y": Y}]) == ["failed|locked"])
lua.execute(f"SDOOR._locked = false; _sq({X - 6}, {Y}, 0)._room = nil")
check("...a door with no room on either side -> failed 'not_an_exterior_door'",
      run([{"op": "shelter", "x": X - 5, "y": Y}]) == ["failed|not_an_exterior_door"])
lua.execute(f"_sq({X - 6}, {Y}, 0)._room = {{}}")
lua.execute("SDOOR._open = false")
run([{"op": "shelter", "x": X - 5, "y": Y, "leave": True}])
check("shelter leave=true (slip out): to the INSIDE square, open, out, shut",
      queue_types() == ["ISWalkToTimedAction", "ISOpenCloseDoor", "ISWalkToTimedAction", "ISOpenCloseDoor"]
      and lua.eval("_QUEUE[1]._sq._x") == X - 6 and lua.eval("_QUEUE[3]._sq._x") == X - 5, str(queue_types()))

# fence direction
lua.execute(f"""
FENCE = {{ getContainerCount = function() return 0 end, isHoppable = function() return true end,
    isTallHoppable = function() return false end, isNorthHoppable = function() return true end }}
table.insert(_sq({X}, {Y + 3}, 0)._objs, FENCE)
""")
run([{"op": "climb_fence", "x": X, "y": Y + 3}])
check("climb_fence: north-edge fence south of Tom -> direction S",
      queue_types() == ["ISWalkToTimedAction", "ISClimbOverFence"] and lua.eval("_QUEUE[2]._dir") == "S", str(queue_types()))

# overloading (live: spoons, tire pumps and sewing kits filled the bags)
lua.execute("""
function _wpn(ft, dmg, cmax) local it = _thing(ft); it._class = 'HandWeapon'
    it.isRanged = function() return false end
    it.getMaxDamage = function() return dmg end; it.getConditionMax = function() return cmax end; return it end
function _cont(ft, slot) local it = _thing(ft); it._class = 'InventoryContainer'
    it.canBeEquipped = function() return slot end
    it.getInventory = function() return { getItems = function() return _list({}) end } end; return it end
""")
T = lambda tag, expr: lua.eval(f"ZBB.Ops.TAGS.{tag}({expr})")
check("Weapon tag: a spoon (0.1 dmg, cond 3) and a pan (0.5) are NOT weapons",
      not T("Weapon", "_wpn('Base.Spoon', 0.1, 3)") and not T("Weapon", "_wpn('Base.Pan', 0.5, 10)"))
check("Weapon tag: kitchen knife (0.7/10), bat (1.1/15) are", T("Weapon", "_wpn('Base.KitchenKnife', 0.7, 10)")
      and T("Weapon", "_wpn('Base.BaseballBat', 1.1, 15)"))
check("Bag tag: a sewing kit / toolbox (not wearable) is NOT a bag, a schoolbag (back) is",
      not T("Bag", "_cont('Base.SewingKit', nil)") and T("Bag", "_cont('Base.Bag_Schoolbag', 'base:back')"))
lua.execute("""_SHIRT = _thing('Base.Tshirt'); _JUNK = _thing('Base.TirePump')
_INV_SAVE = _INV; _INV = { _SHIRT, _JUNK }
_PLAYER.isEquipped = function(self, it) return it == _SHIRT end""")
run([{"op": "drop_items", "filter": {"items": ["Base.Tshirt", "Base.TirePump"]}}])
dropped = [lua.eval(f"_QUEUE[{i}]._it:getFullType()") for i in range(1, int(lua.eval("#_QUEUE")) + 1)]
check("drop_items never drops what Tom is wearing (the shirt stays, the tire pump goes)",
      dropped == ["Base.TirePump"], str(dropped))
inv = json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["inventory"]
check("state: worn items are listed 'in': 'worn'", any(i["id"] == "Base.Tshirt" and i.get("in") == "worn" for i in inv), str(inv))
lua.execute("_INV = _INV_SAVE; _PLAYER.isEquipped = nil")

# rags (user): sheets, curtains and clothing -- zombies' too -- rip into bandages
lua.execute('''
function _cloth(ft, tag, worn)
    local t = _thing(ft)
    t.isWorn = function() return worn == true end
    t.isEquipped = function() return false end
    t.hasTag = function(_, x) return x == tag end
    return t
end
ItemTag = ItemTag or {}
ItemTag.SHEET, ItemTag.RIP_CLOTHING_COTTON = "SHEET", "COTTON"
''')
lua.execute("_INV_SAVE2 = _INV; _INV = { _cloth('Base.Tshirt_White', 'COTTON', false), _cloth('Base.Tshirt_Black', 'COTTON', true) }")
check("ragSource: unworn cotton shirt yes, WORN one no",
      lua.eval("ZBB.Ops.ragSource(_INV[1])") is True and lua.eval("ZBB.Ops.ragSource(_INV[2])") is False)
lua.execute("""_CORPSE_SHIRT = _cloth('Base.Tshirt_Grey', 'COTTON', false)
_CORPSE_SHIRT.isEquipped = function() return true end
_CORPSE_SHIRT.getContainer = function() return { getParent = function() return { _class = 'IsoDeadBody' } end } end""")
check("ragSource (#51): a shirt a CORPSE wears (isEquipped true, parent IsoDeadBody) -> yes",
      lua.eval("ZBB.Ops.ragSource(_CORPSE_SHIRT)") is True)
inv = json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["inventory"]
check("state marks the unworn shirt 'rag'", any(i["id"] == "Base.Tshirt_White" and i.get("rag") for i in inv)
      and not any(i["id"] == "Base.Tshirt_Black" and i.get("rag") for i in inv), str(inv))
lua.execute("_CRAFTED = nil; ZBB.Ops.IMPL_craft_save = ZBB.Cmd.IMPL.craft; ZBB.Cmd.IMPL.craft = function(p, a) _CRAFTED = a.recipe; return nil, 'completed' end")
r = run([{"op": "rip"}])
check("rip with only a cotton shirt -> craft RipClothing", lua.eval("_CRAFTED") == "RipClothing", str((r, lua.eval("_CRAFTED"))))
lua.execute("table.insert(_INV, _cloth('Base.Sheet', 'SHEET', false))")
run([{"op": "rip"}])
check("...a sheet carried too -> RipSheets first (10 rags)", lua.eval("_CRAFTED") == "RipSheets")
lua.execute("_INV = { _cloth('Base.Tshirt_Black', 'COTTON', true) }")
r = run([{"op": "rip"}])
check("...only worn clothing -> failed nothing_to_rip", r and r[0].startswith("failed|nothing_to_rip"), str(r))
# user: "Tom has 41 dirty rags he is carrying. Better if they were 41 clean rags"
lua.execute("""function _dirty(t) local x = _thing('Base.' .. t, { bandage = true }); x.getType = function() return t end; return x end
_INV = {}; for i = 1, 41 do table.insert(_INV, _dirty('RippedSheetsDirty')) end
table.insert(_INV, _thing('Base.WaterBottle', { water = 2.2 }))
_CRAFTED, _COUNT = nil, nil
ZBB.Cmd.IMPL.craft = function(p, a) _CRAFTED, _COUNT = a.recipe, a.count; return nil, 'completed' end""")
check("wash: 41 dirty rags counted", lua.eval("ZBB.Ops.dirtyRagCount(_PLAYER)") == 41)
r = run([{"op": "wash_rags"}])
check("wash_rags from a BOTTLE (no sink given): 41 dirty, 2.2 L carried, 1 L kept for drinking -> CleanBandage x2",
      lua.eval("_CRAFTED") == "CleanBandage" and lua.eval("_COUNT") == 2, str((r, lua.eval("_CRAFTED"), lua.eval("_COUNT"))))
lua.execute("_INV[42] = _thing('Base.WaterBottle', { water = 20 })")
run([{"op": "wash_rags"}])
check("...20 L carried -> capped at 10 a command", lua.eval("_COUNT") == 10, str(lua.eval("_COUNT")))
run([{"op": "wash_rags", "max": 20}])
check("...max 20 -> 20", lua.eval("_COUNT") == 20, str(lua.eval("_COUNT")))
lua.execute("_INV[42] = _thing('Base.WaterBottle', { water = 1.3 })")
r = run([{"op": "wash_rags"}])
check("...1.3 L carried: only 0.3 spare above the 1 L kept -> failed no_spare_water (user: extra water only)",
      r and r[0].startswith("failed|no_spare_water"), str(r))
lua.execute("_INV = { _thing('Base.WaterBottle', { water = 5 }) }")
r = run([{"op": "wash_rags"}])
check("...nothing dirty -> failed nothing_dirty", r == ["failed|nothing_dirty"], str(r))
lua.execute("ZBB.Cmd.IMPL.craft = ZBB.Ops.IMPL_craft_save; _INV = _INV_SAVE2")
# loop check 5: unarmed all run -> stand-in weapons (scripts 42.22.2 numbers)
lua.execute('''function _hw(ft, dmg, cond) local t = _thing(ft); t._class = "HandWeapon"
    t.isRanged = function() return false end; t.getMaxDamage = function() return dmg end
    t.getConditionMax = function() return cond end; return t end''')
for ft, dmg, cond, real, ms in (("Base.Crowbar", 1.15, 15, True, False), ("Base.Plank", 0.6, 10, False, True),
                                 ("Base.Pan", 0.5, 10, False, True), ("Base.Broom", 0.5, 3, False, False),
                                 ("Base.Spoon", 0.1, 3, False, False)):
    got = (lua.eval(f"ZBB.Ops.realWeapon(_hw('{ft}', {dmg}, {cond}))") is True,
           lua.eval(f"ZBB.Ops.makeshiftWeapon(_hw('{ft}', {dmg}, {cond}))") is True)
    check(f"{ft} ({dmg} dmg, cond {cond}): real={real} stand-in={ms}", got == (real, ms), str(got))
# live (3rd footwork check): fresh spawns had no bandage and no spare cloth -> strip a worn shirt to rip
lua.execute('''
function _worn(ft, loc) local t = _cloth(ft, 'COTTON', true); t.getBodyLocation = function() return loc end; return t end
ISUnequipAction = ISUnequipAction or {}
function ISUnequipAction:new(p, it, tm) return _mk("ISUnequipAction", { _it = it }) end
_WORN = { _worn('Base.Underpants_White', 'UnderwearBottom'), _worn('Base.Tshirt_White', 'Tshirt') }
_PLAYER.getWornItems = function() local l = {}
    for i, it in ipairs(_WORN) do l[i] = { getItem = function() return it end } end
    return { size = function() return #l end, get = function(_, i) return l[i + 1] end } end
_QUEUE = {}; _QOBJ.current = nil''')
run([{"op": "strip"}])
check("strip: takes off the worn T-SHIRT (underwear last) via ISUnequipAction",
      queue_types() == ["ISUnequipAction"] and lua.eval("_QUEUE[1]._it.getFullType()") == "Base.Tshirt_White",
      str((queue_types(), lua.eval("_QUEUE[1] and _QUEUE[1]._it.getFullType()"))))
lua.execute("_QUEUE = {}; _QOBJ.current = nil; _WORN = {}")
r = run([{"op": "strip"}])
check("...nothing cotton worn -> failed nothing_to_strip", r and r[0].startswith("failed|nothing_to_strip"), str(r))
lua.execute("_PLAYER.getWornItems = nil; _QUEUE = {}; _QOBJ.current = nil")
# a corpse is a container
lua.execute(f'''
CORPSE = {{ _items = {{ _cloth('Base.Tshirt_White', 'COTTON', false) }}, getType = function() return "inventorymale" end,
    getItems = function(s) local l = s._items; return {{ size = function() return #l end, get = function(_, i) return l[i + 1] end }} end,
    setExplored = function() end, isExplored = function() return false end }}
table.insert(_sq({X - 2}, {Y - 1}, 0)._bodies, {{ getContainer = function() return CORPSE end }})
''')
doc = json.loads(lua.eval("ZBB.State.build(_PLAYER)"))
cs = [c for c in doc["vision"]["containers"] if c["type"] == "corpse"]
check("vision lists a zombie corpse as a container (type corpse, its items)",
      cs and cs[0]["x"] == X - 2 and cs[0]["n"] == 1, str(cs))
r = run([{"op": "take_items", "x": X - 2, "y": Y - 1, "filter": {"tags": ["Rag"]}}])
check("take_items Rag from the corpse -> walk + one transfer", queue_types() == ["ISWalkToTimedAction", "ISInventoryTransferAction"],
      str((r, queue_types())))
lua.execute("_finish(false); _QUEUE = {}; _QOBJ.current = nil")

# windows (user, live: Tom never tried the windows when a door was locked)
lua.execute(f"""
WIN = {{ _class = "IsoWindow", _open = false, _locked = false, _perma = false, _smashed = false, _glass = false,
    getContainerCount = function() return 0 end,
    IsOpen = function(s) return s._open end, isLocked = function(s) return s._locked end,
    isPermaLocked = function(s) return s._perma end, isBarricaded = function() return false end,
    isSmashed = function(s) return s._smashed end, isGlassRemoved = function(s) return s._glass end,
    HasCurtains = function(s) return s._curtain end }}
table.insert(_sq({X + 2}, {Y - 2}, 0)._objs, WIN)
""")
WXY = {"x": X + 2, "y": Y - 2}
run([dict(WXY, op="open_door")])
check("open_door on a closed, unlocked window -> ISOpenCloseWindow", queue_types() == ["ISWalkToTimedAction", "ISOpenCloseWindow"], str(queue_types()))
lua.execute("WIN._locked = true")
r = run([dict(WXY, op="open_door")])
check("a LOCKED window -> failed 'locked (smash_window it)', nothing queued", r == ["failed|locked (smash_window it)"] and queue_types() == [], str(r))
r = run([dict(WXY, op="climb_window")])
check("climb a closed window -> refused", r and r[0].startswith("failed|window_closed"), str(r))
run([dict(WXY, op="smash_window")])
check("smash_window -> walk adjacent, ISSmashWindow", queue_types() == ["ISWalkToTimedAction", "ISSmashWindow"], str(queue_types()))
lua.execute("WIN._smashed = true")
run([dict(WXY, op="climb_window")])
check("climb a smashed window with glass in it -> CLEARS THE GLASS first, then climbs",
      queue_types() == ["ISWalkToTimedAction", "ISRemoveBrokenGlass", "ISClimbThroughWindow"], str(queue_types()))
lua.execute("_finish(false); _QUEUE = {}; _QOBJ.current = nil")
r = run([dict(WXY, op="take_curtain")])
check("take_curtain: no curtains -> failed no_curtains_there", r and r[0].startswith("failed|no_curtains_there"), str(r))
lua.execute(f"WIN._curtain = {{ getSquare = function() return _sq({X + 2}, {Y - 2}, 0) end, getObjectIndex = function() return 1 end }}")
doc = json.loads(lua.eval("ZBB.State.build(_PLAYER)"))
check("state exits: the window says curtains true", any(e.get("curtains") for e in doc["vision"]["exits"] if e["type"] == "window"),
      str(doc["vision"]["exits"]))
lua.execute("_sq(" + str(X + 2) + ", " + str(Y - 2) + ", 0).isFree = function() return true end; ISRemoveSheetAction = ISRemoveSheetAction or { new = function(self, p, c) return { Type = 'ISRemoveSheetAction' } end }")
run([dict(WXY, op="take_curtain")])
check("take_curtain -> walk to it, ISRemoveSheetAction", queue_types() == ["ISWalkToTimedAction", "ISRemoveSheetAction"], str(queue_types()))
lua.execute("_finish(false); _QUEUE = {}; _QOBJ.current = nil; WIN._curtain = nil")
run([dict(WXY, op="clear_glass")])
check("clear_glass -> walk adjacent, ISRemoveBrokenGlass", queue_types() == ["ISWalkToTimedAction", "ISRemoveBrokenGlass"], str(queue_types()))
# live (user): the glass was cleared, yet the action left the queue untracked
# and the agent was told dropped_from_queue -> walked back to a locked door
lua.execute("_QUEUE = {}; _QOBJ.current = nil; WIN._glass = true; ZBB.Cmd.sweep(_PLAYER)")
check("clear_glass leaves the queue untracked but the glass IS gone -> completed done_despite_drop",
      st_of(SEQ[0]) == ["completed|done_despite_drop"], str(st_of(SEQ[0])))
lua.execute("WIN._glass = false")
run([dict(WXY, op="clear_glass")])
lua.execute("_QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.sweep(_PLAYER)")
check("...glass still there -> not failed at once (the server may be a moment behind)", st_of(SEQ[0])[0].startswith("queued")
      or st_of(SEQ[0])[0].startswith("running"), str(st_of(SEQ[0])))
lua.execute("_MS = _MS + 2000; ZBB.Cmd.sweep(_PLAYER)")
check("...still there after the 1.5 s grace -> failed", st_of(SEQ[0])[0].startswith("failed|"), str(st_of(SEQ[0])))
run([dict(WXY, op="clear_glass")])
lua.execute("WIN._glass = true")
r = run([dict(WXY, op="clear_glass")])
check("clear_glass when already clear -> completed 'already_clear'", r == ["completed|already_clear"], str(r))
run([dict(WXY, op="climb_window")])
check("climb a cleared frame -> no glass step", queue_types() == ["ISWalkToTimedAction", "ISClimbThroughWindow"], str(queue_types()))
r = run([dict(WXY, op="smash_window")])
check("smash an already smashed window -> completed 'already_smashed'", r == ["completed|already_smashed"], str(r))
st = json.loads(lua.eval("ZBB.State.build(_PLAYER)"))
w = [e for e in st["vision"]["exits"] if e["type"] == "window"]
check("state exits: window carries smashed, glass_removed, perma_locked",
      w and w[0].get("smashed") is True and w[0].get("glass_removed") is True and w[0].get("perma_locked") is False, str(w))
# live (Rosewood): a yard's fence pieces filled every exit slot -- no door or window reached the agent
lua.execute(f"""_FENCES = {{}}
for i = -12, 12 do
    local f = {{ isHoppable = function() return true end, isNorthHoppable = function() return false end,
        isTallHoppable = function() return false end }}
    table.insert(_sq({X} - 1, {Y} + i, 0)._objs, f); table.insert(_FENCES, {{ {X} - 1, {Y} + i, f }})
end""")
st = json.loads(lua.eval("ZBB.State.build(_PLAYER)"))
ex = st["vision"]["exits"]
check("25 fence pieces around Tom: at most 8 reported, and the window still is",
      sum(1 for e in ex if e["type"] == "fence") <= 8 and any(e["type"] == "window" for e in ex),
      str([e["type"] for e in ex]))
lua.execute("""for _, f in ipairs(_FENCES) do local o = _sq(f[1], f[2], 0)._objs
    for i = #o, 1, -1 do if o[i] == f[3] then table.remove(o, i) end end end""")

# containers
lua.execute(f"""
BOX = {{ getType = function() return "crate" end, _items = {{ _food('Base.Apple'), _thing('Base.Nails'), _food('Base.Bread') }},
    setExplored = function(self, v) self._exp = v end }}
BOX.getItems = function() return _list(BOX._items) end
table.insert(_sq({X + 1}, {Y + 1}, 0)._objs, {{ getContainerCount = function() return 1 end,
    getContainerByIndex = function() return BOX end }})
""")
run([{"op": "take_items", "x": X + 1, "y": Y + 1, "filter": {"tags": ["Food"]}}])
check("take_items Food: walk, then one transfer per food item (2), nails left",
      queue_types() == ["ISWalkToTimedAction", "ISInventoryTransferAction", "ISInventoryTransferAction"], str(queue_types()))
r = run([{"op": "take_items", "x": X + 1, "y": Y + 1, "filter": {"items": ["Base.Gun"]}}])
check("take_items nothing matching -> failed 'nothing_matched'", r and r[0].startswith("failed|nothing_matched"), str(r))
run([{"op": "search_container", "x": X + 1, "y": Y + 1}])
check("search_container: walk then ZBBSearchAction", queue_types() == ["ISWalkToTimedAction", "ZBBSearchAction"], str(queue_types()))
lua.execute("_finish(true); _finish(true)")
ev = json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"]
cev = [e for e in ev if e["t"] == "container"]
check("search reports contents as an event and marks it explored",
      cev and cev[0]["items"] == "Base.Apple:1,Base.Nails:1,Base.Bread:1" and lua.eval("BOX._exp") is True, str(cev))
check("...with the count of REAL weapons in it (none here)", cev and cev[0].get("weapons") == 0, str(cev[:1]))

# combat (experimental)
lua.execute(f"""_ZOMBIES = {{ {{ isDead = function() return false end, getZ = function() return 0 end, _prone = false, isProne = function(s) return s._prone end, isKnockedDown = function() return false end, isOnFloor = function() return false end, getOnlineID = function() return 7 end,
    getX = function() return {X} + 1.5 end, getY = function() return {Y} + 0.5 end }} }}""")
tickall = lua.eval("function() ZBB.Cmd.tickAll(_PLAYER) end")


def ticks(n):
    for _ in range(n):
        lua.execute("_MS = _MS + 16; _gameTick()")
        tickall()


lua.execute("_INV = { _thing('Base.BaseballBat') }; _PRIM = _INV[1]; _PRIM._class = 'HandWeapon'")
r = run([{"op": "attack"}])
check("attack -> 'running' ticker, not a queued action", r == ["running|nil"] and queue_types() == [], str(r))
ticks(1)
check("not pressed before the weapon is ready (CombatManager would refuse)", lua.eval("_ATTACKS") == 0)
ticks(10)
check("pressedAttack once when ready, faced the zombie, swing finished -> completed",
      st_of(SEQ[0]) == ["completed|nil"] and lua.eval("_ATTACKS") == 1 and lua.eval("_FACED") == "obj", str(st_of(SEQ[0])))
# user: can Tom tell when a swing connects? CombatManager.attackCollisionCheck
# ends with setLastHitCount(targets hit) on the attacking client
lua.execute('''
_LHC = 0; _HIT_ON_SWING = 1
_PLAYER.setLastHitCount = function(self, n) _LHC = n end
_PLAYER.getLastHitCount = function(self) return _LHC end
_PA0 = _PA0 or _PLAYER.pressedAttack
_PLAYER.pressedAttack = function(self, ...) local r = _PA0(self, ...); if _HIT_ON_SWING ~= nil then _LHC = _HIT_ON_SWING end; return r end
''')
run([{"op": "attack"}])
lua.execute("_R = ZBB.Cmd.tickers[#ZBB.Cmd.tickers]")
ticks(12)
check("a swing that CONNECTS -> its result says hits = 1", lua.eval("_R.hits") == 1, str(lua.eval("_R.hits")))
lua.execute("_HIT_ON_SWING = 0")
run([{"op": "attack"}]); lua.execute("_R = ZBB.Cmd.tickers[#ZBB.Cmd.tickers]"); ticks(12)
check("...a MISS -> hits = 0", lua.eval("_R.hits") == 0, str(lua.eval("_R.hits")))
lua.execute("_HIT_ON_SWING = nil")
run([{"op": "attack"}]); lua.execute("_R = ZBB.Cmd.tickers[#ZBB.Cmd.tickers]"); ticks(12)
check("...no collision check at all -> hits = -1 (reset before every swing)", lua.eval("_R.hits") == -1, str(lua.eval("_R.hits")))
lua.execute("_PLAYER.setLastHitCount = nil; _PLAYER.getLastHitCount = nil; _PLAYER.pressedAttack = _PA0; _ATTACKS = 1")
# live (user): out of a door with a zombie on his LEFT, Tom swung straight ahead
lua.execute('''_FWD = { x = 0, y = 1 }
_PLAYER.getForwardDirection = function() return { getX = function() return _FWD.x end, getY = function() return _FWD.y end } end
_ATTACKS = 0''')
run([{"op": "attack"}]); ticks(10)
check("zombie to the EAST, Tom facing SOUTH -> no swing yet (turning first)", lua.eval("_ATTACKS") == 0)
lua.execute("_FWD = { x = 1, y = 0 }"); ticks(10)
check("...facing it now -> swings", lua.eval("_ATTACKS") == 1 and st_of(SEQ[0]) == ["completed|nil"], str(st_of(SEQ[0])))
lua.execute("_FWD = { x = 0, y = 1 }; _ATTACKS = 0")
run([{"op": "attack"}]); ticks(70)
check("...never turns (stuck) -> swings anyway after 0.8 s, not forever waiting", lua.eval("_ATTACKS") == 1)
# live (2nd footwork check): 7 of 9 weapon swings missed from up to 2.0 tiles;
# a kitchen knife reaches 0.9
lua.execute("_PLAYER.getForwardDirection = nil; _ATTACKS = 0; _QUEUE = {}; _QOBJ.current = nil")
lua.execute("_PRIM.getMaxRange = function() return 0.9 end")
run([{"op": "attack"}]); ticks(10)
check("a knife (range 0.9) and the zombie 1.5 tiles away -> no swing from there", lua.eval("_ATTACKS") == 0)
lua.execute(f"_ZOMBIES[1].getX = function() return {X} + 0.8 end"); ticks(10)
check("...inside its reach -> swings", lua.eval("_ATTACKS") == 1, str(lua.eval("_ATTACKS")))
check("weaponReach: 90 % of the weapon's range", abs(lua.eval("ZBB.Ops.weaponReach(_PLAYER)") - 0.81) < 0.01)
lua.execute(f"_PRIM.getMaxRange = function() return 2.3 end; _ZOMBIES[1].getX = function() return {X} + 1.5 end; _QUEUE = {{}}; _QOBJ.current = nil")
lua.execute("_PLAYER.getForwardDirection = nil; _ATTACKS = 0; _PRIM = nil")
# live: 24 of 27 shoves missed -- a zombie at 2-3 tiles got shoved at the air
lua.execute(f"_ZOMBIES[1].getX = function() return {X} + 2.6 end; _ZOMBIES[1].getCurrentSquare = function() return _sq({X} + 2, {Y}, 0) end; _QUEUE = {{}}; _QOBJ.current = nil")
run([{"op": "shove"}]); ticks(5)
check("shove at a zombie 2.6 tiles away -> NOT a shove at the air (waits for it / steps in)",
      lua.eval("_ATTACKS") == 0, str(lua.eval("_ATTACKS")))
ticks(40)
check("...steps toward it (a walk queued)", "ISWalkToTimedAction" in queue_types(), str(queue_types()))
lua.execute(f"_ZOMBIES[1].getX = function() return {X} + 1.2 end"); ticks(10)
check("...in reach -> shoves it", lua.eval("_ATTACKS") == 1, str(lua.eval("_ATTACKS")))
# live (loop check 10): 48 shoves waited 4.5 s each for a zombie that never came
lua.execute(f"_ZOMBIES[1].getX = function() return {X} + 2.6 end; _QUEUE = {{}}; _QOBJ.current = nil; _ATTACKS = 0")
run([{"op": "shove"}]); lua.execute("_R = ZBB.Cmd.tickers[#ZBB.Cmd.tickers]"); ticks(170)
check("a shove whose target never comes into reach gives up after ~2.5 s (not 4.5) and counts as a miss",
      st_of(SEQ[0]) == ["failed|target_never_in_reach"] and lua.eval("_R.hits") == 0 and lua.eval("_ATTACKS") == 0,
      str((st_of(SEQ[0]), lua.eval("_R.hits"))))
lua.execute(f"_ZOMBIES[1].getX = function() return {X} + 1.5 end; _QUEUE = {{}}; _QOBJ.current = nil; _ATTACKS = 1")
_PRIM_RESTORE = True
lua.execute("_PRIM = _INV[1]")
lua.execute("_PRIM = nil; _AIMTICKS = 0")
run([{"op": "attack"}]); ticks(10)
check("attack with empty hands -> a shove, said so", st_of(SEQ[0]) == ["completed|no_weapon_shoved_instead"]
      and lua.eval("_ATTACKS") == 2, str(st_of(SEQ[0])))
check("doShove reset after the swing", lua.eval("_SHOVE") is False)
lua.execute(f"_PRIM = _INV[1]; _AIMTICKS = 0; _ZOMBIES[1].getX = function() return {X} + 3 end")
run([{"op": "attack"}]); ticks(5)
check("attack at 3 tiles: accepted, aims, waits for it to close (no swing yet)",
      st_of(SEQ[0]) == ["running|nil"] and lua.eval("_ATTACKS") == 2, str(st_of(SEQ[0])))
lua.execute(f"_ZOMBIES[1].getX = function() return {X} + 1.5 end"); ticks(10)
check("...swings once it is in reach", st_of(SEQ[0]) == ["completed|nil"] and lua.eval("_ATTACKS") == 3, str(st_of(SEQ[0])))
# an unaware zombie at 3 tiles never comes: after 0.5 s Tom walks to it
lua.execute(f"""_ATTACKS = 3; _AIMTICKS = 0; _ZOMBIES[1].getX = function() return {X} + 3 end
_ZOMBIES[1].getCurrentSquare = function() return _sq({X} + 3, {Y}, 0) end""")
run([{"op": "attack"}])
for _ in range(40): lua.execute("_MS = _MS + 16; _gameTick()"); tickall()
check("attack: target not closing -> walks to it (one walk queued), no swing yet",
      queue_types() == ["ISWalkToTimedAction"] and lua.eval("_ATTACKS") == 3 and st_of(SEQ[0]) == ["running|nil"],
      str((queue_types(), st_of(SEQ[0]))))
lua.execute(f"_ZOMBIES[1].getX = function() return {X} + 1.5 end"); ticks(10)
check("...arrives in reach: walk cancelled, swings, completed",
      queue_types() == [] and lua.eval("_ATTACKS") == 4 and st_of(SEQ[0]) == ["completed|nil"], str(st_of(SEQ[0])))
lua.execute("_ATTACKS = 2; _PRIM = nil")
lua.execute(f"_ZOMBIES[1].getX = function() return {X} + 9 end")
r = run([{"op": "attack"}])
check("attack out of reach -> failed, no swing", r[0].startswith("failed|target_out_of_reach") and lua.eval("_ATTACKS") == 2, str(r))
run([{"op": "shove"}]); ticks(10)
check("shove -> pressedAttack with doShove, completed", st_of(SEQ[0]) == ["completed|nil"] and lua.eval("_ATTACKS") == 3,
      str(st_of(SEQ[0])))
lua.execute("_MELEE_DELAY = 1")
run([{"op": "shove"}]); ticks(5)
check("shove waits while the melee delay runs (no swing yet)", lua.eval("_ATTACKS") == 3
      and st_of(SEQ[0]) == ["running|nil"], str(st_of(SEQ[0])))
lua.execute("_MELEE_DELAY = 0"); ticks(10)
check("...then shoves once the delay is over", lua.eval("_ATTACKS") == 4 and st_of(SEQ[0]) == ["completed|nil"],
      str(st_of(SEQ[0])))
lua.execute("_NO_H2H = true")
run([{"op": "shove"}]); ticks(3)
check("shove when hand-to-hand is not authorized -> failed, no swing",
      st_of(SEQ[0]) == ["failed|hand_to_hand_not_authorized"] and lua.eval("_ATTACKS") == 4, str(st_of(SEQ[0])))
lua.execute("_NO_H2H = nil; _ATTACKS = 3")
lua.execute(f"_PRIM = _INV[1]; _AIMTICKS = 0; _READY_AFTER = 99999; _ZOMBIES[1].getX = function() return {X} + 1.5 end")
run([{"op": "attack", "target": 7}])
seq_fail = SEQ[0]
for _ in range(120): lua.execute("_MS = _MS + 16; _gameTick()"); tickall()
check("weapon never ready within 1.5 s -> failed 'weapon_never_ready', no swing",
      st_of(seq_fail) == ["failed|weapon_never_ready"] and lua.eval("_ATTACKS") == 3, str(st_of(seq_fail)))
lua.execute("_READY_AFTER = 2")

# STOMP (user, live: Tom stood off while knocked-down zombies got back up)
lua.execute(f"""_ATTACKS = 0; _PRIM = nil; _QUEUE = {{}}; _QOBJ.current = nil
_ZOMBIES[1]._prone = true
_ZOMBIES[1].getX = function() return {X} + 2.5 end
_ZOMBIES[1].getCurrentSquare = function() return _sq({X} + 2, {Y}, 0) end""")
run([{"op": "stomp"}]); ticks(5)
check("stomp: downed zombie 2.5 tiles away -> walks to it first, no blow yet",
      queue_types() == ["ISWalkToTimedAction"] and lua.eval("_ATTACKS") == 0 and st_of(SEQ[0]) == ["running|nil"],
      str((queue_types(), st_of(SEQ[0]))))
lua.execute(f"_ZOMBIES[1].getX = function() return {X} + 1.0 end"); ticks(10)
check("...in reach: walk cancelled, one stomp (shove path, unarmed), completed 'stomp'",
      queue_types() == [] and lua.eval("_ATTACKS") == 1 and st_of(SEQ[0]) == ["completed|stomp"], str(st_of(SEQ[0])))
# live (user): shoved it down, then never stepped in (0.1 tiles in 4 s; it got up).
# The walk was queued while the shove still played -- and died -- and never retried.
lua.execute(f"""_ATTACKS = 0; _QUEUE = {{}}; _QOBJ.current = nil; _ZOMBIES[1].getX = function() return {X} + 2.5 end
_MELEE_DELAY = 5""")
run([{"op": "stomp"}]); ticks(5)
check("stomp right after the shove (still recovering) -> no walk queued yet (it would die)",
      queue_types() == [] and st_of(SEQ[0]) == ["running|nil"], str((queue_types(), st_of(SEQ[0]))))
lua.execute("_MELEE_DELAY = 0"); ticks(2)
check("...recovered -> steps in to it", queue_types() == ["ISWalkToTimedAction"], str(queue_types()))
lua.execute("_QUEUE = {}; _QOBJ.current = nil"); ticks(2)
check("...the step ended short (walk gone, still 2.5 away) -> walks again", queue_types() == ["ISWalkToTimedAction"],
      str(queue_types()))
lua.execute(f"_ZOMBIES[1].getX = function() return {X} + 1.0 end"); ticks(10)
check("...in reach -> stomps", lua.eval("_ATTACKS") == 1 and st_of(SEQ[0]) == ["completed|stomp"], str(st_of(SEQ[0])))
lua.execute("ZBB.Reflex.noDmgBan[7] = getTimestampMs() + 60000")
r = run([{"op": "stomp"}])
check("stomp at one T0 gave up on for no damage (crawler, c21 death) -> failed 'no_damage_target'",
      r == ["failed|no_damage_target"], str(r))
lua.execute("ZBB.Reflex.noDmgBan[7] = nil")
lua.execute("_ZOMBIES[1]._prone = false")
r = run([{"op": "stomp"}])
check("stomp with no downed zombie -> failed 'no_downed_target'", r == ["failed|no_downed_target"], str(r))
lua.execute(f"_ZOMBIES[1]._prone = true; _ZOMBIES[1].getX = function() return {X} + 2.5 end")
run([{"op": "stomp"}]); ticks(3)
lua.execute("_ZOMBIES[1]._prone = false"); ticks(3)
check("it gets up mid-approach -> stomp ends 'target_stood_up' (the reflex re-plans: attack)",
      st_of(SEQ[0]) == ["completed|target_stood_up"] and queue_types() == [], str(st_of(SEQ[0])))
# user (live): after a shove Tom stepped in to the zombie's FEET; the stomps never landed
import math as _m2
lua.execute(f"""_ATTACKS = 0; _QUEUE = {{}}; _QOBJ.current = nil
_ZOMBIES[1]._prone = true
_ZOMBIES[1].getX = function() return {X} + 2.5 end
_ZOMBIES[1].getForwardDirection = function() return {{ getX = function() return -1 end, getY = function() return 0 end }} end
_ZOMBIES[1].isFallOnFront = function() return false end""")
run([{"op": "stomp"}]); ticks(5)
_hx = _m2.floor(X + 2.5 + 1.1 + 0.6)
check("stomp: on its BACK, facing Tom -> the head is on the FAR side: walks past it to the head end",
      queue_types() == ["ISWalkToTimedAction"] and lua.eval("_QUEUE[1]._sq._x") == _hx and lua.eval("_ATTACKS") == 0,
      str((queue_types(), lua.eval("_QUEUE[1] and _QUEUE[1]._sq._x"), _hx)))
lua.execute(f"""_ATTACKS = 0; _QUEUE = {{}}; _QOBJ.current = nil
_ZOMBIES[1].getX = function() return {X} + 1.6 end
_ZOMBIES[1].getForwardDirection = function() return {{ getX = function() return 1 end, getY = function() return 0 end }} end""")
run([{"op": "stomp"}]); ticks(10)
check("...feet 1.6 tiles off but the HEAD 0.5 from Tom -> stomps where he stands (no walk to the feet)",
      lua.eval("_ATTACKS") >= 1 and queue_types() == [] and st_of(SEQ[0]) == ["completed|stomp"],
      str((st_of(SEQ[0]), queue_types(), lua.eval("_ATTACKS"))))
lua.execute(f"""_ATTACKS = 0; _QUEUE = {{}}; _QOBJ.current = nil
_ZOMBIES[1].isFallOnFront = function() return true end""")
run([{"op": "stomp"}]); ticks(5)
check("...the same one FACE-DOWN (head ahead of it, 2.7 off) -> walks to the head end instead",
      queue_types() == ["ISWalkToTimedAction"] and lua.eval("_QUEUE[1]._sq._x") == _m2.floor(X + 1.6 + 1.1 + 0.6)
      and lua.eval("_ATTACKS") == 0, str((queue_types(), lua.eval("_QUEUE[1] and _QUEUE[1]._sq._x"))))
# Issue 2 (user, 2026-12-02): a miss moves the head guess -- aim 1 is the other end
lua.execute("_ATTACKS = 0; _QUEUE = {}; _QOBJ.current = nil")
run([{"op": "stomp", "aim": 1}]); ticks(10)
check("AIM: the same face-down one, aim 1 (the OTHER end, 0.5 from Tom) -> stomps where he stands",
      lua.eval("_ATTACKS") >= 1 and st_of(SEQ[0]) == ["completed|stomp"],
      str((st_of(SEQ[0]), queue_types(), lua.eval("_ATTACKS"))))
lua.execute("_ATTACKS = 0; _QUEUE = {}; _QOBJ.current = nil")
run([{"op": "stomp", "aim": 2}]); ticks(5)
check("...aim 2 (fell sideways) -> walks to a square off the body's axis",
      queue_types()[-1:] == ["ISWalkToTimedAction"] and lua.eval("_QUEUE[#_QUEUE]._sq._y") != int(Y) and lua.eval("_ATTACKS") == 0,
      str((queue_types(), lua.eval("_QUEUE[#_QUEUE] and _QUEUE[#_QUEUE]._sq._y"), int(Y))))
check("...an aim outside 0-3 is refused by the bridge", run([{"op": "stomp", "aim": 4}]) == ["rejected|action[0] out_of_bounds:aim"],
      str(st_of(SEQ[0])))
# STOMP REACH (user, c15 validation: "failing to stomp and move a half step then stomp
# the ground"): armed waist stance 0.65 from the root, the head guess 1.75 off on the far side
lua.execute(f"""_SAVEZ = {{ _ZOMBIES[1].getX, _ZOMBIES[1].getForwardDirection, _ZOMBIES[1].isFallOnFront, _PRIM, _INV }}
_ATTACKS = 0; _QUEUE = {{}}; _QOBJ.current = nil
_INV = {{ _thing('Base.BaseballBat') }}; _PRIM = _INV[1]; _PRIM._class = 'HandWeapon'
_ZOMBIES[1]._prone = true
_SAVEZ[6] = _ZOMBIES[1].getY
_ZOMBIES[1].getX = function() return _PLAYER:getX() + 0.65 end
_ZOMBIES[1].getY = function() return _PLAYER:getY() end
_ZOMBIES[1].getForwardDirection = function() return {{ getX = function() return -1 end, getY = function() return 0 end }} end
_ZOMBIES[1].isFallOnFront = function() return false end""")
run([{"op": "stomp", "waist": True}]); ticks(40)
check("STOMP REACH: armed, at the waist stance (root 0.65, head 1.75) -> ground hit from there, no walk",
      lua.eval("_ATTACKS") >= 1 and "ISWalkToTimedAction" not in queue_types() and st_of(SEQ[0])[0].startswith("completed"),
      str((st_of(SEQ[0]), queue_types(), lua.eval("_ATTACKS"))))
lua.execute('_ATTACKS = 0; _QUEUE = {}; _QOBJ.current = nil; _ZOMBIES[1].getCurrentState = function() return "zombie.ai.states.StaggerBackState@1" end')
run([{"op": "stomp", "waist": True}]); ticks(10)
_a0 = lua.eval("_ATTACKS")
ticks(60)
check("...still staggering back -> waits (no swing in 160 ms), then swings once STAGGER_WAIT_MS is out",
      _a0 == 0 and lua.eval("_ATTACKS") >= 1 and "ISWalkToTimedAction" not in queue_types(),
      str((_a0, lua.eval("_ATTACKS"), st_of(SEQ[0]), queue_types())))
def run_now(actions):   # issued at the mock clock (long tick runs outlive NOW + ttl)
    SEQ[0] += 1
    lua.execute("_QUEUE = {}; _QOBJ.current = nil")
    proc(json.dumps(env(actions, seq=SEQ[0], issued_ms=int(lua.eval("_MS")))))
    return st_of(SEQ[0])


# #51 take filter tags: Medicine = FirstAid but not a bandage; Key = a Key item
check("TAGS Medicine: pills (FirstAid) yes, a bandage (FirstAid) no, junk no",
      lua.eval("ZBB.Ops.TAGS.Medicine(_thing('Base.Pills', { cat = 'FirstAid' }))") is True
      and lua.eval("ZBB.Ops.TAGS.Medicine(_thing('Base.Bandage', { cat = 'FirstAid', bandage = true }))") is False
      and lua.eval("ZBB.Ops.TAGS.Medicine(_thing('Base.Spoon'))") is False)

# #4 GROUND TACTIC settle: still falling -> orig swings, settle waits it out
lua.execute("_MS_GT = _MS")   # restored after: later tests issue at NOW
for _tac in ("orig", "settle"):
    lua.execute('_ATTACKS = 0; _QUEUE = {}; _QOBJ.current = nil; ZBB.Ops.GROUND_TACTIC = "%s"; _ZOMBIES[1].getCurrentState = function() return "zombie.ai.states.ZombieFallDownState@1" end' % _tac)
    run_now([{"op": "stomp", "waist": True}]); ticks(10)
    _a0 = lua.eval("_ATTACKS")
    check("GROUND TACTIC %s: armed, the zombie still falling -> %s" % (_tac, "swings at once" if _tac == "orig" else "waits (no swing in 100 ms)"),
          (_a0 >= 1) == (_tac == "orig"), str((_a0, st_of(SEQ[0]))))
    ticks(130)
check("...settle: swings once SETTLE_WAIT_MS is out", lua.eval("_ATTACKS") >= 1, str((lua.eval("_ATTACKS"), st_of(SEQ[0]))))
# #4 GROUND TACTIC far: at the radial stance but the head guess 0.45 off -> walk round to the feet side
lua.execute("""_ZOMBIES[1].getCurrentState = nil; _ZOMBIES[1].getForwardDirection = function() return { getX = function() return 1 end, getY = function() return 0 end } end""")
lua.execute("_SAVEPF = ISPathFindAction; ISPathFindAction = { pathToLocationF = function(self, p, x, y, z) return { Type = 'ISPathFindAction', _fx = x, _fy = y } end }")
for _tac in ("orig", "far"):
    lua.execute('_ATTACKS = 0; _QUEUE = {}; _QOBJ.current = nil; ZBB.Ops.GROUND_TACTIC = "%s"' % _tac)
    run_now([{"op": "stomp", "waist": True}]); ticks(10)
    _a0, _q = lua.eval("_ATTACKS"), queue_types()
    if _tac == "orig":
        check("GROUND TACTIC orig: radial stance, head guess 0.45 off -> swings from there", _a0 >= 1, str((_a0, _q)))
    else:
        _gx = lua.eval("_QUEUE[#_QUEUE] and (_QUEUE[#_QUEUE]._fx or (_QUEUE[#_QUEUE]._sq and _QUEUE[#_QUEUE]._sq._x))")
        check("...far: no swing, walks round to the feet side (past the root, away from the head)",
              _a0 == 0 and len(_q) >= 1 and _gx is not None and _gx >= lua.eval("_PLAYER:getX()") + 0.65,
              str((_a0, _q, _gx, lua.eval("_PLAYER:getX()"))))
lua.execute('ZBB.Ops.GROUND_TACTIC = "far"')   # the default
lua.execute("ISPathFindAction = _SAVEPF; _MS = _MS_GT")
lua.execute("""_ZOMBIES[1].getCurrentState = nil; _QUEUE = {}; _QOBJ.current = nil
_ZOMBIES[1].getX, _ZOMBIES[1].getForwardDirection, _ZOMBIES[1].isFallOnFront, _PRIM, _INV = _SAVEZ[1], _SAVEZ[2], _SAVEZ[3], _SAVEZ[4], _SAVEZ[5]
_ZOMBIES[1].getY = _SAVEZ[6]""")
lua.execute("_QUEUE = {}; _QOBJ.current = nil")
lua.execute("_ZOMBIES[1].getForwardDirection = nil; _ZOMBIES[1].isFallOnFront = nil; _QUEUE = {}; _QOBJ.current = nil")
lua.execute(f"_ZOMBIES[1]._prone = false; _WALLS['{X + 1},{Y}'] = true; _ZOMBIES[1].getX = function() return {X} + 1.5 end")
r = run([{"op": "attack"}])
check("attack (no id) ignores a zombie behind a wall -> failed 'no_target'", r == ["failed|no_target"], str(r))
lua.execute("_WALLS = {}")

lua.execute(f"_ZOMBIES[1].getX = function() return {X} + 25 end")
vis = json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["vision"]
check("state: nearest_zombie reported beyond the 21x21 window (25 tiles), counted within 30",
      vis["nearest_zombie"] and abs(vis["nearest_zombie"]["dist"] - 25) < 1 and vis["zombies_within_30"] == 1, str(vis.get("nearest_zombie")))

# run_to sets and clears the running flag
run([{"op": "run_to", "x": X + 5, "y": Y}])
check("run_to sets running while walking", lua.eval("_RUN") is True)
# live: the game clears the force flag on a tick with no move direction
lua.execute("_RUN = false; ZBB.Ops.applyBoost(_PLAYER)")
check("...and RE-ASSERTS force-run every tick while the walk lasts (B42 resets it)", lua.eval("_RUN") is True)
lua.execute("_finish(true)")
check("...and clears it when the walk ends", lua.eval("_RUN") is False)
# user: never turn Tom's back on a zombie -- a walk while aiming is a strafe
lua.execute("_FACED = nil; _AIM = nil; _FAIM = nil; _PLAYER.setForceAim = function(self, v) _FAIM = v end")
lua.execute("_QUEUE = {}; _QOBJ.current = nil; ZBB.Ops.boost = nil")
lua.execute(f"_ZOMBIES = {{ _z0 or {{ isDead = function() return false end, getZ = function() return 0 end, getOnlineID = function() return 5 end, getX = function() return {X} + 2 end, getY = function() return {Y} end }} }}")
run([{"op": "step_to", "x": X - 2, "y": Y, "face": 5}])
lua.execute("_FACED = nil; _AIM = false; _FAIM = false; ZBB.Ops.applyBoost(_PLAYER)")
check("step_to: every tick keeps aiming (force-aim) and FACING the zombie while walking",
      lua.eval("_FACED") == "obj" and lua.eval("_AIM") is True and lua.eval("_FAIM") is True,
      str((lua.eval("_FACED"), lua.eval("_AIM"), lua.eval("_FAIM"))))
check("...and does not run", lua.eval("_RUN") is not True)
lua.execute("_PLAYER.getForwardDirection = function() return { getX = function() return -1 end, getY = function() return 0 end } end; ZBB.Ops.applyBoost(_PLAYER); _PLAYER.getForwardDirection = nil")
check("...the worst facing during the walk is recorded (turned away -> face_min -1)",
      lua.eval("ZBB.Ops.lastStep.faceMin") < -0.9, str(lua.eval("ZBB.Ops.lastStep and ZBB.Ops.lastStep.faceMin")))
lua.execute("_FACED = nil; ZBB.Ops.refaceInUpdate(_PLAYER)")
check("...and re-faces from OnPlayerUpdate too (live: the OnTick re-face lost to the pathfinder)",
      lua.eval("_FACED") == "obj" and lua.eval("ZBB.Ops.boost.facedInUpdate") == 1)
lua.execute("ZBB.Ops.clearBoost(_PLAYER)")
check("...aim released when the step ends", lua.eval("_FAIM") is False and lua.eval("_AIM") is False)
lua.execute("_QUEUE = {}; _QOBJ.current = nil; _ZOMBIES = {}")

# social
r1 = run([{"op": "say", "text": "Heading north."}])
r2 = run([{"op": "say", "text": "Again."}])
check("say -> processSayMessage", r1 == ["completed|nil"] and lua.eval("_SAID[1]") == "Heading north.")
check("second say within 3 s -> failed 'rate_limited'", r2 and r2[0].startswith("failed|rate_limited"), str(r2))
check("emote wavehi -> playEmote", run([{"op": "emote", "name": "wavehi"}]) == ["completed|nil"] and lua.eval("_EMOTE") == "wavehi")
check("emote not in the radial menu -> failed", run([{"op": "emote", "name": "moonwalk"}]) == ["failed|unknown_emote:moonwalk"])

# water from the world: drink at a sink, fill a bottle there
lua.execute(f"""
SINK = {{ _amt = 10, _taint = false, hasWater = function() return true end,
    getFluidAmount = function(self) return self._amt end, isTaintedWater = function(self) return self._taint end }}
table.insert(_sq({X + 2}, {Y - 2}, 0)._objs, SINK)
_DRANK_FROM, _FILLED = nil, nil
ISWorldObjectContextMenu = {{
    onDrink = function(w, o, pn) _DRANK_FROM = o; ISTimedActionQueue.add(_mk("ISWalkToTimedAction")); ISTimedActionQueue.add(_mk("ISTakeWaterAction")) end,
    onTakeWater = function(w, o, list, it, pn) _FILLED = it; ISTimedActionQueue.add(_mk("ISTakeWaterAction")) end }}
""")
run([{"op": "drink", "x": X + 2, "y": Y - 2}])
check("drink at x,y -> vanilla onDrink on the sink, ISTakeWaterAction primary",
      lua.eval("_DRANK_FROM == SINK") and queue_types() == ["ISWalkToTimedAction", "ISTakeWaterAction"], str(queue_types()))
lua.execute("SINK._taint = true")
r = run([{"op": "drink", "x": X + 2, "y": Y - 2}])
check("tainted source refused unless allow_tainted", r and r[0].startswith("failed|tainted"), str(r))
r = run([{"op": "drink", "x": X + 2, "y": Y - 2, "allow_tainted": True}])
check("...allowed with allow_tainted", r and not r[0].startswith("failed"), str(r))
lua.execute("SINK._taint = false")
# user: "it is wash rags under a context menu when clicking on the sink" -> onWashClothing
lua.execute("""_WASHED = nil
ISWorldObjectContextMenu.onWashClothing = function(p, o, soaps, list) _WASHED = { o = o, n = #list }
    ISTimedActionQueue.add(_mk("ISWalkToTimedAction")); for i = 1, #list do ISTimedActionQueue.add(_mk("ISWashClothing")) end end
function _dirty2(t) local x = _thing('Base.' .. t, { bandage = true }); x.getType = function() return t end; return x end
_INV_W = _INV; _INV = {}; for i = 1, 41 do table.insert(_INV, _dirty2('RippedSheetsDirty')) end
SINK._amt = 10000""")
r = run([{"op": "wash_rags", "x": X + 2, "y": Y - 2}])
check("wash_rags AT A SINK: the sink's Wash menu (onWashClothing) with 20 dirty rags (default cap), ISWashClothing x20",
      lua.eval("_WASHED and _WASHED.o == SINK and _WASHED.n") == 20 and queue_types().count("ISWashClothing") == 20,
      str((r, lua.eval("_WASHED and _WASHED.n"), queue_types()[:3])))
run([{"op": "wash_rags", "x": X + 2, "y": Y - 2, "max": 50}])
check("...max 50 -> all 41", lua.eval("_WASHED.n") == 41, str(lua.eval("_WASHED.n")))
lua.execute("SINK._amt = 10")
run([{"op": "wash_rags", "x": X + 2, "y": Y - 2, "max": 50}])
check("...a sink with 10 units (4 a rag) -> 2", lua.eval("_WASHED.n") == 2, str(lua.eval("_WASHED.n")))
lua.execute("SINK._amt = 3")
r = run([{"op": "wash_rags", "x": X + 2, "y": Y - 2}])
check("...3 units -> failed source_low", r and r[0].startswith("failed|source_low"), str(r))
lua.execute("SINK._amt = 10000; SINK._taint = true")
r = run([{"op": "wash_rags", "x": X + 2, "y": Y - 2}])
check("...tainted -> refused (washing needs clean water)", r and r[0].startswith("failed|tainted"), str(r))
lua.execute("SINK._taint = false; SINK._amt = 10; _INV = _INV_W")
lua.execute("_INV = { _thing('Base.WaterBottle', { water = 0.2 }) }")
lua.execute("""_INV[1].getFluidContainer = function() return { isEmpty = function() return false end,
    getCapacity = function() return 1.0 end,
    getSpecificFluidAmount = function(_, f) return f == 'Water' and 0.2 or 0 end } end""")
run([{"op": "fill_water", "x": X + 2, "y": Y - 2}])
check("fill_water -> onTakeWater with the carried bottle", lua.eval("_FILLED == _INV[1]"), str(queue_types()))
lua.execute("_INV = {}")
check("fill_water with nothing to fill -> failed", run([{"op": "fill_water", "x": X + 2, "y": Y - 2}]) == ["failed|no_container_with_room"])
wv = json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["vision"]["water"]
check("state lists the sink in vision.water", wv and wv[0]["x"] == X + 2 and wv[0]["litres"] == 10, str(wv))

# farming: till first (the only way to get a plowed plot)
lua.execute(f"""
_DIGGABLE = {{}}
ISFarmingMenu.canDigHereSquare = function(sq) return _DIGGABLE[sq] == true end
ISFarmingMenu.getShovel = function(p) return nil end
farmingPlot = {{ new = function(self, item, ch) return {{ _item = item,
    isValid = function(self, sq) return not _HANDS_HURT end,
    create = function(self, x, y, z) ISTimedActionQueue.add(_mk("ISPlowAction", {{ _x = x, _y = y }})) end }} end }}
_DIGGABLE[_sq({X + 3}, {Y + 3}, 0)] = true
""")
check("till on concrete -> failed 'cannot_dig_here'",
      (run([{"op": "till", "x": X + 4, "y": Y + 4}]) or [""])[0].startswith("failed|cannot_dig_here"))
run([{"op": "till", "x": X + 3, "y": Y + 3}])
check("till on dirt -> walk then ISPlowAction at that square",
      queue_types() == ["ISWalkToTimedAction", "ISPlowAction"] and lua.eval("_QUEUE[2]._x") == X + 3, str(queue_types()))
lua.execute("_finish(true); _finish(true)")
check("till completes when ISPlowAction performs", st_of(SEQ[0]) == ["completed|nil"], str(st_of(SEQ[0])))
lua.execute("_HANDS_HURT = true")
check("till by hand with hurt hands -> failed", (run([{"op": "till", "x": X + 3, "y": Y + 3}]) or [""])[0].startswith("failed|cannot_dig"))
lua.execute("_HANDS_HURT = nil")
lua.execute(f"""
PLOT = {{ state = "plow" }}
_PLANTS[_sq({X + 2}, {Y + 2}, 0)] = PLOT
_INV = {{ _thing('Base.CarrotSeed') }}
""")
run([{"op": "plant", "seed": "Base.CarrotSeed", "x": X + 2, "y": Y + 2}])
pl = [x for x in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["vision"]["plants"] if x["x"] == X + 2]
check("state lists the plot: plow at X+2,Y+2", pl and pl[0]["state"] == "plow", str(pl))
check("plant: seed item maps to the Carrots seed type", lua.eval("_QUEUE[2] and _QUEUE[2]._kind") == "Carrots", str(queue_types()))
lua.execute("PLOT.state = 'seeded'; PLOT.waterLvl = 40; PLOT.canHarvest = function() return false end")
check("plant on a seeded plot -> failed 'not_plowed'",
      run([{"op": "plant", "seed": "Base.CarrotSeed", "x": X + 2, "y": Y + 2}]) == ["failed|not_plowed"])
check("harvest an unripe plant -> failed 'not_harvestable_yet'",
      run([{"op": "harvest", "x": X + 2, "y": Y + 2}]) == ["failed|not_harvestable_yet"])
lua.execute("_INV = { _thing('Base.WateringCan', { water = 4 }) }")
run([{"op": "water_crop", "x": X + 2, "y": Y + 2}])
check("water_crop: walk, equip the can, water with uses = min(10, ceil(60/10), 5) = 5",
      queue_types() == ["ISWalkToTimedAction", "ISEquipWeaponAction", "ISWaterPlantAction"]
      and lua.eval("_QUEUE[3]._use") == 5, str(queue_types()))

# craft
lua.execute("""_RECIPES = { { getName = function() return "MakePlank" end, getTranslationName = function() return "Make Plank" end,
    isAnySurfaceCraft = function() return false end, _can = true } }""")
run([{"op": "craft", "recipe": "Make Plank", "count": 2}])
check("craft by display name, count 2 -> two handcraft actions queued",
      queue_types() == ["ISHandcraftAction", "ISHandcraftAction"], str(queue_types()))
lua.execute("_RECIPES[1]._can = false; ZBB.Ops.recipes = nil")
check("craft without inputs -> failed 'missing_inputs_or_tools'",
      run([{"op": "craft", "recipe": "MakePlank"}]) == ["failed|missing_inputs_or_tools"])
check("craft unknown recipe -> failed", run([{"op": "craft", "recipe": "Nope"}]) == ["failed|unknown_recipe:Nope"])

# forage is built now (ZBB_OpsForage.lua, tools/test_op_forage.py); with no search manager it says so
r = run([{"op": "forage"}])
check("forage with no search manager -> failed with the reason", r == ["failed|no_search_manager"], str(r))

# nothing in ZBB_Ops may call a walk helper WITHOUT keepActions (the stub raises)
src = open(os.path.join(MOD, "client", "ZBB_Ops.lua"), encoding="utf-8").read()
import re as _re
bad = [m for m in _re.findall(r"luautils\.walkAdj\w*\([^)]*\)", src) if not m.rstrip(")").endswith("true")]
check("every luautils.walkAdj* call passes keepActions=true", bad == [], str(bad))

# ------------------------------------------------------------------ 7 reflex
print("=== 7. T0 reflex layer (task 2.7) ===")
lua.execute(f"""
_MOODS = {{}}
_PLAYER.getMoodles = function() return {{ getMoodleLevel = function(_, k) return _MOODS[k] or 0 end }} end
_QUEUE = {{}}; _QOBJ.current = nil; ZBB.Cmd.tickers = {{}}; ZBB.Cmd.internal = {{}}
ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {{}}; ZBB.Reflex.counts = {{}}; ZBB.Reflex.closeSince = nil
_HEALTH = 100; _PARTS = {{}}; _INV = {{}}; _PRIM = nil
function _z(dx, dy) return {{ isDead = function() return false end, getZ = function() return 0 end, _prone = false, isProne = function(s) return s._prone end, isKnockedDown = function() return false end, isOnFloor = function() return false end, getOnlineID = function() return 1 end,
    getX = function() return {X} + dx end, getY = function() return {Y} + dy end,
    getCurrentSquare = function() return _sq({X} + dx, {Y} + dy, 0) end }} end
""")
reval = lua.eval("function() return ZBB.Reflex.eval(_PLAYER) end")


def reset_reflex(zombies="{}", inv="{}", health=100, moods="{}", prim="nil"):
    lua.execute(f"""_QUEUE = {{}}; _QOBJ.current = nil; ZBB.Cmd.tickers = {{}}; ZBB.Cmd.internal = {{}}
ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {{}}; ZBB.Reflex.closeSince = nil; ZBB.Reflex.fleeBad = {{}}
ZBB.Reflex.hpHist = {{}}; ZBB.Reflex.swingFails = 0; ZBB.Reflex.hits = {{}}; ZBB.Reflex.lastHealth = nil
ZBB.Reflex.futile = {{}}; ZBB.Reflex.fightBan = {{}}; ZBB.Reflex.hitSince = nil; ZBB.Reflex.refusedUntil = {{}}
ZBB.Reflex.hordeUntil = nil; ZBB.Reflex.anchor = nil; ZBB.Reflex.anchorLast = nil; ZBB.Reflex.FLEE_TACTIC = 'orig'; ZBB.Reflex.lookUntil = nil; ZBB.Reflex.looking = false; ZBB.Reflex.wasHorde = false; ZBB.Reflex.stompAim = {{}}; ZBB.Reflex.shoveNoKd = {{}}; ZBB.Reflex.pendingBack = nil; ZBB.Reflex.miss = {{}}
_PLAYER.getSurroundingAttackingZombies = nil; _PLAYER.hasHitReaction = function() return false end
_RUN = nil; _SPRINT = nil
_ZOMBIES = {zombies}; _INV = {inv}; _HEALTH = {health}; _MOODS = {moods}; _PRIM = {prim}; _PARTS = {{}}
_ATTACKS = 0; _AIMTICKS = 0; _SHOVE = false""")



# a zombie 2 tiles away, Tom armed, an agent command in flight
reset_reflex(zombies="{ _z(2, 0) }", inv="{ _thing('Base.BaseballBat') }")
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]")
SEQ[0] += 1
proc(json.dumps(env([{"op": "walk_to", "x": X + 20, "y": Y}], seq=SEQ[0], issued_ms=NOW)))
agent_seq = SEQ[0]
act = reval()
check("zombie within 3, armed -> reflex starts 'attack'", act == "attack", str(act))
check("the agent's walk was preempted -> aborted 'reflex:attack'",
      st_of(agent_seq) == ["aborted|reflex:attack"], str(st_of(agent_seq)))
SEQ[0] += 1
proc(json.dumps(env([{"op": "idle"}], seq=SEQ[0], issued_ms=NOW)))
check("while fighting, a new agent command is rejected 'reflex_active:attack'",
      st_of(SEQ[0]) == ["rejected|reflex_active:attack"], str(st_of(SEQ[0])))
ev = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex"]
check("reflex event logged with latency <= 200 ms (detected and acted in the same 100 ms tick)",
      ev and ev[-1]["act"] == "attack" and ev[-1]["latency_ms"] <= 200, str(ev))
check("re-evaluating mid-fight does not restart the attack", reval() is None)
ticks(10)
check("the attack ticker swung (pressedAttack) and completed",
      lua.eval("_ATTACKS") == 1 and lua.eval("ZBB.Reflex.current.r.status") == "completed")
check("...zombie still there -> next eval attacks again", reval() == "attack")
ev = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex"]
check("a CONTINUING fight reports no new latency (latency is per engagement; live run 1 showed 2765 ms)",
      ev and "latency_ms" not in ev[-1], str(ev))

reset_reflex(zombies="{ _z(2, 0) }")
check("zombie within 3, unarmed -> 'shove'", reval() == "shove")

reset_reflex(zombies="{ _z(2, 0), _z(5, 1) }", health=20)
act = reval()
qt = queue_types()
check("zombie within 3, another behind it, health 20 -> 'flee' (run_to queued)", act == "flee" and qt == ["ISWalkToTimedAction"], str((act, qt)))
fx = lua.eval("_QUEUE[1] and _QUEUE[1]._sq._x")
check("flee runs AWAY from the zombie (zombie at +x, target x < Tom's)", fx is not None and fx < X, str(fx))
# live (stomp-cap run): fast shamblers (Speed=2) kept up with a jog; 2 deaths
check("flee SPRINTS (fast shamblers keep up with a jog)", lua.eval("_SPRINT") is True and lua.eval("_RUN") is not True,
      str((lua.eval("_SPRINT"), lua.eval("_RUN"))))
# live: the same unreachable flee square was chosen 10 times in a row, each
# walk "stopped" one tick later
d1 = lua.eval("ZBB.Reflex.current.dest")
lua.execute("ZBB.Reflex.current.r.status = 'failed'; ZBB.Reflex.current.r.reason = 'stopped'; _MS = _MS + 100; _QUEUE = {}; ZBB.State.events = {}")
act = reval()
d2 = lua.eval("ZBB.Reflex.current and ZBB.Reflex.current.dest")
check("a flee that fails at once bans its square: the next flee picks another", act == "flee" and d2 and d2 != d1,
      str((act, d1, d2)))
ends = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex_end"]
check("reflex_end carries the action's duration as dur_ms (ms is the event timestamp)",
      ends and ends[0].get("dur_ms") == 100, str(ends[:1]))
lua.execute("_MS = _MS + 9000")
check("...the ban expires after 8 s", lua.eval("(function() local b = ZBB.Reflex.fleeBad['" + d1 + "']; return b ~= nil and _MS >= b end)()") is True)
# live (force-run check): flees queued mid-swing died on their first tick (37, up to 11 in a row)
reset_reflex(zombies="{ _z(2, 0), _z(5, 1) }", health=20)
lua.execute("_SWING = 1")
check("MID-SWING with a reason to flee -> waits (no walk queued that would die on tick 1)",
      reval() is None and queue_types() == [], str(queue_types()))
lua.execute("_SWING = 0")
check("...swing over -> flees", reval() == "flee")
# soak 4: every failed flee / never-started swing was during hitReact=Bite
reset_reflex(zombies="{ _z(2, 0), _z(5, 1) }", health=20)
lua.execute("_PLAYER.hasHitReaction = function() return true end")
check("IN A BITE REACTION with a reason to flee -> waits (nothing queued)",
      reval() is None and queue_types() == [], str(queue_types()))
lua.execute("_PLAYER.hasHitReaction = function() return false end")
check("...reaction over -> flees", reval() == "flee")
reset_reflex(zombies="{ _z(2, 0) }", inv="{ _thing('Base.BaseballBat') }", health=90)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; _PLAYER.hasHitReaction = function() return true end")
check("...and no swing is started during it either", reval() is None)
lua.execute("_MS = _MS + 3100")
check("...a reaction flag stuck over 3 s does not freeze T0 (swings anyway)", reval() == "attack")
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.hitSince = nil")
lua.execute("_PLAYER.hasHitReaction = function() return false end")
check("...then it swings", reval() == "attack")
reset_reflex(zombies="{ _z(2, 0), _z(5, 1), _z(6, -1) }", health=20, moods="{ ENDURANCE = 2 }")
check("tired (endurance moodle 2), a horde of 3 -> flee SPRINTS (crowd loop: jog legs let a group close 41% of the time)",
      reval() == "flee" and lua.eval("_SPRINT") is True, str((lua.eval("_SPRINT"), lua.eval("_RUN"))))
def last_reflex():
    ev = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex"]
    return ev[-1] if ev else {}

# sprint v1: tired, every flee a jog with 2-3 zombies 1.4-2.7 tiles behind; bitten from behind each time
reset_reflex(zombies="{ _z(2, 0), _z(5, 1) }", health=20, moods="{ ENDURANCE = 2 }")
check("TIRED, two zombies, one within 3, low health -> face them (shove 'tired_stand'), no jog-flee",
      reval() == "shove" and last_reflex().get("why") == "tired_stand", str(last_reflex()))
reset_reflex(zombies="{ _z(2, 0), _z(5, 1) }", inv="{ _thing('Base.BaseballBat') }", health=20, moods="{ ENDURANCE = 2 }")
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]")
check("...armed -> attack 'tired_stand'", reval() == "attack" and last_reflex().get("why") == "tired_stand", str(last_reflex()))
reset_reflex(zombies="{ _z(2, 0), _z(5, 1) }", health=20)
check("...NOT tired -> flees (sprinting) as before", reval() == "flee" and lua.eval("_SPRINT") is True, str(last_reflex()))
reset_reflex(zombies="{ _z(2, 0), _z(-2, 0) }", health=20, moods="{ ENDURANCE = 2 }")
check("...tired but FLANKED (one would be behind him anyway) -> flee", reval() == "flee", str(last_reflex()))
# unarmed sprint u7: tired, 3 parts bleeding, a pack of 2-3 kept pace with every jog -> bled out
reset_reflex(zombies="{ _z(2, 0), _z(5, 1) }", health=20, moods="{ ENDURANCE = 2 }")
lua.execute("_PARTS = { _bpart({ bleed = true }) }")
_k = reval()
check("TIRED and BLEEDING, two zombies, one within 3 -> no tired_stand: flee, SPRINTING (bleed burst)",
      _k == "flee" and lua.eval("_SPRINT") is True, str((_k, last_reflex(), lua.eval("_SPRINT"))))
reset_reflex(zombies="{ _z(4, 0), _z(5, 1), _z(6, -1) }", health=40, moods="{ ENDURANCE = 2 }")
lua.execute("_PARTS = { _bpart({ bleed = true }) }")
check("...tired, bleeding, a horde of 3 -> the flee sprints (not a jog)", reval() == "flee"
      and lua.eval("_SPRINT") is True, str((lua.eval("_SPRINT"), lua.eval("_RUN"))))
reset_reflex(zombies="{ _z(2, 0), _z(5, 1) }", health=20, moods="{ ENDURANCE = 4 }")
lua.execute("_PARTS = { _bpart({ bleed = true }) }")
check("...EXHAUSTED (moodle 4, cannot sprint), bleeding -> tired_stand as before",
      reval() == "shove" and last_reflex().get("why") == "tired_stand", str(last_reflex()))
# soak 5 death 3: one pursuer cut 3 bandages short while the head bite bled him out;
# fleeing turns his back (rear bites are never defended). ONE zombie, none other in sight: face it
reset_reflex(zombies="{ _z(2, 0) }", health=20)
check("LONE zombie within 3, health 20, unarmed -> shove it, not a low-health flee", reval() == "shove", str(last_reflex()))
reset_reflex(zombies="{ _z(2, 0) }", inv="{ _thing('Base.BaseballBat') }", health=20)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]")
check("...armed -> attack it", reval() == "attack", str(last_reflex()))
reset_reflex(zombies="{ _z(2, 0), _z(9, 3) }", health=20)
check("...a second one with a clear line within 12 -> flee (low_health) as before", reval() == "flee"
      and last_reflex().get("why") == "low_health", str(last_reflex()))

# live (no-clear check): health drained 100 -> 39 in 2 min, a zombie on Tom,
# no single eval drop >= 0.5 so taking_hits never fired
reset_reflex(zombies="{ _z(2, 0) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]")
acts = []
for i in range(1, 31):                 # -0.3 per 0.5 s = 9 in 15 s
    lua.execute(f"_HEALTH = {100 - 0.3 * i}; _MS = _MS + 500; ZBB.Reflex.current = nil")
    acts.append(reval())
check("a SLOW health drain (0.3 per 0.5 s) with a zombie close -> flee 'health_draining'",
      "flee" in acts and acts[:20].count("flee") == 0, str(acts))
ev = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex" and e.get("act") == "flee"]
check("...the event says why", ev and ev[-1].get("why") == "health_draining", str(ev[-1:]))
reset_reflex(zombies="{ _z(8, 0) }", health=100)
for i in range(1, 31):
    lua.execute(f"_HEALTH = {100 - 0.3 * i}; _MS = _MS + 500; ZBB.Reflex.current = nil")
    reval()
check("...the same drain with no zombie close -> no flee (bleeding is housekeeping)",
      lua.eval("ZBB.Reflex.current") is None or lua.eval("ZBB.Reflex.current.kind") != "flee")
# soak 5 death 3: the drain was his own bleeding, one zombie on him -> fight it, do not run
reset_reflex(zombies="{ _z(2, 0) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; _PARTS = { _bpart({ bleed = true }) }")
acts = []
for i in range(1, 31):
    lua.execute(f"_HEALTH = {100 - 0.3 * i}; _MS = _MS + 500; ZBB.Reflex.current = nil")
    acts.append(reval())
lua.execute("_PARTS = {}")
check("...the same drain while BLEEDING with ONE zombie on him -> keeps fighting it (no flee)",
      "flee" not in acts and "attack" in acts, str(acts))
# c10 s2 death: bleeding, one standing on him, one DOWN at 3 -> still no draining flee
reset_reflex(zombies="{ _z(2, 0), _z(-3, 0) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; _PARTS = { _bpart({ bleed = true }) }; _ZOMBIES[2]._prone = true")
whys = []
for i in range(1, 31):
    lua.execute(f"_HEALTH = {100 - 0.3 * i}; _MS = _MS + 500; ZBB.Reflex.current = nil")
    reval(); whys.append(last_reflex().get("why"))
lua.execute("_PARTS = {}")
check("...BLEEDING, one standing on him and one DOWN (c10 s2) -> no 'health_draining' flee",
      "health_draining" not in whys, str(whys))
# live: 10+ swings in a row 'swing_never_started' while being eaten
reset_reflex(zombies="{ _z(2, 0) }", inv="{ _thing('Base.BaseballBat') }", health=90)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]")
acts = []
for i in range(4):
    acts.append(reval())
    lua.execute("ZBB.Reflex.current.r.status = 'failed'; ZBB.Reflex.current.r.reason = 'swing_never_started (x)'; _MS = _MS + 1000")
check("3 swings in a row that never start -> flee 'cant_swing' (the 4th eval)",
      acts == ["attack", "attack", "attack", "flee"], str(acts))
check("...and the count resets when the flee starts", lua.eval("ZBB.Reflex.swingFails") == 0)
reset_reflex(zombies="{ _z(2, 0) }", inv="{ _thing('Base.BaseballBat') }", health=90)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]")
acts = []
for st in ("failed", "failed", "completed", "failed", "failed"):
    acts.append(reval())
    lua.execute(f"ZBB.Reflex.current.r.status = '{st}'; ZBB.Reflex.current.r.reason = 'swing_never_started (x)'; _MS = _MS + 1000")
acts.append(reval())
check("...a swing that lands in between resets the count (no flee)", "flee" not in acts, str(acts))
check("O.pose describes the body without erroring", "hitReact=" in lua.eval("ZBB.Ops.pose(_PLAYER)"))

# user: 6 swings that do not connect -> sidestep (facing it), re-engage;
# 6 more -> give up on it (retarget / loot / leave), backing away facing it
def swing_end(hits):
    lua.execute(f"if ZBB.Reflex.current then ZBB.Reflex.current.r.status = 'completed'; ZBB.Reflex.current.r.hits = {hits} end; _MS = _MS + 900")

reset_reflex(zombies="{ _z(1, 0) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.Reflex.miss = {}; _RI2 = _RI2 or ZBB.Cmd.runInternal; ZBB.Cmd.runInternal = function(p, a) _LASTA = a; return _RI2(p, a) end")
acts = []
for i in range(7):
    a_ = reval(); acts.append(a_)
    if a_ == "attack":
        swing_end(0)
check("6 misses in a row at one zombie -> the 7th eval SIDESTEPS (not a 7th swing)",
      acts[:6] == ["attack"] * 6 and acts[6] == "sidestep", str(acts))
check("...a step_to that keeps facing that zombie", lua.eval("_LASTA.op") == "step_to" and lua.eval("_LASTA.face") == 1,
      str((lua.eval("_LASTA.op"), lua.eval("_LASTA.face"))))
check("...the zombie is still close, but no swing cuts the step short", reval() is None)
lua.execute("ZBB.Reflex.current.r.status = 'completed'; ZBB.Reflex.pendingSide = 1; _ZOMBIES[1]._prone = true; ZBB.Reflex.stompBan = {}; ZBB.Reflex.noDmgBan = {}; ZBB.Reflex.pendingBack = nil")
check("...a sidestep still pending but the zombie is DOWN -> stomp it first", reval() == "stomp")
lua.execute("ZBB.Reflex.current.r.status = 'completed'; ZBB.Reflex.pendingSide = nil; _ZOMBIES[1]._prone = false; ZBB.Reflex.current = { kind = 'sidestep', r = { status = 'running' }, t = _MS }")
lua.execute("ZBB.Reflex.current.r.status = 'completed'; _MS = _MS + 500")
acts = []
for i in range(7):
    a_ = reval(); acts.append(a_)
    if a_ == "attack":
        swing_end(0)
ev = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex"]
check("...6 more misses -> gives up on it (give_up 'misses') and BACKS OFF facing it",
      acts[:6] == ["attack"] * 6 and acts[6] == "back_off" and any(e.get("act") == "give_up" and e.get("why") == "misses" for e in ev)
      and lua.eval("_LASTA.face") == 1, str((acts, ev[-3:])))
lua.execute("ZBB.Reflex.current.r.status = 'completed'; _MS = _MS + 500")
check("...then a SECOND short back step, re-facing it (one long walk turned him around live)",
      reval() == "back_off" and lua.eval("_LASTA.face") == 1)
lua.execute("ZBB.Reflex.current.r.status = 'completed'; _MS = _MS + 500")
check("...then leaves it alone (the agent can loot or leave)", reval() is None)
reset_reflex(zombies="{ _z(1, 0) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.Reflex.miss = {}")
acts = []
for h in (0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0):
    acts.append(reval()); swing_end(h)
acts.append(reval())
check("...a swing that connects resets the count (11 swings, one hit in the middle: no sidestep)",
      acts == ["attack"] * 12, str(acts))

# user: watch the zombie's attack and sidestep it
check("dodge is OFF by default (live: the tell comes too late on an MP client)", lua.eval("ZBB.Reflex.DODGE_ON") is False)
lua.execute("ZBB.Reflex.DODGE_ON = true")
reset_reflex(zombies="{ _z(1.5, 0) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.Reflex.lastDodge = {}")
check("a zombie in reach NOT attacking -> attack it", reval() == "attack")
reset_reflex(zombies="{ _z(1.5, 0) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.Reflex.lastDodge = {}; _ZOMBIES[1].isAttacking = function() return true end; _ZOMBIES[1].getTarget = function() return _PLAYER end")
check("a zombie in reach STARTING ITS ATTACK on Tom -> 'dodge'", reval() == "dodge")
check("...a sidestep: off the line to it (north or south), facing it",
      lua.eval("_LASTA.op") == "step_to" and abs(lua.eval("_LASTA.y") - int(Y)) >= 1 and lua.eval("_LASTA.face") == 1,
      str((lua.eval("_LASTA.x"), lua.eval("_LASTA.y"), X, Y)))
lua.execute("ZBB.Reflex.current.r.status = 'completed'; _MS = _MS + 300")
check("...the same attack does not trigger a second dodge (1.5 s cooldown)", reval() != "dodge")
reset_reflex(zombies="{ _z(1.5, 0) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.Reflex.lastDodge = {}; _ZOMBIES[1].isAttacking = function() return true end; _ZOMBIES[1].getTarget = function() return {} end")
check("...attacking someone else -> no dodge", reval() != "dodge")
reset_reflex(zombies="{ _z(1.5, 0) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.Reflex.lastDodge = {}; _ZOMBIES[1].isAttacking = function() return true end; _ZOMBIES[1].getTarget = function() return _PLAYER end; _SWING = 1")
check("...Tom mid-swing -> no dodge (a walk queued mid-swing dies)", reval() != "dodge")
lua.execute("_SWING = 0; ZBB.Reflex.DODGE_ON = false")

# live (loop check 8): zombie IDs passed 100000 -> 1165 refused stomps/attacks
reset_reflex(zombies="{ _z(1.5, 0) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; _ZOMBIES[1].getOnlineID = function() return 254321 end; ZBB.State.events = {}")
_k = reval()
_ev = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex"]
check("a zombie with online ID 254321 -> attack accepted (not out_of_bounds)", _k == "attack"
      and _ev and not _ev[-1].get("result"), str(_ev[-1:]))
reset_reflex(zombies="{ _z(1.5, 0) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.State.events = {}; _RCOUNT = 0; _RI3 = ZBB.Cmd.runInternal; ZBB.Cmd.runInternal = function(p, a) if a.target then _RCOUNT = _RCOUNT + 1; return nil, 'out_of_bounds:target' end return _RI3(p, a) end")
r1 = reval(); r2 = reval()
check("...a refused attack is not retried at 10 Hz: the next eval uses the plain op",
      r1 is None and r2 == "attack" and lua.eval("_RCOUNT") == 1, str((r1, r2, lua.eval("_RCOUNT"))))
lua.execute("ZBB.Cmd.runInternal = _RI3")

# soak 4: 3230 swings in 57 min at one zombie, none landing, Tom never hit
reset_reflex(zombies="{ _z(1, 0) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.Reflex.futile = {}; ZBB.Reflex.fightBan = {}")
acts = []
for i in range(17):
    acts.append(reval())
    lua.execute("if ZBB.Reflex.current then ZBB.Reflex.current.r.status = 'completed' end; _MS = _MS + 1000")
check("15 swings at one zombie that never hurts Tom -> give up on it (no 16th swing)",
      acts[:15] == ["attack"] * 15 and acts[16] is None, str(acts))
ev = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex" and e.get("act") == "give_up"]
check("...logged as give_up futile_target", ev and ev[-1].get("why") == "futile_target", str(ev[-1:]))
check("...and the state reports it reach false, so the agent does not attack it either",
      lua.eval("ZBB.State.fightBanned(_ZOMBIES[1])") is True)
lua.execute("_HEALTH = 95; _MS = _MS + 100")
check("...but the moment it HURTS Tom, it is a fight again", reval() == "attack")

reset_reflex(zombies="{ _z(2, 0), _z(4, 1), _z(5, -1), _z(3, 3) }", inv="{ _thing('Base.BaseballBat') }")
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]")
check("4 zombies within 6, one close, full health and armed -> still 'flee' (crowd)", reval() == "flee")

# live run 1: 58 hits taken standing and swinging -> after 3 hits in 5 s, break contact
reset_reflex(zombies="{ _z(2, 0) }", inv="{ _thing('Base.BaseballBat') }", health=90)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.Reflex.hits = {}; ZBB.Reflex.lastHealth = nil")
seq_acts = []
for hp in (90, 88, 86, 84):          # small hits: 6 lost, under the drain rule's 8
    lua.execute(f"_HEALTH = {hp}; _MS = _MS + 300; ZBB.Reflex.current = nil")
    seq_acts.append(reval())
check("3 hits within 5 s while fighting -> 'flee' (disengage), not another swing",
      seq_acts[:3] == ["attack", "attack", "attack"] and seq_acts[3] == "flee", str(seq_acts))
lua.execute("ZBB.Reflex.hits = {}; ZBB.Reflex.lastHealth = nil")

# TEST-only stat thresholds let a short session exercise eat/drink
reset_reflex(inv="{ _thing('Base.WaterBottle', { water = 1.0 }) }")
lua.execute("_PLAYER.getStats = function() return { get = function(_, k) return ({ THIRST = 0.05 })[k] or 0 end } end")
check("no moodle, thirst stat 0.05, no test threshold -> no drink", reval() is None)
lua.execute("ZBB.Reflex.TEST_THIRST = 0.03")
check("...with the test threshold 0.03 -> 'drink'", reval() == "drink")
lua.execute("ZBB.Reflex.TEST_THIRST = nil")

reset_reflex(zombies="{ _z(5, 0), _z(5, 1), _z(4, -2), _z(6, 0) }", health=40)
check("crowd within 6, none close, health 40 -> pre-emptive 'flee'", reval() == "flee")
# live run 2: a zombie entering 3 tiles DURING a flee is already being responded to
lua.execute("ZBB.State.events = {}; _ZOMBIES = { _z(2, 0), _z(5, 1), _z(4, -2), _z(6, 0) }")
reval()
ev = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex"]
check("zombie enters 3 tiles mid-flee -> counted as reacting within one tick (100 ms), flee continues",
      ev and ev[-1].get("why") == "already_responding" and ev[-1]["latency_ms"] == 100
      and lua.eval("ZBB.Reflex.current.kind") == "flee", str(ev))
reset_reflex(zombies="{ _z(5, 0), _z(5.5, 1) }", health=90, inv="{ _thing('Base.BaseballBat') }")
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]")
check("two zombies on the same side at 5 tiles, health 90, armed -> no flee", reval() is None)
# unarmed sprint u2 death 1: 33 s of shoves against a pair at health 51-59
reset_reflex(zombies="{ _z(5, 0), _z(5.5, 1) }", health=90)
check("...UNARMED -> flee (unarmed_group: ~50 blows a kill, a pair is no fight)",
      reval() == "flee" and last_reflex().get("why") == "unarmed_group", str(last_reflex()))
reset_reflex(zombies="{ _z(1.0, 0) }", health=90)
check("...unarmed, ONE zombie close -> still shoves it", reval() == "shove", str(last_reflex()))

# user (live): Tom does not run when a bunch surround or flank him
reset_reflex(zombies="{ _z(4, 0), _z(4, 1), _z(5, -1) }", health=100, inv="{ _thing('Base.BaseballBat') }")
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.State.events = {}")
check("3 standing zombies within 6, healthy and armed -> 'flee' (crowd)", reval() == "flee"
      and last_reflex().get("why") == "crowd", str(last_reflex()))
# sprint v5: crowd flees went 5 tiles at a time, the group 3-5 behind each time -> the long route
check("...a LONG run (>= 12 tiles, the horde route), away from them (west)",
      lua.eval("_LASTA.x") <= X - 11, str((lua.eval("_LASTA.x"), lua.eval("_LASTA.y"), X, Y)))
reset_reflex(zombies="{ _z(2.5, 0), _z(-2.5, 0.3) }", health=100, inv="{ _thing('Base.BaseballBat') }")
lua.execute("""_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.State.events = {}
_RI = _RI or ZBB.Cmd.runInternal
ZBB.Cmd.runInternal = function(p, a) _LASTA = a; return _RI(p, a) end""")
# user: two zombies are easy once on the same side -> back off from between them
check("one zombie each side (flanked), healthy and armed -> 'line_up', not fight or flee", reval() == "line_up"
      and last_reflex().get("why") == "two_flanking", str(last_reflex()))
fx, fy = lua.eval("_LASTA.x"), lua.eval("_LASTA.y")
check("...a step_to OFF the line between them (north or south), facing one",
      lua.eval("_LASTA.op") == "step_to" and abs(fx - int(X)) <= 1 and 2 <= abs(fy - int(Y)) <= 3
      and lua.eval("_LASTA.face") == 1, f"{fx},{fy} from {X},{Y}")
reset_reflex(zombies="{ _z(2.5, -0.2), _z(-2.5, -0.2) }", health=100, inv="{ _thing('Base.BaseballBat') }")
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]")
check("two flanking, Tom SOUTH of the line between them -> steps further south (not across it)",
      reval() == "line_up" and lua.eval("_LASTA.y") > int(Y), str((lua.eval("_LASTA.x"), lua.eval("_LASTA.y"), X, Y)))
reset_reflex(zombies="{ _z(2.5, 0), _z(-2.5, 0.3) }", health=100, inv="{ _thing('Base.BaseballBat') }")
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.Reflex.lastTry.line_up = _MS")
lua.execute("ZBB.Reflex.current = nil; _QUEUE = {}; _QOBJ.current = nil; ZBB.State.events = {}")
check("...flanked AGAIN within 4 s -> now flee", reval() == "flee" and last_reflex().get("why") == "flanked",
      str(last_reflex()))
reset_reflex(zombies="{ _z(2.5, 0), _z(-2.5, 0.3) }", health=100, inv="{ _thing('Base.BaseballBat') }")
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.State.events = {}")
reval()                                     # line_up running
lua.execute("_HEALTH = 20; _MS = _MS + 300")
reval()                                     # low health -> flee cuts it short
ends_ = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex_end"]
check("a line_up CUT SHORT by a flee is still logged (reflex_end cut=true)",
      any(e.get("act") == "line_up" and e.get("cut") for e in ends_), str(ends_[-3:]))
fx, fy = lua.eval("_LASTA.x"), lua.eval("_LASTA.y")
check("...and runs out north or south through the gap, not east/west into one of them",
      abs(fx - int(X)) <= 1 and abs(fy - int(Y)) >= 7, f"{fx},{fy} from {X},{Y}")
gap = lua.eval("ZBB.Reflex.gapDirection({0, math.pi})")
check("flanked east and west -> runs out through the gap (north or south)",
      abs(abs(gap) - 1.5708) < 0.01, str(gap))
gap = lua.eval("ZBB.Reflex.gapDirection({0, 0.3, -0.3})")
check("one cluster to the east -> the widest gap points west", abs(abs(gap) - 3.1416) < 0.01, str(gap))
lua.execute("ZBB.Reflex.current = nil")
# three to the east, one to the west: the away vector says west-southwest
# (195 deg) -- straight past the western one; the widest gap is 270 deg
lua.execute("""local a = { 0, math.rad(10), math.rad(20), math.pi }
local ax, ay = 0, 0
for _, v in ipairs(a) do ax, ay = ax - math.cos(v), ay - math.sin(v) end
_FT = { angles = a, ax = ax, ay = ay, bx = 0, by = 0 }
_FX, _FY = ZBB.Reflex.fleeTarget(_PLAYER, _FT)""")
fx, fy = lua.eval("_FX"), lua.eval("_FY")
check("flee heads through the widest GAP (270 deg), not along the away vector past a zombie",
      abs(fx - int(X)) <= 1 and fy <= int(Y) - 7, f"{fx},{fy} from {X},{Y}")

# scenario #1 (live 20261130_071449_s1): the reflex shoved and stomped the first
# arrivals of a 15-zombie horde for 27 s and fled only once 3 stood within 6
_HORDE = "{ _z(1.5, 0), _z(9, 1), _z(10, -1), _z(11, 0), _z(10, 2) }"
reset_reflex(zombies=_HORDE, health=100)
lua.execute("ZBB.State.events = {}")
_k = reval()
hev = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex"]
check("unarmed, one zombie in shove reach and 4 more coming (5 within 12) -> 'flee' horde, not a shove",
      _k == "flee" and hev and hev[-1].get("why") == "horde", str(hev))
fx, fy = lua.eval("_LASTA.x"), lua.eval("_LASTA.y")
check("...a long run (18 tiles) west, away from all of them, sprinting",
      fx <= int(X) - 15 and lua.eval("_LASTA.op") == "sprint_to", f"{fx},{fy} {lua.eval('_LASTA.op')} from {X},{Y}")
hev = [e for e in hev if e.get("act") == "horde"]
check("...horde mode logged once with its count", len(hev) == 1 and hev[0].get("n") == 5, str(hev))
lua.execute("ZBB.Reflex.current.r.status = 'completed'; _MS = _MS + 3000; _ZOMBIES = { _z(1.5, 0) }")
check("the pack outrun, one straggler still within 12 -> keeps fleeing (no stop to shove it)", reval() == "flee")
lua.execute("ZBB.Reflex.current.r.status = 'completed'; _MS = _MS + 11000")
check("...10 s after the horde was last seen -> a lone zombie is a fight again", reval() == "shove")
# INCH (user, 2026-12-04): walk_to a square 20 east with inch 3 -> the walk goes only ~3 tiles
reset_reflex(zombies="{}", health=100)
SEQ[0] += 1
proc(json.dumps(env([{"op": "walk_to", "x": X + 20, "y": Y, "inch": 3}], seq=SEQ[0], issued_ms=int(lua.eval("_MS")))))
_ix = lua.eval("_QUEUE[#_QUEUE] and _QUEUE[#_QUEUE]._sq and _QUEUE[#_QUEUE]._sq._x")
check("INCH: walk_to 20 east with inch 3 -> walks to ~3 east (the way cut short)", _ix is not None and int(X) + 2 <= _ix <= int(X) + 4, str((_ix, X)))
lua.execute("_C3 = getCell():getGridSquare(" + str(int(X) + 3) + ", " + str(int(Y)) + ", 0); _C3.isFree = function() return false end")
_c = lua.eval("(function() local w = ZBB.Cmd.inchPath(_PLAYER, { getCell():getGridSquare(" + str(int(X) + 20) + ", " + str(int(Y)) + ", 0) }, 3); return w[1] and (w[1]:getX() .. ',' .. w[1]:getY()) end)()")
lua.execute("_C3.isFree = nil")
check("INCH (c11 s2): the cut square is blocked -> another standable one nearby, not the blocked one",
      _c is not None and _c != f"{int(X) + 3},{int(Y)}", str(_c))
lua.execute("_QUEUE = {}; _QOBJ.current = nil")
# REST: sit / stand ops, and T0 stands him up when one comes within SIT_ALERT (12)
lua.execute("""_SAVED = { _PLAYER.isSitOnGround, _PLAYER.reportEvent, _PLAYER.setVariable, _PLAYER.StopAllActionQueue }
_SIT = false; _EVT = {}; _VARS = {}
_PLAYER.isSitOnGround = function() return _SIT end
_PLAYER.reportEvent = function(self, e) table.insert(_EVT, e); if e == 'EventSitOnGround' then _SIT = true end end
_PLAYER.setVariable = function(self, k, v) _VARS[k] = v; if k == 'forceGetUp' and v then _SIT = false end end
_PLAYER.StopAllActionQueue = function() end""")
_r1 = lua.eval("{ ZBB.Cmd.IMPL.sit(_PLAYER, {}) }")
check("REST: op sit -> EventSitOnGround reported, sitting", lua.eval("_EVT[1]") == "EventSitOnGround" and lua.eval("_SIT"))
reset_reflex(zombies="{ _z(14, 0) }", health=100)
lua.execute("_SIT = true; _VARS = {}; ZBB.Reflex.lastStandUp = nil")
reval()
check("...sitting, one at 14 -> stays down", lua.eval("_SIT") is True)
reset_reflex(zombies="{ _z(10, 0) }", health=100)
lua.execute("_SIT = true; _VARS = {}; ZBB.Reflex.lastStandUp = nil")
reval()
check("...one comes to 10 -> T0 stands him up (forceGetUp)", lua.eval("_VARS.forceGetUp") is True and lua.eval("_SIT") is False)
lua.execute("_SIT = true; _VARS = {}")
lua.eval("{ ZBB.Cmd.IMPL.stand(_PLAYER, {}) }")
check("...op stand -> forceGetUp", lua.eval("_VARS.forceGetUp") is True)
lua.execute("_PLAYER.isSitOnGround, _PLAYER.reportEvent, _PLAYER.setVariable, _PLAYER.StopAllActionQueue = _SAVED[1], _SAVED[2], _SAVED[3], _SAVED[4]; _SIT = false")
# FINISH (crowd c3-c5): armed, one DOWN at 1.2, a horde of 6 more 8-12 off -> finish it, not flee
reset_reflex(zombies="{ _z(1.2, 0), _z(8, 2), _z(9, -2), _z(10, 1), _z(11, 0), _z(12, 2), _z(10, -1) }",
             inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; _ZOMBIES[1]._prone = true; ZBB.State.events = {}")
_k = reval()
_fe = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex" and e.get("act") == "stomp"]
check("FINISH: armed, one down at 1.2, 6 more 8-12 off (horde) -> ground hit 'finish', not a flee",
      _k == "stomp" and _fe and _fe[-1].get("why") == "finish", str((_k, _fe[-1:])))
reset_reflex(zombies="{ _z(1.2, 0), _z(3, 2), _z(9, -2), _z(10, 1), _z(11, 0), _z(12, 2), _z(10, -1) }",
             inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; _ZOMBIES[1]._prone = true")
check("...a standing one within 5 (at 3.6) -> no finish (flees)", reval() == "flee")
# FINISH HOLD (c7): a finish under way, a standing one comes to 3.5 -> it holds (no flee)
reset_reflex(zombies="{ _z(1.2, 0), _z(8, 2) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; _ZOMBIES[1]._prone = true")
_k1 = reval()
lua.execute("_ZOMBIES[2].getX = function() return _PLAYER:getX() + 3.5 end")
_k2 = reval()
check("FINISH HOLD: finishing, a standing one comes to 3.5 -> the finish holds (no flee)",
      _k1 == "stomp" and _k2 is None and lua.eval("ZBB.Reflex.current.why") == "finish", str((_k1, _k2)))
# PICK OFF (crowd loop c2): armed, a pack of 8 strung out -- 1 leading at 2, the rest 11-12 off
_PACK = "{ _z(2, 0), _z(11, 1), _z(12, -1), _z(11.5, 0), _z(12, 2), _z(11, -2), _z(12, 1.5), _z(11.5, -1.5) }"
reset_reflex(zombies=_PACK, inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.State.events = {}")
_k = reval()
_pe = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex" and e.get("act") == "attack"]
check("PICK OFF: armed, horde of 8 strung out (1 at 2, rest 11+) -> attacks the leader ('pick_off')",
      _k == "attack" and _pe and _pe[-1].get("why") == "pick_off", str((_k, _pe[-1:])))
reset_reflex(zombies="{ _z(2, 0), _z(7, 1), _z(8, -1), _z(7.5, 0), _z(8, 2), _z(7, -2), _z(8, 1.5), _z(7.5, -1.5) }",
             inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]")
check("...the rest only 7-8 behind -> flees (horde)", reval() == "flee")
reset_reflex(zombies=_PACK, inv="{ _thing('Base.BaseballBat') }", health=40)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]")
check("...strung out but health 40 -> flees", reval() == "flee")
reset_reflex(zombies=_PACK, health=100)
check("...strung out but unarmed -> flees", reval() == "flee")
# #44 ZERO, TWICE: two landed ground hits that do 0 (a crawler) -> given up at once (was 4)
def _stomp_landed(hp0, hp1):
    lua.execute("""_ZOMBIES[1].getHealth = function() return %s end
ZBB.Reflex.current = { kind = 'stomp', target = 1, zid = 1, zhp0 = %s, t = _MS - 500, why = 'test',
    r = { status = 'completed', hits = 1 } }""" % (hp1, hp0))
    reval()
reset_reflex(zombies="{ _z(1.2, 0), _z(12, 3) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; _ZOMBIES[1]._prone = true; ZBB.Reflex.noDmgBan = {}")
_stomp_landed(1.0, 1.0)
_b1 = lua.eval("ZBB.Reflex.noDmgBan[1] ~= nil")
_stomp_landed(1.0, 1.0)
check("ZERO TWICE (#44): 1st zero-damage landing -> kept on; 2nd -> given up (no-damage ban)",
      not _b1 and lua.eval("ZBB.Reflex.noDmgBan[1] ~= nil"), str(_b1))
reset_reflex(zombies="{ _z(1.2, 0), _z(12, 3) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; _ZOMBIES[1]._prone = true; ZBB.Reflex.noDmgBan = {}")
_stomp_landed(1.0, 1.0); _stomp_landed(1.0, 0.6); _stomp_landed(0.6, 0.6)
check("...a damaging landing in between resets the count (0, 0.4, 0 -> still on it)",
      not lua.eval("ZBB.Reflex.noDmgBan[1] ~= nil"))
# #42 HORDE TACTIC n5: fit and armed, 4 coming 7-9 off -> no horde flee (orig: flee); 5 -> flee
_FOUR = "{ _z(7, 0), _z(8, 1), _z(9, -1), _z(8, 2) }"
for _tac, _want in (("orig", True), ("n5", False)):
    reset_reflex(zombies=_FOUR, inv="{ _thing('Base.BaseballBat') }", health=100)
    lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.Reflex.lastFleeEnd = nil; ZBB.Reflex.HORDE_TACTIC = '%s'" % _tac)
    _k = reval()
    check("HORDE TACTIC %s: armed and fit, 4 coming 7-9 off -> %s" % (_tac, "horde flee" if _want else "no horde flee"),
          (_k == "flee") == _want and (lua.eval("ZBB.Reflex.hordeUntil ~= nil") == _want),
          str((_k, lua.eval("ZBB.Reflex.current and ZBB.Reflex.current.why"), lua.eval("ZBB.Reflex.hordeUntil"))))
reset_reflex(zombies="{ _z(7, 0), _z(8, 1), _z(9, -1), _z(8, 2), _z(9, 1.5) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.Reflex.HORDE_TACTIC = 'n5'")
check("...n5: 5 coming -> horde flee", reval() == "flee")
reset_reflex(zombies=_FOUR, inv="{ _thing('Base.BaseballBat') }", health=60)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.Reflex.HORDE_TACTIC = 'n5'")
check("...n5 but health 60 (not fit) -> 4 is a horde again", reval() == "flee")
lua.execute("ZBB.Reflex.HORDE_TACTIC = 'orig'")
# #54 FLEE TACTIC tether: horde from the west; anchor 25 north and 25 west -> east leads away from it, he turns north
_WEST = "{ _z(-6, 0), _z(-7, 1), _z(-7, -1), _z(-8, 0) }"
_rt = {}
for _tac in ("orig", "tether"):
    reset_reflex(zombies=_WEST, inv="{ _thing('Base.BaseballBat') }", health=100)
    lua.execute("ZBB.Reflex.FLEE_TACTIC = '%s'; ZBB.Reflex.anchor = { x = _PLAYER:getX() - 25, y = _PLAYER:getY() - 25 }" % _tac)
    _rt[_tac] = tuple(lua.eval("{ ZBB.Reflex.hordeRoute(_PLAYER, { hList = _ZOMBIES }) }").values())
_py = lua.eval("_PLAYER:getY()")
check("FLEE TACTIC orig: horde west -> runs east, not toward the anchor (north)",
      _rt["orig"][0] > X and _rt["orig"][1] >= _py - 1, str(_rt))
check("...tether, anchor 35 off to the north-west: not east (further away) but north",
      _rt["tether"][1] < _py - 1, str(_rt))
reset_reflex(zombies=_WEST, inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("ZBB.Reflex.FLEE_TACTIC = 'tether'; ZBB.Reflex.anchor = { x = _PLAYER:getX(), y = _PLAYER:getY() - 10 }")
_r3 = tuple(lua.eval("{ ZBB.Reflex.hordeRoute(_PLAYER, { hList = _ZOMBIES }) }").values())
check("...tether, anchor within TETHER_R: same route as orig", _r3 == _rt["orig"], str((_r3, _rt["orig"])))
reset_reflex(zombies=_FOUR, inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.Reflex.lastFleeEnd = nil; ZBB.Reflex.FLEE_TACTIC = 'tether'")
_k = reval()
check("...horde mode on -> the anchor is where he stood", _k == "flee" and lua.eval("ZBB.Reflex.anchor ~= nil")
      and abs(lua.eval("ZBB.Reflex.anchor.x") - lua.eval("_PLAYER:getX()")) < 3, str(_k))
lua.execute("ZBB.Reflex.FLEE_TACTIC = 'orig'")
# #42 LOOK BACK: horde mode ends (pack 20+ off) -> stand facing it, the agent's commands held
for _tac in ("look", "orig"):
    reset_reflex(zombies=_FOUR, inv="{ _thing('Base.BaseballBat') }", health=100)
    lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.Reflex.lastFleeEnd = nil; ZBB.Reflex.HORDE_TACTIC = '%s'" % _tac)
    _k1 = reval()
    lua.execute("""for i, z in ipairs(_ZOMBIES) do local x0, y0 = z.getX(), z.getY()
        z.getX = function() return x0 + 14 end end
        _MS = _MS + 11000; ZBB.Reflex.current = nil; ZBB.Reflex.lastFleeEnd = nil""")
    _k2 = reval()
    if _tac == "look":
        check("LOOK BACK: horde flee, then the pack 21+ off and horde mode over -> 'look' (agent held)",
              _k1 == "flee" and _k2 == "look" and lua.eval("ZBB.Reflex.emergency()"), str((_k1, _k2)))
        _k3 = reval()
        check("...still looking next tick", _k3 == "look", str(_k3))
        lua.execute("_ZOMBIES[1].getX = function() return _PLAYER:getX() + 6 end")
        _k4 = reval()
        check("...one comes within 8 -> the look ends ('came'), agent free again",
              _k4 != "look" and not lua.eval("ZBB.Reflex.lookUntil") and not lua.eval("ZBB.Reflex.looking"), str(_k4))
    else:
        check("...HORDE_TACTIC orig: no look after the horde", _k1 == "flee" and _k2 != "look"
              and not lua.eval("ZBB.Reflex.lookUntil"), str((_k1, _k2)))
reset_reflex(zombies=_FOUR, inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.Reflex.lastFleeEnd = nil; ZBB.Reflex.HORDE_TACTIC = 'look'")
reval()
lua.execute("""for i, z in ipairs(_ZOMBIES) do local x0 = z.getX(); z.getX = function() return x0 + 14 end end
    _MS = _MS + 11000; ZBB.Reflex.current = nil; ZBB.Reflex.lastFleeEnd = nil""")
reval()
lua.execute("_MS = _MS + 21000")
_k = reval()
check("...LOOK_MS passes with none coming -> the look ends ('timeout')", _k != "look" and not lua.eval("ZBB.Reflex.looking"), str(_k))
lua.execute("ZBB.Reflex.HORDE_TACTIC = 'orig'")
# crowd-death loop (2026-12-02): jog legs let a group close (41% of legs), sprint legs open it 3.6 tiles
reset_reflex(zombies="{ _z(-7, 0), _z(-8, 1), _z(-9, -1), _z(-8, 2) }", health=100)
_k = reval()
check("JOG BY DEFAULT (user, 2026-12-02): 4 coming, the nearest 7 off -> a horde flee JOGS",
      _k == "flee" and lua.eval("_LASTA.op") == "run_to", str((_k, lua.eval("_LASTA and _LASTA.op"))))
reset_reflex(zombies="{ _z(-2.5, 0), _z(-8, 1), _z(-9, -1), _z(-8, 2) }", health=100)
_k = reval()
check("...the nearest within 3 -> a horde flee SPRINTS", _k == "flee" and lua.eval("_LASTA.op") == "sprint_to",
      str((_k, lua.eval("_LASTA and _LASTA.op"))))
# LEG_EXTEND: the next leg starts before this one ends (no stop at a leg's end)
reset_reflex(zombies="{ _z(-8, 0) }", health=100)
lua.execute("ZBB.Reflex.lastFleeEnd = _MS - 200; ZBB.Reflex.chaseLegs = 0")
_k = reval()
_d1 = lua.eval("ZBB.Reflex.current and ZBB.Reflex.current.dest")
lua.execute("ZBB.Reflex.current.r.status = 'running'; _MS = _MS + 300")
check("NO STOP: mid-leg, far from its end -> the leg runs on", _k == "flee" and reval() is None, str((_k, _d1)))
_dx, _dy = [float(v) for v in _d1.split(",")]
lua.execute(f"_SAVEXY = {{ _X, _Y }}; _X = {_dx} + 0.5 - 2; _Y = {_dy} + 0.5; _MS = _MS + 300")
lua.execute(f"_ZOMBIES = {{ _z({_dx + 0.5 - 2 - 6 - X}, {_dy + 0.5 - Y}) }}")   # 6 behind Tom's new spot
_k2 = reval()
_ends = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex_end" and e.get("act") == "flee"]
check("...2 tiles from its end, one still in sight -> the NEXT leg starts now ('still_in_sight'), the old one cut",
      _k2 == "flee" and lua.eval("ZBB.Reflex.current.dest") != _d1 and _ends and _ends[-1].get("cut") is True,
      str((_k2, _d1, lua.eval("ZBB.Reflex.current and ZBB.Reflex.current.dest"), _ends[-1:])))
check("...the cut leg logs how long it took to start moving (start_ms)", _ends and _ends[-1].get("start_ms") is not None,
      str(_ends[-1:]))
lua.execute("_X, _Y = _SAVEXY[1], _SAVEXY[2]")
# s1 death: a leg ran 16 tiles INTO a horde that came round ahead -> re-plan at once
reset_reflex(zombies="{ _z(-8, 0) }", health=100)
lua.execute("ZBB.Reflex.lastFleeEnd = _MS - 200; ZBB.Reflex.chaseLegs = 0; ZBB.Reflex.lastReplan = 0")
_k = reval()
_d1 = lua.eval("ZBB.Reflex.current and ZBB.Reflex.current.dest")
_dx, _dy = [float(v) for v in _d1.split(",")]
lua.execute("ZBB.Reflex.current.r.status = 'running'; _MS = _MS + 300")
_ux, _uy = (_dx + 0.5 - X), (_dy + 0.5 - Y)
_l = (_ux * _ux + _uy * _uy) ** 0.5
_ux, _uy = _ux / _l, _uy / _l
lua.execute(f"_ZOMBIES = {{ _z(-8, 0), _z({_ux * 5}, {_uy * 5}) }}")
_k2 = reval()
_fe = last_reflex()
check("AHEAD: a zombie 5 tiles AHEAD of a running leg -> re-planned at once ('blocked_ahead'), away from it",
      _k2 == "flee" and _fe.get("why") == "blocked_ahead" and lua.eval("ZBB.Reflex.current.dest") != _d1,
      str((_k2, _fe.get("why"), _d1, lua.eval("ZBB.Reflex.current.dest"))))
_d2 = lua.eval("ZBB.Reflex.current.dest")
_nx, _ny = [float(v) for v in _d2.split(",")]
check("...the new leg does not head at it (angle to the zombie > 60 deg)",
      ((_nx + 0.5 - X) * _ux + (_ny + 0.5 - Y) * _uy) / max(0.01, ((_nx + 0.5 - X) ** 2 + (_ny + 0.5 - Y) ** 2) ** 0.5) < 0.5, str((_d2,)))
lua.execute("ZBB.Reflex.current.r.status = 'running'; _MS = _MS + 300")
check("...and not again within a second (no thrash)", reval() is None)
# s1: a HORDE flee is wanted the whole time one runs -> it must chain too
reset_reflex(zombies="{ _z(-6, 0), _z(-7, 1), _z(-7, -1) }", health=100)
_k = reval()
_d1 = lua.eval("ZBB.Reflex.current and ZBB.Reflex.current.dest")
lua.execute("ZBB.Reflex.current.r.status = 'running'; _MS = _MS + 300")
check("NO STOP (horde): a horde leg running, far from its end -> runs on", _k == "flee" and reval() is None, str((_k, _d1)))
_dx, _dy = [float(v) for v in _d1.split(",")]
lua.execute(f"_SAVEXY = {{ _X, _Y }}; _X = {_dx} + 0.5 - 2; _Y = {_dy} + 0.5; _MS = _MS + 300")
lua.execute(f"_ZOMBIES = {{ _z({_dx + 0.5 - 2 - 6 - X}, {_dy + 0.5 - Y}), _z({_dx + 0.5 - 2 - 7 - X}, {_dy + 1.5 - Y}), _z({_dx + 0.5 - 2 - 7 - X}, {_dy - 0.5 - Y}) }}")
_k2 = reval()
check("...2 tiles from its end, the horde still on him -> the next horde leg starts now",
      _k2 == "flee" and lua.eval("ZBB.Reflex.current.dest") != _d1, str((_k2, _d1, lua.eval("ZBB.Reflex.current.dest"))))
lua.execute("_X, _Y = _SAVEXY[1], _SAVEXY[2]")
reset_reflex(zombies="{ _z(-7, 0), _z(-8, 1), _z(-9, -1), _z(-8, 2) }", health=100, moods="{ ENDURANCE = 3 }")
_k = reval()
check("...endurance moodle 3, the nearest 7 off -> a jog (keeps the last of it)", lua.eval("_LASTA and _LASTA.op") == "run_to",
      str((_k, lua.eval("_LASTA and _LASTA.op"))))
reset_reflex(zombies="{ _z(-2, 0), _z(-3, 1), _z(-4, -1), _z(-5, 2) }", health=100, moods="{ ENDURANCE = 3 }")
_k = reval()
check("...endurance 3, the nearest at 2 -> a jog (c13: sprints at 3 measured no faster, 1.49 vs 1.62 tiles/s)",
      _k == "flee" and lua.eval("_LASTA and _LASTA.op") == "run_to", str((_k, lua.eval("_LASTA and _LASTA.op"))))
reset_reflex(zombies="{ _z(-2, 0), _z(-3, 1), _z(-4, -1), _z(-5, 2) }", health=100, moods="{ ENDURANCE = 4 }")
_k = reval()
check("...endurance 4 (cannot sprint) -> not a sprint", lua.eval("_LASTA and _LASTA.op") != "sprint_to",
      str((_k, lua.eval("_LASTA and _LASTA.op"))))
# c12: armed, two standing on one side, both attacking him (surrounding 2) -> go at once
def _two(surr, moods="{}"):
    reset_reflex(zombies="{ _z(-1, 0), _z(-1.2, 0.6) }", inv="{ _thing('Base.BaseballBat') }", health=100, moods=moods)
    lua.execute(f"_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; _PLAYER.getSurroundingAttackingZombies = function() return {surr} end")
    k = reval()
    return k, last_reflex(), lua.eval("_LASTA and _LASTA.op")
_k, _fe, _op = _two(1)
check("TWO ON HIM c12 + PAIR CLOSE (c10): armed, two side by side, one attacking -> flee 'pair_close' now",
      _k == "flee" and _fe.get("why") == "pair_close", str((_k, _fe)))
reset_reflex(zombies="{ _z(-2.2, 0), _z(-2.6, 0.8) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]")
_k = reval()
check("...two side by side 2.2 off -> pair_close as a JOG (run_to), not a sprint",
      _k == "flee" and last_reflex().get("why") == "pair_close" and lua.eval("_LASTA.op") == "run_to",
      str((_k, last_reflex(), lua.eval("_LASTA and _LASTA.op"))))
reset_reflex(zombies="{ _z(-2.2, 0), _z(-2.6, 0.8) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.Reflex.holdAt = { x = _PLAYER:getX(), y = _PLAYER:getY(), untilMs = getTimestampMs() + 60000 }")
_k = reval()
check("HOLD (c23 s2): same pair, holding at a fence (op hold) -> no pair_close flee, fights",
      _k != "flee", str((_k, last_reflex())))
lua.execute("ZBB.Reflex.holdAt = { x = _PLAYER:getX() + 10, y = _PLAYER:getY(), untilMs = getTimestampMs() + 60000 }")
reset_reflex(zombies="{ _z(-2.2, 0), _z(-2.6, 0.8) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]")
_k = reval()
check("...hold point 10 away (he left it) -> pair_close again", _k == "flee" and last_reflex().get("why") == "pair_close",
      str((_k, last_reflex())))
lua.execute("ZBB.Reflex.holdAt = nil")
r = lua.eval("function() local _, st = ZBB.Cmd.IMPL.hold(_PLAYER, { x = 5, y = 6, seconds = 30 }); return st end")()
check("op hold: completes and sets the hold point", r == "completed" and lua.eval("ZBB.Reflex.holdAt.x") == 5, str(r))
lua.eval("function() return ZBB.Cmd.IMPL.hold(_PLAYER, { x = 5, y = 6, seconds = 0 }) end")()
check("...seconds 0 releases it", lua.eval("ZBB.Reflex.holdAt") is None)
reset_reflex(zombies="{ _z(-1, 0), _z(-5, 0.5) }", inv="{ _thing('Base.BaseballBat') }", health=100)
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]")
_k = reval()
check("...two STRUNG OUT (the second 4 behind the first) -> fights the first", _k == "attack", str((_k, last_reflex())))
_k, _fe, _op = _two(2)
check("...both attacking (surrounding 2) -> flee 'two_on_him', a sprint",
      _k == "flee" and _fe.get("why") == "two_on_him" and _op == "sprint_to", str((_k, _fe.get("why"), _op)))
_k, _fe, _op = _two(2, moods="{ ENDURANCE = 2 }")
check("...tired (endurance 2) -> still flees (no tired stand: the deaths began with one)",
      _k == "flee" and _fe.get("why") == "two_on_him", str((_k, _fe.get("why"), _op)))
# c11 (drag-down 4 of 20261202_113222_s1): indoors, 4 broke in, none with a clear line -> jogged
_HID = "{ _z(-2, 0), _z(-3, 1), _z(-4, -1), _z(-5, 2) }"
reset_reflex(zombies=_HID, health=40, moods="{ ENDURANCE = 2 }")
lua.execute(f"_WALLS['{X - 2},{Y}'] = true; _WALLS['{X - 3},{Y + 1}'] = true; _WALLS['{X - 4},{Y - 1}'] = true; _WALLS['{X - 5},{Y + 2}'] = true")
_k = reval()
_fe = last_reflex()
lua.execute("_WALLS = {}")
check("CROWD SPRINT c11: hurt, 4 within 6 none in sight (horde 0), endurance 2, nearest 2 -> crowd flee SPRINTS",
      _k == "flee" and _fe.get("why") == "crowd_approaching" and lua.eval("_LASTA and _LASTA.op") == "sprint_to",
      str((_k, _fe.get("why"), lua.eval("_LASTA and _LASTA.op"))))
# c11: a bite reaction that ended with nothing wanted left the wait timer set -> the next bite got no wait
reset_reflex(zombies="{}", health=100)
lua.execute("ZBB.Reflex.hitSince = _MS - 60000")
reval()
check("BITE WAIT c11: a reaction over and nothing wanted -> the wait timer clears", lua.eval("ZBB.Reflex.hitSince") is None)
reset_reflex(zombies="{}", health=100)
lua.execute("ZBB.Reflex.hitSince = _MS - 60000")
reval()
lua.execute("_MS = _MS + 200; _PLAYER.hasHitReaction = function() return true end")
lua.execute("_ZOMBIES = { _z(-2, 0), _z(-3, 1), _z(-4, -1), _z(-5, 2) }; _MS = _MS + 100")
check("...a fresh bite mid-crowd -> the flee waits for the reaction (not queued into it)", reval() is None)
lua.execute("_PLAYER.hasHitReaction = function() return false end; ZBB.Reflex.hitSince = nil")
# 3-hour run 5: ~100 shoves in 2 minutes (most LANDED, few knocked down) -> endurance 0 -> 4
reset_reflex(zombies="{ _z(1.2, 0) }", health=100)
_shv = []
for i in range(5):
    _k = reval()
    _shv.append(_k)
    lua.execute("ZBB.Reflex.current.r.status = 'completed'; ZBB.Reflex.current.r.hits = 1; _MS = _MS + 1000")
ev_all = []
_k5 = reval()
ev = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex"]
check("unarmed: 5 shoves in a row land on one zombie and none knocks it down -> no 6th shove (user: 5, 2 s)",
      _shv == ["shove"] * 5 and _k5 != "shove", str((_shv, _k5)))
check("...logged give_up shoves_no_knockdown with the endurance", any(e.get("why") == "shoves_no_knockdown" and "endur" in e for e in ev), str(ev[-3:]))
_k6 = reval()
check("...then steps back from it, facing it (back_off)", _k6 == "back_off" and lua.eval("_LASTA.face") == 1, str((_k6, lua.eval("_LASTA and _LASTA.op"))))
check("...the pause on it is 2 s", lua.eval("ZBB.Reflex.fightBan[1] - _MS") == 2000, str(lua.eval("ZBB.Reflex.fightBan[1] - _MS")))
# unarmed sprint u3 death 1: the back-off stepped him into a second zombie
reset_reflex(zombies="{ _z(1.2, 0), _z(-9, 3) }", health=100)
for i in range(5):
    reval(); lua.execute("ZBB.Reflex.current.r.status = 'completed'; ZBB.Reflex.current.r.hits = 1; _MS = _MS + 1000")
_k = reval()
check("...the same with ANOTHER zombie in sight (9 tiles behind) -> flee (unarmed_group), not back_off",
      _k == "flee" and last_reflex().get("why") == "unarmed_group", str((_k, last_reflex())))
reset_reflex(zombies="{ _z(1.2, 0) }", health=100)
for i in range(4):
    reval(); lua.execute("ZBB.Reflex.current.r.status = 'completed'; ZBB.Reflex.current.r.hits = 1; _MS = _MS + 1000")
lua.execute("_ZOMBIES[1]._prone = true")
reval()
check("...a shove that DOES knock it down resets the count (and it gets stomped)",
      lua.eval("ZBB.Reflex.shoveNoKd[1] == nil") and lua.eval("ZBB.Reflex.current.kind") == "stomp",
      str((lua.eval("ZBB.Reflex.shoveNoKd[1]"), lua.eval("ZBB.Reflex.current and ZBB.Reflex.current.kind"))))
# unarmed sprint u8: a stomp chain on one downed zombie while others came on -> surrounded, dead
reset_reflex(zombies="{ _z(1.0, 0), _z(4.5, 2) }", health=100)
lua.execute("_ZOMBIES[1]._prone = true")
_k = reval()
check("UNARMED, one DOWN at 1 tile and another standing at 5 -> flee (down_others_coming), no stomp chain",
      _k == "flee" and last_reflex().get("why") == "down_others_coming", str((_k, last_reflex())))
reset_reflex(zombies="{ _z(1.0, 0), _z(9, 3), _z(-9, 4) }", health=100)
lua.execute("_ZOMBIES[1]._prone = true")
check("...one down, two more in sight 9-10 off -> flee", reval() == "flee", str(last_reflex()))
reset_reflex(zombies="{ _z(1.0, 0), _z(9, 3) }", health=100)
lua.execute("_ZOMBIES[1]._prone = true")
check("...one down, ONE more in sight 9 off -> still stomps", reval() == "stomp", str(last_reflex()))
reset_reflex(zombies="{ _z(1.0, 0) }", health=100)
lua.execute("_ZOMBIES[1]._prone = true; ZBB.State.events = {}")
_k = reval(); _lr = last_reflex()
check("...a LONE downed zombie -> stomps it, and the blow logs what else is about (near, seen, horde)",
      _k == "stomp" and all(x in _lr for x in ("near", "seen", "horde")), str((_k, _lr)))
reset_reflex(zombies="{ _z(1.0, 0), _z(4.5, 2) }", health=100, inv="{ _thing('Base.BaseballBat') }")
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; _ZOMBIES[1]._prone = true")
check("...ARMED, one down and another standing at 5 -> stomps as before", reval() == "stomp", str(last_reflex()))
# crowd sprint c3: shoves pressed straight out of a sprint never ran (hits -1, "completed" in 99-217 ms)
reset_reflex(zombies="{ _z(1.0, 0) }", health=100)
lua.execute("_SPRINTING = true; _PLAYER.isSprinting = function() return _SPRINTING end; _PLAYER.isRunning = function() return false end; _ATTACKS = 0")
reval()
ticks(5)
_a1 = lua.eval("_ATTACKS")
check("a shove out of a SPRINT: the shove is not pressed at once (settles first), the sprint is dropped",
      _a1 == 0 and lua.eval("_RAWSPRINT") is False, str((_a1, lua.eval("_RAWSPRINT"))))
lua.execute("_SPRINTING = false")
ticks(3)
check("...once he has stopped -> the shove is pressed", lua.eval("_ATTACKS") >= 1, str(lua.eval("_ATTACKS")))
lua.execute("_PLAYER.isSprinting = nil; _PLAYER.isRunning = nil; _SWING = 0; ZBB.Cmd.tickers = {}; _ATTACKS = 0")
reset_reflex(zombies="{ _z(1.2, 0) }", health=100)
lua.execute("ZBB.State.events = {}; _MS = _MS + 5000")
_k = reval()
_lr = last_reflex()
check("blows log endurance and health (the stamina drain is measured)", _k == "shove" and "endur" in _lr and "hp" in _lr,
      str((_k, _lr)))

# sprint v2 (20261130_183450_s1): both deaths were horde flees into MORE zombies beyond the
# 12-tile radius (not in the gap heading); the run is scored against every known zombie
reset_reflex(zombies="{ _z(1.5, 0), _z(9, 1), _z(10, -1), _z(11, 0), _z(10, 2), _z(-16, 0), _z(-17, 1), _z(-16, -1) }",
             health=100)
_k = reval()
fx, fy = lua.eval("_LASTA.x"), lua.eval("_LASTA.y")
import math as _m
_clear = min(_m.hypot(fx + 0.5 - (X + dx), fy + 0.5 - (Y + dy)) for dx, dy in ((-16, 0), (-17, 1), (-16, -1)))
check("horde EAST and 3 more 16 tiles WEST (beyond the radius) -> the run avoids both: not west into them",
      _k == "flee" and fx > int(X) - 10 and _clear >= 6, f"{fx},{fy} from {X},{Y}, clear of the west group {_clear:.1f}")
check("...and still a long run (>= 12 tiles)", _m.hypot(fx - int(X), fy - int(Y)) >= 11.5, f"{fx},{fy}")
lua.execute("_ZOMBIES = {}")
check("R.segDist: point to segment (mid, beyond the end, before the start)",
      abs(lua.eval("ZBB.Reflex.segDist(5, 3, 0, 0, 10, 0)") - 3) < 1e-9
      and abs(lua.eval("ZBB.Reflex.segDist(13, 4, 0, 0, 10, 0)") - 5) < 1e-9
      and abs(lua.eval("ZBB.Reflex.segDist(-3, 4, 0, 0, 10, 0)") - 5) < 1e-9)
reset_reflex(zombies=_HORDE, health=100, inv="{ _thing('Base.BaseballBat') }")
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.State.events = {}")
check("ARMED, 5 within 12, the rest 9 behind (c9: HORDE_N_ARMED 4, not strung out) -> horde flee",
      reval() == "flee" and last_reflex().get("why") == "horde", str(last_reflex()))
reset_reflex(zombies="{ _z(1.5, 0), _z(11, 1), _z(11.5, -1), _z(11.8, 0) }", health=100, inv="{ _thing('Base.BaseballBat') }")
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.State.events = {}")
check("...4 within 12 but STRUNG OUT (one at 1.5, the rest 11+) -> pick off the leader", reval() == "attack"
      and last_reflex().get("why") == "pick_off", str(last_reflex()))
reset_reflex(zombies="{ _z(1.5, 0), _z(9, 1), _z(10, -1) }", health=100, inv="{ _thing('Base.BaseballBat') }")
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.State.events = {}")
check("...ARMED, 3 within 12 (under 4) -> fights the close one", reval() == "attack", str(last_reflex()))
reset_reflex(zombies="{ _z(1.5, 0), _z(9, 1), _z(10, -1), _z(11, 0), _z(10, 2), _z(-9, 0), _z(-10, 1) }",
             health=100, inv="{ _thing('Base.BaseballBat') }")
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.State.events = {}")
check("ARMED, 7 within 12 -> 'flee' horde", reval() == "flee" and last_reflex().get("why") == "horde", str(last_reflex()))
fx, fy = lua.eval("_LASTA.x"), lua.eval("_LASTA.y")
check("...east and west both taken -> out north or south through the gap",
      abs(fy - int(Y)) >= 10, f"{fx},{fy} from {X},{Y}")
reset_reflex(zombies=_HORDE, health=100)
lua.execute(f"_WALLS['{X + 2},{Y + 1}'] = true; _WALLS['{X + 2},{Y - 1}'] = true; _WALLS['{X + 2},{Y}'] = true")
_k = reval()
lua.execute("_WALLS = {}")
check("the 4 far ones behind a wall (no clear line) -> not a horde: shove the close one", _k == "shove", str(_k))
reset_reflex(zombies="{ _z(1.5, 0), _z(8, 1), _z(9, -1) }", health=100)
check("UNARMED, 3 within 12 (night_open: 3-4 took him 100 -> 0 in 30 s) -> horde flee, not a shove", reval() == "flee")
reset_reflex(zombies="{ _z(1.5, 0), _z(8, 1) }", health=100)
check("...UNARMED, 2 within 12 -> shove the close one", reval() == "shove")

# user (watching live): each flee ran a short way and STOPPED in their sight; they caught up
reset_reflex(zombies="{ _z(8, 0) }", health=100)
lua.execute("ZBB.Reflex.lastFleeEnd = _MS - 200; ZBB.Reflex.chaseLegs = 0; ZBB.State.events = {}")
_k = reval()
check("a flee just completed, one zombie still in sight 8 tiles off -> the next leg at once ('still_in_sight')",
      _k == "flee" and last_reflex().get("why") == "still_in_sight", str(last_reflex()))
check("...a JOG (none within 6) and a long one (>= 15 tiles), away from it",
      lua.eval("_LASTA.op") == "run_to" and lua.eval("_LASTA.x") <= X - 15, str((lua.eval("_LASTA.op"), lua.eval("_LASTA.x"), X)))
reset_reflex(zombies="{ _z(8, 0) }", health=100)
lua.execute("ZBB.Reflex.lastFleeEnd = _MS - 2000; ZBB.Reflex.chaseLegs = 0")
check("...the flee ended 2 s ago (the agent has it) -> no reflex leg", reval() is None)
reset_reflex(zombies="{ _z(8, 0) }", health=100)
lua.execute(f"_WALLS['{X + 5},{Y}'] = true; ZBB.Reflex.lastFleeEnd = _MS - 200; ZBB.Reflex.chaseLegs = 0")
_k = reval()
lua.execute("_WALLS = {}")
check("...out of sight (a wall between) -> stops (and the leg count resets)", _k is None and lua.eval("ZBB.Reflex.chaseLegs") == 0, str(_k))
reset_reflex(zombies="{ _z(8, 0) }", health=100)
lua.execute("ZBB.Reflex.lastFleeEnd = _MS - 200; ZBB.Reflex.chaseLegs = 6")
check("...after 6 legs in a row -> no more (the agent decides)", reval() is None)
lua.execute("ZBB.Reflex.lastFleeEnd = nil; ZBB.Reflex.chaseLegs = 0")

reset_reflex(zombies="{ _z(12, 0) }", health=100)
lua.execute("ZBB.Reflex.lastFleeEnd = _MS - 200; ZBB.Reflex.chaseLegs = 0")
check("...the nearest 12 tiles off (s2: 30 min of jogging from far ones) -> no leg: they only rush when close", reval() is None)
lua.execute("ZBB.Reflex.lastFleeEnd = nil; ZBB.Reflex.chaseLegs = 0")

# try 3 (20261130_093054_s1): outrunning on open ground fails -- shelter behind a door
_HORDE_E = "{ _z(8, 0), _z(9, 1), _z(10, -1), _z(11, 0), _z(10, 2) }"
reset_reflex(zombies=_HORDE_E, health=100)
lua.execute("ZBB.State.events = {}; SDOOR._open = false; ZBB.Reflex.shelterBad = {}")
_k = reval()
check("horde to the east, a shut exterior door 5 tiles west -> 'shelter' at that door",
      _k == "shelter" and lua.eval("_LASTA.op") == "shelter" and lua.eval("_LASTA.x") == X - 5, str((_k, lua.eval("_LASTA.op"))))
lua.execute("ZBB.Reflex.current.r.status = 'running'; _MS = _MS + 200")
lua.execute("_ZOMBIES = { _z(1.5, 0), _z(9, 1), _z(10, -1), _z(11, 0), _z(10, 2) }")
check("...a zombie closing in mid-run does not cut the shelter short", reval() is None
      and lua.eval("ZBB.Reflex.current.kind") == "shelter")
# c13 s1: fit and armed, horde hold on, only ONE left within 12 -> no horde flee (he fights 1-2)
reset_reflex(zombies="{ _z(5, 0) }", health=100, inv="{ _thing('Base.BaseballBat') }")
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.Reflex.hordeUntil = _MS + 8000")
_k3 = reval()
check("HORDE HOLD c13: fit and armed, hold on, one left within 12 -> no horde flee", not (_k3 == "flee"
      and last_reflex().get("why") == "horde"), str((_k3, last_reflex())))
reset_reflex(zombies="{ _z(5, 0) }", health=100)
lua.execute("ZBB.Reflex.hordeUntil = _MS + 8000")
_k3 = reval()
check("...UNARMED, the same -> the hold still runs (flee or shelter, why horde)", _k3 in ("flee", "shelter")
      and last_reflex().get("why") == "horde", str((_k3, last_reflex())))
lua.execute("ZBB.Reflex.hordeUntil = nil")
_save_cur = lua.eval("ZBB.Reflex.current")
reset_reflex(zombies=_HORDE_E, health=100, inv="{ _thing('Base.BaseballBat') }")
lua.execute("_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; ZBB.State.events = {}; SDOOR._open = false; ZBB.Reflex.shelterBad = {}")
_k2 = reval()
check("SHELTER c11 s2: the same horde, ARMED and fit -> runs in the open (flee horde), no shelter",
      _k2 == "flee" and last_reflex().get("why") == "horde", str((_k2, last_reflex())))
reset_reflex(zombies=_HORDE_E, health=100)
lua.execute("ZBB.State.events = {}; SDOOR._open = false; ZBB.Reflex.shelterBad = {}")
reval()
lua.execute("ZBB.Reflex.current.r.status = 'running'; _MS = _MS + 200")
lua.execute("ZBB.Reflex.current.r.status = 'failed'; ZBB.Reflex.current.r.reason = 'stopped'; _MS = _MS + 200; _ZOMBIES = " + _HORDE_E)
check("...the shelter failed -> that door is banned, plain horde flee", reval() == "flee"
      and lua.eval(f"ZBB.Reflex.shelterBad['{X - 5},{Y}'] ~= nil") is True)
reset_reflex(zombies="{ _z(-8, 0), _z(-9, 1), _z(-10, -1), _z(-11, 0), _z(-10, 2) }", health=100)
lua.execute("ZBB.Reflex.shelterBad = {}")
check("horde to the WEST, between Tom and the door -> no shelter there, flee", reval() == "flee")
# swarm deaths: each flee logs what it started from (tired? cut off? why no door?)
_fe = last_reflex()
check("...the horde flee logs n, endurance, health, op (a WALK at 8.5: c13 FLEE_WALK_D 8), distance, nearest, door scan",
      _fe.get("n") == 5 and _fe.get("endur") == 0 and _fe.get("hp") == 100 and _fe.get("op") == "walk_to"
      and _fe.get("dist", 0) >= 15 and 8 <= _fe.get("dmin", 0) <= 8.6 and _fe.get("doors") == 1 and _fe.get("d_lead") == 1,
      str(_fe))
reset_reflex(zombies=_HORDE_E, health=100)
lua.execute("SDOOR._locked = true")
check("door locked -> flee", reval() == "flee")
# c11 (drag-down 2 of 20261202_113222_s1): a door with zombies round a corner near it
lua.execute("SDOOR._locked = false")
reset_reflex(zombies="{ _z(8, 0), _z(9, 1), _z(10, -1), _z(11, 0), _z(10, 2), _z(-7, 3) }", health=100)
lua.execute(f"ZBB.State.events = {{}}; SDOOR._open = false; ZBB.Reflex.shelterBad = {{}}; _WALLS['{X - 7},{Y + 3}'] = true")
_k = reval()
_fe = last_reflex()
lua.execute("_WALLS = {}")
check("SHELTER c11: one OUT OF SIGHT within 6 of the door's outside -> no shelter there, flee",
      _k == "flee" and _fe.get("d_unseen") == 1, str((_k, _fe)))
reset_reflex(zombies="{ _z(8, 0), _z(9, 1), _z(10, -1), _z(11, 0), _z(10, 2), _z(-7, 11) }", health=100)
lua.execute(f"ZBB.State.events = {{}}; SDOOR._open = false; ZBB.Reflex.shelterBad = {{}}; _WALLS['{X - 7},{Y + 11}'] = true")
_k = reval()
lua.execute("_WALLS = {}")
check("...the hidden one 11 tiles from the door -> shelter as before", _k == "shelter", str(_k))
lua.execute("SDOOR._locked = true")
lua.execute(f"SDOOR._locked = false; _sq({X - 5}, {Y}, 0)._objs = {{}}")

# horde15_town (20261130_115748_s1): sheltered, then 17 got in -- slip out the far side
lua.execute(f"""EDOOR = {{ _class = "IsoDoor", _open = false, isNorth = function() return false end,
    IsOpen = function(self) return self._open end, isLocked = function() return false end,
    isLockedByKey = function() return false end, isBarricaded = function() return false end,
    getSquare = function() return _sq({X - 8}, {Y}, 0) end }}
table.insert(_sq({X - 8}, {Y}, 0)._objs, EDOOR)
_sq({X - 8}, {Y}, 0)._room = {{}}           -- inside; (X-9) is the street
_sq({int(X)}, {int(Y)}, 0)._room = {{}}     -- Tom is indoors""")
reset_reflex(zombies="{}", health=90)
lua.execute(f"ZBB.Reflex.shelteredAt = _MS - 1000; ZBB.Reflex.shelterAt = {{ {X} + 1, {Y} }}; ZBB.Reflex.slipped = false; ZBB.State.events = {{}}")
_k = reval()
check("just sheltered behind the east door, indoors -> 'slip_out' by the west door, leaving through it",
      _k == "slip_out" and lua.eval("_LASTA.op") == "shelter" and lua.eval("_LASTA.leave") is True
      and lua.eval("_LASTA.x") == X - 8, str((_k, lua.eval("_LASTA.op"), lua.eval("_LASTA.x"))))
lua.execute("ZBB.Reflex.current.r.status = 'completed'; _MS = _MS + 500")
check("...one try per shelter", reval() != "slip_out")
reset_reflex(zombies="{ _z(-10, 0) }", health=90)
lua.execute(f"ZBB.Reflex.shelteredAt = _MS - 1000; ZBB.Reflex.shelterAt = {{ {X} + 1, {Y} }}; ZBB.Reflex.slipped = false")
check("...a zombie waiting outside that door -> no slip out there", reval() != "slip_out")
# sprint v3: sheltered, then 0.2 s later the HORDE flee ran him back out of the house
reset_reflex(zombies="{ _z(6, 0), _z(7, 1), _z(8, -1) }", health=100)
lua.execute(f"ZBB.Reflex.shelteredAt = _MS - 1000; ZBB.Reflex.shelterAt = {{ {X} + 1, {Y} }}; ZBB.Reflex.slipped = false; ZBB.State.events = {{}}")
_k = reval()
check("just sheltered, indoors, the horde still in sight -> 'slip_out' by the far door (not a horde flee out)",
      _k == "slip_out" and lua.eval("_LASTA.leave") is True and lua.eval("_LASTA.x") == X - 8, str((_k, last_reflex())))
reset_reflex(zombies="{ _z(6, 0), _z(7, 1), _z(8, -1) }", health=100)
lua.execute(f"ZBB.Reflex.shelteredAt = _MS - 1000; ZBB.Reflex.shelterAt = {{ {X} + 1, {Y} }}; ZBB.Reflex.slipped = true")
check("...slip-out already tried (no safe door) -> stays inside: no flee", reval() is None, str(last_reflex()))
reset_reflex(zombies="{ _z(1.5, 0), _z(7, 1), _z(8, -1) }", health=100)
lua.execute(f"ZBB.Reflex.shelteredAt = _MS - 1000; ZBB.Reflex.shelterAt = {{ {X} + 1, {Y} }}; ZBB.Reflex.slipped = true")
check("...but one INSIDE within reach -> acts (flees the horde)", reval() == "flee", str(last_reflex()))
lua.execute(f"_sq({X - 8}, {Y}, 0)._objs = {{}}; _sq({X - 8}, {Y}, 0)._room = nil; _sq({int(X)}, {int(Y)}, 0)._room = nil; ZBB.Reflex.shelterAt = nil; ZBB.Reflex.shelteredAt = nil")

# user (live): Tom swung at the air at a zombie behind a closed door
reset_reflex(zombies="{ _z(2, 0) }", health=100, inv="{ _thing('Base.BaseballBat') }")
lua.execute(f"_INV[1]._class = 'HandWeapon'; _PRIM = _INV[1]; _WALLS['{X + 1},{Y}'] = true")
check("zombie 2 tiles away behind a WALL -> no attack (nothing reachable)", reval() is None)
st = json.loads(lua.eval("ZBB.State.build(_PLAYER)"))
lua.execute(f"""_WALLS = {{}}
DOOR = {{ _class = 'IsoDoor', _open = false, IsOpen = function(s) return s._open end,
    isLocked = function() return false end, isBarricaded = function() return false end,
    getSquare = function() return _sq({X + 1}, {Y}, 0) end }}
_DOORS['{X + 1},{Y}'] = DOOR; table.insert(_sq({X + 1}, {Y}, 0)._objs, DOOR)
ZBB.State.events = {{}}""")
check("zombie behind a CLOSED DOOR, healthy, armed -> 'breach' (open it and fight)", reval() == "breach",
      str(last_reflex()))
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; ZBB.Reflex.shelteredAt = _MS - 5000; ZBB.State.events = {}")
_k = reval()
check("...but 5 s after sheltering behind that door from a horde -> never breach it (live: the horde poured in)",
      _k != "breach", str(_k))
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; ZBB.Reflex.shelteredAt = nil; ZBB.Reflex.pendingBack = nil; ZBB.Reflex.backLeft = 0")
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _HEALTH = 40; ZBB.State.events = {}")
check("...at health 40 -> BACK AWAY from the door, facing it (never turn his back)", reval() == "back_off"
      and last_reflex().get("why") == "zombie_at_door" and lua.eval("_LASTA.op") == "step_to"
      and lua.eval("_LASTA.face") is not None, str(last_reflex()))
lua.execute("ZBB.Reflex.current = nil; _HEALTH = 100; DOOR._open = true")
check("door open -> the zombie is reachable: 'attack'", reval() == "attack")
lua.execute("_DOORS = {}")

# user (live): a knocked-down zombie must be stomped before it gets up
reset_reflex(zombies="{ _z(2, 0) }", health=100)
lua.execute("_ZOMBIES[1]._prone = true; ZBB.State.events = {}")
check("a DOWNED zombie 2 tiles away, nothing standing -> 'stomp'", reval() == "stomp", str(last_reflex()))
# live: 109 stomps in 2 minutes on downed zombies that did not die
reset_reflex(zombies="{ _z(1.0, 0) }", health=100)
lua.execute("_ZOMBIES[1]._prone = true; ZBB.Reflex.stomps = {}; ZBB.Reflex.stompBan = {}; ZBB.Reflex.noDmgBan = {}; ZBB.Reflex.pendingBack = nil; ZBB.State.events = {}")
n_st = 0
for _ in range(10):
    k = reval()
    if k == "stomp":
        n_st += 1
    lua.execute("if ZBB.Reflex.current then ZBB.Reflex.current.r.status = 'completed'; ZBB.Reflex.current.r.reason = 'stomp' end")
    lua.execute("_MS = _MS + 100")
check("one downed zombie that will not die: at most 6 stomps, then it is left alone", n_st == 6, str(n_st))
ends = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex_end"]
check("each finished reflex action is logged with how it ended (reflex_end status/reason)",
      ends and ends[0]["act"] == "stomp" and ends[0]["status"] == "completed" and ends[0]["reason"] == "stomp", str(ends[:1]))
lua.execute("_MS = _MS + 11000")
check("...and stomped again once the 10 s ban is over", reval() == "stomp")
# Issue 3: an agent run with a zombie within 6 is not routed (a fence may be the way out)
reset_reflex(zombies="{ _z(-4, 0) }", health=100)
lua.execute(f"_HOPS = {{}}; for y = {Y} - 3, {Y} + 3 do _HOPS[({X} + 5) .. ',' .. y] = true end")
SEQ[0] += 1
lua.execute("_QUEUE = {}; _QOBJ.current = nil")
proc(json.dumps(env([{"op": "run_to", "x": X + 10, "y": Y}], seq=SEQ[0], issued_ms=int(lua.eval("_MS")))))
_st = st_of(SEQ[0])
check("ROUTE: an agent run_to with a zombie within 6 -> not routed (a fence may be the way out)",
      queue_types() == ["ISWalkToTimedAction"], str((_st, queue_types())))
lua.execute("_HOPS = {}; _QUEUE = {}; _QOBJ.current = nil")
# Issue 2: misses (hits 0) walk the aim, then the target is left alone. k2: a miss moves
# it only after STOMP_MISS_ROTATE (2) in a row
reset_reflex(zombies="{ _z(1.0, 0) }", health=100)
lua.execute("ZBB.Reflex.KILL_TECH = false; _ZOMBIES[1]._prone = true; ZBB.Reflex.stomps = {}; ZBB.Reflex.stompBan = {}; ZBB.Reflex.noDmgBan = {}; ZBB.Reflex.pendingBack = nil; ZBB.State.events = {}")
_aims = []
for _ in range(6):
    k = reval()
    if k == "stomp":
        _aims.append(lua.eval("_LASTA.aim"))
    lua.execute("if ZBB.Reflex.current then ZBB.Reflex.current.r.status = 'completed'; ZBB.Reflex.current.r.reason = 'stomp'; ZBB.Reflex.current.r.hits = 0 end")
    lua.execute("_MS = _MS + 3000")
_gu = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex" and e.get("why") == "stomp_misses"]
check("STOMP AIM: 4 misses in a row try aims 0, 0, 0, 1 (3 a guess), then give up on it ('stomp_misses')",
      _aims == [0, 0, 0, 1] and len(_gu) == 1, str((_aims, _gu)))
lua.execute("ZBB.Reflex.KILL_TECH = true")
# crowd loop c1: the kill technique holds with KILL_FOCUS off -- misses keep aim 0
reset_reflex(zombies="{ _z(1.0, 0) }", health=100)
lua.execute("ZBB.Reflex.KILL_FOCUS = false; _ZOMBIES[1]._prone = true; ZBB.Reflex.stomps = {}; ZBB.Reflex.stompBan = {}; ZBB.Reflex.noDmgBan = {}; ZBB.Reflex.pendingBack = nil; ZBB.Reflex.stompAim = {}; ZBB.State.events = {}")
_aims, _waist = [], []
for _ in range(6):
    if reval() == "stomp":
        _aims.append(lua.eval("_LASTA.aim"))
        _waist.append(lua.eval("_LASTA.waist"))
    lua.execute("if ZBB.Reflex.current then ZBB.Reflex.current.r.status = 'completed'; ZBB.Reflex.current.r.reason = 'stomp'; ZBB.Reflex.current.r.hits = 0 end")
    lua.execute("_MS = _MS + 3000")
_gu = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex" and e.get("act") == "give_up"]
check("KILL TECH, focus off: misses keep aim 0, the waist stance is asked for, then it is left alone",
      _aims and set(_aims) == {0} and all(_waist) and len(_aims) <= 4 and len(_gu) >= 1, str((_aims, _waist, _gu)))
reset_reflex(zombies="{ _z(1.0, 0) }", health=100)
lua.execute("_ZOMBIES[1]._prone = true; ZBB.Reflex.stomps = {}; ZBB.Reflex.stompBan = {}; ZBB.Reflex.noDmgBan = {}; ZBB.Reflex.pendingBack = nil")
_aims = []
for hits in (0, 1, 1):
    if reval() == "stomp":
        _aims.append(lua.eval("_LASTA.aim"))
    lua.execute(f"if ZBB.Reflex.current then ZBB.Reflex.current.r.status = 'completed'; ZBB.Reflex.current.r.reason = 'stomp'; ZBB.Reflex.current.r.hits = {hits} end")
    lua.execute("_MS = _MS + 3000")
check("...a stomp that connects (no health read) KEEPS its aim (one miss no longer moves it)", _aims == [0, 0, 0], str(_aims))
# AIM (k2 + k4): a weak landing does NOT move the aim (aim 0 is the head); a strong one pins it
reset_reflex(zombies="{ _z(1.0, 0) }", health=100)
lua.execute("""_ZOMBIES[1]._prone = true; ZBB.Reflex.stomps = {}; ZBB.Reflex.stompBan = {}; ZBB.Reflex.noDmgBan = {}; ZBB.Reflex.pendingBack = nil; ZBB.Reflex.stompAim = {}
_ZH = 1.6; _ZOMBIES[1].getHealth = function() return _ZH end""")
_aims = []
for after in (1.55, 1.0, 0.95, 0.9):
    if reval() == "stomp":
        _aims.append(lua.eval("_LASTA.aim"))
    lua.execute(f"_ZH = {after}; if ZBB.Reflex.current then ZBB.Reflex.current.r.status = 'completed'; ZBB.Reflex.current.r.reason = 'stomp'; ZBB.Reflex.current.r.hits = 1 end")
    lua.execute("_MS = _MS + 3000")
check("AIM: weak (0.05) keeps aim 0; strong (0.55) pins it as best",
      _aims == [0, 0, 0, 0] and lua.eval("ZBB.Reflex.stompAim[1].best") == 0, str(_aims))
# baseline 20261203_165905 s8: 91 landed stomps (hits 1) at one zombie, health never moved
reset_reflex(zombies="{ _z(1.0, 0) }", health=100)
lua.execute("""_ZOMBIES[1]._prone = true; ZBB.Reflex.stomps = {}; ZBB.Reflex.stompBan = {}; ZBB.Reflex.noDmgBan = {}; ZBB.Reflex.pendingBack = nil; ZBB.Reflex.stompAim = {}
_ZOMBIES[1].getHealth = function() return 1.7 end""")
n_st = 0
for _ in range(6):
    if reval() == "stomp":
        n_st += 1
    lua.execute("if ZBB.Reflex.current then ZBB.Reflex.current.r.status = 'completed'; ZBB.Reflex.current.r.reason = 'stomp'; ZBB.Reflex.current.r.hits = 1 end")
    lua.execute("_MS = _MS + 2000")
check("NO DAMAGE: 2 landed stomps that take no health -> the target is left alone (#44, was 4)", n_st == 2, str(n_st))
# user: on the waist, facing the head guess -- a clean miss means the head is behind: flip
reset_reflex(zombies="{ _z(1.0, 0) }", health=100)
lua.execute("ZBB.Reflex.KILL_FOCUS = true; _ZOMBIES[1]._prone = true; ZBB.Reflex.stomps = {}; ZBB.Reflex.stompBan = {}; ZBB.Reflex.noDmgBan = {}; ZBB.Reflex.pendingBack = nil; ZBB.Reflex.stompAim = {}")
_aims = []
for _ in range(5):
    if reval() == "stomp":
        _aims.append(lua.eval("_LASTA.aim"))
    lua.execute("if ZBB.Reflex.current then ZBB.Reflex.current.r.status = 'completed'; ZBB.Reflex.current.r.reason = 'stomp'; ZBB.Reflex.current.r.hits = 0 end")
    lua.execute("_MS = _MS + 3000")
lua.execute("ZBB.Reflex.KILL_FOCUS = false")
check("KILL FOCUS (waist stance): a clean miss keeps the aim on the head (no flip); the 5th is refused", _aims == [0, 0, 0, 0], str(_aims))
# t7: 18 landings of 0.01-0.24 on one zombie -- under KILL_FOCUS weak landings count too
reset_reflex(zombies="{ _z(1.0, 0) }", health=100)
lua.execute("""ZBB.Reflex.KILL_FOCUS = true; _ZOMBIES[1]._prone = true; ZBB.Reflex.stomps = {}; ZBB.Reflex.stompBan = {}; ZBB.Reflex.noDmgBan = {}; ZBB.Reflex.pendingBack = nil; ZBB.Reflex.stompAim = {}
_ZH = 1.7; _ZOMBIES[1].getHealth = function() return _ZH end""")
n_st = 0
for _ in range(6):
    if reval() == "stomp":
        n_st += 1
    lua.execute("_ZH = _ZH - 0.05; if ZBB.Reflex.current then ZBB.Reflex.current.r.status = 'completed'; ZBB.Reflex.current.r.reason = 'stomp'; ZBB.Reflex.current.r.hits = 1 end")
    lua.execute("_MS = _MS + 2000")
lua.execute("ZBB.Reflex.KILL_FOCUS = false")
check("KILL FOCUS: 4 weak landings (0.05 each) -> left alone until it falls elsewhere", n_st == 4, str(n_st))
# t9: 114 clean misses at one zombie -- under KILL_FOCUS misses count toward the same cap
reset_reflex(zombies="{ _z(1.0, 0) }", health=100)
lua.execute("ZBB.Reflex.KILL_FOCUS = true; _ZOMBIES[1]._prone = true; ZBB.Reflex.stomps = {}; ZBB.Reflex.stompBan = {}; ZBB.Reflex.noDmgBan = {}; ZBB.Reflex.pendingBack = nil; ZBB.Reflex.stompAim = {}")
n_st = 0
for _ in range(6):
    if reval() == "stomp":
        n_st += 1
    lua.execute("if ZBB.Reflex.current then ZBB.Reflex.current.r.status = 'completed'; ZBB.Reflex.current.r.reason = 'stomp'; ZBB.Reflex.current.r.hits = 0 end")
    lua.execute("_MS = _MS + 2000")
lua.execute("ZBB.Reflex.KILL_FOCUS = false")
check("KILL FOCUS: 4 clean misses in a row -> left alone until it falls elsewhere", n_st == 4, str(n_st))
# c13 (3-hour run 20261202_203539_s1): an id the bridge refuses -> the plain stomp had no
# target, so the cap never counted it: 611 stomps in 10 min at endurance 4
reset_reflex(zombies="{ _z(1.0, 0) }", health=100)
lua.execute("_ZOMBIES[1]._prone = true; _ZOMBIES[1].getOnlineID = function() return -5 end; ZBB.Reflex.stomps = {}; ZBB.Reflex.stompBan = {}; ZBB.Reflex.noDmgBan = {}; ZBB.Reflex.pendingBack = nil; ZBB.State.events = {}")
n_st = 0
for _ in range(14):
    if reval() == "stomp":
        n_st += 1
    lua.execute("if ZBB.Reflex.current then ZBB.Reflex.current.r.status = 'completed'; ZBB.Reflex.current.r.reason = 'stomp' end")
    lua.execute("_MS = _MS + 100")
_rf = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex" and "refused" in str(e.get("result"))]
check("STOMP CAP c13: target id refused -> plain stomps still count against the cap (6, then left alone)", n_st == 6, str(n_st))
check("...the refusal logs the id it refused", _rf and _rf[0].get("target") == -5, str(_rf[:1]))
# live (horde15_town 2): 109 stomps, each "failed timeout" after 5 s -- 9 min stuck
reset_reflex(zombies="{ _z(1.0, 0) }", health=100)
lua.execute("_ZOMBIES[1]._prone = true; ZBB.Reflex.stomps = {}; ZBB.Reflex.stompBan = {}; ZBB.Reflex.noDmgBan = {}; ZBB.Reflex.pendingBack = nil; ZBB.Reflex.stompFails = {}")
n_st = 0
for _ in range(6):
    if reval() == "stomp":
        n_st += 1
    lua.execute("if ZBB.Reflex.current then ZBB.Reflex.current.r.status = 'failed'; ZBB.Reflex.current.r.reason = 'timeout' end")
    lua.execute("_MS = _MS + 5000")
check("stomps that FAIL (5 s timeouts, which never fill the 15 s cap): 3, then the target is left alone",
      n_st == 3, str(n_st))
lua.execute("_MS = _MS + 31000")
check("...and tried again 30 s later", reval() == "stomp")

reset_reflex(zombies="{ _z(2, 0), _z(1.5, 1) }", health=100)
lua.execute("_ZOMBIES[1]._prone = true")
check("a downed one and a STANDING one close -> deal with the standing one first ('shove')", reval() == "shove")

# housekeeping
reset_reflex(inv="{ _thing('Base.WaterBottle', { water = 1.0 }) }", moods="{ THIRST = 1 }")
check("thirsty, water carried, nothing near, agent idle -> 'drink'", reval() == "drink")
lua.execute("_finish(true)")
check("...and not again within the cooldown", reval() is None)

reset_reflex(inv="{ _food('Base.Apple') }", moods="{ HUNGRY = 1 }")
check("hungry, food carried -> 'eat'", reval() == "eat")
reset_reflex(inv="{ _food('Base.Apple') }", moods="{ HUNGRY = 1 }")
lua.execute("_INV[1].isRotten = function() return true end")
check("only rotten food -> does not eat it", reval() is None)
# live (food-cap check): a slow health drain to death, no zombie near, raw
# sausage / dead mouse / bugs carried, the eat reflex had run 6 times
reset_reflex(inv="{ _food('Base.Sausage') }", moods="{ HUNGRY = 1 }")
lua.execute("_INV[1].isbDangerousUncooked = function() return true end")
check("only RAW sausage (DangerousUncooked) -> does not eat it", reval() is None)
lua.execute("_INV[1].isCooked = function() return true end")
check("...cooked -> eats it", reval() == "eat")
reset_reflex(inv="{ _food('Base.Cockroach'), _food('Base.Apple') }", moods="{ HUNGRY = 1 }")
lua.execute("_INV[1].getUnhappyChange = function() return 20 end; ZBB.State.events = {}")
k = reval()
ev = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex"]
check("a cockroach and an apple -> eats the APPLE (bugs last), and the event names it",
      k == "eat" and ev and ev[-1].get("item") == "Base.Apple", str((k, ev[-1:])))
reset_reflex(inv="{ _food('Base.Cockroach') }", moods="{ HUNGRY = 1 }")
lua.execute("_INV[1].getUnhappyChange = function() return 20 end")
check("...only a cockroach -> eats it (safe, just miserable)", reval() == "eat")
reset_reflex(inv="{ _food('Base.DeadMouse') }")
lua.execute("_INV[1].isbDangerousUncooked = function() return true end")
inv = json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["inventory"]
check("state: a raw dead mouse is NOT food to the agent (unsafe_food, so it is junk)",
      inv and not inv[0].get("food") and inv[0].get("unsafe_food"), str(inv[:1]))
check("the loot Food tag skips raw meat and bugs", lua.eval("ZBB.Ops.safeFood(_INV[1])") is False)
# #77 (point 9 proof run): the only "food" carried was a Base.Cigarillo (isFood, no hunger
# value); the eat reflex picked it 324 times in 130 min and find_food stayed damped
reset_reflex(inv="{ _food('Base.Cigarillo') }", moods="{ HUNGRY = 1 }")
lua.execute("_INV[1].getHungChange = function() return 0 end")
check("#77: only a cigarillo (no hunger value) -> the eat reflex does not 'eat' it", reval() is None)
inv = json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["inventory"]
check("#77: state: a cigarillo is neither food nor unsafe_food",
      inv and not inv[0].get("food") and not inv[0].get("unsafe_food"), str(inv[:1]))
check("#77: the loot Food tag skips a cigarillo", lua.eval("ZBB.Ops.safeFood(_INV[1])") is False)
reset_reflex(inv="{ _food('Base.Cigarillo'), _food('Base.Apple') }", moods="{ HUNGRY = 1 }")
lua.execute("_INV[1].getHungChange = function() return 0 end; ZBB.State.events = {}")
k = reval()
ev = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex"]
check("#77: a cigarillo and an apple -> eats the APPLE", k == "eat" and ev and ev[-1].get("item") == "Base.Apple", str((k, ev[-1:])))
reset_reflex(inv="{ _food('Base.Apple') }", moods="{ HUNGRY = 1 }")
lua.execute("_INV[1].getHungChange = nil")
check("#77: no hunger getter -> old behaviour (still food, eats it)", reval() == "eat")

reset_reflex(inv="{ _thing('Base.Bandage', { bandage = true }), _thing('Base.WaterBottle', { water = 1.0 }) }",
             moods="{ THIRST = 2 }")
lua.execute("""_PARTS = { { getType = function() return "Hand_L" end, bleeding = function() return true end,
    bandaged = function() return false end, scratched = function() return false end,
    bitten = function() return false end, deepWounded = function() return false end,
    isCut = function() return false end, haveBullet = function() return false end,
    getFractureTime = function() return 0 end } }""")
check("bleeding AND thirsty -> 'bandage' first", reval() == "bandage")
# live (2nd footwork check): bandaged at 44 health with zombies 7+ tiles off; dead 10 s later
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(9, 0) }")
check("...a zombie 9 tiles away -> NOT now (fast shamblers cover that in 3 s)", reval() != "bandage")
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = {}")
check("...and with it gone -> bandages", reval() == "bandage")
# live (loop check 4): bled 1.3/s for a minute, 4 bandages carried, agent busy fleeing
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(8, 0) }; _HEALTH = 50")
lua.execute("ISTimedActionQueue.add(_mk('AgentWalk'))")          # the agent is busy
check("BLEEDING at 50 health, zombie 8 tiles off, agent busy -> bandages NOW (preempts)", reval() == "bandage"
      and last_reflex().get("why") == "bleeding_badly", str(last_reflex()))
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(8, 0) }; _HEALTH = 80; ZBB.Reflex.hpHist = {}")
check("...at 80 health the same -> waits for a 12-tile gap", reval() != "bandage")
# crowd c8 s1 (20261204_172158_s1): an unbandaged neck SCRATCH, bleeding() false, drained 92 -> 32 in 70 s
lua.execute("""_PARTS = { { getType = function() return "Neck" end, bleeding = function() return false end,
    bandaged = function() return false end, scratched = function() return true end,
    bitten = function() return false end, deepWounded = function() return false end,
    isCut = function() return false end, haveBullet = function() return false end,
    getFractureTime = function() return 0 end, getBleedingTime = function() return 0 end,
    getScratchTime = function() return 7.5 end, getCutTime = function() return 0 end,
    getBiteTime = function() return 0 end, getDeepWoundTime = function() return 0 end } }""")
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(8, 0) }; _HEALTH = 50; ZBB.Reflex.hpHist = {}")
check("OPEN SCRATCH (bleeding() false, scratchTime 7.5) at 50, one 8 off -> bandages now", reval() == "bandage",
      str(last_reflex()))
lua.execute("_PARTS[1].getScratchTime = function() return 0 end")
check("...scratchTime 0 (healed over) -> not an open wound", lua.eval("ZBB.Ops.woundOpen(_PARTS[1])") is False)
lua.execute("""_PARTS = { { getType = function() return "Hand_L" end, bleeding = function() return true end,
    bandaged = function() return false end, scratched = function() return false end,
    bitten = function() return false end, deepWounded = function() return false end,
    isCut = function() return false end, haveBullet = function() return false end,
    getFractureTime = function() return 0 end } }""")
# 3-hour run 4: 34 health lost in one 10 s horde flee, bleeding, the zombie 9 off
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(8, 0) }; _HEALTH = 80")
lua.execute("ZBB.Reflex.hpHist = { { t = _MS - 2000, hp = 86 } }")
check("...but a HEAVY bleed (6 lost in 2 s, none within 2) at 8 tiles -> bandages now (gap 7)", reval() == "bandage",
      str(last_reflex()))
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(6, 0) }; _HEALTH = 80")
lua.execute("ZBB.Reflex.hpHist = { { t = _MS - 2000, hp = 86 } }")
check("...the same heavy bleed with one at 6 tiles -> not yet", reval() != "bandage", str(last_reflex()))
lua.execute("ZBB.Reflex.hpHist = {}")
# 3-hour run 2: bitten, then long flees with none near (11.7, 14.9 tiles): 69 -> 43 -> 8 -> dead
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(12, 0) }; _HEALTH = 43")
lua.execute("ZBB.Reflex.lastFleeEnd = _MS - 200; ZBB.Reflex.chaseLegs = 0")
check("BLEEDING at 43, a flee just ended, one still in sight 12 off -> bandage, not another leg",
      reval() == "bandage", str(last_reflex()))
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(5, 0) }; _HEALTH = 43")
lua.execute("ZBB.Reflex.lastFleeEnd = _MS - 200; ZBB.Reflex.chaseLegs = 0")
check("...one 5 tiles off (inside the 11-tile gap) -> keeps running", reval() == "flee", str(last_reflex()))
lua.execute("ZBB.Reflex.lastFleeEnd = nil")
# sprint s8 death 2: a rag carried, health 20, bandages cut short by horde flees from ONE zombie 11 off
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(9, 0) }; _HEALTH = 20; ZBB.Reflex.hpHist = {}")
lua.execute("ZBB.Reflex.hordeUntil = _MS + 8000")
_k = reval()
check("BLEEDING at 20, bandage carried, horde hold on, one 9 off -> bandage, not a horde flee (gap 8)",
      _k == "bandage", str((_k, last_reflex())))
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(7, 0) }; _HEALTH = 20; ZBB.Reflex.hpHist = {}")
lua.execute("ZBB.Reflex.hordeUntil = _MS + 8000")
_k = reval()
check("...one 7 off (inside 8) -> the horde flee", _k == "flee" and last_reflex().get("why") == "horde", str((_k, last_reflex())))
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(9, 0) }; _HEALTH = 70; ZBB.Reflex.hpHist = {}")
lua.execute("ZBB.Reflex.hordeUntil = _MS + 8000")
_k = reval()
check("...at 70 health (not urgent), one 9 off -> still the horde flee (gap 11)",
      _k == "flee" and last_reflex().get("why") == "horde", str((_k, last_reflex())))
lua.execute("ZBB.Reflex.hordeUntil = nil; ZBB.Reflex.current = nil; _QUEUE = {}; _QOBJ.current = nil")
# unarmed sprint u4: fresh respawns, no bandage, a shirt taken off to rip -- bled out with it in the bag
lua.execute("_INV_B = _INV; _INV = { _cloth('Base.Tshirt_White', 'COTTON', false) }")
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(14, 0) }; _HEALTH = 43")
lua.execute("_RIPCRAFT = ZBB.Cmd.IMPL.craft; ZBB.Cmd.IMPL.craft = function(p, a) _CRAFTED = a.recipe; return { queued = {} } end; _CRAFTED = nil")
_k = reval()
check("BLEEDING, NO bandage, an unworn shirt carried, none within 13 -> rip it (bleeding_no_bandage)",
      _k == "rip" and last_reflex().get("why") == "bleeding_no_bandage", str((_k, last_reflex(), lua.eval("_CRAFTED"))))
# 3-hour run #4: 10 rips started at the urgent 6-tile gap, each cut short by a flee 2-8 s in
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(10, 0) }; _HEALTH = 43; ZBB.Reflex.ripLegs = 0; ZBB.Reflex.lastFleeEnd = nil")
check("...at 43 health with one 10 off (inside the 13-tile rip gap) -> no rip", reval() != "rip", str(last_reflex()))
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(10, 0) }; _HEALTH = 43")
lua.execute("ZBB.Reflex.lastFleeEnd = _MS - 200; ZBB.Reflex.chaseLegs = 0; ZBB.Reflex.ripLegs = 0")
_k = reval()
check("...a flee just ended with that one 10 off -> another leg to open the gap ('open_gap')",
      _k == "flee" and last_reflex().get("why") == "open_gap" and lua.eval("ZBB.Reflex.ripLegs") == 1, str((_k, last_reflex())))
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(10, 0) }; _HEALTH = 43")
lua.execute("ZBB.Reflex.lastFleeEnd = _MS - 200; ZBB.Reflex.ripLegs = ZBB.Reflex.RIP_LEGS")
_k = reval()
check("...RIP_LEGS legs run and still 10 off -> rips at the old urgent gap, no more legs",
      _k == "rip", str((_k, last_reflex())))
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(20, 0) }; _HEALTH = 43; ZBB.Reflex.lastFleeEnd = nil")
reval()
check("...the gap opens past 13 -> the leg count resets", lua.eval("ZBB.Reflex.ripLegs") == 0, str(lua.eval("ZBB.Reflex.ripLegs")))
# sprint s9 death 1: other flees took the time, open_gap legs ended at 12.9/12.8 -> no rip in 100 s
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(10, 0) }; _HEALTH = 20")
lua.execute("ZBB.Reflex.lastFleeEnd = _MS - 200; ZBB.Reflex.ripLegs = 1; ZBB.Reflex.ripNeedSince = _MS - ZBB.Reflex.RIP_WAIT_MS - 1")
_k = reval()
check("...needed a rip for RIP_WAIT_MS, legs left, one 10 off -> rips at the old gap (no more 'open_gap')",
      _k == "rip", str((_k, last_reflex())))
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(10, 0) }; _HEALTH = 20")
lua.execute("ZBB.Reflex.lastFleeEnd = _MS - 200; ZBB.Reflex.ripLegs = 1; ZBB.Reflex.ripNeedSince = _MS - 5000")
_k = reval()
check("...needed only 5 s -> 'open_gap' still", _k == "flee" and last_reflex().get("why") == "open_gap", str((_k, last_reflex())))
lua.execute("ZBB.Reflex.ripLegs = 0; ZBB.Reflex.lastFleeEnd = nil; ZBB.Reflex.ripNeedSince = nil")
lua.execute("ZBB.Cmd.IMPL.craft = _RIPCRAFT; _INV = _INV_B")
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(10, 0) }; _HEALTH = 43")
lua.execute("ZBB.Reflex.lastFleeEnd = _MS - 200; ZBB.Reflex.chaseLegs = 0; ZBB.Reflex.ripLegs = 0")
_k = reval()
check("...a BANDAGE carried, flee just ended, one 10 off -> no 'open_gap' (bandage needs only the bleed gap)",
      last_reflex().get("why") != "open_gap", str((_k, last_reflex())))
lua.execute("ZBB.Reflex.ripLegs = 0; ZBB.Reflex.lastFleeEnd = nil")
# sprints s4, s6: bled out with NOTHING carried (0 bandages, 0 rags), a shirt worn, 3.5 min of flee legs
lua.execute("""_INV_B = _INV; _INV = {}
_WORN = { _worn('Base.Tshirt_White', 'Tshirt') }
_PLAYER.getWornItems = function() local l = {}
    for i, it in ipairs(_WORN) do l[i] = { getItem = function() return it end } end
    return { size = function() return #l end, get = function(_, i) return l[i + 1] end } end""")
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(14, 0) }; _HEALTH = 43")
_k = reval()
check("BLEEDING, nothing carried to bandage or rip, a cotton shirt WORN, none within 13 -> takes it off (strip)",
      _k == "strip" and last_reflex().get("why") == "bleeding_nothing_carried", str((_k, last_reflex())))
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(5, 0) }; _HEALTH = 43")
check("...one 5 off (inside the gap) -> not now", reval() != "strip", str(last_reflex()))
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(12, 0) }; _WORN = {}")
check("...nothing cotton worn -> no strip", reval() != "strip", str(last_reflex()))
lua.execute("_PLAYER.getWornItems = nil; _INV = _INV_B; _QUEUE = {}; _QOBJ.current = nil")
# death 4: keep-going legs at 82 and 53 health lost ~29 each, none within 13 -- running bleeds faster
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = { _z(13, 0) }; _HEALTH = 82")
lua.execute("ZBB.Reflex.lastFleeEnd = _MS - 200; ZBB.Reflex.chaseLegs = 0")
check("BLEEDING at 82 (not urgent), a flee just ended, one 13 off -> bandage, not another leg", reval() == "bandage", str(last_reflex()))
lua.execute("ZBB.Reflex.lastFleeEnd = nil")
lua.execute("ZBB.Reflex.current = nil; ZBB.Reflex.lastTry = {}; _QUEUE = {}; _QOBJ.current = nil; ZBB.Cmd.internal = {}; _ZOMBIES = {}; _HEALTH = 100")

reset_reflex(inv="{ _food('Base.Apple') }", moods="{ HUNGRY = 1 }", zombies="{ _z(5, 0) }")
check("hungry but a zombie within 6 -> waits", reval() is None)
reset_reflex(inv="{ _food('Base.Apple') }", moods="{ HUNGRY = 1 }")
lua.execute("ISTimedActionQueue.add(_mk('AgentWork'))")
check("hungry but the agent is busy -> waits (housekeeping never preempts the agent)", reval() is None)
# KILL FOCUS (user, 2026-12-03): no flee but from 4+ in the area; fight instead
reset_reflex(zombies="{ _z(5, 0), _z(5.5, 1) }", health=90)
lua.execute("ZBB.Reflex.KILL_FOCUS = true")
check("KILL FOCUS: unarmed, a pair at 5 tiles -> no flee (waits for them)", reval() is None, str(last_reflex()))
reset_reflex(zombies="{ _z(1.0, 0), _z(2.0, 1) }", health=90)
lua.execute("ZBB.Reflex.KILL_FOCUS = true")
_k = reval()
check("KILL FOCUS: unarmed, a pair close -> shoves (not unarmed_group)", _k == "shove", str((_k, last_reflex())))
reset_reflex(zombies="{ _z(5, 0), _z(6, 1), _z(7, -1) }", health=90)
lua.execute("ZBB.Reflex.KILL_FOCUS = true")
check("KILL FOCUS: three in the area -> no horde flee", reval() is None, str(last_reflex()))
reset_reflex(zombies="{ _z(5, 0), _z(6, 1), _z(7, -1), _z(8, 2) }", health=90)
lua.execute("ZBB.Reflex.KILL_FOCUS = true")
_k = reval()
check("KILL FOCUS: FOUR in the area -> horde flee", _k in ("flee", "shelter") and last_reflex().get("why") == "horde",
      str((_k, last_reflex())))
reset_reflex(zombies="{ _z(5, 0), _z(6, 1), _z(7, -1), _z(8, 2) }", health=90)
check("...the same with KILL FOCUS off -> horde flee too (3 unarmed)", reval() in ("flee", "shelter"))
reset_reflex(zombies="{ _z(1.0, 0) }", health=90)
lua.execute("""ZBB.Reflex.KILL_FOCUS = true; _KILLS = 3
_PLAYER.getZombieKills = function() return _KILLS end""")
reval()
lua.execute("_KILLS = 4; ZBB.State.events = {}; ZBB.Reflex.nextEval = 0; _MS = _MS + 200")
reval()
_ev = [e for e in json.loads(lua.eval("ZBB.State.build(_PLAYER)"))["events"] if e["t"] == "reflex" and e.get("act") == "kill"]
check("KILL FOCUS: the game's kill count goes up -> a 'kill' event", len(_ev) == 1 and _ev[0]["kills"] == 4, str(_ev))
lua.execute("ZBB.Reflex.KILL_FOCUS = false; _PLAYER.getZombieKills = nil; ZBB.Reflex.lastKills = nil")


reset_reflex(inv="{ _thing('Base.BaseballBat') }")
lua.execute("_INV[1]._class = 'HandWeapon'")
check("unarmed, weapon carried, nothing near -> 'equip'", reval() == "equip")

# #59 WEAPON DROPPED: a vault fall drops the bat -> found on the floor, remembered, regrabbed
lua.execute("""_FLOOR = {}
local sqf = _sq
function _sq(x, y, z)
    local s = sqf(x, y, z)
    s.getWorldObjects = function(q) local l = _FLOOR[q._x .. ',' .. q._y] or {}
        return { size = function() return #l end, get = function(_, i) return l[i + 1] end } end
    return s
end
function _bat() local b = _thing('Base.BaseballBat'); b._class = 'HandWeapon'
    b.isRanged = function() return false end; b.getMaxDamage = function() return 1.0 end
    b.getConditionMax = function() return 10 end; b.getContainer = function() return { _floor = true } end; return b end
function _drop(it, dx, dy) local k = (math.floor(_X) + dx) .. ',' .. (math.floor(_Y) + dy)
    _FLOOR[k] = _FLOOR[k] or {}; table.insert(_FLOOR[k], { getItem = function() return it end }) end
_PLAYER.getInventory = function() return { getCapacityWeight = function() return 4.5 end,
    getItems = function() return _list(_INV) end,
    containsRecursive = function(_, it) for _, x in ipairs(_INV) do if x == it then return true end end return false end } end""")
reset_reflex(prim="_bat()")
lua.execute("ZBB.Reflex.held = nil; ZBB.Reflex.dropped = nil; ZBB.Reflex.dropLook = nil; ZBB.State.events = {}; ZBB.Reflex.watchWeapon(_PLAYER); _B = _PRIM; _PRIM = nil; _drop(_B, 1, 0); ZBB.Reflex.watchWeapon(_PLAYER)")
_ev = lua.eval("(function() for _, e in ipairs(ZBB.State.events) do if e.t == 'weapon_dropped' then return e.found and e.x .. ',' .. e.item end end end)()")
check("WEAPON DROPPED (#59): the bat leaves his hands, not in the bag, on the floor a tile off -> weapon_dropped found",
      _ev == "%d,Base.BaseballBat" % (int(lua.eval("math.floor(_X)")) + 1) and lua.eval("ZBB.Reflex.dropped ~= nil"), str(_ev))
reset_reflex(prim="_bat()")
lua.execute("ZBB.Reflex.held = nil; ZBB.Reflex.dropped = nil; ZBB.State.events = {}; ZBB.Reflex.watchWeapon(_PLAYER); _INV = { _PRIM }; _PRIM = nil; ZBB.Reflex.watchWeapon(_PLAYER)")
check("...unequipped into his inventory -> no drop", lua.eval("ZBB.Reflex.dropLook == nil and ZBB.Reflex.dropped == nil and #ZBB.State.events == 0"))
reset_reflex(prim="_bat()")
lua.execute("ZBB.Reflex.held = nil; ZBB.Reflex.dropped = nil; ZBB.State.events = {}; ZBB.Reflex.watchWeapon(_PLAYER); _PRIM = nil; ZBB.Reflex.watchWeapon(_PLAYER)")
_n0 = lua.eval("#ZBB.State.events")
lua.execute("_MS = _MS + ZBB.Reflex.DROP_LOOK_MS + 1; ZBB.Reflex.watchWeapon(_PLAYER)")
check("...nowhere on the floor (broke?) -> looked for DROP_LOOK_MS, then logged found=false, nothing remembered",
      _n0 == 0 and lua.eval("ZBB.State.events[1].found == false and ZBB.Reflex.dropped == nil"))

# take_floor: the item on (or next to) the square -> walk next to it, transfer into the inventory
_FLOOR_X = int(lua.eval("math.floor(_X)")) + 3
lua.execute("_FLOOR = {}; _B2 = _bat(); _drop(_B2, 3, 0)")
_ack = run_now([{"op": "take_floor", "x": _FLOOR_X, "y": Y, "z": 0, "item": "Base.BaseballBat", "id": lua.eval("_B2.getID()")}])
check("take_floor: the bat on the floor -> walk next to it + transfer into his inventory",
      "ISInventoryTransferAction" in queue_types(), str((_ack, queue_types())))
_ack = run_now([{"op": "take_floor", "x": _FLOOR_X + 5, "y": Y, "z": 0, "item": "Base.BaseballBat"}])
check("...nothing there -> failed no_item_there", _ack and "no_item_there" in _ack[0], str(_ack))

# REGRAB TACTIC: orig leaves it to the agent; grab takes it once none is within REGRAB_SAFE
for _tac in ("orig", "grab"):
    reset_reflex()
    lua.execute("_FLOOR = {}; _B3 = _bat(); _drop(_B3, 2, 0); ZBB.Reflex.REGRAB_TACTIC = '%s'; ZBB.Reflex.held = nil; ZBB.Reflex.dropLook = nil; "
                "ZBB.Reflex.dropped = { item = 'Base.BaseballBat', id = _B3.getID(), x = math.floor(_X) + 2, y = math.floor(_Y), z = 0 }" % _tac)
    _act = reval()
    check("REGRAB %s: dropped bat 2 tiles off, none near -> %s" % (_tac, "nothing" if _tac == "orig" else "'regrab' (take_floor)"),
          (_act == "regrab") == (_tac == "grab"), str(_act))
reset_reflex(zombies="{ _z(3, 0) }")
lua.execute("ZBB.Reflex.REGRAB_TACTIC = 'grab'; ZBB.Reflex.dropped = { item = 'Base.BaseballBat', id = _B3.getID(), x = math.floor(_X) + 2, y = math.floor(_Y), z = 0 }")
check("...grab with one 3 tiles off -> not yet", reval() != "regrab")
reset_reflex()
lua.execute("_FLOOR = {}; ZBB.Reflex.REGRAB_TACTIC = 'grab'; ZBB.Reflex.dropped = { item = 'Base.BaseballBat', id = _B3.getID(), x = math.floor(_X) + 2, y = math.floor(_Y), z = 0 }")
_act = reval()
check("...gone from the floor -> forgotten, no grab", _act != "regrab" and lua.eval("ZBB.Reflex.dropped == nil"), str(_act))
lua.execute("ZBB.Reflex.REGRAB_TACTIC = 'orig'; _FLOOR = {}")

# DROP TEST: in a flee, armed -> T0 drops it (once each DROP_TEST_MS)
reset_reflex(prim="_bat()")
lua.execute("""_DROPS = 0; _PLAYER.dropHandItems = function() _DROPS = _DROPS + 1; _PRIM = nil end
ZBB.Reflex.DROP_TEST = true; ZBB.Reflex.lastDropTest = nil
ZBB.Reflex.current = { kind = 'flee', r = { status = 'running' } }""")
reval()
_d1 = lua.eval("_DROPS")
lua.execute("_PRIM = _bat(); ZBB.Reflex.current = { kind = 'flee', r = { status = 'running' } }")
reval()
check("DROP TEST: armed in a flee -> dropped once; again within DROP_TEST_MS -> not",
      _d1 == 1 and lua.eval("_DROPS") == 1, str((_d1, lua.eval("_DROPS"))))
lua.execute("ZBB.Reflex.DROP_TEST = false; ZBB.Reflex.current = nil")

# the invariant: the reflex path touches no file
reset_reflex(zombies="{ _z(2, 0) }")
lua.execute("""_IO = 0
local fr, fw = getFileReader, getFileWriter
getFileReader = function(...) _IO = _IO + 1; return fr(...) end
getFileWriter = function(...) _IO = _IO + 1; return fw(...) end
for i = 1, 50 do _MS = _MS + 100; ZBB.Reflex.tick(_PLAYER); ZBB.Cmd.tickAll(_PLAYER); _gameTick() end
getFileReader, getFileWriter = fr, fw""")
check("50 reflex ticks in a fight -> ZERO file reads or writes (PLAN 2.3 invariant)", lua.eval("_IO") == 0,
      str(lua.eval("_IO")))

# kill switch idles the reflexes too
reset_reflex(zombies="{ _z(2, 0) }")
lua.execute("""ZBB.enabled = false; ZBB.reflexEnabled = true; ZBB.nextGate = _MS + 999999
_FS['zombie/bridge_stop.txt'] = 'stop'; ZBB.nextPoll = 0
ZBB.onTick()                       -- the poll engages the kill switch
_MS = _MS + 300; ZBB.onTick()""")
check("kill switch engaged -> reflexes do nothing", lua.eval("ZBB.Reflex.current") is None and queue_types() == [],
      str(queue_types()))
lua.execute("_FS['zombie/bridge_stop.txt'] = nil; ZBB.nextPoll = 0; ZBB.onTick(); _MS = _MS + 300; ZBB.onTick()")
check("kill switch released -> reflexes act again", lua.eval("ZBB.Reflex.current ~= nil"))

print()
print("ALL BRIDGE TESTS PASSED" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")
sys.exit(1 if FAILS else 0)
