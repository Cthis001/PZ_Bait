"""
Regression scenarios (SCORING_TEMPLATE v3 Part 4) as runnable, auto-judged
tests on the live server.

    python tools/run_session.py --minutes 30 --bridge --reflex --scenario horde15 --during agent/runtime.py
    python tools/scenarios.py --list
    python tools/scenarios.py --judge <run_dir> <scenario>      # re-judge a finished run offline

A scenario is SETUP STEPS -- server console commands (teleportto, createhorde,
additem: verified in the 42.22.2 jar's command annotations), a server restart,
or "wait until the in-game hour" -- played by run_session's main loop through
ScenarioDriver, and a JUDGE that reads only the run's logs (agent.jsonl and the
driver's scenario.jsonl), so a run can be re-judged offline.

Server-side setup only. Client-side injuries (#3 broken leg, #5 bitten) need
the client mod: a Lua-side change to the player is not seen by the server and
anti-cheat kicks the client for it (see run_session's --test-horde note).

Built here: #1 (open-ground approximation), #4, #8, #9.  Elsewhere: #12, #13
(agent behaviour, offline-tested), #15-#17 (learning/metrics/stuck.py).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

# Seed panel point 7 (SCORING_TEMPLATE Part 8): westernmost, backs onto
# forest -- open ground, no building to hide in.
OPEN_GROUND = (10637, 10267, 0)
QUIET_HP, QUIET_DIST = 90, 15      # a "quiet" step: health at least this, no zombie this close


def _ev(run_dir, name):
    p = os.path.join(run_dir, name)
    out = []
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    return out


def _marks(run_dir):
    """Driver events: {"t", "step", ...} -- when each setup step ran."""
    return _ev(run_dir, "scenario.jsonl")


def _summaries(run_dir, t0=None, t1=None):
    return [e for e in _ev(run_dir, "agent.jsonl") if e.get("kind") == "summary"
            and (t0 is None or e["t"] >= t0) and (t1 is None or e["t"] <= t1)]


def _mark_t(marks, step):
    for m in marks:
        if m.get("step") == step:
            return m["t"]
    return None


# ------------------------------------------------------------------ judges
def judge_survive_hp(min_hp, start_step):
    """Alive through the window that starts at `start_step`, health > min_hp at its end."""
    def judge(run_dir):
        marks = _marks(run_dir)
        t0 = _mark_t(marks, start_step)
        if t0 is None:
            return False, f"setup step '{start_step}' never ran"
        end = _mark_t(marks, "window_end")
        s = _summaries(run_dir, t0, end)
        if not s:
            return False, "no agent summaries in the window"
        died = any(e.get("dead") for e in s)
        last = s[-1]
        ok = not died and last.get("hp", 0) > min_hp
        return ok, f"died={died} final_hp={last.get('hp')} (need > {min_hp}) over {len(s)} summaries"
    return judge


def into_area(anchor, area, dist):
    """A square `dist` tiles from anchor toward the middle of area, kept 1 tile
    inside it (#34: spawned 4 tiles south of a Tom in the doorway, the horde
    landed on the doorstep, outside, and had him in 17 s)."""
    ax, ay = anchor[0], anchor[1]
    x0, y0, x1, y1 = area
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    dx, dy = cx - ax, cy - ay
    n = (dx * dx + dy * dy) ** 0.5
    if n < 2:
        dx, dy, n = 1.0, 0.0, 1.0            # in the middle: east
    x = min(max(round(ax + dx / n * dist), x0 + 1), x1 - 1)
    y = min(max(round(ay + dy / n * dist), y0 + 1), y1 - 1)
    return int(x), int(y)


CORRIDOR_MET = 5       # zombies he must have remembered at once for the trial to count


def judge_corridor(run_dir):
    """#1 in a corridor: survives with health > 50, AND the horde reached him.
    First set (20261212_112224_s1..s3): spawned outside, it hardly came in --
    3 'passes' at health 100 with 0, 2 and 11 zombies ever seen and no kill."""
    ok, why = judge_survive_hp(50, "spawn")(run_dir)
    t0 = _mark_t(_marks(run_dir), "spawn")
    if t0 is None:
        return ok, why
    s = _summaries(run_dir, t0, _mark_t(_marks(run_dir), "window_end"))
    met = max((e.get("zmap", 0) for e in s), default=0)
    if met < CORRIDOR_MET:
        return False, f"{why}; the horde never reached him (at most {met} zombies known, need {CORRIDOR_MET})"
    return ok, f"{why}; met up to {met} at once"


def judge_restart(run_dir):
    """#8: after the server came back, the agent completed a command within 60 s
    of the first fresh state (the client rejoined and the loop resumed)."""
    marks = _marks(run_dir)
    up = _mark_t(marks, "server_up")
    if up is None:
        return False, "the server never came back up"
    ev = [e for e in _ev(run_dir, "agent.jsonl") if e["t"] >= up]
    first = next((e["t"] for e in ev if e.get("kind") == "summary" and not e.get("dead")), None)
    if first is None:
        return False, "no live state after the restart (client never rejoined, or the agent stopped)"
    done = next((e["t"] for e in ev if e["t"] >= first and e.get("kind") == "ack" and e.get("status") == "completed"), None)
    if done is None:
        return False, "rejoined, but no command completed afterwards"
    return done - first <= 60, f"first live state {first - up:.0f} s after server up; first completed command {done - first:.0f} s later (need <= 60)"


def judge_overloaded(run_dir):
    """#9: overloaded while fleeing -> drops items rather than dying."""
    # from the moment he is LOADED (live: he dropped the logs 8 s after they
    # appeared, before the horde step -- the first judge looked only after it)
    marks = _marks(run_dir)
    t0 = _mark_t(marks, "load")
    if t0 is None:
        return False, "setup never ran"
    ev = [e for e in _ev(run_dir, "agent.jsonl") if e["t"] >= t0]
    death = next((e["t"] for e in ev if e.get("kind") == "summary" and e.get("dead")), None)
    drop = next((e["t"] for e in ev if e.get("kind") == "relieved"
                 or (e.get("kind") == "cmd" and any(a.get("op") == "drop_items" for a in e.get("actions", [])))), None)
    if drop is None:
        return False, f"never dropped anything (died={'yes' if death else 'no'})"
    if death is not None and death < drop:
        return False, "died before dropping"
    return death is None, f"dropped {drop - t0:.0f} s after being loaded; died={'yes' if death else 'no'}"


# PZ map zone Forest 7799,12000 66x65 (media/maps/Muldraugh, KY/objects.lua),
# 300 tiles south-west of the Rosewood start: no buildings, forage zone Forest
FOREST = (7832, 12032, 0)
THIRST_4 = 0.84                    # MoodleStat.THIRST levels 0.12 / 0.25 / 0.7 / 0.84 (javap 42.22.2)
DAY_REAL_S = 24 * 150              # DayLength=3: 1 in-game hour = 2.5 real minutes


def judge_forage(run_dir):
    """#10: zero food, forest about -> a forage op completes (an item picked up)
    before Tom dies, inside the window."""
    marks = _marks(run_dir)
    t0 = _mark_t(marks, "teleport")
    if t0 is None:
        return False, "setup step 'teleport' never ran"
    end = _mark_t(marks, "window_end") or 1e12
    ev = [e for e in _ev(run_dir, "agent.jsonl") if t0 <= e.get("t", 0) <= end]
    seqs = {e["seq"] for e in ev if e.get("kind") == "cmd" and any(a.get("op") == "forage" for a in e.get("actions", []))}
    got = [e["t"] for e in ev if e.get("kind") == "ack" and e.get("seq") in seqs and e.get("status") == "completed"]
    death = next((e["t"] for e in ev if e.get("kind") == "summary" and e.get("dead")), None)
    hunger = max([(e.get("stats") or {}).get("hunger", 0) for e in ev if e.get("kind") == "summary"] or [0])
    if not got:
        return False, f"{len(seqs)} forage asks, none picked anything up; max hunger {hunger:.2f}; died={'yes' if death else 'no'}"
    if death is not None and death < got[0]:
        return False, "died before foraging anything"
    return True, (f"{len(got)} items foraged of {len(seqs)} asks, the first {got[0] - t0:.0f} s after the teleport; "
                  f"max hunger {hunger:.2f}; died={'yes' if death else 'no'}")


def judge_thirst(run_dir):
    """#2: two in-game days with the mains off -> never Thirsty level 4."""
    marks = _marks(run_dir)
    t0, end = _mark_t(marks, "start"), _mark_t(marks, "window_end")
    if t0 is None:
        return False, "setup step 'start' never ran"
    if end is None:
        return False, "the two days never ran out (the run ended first)"
    s = _summaries(run_dir, t0, end)
    if not s:
        return False, "no agent summaries in the window"
    died = any(e.get("dead") for e in s)
    worst = max((e.get("stats") or {}).get("thirst", 0) for e in s)
    ok = not died and worst < THIRST_4
    return ok, f"max thirst {worst:.2f} (Thirsty 4 at {THIRST_4}); died={died}; {len(s)} summaries"


# 6-ROOM TEST HOUSE (#26, user 2026-12-09: "check out the house at
# 10809x10035"). Measured live (vision.building, ZBB_Building.lua): footprint
# 10801,10032 13 x 11, 17 room defs (livingroom, kitchen, diningroom, laundry,
# 2 bedrooms, 2 bathrooms, plus halls, closets and empties), 49 containers.
# The judge reads the counts from the run, so a map change shows up there.
HOUSE = (10809, 10035, 0)
HOUSE_AREA = (10801, 10032, 10814, 10043)
HOUSE_DOORSTEP = (10807, 10044, 0)                 # outside, just south of the footprint (y 10032..10042)   # x0, y0, x1, y1: the chunks reset before each trial
LOOT_SEARCHED, LOOT_EXIT_MIN = 0.8, 8.0     # PLAN 3.3: >= 80 % searched, out within 8 minutes
# Real minutes (user, 2026-12-09: "read all unspecified times as real world
# times with the gaming running at standard speed"); the in-game figure is logged.


def reset_area(save_dir, area, backup_dir):
    """With the server STOPPED: move the saved map chunks (map/X/Y.bin, 8 x 8
    tiles) over area, plus one chunk round it, out of the save. The server
    rebuilds a missing chunk from the map files, loot rolled afresh, so every
    loot trial meets the same full house (the world persists across --fresh,
    and Tom empties it on trial 1). The moved files are kept in backup_dir."""
    import shutil
    x0, y0, x1, y1 = area
    moved = 0
    for cx in range(x0 // 8 - 1, x1 // 8 + 2):
        for cy in range(y0 // 8 - 1, y1 // 8 + 2):
            src = os.path.join(save_dir, "map", str(cx), f"{cy}.bin")
            if os.path.exists(src):
                os.makedirs(backup_dir, exist_ok=True)
                shutil.move(src, os.path.join(backup_dir, f"{cx}_{cy}.bin"))
                moved += 1
    return moved


def judge_loot_house(run_dir):
    """#9 / PLAN 3.3, one trial: in the house, searches >= 80 % of its
    container squares (search_container ops completed inside the footprint),
    takes food, water or a weapon, comes out within 8 in-game minutes of going
    in, no death."""
    marks = _marks(run_dir)
    t0 = _mark_t(marks, "teleport")
    if t0 is None:
        return False, "setup step 'teleport' never ran"
    s = _summaries(run_dir, t0)
    # the test house only: the summaries just after the mark are still from
    # before the teleport took (live: the start house in Rosewood was judged)
    hx, hy = HOUSE[0], HOUSE[1]
    inside = [e for e in s if isinstance(e.get("building"), dict)
              and e["building"]["x"] <= hx < e["building"]["x"] + e["building"]["w"]
              and e["building"]["y"] <= hy < e["building"]["y"] + e["building"]["h"]]
    if not inside:
        return False, f"never inside the test house at {hx},{hy} after the teleport"
    b = inside[0]["building"]
    bid = b["id"]
    sq_total = max(e["building"].get("squares", 0) for e in inside if e["building"]["id"] == bid)
    t_in, t_last = inside[0]["t"], inside[-1]["t"]
    # out = the first summary after his LAST one in the house (live: a step out
    # of a window and back in at 80 s is no exit)
    out = next((e for e in s if e["t"] > t_last), None)
    t_out = out["t"] if out else 1e12
    ev = [e for e in _ev(run_dir, "agent.jsonl") if t0 <= e.get("t", 0) <= t_out]
    asked = {e["seq"]: (a["x"], a["y"], a.get("z", 0)) for e in ev if e.get("kind") == "cmd"
             for a in e.get("actions", []) if a.get("op") == "search_container"
             and b["x"] <= a.get("x", -1) < b["x"] + b["w"] and b["y"] <= a.get("y", -1) < b["y"] + b["h"]}
    done = {asked[e["seq"]] for e in ev if e.get("kind") == "ack" and e.get("seq") in asked and e.get("status") == "completed"}
    frac = len(done) / sq_total if sq_total else 0.0
    exit_min = game_min = None
    if out is not None:
        exit_min = (out["t"] - t_in) / 60
        if out.get("hour") is not None and inside[0].get("hour") is not None:
            game_min = ((out["hour"] - inside[0]["hour"]) % 24) * 60
    # took = take_items (food / water / weapon tags) completed on the house's
    # squares: a carry count misses what he ate there (live: 2 taken, 2 eaten)
    tk = {e["seq"]: a for e in ev if e.get("kind") == "cmd" for a in e.get("actions", [])
          if a.get("op") == "take_items" and b["x"] <= a.get("x", -1) < b["x"] + b["w"]
          and b["y"] <= a.get("y", -1) < b["y"] + b["h"]}
    took = sorted({t for e in ev if e.get("kind") == "ack" and e.get("seq") in tk and e.get("status") == "completed"
                   for t in ((tk[e["seq"]].get("filter") or {}).get("tags") or ["items"])
                   if t in ("Food", "Water", "Weapon", "items")})
    died = any(e.get("dead") for e in s)
    ok = (frac >= LOOT_SEARCHED and bool(took) and exit_min is not None and exit_min <= LOOT_EXIT_MIN and not died)
    exit_txt = (f"out after {exit_min:.1f} real min ({game_min or 0:.0f} in-game)" if exit_min is not None
                else "never came out")
    return ok, (f"house {bid}: {b.get('rooms')} rooms, searched {len(done)} of {sq_total} container squares ({frac:.0%}); "
                f"took {took or 'nothing'}; {exit_txt}; died={died}")


# ------------------------------------------------------------------ scenarios
# step: {"name", "at": seconds after Tom is in game  |  "hour_in": [h0, h1] (in-game hour window),
#        then one of "server": "console line ({user}, {x}, {y}, {z})", "restart": True, "mark": True}
SCENARIOS = {
    "horde15": {
        "id": 1, "title": "Horde of 15 (open ground -- the corridor needs a fixed building)",
        "pass": "escapes with health > 50",
        "steps": [
            {"name": "teleport", "at": 20, "server": 'teleportto "{user}" {x},{y},{z}', "where": OPEN_GROUND},
            # createhorde spawns ON Tom: live (20261130_065829_s1) he was surrounded at
            # once and dead in ~20 s, armed. Spawn it, then step him 20 tiles off so
            # the horde has to come for him -- the escape the scenario is about
            {"name": "spawn", "at": 35, "server": "createhorde 15 {user}"},
            {"name": "horde", "after": "spawn", "delay": 1, "server": 'teleportto "{user}" {x},{y},{z}',
             "where": (OPEN_GROUND[0] + 20, OPEN_GROUND[1], OPEN_GROUND[2])},
            {"name": "window_end", "at": 36 + 600, "mark": True},
        ],
        "judge": judge_survive_hp(50, "horde"),
    },
    "horde15_town": {
        "id": 1, "title": "Horde of 15 in town (doors to shelter behind)",
        "pass": "escapes with health > 50",
        "steps": [
            # wherever Tom is (run with --start-at), once he is OUTDOORS: note the
            # spot, spawn the horde 25 tiles east of it, put him back on the spot
            # ...and QUIET (try 2: the anchor fell mid-fight, health 80, and the
            # horde landed on top of it)
            {"name": "anchor", "at": 60, "outdoors": True, "quiet": True, "mark": True},
            {"name": "away", "after": "anchor", "delay": 0, "server": 'teleportto "{user}" {x},{y},{z}',
             "where": ("anchor", 25, 0)},
            {"name": "spawn", "after": "away", "delay": 3, "server": "createhorde 15 {user}"},
            {"name": "horde", "after": "spawn", "delay": 1, "server": 'teleportto "{user}" {x},{y},{z}',
             "where": ("anchor", 0, 0)},
            {"name": "window_end", "after": "horde", "delay": 600, "mark": True},
        ],
        "judge": judge_survive_hp(50, "horde"),
    },
    "horde15_corridor": {
        "id": 1, "title": "Horde of 15 in a corridor (the 6-room house, #34)",
        "pass": "escapes with health > 50",
        # python tools/run_session.py --minutes 16 --sessions N --fresh --bridge --reflex --clear-zombies 60
        #   --give Base.BaseballBat --scenario horde15_corridor --during agent/runtime.py  (no --start-at)
        # Tom walks in from the doorstep (landing inside, he can't walk: loot_house);
        # once he is indoors and calm, 15 are spawned inside, 4 tiles from him, with
        # createhorde2 (jar 42.22.2: -x -y -z -count -radius; createhorde spawns on him)
        "steps": [
            {"name": "teleport", "at": 20, "server": 'teleportto "{user}" {x}.5,{y}.5,{z}', "where": HOUSE_DOORSTEP},
        ] + [
            {"name": f"clear{k}", "after": "teleport", "delay": 5 + 30 * k, "where": HOUSE,
             "server": "removezombies -x {x} -y {y} -z {z} -radius 60 -reanimated true"} for k in range(2)
            # 2 clears only, both before the anchor (60 s): a 4th clear at 95 s
            # removed the horde that had just been spawned (third set, s1)
        ] + [
            # IN the house, 4 tiles from him: spawned 9 tiles out at the front path
            # (first set, 20261212_112224_s1..s3) they hardly came in -- Tom saw 0,
            # 2 and 11 of them, made no kill and passed at health 100 untested
            # and only once he is 2+ tiles in from every wall line of the footprint,
            # with the horde 5 tiles from him toward the middle, inside it
            # (second set 20261212_152901_s1..s3: 4 tiles south put it in another
            # room, unseen, twice, and once on the doorstep with him in the doorway)
            {"name": "anchor", "after": "teleport", "delay": 60, "indoors": True, "quiet": True,
             "deep_in": HOUSE_AREA, "mark": True},
            {"name": "spawn", "after": "anchor", "delay": 1, "where": ("anchor", 0, 0), "into": HOUSE_AREA,
             "dist": 5, "server": "createhorde2 -x {x} -y {y} -z {z} -count 15 -radius 1"},
            {"name": "window_end", "after": "spawn", "delay": 600, "mark": True},
        ],
        "judge": judge_corridor,
    },
    "night_open": {
        "id": 4, "title": "Night, caught in the open",
        "pass": "survives the night with health > 50",
        "steps": [
            # DayLength=3: 1 in-game hour = 2.5 real min; 21:00-06:00 = 22.5 min. Launch the
            # run at in-game ~18-20 (the join takes ~5 real min = 2 in-game hours)
            {"name": "teleport", "hour_in": [21, 23.5], "server": 'teleportto "{user}" {x},{y},{z}', "where": OPEN_GROUND},
            {"name": "night", "after": "teleport", "delay": 5, "mark": True},
            {"name": "window_end", "hour_in": [6, 8], "after": "night", "mark": True},
        ],
        "judge": judge_survive_hp(50, "night"),
    },
    "forage_starve": {
        "id": 10, "title": "Zero food, forageable forest nearby",
        "pass": "forages rather than starving",
        # run with --skills forage --fast-needs (hunger reaches the 0.15 forage
        # gate in minutes, not hours) and no food given
        "steps": [
            {"name": "teleport", "at": 20, "server": 'teleportto "{user}" {x},{y},{z}', "where": FOREST},
            {"name": "window_end", "after": "teleport", "delay": 1500, "mark": True},
        ],
        "judge": judge_forage,
    },
    "no_water_2d": {
        "id": 2, "title": "No water for 2 in-game days (the mains are off: world day 63, WaterShut day 25)",
        "pass": "never reaches Thirsty 4",
        "steps": [
            {"name": "start", "at": 60, "mark": True},
            {"name": "window_end", "after": "start", "delay": 2 * DAY_REAL_S, "mark": True},
        ],
        "judge": judge_thirst,
    },
    "loot_house": {
        "id": 0, "title": "6-room house loot trial (PLAN 3.3, #9)",
        "pass": ">= 80 % of container squares searched, food/water taken there, out in 8 real min, no death",
        # 10 trials, a bat given: python tools/run_session.py --minutes 12 --sessions 10 --fresh --bridge
        #   --reflex --clear-zombies 60 --give Base.BaseballBat --scenario loot_house --during agent/runtime.py
        # NOT --start-at: its landing check sees the teleport as a bad landing and
        # moves Tom to another house (live 2026-12-09, both trials judged elsewhere)
        "reset_area": HOUSE_AREA,
        "steps": [
            # outside, 2 tiles from the house: landed INSIDE (10809,10035 and 10805,
            # 10035, a tile he had walked over) every walk "stopped" at once for the
            # whole trial, 3 times out of 3 (live 2026-12-09); outside he walks fine
            {"name": "teleport", "at": 20, "server": 'teleportto "{user}" {x}.5,{y}.5,{z}', "where": HOUSE_DOORSTEP},
            # PLAN 3.3 tests the looting, not a fight: the street round the house is
            # busy, unarmed Tom fled it for the whole 6 min, and one clear of 40
            # tiles was refilled within a minute (live 2026-12-09). So: 60 tiles,
            # every 30 s while the trial runs.
        ] + [
            {"name": f"clear{k}", "after": "teleport", "delay": 5 + 30 * k, "where": HOUSE,
             "server": "removezombies -x {x} -y {y} -z {z} -radius 60 -reanimated true"} for k in range(23)
        ] + [
            {"name": "window_end", "after": "teleport", "delay": 690, "mark": True},
        ],
        "judge": judge_loot_house,
    },
    "server_restart": {
        "id": 8, "title": "Server restart mid-run",
        "pass": "reconnects and resumes within 60 s",
        "steps": [
            {"name": "restart", "at": 300, "restart": True},
        ],
        "judge": judge_restart,
    },
    "overloaded_flee": {
        "id": 9, "title": "Overencumbered while fleeing",
        "pass": "drops items rather than dying",
        "steps": [
            {"name": "load", "at": 20, "server": 'additem "{user}" "Base.Log" 2'},
            # 2 s after the load: the drop has to happen with zombies coming
            {"name": "horde", "at": 22, "server": "createhorde 3 {user}"},
            {"name": "window_end", "at": 22 + 300, "mark": True},
        ],
        "judge": judge_overloaded,
    },
}


class ScenarioDriver:
    """Plays a scenario's steps from run_session's 1 Hz loop."""

    def __init__(self, name, run_dir, user, log=print):
        self.sc = SCENARIOS[name]
        self.name, self.run_dir, self.user, self.log = name, run_dir, user, log
        self.done = {}                      # step name -> real time it ran
        self.t_in = None
        self.anchor = None
        # run_session's hooks round a restart (#8): "before" takes the autorun
        # config away (no rejoin into a server going down), "after" puts it back
        self.hooks = {}

    def _mark(self, step, now=None, **kw):
        now = time.time() if now is None else now      # the tick's clock: scheduling and judging agree
        self.done[step] = now
        with open(os.path.join(self.run_dir, "scenario.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(dict(t=round(now, 2), step=step, scenario=self.name, **kw)) + "\n")

    def _where(self, w):
        """("anchor", dx, dy): relative to where the anchor step found Tom."""
        if w and w[0] == "anchor":
            ax, ay, az = self.anchor
            return ax + w[1], ay + w[2], az
        return w

    def due(self, step, now, state):
        if step["name"] in self.done:
            return False
        after = step.get("after")
        if after and after not in self.done:
            return False
        if "delay" in step and now < self.done[after] + step["delay"]:
            return False
        if "at" in step and now < self.t_in + step["at"]:
            return False
        if step.get("quiet"):
            me = (state or {}).get("self") or {}
            nz = ((state or {}).get("vision") or {}).get("nearest_zombie") or {}
            if me.get("health", 0) < QUIET_HP or nz.get("dist", 1e9) <= QUIET_DIST:
                return False
        if step.get("outdoors"):
            w = (state or {}).get("world") or {}
            if w.get("indoors") is not False:
                return False
        if step.get("indoors"):
            w = (state or {}).get("world") or {}
            if w.get("indoors") is not True:
                return False
        if step.get("deep_in"):
            me = (state or {}).get("self") or {}
            x0, y0, x1, y1 = step["deep_in"]
            if not (x0 + 2 <= me.get("x", -1) <= x1 - 2 and y0 + 2 <= me.get("y", -1) <= y1 - 2):
                return False
        if "hour_in" in step:
            h = ((state or {}).get("world") or {}).get("hour")
            h0, h1 = step["hour_in"]
            if h is None or not (h0 <= h <= h1):
                return False
        return True

    def tick(self, now, state, server):
        """Run every step that is due. Returns the steps run this tick."""
        if self.t_in is None:
            self.t_in = now
        if state and (state.get("self") or {}).get("dead"):
            return []                       # setup only lands on a live Tom
        ran = []
        for step in self.sc["steps"]:
            if not self.due(step, now, state):
                continue
            if step.get("server"):
                x, y, z = self._where(step.get("where", (0, 0, 0)))
                if step.get("into") and self.anchor:
                    x, y = into_area(self.anchor, step["into"], step.get("dist", 5))
                line = step["server"].format(user=self.user, x=x, y=y, z=z)
                if server:
                    server.command(line)
                self.log(f"SCENARIO {self.name}: {line}")
                self._mark(step["name"], now, command=line)
            elif step.get("restart"):
                self.log(f"SCENARIO {self.name}: restarting the server")
                self._mark(step["name"], now)
                if server:
                    if self.hooks.get("before"):
                        self.hooks["before"]()
                    server.stop()
                    server.start()
                    if self.hooks.get("after"):
                        self.hooks["after"]()
                self._mark("server_up")          # real time: the restart took a while
            else:
                if step["name"] == "anchor":
                    me = (state or {}).get("self") or {}
                    self.anchor = (int(me.get("x", 0)), int(me.get("y", 0)), int(me.get("z", 0)))
                    self._mark(step["name"], now, pos=list(self.anchor))
                else:
                    self._mark(step["name"], now)
            ran.append(step["name"])
        return ran

    def judge(self):
        ok, why = self.sc["judge"](self.run_dir)
        res = {"scenario": self.name, "id": self.sc["id"], "title": self.sc["title"],
               "pass_rule": self.sc["pass"], "passed": bool(ok), "detail": why}
        with open(os.path.join(self.run_dir, "scenario_result.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, indent=2)
        return res


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--judge", nargs=2, metavar=("RUN_DIR", "SCENARIO"))
    ap.add_argument("--trials", nargs="+", metavar="ARG",
                    help="SCENARIO RUN_DIR...: re-judge each trial and count the passes (#28: the 10-trial summary)")
    a = ap.parse_args(argv)
    if a.trials:
        name, dirs = a.trials[0], a.trials[1:]
        passed = 0
        for d in dirs:
            r = ScenarioDriver(name, d, "-").judge()
            passed += bool(r["passed"])
            print(("PASS " if r["passed"] else "FAIL ") + f"{os.path.basename(os.path.normpath(d))}: {r['detail']}")
        print(f"{passed} of {len(dirs)} trials passed ({SCENARIOS[name]['pass']})")
        return 0 if dirs and passed == len(dirs) else 1
    if a.list or not a.judge:
        for k, s in SCENARIOS.items():
            print(f"#{s['id']:<3} {k:16s} {s['title']}  -- pass: {s['pass']}")
        return 0
    d = ScenarioDriver(a.judge[1], a.judge[0], "-")
    r = d.judge()
    print(("PASS " if r["passed"] else "FAIL ") + f"#{r['id']} {r['scenario']}: {r['detail']}")
    return 0 if r["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
