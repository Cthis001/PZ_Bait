"""
The skill routines of agent/skills.py, each on its own, against a scripted
bridge: the routine yields actions, a responder answers each with the ack the
bridge would give (the reasons are the ones tools/test_op_*.py prove the ops
return). Plus the ZB_SKILLS gate in utility.urgencies.

    python agent/test_skills.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import routines as R  # noqa: E402
import skills as S  # noqa: E402
import utility as U  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f"  -- {detail}" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


def state(**kw):
    st = {"self": {"x": 100.5, "y": 200.5, "z": 0, "health": 100, "stats": {}},
          "inventory": [], "vision": {"zombies": [], "containers": [], "water": [], "plants": [], "vehicles": []}}
    for k, v in kw.items():
        if k in ("zombies", "containers", "water", "plants", "vehicles", "campfires"):
            st["vision"][k] = v
        else:
            st[k] = v
    return st


def drive(fn, st, respond, limit=200):
    """Run routine fn on state st; respond(action, ctx) -> (status, reason). Returns (result, ops sent)."""
    ctx = R.Ctx(None)
    ctx.state = st
    gen = fn(ctx)
    sent = []
    try:
        acts = next(gen)
        for _ in range(limit):
            sent.append(acts[0])
            status, why = respond(acts[0], ctx)
            acts = gen.send([{"status": status, "reason": why}])
        raise RuntimeError("routine did not end")
    except StopIteration as e:
        return e.value, sent


def ops(sent):
    return [a["op"] + (":" + a["act"] if "act" in a else "") for a in sent]


# ------------------------------------------------------------------ forage
print("=== forage ===")
seq = iter(["nothing_spotted", "nothing_spotted", "ok", "ok", "ok"])


def r_forage(a, ctx):
    if a["op"] == "forage":
        n = next(seq)
        return ("completed", None) if n == "ok" else ("failed", n)
    return ("completed", None)


res, sent = drive(S.forage, state(), r_forage)
check("nothing spotted -> stand a moment, ask again, then walk a step; stops after 3 pick-ups",
      res is True and ops(sent) == ["forage", "idle", "forage", "walk_to", "forage", "forage", "forage"], str(ops(sent)))
check("...the step is FORAGE_STEP tiles (inside the search radius)",
      abs(((sent[3]["x"] - 100.5) ** 2 + (sent[3]["y"] - 200.5) ** 2) ** 0.5 - S.FORAGE_STEP) <= 0.75, str(sent[3]))
res, sent = drive(S.forage, state(zombies=[{"x": 110.0, "y": 200.0, "dist": 9.5}]),
                  lambda a, c: ("failed", "nothing_spotted") if a["op"] == "forage" else ("completed", None))
walks = [a for a in sent if a["op"] == "walk_to"]
check("a zombie to the east -> every step goes west, away from it",
      res is False and walks and all(w["x"] < 100 for w in walks), str(walks[:2]))
check("...and gives up after FORAGE_TRIES asks", len(walks) == S.FORAGE_TRIES, str(len(walks)))
res, sent = drive(S.forage, state(), lambda a, c: ("failed", "search_mode_off (running, in a vehicle or busy)"))
check("search mode can't go on -> ends at once, False", res is False and ops(sent) == ["forage"], str(ops(sent)))

# ------------------------------------------------------------------ boil water
print("=== boil water ===")
POT_T = {"id": "Base.Pot", "n": 1, "pot": True, "tainted": 1.5, "water": 1.5}
POT_E = {"id": "Base.Pot", "n": 1, "pot": True}
FIRE = {"x": 103, "y": 200, "z": 0, "type": "campfire", "n": 0}
check("no pot -> False at once", drive(S.boil_water, state(inventory=[{"id": "Base.WaterBottle", "n": 1, "tainted": 0.8}]),
                                       lambda a, c: ("completed", None)) == (False, []))
heat = iter(["still_tainted (heat 0.40 of 1.60)", "still_tainted (heat 1.20 of 1.60)", None])
put = [False]


def r_boil(a, ctx):
    if a["op"] == "fire" and a["act"] == "light":
        return ("failed", "no_fuel_in_fire") if not ctx.state.get("_fuel") else ("completed", None)
    if a["op"] == "fire" and a["act"] == "fuel":
        ctx.state["_fuel"] = True
        return ("completed", None)
    if a["op"] == "boil":
        if not put[0]:
            put[0] = True
            return ("completed", None)
        h = next(heat)
        return ("failed", h) if h else ("completed", None)
    return ("completed", None)


res, sent = drive(S.boil_water, state(inventory=[POT_T], containers=[FIRE]), r_boil)
check("pot of tainted water, an unlit empty campfire in view -> light (no fuel), fuel, light, pot in, wait until clean",
      res is True and ops(sent) == ["fire:light", "fire:fuel", "fire:light", "boil", "idle", "boil", "idle", "boil", "idle", "boil"],
      str(ops(sent)))
check("...every fire / boil goes to the campfire's square", all((a["x"], a["y"]) == (103, 200) for a in sent if a["op"] in ("fire", "boil")))
res, sent = drive(S.boil_water, state(inventory=[POT_T], campfires=[{"x": 104, "y": 201, "z": 0, "lit": False, "fuel": 0}]),
                  lambda a, c: ("completed", None))
check("a campfire in vision.campfires (none in containers) -> fire and boil go to its square",
      any(a["op"] == "boil" for a in sent) and all((a["x"], a["y"]) == (104, 201) for a in sent if a["op"] in ("fire", "boil")),
      str(sent))
res, sent = drive(S.boil_water, state(inventory=[POT_E], containers=[FIRE],
                                      water=[{"x": 99, "y": 205, "z": 0, "litres": 50, "tainted": True}]),
                  lambda a, c: ("completed", None))
check("an EMPTY pot and a tainted barrel in view -> fill_water (allow_tainted, the pot) first",
      sent[0]["op"] == "fill_water" and sent[0]["allow_tainted"] is True and sent[0]["item"] == "Base.Pot"
      and (sent[0]["x"], sent[0]["y"]) == (99, 205), str(sent[:1]))
res, sent = drive(S.boil_water, state(inventory=[POT_E]), lambda a, c: ("completed", None))
check("an empty pot and no tainted source in view -> False, nothing sent", res is False and sent == [], str(sent))
res, sent = drive(S.boil_water, state(inventory=[POT_T]), lambda a, c: ("completed", None))
check("no campfire in view and no stones -> False (3 x Base.Stone2 builds one)", res is False and sent == [], str(sent))
built = []


def r_build(a, ctx):
    if a["op"] == "build":
        built.append((a["x"], a["y"]))
        return ("failed", "cannot_build_here") if len(built) == 1 else ("completed", None)
    if a["op"] == "boil":
        return ("completed", None)
    return ("completed", None)


res, sent = drive(S.boil_water, state(inventory=[POT_T, {"id": "Base.Stone2", "n": 3}]), r_build)
check("3 stones, no campfire -> build 'Campfire' 2 tiles off (next spot when one refuses), then use it",
      sent[0] == {"op": "build", "recipe": "Campfire", "x": 102, "y": 200, "z": 0} and len(built) == 2
      and sent[2]["op"] == "fire" and (sent[2]["x"], sent[2]["y"]) == built[1], str(sent[:3]))
boils = []


def r_out(a, ctx):
    if a["op"] == "boil":
        boils.append(1)
        return ("completed", None) if len(boils) == 1 else ("failed", "fire_went_out")
    return ("completed", None)


res, sent = drive(S.boil_water, state(inventory=[POT_T], containers=[FIRE]), r_out)
check("the fire goes out mid-boil -> False (the next run lights it again)", res is False and sent[-1]["op"] == "boil", str(ops(sent)))

# ------------------------------------------------------------------ salvage
print("=== salvage ===")
CONTS = [{"x": 104, "y": 200, "z": 0, "type": "shelves", "n": 0, "searched": True},
         {"x": 101, "y": 201, "z": 0, "type": "counter", "n": 0, "searched": True},
         {"x": 101, "y": 200, "z": 0, "type": "fridge", "n": 3, "searched": True},
         {"x": 102, "y": 199, "z": 0, "type": "crate", "n": 0, "searched": False},
         {"x": 100, "y": 200, "z": 0, "type": "corpse", "n": 0, "searched": True}]
res, sent = drive(S.salvage, state(containers=CONTS), lambda a, c: ("completed", None))
check("dismantles EMPTIED furniture only (searched, nothing in it, not a corpse), nearest first, 2 per run",
      res is True and [(a["x"], a["y"]) for a in sent] == [(101, 201), (104, 200)] and ops(sent) == ["dismantle"] * 2,
      str(sent))
res, sent = drive(S.salvage, state(containers=CONTS), lambda a, c: ("failed", "no_tool"))
check("no hammer or saw -> stops at the first refusal", res is False and len(sent) == 1, str(sent))

# ------------------------------------------------------------------ mechanic
print("=== mechanic ===")
CAR = {"x": 106.0, "y": 201.0, "z": 0, "script": "Base.CarNormal",
       "parts": [{"id": "SeatFrontLeft", "on": True}, {"id": "TireFrontLeft", "on": True},
                 {"id": "Battery", "on": False}, {"id": "Radio", "on": True}]}
tries = []


def r_mech(a, ctx):
    tries.append(a["part"])
    return ("failed", "cannot_uninstall (tools, skill or the auto manual)") if a["part"] == "Radio" else ("completed", None)


res, sent = drive(S.mechanic, state(vehicles=[CAR]), r_mech)
check("the preferred FITTED part first (Radio; the battery is already gone), the next when refused",
      res is True and tries == ["Radio", "TireFrontLeft"] and sent[0]["act"] == "uninstall"
      and (sent[0]["x"], sent[0]["y"]) == (106, 201), str(tries))
check("no car in view -> False", drive(S.mechanic, state(), lambda a, c: ("completed", None)) == (False, []))
far = dict(CAR, x=120.0)
res, sent = drive(S.mechanic, state(vehicles=[far, CAR]), lambda a, c: ("failed", "unreachable (no free tile next to the target)")
                  if a["x"] == 106 else ("completed", None))
check("nearest car unreachable -> on to the next car", res is True and [a["x"] for a in sent] == [106, 120], str(sent))

# ------------------------------------------------------------------ farm (harvest first)
print("=== farm ===")
PL = [{"x": 104, "y": 200, "z": 0, "state": "seeded", "harvest": True},
      {"x": 101, "y": 200, "z": 0, "state": "seeded", "harvest": True},
      {"x": 102, "y": 200, "z": 0, "state": "seeded", "harvest": False}]
res, sent = drive(S.farm, state(plants=PL), lambda a, c: ("completed", None))
check("a ripe plant in view -> harvest the nearest", res is True and sent == [{"op": "harvest", "x": 101, "y": 200, "z": 0}], str(sent))
res, sent = drive(S.farm, state(plants=PL), lambda a, c: ("failed", "unreachable") if a["x"] == 101 else ("completed", None))
check("...unreachable -> the next ripe one", res is True and [a["x"] for a in sent] == [101, 104], str(sent))
res, sent = drive(S.farm, state(plants=PL[2:], inventory=[{"id": "Base.CarrotSeed", "n": 5}]), lambda a, c: ("completed", None))
check("nothing ripe -> the seed cycle (routines.farm: water / plant / till)", res is True and sent[0]["op"] in ("water_crop", "till", "plant"),
      str(sent))

# ------------------------------------------------------------------ the ZB_SKILLS gate
print("=== utility gate ===")
f = U.features(state(inventory=[POT_T], plants=PL, vehicles=[CAR], containers=CONTS))
f.update(hunger=0.3, thirst=0.0, health=100.0, food_n=0, pressure=0.0)
U.SKILLS = frozenset()
u = U.urgencies(f)
check("ZB_SKILLS empty (the default): forage, boil_water, salvage, mechanic all 0; farm as before (0: no seeds)",
      all(u[g] == 0 for g in ("forage", "boil_water", "salvage", "mechanic", "farm")), str({g: u[g] for g in S.ROUTINES}))
U.SKILLS = frozenset(["forage", "boil_water", "salvage", "mechanic", "farm"])
u = U.urgencies(f)
check("all named: each scores when its need is there (no food, a tainted pot, emptied furniture, a car, a ripe plant)",
      u["forage"] == U.FORAGE_U and u["boil_water"] == U.BOIL_U and u["salvage"] == U.SALVAGE_U
      and u["mechanic"] == U.MECHANIC_U and u["farm"] == U.HARVEST_U, str({g: u[g] for g in S.ROUTINES}))
f2 = dict(f, pressure=3.0)
u2 = U.urgencies(f2)
check("...and none of them with a crowd about (calm 0)", all(u2[g] == 0 for g in S.ROUTINES), str({g: u2[g] for g in S.ROUTINES}))
f3 = dict(f, food_n=2)
check("...forage 0 while food is carried", U.urgencies(f3)["forage"] == 0)
f4 = dict(f, water_l=3.0)
check("...boil 0 with 1.5 L of clean water carried", U.urgencies(f4)["boil_water"] == 0)
U.SKILLS = frozenset()
check("routines registered: forage, boil_water, salvage, mechanic from skills.py; farm stays routines.farm by default",
      all(R.ROUTINES[g] is S.ROUTINES[g] for g in ("forage", "boil_water", "salvage", "mechanic"))
      and R.ROUTINES["farm"] is R.farm and set(U.GOALS) >= set(S.ROUTINES))

# ------------------------------------------------------------------ A/B forcing
print("=== skill test (--skill-test) ===")
logged = []


def st_drive(st):
    ctx = R.Ctx(None)
    ctx.state = st
    ctx.log = lambda kind, **kw: logged.append((kind, kw))
    return drive(lambda c: S.skill_test(ctx), st, lambda a, c: ("failed", "nothing_spotted"))


W = type("W", (), {})()
R_Ctx = R.Ctx
R.Ctx = lambda _: type("C", (), {"world": W, "state": None, "log": lambda self, *a, **k: None})()
res, sent = st_drive(state())
check("off unless ZB_SKILL_TEST -> nothing sent", sent == [] and logged == [], str(sent))
S.SKILL_TEST = True
U.SKILLS = frozenset({"forage", "salvage"})
res, sent = st_drive(state(zombies=[{"x": 105, "y": 200, "dist": 5}]))
check("a zombie within 20 -> no test", sent == [], str(sent))
res, sent = st_drive(state())
check("calm: runs the first --skills routine in TEST_ORDER (forage; boil_water not named)",
      sent and sent[0]["op"] == "forage" and logged[0] == ("skill_test", {"goal": "forage"}), str((sent[:1], logged[:1])))
res, sent = st_drive(state())
check("...not again within TEST_EVERY_S", sent == [], str(sent))
W.skill_test_at = 0
logged.clear()
res, sent = st_drive(state())
check("...then the next one in turn (salvage)", logged and logged[0] == ("skill_test", {"goal": "salvage"}), str(logged))
R.Ctx = R_Ctx
S.SKILL_TEST = False
U.SKILLS = frozenset()
check("loot_building runs the skill test first (with the other A/B forcings)",
      "_skills.skill_test(ctx)" in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "routines.py")).read())

# ------------------------------------------------------------------ forage rather than starve (#37)
print("=== find_food falls back to forage ===")
U.SKILLS = frozenset({"forage"})


def ff_drive(st):
    ctx = R.Ctx(None)
    ctx.state = st
    import world as Wm
    ctx.world = Wm.World()
    ctx.world.observe(st)
    gen = R.find_food(ctx)
    try:
        return next(gen)
    except StopIteration:
        return None
    except Exception as e:
        return repr(e)


hungry = dict(stats={"hunger": 0.3})
st0 = state()
st0["self"].update(hungry)
a = ff_drive(st0)
check("hungry, no food, nothing unsearched about (a forest), forage on -> forage", isinstance(a, list) and a[0]["op"] == "forage", str(a))
U.SKILLS = frozenset()
a = ff_drive(st0)
check("...forage not in --skills -> no forage (the loot walk as before)", not (isinstance(a, list) and a[0]["op"] == "forage"), str(a))
U.SKILLS = frozenset({"forage"})
st1 = state(containers=[{"x": 104, "y": 200, "z": 0, "type": "fridge", "n": 3, "searched": False}])
st1["self"].update(hungry)
a = ff_drive(st1)
check("...an unsearched fridge in view -> loot it, not forage", not (isinstance(a, list) and a[0]["op"] == "forage"), str(a))
U.SKILLS = frozenset()

# ------------------------------------------------------------------ loot trial (#9)
print("=== loot: the house he is in first ===")


def loot_first(st):
    ctx = R.Ctx(None)
    ctx.state = st
    import world as Wm
    ctx.world = Wm.World()
    ctx.world.observe(st)
    try:
        return next(R.loot(ctx, R.LOOT_TAGS))
    except Exception as e:
        return repr(e)


cs = [{"x": 102, "y": 200, "z": 0, "type": "crate", "n": 2, "searched": False},     # nearer, outside
      {"x": 110, "y": 205, "z": 0, "type": "fridge", "n": 2, "searched": False}]    # in the house
st2 = state(containers=cs)
st2["vision"]["building"] = {"id": "105,195", "x": 105, "y": 195, "w": 10, "h": 15, "containers": 1, "squares": 1}
a = loot_first(st2)
check("in a house -> its own containers before a nearer one outside it", isinstance(a, list) and a[0].get("x") == 110, str(a))
st3 = state(containers=cs)
a = loot_first(st3)
check("...outdoors (no building) -> nearest first, as before", isinstance(a, list) and a[0].get("x") == 102, str(a))
ctx7 = R.Ctx(None)
ctx7.state = st3
import world as Wm4
ctx7.world = Wm4.World()
ctx7.world.observe(st3)
ctx7.world.home_b = st2["vision"]["building"]
a = next(R.loot(ctx7, R.LOOT_TAGS))
check("...stepped out of the house just now (within 20) -> still its containers first", a[0].get("x") == 110, str(a))
ctx7.world.clear_intent("container")        # the walk the first ask set
ctx7.world.home_b = dict(st2["vision"]["building"], x=300, y=300)
a = next(R.loot(ctx7, R.LOOT_TAGS))
check("...a house left far behind -> forgotten, nearest first", a[0].get("x") == 102 and ctx7.world.home_b is None, str(a))
st4 = state(containers=[cs[0]])
st4["vision"]["building"] = dict(st2["vision"]["building"], up={"x": 108, "y": 199, "z": 1})
a = loot_first(st4)
check("...this floor of the house done, a floor above -> walk_to the square upstairs", isinstance(a, list)
      and a[0] == {"op": "walk_to", "x": 108, "y": 199, "z": 1}, str(a))
ctx4 = R.Ctx(None)
ctx4.state = st4
import world as Wm3
ctx4.world = Wm3.World()
ctx4.world.observe(st4)
walks = 0
for _ in range(5):
    g = R.loot(ctx4, R.LOOT_TAGS)
    a = next(g)
    if a[0]["op"] != "walk_to":
        break
    walks += 1
    try:
        g.send([{"status": "aborted", "reason": "reflex:back_off"}])
    except StopIteration:
        pass
check("...the walk up cut short -> tried again next time, UP_TRIES (3) in all", walks == R.UP_TRIES, str(walks))
ctx4.world.up_fails = {}
g = R.loot(ctx4, R.LOOT_TAGS); next(g)
try:
    g.send([{"status": "completed", "reason": None}])
except StopIteration:
    pass
a = next(R.loot(ctx4, R.LOOT_TAGS))
check("...up once, nothing known left up there -> not up again", a[0]["op"] != "walk_to" or a[0].get("z") != 1, str(a))
ctx4.world.containers["107,199,1"] = {"x": 107, "y": 199, "z": 1, "n": 2, "searched": False}
ctx4.world.clear_intent("container")
a = next(R.loot(ctx4, R.LOOT_TAGS))
check("...down again with a container up there unsearched -> back up", a[0] == {"op": "walk_to", "x": 108, "y": 199, "z": 1}, str(a))
st5 = state(containers=[cs[0]])
st5["vision"]["building"] = st2["vision"]["building"]
a = loot_first(st5)
check("...no floor above -> on to the nearest outside", isinstance(a, list) and a[0].get("x") == 102, str(a))
import world as Wm2
st6 = state()
st6["self"]["z"] = 1
w6 = Wm2.World()
w6.observe(st6)
tg = w6.explore_target(st6)
check("upstairs with the house searched -> the explore target is at street level (z 0)", tg is not None and tg[2] == 0, str(tg))

print("=== explore: the door of an unlooted house close by ===")
st8 = state()
st8["vision"]["exits"] = [{"type": "door", "x": 100, "y": 198, "z": 0},          # 2.5 tiles, his own cell
                          {"type": "door", "x": 110, "y": 215, "z": 0}]          # the neighbour's, farther
w8 = Wm2.World()
w8.observe(st8)
tg = w8.explore_target(st8)
check("landed by a house: its door (his own cell, 2.5 tiles) before the neighbour's", tg is not None and tg[:2] == (100, 198), str(tg))
w8.containers["99,196,0"] = {"x": 99, "y": 196, "z": 0, "searched": True, "n": 0}
tg = w8.explore_target(st8)
check("...that house already searched -> not its door again", tg is None or tg[:2] != (100, 198), str(tg))

st9 = state()
st9["vision"]["exits"] = [{"type": "door", "x": 100, "y": 197, "z": 0, "open": False, "locked": False}]
def door_resp(act, ctx):
    if act["op"] in ("walk_to", "run_to"):
        ctx.state["self"]["x"], ctx.state["self"]["y"] = act["x"] + 0.5, act["y"] + 1.5
    return "completed", None
ctx9 = R.Ctx(None)
ctx9.state = st9
ctx9.world = Wm2.World()
ctx9.world.observe(st9)
g = R.loot(ctx9, R.LOOT_TAGS)
sent = []
try:
    a = next(g)
    for _ in range(10):
        sent.append(a[0]); a = g.send([dict(zip(("status", "reason"), door_resp(a[0], ctx9)))])
except StopIteration:
    pass
check("loot, nothing known, a closed door of an unlooted house 3.5 tiles off -> walk up to it, open it",
      [x["op"] for x in sent][-2:] == ["walk_to", "open_door"] and sent[-1]["x"] == 100, str(sent))
check("...then that door is not picked again", ctx9.world.is_blocked(100, 197), "")

print("=== night shelter (#34 scenario 4) ===")
import world as WmN
def night_state(hour=23.0, b=None, zs=None, exits=None):
    st = state(zombies=zs or [])
    st["world"] = {"hour": hour}
    st["vision"]["exits"] = exits or []
    if b:
        st["vision"]["building"] = b
    return st
U.NIGHT_TACTIC = "shelter"
f = U.features(night_state(23.0))
check("night at 23:00 and at 05:00, not at 06:30 or 20:00",
      U.is_night(night_state(23.0)) and U.is_night(night_state(5.0))
      and not U.is_night(night_state(6.5)) and not U.is_night(night_state(20.0)))
u = U.urgencies(f)
check("shelter, night, calm: hole_up 0.8 outranks looting (unarmed 0.72) and an armed fight",
      abs(u["hole_up"] - 0.8) < 1e-6 and u["hole_up"] > u["loot_building"] and u["hole_up"] > u["fight_zombies"], str(u))
check("...0 by day", U.urgencies(U.features(night_state(12.0)))["hole_up"] == 0.0)
U.NIGHT_TACTIC = "orig"
check("...0 with --night orig (the default)", U.urgencies(f)["hole_up"] == 0.0)
U.NIGHT_TACTIC = "shelter"
B = {"id": "110,190", "x": 110, "y": 190, "w": 8, "h": 8}
def night_resp(act, ctx):
    if act["op"] in ("walk_to", "run_to"):
        ctx.state["self"]["x"], ctx.state["self"]["y"] = act["x"] + 0.5, act["y"] + 0.5
        if B["x"] <= act["x"] < B["x"] + B["w"] and B["y"] <= act["y"] < B["y"] + B["h"]:
            ctx.state["vision"]["building"] = B
    if act["op"] == "idle":
        ctx.state["world"]["hour"] = 6.2          # dawn comes
    return "completed", None
ctxw = WmN.World()
ctxw.containers = {"112,192,0": {"x": 112, "y": 192, "z": 0, "type": "counter", "n": 2, "searched": True},
                   "101,201,0": {"x": 101, "y": 201, "z": 0, "type": "corpse", "n": 3, "searched": False}}
R_CtxN = R.Ctx
R.Ctx = lambda _: type("C", (), {"world": ctxw, "state": None, "log": lambda self, *a, **k: None})()
st = night_state(23.0, exits=[{"type": "door", "x": 110, "y": 194, "z": 0, "open": True},
                              {"type": "door", "x": 140, "y": 194, "z": 0, "open": True}])
res, sent = drive(R.hole_up, st, night_resp)
check("outdoors at night: walks to an indoor container (not the corpse), shuts the house's open door, sits till dawn",
      ops(sent) == ["walk_to", "close_door", "sit", "idle", "stand"] and sent[0]["x"] == 112 and sent[1]["x"] == 110
      and res is True, str(ops(sent)))
st = night_state(23.0, b=B, zs=[{"x": 104, "y": 200, "dist": 3.5, "reach": True}])
res, sent = drive(R.hole_up, st, night_resp)
check("inside with a zombie 3.5 tiles off -> no sitting, False (fight/flee take it)", "sit" not in ops(sent) and res is False, str(ops(sent)))
ctxw.containers = {}
res, sent = drive(R.hole_up, night_state(23.0), night_resp)
check("no way in known -> False at once", res is False and sent == [], str(sent))
R.Ctx = R_CtxN
U.NIGHT_TACTIC = "orig"

if FAILS:
    print(f"\n{len(FAILS)} FAILED: {FAILS}")
    sys.exit(1)
print("\nALL SKILL ROUTINE TESTS PASSED")
