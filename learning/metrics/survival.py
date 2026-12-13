"""
Per-run survival verdict for M3 (PLAN 3.4b): in-game days survived and the
death rate against D6, from a run's agent.jsonl summaries (one every ~10 s).

    python learning/metrics/survival.py RUN_DIR

Lives: a life ends at a dead summary, or -- soak 5 (20261130_171742_s1), the
auto-respawn quicker than the log -- where Tom jumps RESPAWN_JUMP+ tiles between
two alive summaries with no dead summary between (a respawn lands on a spawn
point far off). age_h is the world's clock, not the character's: it does not
reset at a respawn (2026-12-13, checked on 60 runs), so it cannot mark a life.
A harness teleport (--start-at) also jumps, but only at a life's start, before
the agent's first summary of that life, or just after a respawn; a jump within
JUMP_AFTER_START_S of the life's first summary is taken as that teleport.

Days survived: the FIRST life's span in this run (age_h at its last alive
summary minus age_h at its first), / 24. A spawn death (below) is skipped: the
life after it is the first. The run starts Tom at its panel point;
a later life starts somewhere else after a death, so it does not count for the
"survives >= 3 in-game days" verdict. A character carried over from an earlier
session counts only its time in this run.

D6: deaths per 30 real minutes <= 1, spawn deaths excluded. A spawn death is
one within SPAWN_DEATH_S real seconds of its life's first alive summary: no
time to act (PLAN D6 "instant-aware spawn deaths").
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stuck as ST  # noqa: E402

SPAWN_DEATH_S = 60        # a death this soon after the life started is a spawn death
RESPAWN_JUMP = 100        # tiles between two alive summaries: a respawn (run_session LIFE_JUMP)
JUMP_AFTER_START_S = 90   # a jump this soon after a life's first summary is the start teleport
D6_PER_30_MIN = 1.0       # PLAN D6: at most 1 death per 30 real minutes
M3_DAYS = 3.0             # PLAN M3: survives >= 3 in-game days


def lives(ev):
    """[{t0, t1, age0, age1, died}] in order. t0/t1 real time of the life's
    first and last alive summary; age0/age1 its age_h there (None if not logged)."""
    summ = sorted((e for e in ev if isinstance(e, dict) and e.get("kind") == "summary" and "t" in e),
                  key=lambda e: e["t"])
    out, cur = [], None
    for e in summ:
        if e.get("dead"):
            if cur is not None:
                cur["died"] = True
                out.append(cur)
                cur = None
            continue
        age = e.get("age_h")
        xy = (e["x"], e["y"]) if e.get("x") is not None and e.get("y") is not None else None
        if (cur is not None and xy and cur["xy"] and e["t"] - cur["t0"] > JUMP_AFTER_START_S
                and ((xy[0] - cur["xy"][0]) ** 2 + (xy[1] - cur["xy"][1]) ** 2) ** 0.5 >= RESPAWN_JUMP):
            cur["died"] = True                   # a respawn with no dead summary read
            out.append(cur)
            cur = None
        if cur is None:
            cur = {"t0": e["t"], "t1": e["t"], "age0": age, "age1": age, "died": False, "xy": xy}
        else:
            cur["t1"] = e["t"]
            if xy:
                cur["xy"] = xy
            if age is not None:
                if cur["age0"] is None:
                    cur["age0"] = age
                cur["age1"] = age
    if cur is not None:
        out.append(cur)
    return out


def compute(ev):
    ev = [e for e in ev if isinstance(e, dict) and "t" in e and "kind" in e]
    if not ev:
        return {"error": "empty log"}
    t_start = min(e["t"] for e in ev)
    t_end = max(e["t"] for e in ev)
    ls = lives(ev)
    real_min = (t_end - t_start) / 60.0
    deaths = [l for l in ls if l["died"]]
    spawn = [l for l in deaths if l["t1"] - l["t0"] <= SPAWN_DEATH_S]
    counted = len(deaths) - len(spawn)
    rate = counted / (real_min / 30.0) if real_min > 0 else 0.0
    spawn_ids = {id(l) for l in spawn}
    first = next((l for l in ls if id(l) not in spawn_ids), None)
    days = None
    if first and first["age0"] is not None and first["age1"] is not None:
        days = max(0.0, first["age1"] - first["age0"]) / 24.0
    return {
        "real_min": round(real_min, 1),
        "lives": len(ls),
        "deaths": len(deaths),
        "spawn_deaths": len(spawn),
        "deaths_per_30_min": round(rate, 2),
        "d6_ok": rate <= D6_PER_30_MIN,
        "days_survived": None if days is None else round(days, 2),
        "first_life_died": bool(first and first["died"]),
        "m3_days_ok": days is not None and days >= M3_DAYS,
    }


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(__doc__)
        return 2
    import json
    print(json.dumps(compute(ST.load(argv[0])), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
