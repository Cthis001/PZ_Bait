"""Tests for learning/metrics/stuck.py (PLAN 4.1, gates 15-17).  python learning/metrics/test_stuck.py"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stuck as ST  # noqa: E402

FAILS = []


def check(name, ok, info=""):
    print(f"  [{'ok  ' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {info}"))
    if not ok:
        FAILS.append(name)


T0 = 1_000_000.0


def summ(t, dead=False, age_h=None):
    e = {"t": T0 + t, "kind": "summary", "hp": 0 if dead else 100, "dead": dead}
    if age_h is not None:
        e["age_h"] = age_h
    return e


def ack(t, status="completed"):
    return {"t": T0 + t, "kind": "ack", "status": status, "seq": int(t)}


def base(n=600, every=10):
    return [summ(t) for t in range(0, n + 1, 10)] + [ack(t) for t in range(5, n, every)]


# 1. steady completions -> nothing stuck
m = ST.compute(base())
check("completions every 10 s -> stuck_fraction 0, all gates pass",
      m["stuck_fraction"] == 0 and m["gate15_stuck_fraction"] and m["gate16_single_episode"] and m["gate17_goal_thrash"], str(m))

# 2. one 160 s gap -> 100 s stuck (the moment t is stuck when nothing completes in (t, t+60])
ev = [summ(t) for t in range(0, 601, 10)] + [ack(t) for t in range(5, 600, 10) if not 200 < t < 360]
m = ST.compute(ev)
check("a 170 s gap (acks at 195 s and 365 s) -> 110 s stuck (gap - 60)", abs(m["stuck_s"] - 110) < 0.5, str(m))
check("...one episode, longest 110 s = 44 in-game minutes (DayLength=3)",
      m["stuck_episodes"] == 1 and abs(m["longest_stuck_game_min"] - 44) < 0.5, str(m))
check("...which PASSES gate 16 now (110 s < 5 real minutes; revised from 5 in-game minutes = 12.5 s)",
      m["gate16_single_episode"] is True)
check("...fraction = 100 / run length", abs(m["stuck_fraction"] - 110 / m["live_s"]) < 1e-3, str(m))

# 3. a gap while dead is not stuck
ev = [summ(t, dead=(200 <= t < 400)) for t in range(0, 601, 10)] + [ack(t) for t in range(5, 600, 10) if not 200 < t < 400]
m = ST.compute(ev)
check("no completions while DEAD -> only the 5 s before death is stuck; dead time not in the run length",
      m["stuck_s"] <= 5.5 and m["live_s"] < 450, str(m))

# 4. excluded intentional actions: a flee, an idle command, a flee_area goal
gap = [summ(t) for t in range(0, 601, 10)] + [ack(t) for t in range(5, 600, 10) if not 200 < t < 360]
ev = gap + [{"t": T0 + 201, "kind": "reflex", "act": "flee"}, {"t": T0 + 359, "kind": "reflex_end", "act": "flee", "status": "completed"}]
check("a long flee (waiting out a horde) -> not stuck (only the 6 s before it began)", ST.compute(ev)["stuck_s"] <= 6.5, str(ST.compute(ev)))
ev = gap + [{"t": T0 + 201, "kind": "cmd", "seq": 999, "actions": [{"op": "idle", "seconds": 60}]},
            {"t": T0 + 359, "kind": "ack", "seq": 999, "status": "failed"}]
check("a deliberate idle in flight -> not stuck", ST.compute(ev)["stuck_s"] <= 6.5, str(ST.compute(ev)))
ev = gap + [{"t": T0 + 10, "kind": "cmd", "seq": 998, "actions": [{"op": "idle", "seconds": 60}]},
            {"t": T0 + 30, "kind": "cmd", "seq": 1000, "actions": [{"op": "walk_to", "x": 1, "y": 1}]}]
m = ST.compute(ev)
check("3.4d baseline: an idle command NEVER acked ends at the next command -> the later gap is still stuck",
      abs(m["stuck_s"] - 110) < 0.5 and m["live_s"] > 550, str(m))
ev = gap + [{"t": T0 + 201, "kind": "goal", "goal": "flee_area", "prev": "loot_building"},
            {"t": T0 + 359, "kind": "goal", "goal": "loot_building", "prev": "flee_area"}]
check("a flee_area goal in progress -> not stuck", ST.compute(ev)["stuck_s"] <= 6.5, str(ST.compute(ev)))

# 5. swings count only when they connect (soak 4: 3230 'completed' swings, 57 min of nothing)
sw = lambda t, h: {"t": T0 + t, "kind": "reflex_end", "act": "attack", "status": "completed", "hits": h}
ev = gap + [sw(t, 0) for t in range(205, 360, 2)]
check("swings that MISS (hits 0) all through the gap -> still stuck", abs(ST.compute(ev)["stuck_s"] - 110) < 0.5, str(ST.compute(ev)))
ev = gap + [sw(t, 1) for t in range(205, 360, 2)]
check("...swings that CONNECT -> not stuck", ST.compute(ev)["stuck_s"] == 0, str(ST.compute(ev)))
ev = gap + [{"t": T0 + t, "kind": "reflex_end", "act": "attack", "status": "completed"} for t in range(205, 360, 2)]
check("...old logs without hit counts: every completed swing counts", ST.compute(ev)["stuck_s"] == 0)
ev = gap + [dict(sw(300, 0), reason="target_dead")]
check("...a swing that killed counts even with hits 0", ST.compute(ev)["stuck_s"] < 110)

# 6. rejected / failed acks are not completions
ev = gap + [ack(t, "rejected") for t in range(205, 360, 5)] + [ack(t, "failed") for t in range(207, 360, 5)]
check("rejected and failed acks are not completions (the same action restarting)",
      abs(ST.compute(ev)["stuck_s"] - 110) < 0.5, str(ST.compute(ev)))

# 7. goal thrash: 40 switches in 150 s real = 1 in-game hour
ev = base(1800) + [{"t": T0 + 100 + i * 3.75, "kind": "goal", "goal": "a" if i % 2 else "b", "prev": "x"} for i in range(40)]
m = ST.compute(ev)
check("40 goal switches inside one in-game hour -> worst 3 h window > 12/h -> gate 17 fails",
      m["switches_per_game_h_worst_3h"] > 12 and m["gate17_goal_thrash"] is False, str(m))
ev = base(1800) + [{"t": T0 + 100 + i * 120, "kind": "goal", "goal": "a", "prev": "x"} for i in range(10)]
m = ST.compute(ev)
check("10 switches over 12 in-game hours -> gate 17 passes", m["gate17_goal_thrash"], str(m))
check("the first goal (prev null) is not a switch",
      ST.compute(base() + [{"t": T0 + 1, "kind": "goal", "goal": "a", "prev": None}])["goal_switches"] == 0)

# 8. the world clock is used when logged
ev = [summ(t, age_h=100 + t / 3600.0) for t in range(0, 601, 10)] + [ack(t) for t in range(5, 600, 10) if not 200 < t < 360]
m = ST.compute(ev)
check("world age_h logged (here 1 in-game h per real h) -> episode in THAT clock: 110 s = 1.8 in-game min",
      m["clock"] == "world age_h" and abs(m["longest_stuck_game_min"] - 110 / 60) < 0.06, str(m))

# 9. replays identically from the file (PLAN 4.1 success criterion)
ev = gap + [sw(t, 0) for t in range(205, 360, 2)]
d = tempfile.mkdtemp()
with open(os.path.join(d, "agent.jsonl"), "w", encoding="utf-8") as f:
    for e in ev:
        f.write(json.dumps(e) + "\n")
    f.write('{"t": 1000600.0, "kind": "summ')          # a torn last line
check("a run replays from its file into identical metrics (torn last line ignored)",
      ST.compute(ST.load(d)) == ST.compute(ST.load(d)) == ST.compute(ev), str(ST.compute(ST.load(d))))
check("empty log -> an error, not a crash", "error" in ST.compute([]))
ev = [summ(t) for t in range(0, 1201, 10)] + [ack(t) for t in range(5, 1200, 10) if not 200 < t < 600]
m = ST.compute(ev)
check("gate 16: a 410 s gap -> 350 s stuck episode, over 5 real minutes -> FAIL",
      abs(m["longest_stuck_s"] - 350) < 0.5 and m["gate16_single_episode"] is False, str(m))
ev = base() + [{"t": T0 + 100 + i * 0.5, "kind": "cmd", "seq": i, "actions": []} for i in range(70)]
m = ST.compute(ev)
check("PLAN 3.8: 70 agent commands in 35 s -> apm_max 70, over the 60 limit", m["apm_max"] == 70 and m["apm_ok"] is False, str(m))
ev = base() + [{"t": T0 + i * 2.0, "kind": "cmd", "seq": i, "actions": []} for i in range(200)]
check("...one every 2 s -> 31 in the worst minute, ok", ST.compute(ev)["apm_max"] == 31 and ST.compute(ev)["apm_ok"])

print()
print(f"{len(FAILS)} FAILED: {FAILS}" if FAILS else "all passed")
sys.exit(1 if FAILS else 0)
