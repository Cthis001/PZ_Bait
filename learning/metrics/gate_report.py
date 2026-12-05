"""
Gates 15-17 across runs (SCORING_TEMPLATE v3 Part 5 mitigation: stuck_fraction,
longest stuck episode and goal-switch rate visible for EVERY run, so drift
toward a threshold shows even though the gates are pass/fail).

    python learning/metrics/gate_report.py [runs_dir] [--last N]
"""
from __future__ import annotations

import argparse
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stuck as ST  # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def rows(runs_dir, last=None):
    dirs = sorted(d for d in glob.glob(os.path.join(runs_dir, "*_s*")) if os.path.exists(os.path.join(d, "agent.jsonl")))
    if last:
        dirs = dirs[-last:]
    out = []
    for d in dirs:
        m = ST.compute(ST.load(d))
        if "error" not in m:
            out.append((os.path.basename(d), m))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("runs_dir", nargs="?", default=os.path.join(HERE, "learning", "runs"))
    ap.add_argument("--last", type=int, default=None)
    a = ap.parse_args(argv)
    rs = rows(a.runs_dir, a.last)
    print(f"{'run':22s} {'live min':>8s} {'stuck%':>7s} {'#15':>4s} {'longest s':>9s} {'game min':>8s} {'#16':>4s} {'sw/h':>6s} {'#17':>4s} {'apm':>4s}")
    for name, m in rs:
        print(f"{name:22s} {m['live_s'] / 60:8.1f} {m['stuck_fraction'] * 100:7.2f} {'ok' if m['gate15_stuck_fraction'] else 'FAIL':>4s} "
              f"{m['longest_stuck_s']:9.1f} {m['longest_stuck_game_min']:8.1f} {'ok' if m['gate16_single_episode'] else 'FAIL':>4s} "
              f"{m['switches_per_game_h_worst_3h']:6.2f} {'ok' if m['gate17_goal_thrash'] else 'FAIL':>4s} {m['apm_max']:4d}")
    print("(#16: longest episode <= 300 real s since 2026-11-30)")
    if rs:
        n15 = sum(1 for _, m in rs if m["gate15_stuck_fraction"])
        print(f"\n#15 passes {n15}/{len(rs)} runs (panel rule: at least 19 of 20)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
