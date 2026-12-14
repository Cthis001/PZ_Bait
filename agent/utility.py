"""
Utility-AI goal selector (PLAN 3.4): the LLM-free baseline, and what every
smarter tier falls back to.

  score(goal) = weight[goal] * urgency_goal(features)       urgency in 0..~1

The 9 weights (weights.json, one per goal: SCOPE_TRIM_v3) are what the
CMA-ES tuner (4.6) optimises. The urgency functions are fixed and simple on
purpose: tuning must move behaviour through the weights, not through code.

Hysteresis: the current goal keeps running unless a challenger beats it by
SWITCH_MARGIN (x1.25 + 0.05) or the current routine finished; flee_area may
always interrupt. Without this a utility agent dithers between two close
scores every second.

The T0 reflex layer already handles anything within 3 tiles in < 200 ms; these
goals are the slower choices around it.
"""
from __future__ import annotations

import json
import math
import os
import time

GOALS = ("loot_building", "find_water", "find_food", "forage", "farm",
         "craft_item", "flee_area", "fight_zombies", "heal_self", "rest",
         "boil_water", "salvage", "mechanic", "hole_up")
# NIGHT SHELTER (#34 scenario 4; routines.hole_up), the default since it passed
# the night 2 of 2 (orig 0 of 2: one death each, ~01:00). "shelter" -- from NIGHT_FROM
# to NIGHT_TO (in-game hours) get inside, shut the doors and sit till dawn, at
# HOLE_U * calm (floor HOLE_CALM_FLOOR): above looting (<= 0.72 unarmed) and an
# armed fight's 0.5, below a flee, a bleed and pressing thirst or hunger.
NIGHT_TACTIC = os.environ.get("ZB_NIGHT", "shelter")
NIGHT_FROM, NIGHT_TO = 21.0, 6.0
HOLE_U, HOLE_CALM_FLOOR = 0.8, 0.3


def is_night(st: dict) -> bool:
    h = (st.get("world") or {}).get("hour")
    return h is not None and (h >= NIGHT_FROM or h < NIGHT_TO)
# SKILL ROUTINES (user, 2026-12-08: farm/harvest, forage, build/dismantle, mechanic,
# boil water, each tested on its own; agent/skills.py). Each scores 0 unless named
# in ZB_SKILLS (run_session --skills forage,boil_water,...): a routine joins the
# defaults only after a 9-minute sprint A/B shows it helps (the decision rule).
SKILLS = frozenset(s for s in os.environ.get("ZB_SKILLS", "").split(",") if s)
FORAGE_U, BOIL_U, SALVAGE_U, MECHANIC_U, HARVEST_U = 0.35, 0.45, 0.12, 0.1, 0.4
SWITCH_RATIO, SWITCH_MARGIN = 1.25, 0.05
# live (horde15_town 3): find_food <-> flee_area 25 times in 3.5 min (gate #17).
# A flee_area routine ends, find_food leads narrowly; a moment later flee_area
# leads narrowly and interrupted on "> 0.3" alone. It must lead by this much.
FLEE_INTERRUPT_LEAD = 0.1
STICKY_GOALS = ("flee_area", "fight_zombies")   # re-run when done and still wanted (gate #17)
# sprint v8 (gate #17 FAIL, 16/in-game h): heal <-> flee 34 and flee <-> loot 34
# switches as zombies crossed the 10- and 30-tile lines. T0 handles anything
# close in under a second, so the agent can hold a goal: no switch within
# MIN_DWELL_S of the last one (8 in-game minutes) -- except a routine that
# finished, or flee_area with a zombie within 10 tiles.
MIN_DWELL_S = 20
DWELL_BYPASS = 0.5           # ...or a goal that leads the current one by this much
NEED_GOALS = ("find_water", "find_food")
NEED_HOLD_MIN, NEED_FLEE_LEAD = 0.5, 0.5     # see Selector.choose: NEED HOLD
# PRESSURE (user, 2026-12-01: "go with a pressure score gradient"). The goal
# thrash came from step-function scores on noisy zombie counts: heal 0.8 -> 0.1
# when one zombie crossed 10 tiles, flee 0 -> 0.5 as the 30-tile count moved by
# five. One graded number replaces those lines: each zombie in view weighs
# (1 - d/PRESSURE_R)^2 (1 tile 0.93, 5 tiles 0.69, 10 tiles 0.44), each one
# counted only within 30 (no distance past the 10-tile vision) PRESSURE_FAR, a
# zombie behind a wall or door half. Smoothed in Selector.smooth as a peak-hold:
# a rise counts at once (danger is never late), a fall decays with a
# PRESSURE_FALL_S time constant (one stepping out of view changes little --
# the thrash was scores dropping and bouncing back).
PRESSURE_R, PRESSURE_FAR, PRESSURE_WALL = 30.0, 0.25, 0.5
# UNARMED AND CHASED (unarmed sprint u1, the one death): 2-3 aware zombies in
# view, health 56, hunger 0.64 and no food. "evading" is off while a chaser is
# in view (loop check 6), so flee scored 0.33-0.49 on pressure alone and
# find_food (1.0) took Tom back toward them 4 times in 70 s, until they caught
# him (head bite, bled out). Unarmed he cannot fight a pair; armed, the fight
# goal handles them, so this is unarmed only.
CHASE_SIGHT = 15.0
CHASED_FLEE = 0.8
CHASED_HURT_HP = 60.0


def chased_unarmed(f: dict) -> bool:
    n = f.get("chasers", 0)
    return (not f.get("armed", True)) and (n >= 2 or (n >= 1 and f.get("health", 100.0) < CHASED_HURT_HP))


UNARMED_LOOT = 0.3           # see loot_building: weapon first while unarmed
UNARMED_BAIT = 0.4           # see fight_zombies: one zombie about, unarmed, well
BLEED_HURT = 0.6             # see heal_self: bleeding outranks needs as health falls
# REST (user, 2026-12-04: "If fatigued he needs to find a safe place to sit and
# recover and use the time to heal before re-engaging"). Endurance moodle >=
# REST_EN and calm: rest outranks a fight (which drops to REST_FIGHT_DAMP of
# itself: every blow is x0.2 at moodle 2, CombatManager.getHitDamage) and the
# needs; a flee still wins when they come (calm falls).
REST_EN, REST_U, REST_FIGHT_DAMP = 2, 0.95, 0.2
# ...and HURT (crowd c10 s1, 20261204_182546_s1: health 13 after a pair, all
# wounds bandaged, flee_area and loot_building took turns for 4 min with two
# about; rest won 3 times and ended 'not_clear' each time). Below REST_HP rest
# counts too, and calm only down to REST_CALM_FLOOR: the routine walks clear first.
REST_HP, REST_CALM_FLOOR = 50.0, 0.6
# REST TACTIC (#5, A/B behind run_session --rest). Rest never ended "rested" in
# the #59/#60 runs (9 picks: 4 interrupted, 4 not_clear, 3 aborted). The
# aborts were rest working -- endurance 2 -> 1 in 7-14 s sitting -- then the
# pick lapsed (moodle < REST_EN) and the selector switched before 0.
# "finish": once sitting (world.resting), rest holds while the moodle is >= 1.
# "aware": finish, and the routine counts only zombies that can reach him and
# are aware of him or within REST_NEAR (routines._rest_clear) as not clear.
REST_TACTIC = os.environ.get("ZB_REST", "aware")
# WORK THE PACK (crowd loop c3, 20261204_111959_s1: a pack of 5-7 within 30 put
# pressure at ~2, flee_area outscored the fight, 4 of 5 baits were aborted and he
# walked off and lost the pack). Armed, health >= PACK_HP and rested: the fight
# holds to PACK_FIGHT_TOP (~9 at 12 tiles) and the agent's flee starts at
# PACK_FLEE_FROM, unwounded. T0 still flees a flank, a crowd within 6, two on him.
PACK_HP, PACK_FIGHT, PACK_FIGHT_TOP, PACK_FLEE_FROM = 70.0, 0.7, 4.5, 3.5
# EVADE TACTIC (#57, A/B behind run_session --evade). 151 of 328 flee_area picks
# over the 2026-12-06/07 arms scored exactly the evading bonus (0.7): after a T0
# flee, scenario #12's "keep going 40 tiles past it" walked an armed, fit Tom away
# from an unaware pack, which was then never fought (the harness's "left" ends).
#   orig  as above
#   pack  no evading bonus while the pack conditions hold (armed, health >= PACK_HP,
#         rested, unwounded): the fight goal works the pack; T0 still flees a crowd
# A/B 2026-12-07 (6 lives each, packs 5-9, bat, 9 min): pack 20261207_020135 6.5 kills
# per life, 0 deaths, 0.4 health lost per life, 3 packs left unfought; the same-day
# control 20261207_032144 5.2, 1 death, 33.9, 7 left. pack is the default.
EVADE_TACTIC = os.environ.get("ZB_EVADE", "pack")
PRESSURE_FALL_S = 15.0
# HEAL TACTIC (#75, A/B behind run_session --heal). Point 9 proof run
# (20261213_100709_s1): after a bite T0 had used every rag; one scratch was left
# OPEN, nothing to dress it carried. "bleeding" (flag OR open) put heal_self on its
# "strip a shirt and rip it" branch at 0.9, but the routine strips only for the
# bleeding FLAG -- it ended at once with no command, 242 times in 80 min, and won
# again each time over food, water (1 tile away) and loot: hp 60 -> 4, death.
#   orig     as above
#   able     heal_self scores only when its routine can act: a real bleed, or a
#            clean bandage or rag to dress an open wound
#   backoff  a heal_self routine that fails scores 0 for HEAL_IDLE_S (routines)
#   both     able + backoff
# Sprints (32 x 9 min, 2026-12-14): the stall never came back in any arm, even forced;
# no arm died more. both: the cause gated, a fail-safe behind it -- proved by one
# 3-hour run at panel point 9. Curtains are NOT in the able gate: they came in and
# out of view and flipped heal 1.38 <-> 0 within 13 s; loot_building takes them down
# (make_bandages) when nothing is near.
HEAL_TACTIC = os.environ.get("ZB_HEAL", "both")
# SWITCH TACTIC (#79, A/B behind run_session --switch). Point 9 proof run
# (20261214_071846_s1, gate 17 FAIL 14.3/in-game h): 118 of 163 switches were
# flee_area <-> find_food / find_water / loot_building, 53 of them round trips
# inside 60 s (median 7 s), all interrupts, never a routine end. Unarmed at full
# health, the raw "chasers" count went 2 -> 1 -> 2 as one aware zombie stepped
# in and out of CHASE_SIGHT: CHASED_FLEE (0.8) came and went with it, flee
# 1.1-1.4 <-> 0.3-0.5 against needs at 1.0 -- a 0.5+ lead each way, so the
# dwell bypass (DWELL_BYPASS, flee >= 0.9) let both directions through.
#   orig    as above
#   hold    chasers held at its peak for CHASE_HOLD_S (Selector.hold_chasers),
#           as pressure is: a chaser stepping out of sight for a moment changes nothing
#   commit  a flee_area picked holds for FLEE_HOLD_S unless its routine ends
SWITCH_TACTIC = os.environ.get("ZB_SWITCH", "orig")
CHASE_HOLD_S, FLEE_HOLD_S = 15.0, 15.0
NOT_BUILT = {"craft_item": "no useful recipe chosen yet"}


def load_weights(path: str | None = None) -> dict:
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "weights.json")
    with open(path, encoding="utf-8") as f:
        w = json.load(f)
    return {g: float(w.get(g, 1.0)) for g in GOALS}


def clamp(v, lo=0.0, hi=1.0):
    return max(lo, min(hi, v))


def pressure_raw(zs: list, within30: int) -> float:
    """Distance-weighted zombie pressure (see PRESSURE_R)."""
    p, n = 0.0, 0
    for z in zs:
        d = z.get("dist", 99.0)
        if d > PRESSURE_R:
            continue
        n += 1
        w = (1.0 - d / PRESSURE_R) ** 2
        p += w * (1.0 if z.get("reach", True) else PRESSURE_WALL)
    return p + max(0, within30 - n) * PRESSURE_FAR


def legacy_pressure(f: dict) -> float:
    """For a feature dict built without one (tests, old logs): an estimate."""
    n10 = f.get("near10", 0)
    return n10 * 0.6 + max(0, f.get("within30", 0) - n10) * PRESSURE_FAR


def features(st: dict, world=None) -> dict:
    me, vis, inv = st["self"], st["vision"], st.get("inventory", [])
    stats = me.get("stats", {})
    zs = vis.get("zombies", [])
    # a zombie behind a wall or closed door ("reach": false) is no fight
    near = lambda r: sum(1 for z in zs if z["dist"] <= r and z.get("reach", True))
    wounded = any(not b.get("bandaged") and (b.get("bleeding") or b.get("bitten") or b.get("scratched")
                                             or b.get("deep_wound")) for b in me.get("body", []))
    f = {
        "hunger": stats.get("hunger", 0.0),
        "thirst": stats.get("thirst", 0.0),
        "health": me.get("health", 100.0),
        "food_n": sum(i["n"] for i in inv if i.get("food")),
        "water_l": sum(i.get("water", 0.0) for i in inv),
        "armed": bool(me.get("equipped", {}).get("primary")) or any(i.get("weapon") or i.get("makeshift") for i in inv),
        "holding_weapon": bool(me.get("equipped", {}).get("primary")),
        "bandages": sum(i["n"] for i in inv if i.get("bandage") and not i.get("dirty")),
        "any_bandage": sum(i["n"] for i in inv if i.get("bandage")),
        "dirty_bandaged": any(b.get("bandage_dirty") for b in me.get("body", [])),
        "evading": bool(world and world.evading(st)),
        # FIGHT IDLE (crowd c9 s1, 20261204_175605_s1): pack cleared, two left that
        # the fight could not act on (behind a wall / another floor) held pressure
        # at 0.5 and the fight at 0.7: 424 instant routine ends, 7 min on one tile.
        # fight_zombies sets world.fight_idle_until when it finds nothing to act on.
        "fight_idle": bool(world and getattr(world, "fight_idle_until", 0) > time.time()),
        # HEAL TACTIC backoff (#75): heal_self failed a moment ago
        "heal_idle": bool(world and getattr(world, "heal_idle_until", 0) > time.time()),
        # the bleeding FLAG alone: what make_bandages strips a shirt for (#75)
        "bleed_now": any(b.get("bleeding") and not b.get("bandaged") for b in me.get("body", [])),
        # an OPEN wound drains too (ZBB_Ops.woundOpen; crowd c8 s1 died of a scratch)
        "bleeding": any((b.get("bleeding") or b.get("open")) and not b.get("bandaged") for b in me.get("body", [])),
        "rags": sum(i["n"] for i in inv if i.get("rag") and i.get("in") != "worn"),
        "endur": (me.get("moodles") or {}).get("ENDURANCE", 0),
        "resting": bool(world and getattr(world, "resting", False)),     # REST TACTIC (#5)
        "seeds": sum(i["n"] for i in inv if i["id"].endswith("Seed")),
        "wounded": wounded,
        "near6": near(6), "near10": near(10),
        # aware zombies within sight (see CHASED_FLEE)
        "chasers": sum(1 for z in zs if z.get("aware") and z["dist"] <= CHASE_SIGHT and z.get("reach", True)),
        "within30": vis.get("zombies_within_30", near(10)),
        "pressure_raw": pressure_raw(zs, vis.get("zombies_within_30", len(zs))),
        "carry_room": max(0.0, me.get("carry_max", 8) - me.get("carry", 0)),
        "overloaded": me.get("carry", 0) > 0.85 * max(1.0, me.get("carry_max", 8)),
        "unsearched": len(world.unsearched(st)) if world else
                      sum(1 for c in vis.get("containers", []) if not c.get("searched") and c.get("n", 0) > 0),
        # SIP (#60): a clean source this close
        "water_near": bool(world and hasattr(world, "water_dist") and (
            world.water_dist(st, SIP_R) is not None
            or (WATER_TACTIC in ("taint", "drinks") and stats.get("thirst", 0.0) >= TAINT_T
                and world.water_dist(st, SIP_R, tainted=True) is not None))),
        # skill routines (see SKILLS): what each needs before it is worth a try
        "tainted_l": sum(i.get("tainted", 0.0) for i in inv),
        "pot": any(i.get("pot") for i in inv),
        "ripe": sum(1 for p in vis.get("plants", []) if p.get("harvest")),
        "cars": len(vis.get("vehicles", [])),
        "night": is_night(st),
        "empty_furniture": sum(1 for c in vis.get("containers", []) if c.get("searched") and c.get("n", 0) == 0
                               and c.get("type") not in ("corpse", "campfire")),
    }
    return f


def heal_can_act(f: dict) -> bool:
    """HEAL TACTIC able (#75): would routines.heal_self do anything? It dresses an
    unbandaged wound with a clean bandage or a rag it rips (curtains: see HEAL_TACTIC);
    a dirty bandage only on a real bleed; it swaps dirty bandages given a clean one or
    a rag; with nothing at all it strips a shirt only for a real bleed."""
    stuff = f["bandages"] > 0 or f["rags"] > 0
    bleed = f.get("bleed_now", f["bleeding"])
    if f["wounded"] and (stuff or (f["any_bandage"] > 0 and bleed)):
        return True
    if f["dirty_bandaged"] and stuff:
        return True
    return bool(bleed)


def urgencies(f: dict) -> dict:
    stock = 0.5 * clamp(f["food_n"] / 4) + 0.5 * clamp(f["water_l"] / 1.0)
    P = f.get("pressure", f.get("pressure_raw", legacy_pressure(f)))
    # graded on P, no cut-off lines (see PRESSURE_R):
    # 1 with none about (or one far off), ~0.6 with one at 7 tiles, 0 with two at 5
    calm = clamp(1.0 - max(0.0, P - 0.2) / 1.0)
    hurt = clamp((50.0 - f["health"]) / 25.0)         # 0 at 50 health, 1 at 25
    water_u = clamp(f["thirst"] * 3) * (0.6 if f["water_l"] >= 0.3 else 1.0)
    if WATER_TACTIC != "orig" and f.get("water_near") and f["thirst"] >= SIP_T and f["water_l"] < 0.3:
        water_u = max(water_u, SIP_U * calm)
    food_u = clamp(f["hunger"] * 3) * (0.6 if f["food_n"] > 0 else 1.0)
    # weapon first (see loot_building): only when calm, not evading a chase, and
    # no thirst or hunger of note -- drinking or eating what he carries takes 2 s
    # ...and no open wound: bandage before re-engaging (user: "heal before re-engaging")
    pack_ok = (f.get("armed", False) and f["health"] >= PACK_HP and f.get("endur", 0) < REST_EN
               and not f.get("wounded"))
    unarmed_boost = (UNARMED_LOOT * calm if (not f.get("armed", True) and not f.get("evading")
                                             and max(water_u, food_u) < 0.4) else 0.0)
    u = {
        "find_water": water_u,
        "find_food": food_u,
        # live (no-clear check): flee_area started as a crowd came in, then
        # heal_self (0.8) took over and Tom stood bandaging until it reached
        # him (9 within 30, none within 10, health 90). With a zombie within
        # 10 tiles or a crowd forming, getting away comes first.
        "heal_self": (0.1 + (0.8 if f["bleeding"] else 0.7) * calm)
                     # a DIRTY bandage only helps a part that bleeds -- heal_self
                     # refuses it otherwise (3-hour run 3, 20261201_020330_s1:
                     # a scratch + one dirty bandage scored 0.8 and the routine
                     # ended at once, every 30 s for 9.5 minutes: gates 15/16 FAIL)
                     if (f["wounded"] and (f["bandages"] > 0 or f["rags"] > 0
                                           or (f["any_bandage"] > 0 and f["bleeding"])))
                     # a dirty bandage heals nothing: swap it when calm
                     else (0.6 * calm if (f["dirty_bandaged"] and (f["bandages"] > 0 or f["rags"] > 0))
                           # bleeding with NOTHING carried: strip a shirt and rip it
                           # (live: fresh spawns bled out at ~2/s) -- as soon as
                           # nothing is within 10 tiles, crowd or not
                           # (any distance: "nothing within 10" flipped heal/loot 31 times
                           # in loop check 10 as zombies came and went; T0 still puts
                           # every fight and flee ahead of the agent's commands)
                           else (0.9 if f["bleeding"] else 0.0))
                     # sprints s4, s6: bleeding at 6 health, heal 0.9 lost to water
                     # 1.0 / food 1.0 / a flee, and he bled out. A bleed outranks
                     # needs as health falls: + up to BLEED_HURT at 25 health
                     + (BLEED_HURT * hurt if f["bleeding"] else 0.0),
        # 0 below P 1.25 (5 zombies out past 10 tiles; ~2 at 5), 1 at P 4.25
        # (17 far off; a crowd close) -- the old (within30 - 6) / 10 ramp, made
        # smooth; hurt adds up to 0.5 scaled by how much is about
        "flee_area": clamp((P - (PACK_FLEE_FROM if pack_ok else 1.25)) / 3.0) + 0.5 * hurt * clamp(P)
                     # scenario #12: chased -> keep going 40 tiles past it before any task
                     + (0.7 if f.get("evading") and not (EVADE_TACTIC == "pack" and pack_ok) else 0.0)
                     + (CHASED_FLEE if chased_unarmed(f) else 0.0),
        # a few about (P 0.4-1.5) and armed and well: fight; tapering off
        # toward a crowd (P 2.5) and toward 50 health
        "fight_zombies": 0.0 if f.get("fight_idle") else
                         (PACK_FIGHT * clamp(P / 0.4) * clamp((PACK_FIGHT_TOP - P) / 1.0) if pack_ok else
                          0.5 * clamp(P / 0.4) * clamp((2.5 - P) / 1.0) * clamp((f["health"] - 50.0) / 20.0)
                          if f["armed"] else
                          # Issue 5 unarmed (sprints s3/s4: unarmed all run, no bait ever
                          # ran): ONE zombie about and Tom well -> draw it off and
                          # shove + stomp it (Issue 2's aim) at a clear spot
                          (UNARMED_BAIT if (f.get("near10", 0) == 1 and f.get("within30", 0) <= 2
                                            and f["health"] >= 80 and f.get("chasers", 0) <= 1) else 0.0)),
        # full bags damp looting -- unless Tom is overloaded: the loot
        # routine starts by dropping junk, which is exactly what he needs
        # WEAPON FIRST (3-hour run 5): unarmed, a kill took ~50 shoves and stomps
        # (bare hands 0.2-0.4 damage) and two kills exhausted him; a fresh life is
        # always unarmed. With no weapon of any kind carried, looting (which takes
        # weapons first and puts one in hand) is the first job: + UNARMED_LOOT
        "loot_building": (0.3 + 0.3 * (1 - stock)) * (1.0 if (f["carry_room"] > 1.0 or f["overloaded"]) else 0.2)
                         * (1.0 if f["unsearched"] > 0 else 0.7)
                         + unarmed_boost,
        "farm": (0.25 if f["seeds"] > 0 else 0.0) + (HARVEST_U * calm if "farm" in SKILLS and f.get("ripe", 0) > 0 else 0.0),
        "rest": (REST_U * max(calm, REST_CALM_FLOOR)
                 if (f.get("endur", 0) >= REST_EN or f["health"] < REST_HP
                     or (REST_TACTIC != "orig" and f.get("resting") and f.get("endur", 0) >= 1)) else 0.0),
        "craft_item": 0.0,
        # no food carried and getting hungry, calm: search the ground (ZBB_OpsForage.lua)
        "forage": (FORAGE_U * calm if "forage" in SKILLS and f["food_n"] == 0 and f["hunger"] >= 0.15 else 0.0),
        # a pot of tainted water and little clean: boil it (ZBB_OpsBoil.lua)
        "boil_water": (BOIL_U * calm if "boil_water" in SKILLS and f.get("pot") and f.get("tainted_l", 0) > 0
                       and f["water_l"] - f.get("tainted_l", 0) < 0.5 else 0.0),
        # quiet, nothing better: planks and nails from emptied furniture; parts off a car
        "salvage": (SALVAGE_U * calm if "salvage" in SKILLS and f.get("empty_furniture", 0) > 0 else 0.0),
        "mechanic": (MECHANIC_U * calm if "mechanic" in SKILLS and f.get("cars", 0) > 0 else 0.0),
        "hole_up": (HOLE_U * max(calm, HOLE_CALM_FLOOR) if NIGHT_TACTIC == "shelter" and f.get("night") else 0.0),
    }
    if HEAL_TACTIC in ("able", "both") and not heal_can_act(f):
        u["heal_self"] = 0.0
    if HEAL_TACTIC in ("backoff", "both") and f.get("heal_idle"):
        u["heal_self"] = 0.0
    if f.get("endur", 0) >= REST_EN:
        u["fight_zombies"] *= REST_FIGHT_DAMP
    if KILL_FOCUS:
        focus(u, f)
    return u


# KILL FOCUS (user, 2026-12-03: "suspend fleeing except from more than three
# zombies in the area. Reduce food and water drives. Focus on killing ... A
# weapon is a luxury, lacking one is not a death sentence or a sole reason to
# flee"). Env ZB_KILL_FOCUS=1 (run_session --kill-focus): any zombie about and
# at most FOCUS_FLEE_N - 1 within 10 -> hunt it, armed or not; flee_area only
# for FOCUS_FLEE_N or more within 10; needs damped to FOCUS_NEED unless dire.
KILL_FOCUS = os.environ.get("ZB_KILL_FOCUS") == "1"

# SIP (#60, fast-needs arms 20261208_*): 9 lives of 20 min, no drink at all.
# Thirst at 0.2-0.4 scores 0.6-1.0 against fights and loot, so Tom only went for
# water once it was far (far_water 160-700 tiles: the pantry walks had taken him
# away) and the walk was cut short. WATER_TACTIC (run_session --water): "sip" --
# thirst >= SIP_T, nothing carried, a clean source within SIP_R and calm -> drink
# now, at SIP_U * calm; "tether" -- sip, and a pantry walk only to a container
# within TETHER_R of a known clean source (routines.pantry_target).
WATER_TACTIC = os.environ.get("ZB_WATER", "taint")
SIP_T, SIP_R, SIP_U = 0.1, 20.0, 0.75
TETHER_R = 60.0
# TAINT (#60, sip arm 20261208_045714): of 3699 sources Tom saw round Rosewood
# 3689 were tainted (river, barrels, toilets -- the mains are off); the 10 clean
# ones were 600+ tiles north. Sip never drank. "taint" -- sip, and with no clean
# source within 40 and thirst >= TAINT_T, drink from a tainted one. TaintedWater
# (media/scripts/generated/fluids.txt, 42.22.2): ThirstChange -50, Poison
# maxEffect Medium, diluteRatio 0.2 -- sickness, not death, if not repeated.
TAINT_T = 0.25
FOCUS_FLEE_N = 4
FOCUS_FIGHT = 1.2
FOCUS_NEED, FOCUS_NEED_DIRE = 0.3, 0.85
FOCUS_MIN_HP = 25.0


def focus(u: dict, f: dict) -> None:
    n10, n30 = f.get("near10", 0), f.get("within30", 0)
    crowd = n10 >= FOCUS_FLEE_N
    if not crowd:
        u["flee_area"] = 0.0
    u["fight_zombies"] = (FOCUS_FIGHT if (not crowd and (n10 >= 1 or n30 >= 1)
                                          and f["health"] >= FOCUS_MIN_HP) else 0.0)
    for g, stat in (("find_water", "thirst"), ("find_food", "hunger")):
        if f.get(stat, 0) < FOCUS_NEED_DIRE:
            u[g] *= FOCUS_NEED


class Selector:
    def __init__(self, weights: dict):
        self.w = weights
        self.current = None
        self.last_scores = {}

    def smooth(self, f: dict, now: float = None) -> dict:
        """Smoothed pressure into f["pressure"] (asymmetric, time-based: calling
        twice at one moment changes nothing)."""
        now = time.time() if now is None else now
        raw = f.get("pressure_raw", legacy_pressure(f))
        p, t = getattr(self, "_p", None), getattr(self, "_pt", None)
        if p is None or t is None or raw >= p:
            p = raw
        else:
            dt = max(0.0, now - t)
            p = p + (raw - p) * (1.0 - math.exp(-dt / PRESSURE_FALL_S))
        self._p, self._pt = p, now
        f["pressure"] = p
        return f

    def hold_chasers(self, f: dict, now: float = None) -> dict:
        """SWITCH TACTIC hold (#79): f["chasers"] as a peak-hold over CHASE_HOLD_S
        (calling twice at one moment changes nothing)."""
        if "chasers" not in f:
            return f
        now = time.time() if now is None else now
        n = f["chasers"]
        peak, t = getattr(self, "_ch", None), getattr(self, "_cht", None)
        if peak is None or n >= peak or now - t > CHASE_HOLD_S:
            self._ch, self._cht = n, now
        else:
            f["chasers"] = peak
        return f

    def scores(self, f: dict) -> dict:
        u = urgencies(f)
        return {g: self.w[g] * u[g] for g in GOALS}

    def choose(self, f: dict, routine_done: bool, now: float = None) -> tuple[str, dict]:
        now = time.time() if now is None else now
        if "pressure_raw" in f and "pressure" not in f:
            self.smooth(f, now)
        if SWITCH_TACTIC == "hold":
            self.hold_chasers(f, now)
        s = self.scores(f)
        self.last_scores = s
        best = max(GOALS, key=lambda g: s[g])
        cur = self.current
        prev = cur
        # NEED HOLD (sprint s5, gate #17 FAIL 15.7/in-game h: find_food/find_water
        # <-> flee_area 116 times; food 0.84-0.90 vs flee 1.15-1.28 from 10-12
        # zombies 10-30 tiles off, NONE within 10). User (Issue 1): "zombies don't
        # rush from across the map, they only rush when they get close". A water
        # or food trip under way holds against a flee from far ones unless the
        # flee leads by NEED_FLEE_LEAD; T0 still flees anything that closes in,
        # and the trip's legs go round remembered parties (world.leg_toward).
        if (cur in NEED_GOALS and best == "flee_area" and not routine_done
                and "near10" in f and f["near10"] == 0 and f.get("chasers", 0) == 0
                and s.get(cur, 0) >= NEED_HOLD_MIN and s[best] < s[cur] + NEED_FLEE_LEAD):
            return cur, s
        # SWITCH TACTIC commit (#79): a flee once picked runs FLEE_HOLD_S
        if (SWITCH_TACTIC == "commit" and cur == "flee_area" and not routine_done
                and now - getattr(self, "switched_at", -1e9) < FLEE_HOLD_S):
            return cur, s
        dwelling = cur is not None and now - getattr(self, "switched_at", -1e9) < MIN_DWELL_S
        urgent = (s[best] - s.get(cur, 0) >= DWELL_BYPASS       # a real need jumped (thirst 0.9)
                  or (best == "flee_area" and s[best] >= 0.9))   # a crowd (15+ within 30)
        if dwelling and not routine_done and not urgent and not (best == "flee_area" and f.get("near10", 0) > 0):
            return cur, s
        if cur is None:
            self.current = best
        elif routine_done:
            # sprint v6 (20261130_211448_s1, gate #17 FAIL, 13.7/in-game h):
            # flee_area <-> loot_building 44 and <-> find_food 27 switches. A
            # finished flee handed over to whatever led by a hair, and the next
            # tick flee led by 0.1 again. A flee that is still wanted (>= 0.3,
            # nothing clearly ahead by the normal switch rule) just runs again.
            # Sprint v7: the same for fight_zombies (loot <-> fight 25 times).
            if (cur in STICKY_GOALS and best != cur and s[cur] >= 0.3
                    and s[best] <= s[cur] * SWITCH_RATIO + SWITCH_MARGIN):
                self.current = cur
            else:
                self.current = best
        elif best != cur:
            if best == "flee_area" and s[best] > 0.3 and s[best] >= s[cur] + FLEE_INTERRUPT_LEAD:
                self.current = best
            elif s[best] > s[cur] * SWITCH_RATIO + SWITCH_MARGIN:
                self.current = best
        if self.current != prev:
            self.switched_at = now
        return self.current, s
