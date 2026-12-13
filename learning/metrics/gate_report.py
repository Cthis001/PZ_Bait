"""
Gates 15-17 across runs (SCORING_TEMPLATE v3 Part 5 mitigation: stuck_fraction,
longest stuck episode and goal-switch rate visible for EVERY run, so drift
toward a threshold shows even though the gates are pass/fail).

PLAN 3.4b: each run also gets its survival verdict (learning/metrics/survival.py):
in-game days survived by the first life, deaths, and D6 (<= 1 death per 30 real
minutes, spawn deaths excluded). PLAN 3.4c: the closing summary says "survived
>= 3 in-game days in k of N" with gates 15-17 and D6 counts, and D6 rolled over
the last 10 runs (PLAN D6 is a rolling 10-run rate).

    python learning/metrics/gate_report.py [runs_dir] [--last N]
"""
from __future__ import annotations

import argparse
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stuck as ST  # noqa: E402
import survival as SV  # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def rows(runs_dir, last=None):
    dirs = sorted(d for d in glob.glob(os.path.join(runs_dir, "*_s*")) if os.path.exists(os.path.join(d, "agent.jsonl")))
    if last:
        dirs = dirs[-last:]
    out = []
    for d in dirs:
        ev = ST.load(d)
        m = ST.compute(ev)
        if "error" not in m:
            out.append((os.path.basename(d), m, SV.compute(ev)))
    return out


def summary(rs):
    """3.4c: counts over the runs, each from its per-run verdict."""
    n = len(rs)
    last = rs[-10:]
    mins = sum(s["real_min"] for _, _, s in last)
    counted = sum(s["deaths"] - s["spawn_deaths"] for _, _, s in last)
    rolling = counted / (mins / 30.0) if mins > 0 else 0.0
    return {"n": n,
            "m3_k": sum(1 for _, _, s in rs if s["m3_days_ok"]),
            "d6_k": sum(1 for _, _, s in rs if s["d6_ok"]),
            "g15_k": sum(1 for _, m, _ in rs if m["gate15_stuck_fraction"]),
            "g16_k": sum(1 for _, m, _ in rs if m["gate16_single_episode"]),
            "g17_k": sum(1 for _, m, _ in rs if m["gate17_goal_thrash"]),
            "d6_rolling_runs": len(last),
            "d6_rolling_per_30_min": round(rolling, 2),
            "d6_rolling_ok": rolling <= SV.D6_PER_30_MIN}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("runs_dir", nargs="?", default=os.path.join(HERE, "learning", "runs"))
    ap.add_argument("--last", type=int, default=None)
    a = ap.parse_args(argv)
    rs = rows(a.runs_dir, a.last)
    print(f"{'run':22s} {'live min':>8s} {'stuck%':>7s} {'#15':>4s} {'longest s':>9s} {'game min':>8s} {'#16':>4s} {'sw/h':>6s} {'#17':>4s} {'apm':>4s}"
          f" {'days':>5s} {'M3':>4s} {'deaths':>6s} {'spawn':>5s} {'d/30m':>5s} {'D6':>4s}")
    for name, m, s in rs:
        days = "?" if s["days_survived"] is None else f"{s['days_survived']:.2f}"
        print(f"{name:22s} {m['live_s'] / 60:8.1f} {m['stuck_fraction'] * 100:7.2f} {'ok' if m['gate15_stuck_fraction'] else 'FAIL':>4s} "
              f"{m['longest_stuck_s']:9.1f} {m['longest_stuck_game_min']:8.1f} {'ok' if m['gate16_single_episode'] else 'FAIL':>4s} "
              f"{m['switches_per_game_h_worst_3h']:6.2f} {'ok' if m['gate17_goal_thrash'] else 'FAIL':>4s} {m['apm_max']:4d}"
              f" {days:>5s} {'ok' if s['m3_days_ok'] else '-':>4s} {s['deaths']:6d} {s['spawn_deaths']:5d}"
              f" {s['deaths_per_30_min']:5.2f} {'ok' if s['d6_ok'] else 'FAIL':>4s}")
    print("(#16: longest episode <= 300 real s since 2026-11-30; days: the first life's in-game days in the run;"
          f" spawn: deaths within {SV.SPAWN_DEATH_S} s of the life's start, not counted for D6)")
    if rs:
        sm = summary(rs)
        n = sm["n"]
        print(f"\nsurvived >= {SV.M3_DAYS:g} in-game days in {sm['m3_k']} of {n} (M3: at least 8 of 10)")
        print(f"#15 passes {sm['g15_k']}/{n} runs (panel rule: at least 19 of 20); #16 {sm['g16_k']}/{n}; #17 {sm['g17_k']}/{n}")
        print(f"D6 passes {sm['d6_k']}/{n} runs; rolling over the last {sm['d6_rolling_runs']}: "
              f"{sm['d6_rolling_per_30_min']:.2f} deaths per 30 min -> {'ok' if sm['d6_rolling_ok'] else 'FAIL'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
