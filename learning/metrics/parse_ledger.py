"""
Parse the in-game ledger (one JSON object per line) into acquisition.Ledger(s).

The Lua side deliberately does NOT decide whether an inventory decrease was a
use (eaten/cooked/planted -> credit preserved) or a loss (dropped/rotted ->
credit revoked). It cannot know: an item leaving the inventory looks identical
in both cases. Guessing in Lua would bake a wrong assumption into the raw
ledger, which is unrecoverable.

So Lua emits "removed" and classification happens HERE, where the rule is
explicit, testable, and changeable without a game session:

    rotted                      -> loss   (rot sweep, unambiguous)
    lost_on_death               -> loss   (death hook)
    removed, same ID returns    -> nothing: it was stored / put down, not used
    returned                    -> nothing: paired with its removal above
    removed + rotten            -> loss
    removed, edible             -> USE (eaten)  ... credit preserved
    removed, else               -> loss (dropped)
    consumed + crafted, same tick -> TRANSFORM: credit moves from inputs to outputs

The conservative direction matters. Misclassifying a use as a loss reintroduces
the eat-punishing bug the spec exists to prevent, so edible items default to
"eaten" unless the rot sweep already claimed them.

STORAGE IS NOT USE (2026-11-27). Before the ledger tracked item IDs, putting
crisps down and picking them back up scored as eating them and then looting
them again: double credit, repeatable. Lua now marks an item coming back as
"returned" and both halves carry IDs. A removal whose ID returns later is
cancelled. Ledgers written before this change have no IDs and parse exactly
as before.

CRAFTING IS NOT ACQUISITION (2026-11-27). Opening a can is a B42 craft
recipe: TinnedBeans leaves, OpenBeans arrives. Diffed naively that is
"eaten" + a fresh loot -- every can credited twice. Lua now tags a craft
tick's inputs "consumed" and outputs "crafted" with a shared "tick"; they
become one Ledger.transform() that carries credit across.

LIVES. A "death" line ends a life. parse_lives() scores each life on its own
ledger and its own days survived -- a run is one life. parse_ledger() keeps
the whole file in one ledger (deaths applied as losses) for old callers.
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from acquisition import Ledger, FoodTable, SOURCE_WEIGHTS  # noqa: E402

USE_DEFAULT = "eaten"
MARKERS = ("session_start", "session_end", "rot_sweep_done", "respawn")


def _read(path: str, stats: dict) -> list[dict]:
    out = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for raw in f:
            raw = raw.strip()
            if not raw:
                continue
            stats["lines"] += 1
            try:
                out.append(json.loads(raw))
            except json.JSONDecodeError:
                stats["bad_lines"] += 1
    return out


def _storage_pairs(events: list[dict]) -> tuple[dict[int, int], set[int]]:
    """Find removals that were really storage.

    Walk backwards: a "returned" ID is pending; the nearest earlier "removed"
    carrying that ID is its partner. An ID cannot leave twice without coming
    back in between, so nearest-earlier pairing is exact.

    Returns ({event index -> units of that removal that came back},
             {indices of "returned" events that found a partner}).
    """
    pending: dict[str, int] = {}      # id -> index of the "returned" event
    cancelled: dict[int, int] = {}
    matched: set[int] = set()
    for i in range(len(events) - 1, -1, -1):
        e = events[i]
        k = e.get("kind")
        ids = [str(x) for x in e.get("ids") or []]
        if k == "returned":
            for x in ids:
                pending[x] = i
        elif k == "removed":
            n = 0
            for x in ids:
                if x in pending:
                    matched.add(pending.pop(x))
                    n += 1
            if n:
                cancelled[i] = n
        elif k == "death":
            pending.clear()            # Lua forgets IDs at death; so do we
    return cancelled, matched


def _craft_groups(events: list[dict]) -> dict[int, dict]:
    """Group "consumed"/"crafted" lines by (session, tick).

    Returns {index of the group's first line -> {"in": [...], "out": [...],
    "members": set(indices)}}. Ticks restart each game session, hence the
    session counter in the key.
    """
    groups: dict[tuple, dict] = {}
    session = 0
    for i, e in enumerate(events):
        k = e.get("kind")
        if k == "session_start":
            session += 1
        elif k in ("consumed", "crafted"):
            key = (session, e.get("tick"))
            g = groups.setdefault(key, {"first": i, "in": [], "out": [],
                                        "members": set()})
            side = "in" if k == "consumed" else "out"
            g[side].append((e.get("item", ""), float(e.get("count", 1))))
            g["members"].add(i)
    return {g["first"]: g for g in groups.values()}


def _new_stats() -> dict:
    return {
        "lines": 0, "bad_lines": 0, "acquisitions": 0, "removals_as_use": 0,
        "removals_as_loss": 0, "removals_were_storage": 0, "returns_unmatched": 0,
        "rot_events": 0, "death_losses": 0, "water_events": 0, "transforms": 0,
        "non_food_skipped": 0, "sources": {},
    }


def _parse(path: str, table: FoodTable | None, split_lives: bool) -> list[dict]:
    table = table or FoodTable()
    file_stats = _new_stats()
    events = _read(path, file_stats)
    cancelled, matched = _storage_pairs(events)
    crafts = _craft_groups(events)

    lives: list[dict] = []

    def new_life():
        lives.append({"life": len(lives) + 1, "ledger": Ledger(table=table),
                      "stats": _new_stats(), "h_first": None, "h_last": None})

    new_life()
    lives[0]["stats"]["lines"] = file_stats["lines"]
    lives[0]["stats"]["bad_lines"] = file_stats["bad_lines"]
    # Items the rot sweep flagged, so a later "removed" for the same item is
    # not double-counted as a separate loss.
    rotted_recently: set[str] = set()

    for i, e in enumerate(events):
        kind = e.get("kind", "")
        if kind == "death":
            ended = lives[-1]
            ended["died"] = True
            if "h" in e:                       # the moment of death ends this life
                ended["h_last"] = float(e["h"])
                if ended["h_first"] is None:
                    ended["h_first"] = ended["h_last"]
            if split_lives:
                new_life()
            rotted_recently.clear()
            continue

        cur = lives[-1]
        led, stats = cur["ledger"], cur["stats"]
        item = e.get("item", "")
        count = float(e.get("count", 1))
        day = int(e.get("day", 0))
        if "h" in e:
            h = float(e["h"])
            if cur["h_first"] is None:
                cur["h_first"] = h
            cur["h_last"] = h

        if kind in MARKERS:
            continue

        if kind == "water":
            led.water(day, count)
            stats["water_events"] += 1
            continue

        if kind in ("consumed", "crafted"):
            g = crafts.get(i)
            if g is None:
                continue                      # a later member of a group
            def food(side):
                return [(it, n) for it, n in g[side] if led.table.kcal(it) > 0]
            ins, outs = food("in"), food("out")
            if ins or outs:
                led.transform(day, ins, outs)
                stats["transforms"] += 1
            continue

        if kind == "returned":
            if i not in matched:
                stats["returns_unmatched"] += 1
            continue

        # Skip anything with no nutritional value: we are scoring food
        # acquisition, not inventory churn.
        if item and led.table.kcal(item) <= 0:
            stats["non_food_skipped"] += 1
            continue

        if kind in SOURCE_WEIGHTS:
            led.acquire(day, item, kind, count)
            stats["acquisitions"] += 1
            stats["sources"][kind] = stats["sources"].get(kind, 0) + 1
        elif kind == "rotted":
            led.lose(day, item, "rotted", count)
            rotted_recently.add(item)
            stats["rot_events"] += 1
        elif kind == "lost_on_death":
            # emitted right after "death"; belongs to the life that died
            target = lives[-2] if split_lives and len(lives) > 1 else cur
            target["ledger"].lose(day, item, "lost_on_death", count)
            target["stats"]["death_losses"] += 1
        elif kind == "removed":
            back = cancelled.get(i, 0)
            if back:
                stats["removals_were_storage"] += 1
                count -= back
                if count <= 1e-9:
                    continue
            if item in rotted_recently:
                rotted_recently.discard(item)
                continue  # already revoked by the sweep
            rec = led.table.items.get(item) or {}
            edible = (rec.get("kcal") or 0) > 0 or (rec.get("hunger") or 0) < 0
            if edible:
                led.use(day, item, USE_DEFAULT, count)
                stats["removals_as_use"] += 1
            else:
                led.lose(day, item, "dropped", count)
                stats["removals_as_loss"] += 1

    for lf in lives:
        a, b = lf["h_first"], lf["h_last"]
        lf["days_survived"] = (b - a) / 24.0 if a is not None else None
        lf.setdefault("died", False)
    return lives


def parse_ledger(path: str, table: FoodTable | None = None) -> tuple[Ledger, dict]:
    """Whole file as ONE ledger (deaths applied as losses, lives not split)."""
    lf = _parse(path, table, split_lives=False)[0]
    return lf["ledger"], lf["stats"]


def parse_lives(path: str, table: FoodTable | None = None) -> list[dict]:
    """One entry per life: {life, ledger, stats, days_survived, died}.

    days_survived comes from the "h" (world-age hours) field; None for
    ledgers written before it existed.
    """
    return _parse(path, table, split_lives=True)


def main(argv):
    if len(argv) < 2:
        print("usage: parse_ledger.py <acquisition_ledger.txt> [days_survived]")
        return 2
    path = argv[1]
    if not os.path.exists(path):
        print(f"NOT FOUND: {path}")
        return 2
    forced_days = float(argv[2]) if len(argv) > 2 else None

    for lf in parse_lives(path):
        led = lf["ledger"]
        days = forced_days or lf["days_survived"]
        if days is None:
            days = max(1, max((e.day for e in led.events), default=0) + 1)
        print(f"=== life {lf['life']}  days_survived {days:.2f}"
              f"{'  (DIED)' if lf['died'] else ''} ===")
        for k, v in lf["stats"].items():
            print(f"  {k:22} {v}")
        print("  --- acquisition_rate ---")
        for k, v in led.breakdown(days).items():
            print(f"  {k:22} {v}")
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
