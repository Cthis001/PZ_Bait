"""
World model (PLAN 3.2, first cut): what Tom has seen, kept across state
documents and across a reconnect (persisted to JSON in the run folder).

  containers  keyed "x,y,z" -> {type, n, searched, items, last_seen}
  visited     10x10-tile cells Tom has stood in -> first time seen
  danger      cells where Tom took damage or fled -> count

The bridge's state.json is a 21x21 window; this is the memory beyond it.
"""
from __future__ import annotations

import json
import math
import os
import time

CELL = 10

# Town anchors: where loot is. Muldraugh is the median of all 646 containers
# Tom has seen in every run so far (x 10631-10998, y 9379-10637).
# Rosewood: the middle of its 10 spawn houses (tools/run_session.py TOWNS) -- with
# Muldraugh alone, a Rosewood Tom with nothing remembered headed 3,400 tiles east
TOWNS = {"Muldraugh": (10769, 10192), "Rosewood": (8150, 11700)}
TOWN_NEAR = 60          # inside this, explore locally instead
EVADE_DIST, EVADE_S = 40, 120   # scenario #12: tiles past the chaser; memory of it (real s)
GRAVE_SETTLE_S = 20
# sprint v3 (20261130_191207_s1): an unarmed respawn went back for its body
# and died on the same square (8033,11429) -- the crowd that killed him was
# still there. A grave is not a target until GRAVE_COOL_S after the death
# (600 real s = 4 in-game hours at DayLength 3): loot elsewhere meanwhile.
GRAVE_COOL_S = 600
BLOCK_TTL_S = 600       # a failed target is avoided this long (real seconds), then retried
# INTENT (user, 2026-12-01: "if he is thirsty he should be moving towards a known
# water source ... reacting to zombies on the fly, then returning to the thirst;
# move towards the goal, not oscillate"). Each routine re-picked the NEAREST
# target from where Tom stood, so a 24-tile flee changed the target and he
# doubled back. One held target per kind (container, water, explore): kept
# across flees and fights until reached, failed, gone hot, or INTENT_TTL_S
# old; followed up to INTENT_MAX tiles away, in legs of INTENT_LEG.
DOOR_HOUSE_R = 10.0           # tiles: a door with no searched container this near leads to an unlooted house (#9)
INTENT_TTL_S, INTENT_MAX, INTENT_LEG = 300, 80, 20
# ZOMBIE MAP (user, Issue 4, 2026-12-03: "a loose mental map of where the
# zombies are. He is consistently walking into the same group then fleeing
# them. The points should fade after a game day or two ... referenced when
# pathfinding to water or food"). Each zombie id -> where it was last seen and
# the game hour (world.age_h). Its weight halves every ZMAP_HALF_H game hours
# and it is forgotten after ZMAP_FORGET_H. A remembered spot Tom can see now
# (inside the 21x21 window) with that zombie not there is dropped: it moved
# or it died.
ZMAP_HALF_H, ZMAP_FORGET_H = 18.0, 48.0
ZMAP_WINDOW = 9                 # tiles (Chebyshev): the state's 21x21 window, less a margin
ZMAP_VISION_CAP = 40            # ZBB_State.MAX_ZOMBIES: a full list may leave some out
ZMAP_R = 8                      # tiles: "near" a target
ZMAP_PASS = 10                  # tiles: the berth a path gives a remembered party
ZMAP_GROUP = 3.0                # weighted zombies near a path: a party to go around
ZMAP_HOT = 6.0                  # ... near a target: a target to leave alone (= routines.HOT_ZOMBIES)
ZMAP_PEN = 4.0                  # tiles added to a target's distance per weighted zombie near it
ZMAP_TURNS = (0, 30, -30, 60, -60, 90, -90)    # degrees: leg headings tried, straight first
GAME_H_PER_S = 1 / 150.0        # fallback clock: DayLength 3 (see GRAVE_COOL_S)


def cell_of(x, y):
    return (int(x) // CELL, int(y) // CELL)


class World:
    def __init__(self, path: str | None = None):
        self.path = path
        self.containers: dict[str, dict] = {}
        self.visited: dict[str, float] = {}
        self.danger: dict[str, int] = {}
        self.blocked: dict[str, float] = {}      # "x,y" walk targets that failed -> when
        self.water: dict[str, dict] = {}         # "x,y,z" -> {x,y,z,litres,tainted,last_seen}
        # the last zombie seen CHASING Tom (aware of him): where and when.
        # Regression scenario #12: after line of sight breaks, keep going
        # >= EVADE_DIST tiles past it before resuming any task.
        self.chase: dict | None = None
        self.last_flee = 0.0                     # a T0 flee or a flee_area goal (only then is it a CHASE)
        # where Tom DIED: his body keeps what he carried (lost_on_death in the
        # ledger) -- the weapon and bandages a fresh, unarmed Tom needs most
        self.graves: list[dict] = []
        self._alive_at = None
        self.intents: dict[str, dict] = {}       # kind -> {x, y, z, t}: see INTENT_TTL_S
        self._explore_kind, self._known_kind = None, None
        self.zombies: dict[str, dict] = {}       # id -> {x, y, z, h}: see ZMAP_HALF_H
        self.fences: dict[str, dict] = {}        # 'x,y,z' -> low fence seen (routines._vault_fence)
        # where his weapon fell (a vault fall, #59: routines.fetch_dropped); one drop counted once
        self.dropped: dict | None = None
        self._drops_seen: set = set()
        self.game_h = time.time() * GAME_H_PER_S
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    d = json.load(f)
                self.containers = d.get("containers", {})
                self.visited = d.get("visited", {})
                self.danger = d.get("danger", {})
                self.blocked = d.get("blocked", {})
                self.water = d.get("water", {})
                self.zombies = d.get("zombies", {})
            except (OSError, ValueError):
                pass

    # ------------------------------------------------------------ update
    def observe(self, st: dict):
        now = time.time()
        me = st["self"]
        self.visited.setdefault("%d,%d" % cell_of(me["x"], me["y"]), now)
        if not me.get("dead"):
            self._alive_at = {"x": me["x"], "y": me["y"], "z": int(me.get("z", 0))}
        if any(e.get("t") == "reflex" and e.get("act") == "flee" for e in st.get("events", [])):
            self.last_flee = now
        chasers = [z for z in st["vision"].get("zombies", []) if z.get("aware")]
        if me.get("dead"):
            if self._alive_at:
                self.graves.append(dict(self._alive_at, t=now, reclaimed=False))
                self.graves = self.graves[-5:]
            self._alive_at = None
            self.chase = None
            self.dropped = None
        elif chasers and now - self.last_flee <= EVADE_S:
            # an armed fight is not a chase: only zombies following a FLEE count
            z = min(chasers, key=lambda z: z.get("dist", 99))
            self.chase = {"x": z["x"], "y": z["y"], "t": now}
        self.observe_zombies(st)
        for c in st["vision"].get("containers", []):
            k = "%d,%d,%d" % (c["x"], c["y"], c["z"])
            rec = self.containers.setdefault(k, {"x": c["x"], "y": c["y"], "z": c["z"], "searched": False})
            rec["type"], rec["n"], rec["last_seen"] = c["type"], c["n"], now
            # NOT "searched": in MP the game's isExplored means the server has
            # generated the loot, not that TOM looked (live run 1: 52 of 64
            # containers held items yet all read explored, and none was searched).
            # Only Tom's own search events mark a container searched.
            rec["explored"] = bool(c.get("searched"))
        for e in st["vision"].get("exits", []):
            if e.get("type") == "fence" and not e.get("tall"):
                self.fences["%d,%d,%d" % (e["x"], e["y"], e.get("z", 0))] = e
        for w in st["vision"].get("water", []):
            k = "%d,%d,%d" % (w["x"], w["y"], w["z"])
            self.water[k] = dict(w, last_seen=now)
        for e in st.get("events", []):
            if e["t"] == "container":
                k = "%d,%d,%d" % (int(e["x"]), int(e["y"]), int(e["z"]))
                rec = self.containers.setdefault(k, {"x": int(e["x"]), "y": int(e["y"]), "z": int(e["z"])})
                rec["searched"], rec["items"], rec["n"] = True, e.get("items", ""), int(e.get("n", 0))
                rec["weapons"] = int(e.get("weapons", 0))
                rec["makeshift"] = int(e.get("makeshift", 0))
            elif e["t"] == "weapon_dropped" and e.get("found"):
                k = (e.get("id"), int(e["x"]), int(e["y"]))
                if k not in self._drops_seen:
                    self._drops_seen.add(k)
                    self.dropped = {"x": int(e["x"]), "y": int(e["y"]), "z": int(e.get("z", 0)),
                                    "item": e.get("item"), "id": e.get("id"), "t": now}
            elif e["t"] in ("took_damage",):
                key = "%d,%d" % cell_of(me["x"], me["y"])
                self.danger[key] = self.danger.get(key, 0) + 1

    # ------------------------------------------------------------ zombie map
    def observe_zombies(self, st: dict):
        """Record every zombie in the window at its spot and game hour; forget
        old ones; drop remembered spots in plain view that are empty now."""
        h = (st.get("world") or {}).get("age_h")
        self.game_h = float(h) if h is not None else time.time() * GAME_H_PER_S
        me = st["self"]
        if me.get("dead"):
            return
        z = int(me.get("z", 0))
        seen = st["vision"].get("zombies", [])
        ids = set()
        for o in seen:
            if o.get("id") is None:
                continue
            k = str(o["id"])
            ids.add(k)
            self.zombies[k] = {"x": round(o["x"], 1), "y": round(o["y"], 1), "z": z, "h": self.game_h}
        prune = len(seen) < ZMAP_VISION_CAP
        for k in list(self.zombies):
            r = self.zombies[k]
            age = self.game_h - r["h"]
            if age > ZMAP_FORGET_H or age < -1.0:       # old, or another world's clock
                del self.zombies[k]
            elif (prune and k not in ids and r["z"] == z
                  and max(abs(r["x"] - me["x"]), abs(r["y"] - me["y"])) <= ZMAP_WINDOW):
                del self.zombies[k]

    def zweight(self, r: dict) -> float:
        return 0.5 ** (max(0.0, self.game_h - r["h"]) / ZMAP_HALF_H)

    def zmap_near(self, x, y, z=0, r: float = ZMAP_R) -> float:
        """Weighted remembered zombies within r tiles of (x, y) on floor z."""
        return sum(self.zweight(o) for o in self.zombies.values()
                   if o["z"] == int(z) and math.hypot(o["x"] - x, o["y"] - y) <= r)

    def path_threat(self, x0, y0, x1, y1, z=0, r: float = ZMAP_PASS) -> float:
        """Weighted remembered zombies within r tiles of the segment."""
        vx, vy = x1 - x0, y1 - y0
        L2 = vx * vx + vy * vy or 1e-9
        tot = 0.0
        for o in self.zombies.values():
            if o["z"] != int(z):
                continue
            t = max(0.0, min(1.0, ((o["x"] - x0) * vx + (o["y"] - y0) * vy) / L2))
            if math.hypot(o["x"] - (x0 + t * vx), o["y"] - (y0 + t * vy)) <= r:
                tot += self.zweight(o)
        return tot

    def target_cost(self, d: float, x, y, z=0) -> float:
        """Distance plus ZMAP_PEN tiles per remembered zombie near the target."""
        return d + ZMAP_PEN * self.zmap_near(x, y, z)

    def leg_toward(self, st: dict, x, y, leg: float):
        """The next walking leg toward (x, y): straight unless that passes a
        remembered party (>= ZMAP_GROUP near it), else the first heading in
        ZMAP_TURNS that does not (zig-zag round it), else the least crowded.
        Returns (tx, ty, turn_degrees, threat_straight, threat_taken)."""
        me = st["self"]
        z = int(me.get("z", 0))
        dx, dy = x - me["x"], y - me["y"]
        d = math.hypot(dx, dy) or 1e-9
        base = math.atan2(dy, dx)
        best = None
        straight = None
        # each heading is judged LOOKING AHEAD past the leg (leg + 2 ZMAP_R,
        # never past the goal): swing wide early, not at the party's edge
        look = min(d, leg + 2 * ZMAP_R)
        for deg in ZMAP_TURNS:
            a = base + math.radians(deg)
            L = min(leg, d) if deg == 0 else leg
            tx, ty = me["x"] + L * math.cos(a), me["y"] + L * math.sin(a)
            if deg and self.is_blocked(tx, ty, within=1):
                continue
            th = self.path_threat(me["x"], me["y"], me["x"] + look * math.cos(a), me["y"] + look * math.sin(a), z)
            if deg == 0:
                straight = th
                # the target itself in a crowd: no detour helps; walk on (the
                # target choice keeps away from crowds where it can)
                if th < ZMAP_GROUP or self.zmap_near(x, y, z) >= ZMAP_HOT:
                    return int(tx), int(ty), 0, th, th
            elif th < ZMAP_GROUP:
                return int(tx), int(ty), deg, straight, th
            if best is None or th < best[4]:
                best = (int(tx), int(ty), deg, straight, th)
        return best

    def known_weapon(self, st: dict, radius: float = 80.0):
        """The nearest searched container that held a real weapon Tom left
        there (he was armed then). Soak 4: Tom ran unarmed from minute 4.5 to
        64.5 and died 4 times while a crowbar, hammers and kitchen knives sat
        in containers he had already searched."""
        me = st["self"]
        for key in ("weapons", "makeshift"):          # a real one first, else a stand-in
            best, bd = None, radius
            for c in self.containers.values():
                if c.get(key, 0) > 0 and c.get("z", 0) == int(me.get("z", 0)):
                    d = math.hypot(c["x"] - me["x"], c["y"] - me["y"])
                    if d <= bd:
                        best, bd = c, d
            if best:
                return best
        return None

    def nearest_grave(self, st: dict, radius: float = 150.0):
        """The nearest place Tom died (and has not gone back to), on his floor."""
        me = st["self"]
        best, bd = None, radius
        for g in self.graves:
            if g.get("reclaimed") or g["z"] != int(me.get("z", 0)):
                continue
            # right after a respawn the state still shows him AT the body (live,
            # loop check 9: every first leg went straight to the grave square and
            # failed square_not_loaded) -- wait for the position to refresh
            if time.time() - g.get("t", 0) < max(GRAVE_SETTLE_S, GRAVE_COOL_S):
                continue
            d = math.hypot(g["x"] - me["x"], g["y"] - me["y"])
            if d <= bd:
                best, bd = g, d
        return best

    # ------------------------------------------------------------ intents
    def intent(self, kind: str, st: dict):
        """The held target of this kind, or None (expired, too far, other floor)."""
        it = self.intents.get(kind)
        if not it:
            return None
        me = st["self"]
        if (time.time() - it["t"] > INTENT_TTL_S or it["z"] != int(me.get("z", 0))
                or math.hypot(it["x"] - me["x"], it["y"] - me["y"]) > INTENT_MAX):
            self.intents.pop(kind, None)
            return None
        return it

    def set_intent(self, kind: str, x, y, z):
        it = self.intents.get(kind)
        if it and (it["x"], it["y"], it["z"]) == (int(x), int(y), int(z)):
            return                                  # the same target: keep its age
        self.intents[kind] = {"x": int(x), "y": int(y), "z": int(z), "t": time.time()}

    def clear_intent(self, kind: str):
        self.intents.pop(kind, None)

    def mark_searched(self, c: dict):
        k = "%d,%d,%d" % (c["x"], c["y"], c["z"])
        self.containers.setdefault(k, dict(c))["searched"] = True

    def save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"containers": self.containers, "visited": self.visited, "danger": self.danger,
                       "blocked": self.blocked, "water": self.water, "zombies": self.zombies}, f)
        os.replace(tmp, self.path)

    # ------------------------------------------------------------ queries
    def evading(self, st: dict) -> bool:
        """Scenario #12: a chaser seen within EVADE_S, and Tom not yet
        EVADE_DIST tiles from where it was."""
        c = self.chase
        if not c or time.time() - c["t"] > EVADE_S:
            return False
        # only once LINE OF SIGHT IS BROKEN: while a chaser is still in view the
        # chase point moves with it and Tom never got "40 tiles past" anything --
        # loop check 6: flee_area held 23 of 30 minutes, 38 containers searched
        if any(z.get("aware") for z in st["vision"].get("zombies", [])):
            return False
        me = st["self"]
        return math.hypot(me["x"] - c["x"], me["y"] - c["y"]) < EVADE_DIST

    def unsearched(self, st: dict, radius: float = 25.0):
        """Unsearched, non-empty containers within radius, nearest first."""
        me = st["self"]
        out = []
        for c in self.containers.values():
            if c.get("searched") or c.get("n", 1) == 0 or c.get("z", 0) != int(me["z"]):
                continue
            d = math.hypot(c["x"] - me["x"], c["y"] - me["y"])
            if d <= radius:
                # nearest by distance plus the remembered crowd at it (Issue 4)
                out.append((self.target_cost(d, c["x"], c["y"], c.get("z", 0)), c))
        out.sort(key=lambda t: t[0])
        return [c for _, c in out]

    def nearest_water(self, st: dict, radius: float = 40.0, min_litres: float = 0.0):
        """The held water target (see INTENT_TTL_S) if still good, else the
        nearest remembered clean, non-empty water source on Tom's floor holding
        more than `min_litres` (washing needs 4 a rag: sprint v15 tried a
        fixture with 0.4-1.4 19 times while piped sinks held 10000)."""
        me = st["self"]
        it = self.intent("water", st)
        if it:
            w = self.water.get("%d,%d,%d" % (it["x"], it["y"], it["z"]))
            if (w and not w.get("tainted") and (w.get("litres") or 0) > max(0.0, min_litres)
                    and not self.is_blocked(w["x"], w["y"], within=1)
                    and self.zmap_near(w["x"], w["y"], w.get("z", 0)) < ZMAP_HOT):
                return w
            self.clear_intent("water")
        # Issue 4: a source with a remembered crowd at it (>= ZMAP_HOT) only
        # when there is no other; among the rest, distance + ZMAP_PEN per zombie
        best = None
        for allow_hot in (False, True):
            bc = None
            for w in self.water.values():
                if w.get("tainted") or (w.get("litres") or 0) <= max(0.0, min_litres) or w.get("z", 0) != int(me["z"]):
                    continue
                if self.is_blocked(w["x"], w["y"], within=1):
                    continue
                d = math.hypot(w["x"] - me["x"], w["y"] - me["y"])
                if d > radius:
                    continue
                zn = self.zmap_near(w["x"], w["y"], w.get("z", 0))
                if zn >= ZMAP_HOT and not allow_hot:
                    continue
                cost = d + ZMAP_PEN * zn
                if bc is None or cost < bc:
                    best, bc = w, cost
            if best:
                break
        if best:
            self.set_intent("water", best["x"], best["y"], best.get("z", 0))
        return best

    def water_dist(self, st: dict, radius: float, tainted: bool = False):
        """Tiles to the nearest remembered clean (tainted=True: tainted only),
        non-empty, unblocked source on Tom's floor with no crowd at it, within
        `radius`; None if none. Pure: unlike nearest_water it sets no intent
        (utility SIP asks every tick)."""
        w = self.nearest_tainted(st, radius) if tainted else None
        if tainted:
            return math.hypot(w["x"] - st["self"]["x"], w["y"] - st["self"]["y"]) if w else None
        me, best = st["self"], None
        for w in self.water.values():
            if w.get("tainted") or (w.get("litres") or 0) <= 0 or w.get("z", 0) != int(me["z"]):
                continue
            d = math.hypot(w["x"] - me["x"], w["y"] - me["y"])
            if d > radius or (best is not None and d >= best) or self.is_blocked(w["x"], w["y"], within=1):
                continue
            if self.zmap_near(w["x"], w["y"], w.get("z", 0)) >= ZMAP_HOT:
                continue
            best = d
        return best

    def nearest_tainted(self, st: dict, radius: float):
        """The nearest remembered TAINTED source as water_dist picks (#60 TAINT), or None."""
        me, best, bd = st["self"], None, None
        for w in self.water.values():
            if not w.get("tainted") or (w.get("litres") or 0) <= 0 or w.get("z", 0) != int(me["z"]):
                continue
            d = math.hypot(w["x"] - me["x"], w["y"] - me["y"])
            if d > radius or (bd is not None and d >= bd) or self.is_blocked(w["x"], w["y"], within=1):
                continue
            if self.zmap_near(w["x"], w["y"], w.get("z", 0)) >= ZMAP_HOT:
                continue
            best, bd = w, d
        return best

    def block(self, x, y):
        self.blocked["%d,%d" % (int(x), int(y))] = time.time()

    def is_blocked(self, x, y, within=3):
        # blocks EXPIRE: live (footwork check 1) failed walks piled up until
        # every exploration point was "blocked" and Tom stood still for 9+
        # minutes at full health (470 s stuck). A door shut, a zombie in the
        # way -- most failures are temporary.
        now = time.time()
        for k, t in self.blocked.items():
            if now - t > BLOCK_TTL_S:
                continue
            bx, by = map(int, k.split(","))
            if abs(bx - x) <= within and abs(by - y) <= within:
                return True
        return False

    def _looted_near(self, x, y, r: float = DOOR_HOUSE_R) -> bool:
        """Any container within r of (x, y) already searched: the house behind
        that door has been looted (or at least entered)."""
        return any(c.get("searched") and math.hypot(c["x"] - x, c["y"] - y) <= r
                   for c in self.containers.values())

    def _toward_known(self, st: dict, step: int):
        """A waypoint `step` tiles toward the nearest remembered unsearched
        container (any range), else toward the nearest town when outside it.
        Tries the direct heading, then +-45 and +-90 degrees, skipping
        blocked spots."""
        me = st["self"]
        z = 0                   # street level, as explore_target
        goal = None
        far = [c for c in self.containers.values()
               if not c.get("searched") and c.get("n", 1) and c.get("z", 0) == z
               and not self.is_blocked(c["x"], c["y"])]
        cool = [c for c in far if self.zmap_near(c["x"], c["y"], z) < ZMAP_HOT]
        far = cool or far
        if far:
            c = min(far, key=lambda c: self.target_cost(math.hypot(c["x"] - me["x"], c["y"] - me["y"]),
                                                        c["x"], c["y"], z))
            goal = (c["x"], c["y"])
            self._known_kind = "known"
        else:
            self._known_kind = "town"
            tx, ty = min(TOWNS.values(), key=lambda t: math.hypot(t[0] - me["x"], t[1] - me["y"]))
            if math.hypot(tx - me["x"], ty - me["y"]) > TOWN_NEAR:
                goal = (tx, ty)
        if not goal:
            return None
        dx, dy = goal[0] - me["x"], goal[1] - me["y"]
        d = math.hypot(dx, dy)
        if d <= step:
            return None if self.is_blocked(goal[0], goal[1]) else (int(goal[0]), int(goal[1]), z)
        base = math.atan2(dy, dx)
        for off in (0, math.pi / 4, -math.pi / 4, math.pi / 2, -math.pi / 2):
            tx, ty = me["x"] + step * math.cos(base + off), me["y"] + step * math.sin(base + off)
            if not self.is_blocked(tx, ty):
                return (int(tx), int(ty), z)
        return None

    def explore_target(self, st: dict, dist: int = 15):
        """The held exploration target (see INTENT_TTL_S) while it is not
        reached or blocked; else a new one, held from now on."""
        me = st["self"]
        it = self.intent("explore", st)
        held = (it and not self.is_blocked(it["x"], it["y"])
                and math.hypot(it["x"] - me["x"], it["y"] - me["y"]) > 3)
        if held and it.get("real"):
            return (it["x"], it["y"], it["z"])
        t = self._explore_target(st, dist)
        # a held BLIND waypoint (a direction, or toward town) gives way to a
        # real place that has come to light; otherwise it is kept
        if held and not (t and self._explore_kind in ("view", "known")):
            return (it["x"], it["y"], it["z"])
        self.clear_intent("explore")
        if t:
            self.set_intent("explore", *t)
            self.intents["explore"]["real"] = self._explore_kind in ("view", "known")
        return t

    def _explore_target(self, st: dict, dist: int = 15):
        """Somewhere worth walking to. Live run 1: blind points 15 tiles out
        were mostly unreachable (1067 of 1076 walks 'stopped'). So prefer REAL
        places the state shows -- a door in view (buildings hold loot), then
        a container -- in an unvisited cell, never a target that failed
        before; only then a blind point, least-visited direction first."""
        me = st["self"]
        here = cell_of(me["x"], me["y"])
        # exploring is street level: from upstairs (the loot trial went up for a
        # house's top floor) every target on z 1 was "square_not_loaded" for 4 min
        z = 0
        cands = []
        for e in st["vision"].get("exits", []):
            if e.get("type") == "door" and not e.get("barricaded"):
                cands.append((0, e["x"], e["y"]))
        for c in st["vision"].get("containers", []):
            cands.append((1, c["x"], c["y"]))
        ranked = []
        for pri, x, y in cands:
            if self.is_blocked(x, y) or self.zmap_near(x, y, z) >= ZMAP_HOT:
                continue
            key = "%d,%d" % cell_of(x, y)
            seen = key in self.visited or cell_of(x, y) == here
            d = math.hypot(x - me["x"], y - me["y"])
            # a door of a house not yet looted counts as new even in a visited cell,
            # and even 1-3 tiles off (#9 loot trial: landed 2 tiles from the test
            # house, its door was skipped, and he walked to the neighbours')
            fresh_door = pri == 0 and d >= 1 and not self._looted_near(x, y)
            if fresh_door:
                seen = False
            elif d < 3:
                continue
            ranked.append(((1 if seen else 0), pri, d, x, y))
        ranked.sort()
        if ranked and ranked[0][0] == 0:
            _, _, _, x, y = ranked[0]
            self._explore_kind = "view"
            return (int(x), int(y), z)
        # Soak 1: Tom woke on a highway 350 tiles east of Muldraugh with no
        # building in view; least-visited blind points led him EAST, away from
        # town, for 65 minutes until he died of thirst. Before going blind,
        # head toward something known to hold loot: a remembered unsearched
        # container anywhere, else the nearest town.
        far = self._toward_known(st, dist)
        if far:
            self._explore_kind = getattr(self, "_known_kind", "known")
            return far
        # blind points: 15 tiles out, then farther rings (and a tighter block
        # radius) -- never "nowhere to go" while the map goes on
        for ring, within in ((dist, 5), (dist * 2, 3), (dist * 3, 2), (dist * 4, 1)):
            best, best_score = None, None
            for k in range(8):
                ang = k * math.pi / 4
                tx, ty = me["x"] + ring * math.cos(ang), me["y"] + ring * math.sin(ang)
                if self.is_blocked(tx, ty, within=within):
                    continue
                key = "%d,%d" % cell_of(tx, ty)
                score = ((1 if key in self.visited else 0) * 2 + self.danger.get(key, 0)
                         + self.zmap_near(tx, ty, z))
                if best_score is None or score < best_score:
                    best, best_score = (int(tx), int(ty), z), score
            if best:
                self._explore_kind = "blind"
                return best
        return None
