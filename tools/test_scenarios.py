"""Offline tests for tools/scenarios.py (the regression-scenario harness).  python tools/test_scenarios.py"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scenarios as SC  # noqa: E402

FAILS = []


def check(name, ok, info=""):
    print(f"  [{'ok  ' if ok else 'FAIL'}] {name}" + ("" if ok else f"  -- {info}"))
    if not ok:
        FAILS.append(name)


class FakeServer:
    def __init__(self):
        self.lines, self.stops, self.starts = [], 0, 0

    def command(self, line):
        self.lines.append(line)

    def stop(self):
        self.stops += 1

    def start(self):
        self.starts += 1


def write(d, name, rows):
    with open(os.path.join(d, name), "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def state(hour=12.0, dead=False):
    return {"self": {"dead": dead}, "world": {"hour": hour}}


T = 1_000_000.0

# ---------------------------------------------------------------- driver
d = tempfile.mkdtemp()
srv = FakeServer()
dr = SC.ScenarioDriver("horde15", d, "Tom", log=lambda m: None)
dr.tick(T, state(), srv)
check("horde15: nothing before its step times", srv.lines == [], str(srv.lines))
dr.tick(T + 21, state(), srv)
check("...20 s in: teleport to open ground (teleportto syntax from the jar's annotations)",
      srv.lines == ['teleportto "Tom" 10637,10267,0'], str(srv.lines))
dr.tick(T + 36, state(), srv)
check("...35 s in: createhorde 15", srv.lines[-1] == "createhorde 15 Tom", str(srv.lines))
dr.tick(T + 38, state(), srv)
check("...then Tom is stepped 20 tiles off, so the horde has to come for him (live: spawned ON him, dead in 20 s)",
      srv.lines[-1] == 'teleportto "Tom" 10657,10267,0', str(srv.lines))
dr.tick(T + 40, state(), srv)
check("...each step runs once", len(srv.lines) == 3, str(srv.lines))
marks = SC._marks(d)
check("...steps are logged with times (scenario.jsonl)", [m["step"] for m in marks] == ["teleport", "spawn", "horde"], str(marks))

d = tempfile.mkdtemp(); srv = FakeServer()
dr = SC.ScenarioDriver("horde15", d, "Tom", log=lambda m: None)
dr.tick(T, state(), srv)
dr.tick(T + 21, state(dead=True), srv)
check("setup never lands on a dead Tom (waits for the respawn)", srv.lines == [], str(srv.lines))

d = tempfile.mkdtemp(); srv = FakeServer()
dr = SC.ScenarioDriver("night_open", d, "Tom", log=lambda m: None)
dr.tick(T, state(hour=14.0), srv)
check("night_open: at 14:00 -> waits", srv.lines == [])
dr.tick(T + 600, state(hour=21.5), srv)
check("...at 21:30 -> teleports to open ground", len(srv.lines) == 1 and srv.lines[0].startswith("teleportto"), str(srv.lines))
dr.tick(T + 603, state(hour=21.6), srv)
check("...'night' mark waits its 5 s delay", "night" not in dr.done)
dr.tick(T + 606, state(hour=21.6), srv)
check("...then marks the night window", "night" in dr.done)
dr.tick(T + 700, state(hour=23.0), srv)
check("...no window end before 06:00", "window_end" not in dr.done)
dr.tick(T + 2000, state(hour=6.5), srv)
check("...window ends in the morning", "window_end" in dr.done)

d = tempfile.mkdtemp(); srv = FakeServer()
dr = SC.ScenarioDriver("horde15_corridor", d, "Tom", log=lambda m: None)
out = dict(state(), world={"hour": 12.0, "indoors": False})
inn = {"self": {"dead": False, "health": 100, "x": 10805.5, "y": 10037.5, "z": 0}, "vision": {},
       "world": {"hour": 12.0, "indoors": True}}
for k in range(0, 100, 5):
    dr.tick(T + k, out, srv)
check("horde15_corridor: doorstep teleport, clears, no horde while he is still outdoors",
      srv.lines[0] == 'teleportto "Tom" 10807.5,10044.5,0' and not any("createhorde" in l for l in srv.lines), str(srv.lines[:2]))
dr.tick(T + 101, inn, srv); dr.tick(T + 103, inn, srv)
check("...indoors and 2+ tiles in -> 15 spawned 5 tiles from him toward the middle with createhorde2",
      srv.lines[-1] == "createhorde2 -x 10810 -y 10038 -z 0 -count 15 -radius 1", str(srv.lines[-1:]))
check("into_area: from the doorway (10808,10042) the spawn stays inside the footprint",
      SC.into_area((10808, 10042), SC.HOUSE_AREA, 5) == (10807, 10037), str(SC.into_area((10808, 10042), SC.HOUSE_AREA, 5)))
check("...judged on survival with health > 50 from the spawn", "spawn" in dr.done)
summ = lambda t, z, hp=100: {"t": t, "kind": "summary", "hp": hp, "dead": False, "zmap": z}
write(d, "agent.jsonl", [summ(dr.done["spawn"] + 10 * i, 2) for i in range(5)])
with open(os.path.join(d, "scenario.jsonl"), "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"t": dr.done["spawn"] + 60, "step": "window_end"}) + "\n")
ok, why = SC.judge_corridor(d)
check("...alive at 100 but never met the horde (2 known at most) -> FAIL, said so", not ok and "never reached" in why, why)
write(d, "agent.jsonl", [summ(dr.done["spawn"] + 10 * i, 9, 80) for i in range(5)])
check("...met 9 at once, health 80 -> PASS", SC.judge_corridor(d)[0], SC.judge_corridor(d)[1])

d = tempfile.mkdtemp(); srv = FakeServer()
dr = SC.ScenarioDriver("server_restart", d, "Tom", log=lambda m: None)
dr.tick(T, state(), srv)
dr.tick(T + 301, state(), srv)
check("server_restart: 300 s in -> stop then start the server, server_up marked",
      srv.stops == 1 and srv.starts == 1 and "server_up" in dr.done)
d = tempfile.mkdtemp(); srv = FakeServer(); order = []
dr = SC.ScenarioDriver("server_restart", d, "Tom", log=lambda m: None)
srv.stop = lambda: order.append("stop"); srv.start = lambda: order.append("start")
dr.hooks = {"before": lambda: order.append("before"), "after": lambda: order.append("after")}
dr.tick(T, state(), srv); dr.tick(T + 301, state(), srv)
check("...run_session's hooks round it: config away before the stop, back after the start",
      order == ["before", "stop", "start", "after"], str(order))

d = tempfile.mkdtemp(); srv = FakeServer()
dr = SC.ScenarioDriver("overloaded_flee", d, "Tom", log=lambda m: None)
dr.tick(T, state(), srv); dr.tick(T + 21, state(), srv); dr.tick(T + 23, state(), srv)
check("overloaded_flee: additem two logs (18 kg), then a horde of 3",
      srv.lines == ['additem "Tom" "Base.Log" 2', "createhorde 3 Tom"], str(srv.lines))

d = tempfile.mkdtemp(); srv = FakeServer()
dr = SC.ScenarioDriver("horde15_town", d, "Tom", log=lambda m: None)
def tst(ind, hp=100, zd=40):
    return {"self": {"dead": False, "x": 8000.4, "y": 11400.6, "z": 0, "health": hp},
            "world": {"hour": 12, "indoors": ind}, "vision": {"nearest_zombie": {"dist": zd}}}
dr.tick(T, tst(True), srv); dr.tick(T + 61, tst(True), srv)
check("horde15_town: Tom indoors -> waits (the shelter needs him outside)", srv.lines == [], str(srv.lines))
dr.tick(T + 61.5, tst(False, hp=80), srv); dr.tick(T + 61.6, tst(False, zd=4), srv)
check("...outdoors but mid-fight (health 80, or a zombie 4 tiles off) -> still waits", srv.lines == [], str(srv.lines))
dr.tick(T + 62, tst(False), srv); dr.tick(T + 65, tst(False), srv); dr.tick(T + 66, tst(False), srv)
check("...outdoors: off 25 tiles east, horde of 15 there, back on his spot",
      srv.lines == ['teleportto "Tom" 8025,11400,0', "createhorde 15 Tom", 'teleportto "Tom" 8000,11400,0'], str(srv.lines))

# ---------------------------------------------------------------- judges
def summaries(t0, hps, dead_at=None):
    return [{"t": t0 + i * 10, "kind": "summary", "hp": h, "dead": dead_at is not None and i >= dead_at}
            for i, h in enumerate(hps)]


d = tempfile.mkdtemp()
write(d, "scenario.jsonl", [{"t": T, "step": "horde"}, {"t": T + 600, "step": "window_end"}])
write(d, "agent.jsonl", summaries(T + 1, [100, 80, 70, 64]))
ok, why = SC.SCENARIOS["horde15"]["judge"](d)
check("#1 judge: alive, final health 64 -> PASS", ok, why)
write(d, "agent.jsonl", summaries(T + 1, [100, 60, 40, 45]))
check("...final health 45 -> FAIL (need > 50)", not SC.SCENARIOS["horde15"]["judge"](d)[0])
write(d, "agent.jsonl", summaries(T + 1, [100, 30, 0, 100], dead_at=2))
check("...died and respawned at 100 -> FAIL (a death in the window)", not SC.SCENARIOS["horde15"]["judge"](d)[0])
write(d, "scenario.jsonl", [])
check("...setup never ran -> FAIL, said so", "never ran" in SC.SCENARIOS["horde15"]["judge"](d)[1])

d = tempfile.mkdtemp()
write(d, "scenario.jsonl", [{"t": T, "step": "restart"}, {"t": T + 90, "step": "server_up"}])
write(d, "agent.jsonl", summaries(T + 130, [100, 100]) + [{"t": T + 160, "kind": "ack", "status": "completed"}])
ok, why = SC.judge_restart(d)
check("#8 judge: live again, a command completed 30 s later -> PASS", ok, why)
write(d, "agent.jsonl", summaries(T + 130, [100, 100]) + [{"t": T + 260, "kind": "ack", "status": "completed"}])
check("...first completion 130 s after rejoining -> FAIL", not SC.judge_restart(d)[0])
write(d, "agent.jsonl", [])
check("...never rejoined -> FAIL, said so", "never rejoined" in SC.judge_restart(d)[1])

d = tempfile.mkdtemp()
write(d, "scenario.jsonl", [{"t": T, "step": "load"}, {"t": T + 10, "step": "horde"}])
write(d, "agent.jsonl", summaries(T + 1, [100, 90, 80]) + [{"t": T + 5, "kind": "relieved", "kg": 18}])
check("#9 judge: dropped junk (even BEFORE the horde step, as live), alive -> PASS", SC.judge_overloaded(d)[0], SC.judge_overloaded(d)[1])
write(d, "agent.jsonl", summaries(T + 1, [100, 50, 0], dead_at=2))
check("...never dropped, died -> FAIL", not SC.judge_overloaded(d)[0])

d = tempfile.mkdtemp()
write(d, "scenario.jsonl", [{"t": T, "step": "teleport"}, {"t": T + 1500, "step": "window_end"}])
cmd = lambda t, seq, op: {"t": t, "kind": "cmd", "seq": seq, "actions": [{"op": op}]}
ack = lambda t, seq, st: {"t": t, "kind": "ack", "seq": seq, "status": st}
write(d, "agent.jsonl", summaries(T + 1, [100, 100]) + [cmd(T + 300, 1, "forage"), ack(T + 301, 1, "failed"),
                                                       cmd(T + 320, 2, "forage"), ack(T + 330, 2, "completed")])
ok, why = SC.SCENARIOS["forage_starve"]["judge"](d)
check("#10 judge: a forage completed in the window, alive -> PASS", ok, why)
write(d, "agent.jsonl", summaries(T + 1, [100, 100]) + [cmd(T + 300, 1, "forage"), ack(T + 301, 1, "failed"),
                                                       cmd(T + 320, 2, "walk_to"), ack(T + 330, 2, "completed")])
check("...only a failed forage (a walk completed) -> FAIL", not SC.judge_forage(d)[0], SC.judge_forage(d)[1])
write(d, "agent.jsonl", summaries(T + 1, [100, 0], dead_at=1) + [cmd(T + 320, 2, "forage"), ack(T + 330, 2, "completed")])
check("...died (T+11) before the first pick-up -> FAIL", not SC.judge_forage(d)[0], SC.judge_forage(d)[1])

d = tempfile.mkdtemp()
th = lambda t0, ts, dead_at=None: [{"t": t0 + i * 60, "kind": "summary", "hp": 100, "stats": {"thirst": x},
                                    "dead": dead_at is not None and i >= dead_at} for i, x in enumerate(ts)]
write(d, "scenario.jsonl", [{"t": T, "step": "start"}, {"t": T + 7200, "step": "window_end"}])
write(d, "agent.jsonl", th(T + 1, [0.0, 0.3, 0.71, 0.2]))
check("#2 judge: thirst peaked 0.71 (Thirsty 3), alive -> PASS", SC.judge_thirst(d)[0], SC.judge_thirst(d)[1])
write(d, "agent.jsonl", th(T + 1, [0.0, 0.5, 0.85, 0.2]))
check("...thirst 0.85 (Thirsty 4) -> FAIL", not SC.judge_thirst(d)[0])
write(d, "scenario.jsonl", [{"t": T, "step": "start"}])
check("...the run ended before the two days -> FAIL, said so", "never ran out" in SC.judge_thirst(d)[1])

d = tempfile.mkdtemp()
write(d, "scenario.jsonl", [{"t": T, "step": "teleport"}])
HX, HY = SC.HOUSE[0] - 5, SC.HOUSE[1] - 3
B6 = {"id": f"{HX},{HY}", "rooms": 6, "x": HX, "y": HY, "w": 10, "h": 10, "containers": 12, "squares": 5}
lh = lambda t, b, indoors, hour, carry: {"t": t, "kind": "summary", "hp": 100, "dead": False, "building": b,
                                         "indoors": indoors, "hour": hour, "carry": carry}
c0, c1 = {"food": 0, "water": 0, "weapon": False}, {"food": 2, "water": 0, "weapon": True}
def srch(t, x, status="completed", seq=None):
    seq = seq or int(t * 10)
    return [{"t": t, "kind": "cmd", "seq": seq, "actions": [{"op": "search_container", "x": x, "y": HY + 5, "z": 0}]},
            {"t": t + 1, "kind": "ack", "seq": seq, "status": status}]
def take(t, x, status="completed", tags=("Food",)):
    seq = int(t * 10) + 7
    return [{"t": t, "kind": "cmd", "seq": seq, "actions": [{"op": "take_items", "x": x, "y": HY + 5, "z": 0,
                                                              "filter": {"tags": list(tags)}}]},
            {"t": t + 1, "kind": "ack", "seq": seq, "status": status}]
def trial(n_ok, out_hour=10.15, carry=c1, out=True, extra=()):
    ev = [lh(T + 5, None, False, 10.0, c0), lh(T + 15, B6, True, 10.05, c0)]
    for k in range(n_ok):
        ev += srch(T + 20 + k * 5, HX + 1 + k)
    if carry is c1:
        ev += take(T + 45, HX + 1)
    ev += list(extra) + [lh(T + 60, B6, True, 10.10, carry)]
    if out:
        ev.append(lh(T + 70, None, False, out_hour, carry))
    write(d, "agent.jsonl", ev)
    return SC.judge_loot_house(d)
ok, why = trial(4)
check("loot_house judge: 4 of 5 container squares searched, food + weapon taken, out 55 s after going in -> PASS", ok, why)
ok, why = trial(3, extra=srch(T + 50, HX + 1) + srch(T + 52, HX + 50) + srch(T + 54, HX + 4, "failed"))
check("...3 of 5 (a repeat, one outside the footprint and a failed one don't count) -> FAIL", not ok and "3 of 5" in why, why)
ok, why = trial(4, extra=[lh(T + 600, B6, True, 11.0, c1)])
check("...still in the house 9.75 real min after going in (a later summary there) -> FAIL", not ok, why)
ok, why = trial(4, carry=c0, extra=take(T + 46, HX + 2, "failed") + take(T + 48, HX + 50))
check("...took nothing in the house (a failed take, one next door) -> FAIL", not ok and "nothing" in why, why)
ok, why = trial(5, out=False)
check("...never came out -> FAIL, said so", not ok and "never came out" in why, why)
save = tempfile.mkdtemp()
for cx, cy in ((1349, 1253), (1350, 1254), (1352, 1255), (1353, 1254), (1350, 1258)):
    os.makedirs(os.path.join(save, "map", str(cx)), exist_ok=True)
    open(os.path.join(save, "map", str(cx), f"{cy}.bin"), "wb").write(b"x")
bk = os.path.join(save, "bk")
k = SC.reset_area(save, SC.HOUSE_AREA, bk)
check("reset_area: the house's chunks and one round it moved aside (3), the rest left (2)",
      k == 3 and sorted(os.listdir(bk)) == ["1349_1253.bin", "1350_1254.bin", "1352_1255.bin"]
      and os.path.exists(os.path.join(save, "map", "1353", "1254.bin")), str(k))
check("loot_house scenario resets HOUSE_AREA and lands mid-tile", SC.SCENARIOS["loot_house"].get("reset_area") == SC.HOUSE_AREA
      and "{x}.5" in SC.SCENARIOS["loot_house"]["steps"][0]["server"]
      and SC.SCENARIOS["loot_house"]["steps"][0]["where"] == SC.HOUSE_DOORSTEP)

# re-judging writes scenario_result.json
d = tempfile.mkdtemp()
write(d, "scenario.jsonl", [{"t": T, "step": "load"}])
write(d, "agent.jsonl", summaries(T + 1, [100, 90]) + [{"t": T + 5, "kind": "relieved"}])
r = SC.ScenarioDriver("overloaded_flee", d, "-").judge()
check("judge() returns and saves the verdict (scenario_result.json)",
      r["passed"] and json.load(open(os.path.join(d, "scenario_result.json")))["id"] == 9, str(r))

# run_session --start-at: once per life, teleport to the start point
import run_session as RS  # noqa: E402
S = (7976, 11402, 0)
st = RS.StartTracker(S)
check("start: in game < 10 s, far away -> wait", st.tick({"x": 10995, "y": 9700}, 105, 100) == (False, None))
a, m = st.tick({"x": 10995, "y": 9700}, 111, 100)
check("...> 10 s -> teleport (try 1)", a and "try 1" in m, m)
check("...arrived near the start point -> done, no more teleports",
      st.tick({"x": 7976, "y": 11402}, 116, 100) == (False, None) and st.done)
check("...walking about near it -> nothing", st.tick({"x": 8067, "y": 11388}, 500, 100) == (False, None))
# soak 5: the auto-respawn is quicker than the 1 Hz loop -- no dead state is ever read
a, m = st.tick({"x": 10995, "y": 9700}, 600, 100)
check("RESPAWN seen only as a jump to the far spawn (no dead read) -> a new life, logged, waits 10 s",
      not a and m and "new life" in m and not st.done, m)
check("...5 s into it -> still waiting", st.tick({"x": 10995, "y": 9700}, 605, 100) == (False, None))
a, m = st.tick({"x": 10995, "y": 9701}, 611, 100)
check("...> 10 s into the new life -> teleport", a and "try 1" in m, m)
check("...our own teleport (a jump TO the start) is not a new life",
      st.tick({"x": 7976, "y": 11402}, 616, 100) == (False, None) and st.done)
# sprint v3: a teleport mid-flee left every later walk "stopped" for 16 minutes
st4 = RS.StartTracker(S)
check("BUSY (an action running) when due -> waits", st4.tick({"x": 10995, "y": 9700, "busy": True}, 111, 100) == (False, None))
check("...still busy 20 s on -> still waits", st4.tick({"x": 10995, "y": 9700, "busy": True, "action_queue": [1]}, 131, 100) == (False, None))
a, m = st4.tick({"x": 10995, "y": 9700}, 133, 100)
check("...idle -> teleports", a, m)
st5 = RS.StartTracker(S)
st5.tick({"x": 10995, "y": 9700, "busy": True}, 111, 100)
a, m = st5.tick({"x": 10995, "y": 9700, "busy": True}, 142, 100)
check("...busy for over 30 s -> teleports anyway (a stuck busy flag must not strand him)", a, m)
st2 = RS.StartTracker(S)
st2.tick({"x": 7976, "y": 11402}, 111, 100)
st2.tick({"dead": True}, 200, 100)
st2.tick({"x": 10995, "y": 9700}, 205, 100)
a, m = st2.tick({"x": 10995, "y": 9700}, 216, 100)
check("a dead state read, then far -> teleports again 10 s into the life", a, m)
st3 = RS.StartTracker(S)
for i in range(7):
    a, m = st3.tick({"x": 10995, "y": 9700}, 111 + i * 5, 100)
check("teleport capped at 5 tries a life", st3.tries == 5 and not a, str(st3.tries))
check("walking 20 tiles far from the start is not a new life", not st3.tick({"x": 11015, "y": 9700}, 200, 100)[1])

# sprint v3: every Rosewood death was within 120 tiles of the one start house -> rotate
P = RS.TOWNS["rosewood"]
st6 = RS.StartTracker(P)
check("rotation: first life goes to the first house", st6.start == P[0])
st6.tick({"x": 7976, "y": 11402}, 111, 100)
st6.tick({"x": 8033, "y": 11429}, 200, 100)              # walks off and dies here...
a, m = st6.tick({"x": 10995, "y": 9700}, 300, 100)        # ...respawn in Muldraugh
far = min(RS.math.hypot(st6.start[0] - 8033, st6.start[1] - 11429), 1e9)
check("...a death near the first house -> the next start is the house furthest from it (> 600 tiles)",
      st6.start != P[0] and far > 600 and "next start" in (m or ""), f"{st6.start} {far:.0f} {m}")
a, m = st6.tick({"x": 10995, "y": 9700}, 311, 100)
check("...and the teleport goes THERE", a == st6.start, str(a))
s1 = st6.start
st6.tick({"x": s1[0], "y": s1[1]}, 316, 100)
st6.tick({"dead": True}, 400, 100)
check("...a death read at the second house -> the next start is far from both deaths",
      st6.start not in (P[0], s1) and len(st6.deaths) == 2, f"{st6.start} {st6.deaths}")
st6.tick({"dead": True}, 401, 100)
check("...two dead reads of one death count once", len(st6.deaths) == 2, str(st6.deaths))
check("a single X,Y,Z start still works", RS.StartTracker((1, 2, 0)).start == (1, 2, 0))

# sprints v3-v4: a whole-number teleport left him at 7975.96,11401.92; every path failed 45 min
st7 = RS.StartTracker(P)
a, m = st7.tick({"x": 7975.96, "y": 11401.92}, 101, 100)
check("session start ON a start point's corner -> teleport once to it (middle added at send)", a == P[0] and "corner" in m, str((a, m)))
check("...then not again", st7.tick({"x": 7976.5, "y": 11402.5}, 106, 100) == (False, None))
st8 = RS.StartTracker(P)
check("...already in the middle of the tile -> no teleport", st8.tick({"x": 7976.5, "y": 11402.4}, 101, 100) == (False, None))

# 3-hour run 4: a respawn teleported to a house with a horde of 9-10 round it; dead 36 s later
st9 = RS.StartTracker(P)
st9.tick({"x": 10995, "y": 9700}, 111, 100)
a, m = st9.tick({"x": 10995, "y": 9700}, 112, 100)
first = st9.start
check("bad landing: the teleport is sent", a == first, str(a))
a, m = st9.tick({"x": first[0] + 0.5, "y": first[1] + 0.5}, 116, 100, [3.0, 5.0, 8.0, 11.0, 20.0])
check("...4 within 12 of the landing, 4 s in -> on at once to another house, the first counted as a death",
      a and a != first and "bad landing" in m and (first[0], first[1]) in st9.deaths, str((a, m, st9.deaths)))
a2, m2 = st9.tick({"x": a[0] + 0.5, "y": a[1] + 0.5}, 120, 100, [5.0, 25.0])
check("...the next landing quiet (1 within 12) -> stays", not a2, str((a2, m2)))
a3, m3 = st9.tick({"x": a[0] + 0.5, "y": a[1] + 0.5}, 200, 100, [3.0, 4.0, 5.0, 6.0])
check("...a crowd long after the landing (80 s) is no bad landing (the reflexes handle it)", not a3, str((a3, m3)))
import tempfile as _tf, os as _os
_dp = _os.path.join(_tf.mkdtemp(), "deaths.json")
sA = RS.StartTracker(P, _dp)
sA.tick({"x": 7976.5, "y": 11402.5}, 111, 100)
sA.tick({"dead": True}, 120, 100)
sB = RS.StartTracker(P, _dp)
check("deaths persist across sessions: a new tracker starts away from the last session's death",
      sB.deaths == [(7976.5, 11402.5)] and sB.start != P[0], str((sB.deaths, sB.start)))

# sprint v14: a respawn with a horde on it died 32 s in, the teleport waiting for him to stop fleeing
st10 = RS.StartTracker(P)
st10.tick({"x": 7976.5, "y": 11402.5}, 101, 100)
st10.tick({"x": 10998, "y": 9700, "busy": True}, 200, 100)            # respawn read: a new life at 200
a, m = st10.tick({"x": 10998, "y": 9700, "busy": True}, 204, 100, [2.0, 5.0, 9.0])
check("respawn with zombies within 12, busy fleeing, 4 s in -> teleports NOW (no idle wait)", a, m)
st11 = RS.StartTracker(P)
st11.tick({"x": 7976.5, "y": 11402.5}, 101, 100)
st11.tick({"x": 10998, "y": 9700}, 200, 100)
a, m = st11.tick({"x": 10998, "y": 9700}, 204, 100, [25.0])
check("...quiet respawn (none within 12) -> the usual 10 s first", not a, m)

# PLAN 3.4a: --start-at muldraugh:N, the 10-point M3 seed panel (SCORING_TEMPLATE Part 8)
M = RS.TOWNS["muldraugh"]
check("panel: 10 points, in Part 8 order", len(M) == 10 and M[0][:2] == (10695, 9383) and M[9][:2] == (10721, 10630), str(M))
check("...muldraugh:N picks point N", all(RS.parse_start(f"muldraugh:{i}") == M[i] for i in range(10)))
check("...upper case and spaces are fine", RS.parse_start(" Muldraugh:7 ") == M[7])
for bad in ("muldraugh:10", "muldraugh:-1", "muldraugh:x", "nowhere:1"):
    try:
        RS.parse_start(bad)
        check(f"...{bad} is refused", False)
    except ValueError:
        check(f"...{bad} is refused", True)
check("...plain towns and X,Y,Z unchanged",
      RS.parse_start("rosewood") == RS.TOWNS["rosewood"] and RS.parse_start("1,2,0") == (1, 2, 0))
info, near, dp = RS.start_info("muldraugh:4")
check("...a panel point: exact (3 tiles), no death file, logged as panel 4",
      near == RS.PANEL_NEAR == 3 and dp is None and info["panel"] == 4 and info["points"] == [M[4]], str(info))
info, near, dp = RS.start_info("muldraugh")
check("...the whole panel: exact, no death file, panel 'all'", near == 3 and dp is None and info["panel"] == "all")
info, near, dp = RS.start_info("rosewood")
check("...other towns keep the 300 radius and the death file", near == 300 and dp == RS.START_DEATHS and "panel" not in info)
sp = RS.StartTracker(M[4], None, RS.PANEL_NEAR)
check("panel tracker: Tom at the server spawn 250 tiles off is NOT 'there'",
      sp.tick({"x": M[4][0] + 150, "y": M[4][1] + 200}, 105, 100) == (False, None) and not sp.done)
a, m = sp.tick({"x": M[4][0] + 150, "y": M[4][1] + 200}, 111, 100)
check("...> 10 s in -> teleport to panel point 4", a == M[4] and "try 1" in m, str((a, m)))
check("...landed in the tile's middle -> done", sp.tick({"x": M[4][0] + 0.5, "y": M[4][1] + 0.5}, 116, 100) == (False, None) and sp.done)
check("...then walking 40 tiles off is not a new life", sp.tick({"x": M[4][0] + 40, "y": M[4][1]}, 300, 100) == (False, None))
a, m = sp.tick({"x": M[4][0] + 250, "y": M[4][1] - 400}, 400, 100)
check("...a respawn (a jump far off) -> a new life, back to the same point", not a and "new life" in (m or ""), str(m))
a, m = sp.tick({"x": M[4][0] + 250, "y": M[4][1] - 400}, 411, 100)
check("...and the teleport goes to point 4 again (no rotation)", a == M[4], str(a))

# 3.4d rerun: the agent walked him 4+ tiles off the panel point before the first read
# after the teleport -> read as a respawn, teleported 5 times a life
sq = RS.StartTracker(M[4], None, RS.PANEL_NEAR)
sq.tick({"x": 10776, "y": 9764}, 105, 100)                       # respawned on another poor_houses point
a, m = sq.tick({"x": 10776, "y": 9764}, 111, 100)
check("panel respawn: teleport to point 4", a == M[4], str((a, m)))
a, m = sq.tick({"x": M[4][0] + 4.5, "y": M[4][1] + 1.5}, 116, 100)
check("...first read 5 tiles off the point (the agent walked) -> landed: no new life, no teleport",
      a is False and m is None and sq.done, str((a, m)))
a, m = sq.tick({"x": M[4][0] + 9, "y": M[4][1] + 1}, 117, 100)
check("...walking on -> nothing", a is False and m is None, str((a, m)))
a, m = sq.tick({"x": 10997, "y": 9699}, 900, 100)
check("...a real respawn later is still a new life", "new life" in (m or ""), str(m))

# 3.4d rerun, 06:15: one respawn read as two new lives 2 s apart (two spawn points)
sr = RS.StartTracker(M[4], None, RS.PANEL_NEAR)
sr.tick({"x": M[4][0] + 0.5, "y": M[4][1] + 0.5}, 105, 100)
sr.tick({"x": M[4][0] + 60, "y": M[4][1]}, 500, 100)
a, m = sr.tick({"x": 10722, "y": 10630}, 600, 100)
check("respawn read -> one new life", "new life" in (m or ""), str(m))
a, m = sr.tick({"x": 10912, "y": 10038}, 602, 100)
check("...a second far jump 2 s later is the same respawn (no second life, no death logged)",
      a is False and m is None, str((a, m)))
a, m = sr.tick({"x": 10912, "y": 10038}, 613, 100)
check("...and the teleport follows as usual", a == M[4], str((a, m)))

# 3.4d run 3, 09:00: a bad landing on a single panel point re-sent him to the same point twice
sb = RS.StartTracker(M[4], None, RS.PANEL_NEAR)
sb.tick({"x": 10776, "y": 9764}, 105, 100)
a, m = sb.tick({"x": 10776, "y": 9764}, 111, 100)
a, m = sb.tick({"x": M[4][0] + 0.5, "y": M[4][1] + 0.5}, 115, 100, [3.0, 5.0, 8.0, 11.0])
check("one start point, 4 zombies at the landing -> no re-teleport to the same point", a is False, str((a, m)))
check("...no death recorded for it", sb.deaths == [], str(sb.deaths))

# 3.4d baseline (20261213_015120_s1): a status read mid-rewrite had no state -> join_timeout 1 h 45 min in
_sd = _tf.mkdtemp()
_old_status, _old_sleep = RS.STATUS, RS.time.sleep
RS.STATUS = _os.path.join(_sd, "autorun_status.txt")
open(RS.STATUS, "w").write("run_id=r1\n")                        # torn: the mod is rewriting it
RS.time.sleep = lambda s: open(RS.STATUS, "w").write("run_id=r1\nstate=in_game\n")
check("status read with no state -> read again once: in_game", RS.read_status().get("state") == "in_game")
RS.time.sleep = lambda s: None
open(RS.STATUS, "w").write("run_id=r1\n")
check("...still no state on the second read -> returned as it is", RS.read_status() == {"run_id": "r1"})
_os.remove(RS.STATUS)
check("...no file -> {}", RS.read_status() == {})
RS.STATUS, RS.time.sleep = _old_status, _old_sleep

# #6 PACK LEFT: a quiet end with Tom 30+ from the spawn point is "left"
check("pack end: Tom 44 from where it was put -> left", RS.pack_end_kind((7824, 11326), (7811, 11284)) == "left")
check("...12 from it -> quiet", RS.pack_end_kind((7819, 11292), (7811, 11284)) == "quiet")
check("...spawn point unknown -> quiet", RS.pack_end_kind((0, 0), None) == "quiet")
check("wound test calm (#75): an open scratch, not bandaged -> undressed",
      RS.undressed_wound({"self": {"body": [{"part": "UpperArm_L", "scratched": True, "open": True, "bandaged": False}]}}))
check("...bandaged (even dirty) or unhurt -> not",
      not RS.undressed_wound({"self": {"body": [{"part": "Hand_R", "bitten": False, "bandaged": True, "bandage_dirty": True},
                                               {"part": "Head", "hp": 95.0, "bandaged": False}]}}))

print()
print(f"{len(FAILS)} FAILED: {FAILS}" if FAILS else "all passed")
sys.exit(1 if FAILS else 0)
