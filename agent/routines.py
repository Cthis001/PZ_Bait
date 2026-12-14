"""
Tactical routines (PLAN 3.3): one per goal, each a GENERATOR that yields a
list of bridge actions and is sent back the terminal ack results:

    res = yield [{"op": "search_container", "x": .., "y": .., "z": ..}]

The executor (runtime.py) sends the actions, waits for a terminal ack and
resumes the generator with the results. A routine reads the freshest state
from `ctx.state`. It returns True (goal done) or False (could not).

Routines decide WHAT to do; how each op is carried out (walk adjacent,
vanilla timed actions, MP quirks) is entirely the bridge's job.
"""
from __future__ import annotations

import math
import os
import time

from world import INTENT_LEG, ZMAP_HOT, ZMAP_PASS, ZMAP_GROUP
from utility import KILL_FOCUS
import utility as U


def _seg_dist(o, x0, y0, x1, y1):
    vx, vy = x1 - x0, y1 - y0
    t = max(0.0, min(1.0, ((o["x"] - x0) * vx + (o["y"] - y0) * vy) / (vx * vx + vy * vy or 1e-9)))
    return math.hypot(o["x"] - (x0 + t * vx), o["y"] - (y0 + t * vy))

LOOT_TAGS = ["Food", "Water", "Weapon", "Bandage", "Bag", "Rag", "Makeshift"]
# bandages wanted on hand; cloth (sheets, unworn cotton clothing -- zombie
# corpses' too) is looted until bandages + RAG_CARRY rippable items reach it
BANDAGE_WANT, RAG_CARRY = 4, 2
MAX_CONTAINERS = 6


def ok(res) -> bool:
    return bool(res) and res[0].get("status") == "completed"


def reason(res) -> str:
    return (res[0].get("reason") or "") if res else "no_ack"


class Ctx:
    """What a routine may read: the latest state and the world model."""
    def __init__(self, world):
        self.world = world
        self.state = None
        self.log = lambda *a, **k: None


def me(ctx):
    return ctx.state["self"]


# ------------------------------------------------------------------ building blocks
HEAVY = 0.85         # carry / carry_max above this -> drop junk first
LIGHT = 0.70         # ... down to this
KEEP_FOOD = 4        # food items kept when even dropping junk is not enough
FOOD_CARRY = 8       # stop LOOTING food at this many items (2x what is kept)


def bandage_count(ctx):
    """CLEAN bandages: a dirty one heals nothing (ISApplyBandage gives it life 0)."""
    return sum(i.get("n", 1) for i in ctx.state.get("inventory", [])
               if i.get("bandage") and not i.get("dirty") and i.get("in") != "worn")


def dirty_bandaged(ctx):
    return any(b.get("bandage_dirty") for b in ctx.state["self"].get("body", []))


def rag_count(ctx):
    return sum(i.get("n", 1) for i in ctx.state.get("inventory", []) if i.get("rag") and i.get("in") != "worn")


def food_count(ctx):
    return sum(i.get("n", 1) for i in ctx.state.get("inventory", []) if i.get("food") and i.get("in") != "worn")


def carry(ctx):
    m = me(ctx)
    return m.get("carry", 0.0), max(1.0, m.get("carry_max", 8.0))


def junk(ctx):
    """What Tom can drop, heaviest first, as (inventory entry, count).
    Never worn or held; never water, bandages, the best weapon or the first
    wearable bag; food only past KEEP_FOOD items, and only if nothing else
    is left to drop."""
    inv = [i for i in ctx.state.get("inventory", []) if i.get("in") != "worn"]
    held = ctx.state["self"].get("equipped", {}).get("primary")
    weapons = sorted([i for i in inv if i.get("weapon")], key=lambda i: -(i.get("cond") or 0))
    keep_weapon = held or (weapons[0]["id"] if weapons else None)
    bags = [i for i in inv if i.get("bag")]
    keep_bag = bags[0]["id"] if bags else None
    out, food = [], []
    for i in inv:
        if i.get("water", 0) > 0 or i.get("bandage"):
            continue
        n = i["n"]
        if i.get("weapon") and i["id"] == keep_weapon:
            n -= 1
        if i.get("bag") and i["id"] == keep_bag:
            n -= 1
        if n <= 0:
            continue
        (food if i.get("food") else out).append((i, n))
    out.sort(key=lambda t: -(t[0].get("weight", 0) / max(1, t[0]["n"])))
    nfood = sum(i["n"] for i in inv if i.get("food"))
    extra = []
    for i, n in sorted(food, key=lambda t: -(t[0].get("weight", 0) / max(1, t[0]["n"]))):
        k = min(n, max(0, nfood - KEEP_FOOD))
        if k:
            extra.append((i, k)); nfood -= k
    return out + extra


def relieve(ctx):
    """Live (30-min check): Tom carried 4.3 over his limit and 140 takes
    failed 'no room' -- he never dropped anything, and an overloaded Tom is
    slow, which kills him when he has to run. Above HEAVY, drop junk until
    LIGHT. Returns True if anything was dropped."""
    c, cmax = carry(ctx)
    if c <= HEAVY * cmax:
        return False
    target, ids, n, dropped = LIGHT * cmax, [], 0, 0.0
    for i, k in junk(ctx):
        if c - dropped <= target:
            break
        per = i.get("weight", 0) / max(1, i["n"])
        take = k
        if per > 0:
            take = min(k, max(1, int((c - dropped - target) / per + 0.999)))
        ids.append(i["id"]); n += take; dropped += per * take
    if not ids:
        return False
    res = yield [{"op": "drop_items", "filter": {"items": ids[:16], "max_count": min(100, n)}}]
    ctx.log("relieved", items=ids[:16], count=n, kg=round(dropped, 2), status=res and res[0].get("status"))
    return ok(res)


def take_tags(ctx, tags):
    """Only what Tom still needs: one real weapon, one wearable bag."""
    inv = ctx.state.get("inventory", [])
    out = list(tags)
    held = ctx.state["self"].get("equipped", {}).get("primary")
    held_makeshift = held and any(i["id"] == held and i.get("makeshift") for i in inv)
    real = any(i.get("weapon") for i in inv) or bool(held and not held_makeshift)
    if "Weapon" in out and real:
        out.remove("Weapon")
    # a stand-in (plank, pan) only while Tom has NO weapon at all
    if "Makeshift" in out and (held or real or any(i.get("makeshift") for i in inv)):
        out.remove("Makeshift")
    if "Bag" in out and any(i.get("bag") for i in inv):
        out.remove("Bag")
    # live (flee check): with food uncapped Tom looted it and dropped it again
    # 7 times in 30 min (43 items, 18.5 kg, fresh meat among them)
    if "Food" in out and food_count(ctx) >= FOOD_CARRY:
        out.remove("Food")
    if "Rag" in out and (bandage_count(ctx) >= BANDAGE_WANT or rag_count(ctx) >= RAG_CARRY):
        out.remove("Rag")
    return out


def approach(ctx, x, y, z, within=INTENT_LEG, leg=INTENT_LEG, legs=6):
    """Walk toward (x, y) in legs of `leg` tiles until within `within` of it
    (a far target: a 40-tile walk fails square_not_loaded). True if there."""
    for _ in range(legs):
        m = me(ctx)
        d = math.hypot(x - m["x"], y - m["y"])
        if d <= within:
            return True
        # Issue 4: around a remembered party, not through it (world.leg_toward)
        tx, ty, turn, th0, th = ctx.world.leg_toward(ctx.state, x, y, leg)
        if turn:
            ctx.log("zmap_detour", turn=turn, threat=round(th0 or 0, 1), taken=round(th, 1),
                    goal=[int(x), int(y)], known=len(ctx.world.zombies))
        res = yield [{"op": "walk_to", "x": tx, "y": ty, "z": z}]
        if not ok(res):
            return False
    m = me(ctx)
    return math.hypot(x - m["x"], y - m["y"]) <= within


HOME_B_R = 20.0               # tiles: the house just left still comes first within this (#9)
UP_TRIES = 3                  # failed walks up to a house's top floor before giving it up (#9)


def loot(ctx, tags, max_containers=MAX_CONTAINERS):
    """Search nearby unsearched containers, take what matches `tags`.
    If none are known, walk toward the least-visited direction."""
    took = 0
    yield from relieve(ctx)
    for _ in range(max_containers):
        cleared = yield from clear_single(ctx)          # Issue 5: one about -> deal with it first
        if cleared in ("joined", "hurt"):
            return took > 0
        # regression scenario #13: a building with >= HOT_ZOMBIES zombies
        # around it is not entered -- re-target (the next container) instead
        cands = [c for c in ctx.world.unsearched(ctx.state) if not hot(ctx, c)]
        # finish the house he is in first (#9 loot trial, live 2026-12-09: 20 of
        # its 42 container squares searched, then on to the next house, nearest-first)
        b = ctx.state.get("vision", {}).get("building")
        indoors = isinstance(b, dict) and b.get("w")
        if indoors:
            ctx.world.home_b = b
        else:
            # sticky: a step out of a window or door is no reason to start on the
            # house next door (live: in, out at 80 s, then the neighbours')
            b = getattr(ctx.world, "home_b", None)
            m = me(ctx)
            if b and math.hypot(b["x"] + b["w"] / 2 - m["x"], b["y"] + b["h"] / 2 - m["y"]) > HOME_B_R:
                b = ctx.world.home_b = None
        if b:
            inside = lambda c: b["x"] <= c["x"] < b["x"] + b["w"] and b["y"] <= c["y"] < b["y"] + b["h"]
            cands.sort(key=lambda c: not inside(c))
        if b:
            # this floor done, a floor above -> up the stairs first (live: the ground
            # floor only, 22 of 42; the game's path finder takes the stairs).
            # UP_TRIES failed walks at most (live: a zombie on the landing cut the
            # first short, 64 %). Back up again while known containers up there are
            # unsearched (live: down for a fight, out of the door, then the house
            # next door with the top floor half done, 69 %). From just outside too.
            up = b.get("up")
            fails = getattr(ctx.world, "up_fails", {})
            been = getattr(ctx.world, "been_up", set())
            left_up = any(not c.get("searched") and c.get("n", 1) and c.get("z", 0) == up["z"] and inside(c)
                          for c in ctx.world.containers.values()) if up else False
            if (up and not any(inside(c) for c in cands) and int(me(ctx)["z"]) < up["z"]
                    and (b["id"] not in been or left_up) and fails.get(b["id"], 0) < UP_TRIES):
                ctx.log("loot_upstairs", building=b["id"], to=up, fails=fails.get(b["id"], 0), again=b["id"] in been)
                res = yield [{"op": "walk_to", "x": up["x"], "y": up["y"], "z": up["z"]}]
                if ok(res):
                    ctx.world.been_up = been | {b["id"]}
                    continue
                fails[b["id"]] = fails.get(b["id"], 0) + 1
                ctx.world.up_fails = fails
                return took > 0     # cut short (a zombie, a reflex): the next routine retries
        # the held container first (see world.INTENT_TTL_S): after a flee it
        # is no longer the nearest, and picking the nearest anew doubled him back
        it = ctx.world.intent("container", ctx.state)
        if it:
            rec = ctx.world.containers.get("%d,%d,%d" % (it["x"], it["y"], it["z"]))
            if rec and not rec.get("searched") and rec.get("n", 1) and not hot(ctx, rec):
                m = me(ctx)
                if math.hypot(rec["x"] - m["x"], rec["y"] - m["y"]) > INTENT_LEG:
                    there = yield from approach(ctx, rec["x"], rec["y"], rec["z"])
                    if not there:
                        ctx.world.clear_intent("container")
                        ctx.world.block(rec["x"], rec["y"])
                        break
                cands = [rec] + [c for c in cands if c is not rec]
            else:
                ctx.world.clear_intent("container")
        if not cands:
            break
        c = cands[0]
        ctx.world.set_intent("container", c["x"], c["y"], c["z"])
        res = yield [{"op": "search_container", "x": c["x"], "y": c["y"], "z": c["z"]}]
        if not ok(res) and reason(res).startswith("unreachable"):
            # live run 3: 31 of 32 containers sat behind closed doors. Open the
            # nearest closed, unlocked door near it and try once more.
            door = nearest_door(ctx, c)
            if door:
                dres = yield [{"op": "open_door", "x": door["x"], "y": door["y"], "z": door["z"]}]
                ctx.log("opened_door_for_container", door=door, status=dres and dres[0].get("status"))
                if not ok(dres):
                    # live (loop check 1): the same unreachable door was tried
                    # 3 times in 5 s, once per container behind it
                    ctx.world.block(door["x"], door["y"])
                if ok(dres):
                    res = yield [{"op": "search_container", "x": c["x"], "y": c["y"], "z": c["z"]}]
            # user (live): a LOCKED door and Tom never tried the windows. Use
            # an open one, else open it, else smash it and clear the glass.
            if not ok(res) and reason(res).startswith("unreachable"):
                # WINDOW TACTIC retry (#22): a window he can't reach -> the next one
                for _ in range(WINDOW_TRIES if WINDOW_TACTIC == "retry" else 1):
                    win = nearest_window(ctx, c)
                    if not win:
                        break
                    inside = yield from enter_window(ctx, win)
                    ctx.log("window_for_container", window=win, entered=inside)
                    if inside:
                        res = yield [{"op": "search_container", "x": c["x"], "y": c["y"], "z": c["z"]}]
                        break
                    if ctx.state["vision"].get("zombies") and any(
                            z["dist"] <= 10 for z in ctx.state["vision"]["zombies"]):
                        break             # cut short by one about: not the window's fault
        ctx.world.mark_searched(c)
        ctx.world.clear_intent("container")
        if not ok(res):
            ctx.log("search_failed", container=c, reason=reason(res))
            continue
        yield from relieve(ctx)
        c_now, cmax = carry(ctx)
        room = cmax - c_now
        want = take_tags(ctx, tags)
        if room < 0.3 or not want:
            ctx.log("take_skipped", container=c, room=round(room, 2), tags=want)
            continue
        n = 10
        if "Food" in want:
            n = min(n, max(2, FOOD_CARRY - food_count(ctx)))
        res = yield [{"op": "take_items", "x": c["x"], "y": c["y"], "z": c["z"],
                      "filter": {"tags": want, "max_count": n, "max_weight": round(min(50.0, room), 2)}}]
        if ok(res):
            took += 1
    if took == 0:
        tgt = ctx.world.explore_target(ctx.state)
        if tgt:
            # the held exploration target, in legs (see world.INTENT_TTL_S)
            # a door: up to it (on it, or the square before it) and open it, so the
            # rooms behind come into view
            # (#9: a house's door 2 tiles off counts as new; within 3 he'd "arrive"
            # without a step and see none of its containers)
            door = next((e for e in ctx.state["vision"].get("exits", []) if e.get("type") == "door"
                         and (e["x"], e["y"]) == (tgt[0], tgt[1])), None)
            there = yield from approach(ctx, tgt[0], tgt[1], tgt[2], within=1.6 if door else 3)
            ctx.log("explored", target=tgt, status="completed" if there else "failed", door=bool(door))
            ctx.world.clear_intent("explore")
            if there and door and not door.get("open") and not door.get("locked"):
                yield [{"op": "open_door", "x": door["x"], "y": door["y"], "z": door.get("z", 0)}]
            if not there or door:
                ctx.world.block(tgt[0], tgt[1])        # do not try that spot (or door) again
    return took > 0


HOT_ZOMBIES, HOT_RADIUS = 6, 10
RECLAIM_LEG = 25


def hot(ctx, c):
    """>= HOT_ZOMBIES zombies (reachable or not) within HOT_RADIUS of c."""
    zs = ctx.state["vision"].get("zombies", [])
    if sum(1 for z in zs if math.hypot(z["x"] - c["x"], z["y"] - c["y"]) <= HOT_RADIUS) >= HOT_ZOMBIES:
        return True
    # Issue 4: or a crowd remembered there (out of view now; fades over game days)
    return ctx.world.zmap_near(c["x"], c["y"], c.get("z", 0)) >= ZMAP_HOT


def nearest_door(ctx, c, within=10):
    best, bd = None, within
    for e in ctx.state["vision"].get("exits", []):
        if e.get("type") != "door" or e.get("open") or e.get("locked") or e.get("barricaded"):
            continue
        if ctx.world.is_blocked(e["x"], e["y"], within=0):
            continue
        d = math.hypot(e["x"] - c["x"], e["y"] - c["y"])
        if d <= bd:
            best, bd = e, d
    return best


def nearest_window(ctx, c, within=12):
    """The cheapest window near `c`: open or already smashed first, then a
    closed one (try opening), then a locked one (smash). Never barricaded."""
    best, bc = None, None
    for e in ctx.state["vision"].get("exits", []):
        if e.get("type") != "window" or e.get("barricaded"):
            continue
        d = math.hypot(e["x"] - c["x"], e["y"] - c["y"])
        if d > within or ctx.world.is_blocked(e["x"], e["y"], within=0):
            continue
        if e.get("open") or e.get("smashed"):
            cost = d
        elif e.get("locked") or e.get("perma_locked"):
            cost = d + 6          # smashing is loud
        else:
            cost = d + 3
        if bc is None or cost < bc:
            best, bc = e, cost
    return best


def window_now(ctx, w):
    """The window at w's square as the latest state sees it (or w)."""
    for e in ctx.state["vision"].get("exits", []):
        if e.get("type") == "window" and e["x"] == w["x"] and e["y"] == w["y"] and e.get("z", 0) == w.get("z", 0):
            return e
    return w


# WINDOW TACTIC (#22, A/B behind run_session --window). Dec 3-8: 49 of 93
# window entries for a container got in. 13 failed as climb_window
# "window_closed" right after open_door completed on it (11 of them with no
# other step between): the client saw it open, then it was shut (likely the
# server holding a lock the client did not see; not confirmed). 17 failed
# "unreachable" on the walk to the window, after which loot gave up on the
# container. "retry": a window still shut after opening it is smashed and
# cleared; one he can't reach is blocked and the next nearest is tried, up
# to WINDOW_TRIES.
WINDOW_TACTIC = os.environ.get("ZB_WINDOW", "retry")
WINDOW_TRIES = 3


def enter_window(ctx, w):
    """Get through window `w`: open it, or smash it; clear the glass from a
    smashed frame (climbing over shards cuts); climb through."""
    at = {"x": w["x"], "y": w["y"], "z": w["z"]}
    smashed = bool(w.get("smashed"))
    if not (w.get("open") or smashed):
        res = [{"status": "failed", "reason": "locked"}] if (w.get("locked") or w.get("perma_locked"))             else (yield [dict(at, op="open_door")])
        if not ok(res):
            res = yield [dict(at, op="smash_window")]
            if not ok(res):
                ctx.world.block(w["x"], w["y"])
                return False
            smashed = True
    if smashed and not w.get("glass_removed"):
        res = yield [dict(at, op="clear_glass")]
        if not ok(res) and not window_now(ctx, w).get("glass_removed"):
            # (the game's own view of the window wins over a failed ack: live,
            # the glass was gone and Tom walked away to a locked door)
            ctx.world.block(w["x"], w["y"])
            return False
    res = yield [dict(at, op="climb_window")]
    if WINDOW_TACTIC == "retry" and not ok(res) and reason(res).startswith("window_closed"):
        ctx.log("window_reshut", x=w["x"], y=w["y"])
        res = yield [dict(at, op="smash_window")]
        if ok(res):
            yield [dict(at, op="clear_glass")]
            res = yield [dict(at, op="climb_window")]
    if not ok(res):
        ctx.world.block(w["x"], w["y"])
    return ok(res)


def first_item(ctx, pred):
    for i in ctx.state.get("inventory", []):
        if pred(i):
            return i
    return None


# ------------------------------------------------------------------ goals
def fetch_weapon(ctx):
    """Unarmed and a real weapon is remembered in a searched container: go
    and take it. The container's weapon count is cleared whatever happens, so
    a weapon that is gone (or unreachable) is not chased twice."""
    if "Weapon" not in take_tags(ctx, ["Weapon"]):
        return False
    c = ctx.world.known_weapon(ctx.state)
    if not c:
        # nothing remembered: go back to where he died -- his body holds his
        # old weapon (loop check 7: 86 containers searched, not one weapon;
        # the server world is looted bare by earlier runs)
        g = ctx.world.nearest_grave(ctx.state)
        if not g:
            return False
        g["reclaimed"] = True
        res = None
        leg = RECLAIM_LEG
        for _ in range(8):                  # far away: short legs (live: a 40-tile leg was "square_not_loaded")
            m = me(ctx)
            dx, dy = g["x"] - m["x"], g["y"] - m["y"]
            d = math.hypot(dx, dy)
            if d <= 3:
                break
            k = min(1.0, leg / d)
            res = yield [{"op": "walk_to", "x": int(m["x"] + dx * k), "y": int(m["y"] + dy * k), "z": g["z"]}]
            if not ok(res):
                if reason(res).startswith("square_not_loaded") and leg > 12:
                    leg = 12
                    continue
                break
        ctx.log("reclaim_body", grave={k: g[k] for k in ("x", "y", "z")}, status=res and res[0].get("status"),
                reason=reason(res))
        return res is None or ok(res)   # loot() then searches the corpse in view like any container
    at = {"x": c["x"], "y": c["y"], "z": c["z"]}
    take = dict(at, op="take_items", filter={"tags": ["Weapon", "Makeshift"], "max_count": 1})
    res = yield [take]
    if not ok(res) and reason(res).startswith("square_not_loaded"):
        res = yield [dict(at, op="walk_to")]
        res = yield [take]
    c["weapons"] = c["makeshift"] = 0
    ctx.log("fetch_weapon", container=at, status=res and res[0].get("status"), reason=reason(res))
    return ok(res)


# WASH (user, 2026-12-01): "Tom has 41 dirty rags he is carrying. Better if they
# were 41 clean rags" -- "it is wash rags under a context menu when clicking on
# the sink. The bottle idea should only be if it's extra water and he isn't
# near a clean water source." With WASH_MIN+ dirty ones and nothing in view:
#   a known clean source within WASH_RADIUS -> go there, wash at it (op
#   wash_rags x,y: the sink's Wash menu, up to 50 a command, WASH_ROUNDS);
#   none near -> only carried water above WASH_KEEP_L litres (op wash_rags
#   without x,y: CleanBandage, 0.5 L a rag).
WASH_MIN, WASH_RADIUS, WASH_ROUNDS, WASH_KEEP_L = 3, 25, 3, 1.0
WASH_UNITS = 4               # ISWashClothing.GetRequiredWater for a rag


def dirty_rags(ctx):
    return sum(i.get("n", 1) for i in ctx.state.get("inventory", []) if i.get("bandage") and i.get("dirty"))


def carried_water(ctx):
    return sum(i.get("water", 0.0) for i in ctx.state.get("inventory", []))


def wash(ctx):
    if dirty_rags(ctx) < WASH_MIN or ctx.state["vision"].get("zombies"):
        return False
    # a source that can wash at least one (4 units a rag): not a near-dry fixture
    src = ctx.world.nearest_water(ctx.state, radius=WASH_RADIUS, min_litres=WASH_UNITS - 0.01)
    if src:
        there = yield from approach(ctx, src["x"], src["y"], src["z"], within=INTENT_LEG)
        if not there:
            return False
        washed = False
        for _ in range(WASH_ROUNDS):
            if dirty_rags(ctx) == 0 or ctx.state["vision"].get("zombies"):
                break
            res = yield [{"op": "wash_rags", "x": src["x"], "y": src["y"], "z": src["z"], "max": 50}]
            ctx.log("wash", at="sink", status=res and res[0].get("status"), reason=reason(res), dirty_left=dirty_rags(ctx))
            if not ok(res):
                if reason(res).startswith("source_low"):
                    # the memory said more than the sink has: correct it
                    w = ctx.world.water.get("%d,%d,%d" % (src["x"], src["y"], src["z"]))
                    if w:
                        w["litres"] = 0.0
                break
            washed = True
        return washed
    # no clean water near: spare carried water only (some kept for drinking)
    if carried_water(ctx) - WASH_KEEP_L >= 0.5:
        res = yield [{"op": "wash_rags", "max": 10, "keep": WASH_KEEP_L}]
        ctx.log("wash", at="bottle", status=res and res[0].get("status"), reason=reason(res), dirty_left=dirty_rags(ctx))
        return ok(res)
    return False


# A/B FORCING (#5, #22): rest arm 20261208_193228 (6 lives x 9 min) was never
# tired (endurance moodle >= 2 in 0 % of samples) and met no window, so the
# arms measured nothing. TIRE TEST (run_session --tire-test): calm, at most
# once each TEST_EVERY_S, Tom sprints back and forth (real exertion; the server
# resets a client Stats:set) until the moodle reaches 2 or TIRE_MAX_S, then
# the agent carries on and rest should follow. WINDOW TEST (--window-test):
# calm, at most once each TEST_EVERY_S, get in through the nearest window
# within WINDOW_TEST_R (enter_window, as loot does) and log the outcome.
TIRE_TEST = os.environ.get("ZB_TIRE_TEST") == "1"
WINDOW_TEST = os.environ.get("ZB_WINDOW_TEST") == "1"
TEST_EVERY_S, TIRE_MAX_S, TIRE_LEG, WINDOW_TEST_R = 150, 120, 20, 25


def _test_calm(ctx):
    return not any(z["dist"] <= 20 for z in ctx.state["vision"].get("zombies", []))


# WOUND TEST (#75 A/B only, --wound-test): the stall needs an open wound with
# nothing to dress it, which a 9-minute pack sprint rarely leaves (8 sprints, 0
# stalls: T0 dressed every wound in 20-100 s). Calm and not really bleeding, Tom
# drops every bandage and rag he carries at the start of loot, food, water, heal
# and rest routines (at most each WOUND_TEST_S), so a pack's scratch stays open.
WOUND_TEST = os.environ.get("ZB_WOUND_TEST") == "1"
WOUND_TEST_S = 20


def wound_test(ctx):
    if not WOUND_TEST or time.time() - getattr(ctx.world, "wound_test_at", 0) < WOUND_TEST_S:
        return
    if not _test_calm(ctx) or any(b.get("bleeding") and not b.get("bandaged")
                                  for b in me(ctx).get("body", [])):
        return
    ids = sorted({i["id"] for i in ctx.state.get("inventory", [])
                  if (i.get("bandage") or i.get("rag")) and i.get("in") != "worn"})
    if not ids:
        return
    ctx.world.wound_test_at = time.time()
    res = yield [{"op": "drop_items", "filter": {"items": ids[:16], "max_count": 100}}]
    ctx.log("wound_test", items=ids[:16], status=res and res[0].get("status"))


def tire_test(ctx):
    if not TIRE_TEST or time.time() - getattr(ctx.world, "tire_test_at", 0) < TEST_EVERY_S:
        return
    if not _test_calm(ctx) or me(ctx).get("moodles", {}).get("ENDURANCE", 0) >= 2:
        return
    ctx.world.tire_test_at = time.time()
    t0, leg = time.time(), 0
    ctx.log("tire_test")
    while time.time() - t0 < TIRE_MAX_S and me(ctx).get("moodles", {}).get("ENDURANCE", 0) < 2:
        leg += 1
        m = me(ctx)                       # from where he is now (smoke 20261208_210109: a stale
        res = yield [{"op": "sprint_to", "x": int(m["x"]) + (TIRE_LEG if leg % 2 else -TIRE_LEG),   # start point
                      "y": int(m["y"]), "z": int(m["z"])}]                                          # was 300+ off)
        if not ok(res) and ("reflex" in reason(res) or "out_of_range" in reason(res)):
            break
    ctx.log("tire_test_end", endur=me(ctx).get("moodles", {}).get("ENDURANCE", 0), s=round(time.time() - t0), legs=leg)


def window_test(ctx):
    if not WINDOW_TEST or time.time() - getattr(ctx.world, "window_test_at", 0) < TEST_EVERY_S:
        return
    if not _test_calm(ctx):
        return
    win = nearest_window(ctx, me(ctx), within=WINDOW_TEST_R)
    if not win:
        return
    ctx.world.window_test_at = time.time()
    inside = yield from enter_window(ctx, win)
    ctx.log("window_for_container", window=win, entered=inside, test=True)


def loot_building(ctx):
    yield from wound_test(ctx)          # A/B forcing only (#75)
    yield from tire_test(ctx)           # A/B forcing only (#5)
    yield from window_test(ctx)         # A/B forcing only (#22)
    yield from _skills.skill_test(ctx)  # A/B forcing only (skill routines)
    yield from fetch_dropped(ctx)       # a weapon a fall dropped first (#59)
    got = yield from loot_bodies(ctx)      # the fresh kills first (#51)
    got = (yield from fetch_weapon(ctx)) or got
    got = (yield from loot(ctx, LOOT_TAGS)) or got
    yield from arm(ctx)                 # a weapon just looted goes in hand
    # bandages BEFORE the next fight: ripping takes time a bleeding,
    # chased Tom does not have (soak 4 life 2)
    if bandage_count(ctx) == 0 and not ctx.state["vision"].get("zombies"):
        yield from make_bandages(ctx)
    yield from wash(ctx)                # dirty rags into clean ones at a nearby sink
    return got


FAR_WATER = 2000.0            # tiles: any remembered clean source beats dying of thirst


def find_water(ctx):
    yield from wound_test(ctx)          # A/B forcing only (#75)
    yield from fetch_dropped(ctx)       # #59: the bat by the fence before the long walk
    if any(i.get("water", 0) > 0 for i in ctx.state.get("inventory", [])):
        res = yield [{"op": "drink"}]
        return ok(res)
    # live run 3: 24 failed find_water routines -- the world has taps; use them
    src = ctx.world.nearest_water(ctx.state)          # the held water target first
    if not src:
        # 3-hour check (20261202_004932): drank in town, explored 400+ tiles
        # east for food; nothing within 40, 125 failed routines, died of
        # thirst with ~30 clean sources remembered. Head back to the nearest.
        src = ctx.world.nearest_water(ctx.state, radius=FAR_WATER)
        if src:
            ctx.log("far_water", x=src["x"], y=src["y"],
                    dist=round(math.hypot(src["x"] - me(ctx)["x"], src["y"] - me(ctx)["y"]), 1))
    if (U.WATER_TACTIC in ("taint", "drinks") and ctx.state["self"].get("stats", {}).get("thirst", 0) >= U.TAINT_T
            and (not src or math.hypot(src["x"] - me(ctx)["x"], src["y"] - me(ctx)["y"]) > 40)):
        t = ctx.world.nearest_tainted(ctx.state, 40)      # #60 TAINT: a near tainted one over a far clean one
        if t:
            ctx.log("taint_water", x=t["x"], y=t["y"])
            cleared = yield from clear_single(ctx)
            if cleared in ("joined", "hurt"):
                return False
            there = yield from approach(ctx, t["x"], t["y"], t["z"])
            res = (yield [{"op": "drink", "x": t["x"], "y": t["y"], "z": t["z"], "allow_tainted": True}]) if there else None
            if ok(res):
                return True
            ctx.world.block(t["x"], t["y"])
            return False
    if src:
        cleared = yield from clear_single(ctx)          # Issue 5: one about -> deal with it first
        if cleared in ("joined", "hurt"):
            return False
        d0 = math.hypot(src["x"] - me(ctx)["x"], src["y"] - me(ctx)["y"])
        there = yield from approach(ctx, src["x"], src["y"], src["z"])
        if not there and math.hypot(src["x"] - me(ctx)["x"], src["y"] - me(ctx)["y"]) <= d0 - INTENT_LEG:
            return False        # still on the way to a far source: no block, next routine walks on
        res = (yield [{"op": "drink", "x": src["x"], "y": src["y"], "z": src["z"]}]) if there else None
        if ok(res):
            ctx.world.clear_intent("water")
            # top up a carried container while here (fails harmlessly if none)
            yield [{"op": "fill_water", "x": src["x"], "y": src["y"], "z": src["z"]}]
            yield from wash(ctx)            # at the sink anyway: wash dirty rags
            return True
        ctx.world.clear_intent("water")
        ctx.world.block(src["x"], src["y"])
    # unarmed sprint u1: life 1 searched 26 containers for food over 13 min
    # with a Food-only filter -- unarmed all along. take_tags drops the weapon
    # tags once Tom has one, so this costs nothing when armed.
    return (yield from loot(ctx, ["Water", "Food", "Weapon", "Makeshift"]))


# PANTRY (#60, 3-hour baseline 20261207_064336_s1): Tom ate once in 3 hours.
# 147 searches found no food: they were corpses and houses near the start,
# while 39 grocer stands, 23 metal shelves and 7 fridges he had SEEN (holding
# items) were never searched -- loot() only looks within 25 tiles, and he
# passed the store mid-flee. FOOD_TACTIC pantry (run_session --food): hungry,
# no food carried and no food-type container within 25 -> walk to the
# remembered unsearched one most likely to hold food (PANTRY_TYPES weight
# over distance) within FAR_FOOD, not hot, then loot there.
FOOD_TACTIC = os.environ.get("ZB_FOOD", "pantry")
FAR_FOOD = 300.0
PANTRY_TYPES = {"grocerstand": 3.0, "fridge": 3.0, "freezer": 3.0, "displaycasebakery": 3.0,
                "displaycasebutcher": 2.0, "counter": 2.0, "metal_shelves": 2.0, "shelves": 2.0,
                "overhead": 1.5, "crate": 1.0, "cardboardbox": 1.0, "smallbox": 1.0, "stove": 1.0}


def pantry_target(ctx):
    """The remembered unsearched food-type container to walk to, or None (one is near already)."""
    if any(c.get("type") in PANTRY_TYPES for c in ctx.world.unsearched(ctx.state)):
        return None                       # loot() takes it from here
    m = me(ctx)
    best, bs = None, 0.0
    for c in ctx.world.unsearched(ctx.state, radius=FAR_FOOD):
        w = PANTRY_TYPES.get(c.get("type"))
        if not w or hot(ctx, c) or ctx.world.is_blocked(c["x"], c["y"], within=0):
            continue
        if U.WATER_TACTIC == "tether" and ctx.world.water_dist(
                {"self": {"x": c["x"], "y": c["y"], "z": c.get("z", 0)}}, U.TETHER_R) is None:
            continue                      # #60 TETHER: no known water near it
        s = w / (10.0 + math.hypot(c["x"] - m["x"], c["y"] - m["y"]))
        if s > bs:
            best, bs = c, s
    return best


def find_food(ctx):
    yield from wound_test(ctx)          # A/B forcing only (#75)
    yield from fetch_dropped(ctx)       # #59
    food = first_item(ctx, lambda i: i.get("food"))
    if food and ctx.state["self"].get("stats", {}).get("hunger", 0) > 0.1:
        res = yield [{"op": "eat", "item": food["id"]}]
        return ok(res)
    if FOOD_TACTIC == "pantry":
        c = pantry_target(ctx)
        if c:
            m = me(ctx)
            ctx.log("pantry", x=c["x"], y=c["y"], type=c.get("type"), n=c.get("n"),
                    dist=round(math.hypot(c["x"] - m["x"], c["y"] - m["y"]), 1))
            there = yield from approach(ctx, c["x"], c["y"], c["z"], within=15)
            if not there:
                return False            # on the way: the next find_food walks on
    # FORAGE RATHER THAN STARVE (scenario 10, #37): no food carried and nothing
    # unsearched within reach (a forest) -- search the ground. find_food outranks
    # the forage goal itself (hunger x 3 vs FORAGE_U), so the fallback lives here.
    if "forage" in U.SKILLS and not ctx.world.unsearched(ctx.state):
        return (yield from _skills.forage(ctx))
    return (yield from loot(ctx, ["Food", "Weapon", "Makeshift"]))   # see find_water


def make_bandages(ctx):
    """No bandage carried: rip carried cloth; with none, take down curtains
    from a window in view first (a Sheet rips into 10)."""
    if bandage_count(ctx) > 0:
        return True
    if rag_count(ctx) == 0:
        win = nearest_curtain(ctx)
        if not win:
            # bleeding with nothing to bandage: take a worn shirt off and rip it
            # (live: fresh spawns bled out at ~2 health/s; clothing also guards
            # against bites, so only when actually bleeding)
            if not any(b.get("bleeding") and not b.get("bandaged") for b in ctx.state["self"].get("body", [])):
                return False
            res = yield [{"op": "strip"}]
            ctx.log("strip", status=res and res[0].get("status"), reason=reason(res))
            if not ok(res):
                return False
            res = yield [{"op": "rip"}]
            ctx.log("rip", status=res and res[0].get("status"), reason=reason(res))
            return ok(res)
        res = yield [{"op": "take_curtain", "x": win["x"], "y": win["y"], "z": win["z"]}]
        ctx.log("take_curtain", window=win, status=res and res[0].get("status"), reason=reason(res))
        if not ok(res):
            ctx.world.block(win["x"], win["y"])
            return False
    res = yield [{"op": "rip"}]
    ctx.log("rip", status=res and res[0].get("status"), reason=reason(res))
    return ok(res)


def nearest_curtain(ctx, within=15):
    m = me(ctx)
    best, bd = None, within
    for e in ctx.state["vision"].get("exits", []):
        if e.get("type") != "window" or not e.get("curtains") or ctx.world.is_blocked(e["x"], e["y"], within=0):
            continue
        d = math.hypot(e["x"] - m["x"], e["y"] - m["y"])
        if d <= bd:
            best, bd = e, d
    return best


def unbandaged_wound(ctx):
    return any(not b.get("bandaged") and (b.get("bleeding") or b.get("bitten") or b.get("scratched")
                                          or b.get("deep_wound")) for b in ctx.state["self"].get("body", []))


HEAL_IDLE_S = 60             # HEAL TACTIC backoff (#75): a failed heal_self scores 0 this long


def heal_self(ctx):
    """Bandage open wounds, then swap dirty bandages for clean ones (user:
    healing is slowed with dirty rags -- keep worn rags clean)."""
    yield from wound_test(ctx)          # A/B forcing only (#75)
    done = yield from _heal_self(ctx)
    if not done and U.HEAL_TACTIC in ("backoff", "both"):
        ctx.world.heal_idle_until = time.time() + HEAL_IDLE_S
        ctx.log("heal_idle", s=HEAL_IDLE_S)
    return done


def _heal_self(ctx):
    done = False
    if unbandaged_wound(ctx):
        if bandage_count(ctx) == 0:
            made = yield from make_bandages(ctx)
            bleeding = any(b.get("bleeding") and not b.get("bandaged") for b in ctx.state["self"].get("body", []))
            if not made and not (bleeding and any(i.get("bandage") for i in ctx.state.get("inventory", []))):
                return False                   # (a dirty one still stops a bleed)
        res = yield [{"op": "bandage"}]
        done = ok(res)
    for _ in range(4):
        if not dirty_bandaged(ctx):
            break
        if bandage_count(ctx) == 0:
            made = yield from make_bandages(ctx)
            if not made:
                break
        res = yield [{"op": "bandage", "replace": True}]
        ctx.log("bandage_swap", status=res and res[0].get("status"), reason=reason(res))
        if not ok(res):
            break
        done = True
    return done


# REST (see utility.REST_EN): bandage first (the time is used to heal), then sit
# (x5 endurance regained, javap 42.22.2) where nothing is within REST_CLEAR, and
# get up at moodle REST_DONE_EN. One coming: T0 stands him up (SIT_ALERT) and the
# routine ends; any walk also gets him up first (ZBB_Ops walkWith).
REST_CLEAR = 15
REST_DONE_EN = 0
REST_POLLS = 240             # ~1 s each
REST_MOVE, REST_MOVES = 12, 3
REST_HP_DONE = 60            # hurt: sit until this health (bandaged wounds heal while sitting)  # not clear: walk this far away from them, up to this many legs


REST_NEAR = 8                 # REST TACTIC aware: unaware ones beyond this don't stop a rest


def _rest_clear(ctx):
    v = ctx.state["vision"]
    if U.REST_TACTIC == "aware":
        return not any(z["dist"] <= REST_CLEAR and z.get("reach", True)
                       and (z.get("aware") or z["dist"] <= REST_NEAR)
                       for z in v.get("zombies", []) + v.get("far", []))
    return (not any(z["dist"] <= REST_CLEAR for z in v.get("zombies", []))
            and not any(z["dist"] <= REST_CLEAR for z in v.get("far", [])))


def rest(ctx):
    yield from wound_test(ctx)          # A/B forcing only (#75)
    if unbandaged_wound(ctx) or dirty_bandaged(ctx):
        yield from heal_self(ctx)
    # A SAFE PLACE (c10 s1: 'not_clear' 3 times at health 13): walk away from
    # the known ones (window and far), routed, a leg at a time
    for _ in range(REST_MOVES):
        if _rest_clear(ctx):
            break
        m = me(ctx)
        v = ctx.state["vision"]
        zs = [z for z in v.get("zombies", []) + v.get("far", []) if z["dist"] <= 30]
        ax = sum((m["x"] - z["x"]) / max(z["dist"], 0.5) ** 2 for z in zs)
        ay = sum((m["y"] - z["y"]) / max(z["dist"], 0.5) ** 2 for z in zs)
        n = math.hypot(ax, ay)
        if n < 1e-6:
            break
        ctx.log("rest_move", n=len(zs), nearest=round(min(z["dist"] for z in zs), 1))
        res = yield [{"op": "walk_to", "x": int(m["x"] + ax / n * REST_MOVE),
                      "y": int(m["y"] + ay / n * REST_MOVE), "z": int(m["z"])}]
        if not ok(res):
            break
    if not _rest_clear(ctx):
        ctx.log("rest_end", outcome="not_clear", endur=me(ctx).get("moodles", {}).get("ENDURANCE", 0))
        return False
    en0 = me(ctx).get("moodles", {}).get("ENDURANCE", 0)
    yield [{"op": "sit"}]
    t0, out = time.time(), "timeout"
    ctx.world.resting = True              # REST TACTIC (#5): utility holds rest while sitting
    try:
        for _ in range(REST_POLLS):
            yield [{"op": "idle", "seconds": 1}]
            if not _rest_clear(ctx):
                out = "interrupted"
                break
            if (me(ctx).get("moodles", {}).get("ENDURANCE", 0) <= REST_DONE_EN
                    and me(ctx).get("health", 100) >= REST_HP_DONE):
                out = "rested"
                break
    except GeneratorExit:
        out = "aborted"
        raise
    finally:
        ctx.world.resting = False
        ctx.log("rest_end", outcome=out, endur0=en0, endur=me(ctx).get("moodles", {}).get("ENDURANCE", 0),
                s=round(time.time() - t0), hp=round(me(ctx).get("health", 0)))
    yield [{"op": "stand"}]
    return out == "rested"


def flee_area(ctx):
    ctx.world.last_flee = time.time()
    # regression scenario #9: overencumbered while fleeing -> drop junk first
    # (Heavy Load slows him; one drop command is quicker than being caught)
    c, cmax = carry(ctx)
    if c > cmax:
        yield from relieve(ctx)
    m = me(ctx)
    zs = ctx.state["vision"].get("zombies", [])
    ax = sum((m["x"] - z["x"]) / max(z["dist"], 0.5) for z in zs)
    ay = sum((m["y"] - z["y"]) / max(z["dist"], 0.5) for z in zs)
    nz = ctx.state["vision"].get("nearest_zombie")
    if not zs and nz:
        ax, ay = m["x"] - nz["x"], m["y"] - nz["y"]
    ch = getattr(ctx.world, "chase", None)
    if not zs and ch:
        # out of sight: away from where the chaser was last seen (scenario #12)
        ax, ay = m["x"] - ch["x"], m["y"] - ch["y"]
    n = math.hypot(ax, ay) or 1.0
    # FLEE TOWARD THE GOAL (sprint s4, gate #17 FAIL 13.3 switches/in-game h:
    # find_water <-> flee_area every ~10 s for 15 min, loot <-> flee for 7).
    # Each flee ran straight away -- away from the water too -- and the next
    # routine walked back into them. The user: "plan my route and zig zag around
    # the largest parties". Of the headings that still lead away (up to 1.2 rad
    # off), the one nearest the held target (water, container, explore) first.
    goal, gkind = None, None
    for kind in ("water", "container", "explore"):
        it = ctx.world.intent(kind, ctx.state)
        if it:
            gx, gy = it["x"] - m["x"], it["y"] - m["y"]
            gn = math.hypot(gx, gy)
            if gn > 3:
                goal, gkind = (gx / gn, gy / gn), kind
                break
    heads = []
    for i, turn in enumerate((0, 0.6, -0.6, 1.2, -1.2)):
        c, s = math.cos(turn), math.sin(turn)
        dx, dy = (ax * c - ay * s) / n, (ax * s + ay * c) / n
        # Issue 4 (sprint s1: fled straight into a horde ahead): headings
        # clear of remembered parties first (out to 30 tiles), in turn order;
        # the zombies in view now are what is being fled, so not counted
        vis = {str(z.get("id")) for z in zs}
        th = sum(ctx.world.zweight(o) for k, o in ctx.world.zombies.items()
                 if k not in vis and o["z"] == int(m["z"])
                 and _seg_dist(o, m["x"], m["y"], m["x"] + dx * 30, m["y"] + dy * 30) <= ZMAP_PASS)
        toward = -round(dx * goal[0] + dy * goal[1], 2) if goal else 0
        heads.append((th >= ZMAP_GROUP, th if th >= ZMAP_GROUP else 0, toward, i, dx, dy))
    heads.sort()
    if heads[0][3] != 0:
        if heads[0][0] or any(h[0] for h in heads):
            ctx.log("zmap_flee_turn", order=[h[3] for h in heads], threats=[round(h[1], 1) for h in heads])
        if goal:
            ctx.log("flee_toward", goal=gkind, turn=heads[0][3], dot=-heads[0][2])
    for _, _, _, _, dx, dy in heads:
        res = yield [{"op": "run_to", "x": int(m["x"] + dx * 15), "y": int(m["y"] + dy * 15), "z": int(m["z"])}]
        if ok(res):
            return True
    return False


# WEAPON DROPPED (#59, 3-hour baseline 20261207_064336_s1): a running vault
# that trips drops the bat (ZBB_Ops.findFloorItem); it lay by the fence and
# Tom went 75 min unarmed. REGRAB (run_session --regrab) fetch or grab: no
# real weapon held or carried, the drop (world.dropped) on his floor within
# DROP_FETCH_R and under DROP_TTL_S old, none within BODY_CALM -> walk back
# and pick it up (op take_floor). grab also has T0 take it at once when clear.
# A/B 2026-12-07, a forced drop in a flee every 4 min (--drop-test), 6 lives each:
# re-armed after 0 of 8 drops orig, 5 of 10 fetch, 5 of 10 grab; kills per life
# 1.8 / 2.7 / 2.3; deaths 1 / 0 / 0 (orig also lost a life to an anti-cheat kick:
# unarmed, he punched too fast). fetch is the default.
REGRAB = os.environ.get("ZB_REGRAB", "fetch")
DROP_FETCH_R, DROP_TTL_S = 60, 1800


def fetch_dropped(ctx):
    """Go back for the weapon a fall knocked out of his hands. True if taken."""
    d = ctx.world.dropped
    if REGRAB == "orig" or not d:
        return False
    if time.time() - d["t"] > DROP_TTL_S or "Weapon" not in take_tags(ctx, ["Weapon"]):
        ctx.world.dropped = None                 # too old, or armed again some other way
        return False
    if any(z["dist"] <= BODY_CALM for z in ctx.state["vision"].get("zombies", [])):
        return False
    m = me(ctx)
    dist = math.hypot(d["x"] + 0.5 - m["x"], d["y"] + 0.5 - m["y"])
    if d["z"] != int(m.get("z", 0)) or dist > DROP_FETCH_R:
        return False
    ctx.log("fetch_dropped", x=d["x"], y=d["y"], item=d["item"], dist=round(dist, 1))
    if dist > INTENT_LEG and not (yield from approach(ctx, d["x"], d["y"], d["z"])):
        ctx.log("fetch_dropped_end", ok=False, reason="approach")
        return False
    take = {"op": "take_floor", "x": d["x"], "y": d["y"], "z": d["z"], "item": d["item"]}
    if d.get("id") is not None:
        take["id"] = d["id"]
    res = yield [take]
    if ok(res) or not reason(res).startswith("reflex"):
        ctx.world.dropped = None                 # taken, or gone: not chased twice
    ctx.log("fetch_dropped_end", ok=ok(res), reason=reason(res))
    return ok(res)


def arm(ctx):
    """Hold a carried weapon (live run 2: 30 bare-hand 'attacks' while a
    weapon sat in the bag; the reflex layer only arms Tom when the agent is
    idle, and the agent never was)."""
    yield from fetch_dropped(ctx)       # the one a fall knocked loose first (#59)
    if ctx.state["self"].get("equipped", {}).get("primary"):
        return True
    w = first_item(ctx, lambda i: i.get("weapon")) or first_item(ctx, lambda i: i.get("makeshift"))
    if not w:
        return False
    res = yield [{"op": "equip", "item": w["id"], "slot": "primary"}]
    return ok(res)


# BAIT AND DISPATCH (user, Issue 5, 2026-12-03: "in small groups baiting one
# zombie to chase Tom, so Tom can dispatch it in a secure location is pretty
# safe"). fight_zombies used to walk up to the nearest zombie -- into its group.
# Now: a zombie with no other (seen, or on the zombie map) within BAIT_ISOLATE
# is drawn -- Tom closes to BAIT_AGGRO until it turns to him -- back to an
# ANCHOR with nothing else within BAIT_ANCHOR_CLEAR, Tom facing it, and fought
# there one on one (T0 shoves and stomps it once it is within reach). A second
# zombie joining (aware, within BAIT_JOIN_R) ends it: that is the flee's job.
BAIT_ISOLATE = 6
BAIT_AGGRO = 7
BAIT_ANCHOR_CLEAR = 10
BAIT_ANCHOR_STEP = 8
BAIT_JOIN_R = 10
BAIT_PAIR = 2                 # "one or two": a bait ends 'joined' only at BAIT_PAIR others coming
APPROACH_TO = 9               # fight_zombies: walk to this far from a far one (inside the 10 window)
APPROACH_LEG = 8
# INCH (user, 2026-12-04: "For packs Tom needs to inch up towards them so walking
# shorter distance than normal pathfinding"): toward a pack, walk_to with
# inch = INCH -- the fence-routed way, cut short (ZBB_Cmd inchPath) -- and look
# again after each; a bait stops inching once one turns to him.
INCH = 2.5
INCH_MAX = 14
BAIT_WAIT_POLLS = 15          # ~1 s each (face + idle): then give up waiting
BAIT_ENGAGE = 4.0             # = ZBB_Ops.ENGAGE_RANGE: attack accepts it and waits
BAIT_STALL, BAIT_STALL_POLLS, BAIT_REDRAW = 1.0, 4, 6   # see bait: a stalled bait is drawn again
BAIT_GO_AFTER = 2             # baits of one target that never came to reach: then go to it
# FURNITURE (live 20261205_122849_s2): a 'go' walk to a zombie behind a couch
# 'stopped' ~0.5 s after each issue, 35+ times, Tom never moved. The go walk is
# now an ENGAGE walk (walk_to adj 1: next to it, routed round furniture; no way
# -> 'no_route'). BAIT_GO_FAILS failed walks in a row to one target: give it up
# (bait 'no_route', bait_give_up logged) for BAIT_SKIP_S -- the fight moves on.
BAIT_GO_FAILS = 3
BAIT_SKIP_S = 60.0


def bait_skipped(ctx, zid) -> bool:
    """Zombie zid given up (see BAIT_GO_FAILS) and the time not yet over."""
    until = getattr(ctx, "bait_skip", {}).get(zid)
    return until is not None and time.time() < until


def _zone(ctx, zid):
    """Zombie zid in the window (10), else on the far list (10-40). Crowd loop c8 s2
    (20261204_172158_s2): the anchor step put an aware bait 8 off past the window
    edge and the window-only look called it 'lost' -- 13 of 15 baits."""
    v = ctx.state["vision"]
    return (next((z for z in v.get("zombies", []) if z.get("id") == zid), None)
            or next((z for z in v.get("far", []) if z.get("id") == zid), None))


def _others_near(ctx, x, y, r, skip):
    """Zombies (seen now, or remembered and not in view) within r of (x, y), but `skip`."""
    m = me(ctx)
    zs = ctx.state["vision"].get("zombies", [])
    vis = {str(z.get("id")) for z in zs}
    n = sum(1 for z in zs if z.get("id") != skip and math.hypot(z["x"] - x, z["y"] - y) <= r)
    n += sum(1 for k, o in ctx.world.zombies.items()
             if k not in vis and k != str(skip) and o["z"] == int(m.get("z", 0))
             and math.hypot(o["x"] - x, o["y"] - y) <= r and ctx.world.zweight(o) >= 0.5)
    return n


def pick_bait(ctx, zs):
    """The zombie to draw off. CROWD LOOP (user, 2026-12-04: "clear a pack of 5
    to 9 zombies by drawing one or two away"): the fewest others within
    BAIT_ISOLATE first (0, then BAIT_PAIR - 1), one already coming (aware)
    first, then the nearest. A pack with none so loose: its nearest one -- the
    draw only closes to BAIT_AGGRO, so the edge of the pack turns, not all of it."""
    c = [z for z in zs if not z.get("prone") and not bait_skipped(ctx, z.get("id"))]
    if not c:
        return None
    near = {id(z): _others_near(ctx, z["x"], z["y"], BAIT_ISOLATE, z.get("id")) for z in c}
    loose = [z for z in c if near[id(z)] <= BAIT_PAIR - 1]
    if loose:
        return min(loose, key=lambda z: (near[id(z)], not z.get("aware"), z["dist"]))
    return min(c, key=lambda z: z["dist"])


def bait_anchor(ctx, z):
    """Where to fight it: here if nothing but the bait is within
    BAIT_ANCHOR_CLEAR, else BAIT_ANCHOR_STEP tiles away from the others."""
    m = me(ctx)
    if _others_near(ctx, m["x"], m["y"], BAIT_ANCHOR_CLEAR, z.get("id")) == 0:
        return m["x"], m["y"], "here"
    zs = [o for o in ctx.state["vision"].get("zombies", []) if o.get("id") != z.get("id")]
    ax = sum((m["x"] - o["x"]) / max(o["dist"], 0.5) for o in zs)
    ay = sum((m["y"] - o["y"]) / max(o["dist"], 0.5) for o in zs)
    n = math.hypot(ax, ay)
    if n < 1e-6:                                   # only remembered ones: away from the bait
        ax, ay = m["x"] - z["x"], m["y"] - z["y"]
        n = math.hypot(ax, ay) or 1.0
    return m["x"] + ax / n * BAIT_ANCHOR_STEP, m["y"] + ay / n * BAIT_ANCHOR_STEP, "moved"


def bait(ctx, z):
    """Draw zombie z to an anchor and fight it there. Returns the outcome."""
    zid = z.get("id")
    m = me(ctx)
    zz = int(m["z"])
    # GO TO IT (c8 s2: one aware 8 off never came -- a fence between -- and was
    # baited 11 times in 4 min). After BAIT_GO_AFTER baits of it that never
    # brought it to reach, and it loose: walk to it (routed round the fence) and
    # take it there; no anchor.
    fails = getattr(ctx, "bait_fail", None)
    if fails is None:
        fails = ctx.bait_fail = {}
    go = (fails.get(zid, 0) >= BAIT_GO_AFTER
          and _others_near(ctx, z["x"], z["y"], BAIT_ISOLATE, zid) <= BAIT_PAIR - 1)
    if go:
        ax, ay, how = m["x"], m["y"], "go"
    else:
        ax, ay, how = bait_anchor(ctx, z)
    ctx.log("bait", target=zid, dist=round(z["dist"], 1), aware=bool(z.get("aware")), anchor=how,
            anchor_xy=[int(ax), int(ay)], fails=fails.get(zid, 0))
    out, closest = "timeout", z["dist"]
    # 1. draw it: inch toward it (see INCH) until it -- or any other -- turns to
    # him, or it is within BAIT_AGGRO
    if go:
        pass
    elif not z.get("aware") and z["dist"] > BAIT_AGGRO:
        for _ in range(INCH_MAX):
            cur = _zone(ctx, zid)
            if not cur or cur.get("aware") or cur["dist"] <= BAIT_AGGRO:
                break
            if any(o.get("aware") for o in ctx.state["vision"].get("zombies", []) if o.get("id") != zid):
                break
            yield [{"op": "walk_to", "x": int(cur["x"]), "y": int(cur["y"]), "z": zz, "inch": INCH}]
    # 2. back to the anchor, facing it (never turn his back on it)
    m = me(ctx)
    if not go and math.hypot(ax - m["x"], ay - m["y"]) > 2:
        yield [{"op": "step_to", "x": int(ax), "y": int(ay), "z": zz, "face": int(zid)}]
    # 3. wait for it there; take it when within reach. Sprint s5: 'aware' ones
    # 10-12 off stood still or drifted out of view (2 lost, 1 timeout): one
    # that has not closed BAIT_STALL tiles in BAIT_STALL_POLLS polls is drawn
    # again (once). A bait cut off (a flee took over) is logged 'aborted'.
    stall_d, stall_n, redrawn, go_fails = z["dist"], 0, False, 0
    try:
        for _ in range(BAIT_WAIT_POLLS):
            cur = _zone(ctx, zid)
            if not cur:
                out = "gone_close" if closest <= BAIT_ENGAGE else "lost"
                break
            closest = min(closest, cur["dist"])
            if cur["dist"] < stall_d - BAIT_STALL:
                stall_d, stall_n = cur["dist"], 0
            else:
                stall_n += 1
            if go and cur["dist"] > BAIT_ENGAGE and not cur.get("prone"):
                res = yield [{"op": "walk_to", "x": int(cur["x"]), "y": int(cur["y"]), "z": zz, "adj": 1}]
                go_fails = 0 if ok(res) else go_fails + 1
                if go_fails >= BAIT_GO_FAILS:
                    out = "no_route"
                    if getattr(ctx, "bait_skip", None) is None:
                        ctx.bait_skip = {}
                    ctx.bait_skip[zid] = time.time() + BAIT_SKIP_S
                    ctx.log("bait_give_up", target=zid, dist=round(cur["dist"], 1), walks=go_fails,
                            reason=reason(res), skip_s=BAIT_SKIP_S)
                    break
                continue
            if stall_n >= BAIT_STALL_POLLS and not redrawn and cur["dist"] > BAIT_AGGRO:
                redrawn, stall_n = True, 0
                m = me(ctx)
                k = (cur["dist"] - BAIT_REDRAW) / max(cur["dist"], 0.1)
                ctx.log("bait_redraw", target=zid, dist=round(cur["dist"], 1))
                yield [{"op": "walk_to", "x": int(m["x"] + (cur["x"] - m["x"]) * k),
                        "y": int(m["y"] + (cur["y"] - m["y"]) * k), "z": zz}]
                m = me(ctx)
                if math.hypot(ax - m["x"], ay - m["y"]) > 2:
                    yield [{"op": "step_to", "x": int(ax), "y": int(ay), "z": zz, "face": int(zid)}]
                continue
            joined = [o for o in ctx.state["vision"].get("zombies", [])
                      if o.get("id") != zid and o.get("aware") and o["dist"] <= BAIT_JOIN_R]
            if len(joined) >= BAIT_PAIR:
                out = "joined"
                break
            if me(ctx)["health"] < 50:
                out = "hurt"
                break
            if cur.get("prone") and cur["dist"] <= BAIT_ENGAGE:
                res = yield [{"op": "stomp", "target": int(zid)}]
                if not ok(res) and "no_damage_target" in reason(res):
                    out = "no_damage"
                    yield from _leave_no_dmg(ctx, cur)
                    break
            elif cur["dist"] <= BAIT_ENGAGE:
                yield [{"op": "attack", "target": int(zid)}]
            else:
                yield [{"op": "face", "x": int(cur["x"]), "y": int(cur["y"])}, {"op": "idle", "seconds": 1}]
    except GeneratorExit:
        out = "aborted"
        raise
    finally:
        if out in ("lost", "timeout") and closest > BAIT_ENGAGE:
            fails[zid] = fails.get(zid, 0) + 1
        elif out not in ("aborted", "no_route"):
            fails.pop(zid, None)
        ctx.log("bait_end", target=zid, outcome=out, closest=round(closest, 1), redrawn=redrawn, go=go)
    return out


CLEAR_R = 12                  # tiles: "about" for clear_single
CLEAR_HP = 80
CLEAR_WITHIN30 = 3


def clear_single(ctx):
    """Issue 5, "clear zombies from areas": before a task (a search, a walk
    to water), ONE reachable zombie about, alone, and Tom well -> bait and
    dispatch it first, armed or not (sprints s3/s4: unarmed all run, weapon-
    first looting outscored every fight, and no bait ever ran). Returns the
    outcome, or None when there was nothing to clear."""
    zs = [z for z in ctx.state["vision"].get("zombies", []) if z.get("reach", True) and z["dist"] <= CLEAR_R]
    if len(zs) != 1 or me(ctx)["health"] < CLEAR_HP:
        return None
    # sprint s5: 11 of 18 baits were cut off by a flee from the crowd 10-30 off
    if ctx.state["vision"].get("zombies_within_30", 0) > CLEAR_WITHIN30:
        return None
    b = pick_bait(ctx, zs)
    if not b:
        return None
    yield from arm(ctx)
    out = yield from bait(ctx, b)
    return out


HUNT_STEPS = 20
HUNT_STOP = 2.0               # walk to this far short of it; T0 takes over within CLOSE (3)
HUNT_R = 30                   # remembered ones (world.zombies) this close are hunted too
# baseline (8 unarmed sprints 20261203_165905): endurance ran to moodle 3-4 in 6 of
# 8 and every blow then did x0.1 / x0.05. At HUNT_REST_EN or more, stand still
# (it comes back standing) instead of walking to one further than HUNT_REST_NEAR.
HUNT_REST_EN, HUNT_REST_NEAR, HUNT_REST_S = 2, 3.0, 3


def hunt(ctx):
    """KILL FOCUS (see utility.focus): go to the nearest zombie and fight it,
    armed or not. A WALK, never a run: endurance scales every blow (ENDURANCE
    moodle 1-4 = damage x0.5 / 0.2 / 0.1 / 0.05, CombatManager.getHitDamage)."""
    for _ in range(HUNT_STEPS):
        m = me(ctx)
        if m["health"] < 25:
            return False
        zz = int(m.get("z", 0))
        zs = [z for z in ctx.state["vision"].get("zombies", []) if z.get("reach", True)]
        if zs:
            z = min(zs, key=lambda z: z["dist"])
            tx, ty, d, zid, prone = z["x"], z["y"], z["dist"], z.get("id"), z.get("prone")
        else:
            mem = [o for o in ctx.world.zombies.values() if o["z"] == zz and ctx.world.zweight(o) >= 0.5
                   and math.hypot(o["x"] - m["x"], o["y"] - m["y"]) <= HUNT_R]
            if not mem:
                return True
            o = min(mem, key=lambda o: math.hypot(o["x"] - m["x"], o["y"] - m["y"]))
            tx, ty, zid, prone = o["x"], o["y"], None, False
            d = math.hypot(tx - m["x"], ty - m["y"])
        if (m.get("moodles") or {}).get("ENDURANCE", 0) >= HUNT_REST_EN and d > HUNT_REST_NEAR:
            yield [{"op": "idle", "seconds": HUNT_REST_S}]
            continue
        if d > HUNT_STOP + 0.5 or zid is None:
            k = max(0.0, d - HUNT_STOP) / max(d, 0.1)
            res = yield [{"op": "walk_to", "x": int(m["x"] + (tx - m["x"]) * k),
                          "y": int(m["y"] + (ty - m["y"]) * k), "z": zz}]
            if zid is None and not ok(res):
                return False
            continue
        op = "stomp" if prone else "attack"
        cmd = {"op": op, "target": int(zid)}
        if prone:
            cmd["waist"] = True         # ZBB_Ops WAIST STANCE (user idea) + SETTLED FIRST
        res = yield [cmd]
        if not ok(res) and ("no_target" in reason(res) or "no_downed_target" in reason(res)):
            continue
    return True


# A/B (user, after c24): ZB_TACTIC=c15 runs the c15 tactics (no string-out, no
# vault) with the later fixes (no-damage ban) kept; default 'vault' = current.
TACTIC = os.environ.get("ZB_TACTIC", "c15")
STRING_R = 15               # string_out: aware ones this close count
STRING_N = 3                # a clump: the nearest and STRING_N - 1 others within BAIT_ISOLATE of it
# c17 (20261205_021240): 20-tile legs lost the WHOLE clump (n 0 after 8 of 10 legs);
# he walked back and drew it in together again. c18 (20261205_024208): 10-tile legs
# kept it together behind him (shamblers keep pace with a walk). So: 20-tile legs
# to break contact, then WAIT there facing back (STRING_WAIT polls, ~1 s): the ones
# that lost him come on to where they last saw him, each at its own pace -- one at
# a time into the window, where the bait / T0 take them.
STRING_LEG, STRING_LEGS = 20, 4
STRING_WAIT = 25
# FENCE VAULT (user, after c20 -- "Fence vault"): c20 showed a clump that loses him
# comes on TOGETHER. Over a low fence each one climbs on its own (single file, and
# a vault often ends prone -- a ground hit). A chasing clump with a low fence within
# VAULT_R, the clump on his side of it and the fence nearer him than them: climb it
# (climb_fence), then wait on the far side facing it.
VAULT_R = 8
# c22 (20261205_105034): 3 vaults -> 1, 0, 3 kills (5 of 6 in a pack); walk legs rarely
# one. Fences are the limit: remembered low ones (world.fences) up to VAULT_SEEK, if
# away from the clump; climb_fence walks him to it (luautils.walkAdjFence).
VAULT_SEEK = 20
VAULT_HOLD = 40            # polls (~1 s) at the fence after a vault


def _vault_fence(ctx, cx, cy):
    """The low fence to climb away from a clump centred (cx, cy), or None."""
    m = me(ctx)
    best = None
    ax, ay = m["x"] - cx, m["y"] - cy                      # away from the clump
    seen = list(ctx.state["vision"].get("exits", [])) + list(getattr(ctx.world, "fences", {}).values())
    for e in seen:
        if e.get("type") != "fence" or e.get("tall") or e.get("z", int(m["z"])) != int(m["z"]):
            continue
        if e.get("north"):        # edge y = e.y, between rows y-1 and y
            fx, fy, side_me, side_c = e["x"] + 0.5, e["y"], m["y"] - e["y"], cy - e["y"]
        else:                     # edge x = e.x, between columns x-1 and x
            fx, fy, side_me, side_c = e["x"], e["y"] + 0.5, m["x"] - e["x"], cx - e["x"]
        if side_me * side_c <= 0:          # the clump is not on his side: crossing would not put it between
            continue
        dm = math.hypot(fx - m["x"], fy - m["y"])
        if dm > VAULT_SEEK or dm >= math.hypot(fx - cx, fy - cy):
            continue
        # past VAULT_R (a remembered one, c22): only one that lies away from them
        if dm > VAULT_R and (fx - m["x"]) * ax + (fy - m["y"]) * ay <= 0:
            continue
        if best is None or dm < best[0]:
            best = (dm, e)
    return best[1] if best else None
STRING_EN = 2               # endurance moodle this or more: no string-out (walk legs still cost)


def _chasing(ctx):
    v = ctx.state["vision"]
    m = me(ctx)
    return [z for z in v.get("zombies", []) + v.get("far", [])
            if z.get("aware") and not z.get("prone") and z["dist"] <= STRING_R
            and z.get("z", int(m["z"])) == int(m["z"])]


def _clumped(zs):
    """A chasing clump: the nearest has STRING_N - 1 others within BAIT_ISOLATE."""
    if len(zs) < STRING_N:
        return False
    z = min(zs, key=lambda z: z["dist"])
    k = sum(1 for o in zs if o is not z and math.hypot(o["x"] - z["x"], o["y"] - z["y"]) <= BAIT_ISOLATE)
    return k >= STRING_N - 1


def string_out(ctx):
    """Walk (never run) away from a chasing clump, STRING_LEG a leg, until it is
    no longer one (strung out, or given up). Returns True when it walked."""
    walked = vaulted = False
    cx = cy = 0.0
    for leg in range(STRING_LEGS):
        m = me(ctx)
        zs = _chasing(ctx)
        if not _clumped(zs) or (m.get("moodles") or {}).get("ENDURANCE", 0) >= STRING_EN or m["health"] < 50:
            break
        cx = sum(z["x"] for z in zs) / len(zs)
        cy = sum(z["y"] for z in zs) / len(zs)
        a = math.atan2(m["y"] - cy, m["x"] - cx)
        f = _vault_fence(ctx, cx, cy)
        if f is not None:
            ctx.log("vault", leg=leg, n=len(zs), nearest=round(min(z["dist"] for z in zs), 1),
                    fence=[f["x"], f["y"]], north=bool(f.get("north")))
            res = yield [{"op": "climb_fence", "x": int(f["x"]), "y": int(f["y"]), "z": int(f.get("z", m["z"]))}]
            ctx.log("vault_end", ok=ok(res), reason=reason(res))
            walked = True
            if ok(res):
                # wait facing the fence: they come over one at a time
                vaulted = True
                cx, cy = (f["x"] + 0.5, f["y"]) if f.get("north") else (f["x"], f["y"] + 0.5)
                break
        ctx.log("string_out", leg=leg, n=len(zs), nearest=round(min(z["dist"] for z in zs), 1))
        res = None
        for da in (0, 0.6, -0.6, 1.2, -1.2):
            res = yield [{"op": "walk_to", "x": int(m["x"] + math.cos(a + da) * STRING_LEG),
                          "y": int(m["y"] + math.sin(a + da) * STRING_LEG), "z": int(m["z"])}]
            if ok(res) or "reflex" in reason(res):
                break
        walked = True
        if not ok(res):
            break
    if walked:
        zs = _chasing(ctx)
        ctx.log("string_out_end", n=len(zs), clumped=_clumped(zs))
        if vaulted:
            # HOLD AT THE FENCE: T0 takes each one as it comes over (stomps one that
            # fell); leave when none is chasing any more or after VAULT_HOLD polls.
            # c23 s2: T0's pair_close ran him off the fence mid-kill -- tell T0 to
            # hold here (ZBB_Reflex HOLD), and release it after
            m = me(ctx)
            yield [{"op": "hold", "x": int(m["x"]), "y": int(m["y"]), "seconds": VAULT_HOLD + 5}]
            polls = 0
            try:
                for polls in range(VAULT_HOLD):
                    if me(ctx)["health"] < 50 or not _chasing(ctx):
                        break
                    yield [{"op": "face", "x": int(cx), "y": int(cy)}, {"op": "idle", "seconds": 1}]
            finally:
                ctx.log("vault_hold", polls=polls, n=len(_chasing(ctx)), hp=round(me(ctx)["health"]))
            yield [{"op": "hold", "x": int(m["x"]), "y": int(m["y"]), "seconds": 0}]
        elif not _clumped(zs):
            out, polls = "none", 0
            for polls in range(STRING_WAIT):
                win = [z for z in ctx.state["vision"].get("zombies", [])
                       if z["dist"] <= 10 and z.get("reach", True) and not z.get("prone")]
                if win:
                    out = "came"
                    break
                if me(ctx)["health"] < 50:
                    out = "hurt"
                    break
                yield [{"op": "face", "x": int(cx), "y": int(cy)}, {"op": "idle", "seconds": 1}]
            ctx.log("string_wait", outcome=out, polls=polls)
    return walked


PREP_CALM = 12               # bandage prep only with none within this (window)
# PREP FROM A SHIRT (#43, A/B arm ZB_PREP=strip). c15 + stomp-reach validation s4
# death: bitten in a flank, 98 -> 0 in 37 s, no bandage carried; the T0 rip and strip
# came too late, under attack. 10 of 30 crowd lives on 2026-12-05/06 bled. Calm, no
# bandage, no rag, no curtain in view: take off one worn cotton item and rip it
# BEFORE the fight. Costs some bite cover (why worn clothes stayed on until now),
# so at most once per PREP_STRIP_S.
# A/B 2026-12-06 (6 lives each): strip 4.3 kills per life, 8.0 health lost per life, 2
# lives bled (both bandaged); orig 3.5 kills, 18.8 lost, 4 lives bled, 6 bleeds with
# nothing to bandage. strip is the default.
PREP = os.environ.get("ZB_PREP", "strip")
PREP_STRIP_S = 600
APPROACH_FAILS = 3          # inched walks failing in a row: then one full walk (see fight_zombies)
FIGHT_IDLE_S = 30            # nothing the fight can act on: it scores 0 this long (utility "fight_idle")


# NO-DAMAGE TARGET (crowd c21 s2, death): T0 gave up on a crawler whose ground
# hits did 0 and the stomp op now refuses it ("no_damage_target"). The fight
# leaves it alone for NO_DMG_S and walks NO_DMG_STEP away from it (a crawler is slow).
NO_DMG_S, NO_DMG_STEP = 120, 6


def _no_dmg(ctx):
    d = getattr(ctx, "no_dmg", None)
    if d is None:
        d = ctx.no_dmg = {}
    now = time.time()
    for k in [k for k, t in d.items() if t < now]:
        del d[k]
    return d


def _leave_no_dmg(ctx, z):
    _no_dmg(ctx)[z.get("id")] = time.time() + NO_DMG_S
    m = me(ctx)
    ax, ay = m["x"] - z["x"], m["y"] - z["y"]
    n = math.hypot(ax, ay) or 1.0
    ctx.log("no_damage_target", target=z.get("id"), dist=round(z["dist"], 1))
    yield [{"op": "walk_to", "x": int(m["x"] + ax / n * NO_DMG_STEP), "y": int(m["y"] + ay / n * NO_DMG_STEP),
            "z": int(m["z"])}]


# LOOT THE KILLS (#51, user 2026-12-06: "Tom needs to loot Zombies for supplies.
# Their clothing is a source of rags, they may carry pain killers, bags, keys, or
# they may have weapons"). Crowd arms 2026-12-05/06: no step searched a fresh kill
# once the area was quiet. Calm (none within BODY_CALM): search the unsearched
# bodies within BODY_R, nearest first, and take what take_tags still wants of
# BODY_TAGS. A search cut short by a T0 reflex leaves the body unsearched (the
# next calm moment tries again). A/B behind run_session --bodies.
# A/B 2026-12-06 (6 lives each, packs 5-9, bat, 9 min): loot 20261206_194547 (rags
# not yet taken: a corpse's clothes read isEquipped) 6.0 kills per life, 0 deaths, 0.0
# health lost; loot 20261206_222745 5.0, 0, 8.7, items taken in 4 of 6 lives; the
# same-day control 20261206_210424 2.3, 1, 38.2. loot is the default.
BODIES = os.environ.get("ZB_BODIES", "loot")
BODY_R, BODY_CALM, BODY_MAX = 8, 12, 3
BODY_TAGS = ["Rag", "Bandage", "Medicine", "Key", "Weapon", "Bag"]
MEDICINE_CARRY = 6


def loot_bodies(ctx):
    """Search the fresh kills nearby (see LOOT THE KILLS). True if one was searched."""
    if BODIES != "loot":
        return False
    if any(z["dist"] <= BODY_CALM for z in ctx.state["vision"].get("zombies", [])):
        return False
    m = me(ctx)
    bodies = [c for c in ctx.world.unsearched(ctx.state, radius=BODY_R) if c.get("type") == "corpse"][:BODY_MAX]
    did = False
    for c in bodies:
        ctx.log("body_search", x=c["x"], y=c["y"], dist=round(math.hypot(c["x"] - m["x"], c["y"] - m["y"]), 1))
        res = yield [{"op": "search_container", "x": c["x"], "y": c["y"], "z": c["z"]}]
        if not ok(res):
            if reason(res).startswith("reflex"):
                ctx.log("body_search_end", ok=False, reason=reason(res))
                return did                         # cut short: the next calm moment tries again
            ctx.world.mark_searched(c)
            ctx.log("body_search_end", ok=False, reason=reason(res))
            continue
        ctx.world.mark_searched(c)
        did = True
        want = take_tags(ctx, BODY_TAGS)
        meds = sum(i.get("n", 1) for i in ctx.state.get("inventory", []) if i.get("med"))
        if "Medicine" in want and meds >= MEDICINE_CARRY:
            want.remove("Medicine")
        c_now, cmax = carry(ctx)
        room = cmax - c_now
        took = None
        if want and room >= 0.3:
            tres = yield [{"op": "take_items", "x": c["x"], "y": c["y"], "z": c["z"],
                           "filter": {"tags": want, "max_count": 6, "max_weight": round(min(10.0, room), 2)}}]
            took = tres[0].get("status") if tres else None
            if not ok(tres) and reason(tres).startswith("reflex"):
                ctx.log("body_search_end", ok=False, reason=reason(tres))
                return did
        ctx.log("body_search_end", ok=True, tags=want, took=took)
    return did


def fight_idle(ctx, why, **kw):
    ctx.world.fight_idle_until = time.time() + FIGHT_IDLE_S
    ctx.log("fight_idle", why=why, **kw)


def fight_zombies(ctx):
    yield from arm(ctx)
    if KILL_FOCUS:
        return (yield from hunt(ctx))
    # BANDAGES BEFORE THE PACK (crowd loop c5 s1, 20261204_114909_s1: two on him at
    # 7 min, nothing carried to bandage, the rip waited for 13 clear with two
    # chasing -- 65 -> 0 in 50 s). Calm, none carried, no rag: take a curtain in
    # view and rip it (make_bandages; worn clothes stay on, they guard bites).
    if (bandage_count(ctx) == 0 and rag_count(ctx) == 0 and nearest_curtain(ctx)
            and not any(z["dist"] <= PREP_CALM for z in ctx.state["vision"].get("zombies", []))):
        ctx.log("prep_bandages")
        made = yield from make_bandages(ctx)
        ctx.log("prep_bandages_end", ok=bool(made), n=bandage_count(ctx))
    elif (PREP == "strip" and bandage_count(ctx) == 0 and rag_count(ctx) == 0
            and any(i.get("cotton") and i.get("in") == "worn" for i in ctx.state.get("inventory", []))
            and time.time() - getattr(ctx.world, "prep_strip_t", 0.0) >= PREP_STRIP_S
            and not any(z["dist"] <= PREP_CALM for z in ctx.state["vision"].get("zombies", []))):
        ctx.log("prep_strip")
        res = yield [{"op": "strip"}]
        if ok(res):
            res = yield [{"op": "rip"}]
        if ok(res):
            ctx.world.prep_strip_t = time.time()     # cut short (a flee): the next calm moment tries again
        ctx.log("prep_strip_end", ok=ok(res), reason=reason(res), n=bandage_count(ctx))
    nd = _no_dmg(ctx)
    for _ in range(5):
        if (yield from loot_bodies(ctx)):      # calm: search the fresh kills (#51)
            continue
        # given up (bait_skipped) and not within reach: as if not there
        zs = [z for z in ctx.state["vision"].get("zombies", [])
              if z["dist"] <= 10 and z.get("reach", True) and z.get("id") not in nd
              and (z["dist"] <= BAIT_ENGAGE or not bait_skipped(ctx, z.get("id")))]
        if me(ctx)["health"] < 50:
            return True
        # STRING OUT (user, 2026-12-05: "When a pack chases ... he just needs to
        # move far enough out they give up. Now they are strung out"). c16 s1
        # (20261205_014138_s1): a pack of 8, 4 chasing in a clump; 170 s of horde
        # flee -> bait / approach the clump -> horde flee, no kill. A chasing clump:
        # walk away in long legs until the lead is one or two with a gap behind.
        if TACTIC != "c15" and (yield from string_out(ctx)):
            continue
        if not zs:
            # CROWD LOOP c1 (20261204_105134_s1): the pack 10-30 off scored the
            # fight, the window (10) held no one, the routine ended at once and
            # was picked again ~60 times while Tom stood still. Walk toward one
            # the client knows of (vision.far), a loose one first, until it is
            # in the window; the bait takes it from there.
            m = me(ctx)
            far = [z for z in ctx.state["vision"].get("far", []) if z.get("z", int(m["z"])) == int(m["z"])
                   and not bait_skipped(ctx, z.get("id"))]
            # c9 s1: one in the window but not reachable (a wall, a closed door): walk
            # toward it, routed (the path finds the way round), cut short (inch)
            hid = [z for z in ctx.state["vision"].get("zombies", []) if not z.get("reach", True) and z["dist"] <= 10
                   and not bait_skipped(ctx, z.get("id"))]
            if not far and hid:
                h = min(hid, key=lambda z: z["dist"])
                ctx.log("approach", target=h.get("id"), dist=round(h["dist"], 1), hidden=True)
                res = yield [{"op": "walk_to", "x": int(h["x"]), "y": int(h["y"]), "z": int(m["z"]), "inch": INCH}]
                if not ok(res):
                    fight_idle(ctx, "hidden_no_path", target=h.get("id"), reason=reason(res))
                    return False
                continue
            if not far:
                fight_idle(ctx, "none_to_act_on", within30=ctx.state["vision"].get("zombies_within_30"))
                return True
            def crowd(z):
                return sum(1 for o in far if o is not z and math.hypot(o["x"] - z["x"], o["y"] - z["y"]) <= BAIT_ISOLATE)
            t = min(far, key=lambda z: (crowd(z) >= BAIT_PAIR, z["dist"]))
            # one just past the window edge (10-11): a short leg brings it in view
            step = max(INCH, min(APPROACH_LEG, t["dist"] - APPROACH_TO))
            # a pack (crowd >= BAIT_PAIR): inch; a loose one: a full leg. Either way to
            # its square, routed round fences, cut short (inch)
            leg = INCH if crowd(t) >= BAIT_PAIR else step
            # c11 s2 (20261204_185443_s2): every inch "stopped" on its first tick,
            # ~70 re-issues in a minute on one tile. After APPROACH_FAILS in a row:
            # one full routed walk (no inch); that failing too, the fight is idle.
            nf = getattr(ctx, "approach_fails", 0)
            full = nf >= APPROACH_FAILS
            ctx.log("approach", target=t.get("id"), dist=round(t["dist"], 1), crowd=crowd(t), n=len(far),
                    leg=None if full else leg, fails=nf)
            cmd = {"op": "walk_to", "x": int(t["x"]), "y": int(t["y"]), "z": int(m["z"])}
            if not full:
                cmd["inch"] = round(leg, 1)
            res = yield [cmd]
            if ok(res):
                ctx.approach_fails = 0
            elif full:
                ctx.approach_fails = 0
                fight_idle(ctx, "approach_blocked", target=t.get("id"), reason=reason(res))
                return False
            else:
                ctx.approach_fails = nf + 1
            continue
        z = min(zs, key=lambda z: z["dist"])
        if z["dist"] > BAIT_ENGAGE:
            # Issue 5: draw one off to a clear spot, never walk into a group
            b = pick_bait(ctx, zs)
            if b:
                out = yield from bait(ctx, b)
                if out in ("joined", "hurt"):
                    return False
                continue
            # all bunched: back off, facing them, so the chase strings them out
            m = me(ctx)
            ax, ay = m["x"] - z["x"], m["y"] - z["y"]
            n = math.hypot(ax, ay) or 1.0
            ctx.log("bait_none", n=len(zs), nearest=round(z["dist"], 1))
            yield [{"op": "step_to", "x": int(m["x"] + ax / n * 6), "y": int(m["y"] + ay / n * 6),
                    "z": int(m["z"]), "face": int(z["id"])}]
            continue
        # a downed zombie: finish it (stomp / ground hit) before it gets up
        op = "stomp" if z.get("prone") else "attack"
        res = yield [{"op": op, "target": int(z["id"])}]
        if not ok(res) and "no_damage_target" in reason(res):
            yield from _leave_no_dmg(ctx, z)
            nd = _no_dmg(ctx)
            continue
        if not ok(res) and ("no_target" in reason(res) or "no_downed_target" in reason(res)):
            return True
    return True


def farm(ctx):
    seed = first_item(ctx, lambda i: i["id"].endswith("Seed"))
    plants = ctx.state["vision"].get("plants", [])
    ripe = [p for p in plants if p.get("harvest")]
    if ripe:
        p = ripe[0]
        return ok((yield [{"op": "harvest", "x": p["x"], "y": p["y"], "z": p["z"]}]))
    thirsty = [p for p in plants if p["state"] == "seeded" and (p.get("water") or 0) < 50]
    if thirsty and any(i.get("water", 0) > 0 for i in ctx.state.get("inventory", [])):
        p = thirsty[0]
        return ok((yield [{"op": "water_crop", "x": p["x"], "y": p["y"], "z": p["z"]}]))
    plows = [p for p in plants if p["state"] == "plow"]
    if seed and plows:
        p = plows[0]
        return ok((yield [{"op": "plant", "seed": seed["id"], "x": p["x"], "y": p["y"], "z": p["z"]}]))
    if seed:
        m = me(ctx)
        for r in (2, 3, 4):
            for dx, dy in ((r, 0), (-r, 0), (0, r), (0, -r)):
                res = yield [{"op": "till", "x": int(m["x"]) + dx, "y": int(m["y"]) + dy, "z": int(m["z"])}]
                if ok(res):
                    return True
    return False


def craft_item(ctx):
    return False                      # no useful recipe chosen yet (utility is 0)


def forage(ctx):
    return False                      # replaced by skills.forage (end of this file)


# NIGHT SHELTER (#34, scenario 4 night_open; A/B behind run_session --night):
# both live tries died at about 01:00, 11 min after landing in the open in
# Muldraugh, looting and fighting in the dark until 3-6 zombies closed in
# (20261211_035047_s1, 20261211_064220_s1). At night: get inside a building,
# shut its doors, sit until dawn. Threats still go to the reflexes and to
# fight / flee, which outscore this when zombies come.
HOLE_TRIES = 4                  # containers walked to before giving up getting in
HOLE_R = 40.0                   # tiles: how far to look for a way in
HOLE_DOORS = 4                  # doors shut per hole-up
HOLE_POLLS = 120                # idle seconds per routine run (re-chosen after)
HOLE_THREAT = 6.0               # a reachable zombie this near ends the sit
OUTDOOR_TYPES = ("corpse", "barbecue", "bin", "dumpster", "garbage", "trash", "logs", "mailbox",
                 "propane", "composter", "wheelbarrow", "trunk", "glovebox", "seat")


def _building(ctx):
    b = ctx.state["vision"].get("building")
    return b if isinstance(b, dict) and b.get("w") else None


def _hole_threat(ctx):
    return any(z["dist"] <= HOLE_THREAT and z.get("reach", True)
               for z in ctx.state["vision"].get("zombies", []))


def hole_up(ctx):
    tried = 0
    m = me(ctx)
    cands = sorted((c for c in ctx.world.containers.values()
                    if c.get("z", 0) == int(m["z"]) and not hot(ctx, c)
                    and not any(t in str(c.get("type", "")).lower() for t in OUTDOOR_TYPES)
                    and math.hypot(c["x"] - m["x"], c["y"] - m["y"]) <= HOLE_R),
                   key=lambda c: math.hypot(c["x"] - m["x"], c["y"] - m["y"]))
    while not _building(ctx):
        if tried >= HOLE_TRIES or not cands:
            ctx.log("hole_up", outcome="no_way_in", tried=tried)
            return False
        c = cands.pop(0)
        tried += 1
        there = yield from approach(ctx, c["x"], c["y"], c.get("z", 0), within=1.5)
        if not there:
            ctx.world.block(c["x"], c["y"])
    b = _building(ctx)
    inside = lambda e: (b["x"] - 1 <= e["x"] <= b["x"] + b["w"] and b["y"] - 1 <= e["y"] <= b["y"] + b["h"])
    shut = 0
    for e in ctx.state["vision"].get("exits", []):
        if shut >= HOLE_DOORS:
            break
        if e.get("type") == "door" and e.get("open") and inside(e) and e.get("z", 0) == int(me(ctx)["z"]):
            res = yield [{"op": "close_door", "x": e["x"], "y": e["y"], "z": e.get("z", 0)}]
            shut += 1 if ok(res) else 0
    ctx.log("hole_up", outcome="inside", building=b.get("id"), doors_shut=shut, tried=tried)
    if _hole_threat(ctx):
        return False
    yield [{"op": "sit"}]
    out = "timeout"
    try:
        for _ in range(HOLE_POLLS):
            yield [{"op": "idle", "seconds": 1}]
            if _hole_threat(ctx):
                out = "threat"
                break
            if not U.is_night(ctx.state):
                out = "dawn"
                break
    finally:
        ctx.log("hole_up_end", outcome=out)
    yield [{"op": "stand"}]
    return out != "threat"


ROUTINES = {"loot_building": loot_building, "find_water": find_water, "find_food": find_food,
            "heal_self": heal_self, "flee_area": flee_area, "fight_zombies": fight_zombies, "rest": rest,
            "farm": farm, "craft_item": craft_item, "forage": forage, "hole_up": hole_up}

# SKILL ROUTINES (agent/skills.py, each tested on its own in agent/test_skills.py):
# forage, boil_water, salvage, mechanic; and farm with every ripe plant harvested
# first, only when ZB_SKILLS names it (the default farm stays as it was)
import skills as _skills  # noqa: E402  (skills uses this module's helpers)
ROUTINES.update({g: fn for g, fn in _skills.ROUTINES.items() if g != "farm" or "farm" in U.SKILLS})
