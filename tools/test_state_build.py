"""
Execute ZBPerf_State.build() against a STUBBED Project Zomboid API.

Why: luacheck only proves the files PARSE. It cannot catch a nil-index, a wrong
method name, or malformed JSON output -- and those cost a full game restart each to
discover in-game. NV2 burned two sessions on exactly that class of defect.

This harness fakes just enough of the PZ API to run the real serialiser and then
validates its output with Python's json parser. If the JSON is malformed or a field
is missing, we find out here in a second instead of after a 30-minute soak.

It does NOT validate performance -- only correctness.
"""
import json, os, sys

try:
    from lupa import LuaRuntime
except ImportError:
    print("lupa missing"); sys.exit(2)

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(HERE, "mods", "ZombieSpikeNV1", "42", "media", "lua",
                     "client", "ZBPerf_State.lua")

lua = LuaRuntime(unpack_returned_tuples=True)

# ---- stub the PZ API surface the serialiser touches -----------------------
STUBS = r"""
-- minimal fakes; each mirrors the real signature verified against 42.20.4

local function mkList(items)
    return {
        size = function(self) return #items end,
        get  = function(self, i) return items[i + 1] end,  -- PZ is 0-indexed
    }
end
_G.mkList = mkList

MoodleType = { TIRED=1, PANIC=2, PAIN=3, STRESS=4, UNHAPPY=5, DRUNK=6,
               HEAVY_LOAD=7, ENDURANCE=8, HYPERTHERMIA=9, HYPOTHERMIA=10,
               FOOD_EATEN=11 }
CharacterStat = { HUNGER=1, THIRST=2, FATIGUE=3, ENDURANCE=4, PANIC=5,
                  SICKNESS=6, BOREDOM=7 }
Perks = { Woodwork=1, Farming=2, Cooking=3, Mechanics=4, Aiming=5, Reloading=6,
          Nimble=7, Lightfoot=8, Sneak=9, Fitness=10, Strength=11, Doctor=12,
          Maintenance=13, Carving=14, Masonry=15, Blacksmith=16, Tailoring=17,
          Trapping=18, Fishing=19, PlantScavenging=20, Butchering=21, Husbandry=22 }

function getTimestampMs() return 1790000000000 end

local moodleLevels = { [1]=2, [3]=1 }   -- Tired=2, Pain=1; rest zero
local statValues   = { [1]=0.35, [2]=0.62, [4]=0.80 }

local fakeStats = {
    get = function(self, k) return statValues[k] end,
    getNumVisibleZombies = function(self) return 3 end,
    getNumChasingZombies = function(self) return 1 end,
    getNumVeryCloseZombies = function(self) return 0 end,
}

local fakeMoodles = {
    getMoodleLevel = function(self, t) return moodleLevels[t] or 0 end,
}

local function mkItem(ft, w)
    return { getFullType=function() return ft end, getWeight=function() return w end }
end

local invItems = { mkItem("Base.Water", 0.8), mkItem("Base.Axe", 3.0),
                   mkItem("Base.CannedBeans", 0.6) }

local fakeInv = {
    getItems = function(self) return mkList(invItems) end,
    getCapacityWeight = function(self) return 14.2 end,
}

local fakeBody = { getHealth = function(self) return 92.13 end }

local containerItems = { mkItem("Base.Fork", 0.1), mkItem("Base.Spoon", 0.1) }
local fakeContainer = {
    getType = function(self) return "counter" end,
    getItems = function(self) return mkList(containerItems) end,
}

local function mkZombie(x, y)
    return { __zombie=true, getX=function() return x end, getY=function() return y end }
end

local zomb = mkZombie(10718, 9425)
local objWithContainer = { getContainer = function(self) return fakeContainer end }
local objPlain         = { getContainer = function(self) return nil end }

local fakeRoom = {
    getName = function(self) return "kitchen" end,
    getRoomDef = function(self)
        return { getX=function() return 10710 end, getY=function() return 9420 end,
                 getX2=function() return 10718 end, getY2=function() return 9428 end }
    end,
}

local function mkSquare(x, y, z, withCont, withZomb, outside)
    return {
        getX=function() return x end, getY=function() return y end,
        getZ=function() return z end,
        isOutside=function() return outside or false end,
        isFree=function() return true end,
        getRoom=function() return fakeRoom end,
        getObjects=function()
            return mkList(withCont and { objWithContainer } or { objPlain })
        end,
        getMovingObjects=function()
            return mkList(withZomb and { zomb } or {})
        end,
        getDeadBodys=function() return mkList({}) end,
    }
end

local playerSquare = mkSquare(10712, 9421, 0, true, false, false)

function getCell()
    return { getGridSquare = function(self, x, y, z)
        if x < 10700 or x > 10725 then return nil end
        -- put a container on one tile and a zombie on another
        local c = (x == 10710 and y == 9423)
        local zz = (x == 10718 and y == 9425)
        return mkSquare(x, y, z, c, zz, false)
    end }
end

function getGameTime()
    return {
        getWorldAgeHours = function() return 168.25 end,
        getTimeOfDay     = function() return 14.35 end,
        getDay           = function() return 7 end,
    }
end

function instanceof(o, cls)
    if cls == "IsoZombie" then return o.__zombie == true end
    return false
end

ISTimedActionQueue = { isPlayerDoingAction = function(p) return false end }

fakePlayer = {
    getX=function() return 10712.4 end,
    getY=function() return 9421.8 end,
    getZ=function() return 0 end,
    getCurrentSquare=function() return playerSquare end,
    getBodyDamage=function() return fakeBody end,
    getInventory=function() return fakeInv end,
    getMaxWeight=function() return 22.0 end,
    getStats=function() return fakeStats end,
    getMoodles=function() return fakeMoodles end,
    getPrimaryHandItem=function() return mkItem("Base.Axe", 3.0) end,
    getPerkLevel=function(self, p)
        local lv = { [1]=3, [2]=1, [3]=2, [7]=1, [8]=1 }
        return lv[p] or 0
    end,
    DistTo=function(self, o) return 7.2 end,
}
"""

lua.execute(STUBS)
lua.execute(open(STATE, encoding="utf-8").read())

build = lua.eval("function(p) return ZBState.build(p) end")
player = lua.eval("fakePlayer")

fail = 0
out = None
try:
    out = build(player)
except Exception as e:
    print(f"RUNTIME ERROR in ZBState.build: {e}")
    fail = 1

if out:
    print(f"built {len(out)} bytes")
    print("--- payload ---")
    print(out[:1200] + ("..." if len(out) > 1200 else ""))
    print("---")
    try:
        doc = json.loads(out)
        print("JSON VALID")
    except json.JSONDecodeError as e:
        print(f"*** MALFORMED JSON: {e}")
        print(f"    near: ...{out[max(0,e.pos-60):e.pos+60]}...")
        fail = 1
        doc = None

    if doc:
        # contract checks against PLAN.md 2.5
        required_top = ["schema", "seq", "tick", "wall_ms", "self",
                        "inventory", "vision", "world"]
        for k in required_top:
            if k not in doc:
                print(f"*** MISSING top-level field: {k}"); fail = 1
        if "self" in doc:
            for k in ["x", "y", "z", "health", "carry", "carry_max",
                      "stats", "threat", "moodles", "skills", "equipped", "busy"]:
                if k not in doc["self"]:
                    print(f"*** MISSING self.{k}"); fail = 1
        # the bugs this harness exists to catch
        if doc.get("self", {}).get("moodles") == {}:
            print("*** moodles EMPTY -- MoodleType lookup is broken"); fail = 1
        if doc.get("self", {}).get("skills") == {}:
            print("*** skills EMPTY -- Perks lookup is broken"); fail = 1
        if doc.get("self", {}).get("stats") == {}:
            print("*** stats EMPTY -- CharacterStat lookup is broken"); fail = 1
        th = doc.get("self", {}).get("threat", {})
        if "err" in th:
            print("*** threat block errored"); fail = 1
        if not doc.get("vision", {}).get("zombies"):
            print("NOTE: no zombies in payload (stub geometry) -- check manually")
        if not doc.get("vision", {}).get("containers"):
            print("*** containers EMPTY -- container scan is broken"); fail = 1

        # REGRESSION GUARD: %.4g rendered 10712.4 as 1.071e+04 -- valid JSON, but
        # coordinate precision destroyed. json.loads happily accepts it, so only an
        # explicit check catches it.
        if "e+" in out or "E+" in out:
            print("*** SCIENTIFIC NOTATION in payload -- number format regression"); fail = 1
        sx = doc.get("self", {}).get("x")
        if sx is not None and abs(sx - 10712.4) > 0.05:
            print(f"*** self.x precision lost: {sx} (expected ~10712.4)"); fail = 1
        zs = doc.get("vision", {}).get("zombies", [])
        if zs and abs(zs[0].get("x", 0) - 10718) > 1.0:
            print(f"*** zombie x precision lost: {zs[0].get('x')}"); fail = 1

        print()
        print("parsed summary:")
        print(f"  self.stats    = {doc['self'].get('stats')}")
        print(f"  self.threat   = {doc['self'].get('threat')}")
        print(f"  self.moodles  = {doc['self'].get('moodles')}")
        print(f"  self.skills   = {doc['self'].get('skills')}")
        print(f"  inventory n   = {len(doc.get('inventory', []))}")
        print(f"  zombies n     = {len(doc.get('vision', {}).get('zombies', []))}")
        print(f"  containers n  = {len(doc.get('vision', {}).get('containers', []))}")
        print(f"  world         = {doc.get('world')}")

print()
print("FAIL" if fail else "ALL CHECKS PASSED")
sys.exit(1 if fail else 0)
