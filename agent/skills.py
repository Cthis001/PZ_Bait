"""
SKILL ROUTINES (user, 2026-12-08): forage, boil water, salvage (dismantle),
mechanic, and the harvest half of farm. One generator per goal, like the
routines in routines.py, and each tested on its own (agent/test_skills.py).

Each scores 0 unless its goal is named in ZB_SKILLS (utility.SKILLS), so the
defaults do not change until a 9-minute sprint A/B shows a routine helps.

The ops they drive (one Lua file and one test each):
    forage               ZBB_OpsForage.lua     tools/test_op_forage.py
    build, dismantle     ZBB_OpsBuild.lua      tools/test_op_build.py
    mechanic             ZBB_OpsMechanic.lua   tools/test_op_mechanic.py
    fire, boil           ZBB_OpsBoil.lua       tools/test_op_boil.py
    till .. harvest      ZBB_Ops.lua           tools/test_op_farm.py
"""
from __future__ import annotations

import math

import routines as R


def _inv(ctx):
    return ctx.state.get("inventory", [])


def _vis(ctx):
    return ctx.state.get("vision", {})


def _dist(ctx, o):
    m = R.me(ctx)
    return math.hypot(o["x"] - m["x"], o["y"] - m["y"])


# ------------------------------------------------------------------ forage
FORAGE_TRIES = 12        # forage asks; between "nothing_spotted" ones Tom moves on
FORAGE_TAKE = 3          # pick-ups per run
FORAGE_STEP = 3          # tiles a step. Live (Rosewood, level 0): icons within
                         # 4-6 tiles were never spotted; the view distance was 3
FORAGE_DWELL = 4         # s standing: the spot timer needs 2.5 s in view at level 0
                         # (300 + (11 - level) x 200 ms, ISBaseIcon:updateSpotTimerMax)
DIRS = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)]


def forage_step(ctx, i):
    """Where to search next: away from the zombies in view, else round a circle."""
    m = R.me(ctx)
    zs = _vis(ctx).get("zombies", [])
    if zs:
        cx = sum(z["x"] for z in zs) / len(zs) - m["x"]
        cy = sum(z["y"] for z in zs) / len(zs) - m["y"]
        n = math.hypot(cx, cy) or 1.0
        dx, dy = -cx / n, -cy / n
    else:
        dx, dy = DIRS[i % len(DIRS)]
        n = math.hypot(dx, dy)
        dx, dy = dx / n, dy / n
    return int(round(m["x"] + dx * FORAGE_STEP)), int(round(m["y"] + dy * FORAGE_STEP))


def forage(ctx):
    got = 0
    for i in range(FORAGE_TRIES):
        res = yield [{"op": "forage"}]
        if R.ok(res):
            got += 1
            if got >= FORAGE_TAKE:
                return True
            continue
        if R.reason(res) != "nothing_spotted":
            return got > 0                     # search_mode_off, unreachable, no manager
        yield [{"op": "idle", "seconds": FORAGE_DWELL}]
        res = yield [{"op": "forage"}]
        if R.ok(res):
            got += 1
            continue
        tx, ty = forage_step(ctx, i)
        res = yield [{"op": "walk_to", "x": tx, "y": ty, "z": int(R.me(ctx)["z"])}]
        if not R.ok(res):
            continue                           # a blocked step: the next turns another way
    return got > 0


# ------------------------------------------------------------------ boil water
BOIL_POLLS = 36          # boil asks, BOIL_WAIT s apart: ~3 real minutes on the fire
BOIL_WAIT = 5
CAMPFIRE_STONES = 3      # entity Campfire: 3 x Base.Stone2 (entity_campfire.txt 42.22.2)
FIRE_SPOTS = ((2, 0), (-2, 0), (0, 2), (0, -2), (2, 2), (-2, -2))


def pot_item(ctx):
    pots = [i for i in _inv(ctx) if i.get("pot")]
    pots.sort(key=lambda i: -(i.get("tainted") or 0))
    return pots[0] if pots else None


def campfire(ctx):
    fires = _vis(ctx).get("campfires") or [c for c in _vis(ctx).get("containers", []) if c.get("type") == "campfire"]
    return min(fires, key=lambda c: _dist(ctx, c)) if fires else None


def tainted_source(ctx):
    ws = [w for w in _vis(ctx).get("water", []) if w.get("tainted") and (w.get("litres") or 0) > 0]
    return min(ws, key=lambda w: _dist(ctx, w)) if ws else None


def boil_water(ctx):
    pot = pot_item(ctx)
    if not pot:
        return False
    if not pot.get("tainted"):
        src = tainted_source(ctx)
        if not src:
            return False
        res = yield [{"op": "fill_water", "x": src["x"], "y": src["y"], "z": src["z"],
                      "item": pot["id"], "allow_tainted": True}]
        if not R.ok(res):
            return False
    fire = campfire(ctx)
    if fire:
        fx, fy, fz = fire["x"], fire["y"], fire["z"]
    else:
        stones = sum(i["n"] for i in _inv(ctx) if i["id"] == "Base.Stone2")
        if stones < CAMPFIRE_STONES:
            return False
        m = R.me(ctx)
        fx = None
        for dx, dy in FIRE_SPOTS:
            x, y, z = int(m["x"]) + dx, int(m["y"]) + dy, int(m["z"])
            res = yield [{"op": "build", "recipe": "Campfire", "x": x, "y": y, "z": z}]
            if R.ok(res):
                fx, fy, fz = x, y, z
                break
            if R.reason(res).startswith("missing_inputs"):
                return False
        if fx is None:
            return False
    where = {"x": fx, "y": fy, "z": fz}
    res = yield [dict(op="fire", act="light", **where)]
    if not R.ok(res):
        if R.reason(res) != "no_fuel_in_fire":
            return False
        res = yield [dict(op="fire", act="fuel", **where)]
        if not R.ok(res):
            return False
        res = yield [dict(op="fire", act="light", **where)]
        if not R.ok(res):
            return False
    res = yield [dict(op="boil", **where)]
    if not R.ok(res):
        return False
    for _ in range(BOIL_POLLS):
        yield [{"op": "idle", "seconds": BOIL_WAIT}]
        res = yield [dict(op="boil", **where)]
        if R.ok(res):
            return True                        # clean, and carried again
        if not R.reason(res).startswith("still_tainted"):
            return False
    return False


# ------------------------------------------------------------------ salvage (dismantle)
SALVAGE_TAKE = 2
SALVAGE_TRIES = 4


def salvage(ctx):
    """Dismantle emptied furniture (searched, nothing left in it) for planks and nails."""
    cands = [c for c in _vis(ctx).get("containers", [])
             if c.get("searched") and c.get("n", 0) == 0 and c.get("type") not in ("corpse", "campfire")]
    cands.sort(key=lambda c: _dist(ctx, c))
    done = 0
    for c in cands[:SALVAGE_TRIES]:
        res = yield [{"op": "dismantle", "x": c["x"], "y": c["y"], "z": c["z"]}]
        if R.ok(res):
            done += 1
            if done >= SALVAGE_TAKE:
                return True
        elif R.reason(res) == "no_tool":
            return done > 0                    # every other piece needs the same hammer or saw
    return done > 0


# ------------------------------------------------------------------ mechanic
# parts a survivor can use or that train the skill without tires and a jack first
MECH_PREFER = ("Battery", "Radio", "GasTank", "Muffler", "HeadlightLeft", "HeadlightRight",
               "TireFrontLeft", "TireFrontRight", "TireRearLeft", "TireRearRight")


def mechanic(ctx):
    cars = sorted(_vis(ctx).get("vehicles", []), key=lambda v: _dist(ctx, v))
    for car in cars[:2]:
        fitted = {p["id"] for p in car.get("parts", []) if p.get("on")}
        order = [p for p in MECH_PREFER if p in fitted] + sorted(fitted - set(MECH_PREFER))
        for part in order:
            res = yield [{"op": "mechanic", "x": int(car["x"]), "y": int(car["y"]), "z": car["z"],
                          "part": part, "act": "uninstall"}]
            if R.ok(res):
                return True
            r = R.reason(res)
            if r.startswith("unreachable") or r == "no_vehicle_there":
                break                          # this car is no good: the next one
    return False


# ------------------------------------------------------------------ farm (harvest first)
def farm(ctx):
    """Harvest any ripe plant in view first (#23), then the seed cycle (routines.farm)."""
    ripe = [p for p in _vis(ctx).get("plants", []) if p.get("harvest")]
    for p in sorted(ripe, key=lambda p: _dist(ctx, p))[:4]:
        res = yield [{"op": "harvest", "x": p["x"], "y": p["y"], "z": p["z"]}]
        if R.ok(res):
            return True
    return (yield from R.farm(ctx))


ROUTINES = {"forage": forage, "boil_water": boil_water, "salvage": salvage, "mechanic": mechanic, "farm": farm}
