"""
Anti-stuck run metrics (PLAN 4.1; SCORING_TEMPLATE v3 Part 5, gates 15-17).

    python learning/metrics/stuck.py <run_dir> [--json]

Computed from the agent's run log (<run_dir>/agent.jsonl) and nothing else,
so a run replays offline into identical numbers.

Definitions (SCORING_TEMPLATE v3, Part 5):

  stuck_fraction  fraction of the run where Tom completed NO action for > 60 s
                  while nothing blocked him. A moment t is stuck when no
                  completion arrives in (t, t + 60 s]: a gap of G seconds
                  between completions contributes G - 60.
  completion      an agent command acked "completed", a T0 reflex action that
                  ended "completed", a routine that ended ok. (Tom acting on
                  his own reflexes is Tom acting.)
  excluded        time Tom is dead or not yet in the world, and time an
                  intentional long action is in flight (idle / craft / build,
                  "waiting out a horde" = a flee or flee_area goal in progress).
                  Excluded time is neither stuck nor counted in the run length.

  #15  stuck_fraction <= 0.05
  #16  longest stuck episode <= 5 REAL minutes (300 s) -- revised 2026-11-30, see below
  #17  goal switches <= 12 per in-game hour over any 3-hour in-game window

In-game time comes from the world clock the agent logs ("age_h" in summary
events); without it, DayLength=3 (1 in-game day = 1 real hour) is assumed.

GATE 16 REVISION (user, 2026-11-30): at DayLength=3 one in-game minute is
2.5 real seconds, so the template's "5 in-game minutes" was 12.5 real seconds
-- shorter than the 60 s an episode needs before it counts at all, so ANY
stuck episode failed #16. The gate is now measured in REAL time: no single
stuck episode over 5 real minutes. The in-game length is still reported.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

STUCK_AFTER_S = 60.0
GATE_STUCK_FRACTION = 0.05
GATE_EPISODE_REAL_S = 300.0                 # gate 16, real seconds (revised 2026-11-30)
GATE_SWITCHES_PER_GAME_H = 12.0
SWITCH_WINDOW_GAME_H = 3.0
GAME_H_PER_REAL_S = 24.0 / 3600.0          # DayLength=3: 1 in-game day = 1 real hour
EXCLUDED_OPS = {"idle", "craft", "build"}
EXCLUDED_GOALS = {"flee_area"}
EXCLUDED_REFLEX = {"flee"}
SWINGS = {"attack", "shove", "stomp"}
APM_MAX = 60                               # PLAN 3.8


def load(run_dir_or_file):
    p = run_dir_or_file
    if os.path.isdir(p):
        p = os.path.join(p, "agent.jsonl")
    ev = []
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    ev.append(json.loads(line))
                except ValueError:
                    continue                   # a torn last line from a killed run
    return ev


def _intervals_union(iv):
    iv = sorted((a, b) for a, b in iv if b > a)
    out = []
    for a, b in iv:
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def _subtract(a0, a1, holes):
    """Pieces of [a0, a1] not covered by the (sorted, disjoint) holes."""
    out, cur = [], a0
    for h0, h1 in holes:
        if h1 <= cur or h0 >= a1:
            continue
        if h0 > cur:
            out.append((cur, min(h0, a1)))
        cur = max(cur, h1)
        if cur >= a1:
            break
    if cur < a1:
        out.append((cur, a1))
    return out


def _clock(ev):
    """(real t, in-game hours) samples, for converting spans to in-game time."""
    pts = [(e["t"], e["age_h"]) for e in ev if e.get("kind") == "summary" and isinstance(e.get("age_h"), (int, float))]
    return pts


def _game_h(pts, t0, t1):
    """In-game hours elapsed between real times t0 and t1."""
    if len(pts) >= 2:
        def at(t):
            if t <= pts[0][0]:
                return pts[0][1] + (t - pts[0][0]) * GAME_H_PER_REAL_S
            for (ta, ha), (tb, hb) in zip(pts, pts[1:]):
                if ta <= t <= tb:
                    return ha + (hb - ha) * (t - ta) / (tb - ta) if tb > ta else ha
            return pts[-1][1] + (t - pts[-1][0]) * GAME_H_PER_REAL_S
        return max(0.0, at(t1) - at(t0))
    return max(0.0, (t1 - t0) * GAME_H_PER_REAL_S)


def compute(ev):
    ev = [e for e in ev if isinstance(e, dict) and "t" in e and "kind" in e]
    if not ev:
        return {"error": "empty log"}
    ev.sort(key=lambda e: e["t"])
    t_start, t_end = ev[0]["t"], ev[-1]["t"]

    # ---- live window: from the first summary that is alive to the end
    summ = [e for e in ev if e["kind"] == "summary"]
    if summ:
        t_start = max(t_start, next((e["t"] for e in summ if not e.get("dead")), summ[0]["t"]))
    excluded = []
    # dead spans (summary every ~10 s: dead from the first dead summary to the next alive one)
    dead_since = None
    for e in summ:
        if e.get("dead") and dead_since is None:
            dead_since = e["t"]
        elif not e.get("dead") and dead_since is not None:
            excluded.append((dead_since, e["t"]))
            dead_since = None
    if dead_since is not None:
        excluded.append((dead_since, t_end))

    # in-flight intentional actions: excluded ops (cmd -> its terminal ack),
    # flee reflexes (reflex -> reflex_end), flee_area goals (goal -> next goal)
    # A command never acked ends at the next command: a new command replaces the
    # one in flight. 3.4d baseline (20261213_015120_s1): one unacked command in
    # the first minute was excluded to the end of the run, so 98 % of the run was
    # never checked for stuck time ("live min 3.8" of 105).
    open_cmd = {}
    for e in ev:
        if e["kind"] == "cmd":
            for s, t0 in open_cmd.items():
                excluded.append((t0, e["t"]))
            open_cmd = {}
        if e["kind"] == "cmd" and any(a.get("op") in EXCLUDED_OPS for a in e.get("actions", [])):
            open_cmd[e.get("seq")] = e["t"]
        elif e["kind"] in ("ack", "cmd_timeout") and e.get("seq") in open_cmd:
            excluded.append((open_cmd.pop(e.get("seq")), e["t"]))
    for t in open_cmd.values():
        excluded.append((t, t_end))
    flee_t = None
    for e in ev:
        if e["kind"] == "reflex" and e.get("act") in EXCLUDED_REFLEX and flee_t is None:
            flee_t = e["t"]
        elif e["kind"] == "reflex_end" and e.get("act") in EXCLUDED_REFLEX and flee_t is not None:
            excluded.append((flee_t, e["t"]))
            flee_t = None
    goal_t, goal = None, None
    for e in ev:
        if e["kind"] == "goal":
            if goal in EXCLUDED_GOALS and goal_t is not None:
                excluded.append((goal_t, e["t"]))
            goal, goal_t = e.get("goal"), e["t"]
    if goal in EXCLUDED_GOALS and goal_t is not None:
        excluded.append((goal_t, t_end))
    holes = _intervals_union(excluded)

    # ---- completions
    # a SWING only counts when it connected (hits >= 1) or killed: 3230
    # "completed" swings at one zombie (soak 4) were 57 minutes of doing nothing.
    # Logs from before hit counts (hits absent) count every completed swing.
    comp = [t_start]
    for e in ev:
        k = e["kind"]
        if k == "reflex_end" and e.get("status") == "completed" and e.get("act") in SWINGS:
            h = e.get("hits")
            if h is not None and h < 1 and e.get("reason") != "target_dead":
                continue
            comp.append(e["t"])
        elif (k == "ack" and e.get("status") == "completed") \
                or (k == "reflex_end" and e.get("status") == "completed") \
                or (k == "routine_end" and e.get("ok")):
            comp.append(e["t"])
    comp.append(t_end)
    comp = sorted(t for t in comp if t_start <= t <= t_end)

    # ---- stuck spans: (c_prev, c_next - 60] for gaps > 60, minus excluded time
    stuck = []
    for a, b in zip(comp, comp[1:]):
        if b - a > STUCK_AFTER_S:
            stuck.extend(_subtract(a, b - STUCK_AFTER_S, holes))
    stuck = _intervals_union(stuck)
    live_s = sum(b - a for a, b in _subtract(t_start, t_end, holes))
    stuck_s = sum(b - a for a, b in stuck)
    pts = _clock(ev)
    episodes = sorted(((b - a, _game_h(pts, a, b) * 60.0, a) for a, b in stuck), reverse=True)
    longest = episodes[0] if episodes else (0.0, 0.0, None)

    # ---- goal switches per in-game hour, worst 3-hour in-game window
    sw = [e["t"] for e in ev if e["kind"] == "goal" and e.get("prev") is not None]
    run_game_h = _game_h(pts, t_start, t_end)
    win_h = min(SWITCH_WINDOW_GAME_H, run_game_h) if run_game_h > 0 else 0.0
    worst = 0.0
    if win_h > 0 and sw:
        for i, t0 in enumerate(sw):
            n = sum(1 for t in sw[i:] if _game_h(pts, t0, t) <= win_h)
            worst = max(worst, n / win_h)

    # PLAN 3.8 safety governor: agent commands per minute (APM <= 60), worst
    # 60 s window -- T0 reflex actions are in-game reactions, not "APM"
    ct = sorted(e["t"] for e in ev if e["kind"] == "cmd")
    apm, j = 0, 0
    for i, t in enumerate(ct):
        while ct[j] < t - 60:
            j += 1
        apm = max(apm, i - j + 1)

    frac = stuck_s / live_s if live_s > 0 else 0.0
    return {
        "apm_max": apm,
        "apm_ok": apm <= APM_MAX,
        "live_s": round(live_s, 1),
        "run_game_h": round(run_game_h, 2),
        "stuck_s": round(stuck_s, 1),
        "stuck_fraction": round(frac, 4),
        "stuck_episodes": len(episodes),
        "longest_stuck_s": round(longest[0], 1),
        "longest_stuck_game_min": round(longest[1], 1),
        "longest_stuck_at_min": round((longest[2] - ev[0]["t"]) / 60.0, 1) if longest[2] else None,
        "goal_switches": len(sw),
        "switches_per_game_h_worst_3h": round(worst, 2),
        "gate15_stuck_fraction": frac <= GATE_STUCK_FRACTION,
        "gate16_single_episode": longest[0] <= GATE_EPISODE_REAL_S,
        "gate17_goal_thrash": worst <= GATE_SWITCHES_PER_GAME_H,
        "clock": "world age_h" if len(pts) >= 2 else "assumed DayLength=3",
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    m = compute(load(a.run_dir))
    if a.json:
        print(json.dumps(m, indent=2))
    else:
        for k, v in m.items():
            print(f"{k:32s} {v}")


if __name__ == "__main__":
    sys.exit(main())
