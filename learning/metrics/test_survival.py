"""Tests for learning/metrics/survival.py (PLAN 3.4b-c).  python learning/metrics/test_survival.py"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import survival as SV  # noqa: E402
import gate_report as GR  # noqa: E402

FAILS = []


def check(name, ok, info=""):
    print(f"  [{'ok  ' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {info}"))
    if not ok:
        FAILS.append(name)


T0 = 1_000_000.0


def summ(t, dead=False, age_h=None, x=None, y=None):
    e = {"t": T0 + t, "kind": "summary", "hp": 0 if dead else 100, "dead": dead}
    if age_h is not None:
        e["age_h"] = age_h
    if x is not None:
        e["x"], e["y"] = x, y
    return e


def life(t0, t1, age0, step=10, dh=1 / 360, xy=None):
    """alive summaries every step s from t0 to t1; age_h grows dh per real s (DayLength=3: 1 game h = 2.5 real min -> 1/150)"""
    return [summ(t, age_h=age0 + (t - t0) * dh, x=None if xy is None else xy[0] + (t - t0) / 100,
                 y=None if xy is None else xy[1]) for t in range(int(t0), int(t1) + 1, step)]


H = 1 / 150   # game hours per real second at DayLength=3 (1 in-game day = 1 real hour)

# a clean 3-real-hour run: 3 in-game days, no deaths
ev = life(0, 3 * 3600, 10.0, dh=H)
m = SV.compute(ev)
check("3 real hours alive -> 3.0 in-game days, 0 deaths, D6 ok, M3 days ok",
      m["days_survived"] == 3.0 and m["deaths"] == 0 and m["d6_ok"] and m["m3_days_ok"] and m["lives"] == 1, str(m))
check("...a carried-over character counts only its time in this run (age 10 h at start)", m["days_survived"] == 3.0)

# died after 1 h (1 in-game day), respawned, lived on
ev = life(0, 3600, 0.0, dh=H) + [summ(3610, dead=True), summ(3620, dead=True)] + life(3640, 3 * 3600, 0.0, dh=H)
m = SV.compute(ev)
check("death after 1 in-game day -> days 1.0 (first life only), not M3",
      m["days_survived"] == 1.0 and not m["m3_days_ok"] and m["first_life_died"] and m["deaths"] == 1, str(m))
check("...1 death in 180 real min = 0.17 per 30 -> D6 ok", m["deaths_per_30_min"] == 0.17 and m["d6_ok"], str(m))

# soak 5: a respawn with no dead summary read -- a jump to a far spawn point.
# age_h is the world clock (2026-12-13, 60 runs): it keeps climbing across a respawn.
ev = life(0, 600, 5.0, dh=H, xy=(10718, 9989)) + life(610, 1200, 5.0 + 610 * H, dh=H, xy=(10997, 9699))
m = SV.compute(ev)
check("a 370-tile jump with no dead summary -> counted as a death and a new life", m["deaths"] == 1 and m["lives"] == 2, str(m))
ev = life(0, 30, 5.0, dh=H, xy=(10997, 9699)) + life(40, 1200, 5.0 + 40 * H, dh=H, xy=(10718, 9989))
m = SV.compute(ev)
check("...the --start-at teleport (a jump 40 s into the life) is not a death", m["deaths"] == 0 and m["lives"] == 1, str(m))
ev = life(0, 1200, 5.0, dh=H, xy=(10718, 9989))
m = SV.compute(ev)
check("...walking (12 tiles over 20 min) is not a death", m["deaths"] == 0, str(m))
ev = life(0, 600, 5.0, dh=H, xy=(10718, 9989)) + [summ(610, dead=True, x=10724, y=9989)] \
    + life(620, 1200, 5.0 + 620 * H, dh=H, xy=(10997, 9699))
m = SV.compute(ev)
check("...a dead summary, then the far respawn -> one death, not two", m["deaths"] == 1 and m["lives"] == 2, str(m))

# spawn deaths: dies 30 s into a life -> excluded from D6
ev = life(0, 600, 0.0, dh=H) + [summ(610, dead=True)] + life(620, 650, 0.0, dh=H) + [summ(660, dead=True)] \
    + life(670, 1800, 0.0, dh=H)
m = SV.compute(ev)
check("a death 30 s into its life is a spawn death, not counted for D6",
      m["deaths"] == 2 and m["spawn_deaths"] == 1, str(m))
check("...1 counted death in 30 min = 1.0 per 30 -> D6 ok (<= 1)", m["deaths_per_30_min"] == 1.0 and m["d6_ok"], str(m))

# a spawn death right at the run's start: the next life is the measured one
ev = life(0, 20, 0.0, dh=H) + [summ(30, dead=True)] + life(40, 40 + 3 * 3600, 0.0, dh=H)
m = SV.compute(ev)
check("a spawn death at the run start is skipped: the next life's 3 days count",
      m["spawn_deaths"] == 1 and m["days_survived"] == 3.0 and m["m3_days_ok"] and not m["first_life_died"], str(m))

# 3 real deaths in 30 minutes -> D6 fails
ev = []
for i in range(3):
    ev += life(i * 600, i * 600 + 500, 0.0, dh=H) + [summ(i * 600 + 510, dead=True)]
ev += life(1800, 1800, 0.0, dh=H)
m = SV.compute(ev)
check("3 deaths in 30 real minutes -> 3.0 per 30, D6 FAIL", m["deaths"] == 3 and m["deaths_per_30_min"] == 3.0 and not m["d6_ok"], str(m))

# no age_h logged (old runs): days unknown, not a pass
ev = [summ(t) for t in range(0, 600, 10)]
m = SV.compute(ev)
check("no age_h in the log -> days unknown (None), M3 days not ok", m["days_survived"] is None and not m["m3_days_ok"], str(m))
check("empty log -> error", "error" in SV.compute([]))

# gate_report: per-run columns and the multi-run summary (3.4c)
root = tempfile.mkdtemp()
runs = {"20261213_000001_s1": life(0, 3 * 3600, 0.0, dh=H),                             # survives 3 days
        "20261213_000002_s1": life(0, 3600, 0.0, dh=H) + [summ(3610, dead=True)] + life(3640, 3 * 3600, 0.0, dh=H),
        "20261213_000003_s1": life(0, 3 * 3600 + 60, 0.0, dh=H)}                        # survives
for name, evs in runs.items():
    os.makedirs(os.path.join(root, name))
    with open(os.path.join(root, name, "agent.jsonl"), "w", encoding="utf-8") as f:
        for e in evs:
            f.write(json.dumps(e) + "\n")
rs = GR.rows(root)
check("gate_report rows carry the survival verdict for every run",
      len(rs) == 3 and all("days_survived" in s for _, _, s in rs), str(rs))
sm = GR.summary(rs)
check("summary: survived >= 3 in-game days in 2 of 3", sm["m3_k"] == 2 and sm["n"] == 3, str(sm))
check("...and its per-run counts match the per-run verdicts",
      sm["m3_k"] == sum(1 for _, _, s in rs if s["m3_days_ok"]) and sm["d6_k"] == sum(1 for _, _, s in rs if s["d6_ok"])
      and sm["g15_k"] == sum(1 for _, m, _ in rs if m["gate15_stuck_fraction"]), str(sm))
check("...rolling D6 over the runs: 1 counted death in ~540 real min -> ok", sm["d6_rolling_ok"], str(sm))
import io, contextlib  # noqa: E401,E402
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    GR.main([root])
out = buf.getvalue()
check("gate_report prints days and D6 per run, and 'in 2 of 3'", "days" in out and "D6" in out and "in 2 of 3" in out, out)

print()
print(f"{len(FAILS)} FAILED: {FAILS}" if FAILS else "all passed")
sys.exit(1 if FAILS else 0)
