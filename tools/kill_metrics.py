"""
kill_metrics.py <run_dir> [<run_dir> ...] -- KILL LOOP pass measurements per sprint.

The five (user, 2026-12-03: "Use the same five solid tests as a minimum pass
measurement"):
  kills         kill events (getZombieKills went up)
  swings/kill   real swings (completed shoves / stomps / attacks, not the blow that
                only finds target_dead) per kill
  deaths        deaths in the sprint
  stomp_dmg     mean damage of a stomp / ground hit that landed (hits >= 1)
  shoves/kd     shoves (or swings at a standing one) per knockdown

And what explains an outlier: endurance at blows, time on targets never in reach,
the most zombies standing on Tom, spawns that landed in contact, and each death's
last 20 s.
"""
from __future__ import annotations

import collections
import json
import os
import statistics as st
import sys


def metrics(run_dir: str) -> dict:
    rows = [json.loads(l) for l in open(os.path.join(run_dir, "agent.jsonl"), encoding="utf-8")]
    t0 = rows[0]["t"]
    ends = [r for r in rows if r.get("kind") == "reflex_end" and r.get("act") in ("shove", "stomp", "attack")]
    real = [r for r in ends if r.get("status") == "completed" and r.get("reason") != "target_dead"]
    kills = sum(int(r.get("n", 1)) for r in rows if r.get("kind") == "reflex" and r.get("act") == "kill")
    landed = [r["zhp0"] - r["zhp1"] for r in real if r["act"] == "stomp" and (r.get("hits") or 0) >= 1
              and r.get("zhp0") is not None and r.get("zhp1") is not None]
    sh, kd = 0, []
    for r in ends:
        if r["act"] in ("shove", "attack") and r.get("status") == "completed" and not r.get("zprone0"):
            sh += 1
        if r["act"] == "stomp" and r.get("zprone0") and sh:
            kd.append(sh)
            sh = 0
    dead_t = sorted({round(r["t"]) for r in rows if r.get("kind") == "summary" and r.get("dead")})
    deaths = []
    for t in dead_t:
        if deaths and t - deaths[-1]["t"] < 60:
            continue
        last = [r for r in rows if t - 20 < r["t"] <= t and r.get("kind") == "reflex"]
        surr = max([r.get("surr", 0) for r in last if r.get("act") == "surrounded"] or [0])
        near = max([r.get("near", 0) or 0 for r in last] or [0])
        whys = collections.Counter(f"{r.get('act')}:{r.get('why')}" for r in last if r.get("why"))
        deaths.append({"t": t, "min": round((t - t0) / 60, 1), "surr": surr, "near": near,
                       "whys": dict(whys.most_common(4))})
    unreach = sum(r.get("dur_ms", 0) for r in ends if r.get("reason") == "target_never_in_reach") / 1000
    en = collections.Counter(r.get("en") for r in ends if r.get("en") is not None)
    stand_max = max([r.get("standClose", 0) or 0 for r in rows
                     if r.get("kind") == "reflex" and r.get("act") == "surrounded"] or [0])
    mins = (rows[-1]["t"] - t0) / 60
    return {
        "run": os.path.basename(run_dir), "min": round(mins, 1),
        "kills": kills, "swings": len(real),
        "swings_per_kill": round(len(real) / kills, 1) if kills else None,
        "deaths": len(deaths),
        "stomp_dmg": round(st.mean(landed), 2) if landed else None,
        "shoves_per_kd": round(st.mean(kd), 1) if kd else None,
        "endur0_pct": round(100 * en.get(0.0, 0) / max(1, sum(en.values()))),
        "unreach_s": round(unreach), "stand_max": stand_max, "death_detail": deaths,
    }


if __name__ == "__main__":
    out = [metrics(d) for d in sys.argv[1:]]
    keys = ["run", "min", "kills", "swings", "swings_per_kill", "deaths", "stomp_dmg", "shoves_per_kd",
            "endur0_pct", "unreach_s", "stand_max"]
    print("  ".join(f"{k:>15}" if k == "run" else f"{k[:10]:>10}" for k in keys))
    for m in out:
        print("  ".join(f"{str(m[k]):>15}" if k == "run" else f"{str(m[k]):>10}" for k in keys))
        for d in m["death_detail"]:
            print(f"      death at {d['min']} min: surrounded {d['surr']}, near {d['near']}, {d['whys']}")
