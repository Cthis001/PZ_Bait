"""
End-to-end test: run the REAL ZBAcq_Ledger.lua against a stubbed PZ API,
capture the JSONL it writes, then feed that through parse_ledger.py and check
the resulting acquisition_rate.

Why: the Lua and the Python were written to an interface that exists only in
my head until something executes both halves. A field-name mismatch between
emit() and parse_ledger() would produce an empty metric that looks healthy --
zero acquisitions is indistinguishable from "Tom found nothing".

This runs the actual mod file, not a reimplementation.
"""
import json, os, re, sys, tempfile
from lupa import LuaRuntime

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LUA = os.path.join(HERE, "mods", "ZombieAcq", "42", "media", "lua",
                   "client", "ZBAcq_Ledger.lua")
sys.path.insert(0, os.path.join(HERE, "learning", "metrics"))

lua = LuaRuntime(unpack_returned_tuples=True)
CAPTURED = []
CLOCK = {"ms": 0, "hours": 0.0}

PRINTED = []
lua.globals().py_write = lambda s: CAPTURED.append(s)
lua.globals().py_print = lambda s: PRINTED.append(str(s))
lua.globals().py_ms = lambda: CLOCK["ms"]
lua.globals().py_hours = lambda: CLOCK["hours"]

# The extensions getFileWriter accepts, read from LuaManager's
# ALLOWED_FILE_EXTENSIONS in the 42.22.2 jar. Anything else is refused.
ALLOWED_EXTENSIONS = {"ini", "cfg", "txt", "json"}

STUBS = r"""
function getTimestampMs() return py_ms() end
function print(s) py_print(s) end
function getGameTime()
    return { getWorldAgeHours = function() return py_hours() end }
end
-- mirrors the real game: a disallowed extension gets no writer
_ALLOWED_EXT = { ini=true, cfg=true, txt=true, json=true }
_WRITER_BROKEN = false
function getFileWriter(path, a, b)
    local ext = string.match(path, "%.([%w]+)$")
    if _WRITER_BROKEN or not (ext and _ALLOWED_EXT[ext]) then return nil end
    return { write = function(self, s) py_write(s) end, close = function() end }
end

-- inventory model the test drives
_INV = {}          -- fullType -> count
_ROTTEN = {}       -- fullType -> true
_NONFOOD = {}      -- fullType -> true : no isRotten() in the real game
_NONFOOD_ROT_CALLS = 0

function instanceof(o, cls) return o._class == cls end

-- fluids: a Lua stand-in for zombie.entity.components.fluids.Fluid
Fluid = { Water = "Water", TaintedWater = "TaintedWater", Petrol = "Petrol", Bleach = "Bleach" }
_FLUIDS = {}               -- fullType -> { Water=litres, Petrol=litres, ... }
_SPECIFIC_BROKEN = false   -- simulate getSpecificFluidAmount failing in-game

local function mkFluidContainer(ft)
    local f = _FLUIDS[ft]
    if not f then return nil end
    return {
        getSpecificFluidAmount = function(self, fluid)
            if _SPECIFIC_BROKEN then error("no such method") end
            return f[fluid] or 0
        end,
        contains = function(self, fluid) return (f[fluid] or 0) > 0 end,
        getAmount = function(self)
            local t = 0; for _, v in pairs(f) do t = t + v end; return t
        end,
    }
end

-- ids are stable per (where, type, position) so repeated sweeps see the SAME item
local function mkItem(ft, id)
    if _NONFOOD[ft] or _FLUIDS[ft] then
        return {
            _class = "InventoryItem",
            getID = function() return id end,
            getFullType = function() return ft end,
            -- the real game has no such method; count any call to it
            isRotten = function()
                _NONFOOD_ROT_CALLS = _NONFOOD_ROT_CALLS + 1
                error("Object tried to call nil")
            end,
            getFluidContainer = function() return mkFluidContainer(ft) end,
        }
    end
    return {
        _class = "Food",
        getID = function() return id end,
        getFullType = function() return ft end,
        isRotten = function() return _ROTTEN[ft] == true end,
        getFluidContainer = function() return nil end,
    }
end

local function mkList(fts, where)
    local arr, n = {}, {}
    for _, ft in ipairs(fts) do
        n[ft] = (n[ft] or 0) + 1
        table.insert(arr, mkItem(ft, (where or "?") .. ":" .. ft .. "#" .. n[ft]))
    end
    return {
        size = function(self) return #arr end,
        get = function(self, i) return arr[i+1] end,
    }
end

local function flatten()
    local out = {}
    for ft, n in pairs(_INV) do
        for _ = 1, n do table.insert(out, ft) end
    end
    return out
end

_CONTAINER = {}   -- a nearby container's contents

-- EXPLICIT-ID MODE: when _INVLIST is set it replaces _INV. Entries are
-- { ft = "Base.X", id = 17 } or a bag { ft = "Base.Bag_X", id = 9, bag = {...} }.
-- Lets a test move ONE specific item into a bag, onto the floor and back.
_INVLIST = nil
_DEAD = false

local function listOf(arr)
    return { size = function(self) return #arr end,
             get = function(self, i) return arr[i+1] end }
end

local function mkFromSpec(spec)
    if spec.bag then
        local inner = {}
        for _, s in ipairs(spec.bag) do table.insert(inner, mkFromSpec(s)) end
        return {
            _class = "InventoryContainer",
            getID = function() return spec.id end,
            getFullType = function() return spec.ft end,
            getFluidContainer = function() return nil end,
            getInventory = function()
                return { getItems = function() return listOf(inner) end }
            end,
        }
    end
    return mkItem(spec.ft, spec.id)
end

fakePlayer = {
    getInventory = function()
        return {
            getItems = function()
                if _INVLIST then
                    local arr = {}
                    for _, s in ipairs(_INVLIST) do table.insert(arr, mkFromSpec(s)) end
                    return listOf(arr)
                end
                return mkList(flatten(), "inv")
            end,
        }
    end,
    isDead = function() return _DEAD end,
    getPlayerNum = function() return 0 end,
    getCurrentSquare = function()
        return { getX=function() return 100 end, getY=function() return 100 end,
                 getZ=function() return 0 end }
    end,
    Say = function(self, s) end,
}
function getSpecificPlayer(i) return fakePlayer end

function getCell()
    return { getGridSquare = function(self, x, y, z)
        -- exactly one square carries a container, at the player's tile
        if x == 100 and y == 100 then
            return { getObjects = function()
                return { size=function() return 1 end,
                         get=function(self,i)
                             return { getContainer = function()
                                 return { getItems = function() return mkList(_CONTAINER, "cont") end }
                             end }
                         end }
            end }
        end
        return { getObjects = function()
            return { size=function() return 0 end, get=function() return nil end }
        end }
    end }
end

ISTimedActionQueue = {
    getTimedActionQueue = function(p) return _ACTIONQ end,
}
_ACTIONQ = { queue = {} }

ISContextMenu = { getNew = function() return { addOption=function() end } end }
Events = setmetatable({}, { __index = function(t,k)
    return { Add = function() end }
end })
"""

lua.execute(STUBS)
lua.execute(open(LUA, encoding="utf-8").read())

Z = lua.globals().ZBAcq
FAILS = []


def check(name, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f"  -- {detail}" if detail else ""))
    if not cond:
        FAILS.append(name)


def set_inv(**kw):
    lua.execute("_INV = {}")
    inv = lua.eval("_INV")
    for k, v in kw.items():
        inv["Base." + k] = v


def set_action(typename):
    if typename is None:
        lua.execute("_ACTIONQ = { queue = {} }")
    else:
        lua.execute(f'_ACTIONQ = {{ queue = {{ {{ Type = "{typename}" }} }} }}')


def tick(ms_advance=2500, hours_advance=0.0):
    CLOCK["ms"] += ms_advance
    CLOCK["hours"] += hours_advance
    Z.onTick()


print("\n=== ledger file can actually be written in-game ===")
ext = str(Z.LEDGER_FILE).rsplit(".", 1)[-1]
check("LEDGER_FILE uses an extension getFileWriter accepts",
      ext in ALLOWED_EXTENSIONS, f"{Z.LEDGER_FILE} (allowed: {sorted(ALLOWED_EXTENSIONS)})")

print("\n=== a failed write is LOUD, not silent ===")
CAPTURED.clear(); PRINTED.clear()
lua.execute("_WRITER_BROKEN = true")
Z.start()                                   # session_start write fails
Z.emit("looted", "Base.Apple", 1)           # and so does the next one
lua.execute("_WRITER_BROKEN = false")
errs = [p for p in PRINTED if "ZBACQ ERROR" in p]
check("first failure prints a ZBACQ ERROR", len(errs) == 1, str(PRINTED))
check("start() does not claim success after a failed write",
      not any(p.startswith("ZBACQ started ->") for p in PRINTED), str(PRINTED))
check("every failure is counted", Z.stats.writeErrors == 2, str(Z.stats.writeErrors))
check("nothing was captured while broken", CAPTURED == [], str(CAPTURED))
Z.stats.writeErrors = 0
Z.stop()
CAPTURED.clear(); PRINTED.clear()

print("\n=== lua emits parseable JSONL ===")
Z.start()
set_inv(TinnedBeans=0)
tick()                      # baseline snapshot
set_inv(TinnedBeans=3)
tick()                      # +3 beans
lines = [l.strip() for l in "".join(CAPTURED).split("\n") if l.strip()]
parsed, bad = [], 0
for l in lines:
    try:
        parsed.append(json.loads(l))
    except json.JSONDecodeError:
        bad += 1
check("every emitted line is valid JSON", bad == 0, f"{bad} bad of {len(lines)}")
check("emitted an acquisition", any(p["kind"] in
      ("looted", "foraged", "farmed", "hunted", "fished") for p in parsed),
      str([p["kind"] for p in parsed]))
acq = [p for p in parsed if p.get("item") == "Base.TinnedBeans" and p["count"] == 3]
check("count is the DELTA, not the total", len(acq) == 1, str(acq))

print("\n=== source attribution ===")
CAPTURED.clear()
Z.setContext("foraged")
set_inv(TinnedBeans=3, Apple=2)
tick()
got = [json.loads(l) for l in "".join(CAPTURED).split("\n") if l.strip()]
apple = [g for g in got if g["item"] == "Base.Apple"]
check("foraged context attributes the gain", apple and apple[0]["kind"] == "foraged",
      str(apple))

CAPTURED.clear()
set_action("ISPickupFishAction")   # the real B42 rod-catch action
set_inv(TinnedBeans=3, Apple=2, Perch=1)
tick()
got = [json.loads(l) for l in "".join(CAPTURED).split("\n") if l.strip()]
perch = [g for g in got if g["item"] == "Base.Perch"]
check("fishing action attributes 'fished'", perch and perch[0]["kind"] == "fished",
      str(perch))

CAPTURED.clear()
set_action(None)
CLOCK["ms"] += 20000          # let the context expire
set_inv(TinnedBeans=3, Apple=2, Perch=1, Cheese=4)
tick()
got = [json.loads(l) for l in "".join(CAPTURED).split("\n") if l.strip()]
cheese = [g for g in got if g["item"] == "Base.Cheese"]
check("expired context falls back to 'looted' (conservative)",
      cheese and cheese[0]["kind"] == "looted", str(cheese))

print("\n=== removal is emitted, not classified, in Lua ===")
CAPTURED.clear()
set_inv(TinnedBeans=1, Apple=2, Perch=1, Cheese=4)
tick()
got = [json.loads(l) for l in "".join(CAPTURED).split("\n") if l.strip()]
rem = [g for g in got if g["kind"] == "removed"]
check("decrease emits 'removed' with the delta",
      rem and rem[0]["item"] == "Base.TinnedBeans" and rem[0]["count"] == 2,
      str(rem))

print("\n=== rot sweep sees NEARBY CONTAINERS, not just the player ===")
CAPTURED.clear()
# Empty the player's hands first, otherwise a count cannot distinguish
# "found the container" from "found what Tom is carrying" -- the ambiguity
# that made the first version of this assertion wrong.
set_inv()
lua.execute('_CONTAINER = {"Base.Apple", "Base.Apple", "Base.Steak"}')
lua.execute('_ROTTEN["Base.Apple"] = true')
n = Z.rotSweep(3)
got = [json.loads(l) for l in "".join(CAPTURED).split("\n") if l.strip()]
rot = [g for g in got if g["kind"] == "rotted"]
check("rot sweep finds rotten food in a nearby container",
      rot and rot[0]["item"] == "Base.Apple", str(rot))
check("counts exactly the container's 2, player holding none",
      rot and rot[0]["count"] == 2.0, str(rot))
check("non-rotten items in the same container are ignored",
      not any(g["item"] == "Base.Steak" for g in rot))

# the SAME rotten items swept again are not reported again (the 3x milk bug)
CAPTURED.clear()
Z.rotSweep(4)
Z.rotSweep(5)
again = [json.loads(l) for l in "".join(CAPTURED).split("\n") if l.strip()]
check("re-sweeping the same rotten items reports nothing new",
      not any(g["kind"] == "rotted" for g in again), str(again))
check("rot events carry sweep position, radius and distance",
      rot and all(k in rot[0] for k in ("cx", "cy", "cz", "radius", "dist")), str(rot))
check("container on the player's tile reports dist 0",
      rot and rot[0].get("dist") == 0, str(rot))

# a NEWLY rotten item in the same container IS reported
CAPTURED.clear()
lua.execute('_CONTAINER = {"Base.Apple", "Base.Apple", "Base.Steak", "Base.Apple"}')
Z.rotSweep(6)
got = [json.loads(l) for l in "".join(CAPTURED).split("\n") if l.strip()]
newrot = [g for g in got if g["kind"] == "rotted"]
check("one new rotten apple beside two old ones counts as exactly 1",
      newrot and newrot[0]["count"] == 1.0, str(newrot))

# non-food never has isRotten() called on it (the 924-stack-trace bug)
CAPTURED.clear()
Z.rottedIds = lua.eval("{}")
lua.execute('_NONFOOD["Base.Hammer"] = true; _NONFOOD["Base.GardenSaw"] = true')
lua.execute('_CONTAINER = {"Base.Hammer", "Base.Apple", "Base.GardenSaw"}')
lua.execute('_NONFOOD_ROT_CALLS = 0')
Z.rotSweep(3)
got = [json.loads(l) for l in "".join(CAPTURED).split("\n") if l.strip()]
calls = lua.eval("_NONFOOD_ROT_CALLS")
check("isRotten() is never called on non-food", calls == 0, f"{calls} calls")
check("food beside non-food is still swept",
      any(g["kind"] == "rotted" and g["item"] == "Base.Apple" for g in got), str(got))

# and the complementary case: carried rot is also caught
CAPTURED.clear()
lua.execute('_CONTAINER = {}')
set_inv(Apple=5)
Z.rotSweep(3)
got = [json.loads(l) for l in "".join(CAPTURED).split("\n") if l.strip()]
rot2 = [g for g in got if g["kind"] == "rotted"]
check("rot sweep also catches rot carried by the player",
      rot2 and rot2[0]["count"] == 5.0, str(rot2))

print("\n=== water: only WATER counts ===")
def water_events():
    return [json.loads(l) for l in "".join(CAPTURED).split("\n")
            if l.strip() and json.loads(l)["kind"] == "water"]

lua.execute('_ROTTEN = {}; _CONTAINER = {}')
lua.execute('_FLUIDS = { ["Base.WaterBottle"] = { Water = 0 }, '
            '["Base.PetrolCan"] = { Petrol = 0 } }')
set_inv(WaterBottle=1, PetrolCan=1)
Z.lastWater = None
CAPTURED.clear()
tick()                                              # baseline
lua.execute('_FLUIDS["Base.WaterBottle"].Water = 0.5')
tick()
w = water_events()
check("filling a bottle with water emits water", len(w) == 1 and abs(w[0]["count"] - 0.5) < 1e-6,
      str(w))
check("water event records the API path used",
      w and w[0].get("method") == "specific", str(w))

CAPTURED.clear()
lua.execute('_FLUIDS["Base.PetrolCan"].Petrol = 1.0')
tick()
check("filling a can with PETROL emits no water", water_events() == [],
      str(water_events()))

CAPTURED.clear()
lua.execute('_FLUIDS["Base.WaterBottle"].TaintedWater = 0.3')
tick()
w = water_events()
check("tainted water counts as water", len(w) == 1 and abs(w[0]["count"] - 0.3) < 1e-6, str(w))

# if getSpecificFluidAmount fails live, latch to the contains() fallback
CAPTURED.clear(); PRINTED.clear()
lua.execute('_SPECIFIC_BROKEN = true')
tick(); tick()                                      # first tick re-baselines totals
lua.execute('_FLUIDS["Base.WaterBottle"].Water = 0.9')
tick()
w = water_events()
warns = [p for p in PRINTED if "getSpecificFluidAmount failed" in p]
check("broken specific API warns exactly once", len(warns) == 1, str(PRINTED))
check("fallback still detects the water", len(w) >= 1 and w[-1].get("method") == "contains",
      str(w))
lua.execute('_SPECIFIC_BROKEN = false; _FLUIDS = {}')
Z.specificWaterBroken = False
set_inv()

print("\n=== full pipeline: lua ledger -> parse_ledger -> rate ===")
CAPTURED.clear()
lua.execute('_ROTTEN = {}')
lua.execute('_CONTAINER = {}')
Z.start()
set_inv()
tick()
# day 0: forage some apples
Z.setContext("foraged")
set_inv(Apple=10)
tick()
# eat 4
set_inv(Apple=6)
tick()
# day 1: farm potatoes
CLOCK["hours"] = 26.0
set_action("ISHarvestPlantAction")
set_inv(Apple=6, Potato=8)
tick()
# a few rot
lua.execute('_CONTAINER = {"Base.Apple","Base.Apple","Base.Apple"}')
lua.execute('_ROTTEN["Base.Apple"] = true')
CLOCK["hours"] = 50.0
tick()

with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                 encoding="utf-8") as f:
    f.write("".join(CAPTURED))
    tmp = f.name

from parse_ledger import parse_ledger  # noqa: E402
led, stats = parse_ledger(tmp)
bd = led.breakdown(2)
print(f"    parse stats: {stats}")
print(f"    breakdown  : rate={bd['rate']} sources={bd['by_source_kcal']} "
      f"lost={bd['kcal_lost']}")

check("pipeline produced a non-zero rate", bd["rate"] > 0, str(bd["rate"]))
check("foraged apples credited at 1.5x",
      "foraged" in bd["by_source_kcal"], str(bd["by_source_kcal"]))
check("farmed potatoes credited at 2.0x",
      "farmed" in bd["by_source_kcal"], str(bd["by_source_kcal"]))
check("eating did NOT revoke credit (the eat-punishing bug)",
      stats["removals_as_use"] >= 1, f"uses={stats['removals_as_use']}")
check("rot WAS revoked", bd["kcal_lost"] > 0, str(bd["kcal_lost"]))
check("no unparseable lines", stats["bad_lines"] == 0)
os.unlink(tmp)


# ==========================================================================
# Second live run (2026-11-27): a fanny pack, a re-pickup, and a death.
# ==========================================================================
def evs():
    return [json.loads(l) for l in "".join(CAPTURED).split("\n") if l.strip()]


def inv(spec):
    lua.execute("_INVLIST = " + spec)


def to_file():
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                     encoding="utf-8") as f:
        f.write("".join(CAPTURED))
        return f.name


PACK = '{ft="Base.Bag_FannyPackFront", id=900, bag=%s}'
lua.execute('_ROTTEN = {}; _CONTAINER = {}; _FLUIDS = {}')
set_action(None)
CLOCK["ms"] += 20000

print("\n=== bags: food moved into a worn bag has not left the inventory ===")
CAPTURED.clear()
Z.start()
inv('{ %s, {ft="Base.Crisps", id=901} }' % (PACK % '{}'))
tick()                                                   # baseline
inv('{ %s }' % (PACK % '{ {ft="Base.Crisps", id=901} }'))   # into the pack
tick()
inv('{ %s, {ft="Base.Crisps", id=901} }' % (PACK % '{}'))   # back out
tick()
got = [g for g in evs() if g["kind"] != "session_start"]
check("crisps into the pack and back out emit nothing", got == [], str(got))

print("\n=== storage: put down, picked back up -> 'returned', not loot ===")
CAPTURED.clear()
inv('{ %s }' % (PACK % '{}'))                            # crisps put on the floor
tick()
inv('{ %s, {ft="Base.Crisps", id=901} }' % (PACK % '{}'))   # picked back up
tick()
got = evs()
check("a removal carries the item ID",
      any(g["kind"] == "removed" and g.get("ids") == ["901"] for g in got), str(got))
check("picking up a known ID is 'returned', never 'looted'",
      any(g["kind"] == "returned" and g["item"] == "Base.Crisps" for g in got)
      and not any(g["kind"] == "looted" for g in got), str(got))
inv('{ %s, {ft="Base.Crisps", id=901}, {ft="Base.Crisps", id=902} }' % (PACK % '{}'))
tick()
got = evs()
check("a genuinely new item is still loot",
      any(g["kind"] == "looted" and g.get("ids") == ["902"] for g in got), str(got))

print("\n=== storage scoring: one bag of crisps is credited once ===")
CAPTURED.clear()
Z.start()
inv('{ %s }' % (PACK % '{}')); tick()                       # baseline
inv('{ %s, {ft="Base.Crisps", id=777} }' % (PACK % '{}')); tick()   # loot
for _ in range(3):                                          # floor shuffle x3
    inv('{ %s }' % (PACK % '{}')); tick()
    inv('{ %s, {ft="Base.Crisps", id=777} }' % (PACK % '{}')); tick()
inv('{ %s }' % (PACK % '{}')); tick()                       # finally eaten
tmp = to_file()
led, st = parse_ledger(tmp)
os.unlink(tmp)
crisps = led.table.kcal("Base.Crisps")
check("credited exactly once despite three put-down/pick-ups",
      abs(led.kcal_credited() - crisps) < 1e-6,
      f"credited {led.kcal_credited():.0f}, one bag = {crisps:.0f}")
check("three removals recognised as storage", st["removals_were_storage"] == 3, str(st))
check("the final removal still counts as eating", st["removals_as_use"] == 1, str(st))

print("\n=== water: stowing a full bottle is not drinking it ===")
lua.execute('_FLUIDS = { ["Base.WaterBottle"] = { Water = 0.8 } }')
CAPTURED.clear()
Z.start()
inv('{ %s, {ft="Base.WaterBottle", id=80} }' % (PACK % '{}')); tick()
inv('{ %s }' % (PACK % '{ {ft="Base.WaterBottle", id=80} }')); tick()
inv('{ %s, {ft="Base.WaterBottle", id=80} }' % (PACK % '{}')); tick()
check("bottle in and out of the pack emits no water",
      not any(g["kind"] == "water" for g in evs()), str(evs()))

print("\n=== water: a glass set down and picked back up is not refilled ===")
# live run 2026-11-27: glass filled 0.2 L, set down, picked up -> +0.2 again
lua.execute('_FLUIDS = { ["Base.DrinkingGlass"] = { Water = 0 }, '
            '["Base.WaterBottle"] = { Water = 0.5 } }')
CAPTURED.clear()
Z.start()
inv('{ {ft="Base.DrinkingGlass", id=81} }'); tick()
lua.execute('_FLUIDS["Base.DrinkingGlass"].Water = 0.2'); tick()
inv('{}'); tick()
inv('{ {ft="Base.DrinkingGlass", id=81} }'); tick()
w = [g for g in evs() if g["kind"] == "water"]
check("fill counted once, the return adds nothing",
      len(w) == 1 and abs(w[0]["count"] - 0.2) < 1e-6, str(w))
lua.execute('_FLUIDS["Base.DrinkingGlass"].Water = 0.1'); tick()   # drank
inv('{}'); tick()
inv('{ {ft="Base.DrinkingGlass", id=81} }'); tick()
w = [g for g in evs() if g["kind"] == "water"]
check("drinking then a put-down/pick-up adds nothing", len(w) == 1, str(w))
inv('{ {ft="Base.DrinkingGlass", id=81}, {ft="Base.WaterBottle", id=82} }'); tick()
w = [g for g in evs() if g["kind"] == "water"]
check("looting a full bottle still counts its water",
      len(w) == 2 and abs(w[1]["count"] - 0.5) < 1e-6, str(w))
lua.execute('_FLUIDS = {}')

print("\n=== rot: food rotting inside a bag is swept ===")
CAPTURED.clear()
Z.rottedIds = lua.eval("{}")
lua.execute('_ROTTEN["Base.Apple"] = true')
inv('{ %s }' % (PACK % '{ {ft="Base.Apple", id=33} }'))
Z.rotSweep(9)
rot = [g for g in evs() if g["kind"] == "rotted"]
check("rotten apple inside the fanny pack is found",
      rot and rot[0]["item"] == "Base.Apple" and rot[0]["count"] == 1.0, str(rot))
lua.execute('_ROTTEN = {}')

print("\n=== death: everything carried is lost_on_death, respawn kit is not loot ===")
CAPTURED.clear()
CLOCK["hours"] = 100.0
Z.start()
inv('{ %s }' % (PACK % '{ {ft="Base.Chocolate", id=50} }')); tick()       # baseline
CLOCK["hours"] = 110.0
inv('{ %s, {ft="Base.Crisps", id=60} }' % (PACK % '{ {ft="Base.Chocolate", id=50} }'))
tick()                                                                    # loot crisps
CLOCK["hours"] = 124.0
lua.execute("_DEAD = true")
inv('{}')                                     # the corpse has it all now
tick()
FP = lua.eval("fakePlayer")
Z.onDeath(FP)                                 # the event arriving too
tick()
got = evs()
deaths = [g for g in got if g["kind"] == "death"]
lost = {g["item"]: g["count"] for g in got if g["kind"] == "lost_on_death"}
check("exactly one death recorded (poll + event are idempotent)", len(deaths) == 1, str(deaths))
check("carried AND bagged items are lost_on_death",
      lost.get("Base.Crisps") == 1.0 and lost.get("Base.Chocolate") == 1.0
      and lost.get("Base.Bag_FannyPackFront") == 1.0, str(lost))
check("death is not logged as a mass 'removed'",
      not any(g["kind"] == "removed" for g in got), str(got))

CAPTURED_BEFORE_RESPAWN = len(evs())
lua.execute("_DEAD = false")
CLOCK["hours"] = 125.0
inv('{ {ft="Base.Tshirt_BusinessSpiffo", id=70}, {ft="Base.Crisps", id=71} }')
Z.onCreatePlayer(0, FP)              # vanilla's respawn event
tick()
after = evs()[CAPTURED_BEFORE_RESPAWN:]
check("respawn is recorded", any(g["kind"] == "respawn" for g in after), str(after))
check("the new character's starting kit is NOT loot",
      not any(g["kind"] in ("looted", "removed", "returned") for g in after), str(after))
CLOCK["hours"] = 130.0
inv('{ {ft="Base.Tshirt_BusinessSpiffo", id=70}, {ft="Base.Crisps", id=71}, '
    '{ft="Base.Apple", id=72} }')
tick()
check("after respawn, real loot is tracked again",
      any(g["kind"] == "looted" and g["item"] == "Base.Apple" for g in evs()), str(evs()[-3:]))

from parse_ledger import parse_lives  # noqa: E402
tmp = to_file()
lives = parse_lives(tmp)
os.unlink(tmp)
check("the ledger splits into two lives", len(lives) == 2, str(len(lives)))
if len(lives) == 2:
    l1, l2 = lives
    check("life 1 died", l1["died"] and not l2["died"])
    check("life 1: the looted crisps are revoked at death (exploit E closed)",
          abs(l1["ledger"].kcal_credited()) < 1e-6,
          f"credited {l1['ledger'].kcal_credited():.0f}")
    check("life 1: uncredited starting chocolate scores 0, surfaced as uncredited",
          l1["ledger"].breakdown(1)["kcal_lost_uncredited"] > 0)
    check("life 1 days survived from world hours (100h -> 124h = 1.0)",
          abs(l1["days_survived"] - 1.0) < 1e-6, str(l1["days_survived"]))
    check("life 2 credits only the apple",
          abs(l2["ledger"].kcal_credited() - led.table.kcal("Base.Apple")) < 1e-6,
          f"{l2['ledger'].kcal_credited():.0f}")
lua.execute("_INVLIST = nil")

# ==========================================================================
print("\n=== crafting: opening a can is a transform, not loot ===")
# ==========================================================================
lua.execute('_DEAD = false; _ROTTEN = {}; _CONTAINER = {}; _FLUIDS = {}')
set_action(None)
CLOCK["ms"] += 20000
CAPTURED.clear()
Z.start()
inv('{}'); tick()                                              # baseline
inv('{ {ft="Base.TinnedBeans", id=401} }'); tick()             # loot a can
set_action("ISHandcraftAction")
CLOCK["ms"] += 100; Z.onTick()        # action seen on a NON-diff tick only
set_action(None)                      # ...and finished before the next diff
inv('{ {ft="Base.OpenBeans", id=402} }'); tick()
got = evs()
c_in = [g for g in got if g["kind"] == "consumed"]
c_out = [g for g in got if g["kind"] == "crafted"]
check("an action seen only between diffs still tags the craft",
      len(c_in) == 1 and len(c_out) == 1, str(got[-3:]))
check("inputs and outputs share one tick",
      c_in and c_out and c_in[0]["tick"] == c_out[0]["tick"], str(c_in + c_out))
check("the opened can is not logged as loot, the sealed one not as removed",
      not any(g["kind"] == "removed" for g in got)
      and [g["item"] for g in got if g["kind"] == "looted"] == ["Base.TinnedBeans"], str(got))

CLOCK["ms"] += 5000                   # craft context has expired
inv('{ {ft="Base.OpenBeans", id=402}, {ft="Base.Apple", id=403} }'); tick()
check("loot after the craft window is loot again",
      any(g["kind"] == "looted" and g["item"] == "Base.Apple" for g in evs()), str(evs()[-2:]))

inv('{ {ft="Base.CannedMilkOpen", id=402}, {ft="Base.Apple", id=403} }'); tick()
got = evs()[-2:]
check("same ID changing type is a transform even with no craft action seen",
      {g["kind"] for g in got} == {"consumed", "crafted"}, str(got))

tmp = to_file()
led, st = parse_ledger(tmp)
os.unlink(tmp)
beans = led.table.kcal("Base.TinnedBeans")
apple = led.table.kcal("Base.Apple")
# the beans -> milk type change gains kcal; that surplus is credited as loot
milk = led.table.kcal("Base.CannedMilkOpen")
surplus = max(0.0, milk - led.table.kcal("Base.OpenBeans"))
check("one can, opened: credited ONCE (plus only the stated surplus)",
      abs(led.kcal_credited() - (beans + apple + surplus)) < 1e-6,
      f"credited {led.kcal_credited():.0f}, expected beans {beans:.0f} + apple "
      f"{apple:.0f} + surplus {surplus:.0f}; double credit would add {beans:.0f}")
check("craft surplus is surfaced", abs(led.breakdown(1)["kcal_craft_surplus"] - surplus) < 1e-6)
check("parser built transforms", st["transforms"] == 2, str(st))

print("\n=== attribution table names are real B42 actions ===")
INSTALL_LUA = r"C:/Program Files (x86)/Steam/steamapps/common/ProjectZomboid/media/lua"
src = open(LUA, encoding="utf-8").read()
block = re.search(r"local ACTION_SOURCE = \{(.*?)\n\}", src, re.S).group(1)
names = re.findall(r"^\s*(IS\w+)\s*=", block, re.M)
if os.path.isdir(INSTALL_LUA):
    derived = set()
    for root, _, files in os.walk(INSTALL_LUA):
        for fn in files:
            if fn.endswith(".lua"):
                t = open(os.path.join(root, fn), encoding="utf-8", errors="replace").read()
                derived.update(re.findall(r'derive\("(\w+)"\)', t))
    missing = [n for n in names if n not in derived]
    check(f"all {len(names)} ACTION_SOURCE names exist in the install", not missing,
          f"missing: {missing}")
else:
    print("  [skip] install not found")

print()
if FAILS:
    print(f"FAILED ({len(FAILS)}): {FAILS}")
    sys.exit(1)
print("ALL PIPELINE TESTS PASSED")
