"""
Offline tests for the agent runtime (PLAN 3.1/3.3/3.4) against a fake bridge
that plays a tiny world: containers that can be searched and looted, water
that can be drunk, a reflex layer that sometimes has the wheel.
"""
import copy
import json
import math
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import routines as R      # noqa: E402
import runtime as RT      # noqa: E402
import utility as U       # noqa: E402
from world import World   # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f"  -- {detail}" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


def base_state(**kw):
    st = {"seq": 1, "self": {"x": 100.5, "y": 200.5, "z": 0, "health": 100, "dead": False, "carry": 3, "carry_max": 8,
                             "stats": {"hunger": 0.0, "thirst": 0.0}, "body": [], "equipped": {"primary": None}},
          "inventory": [], "vision": {"zombies": [], "containers": [], "exits": [], "plants": [],
                                      "nearest_zombie": None, "zombies_within_30": 0},
          "events": [], "world": {"age_h": 100.0}}
    for k, v in kw.items():
        cur = st
        path = k.split("__")
        for p in path[:-1]:
            cur = cur[p]
        cur[path[-1]] = v
    return st


class FakeBridge:
    """Answers commands like the real bridge would, against a dict world."""
    def __init__(self, st):
        self.st = st
        self.sent = []
        self.acks = {}
        self.seq = 0
        self.reject_reflex = 0           # reject the next N commands reflex_active
        self.silent = False              # never ack (timeout test)
        self.box_items = {}              # "x,y" -> list of (id, tags)

    def read_state(self):
        self.st["seq"] += 1
        return copy.deepcopy(self.st)

    def send(self, actions, mode="enqueue"):
        self.seq += 1
        self.sent.append((mode, actions))
        if self.silent:
            return self.seq
        if self.reject_reflex > 0 and actions:
            self.reject_reflex -= 1
            self.acks[self.seq] = [{"status": "rejected", "reason": "reflex_active:attack"}]
            return self.seq
        res = []
        for a in actions:
            res.append(self.apply(a))
        self.acks[self.seq] = res or [{"status": "completed"}]
        return self.seq

    def apply(self, a):
        op, st = a["op"], self.st
        if op == "search_container":
            k = f"{a['x']},{a['y']}"
            items = self.box_items.get(k, [])
            st["events"] = [{"t": "container", "x": a["x"], "y": a["y"], "z": a["z"], "n": len(items),
                             "items": ",".join(i for i, _ in items)}]
            for c in st["vision"]["containers"]:
                if c["x"] == a["x"] and c["y"] == a["y"]:
                    c["searched"] = True
            return {"status": "completed"}
        if op == "take_items":
            k = f"{a['x']},{a['y']}"
            tags = set(a.get("filter", {}).get("tags", []))
            keep, took = [], 0
            for ft, t in self.box_items.get(k, []):
                if t & tags:
                    st["inventory"].append({"id": ft, "n": 1, "food": "Food" in t, "water": 1.0 if "Water" in t else 0})
                    took += 1
                else:
                    keep.append((ft, t))
            self.box_items[k] = keep
            return {"status": "completed"} if took else {"status": "failed", "reason": "nothing_matched"}
        if op == "drink" and "x" in a:                 # from a world water source
            st["self"]["stats"]["thirst"] = 0.0
            return {"status": "completed"}
        if op == "drink":
            for i in st["inventory"]:
                if i.get("water", 0) > 0:
                    i["water"] = 0
                    st["self"]["stats"]["thirst"] = 0.0
                    return {"status": "completed"}
            return {"status": "failed", "reason": "no_water_carried"}
        if op == "drop_items":
            ids, left = set(a["filter"].get("items", [])), a["filter"].get("max_count", 20)
            for i in list(st["inventory"]):
                if i["id"] in ids and i.get("in") != "worn" and left > 0:
                    k = min(i["n"], left); per = i.get("weight", 0) / max(1, i["n"])
                    i["n"] -= k; i["weight"] = per * i["n"]; left -= k
                    st["self"]["carry"] = st["self"].get("carry", 0) - per * k
                    if i["n"] == 0:
                        st["inventory"].remove(i)
            return {"status": "completed"}
        if op in ("walk_to", "run_to"):
            st["self"]["x"], st["self"]["y"] = a["x"] + 0.5, a["y"] + 0.5
            return {"status": "completed"}
        return {"status": "completed"}

    def results(self, seq):
        return self.acks.get(seq)


def drive(agent, steps=60):
    """Run the agent loop deterministically: observe/decide/tick, no sleeping."""
    for _ in range(steps):
        agent.observe()
        agent.decide()
        agent.ex.tick()


# ------------------------------------------------------------------ 1 utility
print("=== 1. utility selector (3.4) ===")
W = {g: 1.0 for g in U.GOALS}


def best(st, w=W):
    s = U.Selector(w).scores(U.features(st))
    return max(s, key=s.get), s


g, s = best(base_state(self__stats={"hunger": 0.0, "thirst": 0.6}))
check("thirsty, no water -> find_water", g == "find_water", str(s))
g, s = best(base_state(self__stats={"hunger": 0.7, "thirst": 0.0}))
check("hungry, no food -> find_food", g == "find_food", str(s))
g, s = best(base_state(vision__zombies_within_30=20))
check("20 zombies within 30 -> flee_area", g == "flee_area", str(s))
st = base_state(); st["self"]["body"] = [{"part": "Hand_L", "scratched": True, "bandaged": False}]
st["inventory"] = [{"id": "Base.Bandage", "n": 2, "bandage": True}]
g, s = best(st)
check("scratched, bandage carried -> heal_self", g == "heal_self", str(s))
# live (no-clear check): heal_self took over from flee_area as a crowd came in
st["vision"]["zombies_within_30"] = 9
s = U.Selector(U.load_weights(None))
s.current = "flee_area"
g, sc = s.choose(U.features(st, None), False)
check("...9 zombies within 30 while fleeing -> keeps fleeing, does not stop to bandage", g == "flee_area", str(sc))
st["vision"]["zombies_within_30"] = 0
st["vision"]["zombies"] = [{"dist": 7, "reach": True}]
_h7 = U.urgencies(U.features(st, None))["heal_self"]
st["vision"]["zombies"] = [{"dist": 3, "reach": True}]
_h3 = U.urgencies(U.features(st, None))["heal_self"]
st["vision"]["zombies"] = [{"dist": 7, "reach": True}]
check("...one zombie at 7 tiles -> heal_self well down from 0.8 (graded: lower still at 3 tiles)",
      _h7 < 0.65 and _h3 < _h7, str((_h7, _h3)))
st = base_state(); st["vision"]["containers"] = [{"x": 103, "y": 200, "z": 0, "type": "crate", "n": 4, "searched": False}]
g, s = best(st)
check("calm, nothing urgent, a container nearby -> loot_building", g == "loot_building", str(s))
g, s = best(base_state(self__stats={"hunger": 0.0, "thirst": 0.6}), dict(W, find_water=0.0))
check("weight 0 removes a goal: thirsty but find_water weight 0 -> not chosen", g != "find_water", str(s))
check("forage and craft_item score 0 (ops not built / no recipe)", s["forage"] == 0 and s["craft_item"] == 0)

sel = U.Selector(W)
f_loot = U.features(st)
sel.choose(f_loot, True)
f_th = U.features(base_state(self__stats={"hunger": 0.0, "thirst": 0.18}))
cur, sc = sel.choose(f_th, False)
check("hysteresis: a slightly better goal does not interrupt a running one", cur == "loot_building", str(sc))
f_th2 = U.features(base_state(self__stats={"hunger": 0.0, "thirst": 0.9}))
cur, sc = sel.choose(f_th2, False)
check("...a much better one does", cur == "find_water", str(sc))
cur, _ = sel.choose(U.features(base_state(vision__zombies_within_30=20)), False)
check("flee_area may always interrupt", cur == "flee_area")
# live (horde15_town 3): find_food <-> flee_area 25 times in 3.5 min
sel2 = U.Selector({g: 1.0 for g in U.GOALS})
sel2.current = "find_food"
sc = {g: 0.0 for g in U.GOALS}; sc.update(find_food=0.55, flee_area=0.6)
sel2.scores = lambda f: dict(sc)
cur, _ = sel2.choose({}, False)
check("flee_area 0.60 vs running find_food 0.55 -> no interrupt (flip-flop)", cur == "find_food", cur)
sc.update(flee_area=0.7)
cur, _ = sel2.choose({}, False)
check("...flee_area 0.70 (leads by 0.15) -> interrupts", cur == "flee_area", cur)
# sprint v6 (gate #17 FAIL): a FINISHED flee handed over to loot/food leading by a hair
sc.update(flee_area=0.5, find_food=0.55)
cur, _ = sel2.choose({}, True)
check("flee routine done, flee 0.50 still wanted, food 0.55 (not clearly ahead) -> flee runs again", cur == "flee_area", cur)
sc.update(flee_area=0.5, find_food=0.7)
cur, _ = sel2.choose({}, True)
check("...food 0.70 (clearly ahead: > 0.5 x 1.25 + 0.05) -> food", cur == "find_food", cur)
sel2.current = "flee_area"; sc.update(flee_area=0.2, find_food=0.25)
cur, _ = sel2.choose({}, True)
check("...flee no longer wanted (0.2 < 0.3) -> the best goal", cur == "find_food", cur)
sel2.current = "find_food"; sc.update(flee_area=0.5, find_food=0.45)
cur, _ = sel2.choose({}, True)
check("...another goal finishing -> the best goal as before", cur == "flee_area", cur)
# sprint s6: bitten forearm bleeding, 0 bandages, 0 rags, health 5.8, thirst 1.0 -> bled out
fb = U.features(base_state(self__health=5.8, self__stats={"hunger": 0.4, "thirst": 0.4},
                           self__body=[{"part": "ForeArm_R", "bleeding": True, "bitten": True}]))
ub = U.urgencies(dict(fb, pressure=1.49))
check("bleeding at 6 health, nothing to bandage with -> heal_self outranks thirst / hunger (s6 bled out)",
      ub["heal_self"] > max(ub["find_water"], ub["find_food"]) and ub["heal_self"] >= 1.4, str(ub))
fb2 = U.features(base_state(self__health=95, self__body=[{"part": "ForeArm_R", "bleeding": True}]))
check("...at 95 health the same bleed -> 0.9 as before", abs(U.urgencies(dict(fb2, pressure=0.0))["heal_self"] - 0.9) < 1e-9)
# sprint s5 (gate #17 FAIL 15.7/h): food 0.84 vs flee 1.15 from zombies 10-30 off, none within 10
sel3 = U.Selector({g: 1.0 for g in U.GOALS}); sel3.current = "find_food"; sel3.switched_at = -1e9
sc3 = {g: 0.0 for g in U.GOALS}; sc3.update(find_food=0.84, flee_area=1.146)
sel3.scores = lambda f: dict(sc3)
cur, _ = sel3.choose({"near10": 0, "chasers": 0}, False)
check("NEED HOLD: food trip 0.84, flee 1.15 from far ones (none within 10) -> keeps to the food trip", cur == "find_food", cur)
cur, _ = sel3.choose({"near10": 1, "chasers": 0}, False)
check("...one within 10 -> the flee interrupts", cur == "flee_area", cur)
sel3.current = "find_food"; sc3.update(flee_area=1.4)
cur, _ = sel3.choose({"near10": 0, "chasers": 0}, False)
check("...a crowd (flee leads by 0.56 >= 0.5) -> the flee interrupts", cur == "flee_area", cur)
sel3.current = "find_food"; sc3.update(flee_area=1.146)
cur, _ = sel3.choose({"near10": 0, "chasers": 1}, False)
check("...a chaser -> the flee interrupts", cur == "flee_area", cur)
sel3.current = "find_food"
cur, _ = sel3.choose({"near10": 0, "chasers": 0}, True)
check("...the food routine ended -> the normal choice (flee)", cur == "flee_area", cur)
sel2.current = "fight_zombies"; sc.update(fight_zombies=0.5, loot_building=0.55, flee_area=0.0, find_food=0.0)
cur, _ = sel2.choose({}, True)
check("sprint v7: a fight done, fight 0.5 still wanted, loot 0.55 -> fights on (loot <-> fight 25 times)",
      cur == "fight_zombies", cur)
# 3-hour run 3: a scratch + one DIRTY bandage scored heal_self 0.8; the routine refused it
# (not bleeding) and ended at once, every 30 s for 9.5 minutes (gates 15/16 FAIL)
_fh = dict(hunger=0.1, thirst=0.1, health=89.0, food_n=3, water_l=0.0, armed=True, holding_weapon=True,
           bandages=0, any_bandage=1, dirty_bandaged=False, evading=False, bleeding=False, rags=0, seeds=0,
           wounded=True, near6=0, near10=0, within30=1, carry_room=9.9, overloaded=False, unsearched=9)
check("scratched, only a DIRTY bandage, not bleeding -> heal_self not wanted (the routine would refuse)",
      U.urgencies(_fh)["heal_self"] == 0.0, str(U.urgencies(_fh)["heal_self"]))
_fh.update(bleeding=True)
check("...the same but BLEEDING -> heal_self 0.9 (a dirty bandage still stops a bleed)",
      U.urgencies(_fh)["heal_self"] >= 0.8, str(U.urgencies(_fh)["heal_self"]))
# PRESSURE gradient (user): one graded, smoothed number in place of the 10/30-tile lines
check("pressure: one zombie at 1 tile ~0.93, at 10 tiles ~0.44",
      abs(U.pressure_raw([{"dist": 1}], 1) - (29 / 30) ** 2) < 1e-9 and abs(U.pressure_raw([{"dist": 10}], 1) - (2 / 3) ** 2) < 1e-9)
check("...behind a wall counts half; each one only counted within 30 adds 0.25",
      abs(U.pressure_raw([{"dist": 1, "reach": False}], 1) - 0.5 * (29 / 30) ** 2) < 1e-9
      and abs(U.pressure_raw([], 4) - 1.0) < 1e-9 and abs(U.pressure_raw([{"dist": 5}], 3) - ((25 / 30) ** 2 + 0.5)) < 1e-9)
selP = U.Selector({g: 1.0 for g in U.GOALS})
fP = selP.smooth({"pressure_raw": 3.0}, now=0.0)
check("smoothing: a rise counts at once", fP["pressure"] == 3.0)
p1 = selP.smooth({"pressure_raw": 0.0}, now=1.0)["pressure"]
p15 = selP.smooth({"pressure_raw": 0.0}, now=15.0)["pressure"]
check("...a fall decays (15 s time constant): ~2.8 after 1 s, ~1.2 after 15 s", 2.7 < p1 < 2.9 and 1.0 < p15 < 1.3, str((p1, p15)))
check("...calling twice at one moment changes nothing", selP.smooth({"pressure_raw": 0.0}, now=15.0)["pressure"] == p15)
# the thrash case: wounded with a bandage, ONE zombie hovering at the 10-tile line
# (in view at 9.9, then out of view but within 30), flipping every second
_fw = dict(hunger=0.1, thirst=0.1, health=90.0, food_n=3, water_l=1.0, armed=True, holding_weapon=True,
           bandages=2, any_bandage=2, dirty_bandaged=False, evading=False, bleeding=False, rags=0, seeds=0,
           wounded=True, near6=0, carry_room=5.0, overloaded=False, unsearched=3)
selT = U.Selector({g: 1.0 for g in U.GOALS})
leaders = []
for i in range(60):
    inside = i % 2 == 0
    f = dict(_fw, near10=1 if inside else 0, within30=1,
             pressure_raw=U.pressure_raw([{"dist": 9.9}] if inside else [], 1))
    selT.smooth(f, now=float(i))
    s = selT.scores(f)
    leaders.append(max(U.GOALS, key=lambda g: s[g]))
old = [("heal_self" if i % 2 else "loot_building") for i in range(60)]     # the old step rule: 0.1 / 0.8
flips = sum(1 for a, c in zip(leaders, leaders[1:]) if a != c)
check("one zombie hovering at the 10-tile line for 60 s -> the leader never flips (old step rule: every second)",
      flips == 0 and leaders[0] == "heal_self", str((flips, leaders[:4])))
# 3-hour run 5: unarmed, ~50 blows a kill, two kills exhausted him -> weapon first
_fa = dict(_fw, armed=True, wounded=False, near10=0, within30=0, pressure_raw=0.0, unsearched=3, hunger=0.05, thirst=0.05)
_fu = dict(_fa, armed=False)
_la, _lu = U.urgencies(_fa)["loot_building"], U.urgencies(_fu)["loot_building"]
check("unarmed (no weapon of any kind), calm, no need of note -> loot_building +0.3 (weapon first)",
      abs((_lu - _la) - U.UNARMED_LOOT) < 1e-9, str((_la, _lu)))
_fh = dict(_fu, hunger=0.25)          # find_food 0.45 (>= 0.4)
check("...hungry with food carried (eating takes 2 s) -> no boost",
      U.urgencies(_fh)["loot_building"] == U.urgencies(dict(_fh, armed=True))["loot_building"])
_fz = dict(_fu, pressure_raw=1.5)
check("...zombies about (not calm) -> no boost", U.urgencies(_fz)["loot_building"] == U.urgencies(dict(_fz, armed=True))["loot_building"])
# unarmed sprint u1 (the death): 2-3 aware zombies in view, health 56, hunger 0.64, no food
_fc = dict(_fu, health=56.0, hunger=0.64, food_n=0, chasers=2, pressure=2.25, evading=False)
_sc = U.urgencies(_fc)
check("unarmed, 2 aware zombies in view, hungry with no food -> flee beats find_food (u1: find_food 1.0 vs flee 0.33)",
      _sc["flee_area"] > _sc["find_food"] + U.FLEE_INTERRUPT_LEAD, str((_sc["flee_area"], _sc["find_food"])))
_sa = U.urgencies(dict(_fc, armed=True))
check("...armed -> no chase boost (the fight goal handles a pair)", _sa["flee_area"] < _sa["find_food"], str(_sa["flee_area"]))
_s1 = U.urgencies(dict(_fc, chasers=1, health=90.0))
check("...one chaser at full health -> no boost (the reflex shoves a lone one)", _s1["flee_area"] < 0.5, str(_s1["flee_area"]))
# #57 EVADE TACTIC pack: armed and fit, evading -> no 0.7 bonus; hurt -> bonus stays
_fp = dict(_fa, evading=True, health=100.0, endur=0, wounded=False, pressure=0.3)
U.EVADE_TACTIC = "orig"
_eo = U.urgencies(_fp)["flee_area"]
U.EVADE_TACTIC = "pack"
_ep, _eh = U.urgencies(_fp)["flee_area"], U.urgencies(dict(_fp, health=60.0))["flee_area"]
U.EVADE_TACTIC = "pack"   # the default
check("EVADE pack: armed and fit, evading -> flee_area loses the 0.7 (orig keeps it)",
      _eo >= 0.7 and _ep < 0.1, str((_eo, _ep)))
check("...health 60 (not fit for the pack) -> evading bonus stays", _eh >= 0.7, str(_eh))
_fe = dict(_fu, evading=True)
check("...evading a chase -> no boost", U.urgencies(_fe)["loot_building"] == U.urgencies(dict(_fe, armed=True))["loot_building"])
# sprint v8 (gate #17 FAIL, 16/in-game h): heal <-> flee and flee <-> loot as zombies crossed 10/30 tiles
sel3 = U.Selector({g: 1.0 for g in U.GOALS})
sc3 = {g: 0.0 for g in U.GOALS}; sc3.update(loot_building=0.5, flee_area=0.2)
sel3.scores = lambda f: dict(sc3)
sel3.choose({}, True, now=1000.0)
sc3.update(flee_area=0.65)
cur, _ = sel3.choose({"near10": 0}, False, now=1005.0)
check("dwell: 5 s after a switch, flee 0.65 vs loot 0.5 (none within 10) -> holds loot", cur == "loot_building", cur)
cur, _ = sel3.choose({"near10": 1}, False, now=1006.0)
check("...one within 10 -> flee interrupts at once", cur == "flee_area", cur)
sc3.update(flee_area=0.2, heal_self=0.45, loot_building=0.1)
cur, _ = sel3.choose({"near10": 0}, False, now=1010.0)
check("...4 s later heal 0.45 vs flee 0.2 -> holds flee", cur == "flee_area", cur)
cur, _ = sel3.choose({"near10": 0}, False, now=1027.0)
check("...after 20 s -> heal", cur == "heal_self", cur)
sc3.update(find_water=1.0)
cur, _ = sel3.choose({"near10": 0}, False, now=1028.0)
check("...1 s later thirst 1.0 vs heal 0.45 (leads by 0.5+) -> water at once", cur == "find_water", cur)

# ------------------------------------------------------------------ 2 routines
print("=== 2. routines + executor (3.3) ===")
st = base_state()
st["vision"]["containers"] = [{"x": 103, "y": 200, "z": 0, "type": "fridge", "n": 2, "searched": False},
                              {"x": 108, "y": 202, "z": 0, "type": "crate", "n": 1, "searched": False}]
fb = FakeBridge(st)
fb.box_items = {"103,200": [("Base.Apple", {"Food"}), ("Base.Nails", {"Junk"})],
                "108,202": [("Base.WaterBottle", {"Water"})]}
tmp = tempfile.mkdtemp()
agent = RT.Agent(fb, tmp, dict(W), os.path.join(tmp, "agent.jsonl"))
drive(agent, 30)
ops = [a[0]["op"] for m, a in fb.sent if a]
check("loot_building: search -> take -> search -> take, nearest first",
      ops[:4] == ["search_container", "take_items", "search_container", "take_items"]
      and fb.sent[0][1][0]["x"] == 103, str(ops[:6]))
inv = [i["id"] for i in fb.st["inventory"]]
check("took the food and the water, left the nails", "Base.Apple" in inv and "Base.WaterBottle" in inv
      and "Base.Nails" not in inv, str(inv))
check("world model marks both containers searched", sum(1 for c in agent.world.containers.values() if c.get("searched")) == 2)
log = [json.loads(l) for l in open(os.path.join(tmp, "agent.jsonl"), encoding="utf-8")]
check("JSONL log has goal, cmd and ack lines", {"goal", "cmd", "ack"} <= {l["kind"] for l in log})
g0 = next(l for l in log if l["kind"] == "goal")
check("goal lines carry all 9 scores", set(g0["scores"]) == set(U.GOALS), str(g0["scores"]))

# live run 1: every container read "searched" (MP isExplored) and none was searched
st = base_state()
st["vision"]["containers"] = [{"x": 103, "y": 200, "z": 0, "type": "counter", "n": 10, "searched": True}]
fb = FakeBridge(st); fb.box_items = {"103,200": [("Base.Apple", {"Food"})]}
agent = RT.Agent(fb, None, dict(W))
drive(agent, 6)
check("a container the game calls 'explored' but Tom never searched IS searched (live bug)",
      fb.sent and fb.sent[0][1][0]["op"] == "search_container", str(fb.sent[:1]))

# live run 1: 1067 of 1076 blind explore walks failed, retried every second
st = base_state()
fb = FakeBridge(st)
orig = fb.apply
fb.apply = lambda a: {"status": "failed", "reason": "stopped"} if a["op"] == "walk_to" else orig(a)
agent = RT.Agent(fb, None, dict(W))
t_start = time.time()
for _ in range(30):                       # ~3 s of decide() calls at full speed
    agent.observe(); agent.decide(); agent.ex.tick()
walks = [a[0] for m, a in fb.sent if a and a[0]["op"] == "walk_to"]
check("a failing routine backs off (not one retry per decide): <= 2 walks in a burst", len(walks) <= 2, str(len(walks)))
check("the failed target is remembered as blocked", len(agent.world.blocked) >= 1)
agent.next_start = 0
for _ in range(5):
    agent.observe(); agent.decide(); agent.ex.tick()
walks2 = [a[0] for m, a in fb.sent if a and a[0]["op"] == "walk_to"]
check("the next explore avoids the blocked spot", len(walks2) > len(walks)
      and (walks2[-1]["x"], walks2[-1]["y"]) != (walks[0]["x"], walks[0]["y"]), str(walks2[-2:]))

# explore prefers a real door in an unvisited cell over a blind point
st = base_state()
st["vision"]["exits"] = [{"x": 112, "y": 205, "z": 0, "type": "door", "open": False, "locked": False}]
w = World(); w.observe(st)
check("explore targets a door in view (an unvisited cell) first", w.explore_target(st)[:2] == (112, 205),
      str(w.explore_target(st)))

# a container whose search FAILS is not retried forever
st = base_state()
st["vision"]["containers"] = [{"x": 103, "y": 200, "z": 0, "type": "fridge", "n": 2, "searched": False},
                              {"x": 108, "y": 202, "z": 0, "type": "crate", "n": 1, "searched": False}]
fb = FakeBridge(st)
orig = fb.apply
fb.apply = lambda a: ({"status": "failed", "reason": "unreachable"}
                      if a["op"] == "search_container" and a["x"] == 103 else orig(a))
agent = RT.Agent(fb, None, dict(W))
drive(agent, 20)
tried = [a[0]["x"] for m, a in fb.sent if a and a[0]["op"] == "search_container"]
check("an unreachable container is tried once, then the next one", tried.count(103) == 1 and 108 in tried, str(tried))

# no containers -> explore
st = base_state()
fb = FakeBridge(st)
agent = RT.Agent(fb, None, dict(W))
drive(agent, 6)
first = fb.sent[0][1][0]
check("nothing to loot -> walks 15 tiles to explore", first["op"] == "walk_to"
      and abs(abs(first["x"] - 100) + abs(first["y"] - 200)) >= 10, str(first))

# thirsty with water carried -> drinks
st = base_state(self__stats={"hunger": 0.0, "thirst": 0.7})
st["inventory"] = [{"id": "Base.WaterBottle", "n": 1, "water": 1.0}]
fb = FakeBridge(st)
agent = RT.Agent(fb, None, dict(W))
drive(agent, 4)
check("thirsty with water carried -> 'drink' first", fb.sent and fb.sent[0][1][0]["op"] == "drink", str(fb.sent[:2]))

# reflex has the wheel: rejected reflex_active -> resent, routine unaware
st = base_state(self__stats={"hunger": 0.0, "thirst": 0.7})
st["inventory"] = [{"id": "Base.WaterBottle", "n": 1, "water": 1.0}]
fb = FakeBridge(st)
fb.reject_reflex = 2
tmp2 = tempfile.mkdtemp()
agent = RT.Agent(fb, tmp2, dict(W), os.path.join(tmp2, "a.jsonl"))
for _ in range(40):
    agent.observe(); agent.decide(); agent.ex.tick()
    if agent.ex.retry_at:
        agent.ex.retry_at = time.time() - 0.01            # fast-forward the 1 s wait
drinks = [a for m, a in fb.sent if a and a[0]["op"] == "drink"]
ends = [json.loads(l) for l in open(os.path.join(tmp2, "a.jsonl"), encoding="utf-8")]
ends = [l for l in ends if l["kind"] == "routine_end"]
check("reflex_active twice -> the SAME drink is resent until accepted", len(drinks) == 3
      and fb.st["self"]["stats"]["thirst"] == 0.0, str(len(drinks)))
check("...and the routine never saw the rejection (no failed find_water routine)",
      not any(e["goal"] == "find_water" and e["ok"] is False for e in ends), str(ends[:2]))
check("...and no pointless abort of the finished drink", not any(m == "abort" for m, a in fb.sent),
      str([m for m, a in fb.sent]))

# timeout -> the routine is told it failed
st = base_state(self__stats={"hunger": 0.0, "thirst": 0.7})
st["inventory"] = [{"id": "Base.WaterBottle", "n": 1, "water": 1.0}]
fb = FakeBridge(st); fb.silent = True
agent = RT.Agent(fb, None, dict(W))
agent.observe(); agent.observe(); agent.decide()
seq, acts, _ = agent.ex.pending
agent.ex.pending = (seq, acts, time.time() - RT.CMD_TIMEOUT_S - 1)
agent.ex.tick()
check("no ack within the timeout -> routine resumed with failed 'agent_timeout', routine ended",
      agent.ex.done and agent.ex.result is False)
# live (no-clear check 1): a hung search was never aborted; every later command
# queued behind it and timed out too -- 5 minutes stuck at full health
check("...and the hung command is ABORTED in the game first", any(m == "abort" for m, a in fb.sent),
      str([m for m, a in fb.sent]))

# PLAN 4.1: every run ends with its stuck / thrash metrics in the log and run_metrics.json
d = tempfile.mkdtemp()
lp = os.path.join(d, "agent.jsonl")
agent = RT.Agent(FakeBridge(base_state()), None, dict(W), lp)
for i in range(5):
    agent.log("summary", hp=100, dead=False, age_h=100 + i * 0.1)
    agent.log("ack", status="completed", seq=i)
agent.log_run_metrics()
agent.log_f.close()
last = json.loads(open(lp, encoding="utf-8").read().strip().splitlines()[-1])
check("the run's last log line is run_metrics, with all three gate numbers",
      last["kind"] == "run_metrics" and {"stuck_fraction", "longest_stuck_game_min", "switches_per_game_h_worst_3h"} <= set(last),
      str(last))
check("...and run_metrics.json is written next to the log", os.path.exists(os.path.join(d, "run_metrics.json")))

# goal change aborts the in-flight command
st = base_state()
st["vision"]["containers"] = [{"x": 103, "y": 200, "z": 0, "type": "fridge", "n": 2, "searched": False}]
fb = FakeBridge(st); fb.silent = True
agent = RT.Agent(fb, None, dict(W))
agent.observe(); agent.observe(); agent.decide()
fb.st["vision"]["zombies_within_30"] = 25
agent.observe(); agent.observe(); agent.decide()
check("flee interrupts: an 'abort' is sent for the in-flight command, then run_to",
      [m for m, a in fb.sent][-2:] == ["abort", "enqueue"] and fb.sent[-1][1][0]["op"] == "run_to",
      str([(m, a and a[0]["op"]) for m, a in fb.sent]))

# live run 3: thirsty, no water carried, a sink in view -> drink there, then fill
st = base_state(self__stats={"hunger": 0.0, "thirst": 0.7})
st["vision"]["water"] = [{"x": 104, "y": 198, "z": 0, "litres": 20.0, "tainted": False}]
fb = FakeBridge(st)
agent = RT.Agent(fb, None, dict(W))
drive(agent, 6)
ops = [a[0] for m, a in fb.sent if a]
check("thirsty, no water, a clean sink in view -> drink AT the sink, then fill_water there",
      ops[:2] and ops[0] == {"op": "drink", "x": 104, "y": 198, "z": 0} and ops[1]["op"] == "fill_water", str(ops[:3]))
st = base_state(self__stats={"hunger": 0.0, "thirst": 0.7})
st["vision"]["water"] = [{"x": 104, "y": 198, "z": 0, "litres": 20.0, "tainted": True}]
fb = FakeBridge(st)
agent = RT.Agent(fb, None, dict(W))
U.WATER_TACTIC = "orig"
drive(agent, 4)
check("a TAINTED sink is not used (orig)", not any(a and a[0]["op"] == "drink" and "x" in a[0] for m, a in fb.sent),
      str(fb.sent[:2]))
st = base_state(self__stats={"hunger": 0.0, "thirst": 0.7})
st["vision"]["water"] = [{"x": 104, "y": 198, "z": 0, "litres": 20.0, "tainted": True}]
fb = FakeBridge(st)
agent = RT.Agent(fb, None, dict(W))
U.WATER_TACTIC = "taint"
drive(agent, 4)
check("...taint (#60 default): thirst 0.7, only it near -> drunk with allow_tainted",
      any(a and a[0] == {"op": "drink", "x": 104, "y": 198, "z": 0, "allow_tainted": True} for m, a in fb.sent),
      str(fb.sent[:2]))

# live run 3: 31 of 32 containers unreachable behind closed doors
st = base_state()
st["vision"]["containers"] = [{"x": 110, "y": 205, "z": 0, "type": "counter", "n": 3, "searched": False}]
st["vision"]["exits"] = [{"x": 108, "y": 203, "z": 0, "type": "door", "open": False, "locked": False}]
fb = FakeBridge(st)
fb.box_items = {"110,205": [("Base.Apple", {"Food"})]}
calls = {"n": 0}
orig = fb.apply
def apply_locked(a):
    if a["op"] == "search_container":
        calls["n"] += 1
        if calls["n"] == 1:
            return {"status": "failed", "reason": "unreachable (walk stopped)"}
    return orig(a)
fb.apply = apply_locked
agent = RT.Agent(fb, None, dict(W))
drive(agent, 10)
ops = [a[0]["op"] for m, a in fb.sent if a]
check("unreachable container -> open the nearest closed door, then search again",
      ops[:3] == ["search_container", "open_door", "search_container"], str(ops[:4]))
check("...and loot it", "Base.Apple" in [i["id"] for i in fb.st["inventory"]])

# user (live): a locked door, and Tom never tried the windows
def window_case(win):
    st = base_state()
    st["vision"]["containers"] = [{"x": 110, "y": 205, "z": 0, "type": "counter", "n": 3, "searched": False}]
    st["vision"]["exits"] = [{"x": 108, "y": 203, "z": 0, "type": "door", "open": False, "locked": True},
                             dict({"x": 111, "y": 203, "z": 0, "type": "window", "open": False, "locked": False,
                                   "barricaded": False, "smashed": False, "glass_removed": False}, **win)]
    fb = FakeBridge(st)
    fb.box_items = {"110,205": [("Base.Apple", {"Food"})]}
    calls = {"n": 0}
    orig = fb.apply
    def ap(a):
        if a["op"] == "search_container":
            calls["n"] += 1
            if calls["n"] == 1:
                return {"status": "failed", "reason": "unreachable (walk stopped)"}
        if a["op"] == "clear_glass" and win.get("_glass_drop"):
            fb.st["vision"]["exits"][1]["glass_removed"] = True      # the glass IS gone...
            return {"status": "failed", "reason": "dropped_from_queue"}   # ...but the ack says failed
        if a["op"] in ("open_door", "smash_window", "clear_glass", "climb_window"):
            if a["op"] == "open_door" and win.get("_stuck"):
                return {"status": "failed", "reason": "locked (smash_window it)"}
            return {"status": "completed"}
        return orig(a)
    fb.apply = ap
    agent = RT.Agent(fb, None, dict(W))
    drive(agent, 14)
    return [a[0]["op"] for m, a in fb.sent if a], fb
ops, fb = window_case({"open": True})
check("locked door, OPEN window -> climb straight in, then search", ops[:3] == ["search_container", "climb_window",
      "search_container"] and "Base.Apple" in [i["id"] for i in fb.st["inventory"]], str(ops[:5]))
ops, _ = window_case({})
check("closed window -> open it, climb, search", ops[:4] == ["search_container", "open_door", "climb_window",
      "search_container"], str(ops[:5]))
ops, _ = window_case({"_stuck": True})
check("window will not open -> smash it, CLEAR THE GLASS, climb, search",
      ops[:6] == ["search_container", "open_door", "smash_window", "clear_glass", "climb_window", "search_container"],
      str(ops[:7]))
ops, _ = window_case({"locked": True})
check("window known locked -> smash without trying to open", ops[:5] == ["search_container", "smash_window",
      "clear_glass", "climb_window", "search_container"], str(ops[:6]))
ops, _ = window_case({"smashed": True, "glass_removed": True})
check("already smashed and cleared -> just climb", ops[:3] == ["search_container", "climb_window",
      "search_container"], str(ops[:4]))
# live (user): Tom cleared the glass, the ack said dropped_from_queue, and he
# walked back to the locked door instead of climbing in
ops, _ = window_case({"locked": True, "_glass_drop": True})
check("clear_glass 'failed' but the state shows the glass gone -> climbs in anyway",
      ops[:5] == ["search_container", "smash_window", "clear_glass", "climb_window", "search_container"], str(ops[:6]))
ops, _ = window_case({"barricaded": True})
check("barricaded window -> not used", "climb_window" not in ops and "smash_window" not in ops, str(ops[:5]))

# live run 2: 30 bare-hand attacks with a weapon in the bag
st = base_state()
st["vision"]["zombies"] = [{"id": 7, "x": 102, "y": 200.5, "dist": 1.5}]
st["inventory"] = [{"id": "Base.Crowbar", "n": 1, "weapon": True}]
ctx = R.Ctx(World()); ctx.state = st
g = R.fight_zombies(ctx)
first = next(g)
check("fight_zombies equips a carried weapon BEFORE swinging (live bug)",
      first == [{"op": "equip", "item": "Base.Crowbar", "slot": "primary"}], str(first))
st["self"]["equipped"]["primary"] = "Base.Crowbar"
second = g.send([{"status": "completed"}])
check("...then attacks the nearest zombie", second[0]["op"] == "attack" and second[0]["target"] == 7, str(second))

# user (live): downed zombies got back up; a zombie behind a door was "fought"
st = base_state()
st["vision"]["zombies"] = [{"id": 8, "x": 102, "y": 200.5, "dist": 1.5, "prone": True, "reach": True}]
st["self"]["equipped"]["primary"] = "Base.Crowbar"
ctx = R.Ctx(World()); ctx.state = st
first = next(R.fight_zombies(ctx))
check("fight_zombies: a DOWNED zombie -> 'stomp' it", first[0]["op"] == "stomp" and first[0]["target"] == 8, str(first))
st["vision"]["zombies"] = [{"id": 9, "x": 102, "y": 200.5, "dist": 1.5, "reach": False}]
f = U.features(st, World())
check("a zombie behind a wall/door (reach false) is not counted as near", f["near10"] == 0 and f["near6"] == 0, str(f))

# live (30-min check): 4.3 over the limit, 140 takes failed 'no room'
def heavy_state():
    st = base_state()
    st["self"]["carry"], st["self"]["carry_max"] = 14.0, 12.0
    st["self"]["equipped"]["primary"] = "Base.Crowbar"
    st["inventory"] = [
        {"id": "Base.Tshirt_BusinessSpiffo", "n": 1, "weight": 0.5, "in": "worn"},
        {"id": "Base.Crowbar", "n": 1, "weight": 2.0, "weapon": True, "in": "worn"},
        {"id": "Base.Axe", "n": 1, "weight": 3.0, "weapon": True, "cond": 9},
        {"id": "Base.TirePump", "n": 1, "weight": 2.0},
        {"id": "Base.Spoon", "n": 2, "weight": 0.5},
        {"id": "Base.SewingKit", "n": 1, "weight": 2.5},
        {"id": "Base.WaterBottle", "n": 1, "weight": 1.0, "water": 0.8},
        {"id": "Base.Bandage", "n": 2, "weight": 0.2, "bandage": True},
        {"id": "Base.TinnedBeans", "n": 6, "weight": 3.6, "food": True},
    ]
    st["vision"]["containers"] = [{"x": 103, "y": 200, "z": 0, "type": "counter", "n": 2, "searched": False}]
    return st
st = heavy_state()
ctx = R.Ctx(World()); ctx.state = st; ctx.world.observe(st)
j = [i["id"] for i, _ in R.junk(ctx)]
check("junk: never worn/held items, water or bandages", not ({"Base.Tshirt_BusinessSpiffo", "Base.Crowbar",
      "Base.WaterBottle", "Base.Bandage"} & set(j)), str(j))
check("junk: a second weapon (the held crowbar is kept), the tire pump, spoons, sewing kit -- heaviest first",
      j[:4] == ["Base.Axe", "Base.SewingKit", "Base.TirePump", "Base.Spoon"], str(j))
check("junk: food only past 4 items, and last", j[-1] == "Base.TinnedBeans", str(j))
g = R.loot(ctx, R.LOOT_TAGS)
first = next(g)
check("overloaded (14/12) -> the loot routine DROPS JUNK before anything else",
      first[0]["op"] == "drop_items" and "Base.Axe" in first[0]["filter"]["items"], str(first))
f = U.features(st, ctx.world)
check("overloaded with full bags -> looting is not damped (it starts by dropping)",
      f["overloaded"] and U.urgencies(f)["loot_building"] > 0.25, str(U.urgencies(f)["loot_building"]))
fb = FakeBridge(heavy_state())
fb.box_items = {"103,200": [("Base.Apple", {"Food"})]}
agent = RT.Agent(fb, None, {g: (1.0 if g == "loot_building" else 0.0) for g in U.GOALS})
drive(agent, 12)
sent = [a[0] for m, a in fb.sent if a]
takes = [a for a in sent if a["op"] == "take_items"]
check("after dropping, carry is at or under 70 % of the limit",
      fb.st["self"]["carry"] <= 0.70 * 12 + 1e-6, str(fb.st["self"]["carry"]))
check("take_items asks only for what fits (max_weight = room) and no second weapon",
      takes and 0 < takes[0]["filter"]["max_weight"] <= 12 - fb.st["self"]["carry"] + 1e-6
      and "Weapon" not in takes[0]["filter"]["tags"], str(takes[:1]))
check("...and no bag tag dropped from needs: no bag carried -> 'Bag' still wanted",
      takes and "Bag" in takes[0]["filter"]["tags"], str(takes[:1]))
check("6 food carried -> food still wanted, at most 2 more items per take",
      takes and "Food" in takes[0]["filter"]["tags"] and takes[0]["filter"]["max_count"] == 2, str(takes[:1]))
# live (flee check): looted food then dropped it 7 times in 30 min (18.5 kg)
st = heavy_state()
st["inventory"][-1]["n"] = 8
ctx = R.Ctx(World()); ctx.state = st
check("8 food items carried -> stop looting food (Water/Bandage still wanted)",
      R.take_tags(ctx, R.LOOT_TAGS) == ["Water", "Bandage", "Bag", "Rag"], str(R.take_tags(ctx, R.LOOT_TAGS)))
check("...and find_food with enough food carried takes nothing", R.take_tags(ctx, ["Food"]) == [])

# soak 4 life 2: bled out over 10 min with 0 bandages (user: rip cloth)
st = base_state(); st["self"]["equipped"]["primary"] = "Base.Bat"
ctx = R.Ctx(World()); ctx.state = st
check("no bandages, no cloth -> Rag looted", "Rag" in R.take_tags(ctx, R.LOOT_TAGS))
st["inventory"] = [{"id": "Base.Bandage", "n": 4, "bandage": True}]
check("...4 bandages carried -> no more cloth", "Rag" not in R.take_tags(ctx, R.LOOT_TAGS))
st["inventory"] = [{"id": "Base.Tshirt_White", "n": 2, "rag": True}]
check("...2 rippable items carried -> no more cloth", "Rag" not in R.take_tags(ctx, R.LOOT_TAGS))
st = base_state(); st["self"]["body"] = [{"part": "Hand_L", "bleeding": True, "bandaged": False}]
st["inventory"] = [{"id": "Base.Tshirt_White", "n": 1, "rag": True}]
f = U.features(st, None)
check("wounded, no bandage but a rippable shirt -> heal_self scores (bleeding: 0.9 when calm)", U.urgencies(f)["heal_self"] >= 0.8,
      str(U.urgencies(f)["heal_self"]))
ctx = R.Ctx(World()); ctx.state = st
g = R.heal_self(ctx)
a1 = next(g)
a2 = g.send([{"status": "completed"}])
check("heal_self with only cloth -> rip, THEN bandage", a1 == [{"op": "rip"}] and a2 == [{"op": "bandage"}], str((a1, a2)))
st["inventory"] = []
st["vision"]["exits"] = [{"type": "window", "x": 104, "y": 200, "z": 0, "curtains": True}]
g = R.heal_self(ctx)
a1 = next(g)
check("...no cloth at all but curtains in view -> take_curtain first",
      a1[0]["op"] == "take_curtain" and a1[0]["x"] == 104, str(a1))
st["inventory"] = [{"id": "Base.Sheet", "n": 1, "rag": True}]
a2 = g.send([{"status": "completed"}])
check("...then rip the sheet", a2 == [{"op": "rip"}], str(a2))
st = base_state(); st["vision"]["exits"] = []
ctx = R.Ctx(World()); ctx.state = st
g = R.heal_self(ctx)
try:
    next(g); done = False
except StopIteration as e:
    done = e.value is False
check("...nothing to make bandages from -> heal_self ends False, sends nothing", done)

# user (live): wearing a dirty rag with clean ones carried -- dirty heals nothing
st = base_state(); st["self"]["body"] = [{"part": "Hand_L", "scratched": True, "bandaged": True, "bandage_dirty": True}]
st["inventory"] = [{"id": "Base.RippedSheets", "n": 2, "bandage": True}]
f = U.features(st, None)
check("dirty bandage on, clean ones carried, calm -> heal_self scores", U.urgencies(f)["heal_self"] == 0.6, str(U.urgencies(f)))
ctx = R.Ctx(World()); ctx.state = st
g = R.heal_self(ctx)
a1 = next(g)
check("...heal_self swaps it: bandage replace", a1 == [{"op": "bandage", "replace": True}], str(a1))
st["inventory"] = [{"id": "Base.RippedSheetsDirty", "n": 3, "bandage": True, "dirty": True}]
f = U.features(st, None)
check("...only DIRTY rags carried (and no cloth) -> no swap wanted", U.urgencies(f)["heal_self"] == 0.0, str(U.urgencies(f)))
ctx = R.Ctx(World()); ctx.state = st
check("dirty rags do not count as bandages to loot for", R.bandage_count(ctx) == 0)
st["inventory"].append({"id": "Base.Tshirt_White", "n": 1, "rag": True})
g = R.heal_self(ctx)
a1 = next(g)
a2 = g.send([{"status": "completed"}])
check("...dirty rags + a cotton shirt -> rip it, then swap", a1 == [{"op": "rip"}] and a2 == [{"op": "bandage", "replace": True}],
      str((a1, a2)))

# loop check 5: unarmed all run (119 shoves, 6 deaths) -> a plank or a pan will do
st = base_state()
ctx = R.Ctx(World()); ctx.state = st
check("unarmed, nothing carried -> loots real weapons AND stand-ins", {"Weapon", "Makeshift"} <= set(R.take_tags(ctx, R.LOOT_TAGS)))
st["inventory"] = [{"id": "Base.Plank", "n": 1, "makeshift": True}]
check("...a plank carried -> no more stand-ins, still wants a real one",
      "Makeshift" not in R.take_tags(ctx, R.LOOT_TAGS) and "Weapon" in R.take_tags(ctx, R.LOOT_TAGS))
st["self"]["equipped"]["primary"] = "Base.Plank"; st["inventory"][0]["in"] = "worn"
check("...HOLDING the plank -> still wants a real one", "Weapon" in R.take_tags(ctx, R.LOOT_TAGS))
st["self"]["equipped"]["primary"] = None; st["inventory"][0].pop("in")
acts = next(R.arm(ctx))
check("...arm equips the plank when nothing better is carried", acts == [{"op": "equip", "item": "Base.Plank", "slot": "primary"}], str(acts))
w = World()
w.observe(dict(base_state(), events=[{"t": "container", "x": 104, "y": 200, "z": 0, "n": 1, "items": "Base.Pan:1", "weapons": 0, "makeshift": 1},
                                     {"t": "container", "x": 130, "y": 200, "z": 0, "n": 1, "items": "Base.Crowbar:1", "weapons": 1}]))
check("known_weapon: a real one 30 tiles off beats a pan 4 tiles off", w.known_weapon(base_state())["x"] == 130)

# loop check 7: no weapon in 86 containers (the server world is looted bare);
# Tom's own body still holds his old gear -> an unarmed Tom goes back for it
w = World()
st = base_state(); st["self"]["x"], st["self"]["y"] = 150.5, 200.5
w.observe(st)
dead = copy.deepcopy(st); dead["self"]["dead"] = True
w.observe(dead)
check("death recorded where Tom last stood alive", w.graves and w.graves[0]["x"] == 150.5, str(w.graves))
check("...not a target in the first 20 s (the state still shows him at the body)", w.nearest_grave(base_state()) is None)
w.graves[0]["t"] -= 30
check("...nor 30 s after (sprint v3: the crowd that killed him is still there)", w.nearest_grave(base_state()) is None)
w.graves[0]["t"] -= 600
check("...10 minutes after the death -> a target", w.nearest_grave(base_state()) is not None)
st2 = base_state()                          # respawned at 100,200: 50 tiles away, unarmed
ctx = R.Ctx(w); ctx.state = st2
g = R.fetch_weapon(ctx)
a1 = next(g)
check("...unarmed and nothing remembered -> walks back toward the body (a 25-tile leg)",
      a1[0]["op"] == "walk_to" and abs(a1[0]["x"] - 125) <= 1, str(a1))
a2 = g.send([{"status": "failed", "reason": "square_not_loaded"}])
check("...that square not loaded -> a shorter 12-tile leg", a2[0]["op"] == "walk_to" and abs(a2[0]["x"] - 112) <= 1, str(a2))
check("...and marks it, so it is not chased twice", w.nearest_grave(st2) is None)
st3 = base_state(); st3["self"]["equipped"]["primary"] = "Base.Crowbar"
w.graves[0]["reclaimed"] = False
ctx = R.Ctx(w); ctx.state = st3
try:
    acts = next(R.fetch_weapon(ctx))
except StopIteration:
    acts = None
check("...armed -> leaves it", acts is None, str(acts))

# SCORING_TEMPLATE regression scenario #9: overencumbered while fleeing -> drops items
st = heavy_state()
st["vision"]["zombies"] = [{"id": 1, "x": 105, "y": 200.5, "dist": 4.5, "reach": True}]
ctx = R.Ctx(World()); ctx.state = st
acts = next(R.flee_area(ctx))
check("#9: over the carry limit and fleeing -> DROP junk first", acts[0]["op"] == "drop_items", str(acts))
st2 = base_state(); st2["vision"]["zombies"] = st["vision"]["zombies"]
ctx = R.Ctx(World()); ctx.state = st2
acts = next(R.flee_area(ctx))
check("...not overloaded -> runs at once", acts[0]["op"] == "run_to", str(acts))

# live (loop check 1): one unreachable door retried for every container behind it
st = base_state()
st["vision"]["exits"] = [{"x": 104, "y": 203, "z": 0, "type": "door", "open": False, "locked": False}]
ctx = R.Ctx(World()); ctx.state = st
check("a closed door nearby -> nearest_door finds it", R.nearest_door(ctx, {"x": 105, "y": 205}) is not None)
ctx.world.block(104, 203)
check("...once it failed (blocked) -> not offered again", R.nearest_door(ctx, {"x": 105, "y": 205}) is None)

# SCORING_TEMPLATE regression scenario #12: chased, then out of sight -> keep going >= 40 tiles
w = World()
st = base_state()
st["vision"]["zombies"] = [{"id": 1, "x": 104, "y": 200.5, "dist": 3.5, "reach": True, "aware": True}]
w.observe(st)
check("#12: an aware zombie in an ordinary fight (no flee) is NOT a chase", w.chase is None)
st["events"] = [{"t": "reflex", "act": "flee", "why": "crowd"}]
w.observe(st)
check("...after a flee, the aware zombie is remembered as the chaser", w.chase and w.chase["x"] == 104)
st2 = base_state(); st2["self"]["x"] = 80.5                 # 23.5 tiles away, out of sight
st2["vision"]["containers"] = [{"x": 82, "y": 200, "z": 0, "type": "crate", "n": 3, "searched": False}]
w.observe(st2)
f = U.features(st2, w)
s_ = U.Selector(U.load_weights(None)).scores(f)
check("...23 tiles past it, a container right there -> still flee_area, not loot",
      max(s_, key=s_.get) == "flee_area", str(s_))
ctx = R.Ctx(w); ctx.state = st2
acts = next(R.flee_area(ctx))
check("...running AWAY from where the chaser was (west)", acts[0]["x"] < 80, str(acts))
st3 = base_state(); st3["self"]["x"] = 60.5
check("...44 tiles past it -> evading over", not w.evading(st3))
st4 = base_state(); st4["self"]["x"] = 80.5
st4["vision"]["zombies"] = [{"id": 2, "x": 84, "y": 200.5, "dist": 3.5, "reach": True, "aware": True}]
check("...a chaser still IN VIEW -> not 'evading' (the fight/flee rules decide; live: fled 23 of 30 min)",
      not w.evading(st4))

# INTENT (user): thirsty -> toward the water; zombies handled on the fly; then BACK to it.
# Each routine re-picked the nearest target from where Tom stood: a flee changed it.
st = base_state()
st["vision"]["containers"] = [{"x": 104, "y": 200, "z": 0, "type": "crate", "n": 3, "searched": False},
                              {"x": 92, "y": 200, "z": 0, "type": "crate", "n": 3, "searched": False}]
w = World(); w.observe(st)
ctx = R.Ctx(w); ctx.state = st
acts = next(R.loot(ctx, R.LOOT_TAGS))
check("intent: loot picks the nearest container (east, 104) and holds it", acts[0]["x"] == 104 and w.intents["container"]["x"] == 104,
      str((acts, w.intents)))
st2 = base_state(); st2["self"]["x"] = 90.5; st2["vision"]["containers"] = []     # a flee took him west: 92 is now nearest
ctx.state = st2
acts = next(R.loot(ctx, R.LOOT_TAGS))
check("...after a flee west (92 now 1.5 away, 104 13.5) -> still the held one, 104: no doubling back",
      acts[0]["op"] == "search_container" and acts[0]["x"] == 104, str(acts))
st3 = base_state(); st3["self"]["x"] = 74.5; st3["vision"]["containers"] = []     # 29.5 from it
ctx.state = st3
acts = next(R.loot(ctx, R.LOOT_TAGS))
check("...a flee left it 29.5 away -> a 20-tile leg TOWARD it first (not the nearer one)",
      acts[0]["op"] == "walk_to" and 93 <= acts[0]["x"] <= 95, str(acts))
st4 = base_state(); st4["vision"]["zombies"] = [{"id": i, "x": 106 + i * 0.5, "y": 202, "dist": 6, "reach": True} for i in range(6)]
st4["vision"]["containers"] = []
ctx.state = st4
acts = next(R.loot(ctx, R.LOOT_TAGS))
check("...the held one has gone HOT (6 zombies at it) -> dropped, the other one instead",
      acts[0]["x"] == 92 and w.intents["container"]["x"] == 92, str((acts, w.intents)))
# water held
w = World()
w.water = {"110,200,0": {"x": 110, "y": 200, "z": 0, "litres": 10}, "90,200,0": {"x": 90, "y": 200, "z": 0, "litres": 10}}
sw = base_state(); sw["self"]["x"] = 103.5
first = w.nearest_water(sw)
sw["self"]["x"] = 96.5                                                             # now nearer the west tap
check("water intent: the tap chosen first (east) is held after moving nearer the other", first["x"] == 110
      and w.nearest_water(sw)["x"] == 110, str(first))
w.water["110,200,0"]["litres"] = 0
check("...that tap runs dry -> the other one", w.nearest_water(sw)["x"] == 90)
# 3-hour check (20261202_004932): died of thirst 400+ tiles from ~30 remembered sources
def _run_water(ctx, walk_ok=True):
    gen, res, acts = R.find_water(ctx), None, []
    try:
        a = next(gen)
        while True:
            acts.append(a[0])
            if a[0]["op"] == "walk_to" and walk_ok:
                ctx.state["self"]["x"], ctx.state["self"]["y"] = a[0]["x"] + 0.5, a[0]["y"] + 0.5
            st_ = "completed" if (walk_ok or a[0]["op"] != "walk_to") else "failed"
            a = gen.send([{"status": st_, "reason": "" if walk_ok else "unreachable (walk stopped)"}])
    except StopIteration as e:
        res = e.value
    return res, acts

w = World(); w.water = {"500,200,0": {"x": 500, "y": 200, "z": 0, "litres": 50}}
ctx = R.Ctx(w); ctx.state = base_state(self__stats={"hunger": 0.0, "thirst": 0.9})
ctx.state["inventory"] = []
r1, a1 = _run_water(ctx)
check("far water: none within 40, a clean source 400 away -> walks TOWARD it (east)",
      a1 and a1[0]["op"] == "walk_to" and a1[0]["x"] > 110, str(a1[:2]))
check("...6 legs (120 tiles) closer, no block, the routine ends to walk on next time",
      r1 is False and 215 <= ctx.state["self"]["x"] <= 225 and not w.is_blocked(500, 200, within=1),
      str((r1, ctx.state["self"]["x"])))
for _ in range(3):
    r2, a2 = _run_water(ctx)
check("...later routines reach it and drink there", r2 is True and any(a["op"] == "drink" and a.get("x") == 500 for a in a2),
      str((r2, a2[-3:])))
w = World(); w.water = {"500,200,0": {"x": 500, "y": 200, "z": 0, "litres": 50}}
ctx = R.Ctx(w); ctx.state = base_state(self__stats={"hunger": 0.0, "thirst": 0.9}); ctx.state["inventory"] = []
r3, a3 = _run_water(ctx, walk_ok=False)
check("...the first leg fails (no progress) -> that source is blocked, as before", w.is_blocked(500, 200, within=1),
      str((r3, a3[:3])))
# a blind exploration waypoint is held, not re-picked from wherever he stands
w = World()
se = base_state(); se["self"]["x"], se["self"]["y"] = 8150.5, 11700.5
se["vision"]["exits"], se["vision"]["containers"] = [], []
t1 = w.explore_target(se)
se["self"]["x"] += 6
t2 = w.explore_target(se)
check("explore intent: a blind waypoint is held after moving 6 tiles (not a new direction)", t1 and t2 == t1, str((t1, t2)))
se["vision"]["exits"] = [{"type": "door", "x": int(se["self"]["x"]) + 8, "y": int(se["self"]["y"]), "z": 0}]
t3 = w.explore_target(se)
check("...a real door comes into view -> it takes over from the blind waypoint", t3 and t3[0] == int(se["self"]["x"]) + 8, str(t3))
check("Rosewood is a town anchor (with Muldraugh alone, a Rosewood Tom headed 3,400 tiles east)",
      "Rosewood" in __import__("world").TOWNS)

# WASH (user): 41 dirty rags -> the sink's Wash menu; a bottle only with spare water and no sink near
w = World()
w.water = {"110,200,0": {"x": 110, "y": 200, "z": 0, "litres": 50}}
st = base_state(); st["inventory"] = [{"id": "Base.RippedSheetsDirty", "n": 41, "bandage": True, "dirty": True},
                                      {"id": "Base.WaterBottle", "n": 1, "water": 2.0}]
ctx = R.Ctx(w); ctx.state = st
g = R.wash(ctx)
a1 = next(g)
check("wash: 41 dirty rags, a sink 10 tiles off -> washes AT the sink (Wash menu), not from the bottle",
      a1[0]["op"] == "wash_rags" and a1[0]["x"] == 110 and a1[0]["max"] == 50, str(a1))
st["inventory"][0]["n"] = 0
try:
    a2 = g.send([{"status": "completed"}]); more = True
except StopIteration:
    more = False
check("...all clean -> done", not more)
st2 = base_state(); st2["inventory"] = [{"id": "Base.RippedSheetsDirty", "n": 2, "bandage": True, "dirty": True}]
ctx2 = R.Ctx(w); ctx2.state = st2
try:
    next(R.wash(ctx2)); started = True
except StopIteration:
    started = False
check("...only 2 dirty -> not worth it", not started)
st3 = copy.deepcopy(st); st3["inventory"][0]["n"] = 41
st3["vision"]["zombies"] = [{"id": 1, "x": 105, "y": 200, "dist": 5, "reach": True}]
ctx3 = R.Ctx(w); ctx3.state = st3
try:
    next(R.wash(ctx3)); started = True
except StopIteration:
    started = False
check("...a zombie in view -> not now", not started)
# sprint v15: 19 tries at a fixture holding 0.4-1.4 (4 a rag) while piped sinks held 10000
w3 = World()
w3.water = {"103,200,0": {"x": 103, "y": 200, "z": 0, "litres": 1.4},
            "115,200,0": {"x": 115, "y": 200, "z": 0, "litres": 10000}}
st5 = copy.deepcopy(st); st5["inventory"][0]["n"] = 20; st5["vision"]["zombies"] = []
ctx5 = R.Ctx(w3); ctx5.state = st5
a5 = next(R.wash(ctx5))
check("wash: a near-dry fixture (1.4) nearer, a piped sink (10000) further -> the piped sink",
      a5[0]["op"] in ("wash_rags", "walk_to") and a5[0]["x"] in (115,) or (a5[0]["op"] == "walk_to"), str(a5))
check("...(the fixture is never the wash target)", a5[0].get("x") != 103, str(a5))
# no clean water near: spare carried water only
w2 = World()
st4 = copy.deepcopy(st); st4["inventory"][0]["n"] = 41; st4["inventory"][1]["water"] = 3.0
ctx4 = R.Ctx(w2); ctx4.state = st4
a4 = next(R.wash(ctx4))
check("no sink near, 3 L carried -> washes from the bottle, keeping 1 L for drinking",
      a4[0]["op"] == "wash_rags" and "x" not in a4[0] and a4[0]["keep"] == 1.0, str(a4))
st4["inventory"][1]["water"] = 1.2
try:
    next(R.wash(R.Ctx(w2) if False else ctx4)); started = True
except StopIteration:
    started = False
check("...only 1.2 L carried (0.2 spare) -> no washing (user: extra water only)", not started)

# SCORING_TEMPLATE regression scenario #13: >= 6 zombies outside the target -> do not enter, re-target
st = base_state()
st["vision"]["containers"] = [{"x": 104, "y": 200, "z": 0, "type": "crate", "n": 3, "searched": False},
                              {"x": 92, "y": 200, "z": 0, "type": "crate", "n": 3, "searched": False}]
st["vision"]["zombies"] = [{"id": i, "x": 108 + i * 0.5, "y": 203, "dist": 9, "reach": True} for i in range(6)]
w = World(); w.observe(st)
ctx = R.Ctx(w); ctx.state = st
acts = next(R.loot(ctx, R.LOOT_TAGS))
check("#13: 6 zombies around the nearest container -> searches the OTHER one", acts[0]["op"] == "search_container"
      and acts[0]["x"] == 92, str(acts))
st["vision"]["zombies"] = st["vision"]["zombies"][1:]     # id 0 (8 tiles off, in plain view) has gone
w.clear_intent("container")          # (the first call committed to 92: a held target -- see INTENT tests)
w.observe(st)                        # the 6th is gone from view: forgotten (zombie map)
check("...5 zombies -> the nearest is not hot", not R.hot(ctx, {"x": 104, "y": 200, "z": 0}))
acts = next(R.loot(R.Ctx(w) if False else ctx, R.LOOT_TAGS))
check("...but 5 remembered by it make the empty one (8 tiles) the cheaper (Issue 4: 4 + 4*5 > 8)",
      acts[0]["x"] == 92, str(acts))

# live (footwork check 1): every blind exploration point was blocked by old
# failed walks -> explore_target None -> Tom stood still 9+ minutes (470 s stuck)
import world as WM
st = base_state()
w = World()
for k in range(8):
    for r in (15,):
        a_ = k * math.pi / 4
        w.block(100.5 + r * math.cos(a_), 200.5 + r * math.sin(a_))
check("all 8 points 15 tiles out blocked -> still somewhere to go (a farther ring)", w.explore_target(st) is not None,
      str(w.explore_target(st)))
w2 = World()
w2.blocked["110,200"] = time.time() - WM.BLOCK_TTL_S - 1
check("a block older than BLOCK_TTL_S has expired", not w2.is_blocked(110, 200))
w2.block(110, 200)
check("...a fresh one still blocks", w2.is_blocked(110, 200))

# live (3rd footwork check): fresh spawns bled out (~2 health/s), nothing to bandage with
st = base_state(); st["self"]["body"] = [{"part": "Hand_L", "bleeding": True, "bandaged": False}]
st["vision"]["zombies_within_30"] = 9
f = U.features(st, None)
check("BLEEDING, nothing carried, nothing within 10 (a crowd further out) -> heal_self 0.9",
      U.urgencies(f)["heal_self"] == 0.9, str(U.urgencies(f)))
st_ = copy.deepcopy(st); st_["vision"]["zombies"] = [{"id": 1, "x": 106, "y": 200.5, "dist": 6, "reach": True}]
check("...and still 0.9 with a zombie at 6 tiles (live: heal/loot flipped 31 times as zombies came and went)",
      U.urgencies(U.features(st_, None))["heal_self"] == 0.9)
ctx = R.Ctx(World()); ctx.state = st
g = R.heal_self(ctx)
a1 = next(g); a2 = g.send([{"status": "completed"}])
st["inventory"] = [{"id": "Base.RippedSheets", "n": 2, "bandage": True}]
a3 = g.send([{"status": "completed"}])
check("...strip a worn shirt, rip it, bandage", (a1, a2, a3) == ([{"op": "strip"}], [{"op": "rip"}], [{"op": "bandage"}]),
      str((a1, a2, a3)))
st = base_state(); st["self"]["body"] = [{"part": "Hand_L", "scratched": True, "bandaged": False}]
ctx = R.Ctx(World()); ctx.state = st
g = R.heal_self(ctx)
try:
    acts = next(g)
except StopIteration:
    acts = None
check("...only SCRATCHED (not bleeding), nothing carried -> keeps his clothes on", acts is None, str(acts))

# soak 4: unarmed for 60 min (4 deaths) while searched containers held a crowbar
st = base_state()
w = World()
w.observe(dict(st, events=[{"t": "container", "x": 110, "y": 200, "z": 0, "n": 2,
                            "items": "Base.Crowbar:1,Base.Apple:1", "weapons": 1}]))
check("world remembers a searched container that held a real weapon",
      w.known_weapon(st) and w.known_weapon(st)["x"] == 110)
ctx = R.Ctx(w); ctx.state = st
g = R.loot_building(ctx)
acts = next(g)
check("unarmed + a remembered weapon -> loot_building fetches it FIRST (take_items Weapon there)",
      acts[0]["op"] == "take_items" and acts[0]["x"] == 110 and acts[0]["filter"]["tags"] == ["Weapon", "Makeshift"], str(acts))
g.send([{"status": "failed", "reason": "nothing_matched"}])
check("...and forgets it whatever happened (no chasing a weapon that is gone)", w.known_weapon(st) is None)
st2 = base_state(); st2["self"]["equipped"]["primary"] = "Base.BaseballBat"
w2 = World()
w2.observe(dict(st2, events=[{"t": "container", "x": 110, "y": 200, "z": 0, "n": 1, "items": "Base.Crowbar:1", "weapons": 1}]))
ctx = R.Ctx(w2); ctx.state = st2
acts = next(R.loot_building(ctx))
check("...armed -> does not go back for it", not (acts[0]["op"] == "take_items" and acts[0].get("x") == 110), str(acts))
st3 = base_state(); w3 = World()
w3.observe(dict(st3, events=[{"t": "container", "x": 300, "y": 200, "z": 0, "n": 1, "items": "Base.Crowbar:1", "weapons": 1}]))
check("...one 200 tiles away is too far to remember as a target", w3.known_weapon(st3) is None)

# flee direction
st = base_state()
st["vision"]["zombies"] = [{"id": 1, "x": 105, "y": 200.5, "dist": 4.5}]
ctx = R.Ctx(World()); ctx.state = st
acts = next(R.flee_area(ctx))
check("flee runs away from the zombies (zombie at +x -> target x < Tom)", acts[0]["x"] < 100, str(acts))

# world model persists across a reconnect
p = os.path.join(tempfile.mkdtemp(), "world.json")
w = World(p); w.observe(st := base_state()); w.mark_searched({"x": 1, "y": 2, "z": 0}); w.save()
w2 = World(p)
check("world model reloads across a restart (searched containers, visited cells)",
      w2.containers.get("1,2,0", {}).get("searched") and len(w2.visited) == 1)

# soak 1: on a highway 350 tiles from town with nothing in view, Tom
# explored AWAY from town until he died of thirst
import math as _m
from world import TOWNS
st = base_state(); st["self"]["x"], st["self"]["y"] = 11117.5, 9451.5
st["vision"]["exits"], st["vision"]["containers"] = [], []
w = World()
t = w.explore_target(st)
town = TOWNS["Muldraugh"]
d0 = _m.hypot(town[0] - 11117.5, town[1] - 9451.5)
check("nothing in view, far from town -> the explore waypoint is closer to town",
      t and _m.hypot(town[0] - t[0], town[1] - t[1]) < d0 - 10, str(t))
w.containers["11000,9451,0"] = {"x": 11000, "y": 9451, "z": 0, "n": 3, "searched": False}
t = w.explore_target(st)
check("...but a remembered unsearched container beyond view comes first (heads west along y)",
      t and t[0] < 11117 and abs(t[1] - 9451) <= 1, str(t))
st["self"]["x"], st["self"]["y"] = town[0] + 5.5, town[1] + 5.5
w = World()
t = w.explore_target(st)
check("inside town -> local blind explore, not a pull to the centre",
      t is not None and _m.hypot(t[0] - st["self"]["x"], t[1] - st["self"]["y"]) > 10, str(t))

# soak 1: WinError 5 on os.replace while the game held cmd.json killed the agent
import bridge_io as _B
real, calls = _B.os.replace, []
def flaky(a, b):
    calls.append(1)
    if len(calls) <= 2:
        raise PermissionError(5, "Access is denied")
    return real(a, b)
tmpd = tempfile.mkdtemp(); tgt = os.path.join(tmpd, "cmd.json")
_B.os.replace = flaky
try:
    _B.write_atomic(tgt, '{"ok":1}')
finally:
    _B.os.replace = real
check("write_atomic retries a Windows 'Access is denied' replace", len(calls) == 3
      and open(tgt).read() == '{"ok":1}', str(len(calls)))

# a raising tick is logged and the loop continues
class Boom:
    n = 0
    k = 0
    def read_state(self):
        Boom.k += 1; st = base_state(); st["seq"] = Boom.k; return st
    def send(self, *a, **k):
        Boom.n += 1
        raise OSError("transient")
    def results(self, seq): return None
ag = RT.Agent(Boom(), None, dict(W))
ag.run(minutes=0.05)
check("a failed command write is resent, not left hanging (>= 2 sends in 3 s)",
      Boom.n >= 2, str(Boom.n))

# live: the agent started on the click-to-start screen, read the LAST run's
# state.json (unchanging), called it stale after 60 s and quit before Tom spawned
class Leftover:
    def __init__(self): self.st = base_state(); self.sent = []
    def read_state(self): return copy.deepcopy(self.st)          # same seq forever
    def send(self, actions, mode="enqueue"): self.sent.append(actions); return 1
    def results(self, seq): return None
lb = Leftover()
ag = RT.Agent(lb, None, dict(W))
ag.last_state_t = time.time() - 120          # as if two minutes of an unchanging file
for _ in range(5):
    ag.observe(); ag.decide(); ag.ex.tick()
check("a leftover state.json (never changes): no commands sent, not judged stale",
      lb.sent == [] and not getattr(ag, "live", False), str(lb.sent[:2]))
lb.st["seq"] += 1; ag.observe(); ag.decide()
check("...once it changes the agent is live and acts", getattr(ag, "live", False) and lb.sent, str(lb.sent[:1]))

# scenario #8 (live 20261211_030720_s1): the server restarted, the client was back
# 65 s later, but the agent had quit at 60 s stale. It waits now, then starts afresh.
class Restart:
    def __init__(self): self.st = base_state(); self.t0 = time.time(); self.sent = []
    def read_state(self):
        el = time.time() - self.t0
        if not (0.6 < el < 1.8):                 # frozen from 0.6 s to 1.8 s: the restart
            self.st["seq"] += 1
        return copy.deepcopy(self.st)
    def send(self, actions, mode="enqueue"): self.sent.append(actions); return len(self.sent)
    def results(self, seq): return None
old = (RT.STALE_WAIT_S, RT.STALE_STOP_S)
RT.STALE_WAIT_S, RT.STALE_STOP_S = 0.4, 5.0
rb = Restart(); ag = RT.Agent(rb, None, dict(W)); kinds = []
real_log = ag.log
ag.log = lambda kind, **kw: (kinds.append(kind), real_log(kind, **kw))
ag.run(minutes=0.04)
RT.STALE_WAIT_S, RT.STALE_STOP_S = old
check("state frozen for a restart -> waits (state_stale_wait), resumes (state_back), never stops stale",
      "state_stale_wait" in kinds and "state_back" in kinds and "stop" in kinds
      and kinds.count("stop") == 1, str([k for k in kinds if k in ("state_stale_wait", "state_back", "stop")]))
check("...and starts a routine afresh afterwards", "state_back" in kinds and any(
      k in ("goal", "cmd") for k in kinds[kinds.index("state_back"):]), str(kinds[-8:]))

# ---- Issue 4 (user 2026-12-03): a loose zombie map, fading over a game day or two,
# used when picking water / food / loot and when walking to them
import world as WM4
def _zs(pts, start=0):
    return [{"id": start + i, "x": x, "y": y, "dist": 5, "reach": True} for i, (x, y) in enumerate(pts)]
w = World()
st = base_state()
group = [(130 + (i % 3), 200 + (i // 3)) for i in range(6)]        # 6 by a sink 30 tiles east
st["self"]["x"], st["self"]["y"] = 124.5, 200.5
st["vision"]["zombies"] = _zs(group)
w.observe(st)
check("zombie map: 6 seen -> 6 remembered", len(w.zombies) == 6, str(len(w.zombies)))
st = base_state()                                   # Tom walks off west: out of the window
st["self"]["x"], st["self"]["y"] = 100.5, 200.5
w.observe(st)
check("...out of view they are still remembered (6.0 near the sink)",
      abs(w.zmap_near(131, 200) - 6.0) < 1e-6, str(w.zmap_near(131, 200)))
st["world"]["age_h"] = 100.0 + WM4.ZMAP_HALF_H; w.observe(st)
check("...one half-life (%d game h) later: weight 3.0" % WM4.ZMAP_HALF_H, abs(w.zmap_near(131, 200) - 3.0) < 1e-6)
st["world"]["age_h"] = 100.0 + 47.0; w.observe(st)
check("...47 game h: still there, faint", len(w.zombies) == 6 and w.zmap_near(131, 200) < 1.0, str(len(w.zombies)))
st["world"]["age_h"] = 100.0 + 48.1; w.observe(st)
check("...48.1 game h (user: 'a game day or two'): forgotten", w.zombies == {}, str(len(w.zombies)))
# seen again, then Tom comes back and the spot is in plain view, empty -> dropped
st = base_state(); st["self"]["x"] = 124.5; st["vision"]["zombies"] = _zs(group); w.observe(st)
st["vision"]["zombies"] = []; w.observe(st)
check("...the spot in plain view (window) and empty: dropped (moved or killed)", w.zombies == {}, str(len(w.zombies)))
st["vision"]["zombies"] = _zs(group); w.observe(st)
st["vision"]["zombies"] = _zs([(0, 0)] * WM4.ZMAP_VISION_CAP, start=100); w.observe(st)
check("...but not when the vision list is full (%d): some may be left out" % WM4.ZMAP_VISION_CAP,
      all(str(i) in w.zombies for i in range(6)))
# water: the nearer sink has the remembered crowd -> the farther clean one
w = World()
st = base_state(); st["self"]["x"] = 124.5; st["vision"]["zombies"] = _zs(group); w.observe(st)
st = base_state()
w.water = {"131,201,0": {"x": 131, "y": 201, "z": 0, "litres": 50, "tainted": False},
           "70,200,0": {"x": 70, "y": 200, "z": 0, "litres": 50, "tainted": False}}
src = w.nearest_water(st)
check("water: sink 31 tiles off with 6 remembered by it vs one 30 tiles the other way -> the quiet one",
      src and src["x"] == 70, str(src))
w.clear_intent("water"); w.water.pop("70,200,0")
src = w.nearest_water(st)
check("...the crowded sink when it is the only one (thirst beats it)", src and src["x"] == 131, str(src))
w.clear_intent("water")
w.zombies = {k: dict(v, x=v["x"] - 20) for k, v in w.zombies.items()}       # crowd now by a sink 10 off
w.water = {"111,201,0": {"x": 111, "y": 201, "z": 0, "litres": 50, "tainted": False},
           "63,200,0": {"x": 63, "y": 200, "z": 0, "litres": 50, "tainted": False}}
src = w.nearest_water(st)
check("...crowded sink 10 tiles off vs a quiet one 38 off -> the quiet one (a crowd >= %d is skipped)" % WM4.ZMAP_HOT,
      src and src["x"] == 63, str(src))
# walking: a leg through the remembered party turns; a clear one goes straight
w = World()
st = base_state(); st["self"]["x"] = 124.5; st["vision"]["zombies"] = _zs(group); w.observe(st)
st = base_state()
tx, ty, turn, th0, th = w.leg_toward(st, 160, 200, 20)
check("leg toward (160,200) with the party at (131,200) on the line -> zig-zags round it",
      turn != 0 and th < WM4.ZMAP_GROUP <= th0, str((tx, ty, turn, th0, th)))
tx, ty, turn, _, _ = w.leg_toward(st, 100, 240, 20)
check("...a leg south, nowhere near it -> straight", turn == 0 and (tx, ty) == (100, 220), str((tx, ty, turn)))
w.zombies = {k: dict(v, h=v["h"] - 2 * WM4.ZMAP_HALF_H) for k, v in w.zombies.items()}   # 1.5 left
tx, ty, turn, _, _ = w.leg_toward(st, 160, 200, 20)
check("...the same party seen 2 half-lives ago (weight 1.5) -> straight through (faded)", turn == 0, str(turn))
# approach() logs the detour and walks the turned leg
w = World()
st = base_state(); st["self"]["x"] = 124.5; st["vision"]["zombies"] = _zs(group); w.observe(st)
st = base_state()
ctx = R.Ctx(w); ctx.state = st; logs = []
ctx.log = lambda k, **kw: logs.append((k, kw))
a = next(R.approach(ctx, 160, 200, 0))
check("approach: first leg turned off the line to (160,200), zmap_detour logged",
      a[0]["op"] == "walk_to" and a[0]["y"] != 200 and logs and logs[0][0] == "zmap_detour", str((a, logs)))
st = base_state()
st["vision"]["zombies"] = [{"id": 900, "x": 96.5, "y": 200.5, "dist": 4, "reach": True, "aware": True}]
w.observe(st)                       # (the party at x 130 is 30 off: outside the window, kept)
ctx.state = st; logs.clear()
a = next(R.flee_area(ctx))
check("flee_area: chased from the west, party remembered 30 tiles east -> does not run due east into it",
      a[0]["op"] == "run_to" and abs(a[0]["y"] - 200) >= 5 and logs and logs[-1][0] == "zmap_flee_turn", str((a, logs[-1:])))
st["vision"]["zombies"][0]["x"] = 104.5          # chased from the east: west is clear
a = next(R.flee_area(ctx))
check("...chased from the east -> straight west, as before", a[0]["x"] < 90 and abs(a[0]["y"] - 200) <= 1, str(a))
# sprint s4 (gate #17 FAIL): flee straight away, then walk back to the water, 30 times
wf = World(); stf = base_state()
stf["vision"]["zombies"] = [{"id": 1, "x": 96.5, "y": 200.5, "dist": 4, "reach": True, "aware": True}]
wf.observe(stf); wf.set_intent("water", 100, 160, 0)
cf = R.Ctx(wf); cf.state = stf; lgf = []; cf.log = lambda k, **kw: lgf.append((k, kw))
a = next(R.flee_area(cf))
check("flee_area: chased from the west, water held 40 tiles north -> flees east-NORTH (away, and toward it)",
      a[0]["op"] == "run_to" and a[0]["x"] > 100 and a[0]["y"] <= 190 and any(k == "flee_toward" for k, _ in lgf),
      str((a, lgf)))
wf.clear_intent("water")
a = next(R.flee_area(cf))
check("...no held target -> straight away (east), as before", a[0]["x"] >= 115 and abs(a[0]["y"] - 200) <= 1, str(a))
wf.set_intent("water", 140, 200, 0)
a = next(R.flee_area(cf))
check("...water straight ahead (east) -> straight east", a[0]["x"] >= 115 and abs(a[0]["y"] - 200) <= 1, str(a))
wf.set_intent("water", 60, 200, 0)
a = next(R.flee_area(cf))
check("...water BEHIND the zombie (west) -> never back toward it: a sideways heading at most",
      a[0]["x"] > 100, str(a))

# ---- Issue 5 (user 2026-12-03): bait one zombie off a small group, dispatch it at a clear spot
def _fz(zs, mapz=None):
    st = base_state(); st["self"]["equipped"]["primary"] = "Base.Crowbar"
    st["vision"]["zombies"] = zs
    w = World(); w.game_h = 100.0
    for k, (x, y) in (mapz or {}).items():
        w.zombies[k] = {"x": x, "y": y, "z": 0, "h": 100.0}
    c = R.Ctx(w); c.state = st; lg = []
    c.log = lambda k, **kw: lg.append((k, kw))
    return c, lg
def _zz(i, x, y, **kw):
    return dict({"id": i, "x": x, "y": y, "dist": round(math.hypot(x - 100.5, y - 200.5), 2), "reach": True}, **kw)
c5, lg5 = _fz([_zz(1, 110.5, 200.5)])
g5 = R.fight_zombies(c5); a = next(g5)
check("bait: one unaware zombie 10 tiles off -> INCHES toward it (walk_to its square, inch 2.5), anchor here",
      a[0]["op"] == "walk_to" and a[0]["x"] == 110 and a[0].get("inch") == 2.5 and lg5[0][0] == "bait" and lg5[0][1]["anchor"] == "here",
      str((a, lg5)))
c5.state["vision"]["zombies"] = [_zz(1, 108.5, 200.5, aware=True)]
c5.state["self"]["x"] = 103.5
a = g5.send([{"status": "completed"}])
check("...it turned to him -> steps back to the anchor FACING it", a[0]["op"] == "step_to" and a[0]["face"] == 1
      and a[0]["x"] == 100, str(a))
c5.state["self"]["x"] = 100.5
c5.state["vision"]["zombies"] = [_zz(1, 106.5, 200.5, aware=True)]
a = g5.send([{"status": "completed"}])
check("...at the anchor, 6 off -> faces it and waits", [x["op"] for x in a] == ["face", "idle"], str(a))
c5.state["vision"]["zombies"] = [_zz(1, 103.5, 200.5, aware=True)]
a = g5.send([{"status": "completed"}, {"status": "completed"}])
check("...within 4 -> attack it there", a[0]["op"] == "attack" and a[0]["target"] == 1, str(a))
c5.state["vision"]["zombies"] = [_zz(1, 101.5, 200.5, aware=True, prone=True)]
a = g5.send([{"status": "completed"}])
check("...knocked down -> stomp it (Issue 2's aim cycling is in T0)", a[0]["op"] == "stomp", str(a))
c5.state["vision"]["zombies"] = []
try:
    g5.send([{"status": "completed"}])
except StopIteration:
    pass
check("...gone after being within 4 -> bait_end gone_close (killed)",
      any(k == "bait_end" and kw["outcome"] == "gone_close" for k, kw in lg5), str(lg5[-2:]))
# a group of 3 bunched 8 tiles east, a single 9 tiles west: the single is drawn
c5, lg5 = _fz([_zz(1, 108.5, 200.5), _zz(2, 109.5, 201.5), _zz(3, 108.5, 202.5), _zz(4, 91.5, 200.5)])
next(R.fight_zombies(c5))
check("bait: 3 bunched at 8 east, 1 alone at 9 west -> draws the lone one, anchor moved off the group",
      lg5[0][0] == "bait" and lg5[0][1]["target"] == 4 and lg5[0][1]["anchor"] == "moved", str(lg5))
# a lone one in view, but 3 remembered (out of view) right by it: not alone
c5, lg5 = _fz([_zz(1, 110.5, 200.5)], mapz={"50": (113, 201), "51": (114, 202), "52": (113, 199)})
a = next(R.fight_zombies(c5))
check("...one in view with 3 remembered by it: the pack's edge -- CROWD LOOP draws it anyway (one or two)",
      a[0]["op"] == "walk_to" and lg5[0][0] == "bait" and lg5[0][1]["target"] == 1, str((a, lg5)))
# a second one joins while waiting -> ends; the flee / T0 take over
c5, lg5 = _fz([_zz(1, 106.5, 200.5, aware=True)])
g5 = R.fight_zombies(c5); a = next(g5)
c5.state["vision"]["zombies"] = [_zz(1, 106.5, 200.5, aware=True), _zz(2, 92.5, 200.5, aware=True)]
a = g5.send([{"status": "completed"}, {"status": "completed"}])
check("...a second one coming is still 'one or two' -> keeps waiting", [x["op"] for x in a] == ["face", "idle"], str(a))
c5.state["vision"]["zombies"] = [_zz(1, 106.5, 200.5, aware=True), _zz(2, 92.5, 200.5, aware=True),
                                 _zz(3, 100.5, 206.5, aware=True)]
try:
    g5.send([{"status": "completed"}, {"status": "completed"}]); res = None
except StopIteration as e:
    res = e.value
check("...a third one comes for him while he waits -> bait_end joined, fight routine fails (flee's job)",
      res is False and any(k == "bait_end" and kw["outcome"] == "joined" for k, kw in lg5), str((res, lg5)))
# REST (user, 2026-12-04): tired (endurance moodle 2) and calm -> rest leads; a fight is damped
_f = U.features(base_state())
_f.update(endur=2, pressure=0.0)
_u = U.urgencies(_f)
check("REST: endurance moodle 2, calm -> rest scores 0.95", abs(_u["rest"] - 0.95) < 0.01, str(_u["rest"]))
_f.update(endur=0)
check("...rested (moodle 0) -> rest scores 0", U.urgencies(_f)["rest"] == 0.0)
_f.update(endur=2, pressure=0.7, armed=True, health=100)
_u2 = U.urgencies(_f); _f.update(endur=0); _u0 = U.urgencies(_f)
check("...tired: the fight is at most 0.2 of the rested one (damped, and off the pack rule)", _u0["fight_zombies"] > 0 and
      _u2["fight_zombies"] <= 0.2 * _u0["fight_zombies"] + 1e-9, str((_u2["fight_zombies"], _u0["fight_zombies"])))
_f.update(endur=0, pressure=2.4, armed=True, health=100, wounded=False)
_u3 = U.urgencies(_f)
check("WORK THE PACK (c3): armed, well, pressure 2.4 (a pack of ~7 at 15-25) -> fight leads flee",
      _u3["fight_zombies"] > _u3["flee_area"] and _u3["fight_zombies"] >= 0.6, str((_u3["fight_zombies"], _u3["flee_area"])))
_f.update(pressure=5.5)
_u4 = U.urgencies(_f)
check("...pressure 5.5 (a pack on top of him) -> flee leads", _u4["flee_area"] > _u4["fight_zombies"], str((_u4["fight_zombies"], _u4["flee_area"])))
_f.update(pressure=2.4, health=60)
_u5 = U.urgencies(_f)
check("...health 60 -> old rule: flee leads at 2.4", _u5["flee_area"] > _u5["fight_zombies"], str((_u5["fight_zombies"], _u5["flee_area"])))
c6, lg6 = _fz([])
c6.state["self"]["moodles"] = {"ENDURANCE": 2}
g6 = R.rest(c6); a = next(g6)
check("REST routine: clear -> sits", a == [{"op": "sit"}], str(a))
a = g6.send([{"status": "completed"}])
check("...then waits (idle)", a[0]["op"] == "idle", str(a))
c6.state["self"]["moodles"] = {"ENDURANCE": 0}
a = g6.send([{"status": "completed"}])
check("...rested -> stands, logs rest_end rested", a == [{"op": "stand"}] and lg6[-1][1]["outcome"] == "rested", str((a, lg6)))
c6, lg6 = _fz([])
c6.state["self"]["moodles"] = {"ENDURANCE": 3}
g6 = R.rest(c6); next(g6); g6.send([{"status": "completed"}])
c6.state["vision"]["far"] = [{"id": 5, "x": 112.5, "y": 200.5, "z": 0, "dist": 12.0, "aware": True}]
a = g6.send([{"status": "completed"}])
check("...one that sees him comes within 15 while sitting -> interrupted, stands", a == [{"op": "stand"}]
      and lg6[-1][1]["outcome"] == "interrupted", str((a, lg6)))
c6, lg6 = _fz([_zz(1, 108.5, 200.5)])
a = next(R.rest(c6))
check("...one within 15 (c10 s1) -> walks AWAY from it first (rest_move), not sit",
      a[0]["op"] == "walk_to" and a[0]["x"] < 100 and lg6[-1][0] == "rest_move", str((a, lg6)))
c6, lg6 = _fz([_zz(1, 108.5, 200.5)])
g6 = R.rest(c6); next(g6)
try:
    g6.send([{"status": "failed", "reason": "no_path"}]); res = "yielded"
except StopIteration as e:
    res = e.value
check("...the walk away fails and still not clear -> not_clear", res is False and lg6[-1][1]["outcome"] == "not_clear", str(res))
_f = U.features(base_state()); _f.update(endur=0, pressure=0.9, health=20)
_u = U.urgencies(_f)
check("REST HURT: health 20, two about (P 0.9) -> rest leads flee and loot", _u["rest"] > max(_u["flee_area"], _u["loot_building"]),
      str((_u["rest"], _u["flee_area"], _u["loot_building"])))
# INCH: still unaware after an inch -> inch again; another in the pack turns -> stop inching, step back
c8, lg8 = _fz([_zz(1, 110.5, 200.5), _zz(2, 112.5, 201.5)])
g8 = R.bait(c8, c8.state["vision"]["zombies"][0]); a = next(g8)
c8.state["self"]["x"] = 103.0
c8.state["vision"]["zombies"] = [_zz(1, 110.5, 200.5), _zz(2, 112.5, 201.5)]
for z in c8.state["vision"]["zombies"]: z["dist"] = round(math.hypot(z["x"] - 103.0, z["y"] - 200.5), 2)
a = g8.send([{"status": "completed"}])
check("INCH bait: still unaware at 7.5 -> inches again", a[0]["op"] == "walk_to" and a[0].get("inch") == 2.5, str(a))
c8.state["vision"]["zombies"][1]["aware"] = True
a = g8.send([{"status": "completed"}])
check("...the other one turns -> stops inching, steps back to the anchor facing it", a[0]["op"] == "step_to", str(a))
# BANDAGE PREP (c5 s1): calm, no bandage or rag, a curtained window 5 off -> take the curtain first
c7, lg7 = _fz([_zz(1, 115.5, 200.5)])
c7.state["inventory"] = [i for i in c7.state.get("inventory", []) if not i.get("bandage") and not i.get("rag")]
c7.state["vision"]["exits"] = [{"x": 105, "y": 200, "z": 0, "type": "window", "curtains": True}]
a = next(R.fight_zombies(c7))
check("BANDAGE PREP: calm, none carried, curtain 5 off -> take_curtain before the fight",
      a[0]["op"] == "take_curtain" and lg7[0][0] == "prep_bandages", str((a, lg7)))
c7, lg7 = _fz([_zz(1, 108.5, 200.5)])
c7.state["inventory"] = [i for i in c7.state.get("inventory", []) if not i.get("bandage") and not i.get("rag")]
c7.state["vision"]["exits"] = [{"x": 105, "y": 200, "z": 0, "type": "window", "curtains": True}]
a = next(R.fight_zombies(c7))
check("...one within 12 -> no prep, the fight goes on", a[0]["op"] != "take_curtain", str(a))
# CROWD LOOP c1: none in the window, a pack 15-20 off in vision.far -> walk toward the loose one
c5, lg5 = _fz([])
c5.state["vision"]["far"] = [{"id": 7, "x": 120.5, "y": 200.5, "z": 0, "dist": 20.0},
                             {"id": 8, "x": 121.5, "y": 201.5, "z": 0, "dist": 21.0},
                             {"id": 9, "x": 100.5, "y": 215.5, "z": 0, "dist": 15.0},
                             {"id": 10, "x": 101.5, "y": 216.5, "z": 0, "dist": 16.0},
                             {"id": 11, "x": 99.5, "y": 216.5, "z": 0, "dist": 16.0},
                             {"id": 12, "x": 85.5, "y": 200.5, "z": 0, "dist": 15.0}]
a = next(R.fight_zombies(c5))
check("APPROACH: none in view, far ones known -> walks toward the loose one (12, west), not into the 3",
      a[0]["op"] == "walk_to" and a[0]["x"] < 100 and lg5[-1][0] == "approach" and lg5[-1][1]["target"] == 12,
      str((a, lg5)))
c5, lg5 = _fz([])
try:
    next(R.fight_zombies(c5)); res = "yielded"
except StopIteration as e:
    res = e.value
check("...none in view and none far -> ends (nothing to do)", res is True, str(res))
# clear first: unarmed, looting (weapon first scores 0.84), ONE zombie about -> bait it before searching
c5, lg5 = _fz([_zz(1, 108.5, 200.5)])
c5.state["self"]["equipped"]["primary"] = None
c5.state["vision"]["containers"] = [{"x": 95, "y": 200, "z": 0, "type": "crate", "n": 3, "searched": False}]
c5.world.observe(c5.state)
a = next(R.loot(c5, R.LOOT_TAGS))
check("loot, unarmed, one zombie 8 off and alone -> draws it off first (bait), not straight to the search",
      a[0]["op"] in ("walk_to", "step_to", "face") and lg5 and lg5[0][0] == "bait", str((a, lg5)))
c5, lg5 = _fz([_zz(1, 108.5, 200.5), _zz(2, 101.5, 210.5)])
c5.state["vision"]["containers"] = [{"x": 95, "y": 200, "z": 0, "type": "crate", "n": 3, "searched": False}]
c5.world.observe(c5.state)
a = next(R.loot(c5, R.LOOT_TAGS))
check("...TWO about -> no bait, searches as before (a pair is the flee's call)",
      a[0]["op"] == "search_container" and not lg5, str((a, lg5)))
c5, lg5 = _fz([_zz(1, 108.5, 200.5)])
c5.state["self"]["health"] = 70
c5.state["vision"]["containers"] = [{"x": 95, "y": 200, "z": 0, "type": "crate", "n": 3, "searched": False}]
c5.world.observe(c5.state)
a = next(R.loot(c5, R.LOOT_TAGS))
check("...one about but health 70 -> no bait", a[0]["op"] == "search_container", str(a))
c5, lg5 = _fz([_zz(1, 108.5, 200.5)])
c5.state["vision"]["zombies_within_30"] = 11
c5.state["vision"]["containers"] = [{"x": 95, "y": 200, "z": 0, "type": "crate", "n": 3, "searched": False}]
c5.world.observe(c5.state)
a = next(R.loot(c5, R.LOOT_TAGS))
check("...one within 12 but 11 within 30 (s5: 11 of 18 baits cut off by a flee) -> no bait", a[0]["op"] == "search_container", str(a))
# s5: an 'aware' one 10 off that never came -> drawn again once
c5, lg5 = _fz([_zz(1, 110.5, 200.5, aware=True)])
g5 = R.fight_zombies(c5); ops = []
a = next(g5); ops.append(a[0]["op"])
for _ in range(5):
    a = g5.send([{"status": "completed"}] * len(a)); ops.append(a[0]["op"])
check("bait: one 'aware' 10 off that stands still 4 polls -> walks out to draw it again (bait_redraw)",
      "walk_to" in ops and any(k == "bait_redraw" for k, _ in lg5), str((ops, lg5)))
g5.close()
check("...the routine cut off (a flee takes over) -> bait_end 'aborted' logged",
      any(k == "bait_end" and kw["outcome"] == "aborted" for k, kw in lg5), str(lg5[-1:]))
# c8 s2: the bait steps past the window edge -> still tracked on the far list, not 'lost'
c9, lg9 = _fz([_zz(1, 108.5, 200.5, aware=True)])
g9 = R.bait(c9, c9.state["vision"]["zombies"][0]); a = next(g9)
c9.state["vision"]["zombies"] = []
c9.state["vision"]["far"] = [{"id": 1, "x": 108.5, "y": 200.5, "z": 0, "dist": 11.0, "aware": True}]
a = g9.send([{"status": "completed"}])
check("BAIT FAR: the bait just past the window (far list) -> still waits for it, not 'lost'",
      a[0]["op"] == "face" and not any(k == "bait_end" for k, _ in lg9), str((a, lg9)))
g9.close()
# c8 s2: baited twice, never came to reach -> third time GO to it (no anchor)
c9, lg9 = _fz([_zz(1, 108.5, 200.5, aware=True)])
c9.bait_fail = {1: 2}
g9 = R.bait(c9, c9.state["vision"]["zombies"][0]); a = next(g9)
check("BAIT GO: 2 baits of it never brought it to reach -> walks to it (anchor 'go')",
      a[0]["op"] == "walk_to" and a[0]["x"] == 108 and lg9[0][1]["anchor"] == "go", str((a, lg9)))
check("...an ENGAGE walk (adj 1: next to it, routed round furniture), not onto its square",
      a[0].get("adj") == 1, str(a))
g9.close()
# FURNITURE (live 20261205_122849_s2): every go walk 'stopped', the bait re-ran 35+ times
c9, lg9 = _fz([_zz(1, 106.5, 200.5, aware=True)])
c9.bait_fail = {1: 2}
g9 = R.bait(c9, c9.state["vision"]["zombies"][0]); a = next(g9); _ops = [a[0]["op"]]
res = None
try:
    for _ in range(R.BAIT_GO_FAILS):
        a = g9.send([{"status": "failed", "reason": "no_route"}]); _ops.append(a[0]["op"])
except StopIteration as e:
    res = e.value
_gu = [kw for k, kw in lg9 if k == "bait_give_up"]
check("GO GIVE-UP: 3 go walks to one target fail in a row -> bait ends 'no_route', bait_give_up logged, target skipped",
      res == "no_route" and _ops == ["walk_to"] * R.BAIT_GO_FAILS and _gu and _gu[0]["target"] == 1
      and _gu[0]["reason"] == "no_route" and R.bait_skipped(c9, 1), str((res, _ops, lg9[-2:])))
check("...bait_end logged 'no_route'", any(k == "bait_end" and kw["outcome"] == "no_route" for k, kw in lg9), str(lg9[-1:]))
lg9.clear()
try:
    a = next(R.fight_zombies(c9)); res = ("yielded", a)
except StopIteration as e:
    res = e.value
check("...fight_zombies then moves on: no bait of it again (nothing else to act on -> fight_idle)",
      not any(k == "bait" for k, _ in lg9) and any(k == "fight_idle" for k, _ in lg9), str((res, lg9)))
check("...pick_bait skips it", R.pick_bait(c9, c9.state["vision"]["zombies"]) is None)
c9.state["vision"]["zombies"] = [_zz(1, 103.5, 200.5, aware=True)]
a = next(R.fight_zombies(c9))
check("...but once it comes within reach (3) it is still fought", a[0]["op"] in ("attack", "stomp"), str(a))
c9.bait_skip[1] = time.time() - 1
c9.state["vision"]["zombies"] = [_zz(1, 106.5, 200.5, aware=True)]
lg9.clear(); a = next(R.fight_zombies(c9))
check("...skip over (BAIT_SKIP_S) -> baited again", any(k == "bait" for k, _ in lg9), str((a, lg9)))
c9, lg9 = _fz([_zz(1, 106.5, 200.5, aware=True)])
c9.bait_fail = {1: 2}
g9 = R.bait(c9, c9.state["vision"]["zombies"][0]); next(g9)
g9.send([{"status": "failed", "reason": "stopped"}]); g9.send([{"status": "completed"}])
a = g9.send([{"status": "failed", "reason": "stopped"}])
check("...a walk that gets through in between resets the count (fail, ok, fail -> still going)",
      a[0]["op"] == "walk_to" and not R.bait_skipped(c9, 1), str(a))
g9.close()
c9, lg9 = _fz([_zz(1, 108.5, 200.5, aware=True)])
g9 = R.bait(c9, c9.state["vision"]["zombies"][0]); next(g9)
c9.state["vision"]["zombies"] = []
try:
    g9.send([{"status": "completed"}, {"status": "completed"}])
except StopIteration:
    pass
check("...a bait that ends lost far off counts a fail for that target", c9.bait_fail.get(1) == 1, str(c9.bait_fail))
# c9 s1: pack cleared, nothing the fight can act on -> fight_idle, the fight scores 0 for a while
c9, lg9 = _fz([])
c9.state["vision"]["zombies_within_30"] = 2
try:
    next(R.fight_zombies(c9)); res = "yielded"
except StopIteration as e:
    res = e.value
_f9 = U.features(c9.state, c9.world); _f9.update(pressure=0.5, armed=True, health=100, wounded=False, endur=0)
check("FIGHT IDLE: none in view or far, 2 within 30 -> logs fight_idle, the fight then scores 0",
      res is True and any(k == "fight_idle" for k, _ in lg9) and U.urgencies(_f9)["fight_zombies"] == 0.0, str((res, lg9)))
c9.world.fight_idle_until = 0
_f9 = U.features(c9.state, c9.world); _f9.update(pressure=0.5, armed=True, health=100, wounded=False, endur=0)
check("...idle over -> the fight scores again", U.urgencies(_f9)["fight_zombies"] > 0.5)
c9, lg9 = _fz([_zz(1, 106.5, 200.5, reach=False)])
a = next(R.fight_zombies(c9))
check("...one in the window behind a wall -> walks toward it, routed and inched (approach hidden)",
      a[0]["op"] == "walk_to" and a[0].get("inch") == R.INCH and lg9[-1][1].get("hidden"), str((a, lg9)))
# c11 s2: inched approaches all "stopped" -> after 3, one full walk; that failing -> fight idle
c9, lg9 = _fz([])
c9.state["vision"]["far"] = [{"id": 7, "x": 120.5, "y": 200.5, "z": 0, "dist": 20.0},
                             {"id": 8, "x": 121.5, "y": 201.5, "z": 0, "dist": 21.0},
                             {"id": 9, "x": 121.5, "y": 199.5, "z": 0, "dist": 21.0}]
g9 = R.fight_zombies(c9); a = next(g9); ops = [a[0]]
for _ in range(3):
    a = g9.send([{"status": "failed", "reason": "stopped"}]); ops.append(a[0])
check("APPROACH FAILS: 3 inched walks stopped -> the 4th is a full walk (no inch)",
      all(o.get("inch") for o in ops[:3]) and "inch" not in ops[3], str(ops))
try:
    g9.send([{"status": "failed", "reason": "stopped"}]); res = "yielded"
except StopIteration as e:
    res = e.value
check("...the full walk fails too -> fight_idle approach_blocked, routine fails",
      res is False and lg9[-1][0] == "fight_idle" and lg9[-1][1]["why"] == "approach_blocked", str((res, lg9[-1:])))
R.TACTIC = "vault"   # default is c15 now (user, after the A/B): the vault-arm tests opt in
# c16 s1: a chasing clump of 4 -> string out (walk away in long legs), never bait the clump
c9, lg9 = _fz([_zz(1, 107.5, 200.5, aware=True), _zz(2, 108.5, 201.5, aware=True),
               _zz(3, 108.5, 199.5, aware=True), _zz(4, 109.5, 200.5, aware=True)])
g9 = R.fight_zombies(c9); a = next(g9)
check("STRING OUT: 4 chasing in a clump 7 off -> walks (not runs) away, STRING_LEG out",
      a[0]["op"] == "walk_to" and a[0]["x"] < 100 - R.STRING_LEG + 3 and lg9[-1][0] == "string_out", str((a, lg9[-1:])))
c9.state["vision"]["zombies"] = [_zz(1, 107.5, 200.5, aware=True)]
a = g9.send([{"status": "completed"}])
check("...strung out (one leads) -> string_out_end, then the fight goes on (bait / attack)",
      any(k == "string_out_end" for k, _ in lg9) and any(k == "bait" for k, _ in lg9), str((a, lg9[-3:])))
g9.close()
c9, lg9 = _fz([_zz(1, 107.5, 200.5, aware=True), _zz(2, 108.5, 201.5, aware=True),
               _zz(3, 108.5, 199.5, aware=True)])
g9 = R.fight_zombies(c9); next(g9)
c9.state["vision"]["zombies"] = []
a = g9.send([{"status": "completed"}])
check("STRING WAIT: the leg lost them all -> waits there facing back (face + idle), not a walk back",
      a[0]["op"] == "face" and a[1]["op"] == "idle" and a[0]["x"] > 100, str(a))
c9.state["vision"]["zombies"] = [_zz(1, 107.5, 200.5, aware=True)]
a = g9.send([{"status": "completed"}, {"status": "completed"}])
check("...one comes into the window -> string_wait 'came', then the fight takes it",
      any(k == "string_wait" and kw["outcome"] == "came" for k, kw in lg9) and a[0]["op"] != "idle", str((a, lg9[-2:])))
g9.close()
# fence vault (user, after c20): clump east at ~8, a low west-edge fence 3 west of him -> climb it
def _clump3():
    return [_zz(1, 107.5, 200.5, aware=True), _zz(2, 108.5, 201.5, aware=True), _zz(3, 108.5, 199.5, aware=True)]
c9, lg9 = _fz(_clump3())
c9.state["vision"]["exits"] = [{"x": 97, "y": 200, "z": 0, "type": "fence", "north": False, "tall": False}]
g9 = R.fight_zombies(c9); a = next(g9)
check("VAULT: chasing clump east, low fence 3.5 west -> climb_fence there (not a walk)",
      a[0]["op"] == "climb_fence" and a[0]["x"] == 97 and lg9[-1][0] == "vault", str((a, lg9[-1:])))
a = g9.send([{"status": "completed"}])
check("...over it -> tells T0 to hold here (op hold, 45 s)", a[0]["op"] == "hold" and a[0]["seconds"] == R.VAULT_HOLD + 5, str(a))
a = g9.send([{"status": "completed"}])
check("...then holds at the fence facing it (face + idle), clump still chasing",
      a[0]["op"] == "face" and a[0]["x"] == 97 and a[1]["op"] == "idle", str(a))
c9.state["vision"]["zombies"] = []
a = g9.send([{"status": "completed"}, {"status": "completed"}])
check("...none chasing any more -> vault_hold ends and releases the hold (seconds 0)",
      any(k == "vault_hold" for k, _ in lg9) and a[0]["op"] == "hold" and a[0]["seconds"] == 0, str((a, lg9[-2:])))
g9.close()
c9, lg9 = _fz(_clump3())
c9.state["vision"]["exits"] = [{"x": 104, "y": 200, "z": 0, "type": "fence", "north": False, "tall": False}]
a = next(R.fight_zombies(c9))
check("...fence between him and the clump (crossing goes TOWARD them) -> no vault, walks away",
      a[0]["op"] == "walk_to" and not any(k == "vault" for k, _ in lg9), str(a))
c9, lg9 = _fz(_clump3())
c9.state["vision"]["exits"] = [{"x": 97, "y": 200, "z": 0, "type": "fence", "north": False, "tall": True}]
a = next(R.fight_zombies(c9))
check("...a tall fence -> no vault", a[0]["op"] == "walk_to", str(a))
c9, lg9 = _fz(_clump3())
c9.state["vision"]["exits"] = [{"x": 100, "y": 197, "z": 0, "type": "fence", "north": True, "tall": False}]
c9.state["vision"]["zombies"] = [_zz(1, 100.5, 207.5, aware=True), _zz(2, 101.5, 208.5, aware=True), _zz(3, 99.5, 208.5, aware=True)]
a = next(R.fight_zombies(c9))
check("...north-edge fence 3 north, clump south -> climb it", a[0]["op"] == "climb_fence" and a[0]["y"] == 197, str(a))
# A/B: ZB_TACTIC=c15 -> no string-out / vault (the c15 bait of the clump's edge)
R.TACTIC = "c15"
c9, lg9 = _fz(_clump3())
c9.state["vision"]["exits"] = [{"x": 97, "y": 200, "z": 0, "type": "fence", "north": False, "tall": False}]
a = next(R.fight_zombies(c9))
check("TACTIC c15: chasing clump + fence -> no vault / string-out (bait instead)",
      not any(k in ("vault", "string_out") for k, _ in lg9) and any(k == "bait" for k, _ in lg9), str((a, lg9)))
R.TACTIC = "vault"
# c22: a REMEMBERED low fence 15 west (out of view), clump east -> climb it (it walks him there)
c9, lg9 = _fz(_clump3())
c9.world.fences = {"85,200,0": {"x": 85, "y": 200, "z": 0, "type": "fence", "north": False, "tall": False}}
a = next(R.fight_zombies(c9))
check("VAULT SEEK: remembered fence 15 west, clump east -> climb_fence there",
      a[0]["op"] == "climb_fence" and a[0]["x"] == 85, str(a))
c9, lg9 = _fz(_clump3())
c9.world.fences = {"100,186,0": {"x": 100, "y": 186, "z": 0, "type": "fence", "north": True, "tall": False}}
a = next(R.fight_zombies(c9))
check("...remembered fence 14 north (side-on to the clump, not away) -> no vault, a walk leg",
      a[0]["op"] == "walk_to", str(a))
c9, lg9 = _fz(_clump3())
c9.world.fences = {"75,200,0": {"x": 75, "y": 200, "z": 0, "type": "fence", "north": False, "tall": False}}
a = next(R.fight_zombies(c9))
check("...remembered fence 25 west (past VAULT_SEEK) -> a walk leg", a[0]["op"] == "walk_to", str(a))
w9 = World(); w9.observe(dict(base_state(), vision=dict(base_state()["vision"], exits=[
    {"x": 5, "y": 6, "z": 0, "type": "fence", "north": True, "tall": False},
    {"x": 7, "y": 6, "z": 0, "type": "fence", "north": True, "tall": True}])))
check("World remembers low fences in view (not tall ones)", list(w9.fences) == ["5,6,0"], str(w9.fences))
# c21 s2 death: the agent kept stomping a crawler T0 had given up on (0 damage)
c9, lg9 = _fz([_zz(1, 101.5, 200.5, prone=True)])
g9 = R.fight_zombies(c9); a = next(g9)
check("NO DAMAGE: a downed one in reach -> stomp", a[0]["op"] == "stomp", str(a))
a = g9.send([{"status": "failed", "reason": "no_damage_target"}])
check("...refused 'no_damage_target' -> walks away from it (west), logs it",
      a[0]["op"] == "walk_to" and a[0]["x"] < 100 and lg9[-1][0] == "no_damage_target", str((a, lg9[-1:])))
try:
    a = g9.send([{"status": "completed"}]); res = a
except StopIteration as e:
    res = e.value
check("...and leaves it alone after (no second stomp at it)",
      not (isinstance(res, list) and res[0]["op"] == "stomp"), str(res))
c9, lg9 = _fz([_zz(1, 107.5, 200.5, aware=False), _zz(2, 108.5, 201.5, aware=False),
               _zz(3, 108.5, 199.5, aware=False)])
a = next(R.fight_zombies(c9))
check("...an unaware pack is not chasing -> no string out (the bait draws its edge)",
      not any(k == "string_out" for k, _ in lg9), str((a, lg9)))
c9, lg9 = _fz([_zz(1, 107.5, 200.5, aware=True), _zz(2, 108.5, 201.5, aware=True),
               _zz(3, 108.5, 199.5, aware=True)])
c9.state["self"]["moodles"] = {"ENDURANCE": 2}
a = next(R.fight_zombies(c9))
check("...tired (endurance 2) -> no string-out legs", not any(k == "string_out" for k, _ in lg9), str((a, lg9)))
# #43 PREP FROM A SHIRT (ZB_PREP=strip): calm, no bandage / rag / curtain -> strip a worn cotton item, rip it
R.PREP = "strip"
c9, lg9 = _fz([_zz(1, 115.5, 200.5)])
c9.state["inventory"] = [{"type": "Base.Tshirt_DefaultTEXTURE", "in": "worn", "cotton": True}]
g9 = R.fight_zombies(c9); a = next(g9)
check("PREP STRIP: calm, no bandage or rag, a worn cotton shirt -> strip first", a[0]["op"] == "strip", str(a))
a = g9.send([{"status": "completed"}])
check("...then rip it", a[0]["op"] == "rip", str(a))
try:
    g9.send([{"status": "completed"}])
except StopIteration:
    pass
g9.close()
check("...logged prep_strip", any(k == "prep_strip" for k, _ in lg9), str(lg9))
lg9.clear()
try:
    a = next(R.fight_zombies(c9))
except StopIteration:
    a = [{"op": None}]
check("...not again within PREP_STRIP_S", a[0]["op"] != "strip" and not any(k == "prep_strip" for k, _ in lg9), str(a))
c9, lg9 = _fz([_zz(1, 106.5, 200.5)])
c9.state["inventory"] = [{"type": "Base.Tshirt_DefaultTEXTURE", "in": "worn", "cotton": True}]
a = next(R.fight_zombies(c9))
check("...one within 12 (not calm) -> no strip", a[0]["op"] != "strip", str(a))
R.PREP = "orig"
c9, lg9 = _fz([_zz(1, 115.5, 200.5)])
c9.state["inventory"] = [{"type": "Base.Tshirt_DefaultTEXTURE", "in": "worn", "cotton": True}]
try:
    a = next(R.fight_zombies(c9))
except StopIteration:
    a = [{"op": None}]
check("...ZB_PREP=orig -> worn clothes stay on", a[0]["op"] != "strip", str(a))
# #51 LOOT THE KILLS (ZB_BODIES=loot): calm, a fresh body 3 off -> search it, take rags / medicine / keys
R.PREP = "orig"
R.BODIES = "loot"
c9, lg9 = _fz([_zz(1, 115.5, 200.5)])
c9.world.containers["103,200,0"] = {"x": 103, "y": 200, "z": 0, "type": "corpse", "n": 4, "searched": False}
c9.world.containers["130,200,0"] = {"x": 130, "y": 200, "z": 0, "type": "corpse", "n": 4, "searched": False}
g9 = R.fight_zombies(c9); a = next(g9)
check("BODIES: calm, a body 3 off -> search_container at it first",
      a[0]["op"] == "search_container" and (a[0]["x"], a[0]["y"]) == (103, 200), str(a))
a = g9.send([{"status": "completed"}])
check("...then take_items with Medicine and Key in the filter",
      a[0]["op"] == "take_items" and {"Medicine", "Key", "Rag"} <= set(a[0]["filter"]["tags"]), str(a))
try:
    a = g9.send([{"status": "completed"}])
except StopIteration:
    a = None
check("...the body 30 off is not searched (outside BODY_R)",
      not (a and a[0]["op"] == "search_container" and a[0]["x"] == 130)
      and c9.world.containers["103,200,0"]["searched"], str(a))
g9.close()
c9, lg9 = _fz([_zz(1, 115.5, 200.5)])
c9.world.containers["103,200,0"] = {"x": 103, "y": 200, "z": 0, "type": "corpse", "n": 4, "searched": False}
g9 = R.fight_zombies(c9); a = next(g9)
try:
    g9.send([{"status": "aborted", "reason": "reflex:flee"}])
except StopIteration:
    pass
g9.close()
check("...a search cut short by a reflex leaves the body unsearched (tried again when calm)",
      not c9.world.containers["103,200,0"]["searched"], str(c9.world.containers["103,200,0"]))
c9, lg9 = _fz([_zz(1, 108.5, 200.5)])
c9.world.containers["103,200,0"] = {"x": 103, "y": 200, "z": 0, "type": "corpse", "n": 4, "searched": False}
a = next(R.fight_zombies(c9))
check("...one within 12 (not calm) -> no body search", a[0]["op"] != "search_container", str(a))
R.BODIES = "orig"
c9, lg9 = _fz([_zz(1, 115.5, 200.5)])
c9.world.containers["103,200,0"] = {"x": 103, "y": 200, "z": 0, "type": "corpse", "n": 4, "searched": False}
try:
    a = next(R.fight_zombies(c9))
except StopIteration:
    a = [{"op": None}]
check("...ZB_BODIES=orig -> no body search in the fight", a[0]["op"] != "search_container", str(a))
R.BODIES = "loot"   # the default
check("hot(): a container by 6 remembered (out of view) is hot",
      R.hot(ctx, {"x": 131, "y": 200, "z": 0}) and not R.hot(ctx, {"x": 70, "y": 200, "z": 0}))

# #59 WEAPON DROPPED: the world remembers where a fall dropped the bat; fetch/grab go back for it
w = World()
st = base_state(); st["events"] = [{"t": "weapon_dropped", "found": True, "x": 104, "y": 200, "z": 0, "item": "Base.BaseballBat", "id": 77}]
w.observe(st)
check("DROPPED: a weapon_dropped event (found) -> world.dropped", w.dropped and (w.dropped["x"], w.dropped["id"]) == (104, 77), str(w.dropped))
w.dropped = None; w.observe(st)
check("...the same event read again after it was dealt with -> not remembered twice", w.dropped is None)
for _rg in ("orig", "fetch"):
    R.REGRAB = _rg
    w2 = World(); w2.observe(st)
    ctx = R.Ctx(w2); ctx.state = base_state()
    try:
        a = next(R.fetch_dropped(ctx))
    except StopIteration:
        a = None
    check("REGRAB %s: unarmed, calm, the bat 3.5 off -> %s" % (_rg, "nothing" if _rg == "orig" else "take_floor at it"),
          (a is None) if _rg == "orig" else (a and a[0]["op"] == "take_floor" and (a[0]["x"], a[0]["id"]) == (104, 77)), str(a))
g = R.fetch_dropped(ctx); next(g)
try:
    g.send([{"status": "aborted", "reason": "reflex:flee"}])
except StopIteration:
    pass
check("...cut short by a flee -> still remembered (next calm moment)", ctx.world.dropped is not None)
g = R.fetch_dropped(ctx); next(g)
try:
    g.send([{"status": "failed", "reason": "no_item_there"}])
except StopIteration:
    pass
check("...gone from the floor -> forgotten", ctx.world.dropped is None)
w2 = World(); w2.observe(st)
ctx = R.Ctx(w2); ctx.state = base_state(); ctx.state["vision"]["zombies"] = [{"id": 1, "x": 108, "y": 200.5, "dist": 7.5}]
try:
    a = next(R.fetch_dropped(ctx))
except StopIteration:
    a = None
check("...one within 12 -> not now", a is None and w2.dropped is not None, str(a))
ctx.state = base_state(); ctx.state["self"]["equipped"]["primary"] = "Base.Crowbar"
try:
    a = next(R.fetch_dropped(ctx))
except StopIteration:
    a = None
check("...armed again with a real weapon -> forgotten", a is None and w2.dropped is None, str(a))
R.REGRAB = "orig"

# #60 PANTRY: hungry, no food carried, nothing near -> the remembered grocer stand, not the far crate
R.FOOD_TACTIC = "pantry"
w = World()
w.containers["300,200,0"] = {"x": 300, "y": 200, "z": 0, "type": "grocerstand", "n": 5, "searched": False}
w.containers["250,200,0"] = {"x": 250, "y": 200, "z": 0, "type": "crate", "n": 2, "searched": False}
w.containers["130,200,0"] = {"x": 130, "y": 200, "z": 0, "type": "corpse", "n": 4, "searched": False}
ctx = R.Ctx(w); ctx.state = base_state()
t = R.pantry_target(ctx)
check("PANTRY: a grocer stand 200 off beats a crate 150 off and a corpse 30 off", t and t["x"] == 300, str(t))
a = next(R.find_food(ctx))
check("...find_food walks toward it", a[0]["op"] == "walk_to" and a[0]["x"] > 100, str(a))
w.containers["110,200,0"] = {"x": 110, "y": 200, "z": 0, "type": "fridge", "n": 2, "searched": False}
check("...a fridge 10 off -> no long walk (loot takes it)", R.pantry_target(ctx) is None)
R.FOOD_TACTIC = "orig"
w2 = World(); w2.containers = {k: v for k, v in w.containers.items() if k != "110,200,0"}
ctx = R.Ctx(w2); ctx.state = base_state()
_kinds = []
ctx.log = lambda kind, **kw: _kinds.append(kind)
try:
    next(R.find_food(ctx))
except StopIteration:
    pass
check("...orig: no pantry walk", "pantry" not in _kinds, str(_kinds))

# #60 SIP / TETHER
w = World()
w.water["112,200,0"] = {"x": 112, "y": 200, "z": 0, "litres": 50, "tainted": False}
st = base_state(self__stats={"hunger": 0.0, "thirst": 0.15})
U.WATER_TACTIC = "orig"
u0 = U.urgencies(U.features(st, w))["find_water"]
U.WATER_TACTIC = "sip"
u1 = U.urgencies(U.features(st, w))["find_water"]
check("SIP: thirst 0.15, a tap 12 off -> drink now (orig %.2f, sip %.2f)" % (u0, u1), u1 >= 0.7 > u0)
w.water["112,200,0"]["x"] = 150; w.water = {"150,200,0": w.water["112,200,0"]}
u2 = U.urgencies(U.features(st, w))["find_water"]
check("...the tap 50 off -> as orig", abs(u2 - u0) < 1e-9, "%.2f" % u2)
U.WATER_TACTIC = "tether"
R.FOOD_TACTIC = "pantry"
w = World()
w.water["400,200,0"] = {"x": 400, "y": 200, "z": 0, "litres": 50, "tainted": False}
w.containers["300,200,0"] = {"x": 300, "y": 200, "z": 0, "type": "grocerstand", "n": 5, "searched": False}
w.containers["380,200,0"] = {"x": 380, "y": 200, "z": 0, "type": "fridge", "n": 2, "searched": False}
ctx = R.Ctx(w); ctx.state = base_state()
t = R.pantry_target(ctx)
check("TETHER: the fridge by the tap, not the nearer grocer stand 100 from water", t and t["x"] == 380, str(t))
U.WATER_TACTIC = "orig"
check("...orig: the grocer stand", R.pantry_target(ctx)["x"] == 300)
# #60 TAINT: only a tainted barrel 8 off, a clean tap 500 off
w = World()
w.water["108,200,0"] = {"x": 108, "y": 200, "z": 0, "litres": 50, "tainted": True}
w.water["600,200,0"] = {"x": 600, "y": 200, "z": 0, "litres": 50, "tainted": False}
ctx = R.Ctx(w); ctx.state = base_state(self__stats={"hunger": 0.0, "thirst": 0.3})
U.WATER_TACTIC = "sip"
check("TAINT: sip ignores the barrel", not U.features(ctx.state, w)["water_near"])
a = next(R.find_water(ctx))
check("...sip walks toward the far tap (a 20-tile leg)", a[0]["op"] == "walk_to" and a[0]["x"] >= 119, str(a))
U.WATER_TACTIC = "taint"
check("...taint: the barrel counts", U.features(ctx.state, w)["water_near"])
w.clear_intent("water")
a = next(R.find_water(ctx))
check("...taint goes to the barrel", a[0]["op"] in ("walk_to", "drink") and a[0]["x"] < 112, str(a))
U.WATER_TACTIC = "orig"
R.FOOD_TACTIC = "orig"

# #5 REST TACTIC
w = World()
st = base_state(); st["self"]["moodles"] = {"ENDURANCE": 1}
w.resting = True
U.REST_TACTIC = "orig"
r0 = U.urgencies(U.features(st, w))["rest"]
U.REST_TACTIC = "finish"
r1 = U.urgencies(U.features(st, w))["rest"]
w.resting = False
r2 = U.urgencies(U.features(st, w))["rest"]
check("REST finish: sitting at moodle 1 -> rest holds (orig %.2f, finish %.2f, not sitting %.2f)" % (r0, r1, r2),
      r0 == 0 and r1 > 0.5 and r2 == 0)
ctx = R.Ctx(World()); ctx.state = base_state()
ctx.state["vision"]["zombies"] = [{"x": 110, "y": 200, "dist": 10.0, "aware": False, "reach": True}]
U.REST_TACTIC = "finish"
c1 = R._rest_clear(ctx)
U.REST_TACTIC = "aware"
c2 = R._rest_clear(ctx)
ctx.state["vision"]["zombies"][0]["aware"] = True
c3 = R._rest_clear(ctx)
ctx.state["vision"]["zombies"] = [{"x": 106, "y": 200, "dist": 6.0, "aware": False, "reach": True}]
c4 = R._rest_clear(ctx)
check("REST aware: an unaware one at 10 doesn't stop a rest; aware at 10 or any at 6 does",
      not c1 and c2 and not c3 and not c4, str((c1, c2, c3, c4)))
U.REST_TACTIC = "orig"


# #22 WINDOW TACTIC: drive enter_window with scripted acks
def _drive_window(acks):
    ctx = R.Ctx(World()); ctx.state = base_state()
    g = R.enter_window(ctx, {"x": 105, "y": 200, "z": 0, "type": "window"})
    ops, out = [], None
    try:
        a = next(g)
        while True:
            ops.append(a[0]["op"])
            st, why = acks.pop(0) if acks else ("completed", None)
            a = g.send([{"status": st, "reason": why}])
    except StopIteration as e:
        out = e.value
    return ops, out


R.WINDOW_TACTIC = "orig"
ops, out = _drive_window([("completed", None), ("failed", "window_closed (open_door it first)")])
check("WINDOW orig: opened, shut again -> climb fails, gives up", ops == ["open_door", "climb_window"] and not out, str(ops))
R.WINDOW_TACTIC = "retry"
ops, out = _drive_window([("completed", None), ("failed", "window_closed (open_door it first)")])
check("...retry: smash, clear the glass, climb", ops == ["open_door", "climb_window", "smash_window", "clear_glass",
                                                         "climb_window"] and out, str(ops))
R.WINDOW_TACTIC = "orig"

# A/B forcing: TIRE TEST sprints until the moodle reaches 2; WINDOW TEST enters the nearest window
R.TIRE_TEST = True
ctx = R.Ctx(World()); ctx.state = base_state(); ctx.state["self"]["moodles"] = {"ENDURANCE": 0}
g = R.tire_test(ctx); a = next(g)
a2 = g.send([{"status": "completed"}])
ctx.state["self"]["moodles"]["ENDURANCE"] = 2
try:
    g.send([{"status": "completed"}]); done = False
except StopIteration:
    done = True
check("TIRE TEST: sprint legs back and forth, stop once tired", a[0]["op"] == "sprint_to" and a2[0]["x"] != a[0]["x"]
      and done, str((a, a2)))
check("...not again within TEST_EVERY_S", list(R.tire_test(ctx)) == [])
R.TIRE_TEST = False
R.WINDOW_TEST = True
ctx = R.Ctx(World()); ctx.state = base_state()
ctx.state["vision"]["exits"] = [{"type": "window", "x": 110, "y": 200, "z": 0, "open": True}]
a = next(R.window_test(ctx))
check("WINDOW TEST: climbs the open window in reach", a[0] == {"op": "climb_window", "x": 110, "y": 200, "z": 0}, str(a))
R.WINDOW_TEST = False

# HEAL TACTIC (#75): point 9 proof run, 84.9 min -- one scratch OPEN and unbandaged, the rest
# dressed with dirty rags, nothing carried to dress it; hunger 0.64, a known water source near
def _st75(**kw):
    st = base_state(self__health=60, self__stats={"hunger": 0.64, "thirst": 0.12})
    st["self"]["body"] = [
        {"part": "Hand_L", "bandaged": True, "bandage_dirty": True, "bleeding": False},
        {"part": "Hand_R", "bandaged": True, "bandage_dirty": True, "bleeding": False, "glass": True},
        {"part": "UpperArm_L", "bandaged": False, "scratched": True, "open": True, "bleeding": False},
        {"part": "Head", "bandaged": True, "bandage_dirty": True, "bleeding": False}]
    st["inventory"] = [{"id": "Base.Cigarillo", "n": 1, "food": True}]
    st["vision"]["containers"] = [{"x": 103, "y": 200, "z": 0, "n": 3, "searched": False}]
    for k, v in kw.items():
        st["self"][k] = v
    return st


def _heal75(tactic, st=None, world=None):
    U.HEAL_TACTIC = tactic
    w = world or World()
    st = st or _st75()
    f = U.features(st, w); f["pressure"] = 0.0
    return U.urgencies(f), f, w


_u, _f, _ = _heal75("orig")
ctx = R.Ctx(World()); ctx.state = _st75()
try:
    next(R.heal_self(ctx)); _res = "yielded"
except StopIteration as e:
    _res = e.value
check("HEAL #75 orig: open scratch, nothing to dress it -> heal_self leads (0.9) and its routine sends nothing",
      max(_u, key=_u.get) == "heal_self" and _u["heal_self"] >= 0.9 and _res is False, str((_u["heal_self"], _res)))
_u, _f, _ = _heal75("able")
check("...able: heal_self scores 0, so food / water / loot lead", _u["heal_self"] == 0.0
      and max(_u, key=_u.get) in ("find_food", "find_water", "loot_building"), str(_u))
_st = _st75(); _st["inventory"].append({"id": "Base.RippedSheets", "n": 1, "bandage": True})
_u, _, _ = _heal75("able", _st)
check("...able: a clean bandage carried -> heal_self scores again", _u["heal_self"] >= 0.8, str(_u["heal_self"]))
_st = _st75(); _st["inventory"].append({"id": "Base.Tshirt_White", "n": 1, "rag": True})
_u, _, _ = _heal75("able", _st)
check("...able: a rag carried -> heal_self scores", _u["heal_self"] >= 0.8, str(_u["heal_self"]))
_st = _st75(); _st["vision"]["exits"] = [{"type": "window", "x": 105, "y": 200, "z": 0, "curtains": True}]
_u, _, _ = _heal75("able", _st)
check("...able: curtains in view alone -> 0 (they flicker in and out of view; loot takes them down)",
      _u["heal_self"] == 0.0, str(_u["heal_self"]))
_st = _st75(); _st["self"]["body"][2]["bleeding"] = True
_u, _, _ = _heal75("able", _st)
check("...able: a REAL bleed with nothing -> still 0.9+ (strip a shirt and rip it)", _u["heal_self"] >= 0.9, str(_u["heal_self"]))
_st = _st75(); _st["inventory"].append({"id": "Base.BandageDirty", "n": 1, "bandage": True, "dirty": True})
_u, _, _ = _heal75("able", _st)
check("...able: only a dirty bandage, no real bleed -> 0 (the routine refuses it)", _u["heal_self"] == 0.0, str(_u["heal_self"]))
# backoff: the failed routine sets heal_idle_until; heal_self scores 0 until it passes
U.HEAL_TACTIC = "backoff"
_logs = []
ctx = R.Ctx(World()); ctx.state = _st75(); ctx.log = lambda k, **kw: _logs.append(k)
try:
    next(R.heal_self(ctx))
except StopIteration:
    pass
_u, _, _ = _heal75("backoff", world=ctx.world)
check("...backoff: a failed heal_self logs heal_idle and then scores 0",
      "heal_idle" in _logs and _u["heal_self"] == 0.0, str((_logs, _u["heal_self"])))
ctx.world.heal_idle_until = 0
_u, _, _ = _heal75("backoff", world=ctx.world)
check("...backoff over -> heal_self scores again", _u["heal_self"] >= 0.9, str(_u["heal_self"]))
U.HEAL_TACTIC = "orig"
_logs = []
ctx = R.Ctx(World()); ctx.state = _st75(); ctx.log = lambda k, **kw: _logs.append(k)
try:
    next(R.heal_self(ctx))
except StopIteration:
    pass
check("...orig: no heal_idle", "heal_idle" not in _logs and not getattr(ctx.world, "heal_idle_until", 0), str(_logs))
# selector replay: heal_self routine ends at once, 10 times in a row
for _tac, _want in (("orig", True), ("able", False), ("both", False)):
    U.HEAL_TACTIC = _tac
    _sel = U.Selector(U.load_weights()); _w = World(); _picks = []
    _w.heal_idle_until = 0
    for _i in range(10):
        _f = U.features(_st75(), _w); _f["pressure"] = 0.0
        _g, _ = _sel.choose(_f, routine_done=True, now=1000.0 + _i * 30)
        _picks.append(_g)
    check(f"...replay {_tac}: heal_self held every pick = {_want}", all(p == "heal_self" for p in _picks) == _want, str(_picks))
U.HEAL_TACTIC = "orig"
# WOUND TEST (#75 A/B forcing): calm, not bleeding -> drop every bandage and rag carried
R.WOUND_TEST = True
ctx = R.Ctx(World()); ctx.state = _st75()
ctx.state["inventory"] += [{"id": "Base.RippedSheets", "n": 2, "bandage": True},
                           {"id": "Base.Tshirt_White", "n": 1, "rag": True},
                           {"id": "Base.Tshirt_DefaultTEXTURE", "n": 1, "rag": True, "in": "worn"}]
a = next(R.wound_test(ctx))
check("WOUND TEST: drops carried bandages and rags, not worn clothes",
      a[0]["op"] == "drop_items" and a[0]["filter"]["items"] == ["Base.RippedSheets", "Base.Tshirt_White"], str(a))
check("...not again within WOUND_TEST_S", list(R.wound_test(ctx)) == [])
ctx = R.Ctx(World()); ctx.state = _st75(); ctx.state["self"]["body"][2]["bleeding"] = True
ctx.state["inventory"].append({"id": "Base.RippedSheets", "n": 2, "bandage": True})
check("...never while really bleeding", list(R.wound_test(ctx)) == [])
R.WOUND_TEST = False

# SWITCH TACTIC (#79): point 9 proof run 20261214_071846_s1, densest stretch -- unarmed,
# health 100, hunger 0.48, thirst 0.36, a known water source far off; one aware zombie at
# 8 tiles and 6 more out past 10 (pressure ~2.5), a second aware one at 14-17 tiles stepping in and out of CHASE_SIGHT every 2 s.
def _st79(second_in):
    st = base_state(self__stats={"hunger": 0.48, "thirst": 0.36})
    zs = [{"id": 1, "x": 108.5, "y": 200.5, "dist": 8.0, "reach": True, "aware": True},
          {"id": 2, "x": 100.5, "y": 186.5 if second_in else 183.5, "dist": 14.0 if second_in else 17.0,
           "reach": True, "aware": True}]
    st["vision"]["zombies"] = zs
    st["vision"]["zombies_within_30"] = 8
    return st


def _replay79(tactic, secs=60, step=1.0):
    U.SWITCH_TACTIC = tactic
    sel = U.Selector(U.load_weights()); w = World(); picks = []
    sel.current, sel.switched_at = "find_water", 900.0
    for i in range(int(secs / step)):
        now = 1000.0 + i * step
        f = U.features(_st79((i // 2) % 2 == 0), w)
        g, _ = sel.choose(f, routine_done=False, now=now)
        picks.append(g)
    U.SWITCH_TACTIC = "orig"
    return sum(1 for a, b in zip(picks, picks[1:]) if a != b), picks


_f = U.features(_st79(True), World())
check("SWITCH #79 setup: two aware within 15 -> chasers 2, unarmed chased", _f["chasers"] == 2 and U.chased_unarmed(_f))
_n_orig, _p = _replay79("orig")
check("...orig: flee_area <-> find_water every chaser flicker (>= 10 switches a minute)", _n_orig >= 10, str((_n_orig, _p)))
_n_hold, _p = _replay79("hold")
check("...hold: the flicker no longer moves the goal (<= 2 switches, flee kept)",
      _n_hold <= 2 and _p[-1] == "flee_area", str((_n_hold, _p)))
_n_com, _p = _replay79("commit")
check("...commit: at most one switch in and out per FLEE_HOLD_S", _n_com <= 2 * 60 / U.FLEE_HOLD_S + 1 and _n_com < _n_orig,
      str((_n_com, _p)))
U.SWITCH_TACTIC = "hold"
_sel = U.Selector(U.load_weights())
_a = _sel.hold_chasers({"chasers": 2}, 0.0)["chasers"]; _b = _sel.hold_chasers({"chasers": 0}, 10.0)["chasers"]
_c = _sel.hold_chasers({"chasers": 0}, 16.0)["chasers"]; _d = _sel.hold_chasers({"chasers": 1}, 16.0)["chasers"]
check("...hold_chasers: peak kept 15 s, then the count falls to what is seen", (_a, _b, _c, _d) == (2, 2, 0, 1), str((_a, _b, _c, _d)))
U.SWITCH_TACTIC = "commit"
_sel = U.Selector(U.load_weights()); _sel.current, _sel.switched_at = "flee_area", 1000.0
_f = U.features(base_state(self__stats={"hunger": 0.9, "thirst": 0.0}), World())
check("...commit: a finished flee routine still hands over at once",
      _sel.choose(dict(_f), routine_done=True, now=1001.0)[0] != "flee_area")
U.SWITCH_TACTIC = "orig"

print()
print("ALL AGENT TESTS PASSED" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")
sys.exit(1 if FAILS else 0)
