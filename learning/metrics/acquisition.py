"""
acquisition_rate — 17.5 % of the composite score (0.50 x 0.35).

Implements docs/ACQUISITION_SPEC.md. Read that first; this file is the
executable form of the eight decisions recorded there.

    acquisition_rate = (kcal_credited + water_credited) / days_survived

THE TWO RULES THAT CARRY THE METRIC
-----------------------------------
1. Credit is revoked on LOSS (rot, drop, destroy, death), never on USE
   (eat, cook, plant). An earlier formulation revoked credit for anything not
   still held at end of day, which punished EATING and made "loot food and
   never eat it" optimal -- the exact idling exploit this term exists to kill.
   A loss revokes only credit actually granted for that item (amendment
   2026-11-26): losing food that was never acquired scores zero.

2. Rot accounting is load-bearing, not a detail. The exploit sweep showed an
   honest player beats a hoarder by only 0.6 % when half the hoard rots, but by
   68 % when 70 % rots. Rot happens passively in containers nobody opens, so
   event hooks alone miss it: reconcile_rot() must be called periodically or
   the metric silently stops distinguishing hoarding from play.
"""
from __future__ import annotations

import json
import os
from collections import defaultdict
from dataclasses import dataclass, field, asdict
from typing import Optional

# --------------------------------------------------------------------------
# constants -- every one of these is a recorded decision, see the spec
# --------------------------------------------------------------------------
SOURCE_WEIGHTS = {
    "farmed": 2.0,
    "hunted": 2.0,
    "fished": 2.0,
    "foraged": 1.5,
    "looted": 1.0,
    "traded": 1.0,
}

DAILY_WATER_CAP = 3.0      # bottle-units/day; surplus scores zero
WATER_KCAL_EQUIV = 250.0   # ARBITRARY -- sets water's share of the term

# Measured from the game's own data, not guessed: across 572 items carrying
# both fields, the median ratio kcal/|HungerChange| is 10.6. (The spec's
# initial guess of 1000 was wrong by ~100x -- B42's HungerChange is not the
# 0..1 fraction that assumption implied.)
KCAL_PER_HUNGER_UNIT = 10.6

ACQUISITION_SOURCES = frozenset(SOURCE_WEIGHTS)
LOSS_KINDS = frozenset({"rotted", "dropped", "destroyed", "lost_on_death"})
USE_KINDS = frozenset({"eaten", "cooked", "planted"})

_DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "..", "data", "food_table.json")


class FoodTable:
    """Per-item nutrition, extracted from the install by tools/extract_food_table.py."""

    def __init__(self, path: str = _DATA):
        with open(os.path.normpath(path), encoding="utf-8") as f:
            blob = json.load(f)
        self.items = blob["items"]
        self.meta = blob.get("_meta", {})
        self.fallback_uses: dict[str, int] = defaultdict(int)
        self.unknown_uses: dict[str, int] = defaultdict(int)

    def kcal(self, full_type: str) -> float:
        """Calories for an item id like 'Base.TinnedBeans'.

        Falls back to HungerChange when Calories is absent (34 items in
        42.20.4), and records every fallback so a systematic gap is visible in
        the run report rather than silently skewing the score.
        """
        rec = self.items.get(full_type)
        if rec is None:
            self.unknown_uses[full_type] += 1
            return 0.0
        if rec.get("kcal") is not None:
            return float(rec["kcal"])
        hunger = rec.get("hunger")
        if hunger:  # non-zero: cigarettes etc. have hunger == 0 and are not food
            self.fallback_uses[full_type] += 1
            return abs(float(hunger)) * KCAL_PER_HUNGER_UNIT
        self.unknown_uses[full_type] += 1
        return 0.0

    def is_perishable(self, full_type: str) -> bool:
        rec = self.items.get(full_type)
        return bool(rec and rec.get("perishable"))


@dataclass
class Event:
    """One ledger entry.

    kind: an acquisition source ('looted'...), a loss ('rotted'...),
          a use ('eaten'...), or 'water'.
    """
    day: int
    kind: str
    item: str = ""
    count: float = 1.0
    units: float = 0.0          # water only
    tick: int = 0
    note: str = ""
    # transform only: ((item, count), ...) consumed and produced
    inputs: tuple = ()
    outputs: tuple = ()


@dataclass
class Ledger:
    """Accumulates events and computes the metric.

    Deliberately keeps every event: the success criterion in PLAN 4.3 is a
    reconciliation against independently measured inventory deltas, which is
    impossible if we only keep running totals.
    """
    events: list[Event] = field(default_factory=list)
    table: Optional[FoodTable] = None
    # item -> weight it was credited at, so a loss revokes the SAME amount
    _credited_weight: dict[str, float] = field(default_factory=dict)

    def __post_init__(self):
        if self.table is None:
            self.table = FoodTable()

    # -- recording ---------------------------------------------------------
    def acquire(self, day, item, source, count=1.0, tick=0):
        if source not in ACQUISITION_SOURCES:
            raise ValueError(f"unknown acquisition source: {source!r}")
        self.events.append(Event(day, source, item, count, tick=tick))
        self._credited_weight[item] = SOURCE_WEIGHTS[source]

    def lose(self, day, item, kind, count=1.0, tick=0):
        if kind not in LOSS_KINDS:
            raise ValueError(f"unknown loss kind: {kind!r}")
        self.events.append(Event(day, kind, item, count, tick=tick))

    def use(self, day, item, kind, count=1.0, tick=0):
        """Eating/cooking/planting. Logged for diagnostics; credit preserved."""
        if kind not in USE_KINDS:
            raise ValueError(f"unknown use kind: {kind!r}")
        self.events.append(Event(day, kind, item, count, tick=tick))

    def water(self, day, units, tick=0):
        self.events.append(Event(day, "water", units=units, tick=tick))

    def transform(self, day, inputs, outputs, tick=0):
        """Food crafted into other food: opening a can, cooking, butchering a
        carried rabbit. Nothing is acquired, so nothing new is credited --
        the inputs' credit MOVES to the outputs, so losing the opened can
        still revokes what the sealed can earned.

        inputs / outputs: iterables of (item, count).
        If the outputs hold more raw kcal than the inputs Tom carried, the
        surplus came from ingredients used straight out of a world container
        (B42 crafting reads nearby containers): that surplus IS acquired, and
        is credited as loot at 1.0. See ACQUISITION_SPEC 2c.
        """
        self.events.append(Event(day, "transform", tick=tick,
                                 inputs=tuple(inputs), outputs=tuple(outputs)))

    # -- scoring -----------------------------------------------------------
    def _settle(self) -> dict:
        """Replay events in order against per-item credited lots.

        A LOSS REVOKES ONLY CREDIT THAT WAS GRANTED (amendment 2026-11-26,
        ACQUISITION_SPEC decision 2a). The first live run lost one rotten can
        of milk that was already in the world -- never acquired, never
        credited -- and the old rule revoked it anyway, driving the rate to
        -1,216 kcal/day. You cannot lose credit you never had.

        Mechanics: each acquisition adds a lot (units, weight) for that item
        type. Uses and losses consume lots oldest-first. A loss revokes
        kcal x weight for the units it consumes -- so losing a farmed crop still
        costs 2.0x (no laundering) -- and anything beyond the outstanding lots
        is recorded as uncredited loss, scored zero, surfaced in the breakdown.

        Known limit: items of one type are fungible. Eating a pre-existing
        (uncredited) can consumes a credited lot, so a later loss of the
        credited can goes unrevoked. Bounded by the uncredited food Tom
        started near; the ledger cannot tell identical items apart.
        """
        lots: dict[str, list[list[float]]] = defaultdict(list)
        credited = revoked = uncredited_loss = craft_surplus = 0.0

        def consume(item: str, units: float) -> tuple[float, float]:
            """Remove up to `units` from the item's lots.

            Returns (sum of units x weight taken, units left uncovered)."""
            taken_weighted = 0.0
            q = lots[item]
            while units > 1e-9 and q:
                take = min(units, q[0][0])
                taken_weighted += take * q[0][1]
                q[0][0] -= take
                units -= take
                if q[0][0] <= 1e-9:
                    q.pop(0)
            return taken_weighted, units      # units left over = uncredited

        for e in self.events:
            if e.kind == "water":
                continue                          # no item; scored separately
            if e.kind == "transform":
                carried = 0.0                     # weighted kcal moving across
                in_raw = 0.0
                for item, n in e.inputs:
                    ki = self.table.kcal(item)
                    tw, _left = consume(item, n)
                    carried += ki * tw
                    in_raw += ki * n
                outs = [(o, n, self.table.kcal(o) * n) for o, n in e.outputs]
                out_raw = sum(r for _, _, r in outs)
                surplus = max(0.0, out_raw - in_raw)
                w_loot = SOURCE_WEIGHTS["looted"]
                credited += surplus * w_loot
                craft_surplus += surplus
                pool = carried + surplus * w_loot
                if out_raw > 0 and pool > 0:
                    for o, n, r in outs:
                        if r > 0 and n > 0:
                            share = pool * r / out_raw          # weighted kcal
                            lots[o].append([n, share / r])      # per-unit weight
                continue
            k = self.table.kcal(e.item)
            if e.kind in ACQUISITION_SOURCES:
                w = SOURCE_WEIGHTS[e.kind]
                lots[e.item].append([e.count, w])
                credited += k * e.count * w
            elif e.kind in USE_KINDS:
                consume(e.item, e.count)          # credit preserved; lot spent
            elif e.kind in LOSS_KINDS:
                taken_weighted, left = consume(e.item, e.count)
                revoked += k * taken_weighted
                uncredited_loss += k * left
        return {"credited": credited, "revoked": revoked,
                "uncredited_loss": uncredited_loss, "craft_surplus": craft_surplus}

    def kcal_credited(self) -> float:
        s = self._settle()
        return s["credited"] - s["revoked"]

    def water_credited(self) -> float:
        per_day = defaultdict(float)
        for e in self.events:
            if e.kind == "water":
                per_day[e.day] += e.units
        return sum(min(u, DAILY_WATER_CAP) * WATER_KCAL_EQUIV
                   for u in per_day.values())

    def rate(self, days_survived: float) -> float:
        d = max(1.0, float(days_survived))
        return (self.kcal_credited() + self.water_credited()) / d

    # -- diagnostics -------------------------------------------------------
    def breakdown(self, days_survived: float) -> dict:
        by_source = defaultdict(float)
        by_loss = defaultdict(float)
        for e in self.events:
            if e.kind in ACQUISITION_SOURCES:
                by_source[e.kind] += self.table.kcal(e.item) * e.count
            elif e.kind in LOSS_KINDS:
                by_loss[e.kind] += self.table.kcal(e.item) * e.count

        raw = sum(by_source.values())
        lost = sum(by_loss.values())
        s = self._settle()
        return {
            "rate": round(self.rate(days_survived), 2),
            "days_survived": days_survived,
            "kcal_credited": round(self.kcal_credited(), 1),
            "water_credited": round(self.water_credited(), 1),
            "kcal_raw_acquired": round(raw, 1),
            "kcal_lost": round(lost, 1),
            # lost = revoked (weighted, scored) + uncredited (never Tom's, scored 0)
            "kcal_revoked_weighted": round(s["revoked"], 1),
            "kcal_lost_uncredited": round(s["uncredited_loss"], 1),
            # crafted food beyond the carried ingredients (world-container inputs)
            "kcal_craft_surplus": round(s["craft_surplus"], 1),
            "transforms": sum(1 for e in self.events if e.kind == "transform"),
            "loss_fraction": round(lost / raw, 3) if raw else 0.0,
            "by_source_kcal": {k: round(v, 1) for k, v in sorted(by_source.items())},
            "by_loss_kcal": {k: round(v, 1) for k, v in sorted(by_loss.items())},
            "events": len(self.events),
            "fallback_items_used": dict(self.table.fallback_uses),
            "unknown_items_seen": dict(self.table.unknown_uses),
        }

    # -- the PLAN 4.3 success criterion ------------------------------------
    def reconcile(self, measured_kcal_delta: float, tol=0.05) -> dict:
        """Compare the ledger against an independently measured inventory delta.

        PLAN 4.3 requires agreement within 5 % over a 3-day run. A gap means
        events are being MISSED -- the failure mode that would quietly corrupt
        17.5 % of every score while looking perfectly healthy.

        Net here is raw acquisitions minus losses minus consumption, i.e. what
        should still be sitting in inventory.
        """
        net = 0.0
        for e in self.events:
            if e.kind == "water":
                continue
            if e.kind == "transform":
                net += sum(self.table.kcal(o) * n for o, n in e.outputs)
                net -= sum(self.table.kcal(i) * n for i, n in e.inputs)
                continue
            k = self.table.kcal(e.item) * e.count
            if e.kind in ACQUISITION_SOURCES:
                net += k
            elif e.kind in LOSS_KINDS or e.kind in USE_KINDS:
                net -= k
        denom = max(1.0, abs(measured_kcal_delta))
        err = abs(net - measured_kcal_delta) / denom
        return {
            "ledger_net_kcal": round(net, 1),
            "measured_kcal_delta": round(measured_kcal_delta, 1),
            "relative_error": round(err, 4),
            "tolerance": tol,
            "pass": err <= tol,
        }


def reconcile_rot(ledger: Ledger, day: int, inventory_snapshot: list[dict]) -> int:
    """Sweep for rot. MUST be called at least once per in-game day.

    inventory_snapshot: [{"item": "Base.X", "age_days": 4.2, "count": 1}, ...]
    covering every container Tom can reach -- not just what he is carrying.

    This is the mechanism that separates hoarding from honest play (see the
    exploit sweep in the spec). Rot is passive: an item can rot in a container
    that is never opened, so no event hook will ever fire for it.
    """
    revoked = 0
    for row in inventory_snapshot:
        item = row["item"]
        rec = ledger.table.items.get(item)
        if not rec or not rec.get("perishable"):
            continue
        limit = rec.get("days_rotten")
        if limit is None:
            continue
        if row.get("age_days", 0.0) >= float(limit):
            ledger.lose(day, item, "rotted", row.get("count", 1.0))
            revoked += 1
    return revoked
