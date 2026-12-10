"""
Live probes for the skill routines' ops, ONE ROUTINE AT A TIME (user: "each
will be tested individually"). Pick it with ZB_PROBE:

    $env:ZB_PROBE = "forage"     # or build, boil, dismantle, mechanic, harvest
    python tools/run_session.py --user <account> --minutes 9 --bridge --clear-zombies 60 --start-at rosewood --during tools/skill_probe.py

As tools/ops_probe.py (whose helpers this uses): setup items come from the
server console relay (additem only), and every op is judged by a CHANGE IN
state.json; a "completed" ack with nothing changed is a FAIL. What the world
may not offer here (a ripe plant, a car, a tainted source) is a SKIP with the
reason. Results go to <run_dir>/skill_probe_<name>.json.
"""
from __future__ import annotations

import json
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ops_probe as P  # noqa: E402

NAME = os.environ.get("ZB_PROBE", "forage")
P.USER = os.environ.get("ZB_USER", P.USER)      # run_session --user: the account additem must name


def _save():
    n = {v: sum(1 for r in P.results if r["verdict"] == v) for v in ("PASS", "FAIL", "SKIP")}
    with open(os.path.join(P.RUN, f"skill_probe_{NAME}.json"), "w", encoding="utf-8") as f:
        json.dump({"probe": NAME, "counts": n, "results": P.results}, f, indent=2)
    return n


P.save = _save


def me():
    s = P.st()["self"]
    return int(s["x"]), int(s["y"]), int(s["z"])


def dist(s, o):
    return math.hypot(o["x"] - s["self"]["x"], o["y"] - s["self"]["y"])


def inv_total(s):
    return sum(i["n"] for i in s.get("inventory", []))


def explore(found, steps=14, what="it"):
    """Walk a widening square spiral (6, 6, 12, 12 ... tiles) until found(state)
    is truthy; returns that value or None. The start square rarely has a car or
    a tainted source in view (vision is about 10 tiles)."""
    for i in range(steps):
        s = P.st()
        v = found(s)
        if v:
            return v
        k = 6 * (1 + i // 2)
        dx, dy = [(k, 0), (0, k), (-k, 0), (0, -k)][i % 4]
        x, y, z = me()
        print(f"      no {what} in view; walking to {x + dx},{y + dy}", flush=True)
        P.do([{"op": "walk_to", "x": x + dx, "y": y + dy, "z": z}], timeout=60)
        time.sleep(2)
    return found(P.st()) or None


def probe_forage():
    x, y, z = me()
    n0 = inv_total(P.st())
    for i in range(30):
        a, why = P.status(P.do([{"op": "forage"}], timeout=40))
        if a == "completed":
            s1 = P.wait_until(lambda s: inv_total(s) > n0, 10)
            P.rec("forage", "PASS" if s1 else "FAIL", f"completed; items {n0} -> {inv_total(P.st())} (try {i + 1})")
            return
        if why.startswith("search_mode_off") and i < 3:
            print(f"      {why}; waiting", flush=True)   # e.g. a zombie very close: the game refuses for now
            time.sleep(8)
            continue
        if why != "nothing_spotted":
            P.rec("forage", "FAIL", f"{a} {why}")
            return
        k = 3 * (1 + i // 2)                           # a widening square spiral: 3, 3, 6, 6, 9, 9 ...
        dx, dy = [(k, 0), (0, k), (-k, 0), (0, -k)][i % 4]
        x, y, z = me()
        P.do([{"op": "walk_to", "x": x + dx, "y": y + dy, "z": z}], timeout=30)
        time.sleep(4)                                  # stand: the spot timer needs 2.5 s in view at level 0
    P.rec("forage", "SKIP", "nothing spotted in 30 tries (zone or season may offer nothing)")


def _campfire_near(s, x, y):
    return any(c["x"] == x and c["y"] == y for c in s["vision"].get("campfires", []))


def build_campfire():
    if not P.give("Base.Stone2", 3):
        return None, "additem Base.Stone2 never arrived"
    x, y, z = me()
    # the world persists between runs: earlier campfires take the near spots
    for dx, dy in ((2, 0), (-2, 0), (0, 2), (0, -2), (3, 1), (-3, 1), (1, 3), (1, -3), (4, -2), (-4, 2)):
        a, why = P.status(P.do([{"op": "build", "recipe": "Campfire", "x": x + dx, "y": y + dy, "z": z}], timeout=60))
        if a == "completed":
            s1 = P.wait_until(lambda s: _campfire_near(s, x + dx, y + dy), 10)
            return ((x + dx, y + dy, z) if s1 else None), f"{a} {why}; campfire in state: {bool(s1)}"
        if not why.startswith("cannot_build_here"):
            return None, f"{a} {why}"
    return None, "every spot refused"


def probe_build():
    fire, detail = build_campfire()
    P.rec("build", "PASS" if fire else "FAIL", f"Campfire: {detail}")


def probe_boil():
    s = P.st()
    old = sorted(s["vision"].get("campfires", []), key=lambda c: dist(s, c))
    if old:                                            # one left by an earlier run: use it
        fire = (old[0]["x"], old[0]["y"], old[0]["z"])
        P.rec("build", "SKIP", f"a campfire is already at {fire} (lit {old[0]['lit']}, fuel {old[0]['fuel']})")
    else:
        fire, detail = build_campfire()
        P.rec("build", "PASS" if fire else "FAIL", f"Campfire: {detail}")
    if not fire:
        P.rec("boil", "SKIP", "no campfire")
        return
    fx, fy, fz = fire
    where = {"x": fx, "y": fy, "z": fz}
    if not all(P.give(it) for it in ("Base.Pot", "Base.Lighter", "Base.Newspaper", "Base.Plank")):
        P.rec("boil", "SKIP", "setup items never arrived")
        return
    def tainted(s):
        src = sorted((w for w in s["vision"].get("water", []) if w.get("tainted") and (w.get("litres") or 0) > 0),
                     key=lambda w: dist(s, w))
        return src[0] if src else None
    w = explore(tainted, steps=6, what="tainted water")
    vessel = "Base.Pot"
    if w:
        a, why = P.status(P.do([{"op": "fill_water", "x": w["x"], "y": w["y"], "z": w["z"], "item": "Base.Pot",
                                  "allow_tainted": True}], timeout=60))
        print(f"      fill the pot at {w['x']},{w['y']}: {a} {why}", flush=True)
    else:
        # no tainted source near (mains still on): a pet water dish spawns with
        # 5-95% of 0.3 L TaintedWater and is cookable (item WaterDish, 42.22.2)
        vessel = "Base.WaterDish"
        if not P.give(vessel):
            P.rec("boil", "SKIP", "no tainted source and additem Base.WaterDish never arrived")
            return
        print("      no tainted source near: boiling a Base.WaterDish of tainted water instead", flush=True)
    pot = lambda s: next((i for i in s.get("inventory", []) if i["id"] == vessel and i.get("tainted")), None)         or next((i for i in s.get("inventory", []) if i["id"] == vessel), {})
    if not pot(P.st()).get("tainted"):
        P.rec("boil", "SKIP", f"{vessel} holds no tainted water: {pot(P.st())}")
        return
    a, why = P.status(P.do([dict(op="fire", act="fuel", **where)], timeout=60))
    P.rec("fire:fuel", "PASS" if a == "completed" else "FAIL", f"{a} {why}")
    a, why = P.status(P.do([dict(op="fire", act="light", **where)], timeout=90))
    P.rec("fire:light", "PASS" if a == "completed" else "FAIL", f"{a} {why}")
    a, why = P.status(P.do([dict(op="boil", **where)], timeout=60))
    P.rec("boil:in", "PASS" if a == "completed" and not pot(P.st()) else "FAIL", f"{a} {why}")
    t0 = time.time()
    while time.time() - t0 < 300:
        time.sleep(5)
        a, why = P.status(P.do([dict(op="boil", **where)], timeout=60, tries=1))
        if a == "completed":
            p = P.wait_until(lambda s: pot(s), 10)
            p = pot(p) if p else {}
            P.rec("boil", "PASS" if p and not p.get("tainted") and p.get("water", 0) > 0 else "FAIL",
                  f"pot back after {time.time() - t0:.0f} s: {p}")
            return
        if not why.startswith("still_tainted"):
            P.rec("boil", "FAIL", f"{a} {why}")
            return
        print(f"      {why}", flush=True)
    P.rec("boil", "FAIL", "still tainted after 5 minutes")


def probe_dismantle():
    if not (P.give("Base.Hammer") and P.give("Base.Saw") and P.give("Base.Screwdriver")):
        P.rec("dismantle", "SKIP", "tools never arrived")
        return
    s = P.st()
    cands = sorted((c for c in s["vision"]["containers"] if c.get("type") not in ("corpse", "campfire")),
                   key=lambda c: (c.get("n", 0) > 0, dist(s, c)))
    for c in cands[:8]:
        a, why = P.status(P.do([{"op": "dismantle", "x": c["x"], "y": c["y"], "z": c["z"]}], timeout=90))
        if why == "container_not_empty" and c.get("n", 0) <= 12:
            ta, tw = P.status(P.do([{"op": "take_items", "x": c["x"], "y": c["y"], "z": c["z"]}], timeout=90))
            print(f"      {c.get('type')} at {c['x']},{c['y']}: emptied first: {ta} {tw}", flush=True)
            a, why = P.status(P.do([{"op": "dismantle", "x": c["x"], "y": c["y"], "z": c["z"]}], timeout=90))
        if a == "completed":
            gone = P.wait_until(lambda s: not any((k["x"], k["y"], k.get("type")) == (c["x"], c["y"], c.get("type"))
                                                  for k in s["vision"]["containers"]), 10)
            P.rec("dismantle", "PASS" if gone else "FAIL", f"{c.get('type')} at {c['x']},{c['y']}: gone from state {bool(gone)}")
            return
        print(f"      {c.get('type')} at {c['x']},{c['y']}: {a} {why}", flush=True)
    P.rec("dismantle", "SKIP", "no container furniture in view could be scrapped")


def probe_mechanic():
    for it in ("Base.Screwdriver", "Base.Wrench", "Base.Jack", "Base.LugWrench"):
        P.give(it)
    def a_car(s):
        cars = sorted(s["vision"].get("vehicles", []), key=lambda v: dist(s, v))
        return cars[0] if cars else None
    car = explore(a_car, what="car")
    if not car:
        P.rec("mechanic", "SKIP", "no car found")
        return
    fitted = [p["id"] for p in car["parts"] if p["on"]]
    prefer = ("Battery", "TireFrontLeft", "TireFrontRight", "TireRearLeft", "TireRearRight", "Radio", "GasTank", "Muffler")
    for part in ([p for p in prefer if p in fitted] + [p for p in fitted if p not in prefer])[:10]:
        a, why = P.status(P.do([{"op": "mechanic", "x": int(car["x"]), "y": int(car["y"]), "z": car["z"],
                                  "part": part, "act": "uninstall"}], timeout=120))
        if a == "completed":
            def off(s):
                for v in s["vision"].get("vehicles", []):
                    if abs(v["x"] - car["x"]) < 1 and abs(v["y"] - car["y"]) < 1:
                        return any(p["id"] == part and not p["on"] for p in v["parts"])
                return False
            s1 = P.wait_until(off, 10)
            P.rec("mechanic", "PASS" if s1 else "FAIL", f"{part} off {car['script']}: {bool(s1)}")
            return
        print(f"      {part}: {a} {why}", flush=True)
    P.rec("mechanic", "SKIP", "no part could come off (tools, skill or the auto manual)")


def _plot_at(s, x, y):
    return next((pl for pl in s["vision"].get("plants", []) if pl["x"] == x and pl["y"] == y), None)


def grow_plot():
    """Till, sow and water a carrot plot near Tom. Run with run_session
    --farming-speed 100 (sandbox FarmingSpeedNew) so it ripens inside the run.
    Returns (x, y, z) or None."""
    P.give("Base.HandShovel")
    P.give("Base.CarrotSeed", 5)
    # a spawned bottle holds Water OR CarbonatedWater at random, and only
    # Water / TaintedWater waters a plant (live 2026-12-09: the one bottle was soda)
    P.give("Base.WaterBottle", 3)
    x, y, z = me()
    for r in (2, 3, 4, 5, 6):
        for dx, dy in ((r, 0), (-r, 0), (0, r), (0, -r), (r, r), (-r, -r)):
            a, why = P.status(P.do([{"op": "till", "x": x + dx, "y": y + dy, "z": z}], timeout=90, tries=2))
            if a != "completed":
                continue
            plot = (x + dx, y + dy, z)
            a, why = P.status(P.do([{"op": "plant", "seed": "Base.CarrotSeed", "x": plot[0], "y": plot[1],
                                     "z": z}], timeout=90))
            print(f"      plot {plot[0]},{plot[1]}: plant {a} {why}", flush=True)
            a, why = P.status(P.do([{"op": "water_crop", "x": plot[0], "y": plot[1], "z": z}], timeout=90))
            print(f"      water {a} {why}; {_plot_at(P.st(), plot[0], plot[1])}", flush=True)
            return plot
    return None


def probe_harvest():
    ripe_of = lambda s: [p for p in s["vision"].get("plants", []) if p.get("harvest")] or None
    ripe = ripe_of(P.st())
    if not ripe:
        plot = grow_plot()
        if not plot:
            P.rec("harvest", "SKIP", "no ripe plant and no diggable dirt within 6 tiles")
            return
        # each growth phase lasts at least 1 in-game hour whatever the speed:
        # calcNextGrowing adds ZombRand(25)-12 h AFTER dividing by FarmingSpeedNew
        # (server/Farming/farming_vegetableconf.lua), so carrots need ~a day
        # (~60 real min here) even at x100. Live 2026-12-10: 6 min, still seeded.
        wait = float(os.environ.get("ZB_HARVEST_WAIT_S", "360"))
        t0, last = time.time(), None
        while time.time() - t0 < wait and not ripe:
            time.sleep(10)
            pl = _plot_at(P.st(), plot[0], plot[1]) or {}
            if pl.get("state") != last:
                last = pl.get("state")
                print(f"      {time.time() - t0:.0f} s: {pl}", flush=True)
            if (pl.get("water") or 0) < 30:
                P.do([{"op": "water_crop", "x": plot[0], "y": plot[1], "z": plot[2]}], timeout=60, tries=1)
            ripe = ripe_of(P.st())
        if not ripe:
            P.rec("harvest", "SKIP", f"the plot never ripened in {wait / 60:.0f} min (--farming-speed 100, "
                                     f"ZB_HARVEST_WAIT_S=5400 and a 95-min run): "
                                     f"{_plot_at(P.st(), plot[0], plot[1])}")
            return
    s = P.st()
    p = min(ripe, key=lambda p: dist(s, p))
    n0 = inv_total(s)
    a, why = P.status(P.do([{"op": "harvest", "x": p["x"], "y": p["y"], "z": p["z"]}], timeout=60))
    s1 = P.wait_until(lambda s: inv_total(s) > n0, 10)
    P.rec("harvest", "PASS" if a == "completed" and s1 else "FAIL", f"{a} {why}; items {n0} -> {inv_total(P.st())}")


PROBES = {"forage": probe_forage, "build": probe_build, "boil": probe_boil, "dismantle": probe_dismantle,
          "mechanic": probe_mechanic, "harvest": probe_harvest}


def main():
    s = P.B.wait_fresh_state(timeout=30)
    if not s:
        P.rec("setup", "FAIL", "no fresh state.json")
        return
    time.sleep(20)                                     # --start-at teleports ~5 s in, then clears zombies
    if not P.alive_and_calm():
        P.rec("setup", "FAIL", "Tom never alive and calm in 120 s")
        return
    print(f"      probe {NAME}; Tom at {me()}", flush=True)
    PROBES[NAME]()


if __name__ == "__main__":
    if NAME not in PROBES:
        sys.exit(f"ZB_PROBE must be one of {sorted(PROBES)}")
    P.run(main)
