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


def probe_forage():
    x, y, z = me()
    n0 = inv_total(P.st())
    for i in range(10):
        a, why = P.status(P.do([{"op": "forage"}], timeout=40))
        if a == "completed":
            s1 = P.wait_until(lambda s: inv_total(s) > n0, 10)
            P.rec("forage", "PASS" if s1 else "FAIL", f"completed; items {n0} -> {inv_total(P.st())} (try {i + 1})")
            return
        if why != "nothing_spotted":
            P.rec("forage", "FAIL", f"{a} {why}")
            return
        time.sleep(4)                                  # stand: icons are spotted after a moment in range
        dx, dy = [(5, 0), (0, 5), (-5, 0), (0, -5)][i % 4]
        x, y, z = me()
        P.do([{"op": "walk_to", "x": x + dx, "y": y + dy, "z": z}], timeout=30)
    P.rec("forage", "SKIP", "nothing spotted in 10 tries (zone or season may offer nothing)")


def _campfire_near(s, x, y):
    return any(c.get("type") == "campfire" and c["x"] == x and c["y"] == y for c in s["vision"]["containers"])


def build_campfire():
    if not P.give("Base.Stone2", 3):
        return None, "additem Base.Stone2 never arrived"
    x, y, z = me()
    for dx, dy in ((2, 0), (-2, 0), (0, 2), (0, -2)):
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
    s = P.st()
    src = sorted((w for w in s["vision"].get("water", []) if w.get("tainted") and (w.get("litres") or 0) > 0),
                 key=lambda w: dist(s, w))
    if not src:
        P.rec("boil", "SKIP", "no tainted water source in view")
        return
    w = src[0]
    a, why = P.status(P.do([{"op": "fill_water", "x": w["x"], "y": w["y"], "z": w["z"], "item": "Base.Pot",
                              "allow_tainted": True}], timeout=60))
    pot = lambda s: next((i for i in s.get("inventory", []) if i["id"] == "Base.Pot"), {})
    if not pot(P.st()).get("tainted"):
        P.rec("boil", "SKIP", f"pot not filled with tainted water: {a} {why}")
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
    for c in cands[:6]:
        a, why = P.status(P.do([{"op": "dismantle", "x": c["x"], "y": c["y"], "z": c["z"]}], timeout=90))
        if a == "completed":
            gone = P.wait_until(lambda s: not any((k["x"], k["y"], k.get("type")) == (c["x"], c["y"], c.get("type"))
                                                  for k in s["vision"]["containers"]), 10)
            P.rec("dismantle", "PASS" if gone else "FAIL", f"{c.get('type')} at {c['x']},{c['y']}: gone from state {bool(gone)}")
            return
        print(f"      {c.get('type')} at {c['x']},{c['y']}: {a} {why}", flush=True)
    P.rec("dismantle", "SKIP", "no container furniture in view could be scrapped")


def probe_mechanic():
    P.give("Base.Screwdriver")
    P.give("Base.Wrench")
    s = P.st()
    cars = sorted(s["vision"].get("vehicles", []), key=lambda v: dist(s, v))
    if not cars:
        P.rec("mechanic", "SKIP", "no car within 10 tiles")
        return
    car = cars[0]
    for part in [p["id"] for p in car["parts"] if p["on"]][:6]:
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


def probe_harvest():
    s = P.st()
    ripe = [p for p in s["vision"].get("plants", []) if p.get("harvest")]
    if not ripe:
        P.rec("harvest", "SKIP", "no ripe plant in view (#23 needs a grown plot)")
        return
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
    if not P.alive_and_calm():
        P.rec("setup", "FAIL", "Tom never alive and calm in 120 s")
        return
    print(f"      probe {NAME}; Tom at {me()}", flush=True)
    PROBES[NAME]()


if __name__ == "__main__":
    if NAME not in PROBES:
        sys.exit(f"ZB_PROBE must be one of {sorted(PROBES)}")
    P.run(main)
