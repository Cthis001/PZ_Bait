"""
Run the REAL ZBAuto_Main.lua against a stubbed PZ API.

Checks the parts that decide whether an unattended session behaves:
  - no config / expired config / missing run_id -> never joins
  - fresh config -> exactly one ConnectToServer:connect with the right args
  - in game: ledger started once, heartbeat, quit at time-up, quit 15 s
    after a death (not before), session_end written via ZBAcq.stop
"""
import os, sys
from lupa import LuaRuntime

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LUA = os.path.join(HERE, "mods", "ZombieAuto", "42", "media", "lua", "client", "ZBAuto_Main.lua")

FAILS = []


def check(name, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f"  -- {detail}" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


def fresh():
    lua = LuaRuntime(unpack_returned_tuples=True)
    S = {"ms": 1_000_000, "files": {}, "connects": [], "quit": 0, "events": {}}
    g = lua.globals()
    g.py_ms = lambda: S["ms"]
    g.py_read = lambda p: S["files"].get(p)
    g.py_write = lambda p, s: S["files"].__setitem__(p, S["files"].get("_w_" + p, "") + s) or \
        S["files"].__setitem__("_w_" + p, S["files"].get("_w_" + p, "") + s)
    g.py_connect = lambda *a: S["connects"].append([a[i] for i in range(len(a))])
    g.py_quit = lambda: S.__setitem__("quit", S["quit"] + 1)
    lua.execute(r"""
    function getTimestampMs() return py_ms() end
    function print(s) end
    _INGAME = false
    function isIngameState() return _INGAME end
    function getFileReader(p, c)
        local s = py_read(p); if not s then return nil end
        local lines, i = {}, 0
        for l in string.gmatch(s, "([^\n]*)\n") do table.insert(lines, l) end
        return { readLine = function() i = i + 1; return lines[i] end, close = function() end }
    end
    function getFileWriter(p, c, append)
        local buf = {}
        return { write = function(self, s) table.insert(buf, s) end,
                 close = function() py_write(p, table.concat(buf)) end }
    end
    MainScreen = { instance = { bottomPanel = { setVisible = function() end } } }
    ConnectToServer = { instance = { connect = function(self, ...) py_connect(...) end } }
    _PLAYER = nil
    function getPlayer() return _PLAYER end
    function setGameSpeed() end
    function pauseSoundAndMusic() end
    function setShowPausedMessage() end
    _EXITS = 0
    function getCore() return { quitToDesktop = function() py_quit() end,
                                exitToMenu = function() _EXITS = _EXITS + 1 end } end
    package.preload["ISUI/ISServerDisconnectUI"] = function()
        ISServerDisconnectUI_OnServerDisconnectUI = function(r) _VANILLA_DC = r end
    end
    ZBAcq = { running = false, starts = 0, stops = 0 }
    function ZBAcq.start() ZBAcq.running = true; ZBAcq.starts = ZBAcq.starts + 1 end
    function ZBAcq.stop() ZBAcq.running = false; ZBAcq.stops = ZBAcq.stops + 1 end
    _EV = {}
    Events = setmetatable({}, { __index = function(t, k)
        local e = { Add = function(f) _EV[k] = f end }; rawset(t, k, e); return e end })
    """)
    lua.execute(open(LUA, encoding="utf-8").read())
    return lua, S


def cfg_text(**kw):
    base = {"run_id": "r1", "join": "1", "ledger": "1", "host": "127.0.0.1",
            "port": "16261", "user": "Tom", "password": "pw", "minutes": "1",
            "expires_ms": str(2_000_000)}
    base.update(kw)
    return "".join(f"{k}={v}\n" for k, v in base.items() if v is not None)


def fe_ticks(lua, S, n=5, step=1000):
    for _ in range(n):
        S["ms"] += step
        lua.eval("_EV.OnFETick")()


def status(S):
    s = S["files"].get("zombie/autorun_status.txt", "")
    return dict(l.split("=", 1) for l in s.splitlines() if "=" in l)


print("=== main menu: never joins without a fresh config ===")
lua, S = fresh(); fe_ticks(lua, S)
check("no config -> no connect", S["connects"] == [])
lua, S = fresh(); S["files"]["zombie/autorun.txt"] = cfg_text(expires_ms="999999"); fe_ticks(lua, S)
check("expired config -> no connect", S["connects"] == [])
lua, S = fresh(); S["files"]["zombie/autorun.txt"] = cfg_text(run_id=None); fe_ticks(lua, S)
check("config without run_id -> no connect", S["connects"] == [])
lua, S = fresh(); S["files"]["zombie/autorun.txt"] = cfg_text(join="0"); fe_ticks(lua, S)
check("join=0 -> no connect", S["connects"] == [])

print("=== main menu: fresh config joins once ===")
lua, S = fresh(); S["files"]["zombie/autorun.txt"] = cfg_text()
fe_ticks(lua, S, n=2, step=1000)
check("waits for the menu to settle", S["connects"] == [])
fe_ticks(lua, S, n=10, step=1000)
check("exactly one connect", len(S["connects"]) == 1, str(S["connects"]))
c = S["connects"][0] if S["connects"] else [None] * 11
check("connect args match ServerConnectPopup's call",
      c[1:] == ["", "Tom", "pw", "127.0.0.1", "", "16261", "", False, True, 1], str(c))
check("status says joining", status(S).get("state") == "joining", str(status(S)))

# live (2 runs stuck at "joining"): the game RELOADS Lua mid-connect, which
# reset joinTried, so the mod saw the menu again and connected a second time
lua2, S2 = fresh()
S2["files"], S2["ms"], S2["connects"] = S["files"], S["ms"] + 25_000, S["connects"]
fe_ticks(lua2, S2, n=10, step=1000)
check("after the mid-connect Lua reload -> NO second connect (status file says joining)",
      len(S["connects"]) == 1, str(len(S["connects"])))
lua3, S3 = fresh()
S3["files"], S3["ms"] = dict(S["files"]), S["ms"] + 25_000
S3["files"]["zombie/autorun.txt"] = cfg_text(run_id="r2")
fe_ticks(lua3, S3, n=10, step=1000)
check("...but a NEW run (another run_id) still joins", len(S3["connects"]) == 1, str(S3["connects"]))

print("=== server lost (scenario #8): back to the menu, rejoin once the config is back ===")
lua, S = fresh(); S["files"]["zombie/autorun.txt"] = cfg_text(minutes="10")
lua.eval("_EV.OnGameStart")()
lua.execute("_PLAYER = { isDead = function() return false end }")
S["ms"] += 100; lua.eval("_EV.OnTick")()
del S["files"]["zombie/autorun.txt"]          # the supervisor takes it away while the server is down
lua.eval("ISServerDisconnectUI_OnServerDisconnectUI")("Connection lost")
check("vanilla's disconnect screen still shown", lua.eval("_VANILLA_DC") == "Connection lost")
check("...then exit to the main menu at once, status disconnected, ledger stopped",
      lua.eval("_EXITS") == 1 and status(S).get("state") == "disconnected" and lua.eval("ZBAcq.stops") == 1,
      str((lua.eval("_EXITS"), status(S))))
lua2, S2 = fresh()                             # the main menu reloads Lua
S2["files"], S2["ms"] = S["files"], S["ms"] + 5_000
fe_ticks(lua2, S2, n=10, step=1000)
check("no config while the server is down -> waits, no connect", S2["connects"] == [])
S2["files"]["zombie/autorun.txt"] = cfg_text(minutes="5")
fe_ticks(lua2, S2, n=4, step=1000)
check("config back -> exactly one connect", len(S2["connects"]) == 1, str(S2["connects"]))
lua, S = fresh()
lua.eval("ISServerDisconnectUI_OnServerDisconnectUI")("Kicked")
check("not a supervised run (no config) -> the player's screen is left alone",
      lua.eval("_EXITS") == 0 and lua.eval("_VANILLA_DC") == "Kicked")

print("=== in game: ledger, heartbeat, time-up quit ===")
lua, S = fresh(); S["files"]["zombie/autorun.txt"] = cfg_text(minutes="1")
lua.eval("_EV.OnGameStart")()
tick = lua.eval("_EV.OnTick")
S["ms"] += 100; tick()
check("no player yet -> nothing started", lua.eval("ZBAcq.starts") == 0)
lua.execute("_PLAYER = { isDead = function() return _DEAD == true end }")
S["ms"] += 100; tick()
check("ledger started once", lua.eval("ZBAcq.starts") == 1)
check("status in_game", status(S).get("state") == "in_game", str(status(S)))
S["ms"] += 11000; tick()
check("heartbeat carries elapsed seconds", status(S).get("elapsed_s") == "11", str(status(S)))
for _ in range(4):                 # 11 s + 40 s = 51 s < 60 s
    S["ms"] += 10000; tick()
check("no quit before the minute is up", S["quit"] == 0)
S["ms"] += 10000; tick(); tick()
check("quits once at time-up", S["quit"] == 1, str(S["quit"]))
check("ledger stopped (session_end) before quitting", lua.eval("ZBAcq.stops") == 1)
check("status reason=time_up", status(S).get("reason") == "time_up", str(status(S)))

print("=== in game: death ===")
lua, S = fresh(); S["files"]["zombie/autorun.txt"] = cfg_text(minutes="30")
lua.execute("_PLAYER = { isDead = function() return _DEAD == true end }")
lua.eval("_EV.OnGameStart")(); tick = lua.eval("_EV.OnTick")
S["ms"] += 100; tick()
lua.execute("_DEAD = true"); lua.eval("_EV.OnPlayerDeath")(None)
S["ms"] += 5000; tick()
check("status dead, still in game", status(S).get("state") == "dead" and S["quit"] == 0, str(status(S)))
S["ms"] += 11000; tick()
check("quits 15 s after death", S["quit"] == 1)
check("reason=died", status(S).get("reason") == "died", str(status(S)))
check("...and the death is counted (dead_at_end): it never respawned", status(S).get("deaths") == "1"
      and status(S).get("dead_at_end") == "1", str(status(S)))

print("=== in game: dead in the last seconds, time-up before the respawn ===")
# panel run 3 (2026-12-13): dead about 112 s in, at time_up -> deaths=0 in result.json
lua, S = fresh(); S["files"]["zombie/autorun.txt"] = cfg_text(minutes="1", respawn="1")
lua.execute("_PLAYER = { isDead = function() return _DEAD == true end }")
lua.eval("_EV.OnGameStart")(); tick = lua.eval("_EV.OnTick")
S["ms"] += 100; tick()
S["ms"] += 55000; tick()
lua.execute("_DEAD = true"); lua.eval("_EV.OnPlayerDeath")(None)
S["ms"] += 1000; tick()
S["ms"] += 10000; tick(); tick()
check("quits at time-up with the death counted", S["quit"] == 1 and status(S).get("reason") == "time_up"
      and status(S).get("deaths") == "1" and status(S).get("dead_at_end") == "1", str(status(S)))

print("=== in game: manual launch (no config) does nothing ===")
lua, S = fresh()
lua.execute("_PLAYER = { isDead = function() return false end }")
lua.eval("_EV.OnGameStart")(); tick = lua.eval("_EV.OnTick")
for _ in range(200):
    S["ms"] += 10000; tick()
check("no ledger start, no quit", lua.eval("ZBAcq.starts") == 0 and S["quit"] == 0)

# ---------------------------------------------------------------- respawn
# Stubs shaped like the vanilla screens: same method names the mod calls,
# same point arithmetic as CharacterCreationProfession (addTrait subtracts
# cost; PointToSpend = pointToSpend + profession cost + free points).
RESPAWN_STUBS = r"""
_LOG = {}
local function log(s) table.insert(_LOG, s) end
local function J(name) return { _n = name } end   -- a Java constant stand-in
CharacterProfession = { BURGER_FLIPPER = J("burgerflipper"), UNEMPLOYED = J("unemployed"),
                        CARPENTER = J("carpenter") }
CharacterTrait = { HEARTY_APPETITE = J("heartyappetite"), WEIGHT_LOSS = J("weightloss"),
                   GYMNAST = J("gymnast"), NIGHT_VISION = J("nightvision"),
                   UNDERWEIGHT = J("underweight"), COOK2 = J("cook2") }
_COST = { heartyappetite = -4, weightloss = -2, gymnast = 5, nightvision = 3 }
_GRANTS = { weightloss = "UNDERWEIGHT" }
CharacterTraitDefinition = { getCharacterTraitDefinition = function(t)
    if not t then return nil end
    return { _t = t, getCost = function() return _COST[t._n] or 0 end,
             getType = function() return t end }
end }
local function profDef(c, cost) return { _c = c, _cost = cost, getType = function() return c end } end

_ACCEPTED = nil
function _newScreens()
    local cc = { }
    local function panel() local o = { _vis = false }
        function o:isVisible() return self._vis end
        function o:setVisible(v) self._vis = v end
        return o end
    cc.mapSpawnSelect = panel()
    cc.mapSpawnSelect.listbox = { selected = 1, items = {
        { item = { region = { name = "Riverside, KY" } } },
        { item = { region = { name = "Muldraugh, KY" } } },
        { item = { region = { name = "Rosewood, KY" } } } } }
    function cc.mapSpawnSelect:clickNext()
        log("region:" .. self.listbox.items[self.listbox.selected].item.region.name)
        self:setVisible(false); cc.charCreationProfession:setVisible(true)
    end
    local prof = panel(); cc.charCreationProfession = prof
    prof.pointToSpend = 0; prof.cost = 0; prof.traits = {}
    prof.listboxProf = { selected = 1, items = {
        { item = profDef(CharacterProfession.UNEMPLOYED, 8) },
        { item = profDef(CharacterProfession.CARPENTER, -2) },
        { item = profDef(CharacterProfession.BURGER_FLIPPER, 2) } } }
    function prof:onSelectProf(def) self.profession = def; self.cost = def._cost; log("prof") end
    function prof:addTrait(def)
        self.pointToSpend = self.pointToSpend - def:getCost()
        table.insert(self.traits, def._t._n)
        if _GRANTS[def._t._n] then table.insert(self.traits, CharacterTrait[_GRANTS[def._t._n]]._n) end
    end
    function prof:checkXPBoost() end
    function prof:PointToSpend() return self.pointToSpend + self.cost + (_FREE or 0) end
    function prof:onOptionMouseDown(b)
        if b.internal == "NEXT" then self:setVisible(false); cc.charCreationMain:setVisible(true); log("prof_next") end
    end
    local main = panel(); cc.charCreationMain = main
    main.genderCombo = { selected = 1 }
    main.forenameEntry = { _t = "Rand", setText = function(self, s) self._t = s end }
    function main:onGenderSelected(combo)
        MainScreen.instance.desc._female = (combo.selected == 1)
        main.forenameEntry._t = "Rerolled"
    end
    function main:onOptionMouseDown(b)
        if b.internal == "NEXT" then
            self:setVisible(false)
            _ACCEPTED = { prof = prof.profession and prof.profession._c._n, traits = prof.traits,
                          female = MainScreen.instance.desc._female, name = main.forenameEntry._t }
            CoopCharacterCreation.instance = nil
            log("accept")
        end
    end
    return cc
end
CoopCharacterCreation = { instance = nil }
ISPostDeathUI = { instance = {} }
function _showPostDeath()
    ISPostDeathUI.instance[0] = { onRespawn = function()
        log("onRespawn")
        CoopCharacterCreation.instance = _newScreens()
        CoopCharacterCreation.instance.mapSpawnSelect:setVisible(true)
    end }
end
MainScreen.instance.desc = { _female = true, isFemale = function(self) return self._female end }
function _spawnFromAccepted()
    local a = _ACCEPTED
    local have = {}
    for _, t in ipairs(a.traits) do have[t] = true end
    _PLAYER = { isDead = function() return false end,
        getDescriptor = function() return { getCharacterProfession = function()
            return CharacterProfession[ ({burgerflipper="BURGER_FLIPPER", unemployed="UNEMPLOYED",
                carpenter="CARPENTER"})[a.prof] ] end } end,
        hasTrait = function(self, t) return t ~= nil and have[t._n] == true end }
end
"""


def respawn_world(minutes="30", **kw):
    lua, S = fresh()
    S["files"]["zombie/autorun.txt"] = cfg_text(minutes=minutes, respawn="1", **kw)
    lua.execute(RESPAWN_STUBS)
    lua.execute("_PLAYER = { isDead = function() return _DEAD == true end }")
    lua.eval("_EV.OnGameStart")()
    tick = lua.eval("_EV.OnTick")
    S["ms"] += 100; tick()
    lua.execute("_DEAD = true; _showPostDeath()")
    lua.eval("_EV.OnPlayerDeath")(None)
    return lua, S, tick


def run_steps(lua, S, tick, seconds, step=500):
    for _ in range(int(seconds * 1000 / step)):
        S["ms"] += step; tick()
        if lua.eval("_ACCEPTED ~= nil") and lua.eval("_PLAYER.getDescriptor == nil"):
            lua.execute("_spawnFromAccepted()")


print("=== respawn: dead -> Tom, exact build ===")
lua, S, tick = respawn_world()
S["ms"] += 10000; tick()
check("waits before respawning (ledger logs the death first)",
      lua.eval("#_LOG") == 0 and status(S).get("state") == "dead", str(status(S)))
run_steps(lua, S, tick, 30)
log_ = [lua.eval(f"_LOG[{i}]") for i in range(1, lua.eval("#_LOG") + 1)]
check("screens driven in vanilla order",
      log_ == ["onRespawn", "region:Muldraugh, KY", "prof", "prof_next", "accept"], str(log_))
acc = lua.eval("_ACCEPTED")
check("accepted profession is Burger Flipper", acc is not None and acc["prof"] == "burgerflipper",
      str(acc and acc["prof"]))
tr = sorted(acc["traits"].values()) if acc else []
check("accepted traits = Tom's four (+ granted Underweight)",
      tr == sorted(["heartyappetite", "weightloss", "underweight", "gymnast", "nightvision"]), str(tr))
check("male, named Tom (set after the gender re-roll)",
      acc is not None and acc["female"] is False and acc["name"] == "Tom",
      str(acc and (acc["female"], acc["name"])))
st = status(S)
check("back in game, respawn counted, build verified on the new character",
      st.get("state") == "in_game" and st.get("deaths") == "1" and st.get("build_ok") == "true", str(st))
check("did not quit", S["quit"] == 0)
S["ms"] += 30 * 60000; tick()
check("session still ends at time-up, deaths=1 and build_ok reported",
      S["quit"] == 1 and status(S).get("reason") == "time_up" and status(S).get("deaths") == "1"
      and status(S).get("build_ok") == "true", str(status(S)))

print("=== join with no living character: the main menu's creation screens ===")
# live: Tom died in the last seconds of a session; the next join stopped on
# the spawn-region screen (ConnectToServer:OnConnected, no saved player)
lua, S = fresh()
S["files"]["zombie/autorun.txt"] = cfg_text(minutes="30")
lua.execute(RESPAWN_STUBS)
fe_ticks(lua, S, n=6, step=1000)                    # the join itself
assert len(S["connects"]) == 1
lua.execute("""local sc = _newScreens()
MapSpawnSelect = { instance = sc.mapSpawnSelect }
MainScreen.instance.charCreationProfession = sc.charCreationProfession
MainScreen.instance.charCreationMain = sc.charCreationMain
sc.mapSpawnSelect:setVisible(true)""")
fe_ticks(lua, S, n=20, step=1000)
log_ = [lua.eval(f"_LOG[{i}]") for i in range(1, lua.eval("#_LOG") + 1)]
check("join: spawn region -> profession + traits -> looks -> accept, as for a respawn",
      log_ == ["region:Muldraugh, KY", "prof", "prof_next", "accept"], str(log_))
acc = lua.eval("_ACCEPTED")
check("join-created character has Tom's exact build and name",
      acc is not None and acc["prof"] == "burgerflipper" and acc["name"] == "Tom" and acc["female"] is False
      and sorted(acc["traits"].values()) == sorted(["heartyappetite", "weightloss", "underweight", "gymnast", "nightvision"]),
      str(acc and (acc["prof"], acc["name"])))
check("status says creating, and no second connect", status(S).get("state") == "creating"
      and len(S["connects"]) == 1, str((status(S), len(S["connects"]))))
lua.execute("_spawnFromAccepted()")
lua.eval("_EV.OnGameStart")()
tick = lua.eval("_EV.OnTick")
seen = []
for _ in range(30):
    S["ms"] += 500; tick(); seen.append(status(S).get("build_ok"))
check("...and its build is checked in game ~10 s in, like a respawn's (not at once, then true)",
      seen[0] != "true" and seen[-1] == "true" and seen.index("true") >= 18, str(seen[:3] + seen[-2:]))
lua2, S2 = fresh(); S2["files"]["zombie/autorun.txt"] = cfg_text(join="0")
lua2.execute(RESPAWN_STUBS)
lua2.execute("""local sc = _newScreens(); MapSpawnSelect = { instance = sc.mapSpawnSelect }
sc.mapSpawnSelect:setVisible(true)""")
fe_ticks(lua2, S2, n=10, step=1000)
check("no autorun config (a human at the menu) -> the creation screens are left alone",
      lua2.eval("#_LOG") == 0)

print("=== respawn: build is checked after the server sync, not at once ===")
lua, S, tick = respawn_world()
seen = []
for _ in range(80):
    S["ms"] += 500; tick()
    if lua.eval("_ACCEPTED ~= nil") and lua.eval("_PLAYER.getDescriptor == nil"):
        lua.execute("_spawnFromAccepted()")
    seen.append(status(S).get("build_ok"))
first = next((i for i, v in enumerate(seen) if v is not None), None)
check("build_ok is 'pending' first, 'true' only ~10 s later",
      first is not None and seen[first] == "pending" and "true" in seen
      and seen.index("true") - first >= 18, str(seen[first:first + 25] if first is not None else seen))

print("=== respawn: refuses a build that does not fit the points ===")
lua, S, tick = respawn_world(); lua.execute("_FREE = -1")      # e.g. a server penalty
run_steps(lua, S, tick, 40)
check("stops with respawn_failed, does not accept",
      S["quit"] == 1 and status(S).get("reason") == "respawn_failed" and lua.eval("_ACCEPTED") is None,
      str(status(S)))

print("=== respawn: wrong build on the new character is flagged ===")
lua, S, tick = respawn_world()
run_steps(lua, S, tick, 30)
lua.execute("_PLAYER.hasTrait = function(self, t) return t ~= CharacterTrait.GYMNAST end")
lua.execute("_PLAYER.isDead = function() return true end"); S["ms"] += 100; tick()  # die again
lua.execute("_PLAYER.isDead = function() return false end"); S["ms"] += 100; tick()
for _ in range(12):
    S["ms"] += 1000; tick()
st = status(S)
check("build_ok=false names the missing trait",
      st.get("build_ok") == "false" and "GYMNAST" in st.get("missing", ""), str(st))

print("=== respawn: screens never appear -> gives up ===")
lua, S, tick = respawn_world()
lua.execute("ISPostDeathUI.instance[0] = nil")
for _ in range(120):
    S["ms"] += 1000; tick()
check("quits respawn_failed after the timeout", S["quit"] == 1 and
      status(S).get("reason") == "respawn_failed", str(status(S)))

print()
print("ALL AUTORUN TESTS PASSED" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")
sys.exit(1 if FAILS else 0)
