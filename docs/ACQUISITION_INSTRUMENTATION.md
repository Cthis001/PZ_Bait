# Acquisition instrumentation — design note

**Built:** 2026-09-26 · **Feeds:** `learning/metrics/acquisition.py` (17.5 % of composite)
**Mod:** `mods/ZombieAcq` · **Parser:** `learning/metrics/parse_ledger.py`

---

## The problem the design had to solve

I enumerated **every event in the 42.20.4 Lua tree — 167 of them.** There is
**no generic "item acquired" event.** What actually exists:

| event | covers | usable? |
|---|---|---|
| `OnItemFound(character, itemType, distance)` | **foraging only** | yes — verified at `forageSystem.lua:2166` |
| `OnMakeItem` | crafting | **commented out in vanilla** (`XpUpdate.lua:389`) |
| `OnContainerUpdate(container)` | container touched | fires constantly, carries no delta |
| `OnProcessAction` | 2 registered actions (`addOrDropItem`, `build`) | not a general hook |

**Looting, fishing, butchering and harvesting have no event at all.**

The obvious fix — monkey-patching `ISGrabItemAction:perform` and friends — is brittle
across patches, and fails in the worst possible way: when TIS refactors, the wrapper
silently stops firing and **17.5 % of the score quietly reads zero** with no error.

---

## The inversion

> **Inventory diffing is ground truth. Events are only attribution.**

```
WHAT was acquired  <- diff of inventory contents      (cannot be missed)
HOW  it was acquired <- short-lived context flag set by the hooks that exist
```

A missed event now costs a **source label**, not an acquisition. Unlabelled gains
degrade to `looted` (weight 1.0, the conservative floor) instead of vanishing.
**The metric degrades gracefully rather than silently reading zero.**

This also makes `reconcile()` a genuine test: the ledger's event sum is compared
against an independently measured inventory delta. Had events been the ground truth,
reconciliation would have been a tautology.

### Attribution sources

| source | detected by | weight |
|---|---|---|
| `foraged` | `Events.OnItemFound` — the one real acquisition event | 1.5 |
| `fished` / `hunted` / `farmed` | polling the running timed action's `.Type` (read-only, no patching) | 2.0 |
| `looted` | **default** when no context is active | 1.0 |

Context expires after 8 s so a stale label can't bleed into an unrelated pickup.

---

## Classification happens in Python, not Lua

An item leaving the inventory looks **identical** whether it was eaten, dropped,
cooked, or planted. Lua cannot know, so it emits a neutral `removed` event and
`parse_ledger.py` applies the rule:

```
rotted           -> loss   (rot sweep, unambiguous)
removed + rotten -> loss
removed, edible  -> USE (eaten)     credit preserved
removed, else    -> loss (dropped)
```

Guessing in Lua would bake a wrong assumption into the **raw** ledger, which is
unrecoverable. In Python the rule is explicit, testable, and changeable without
another game session.

The default leans toward `eaten` deliberately: misclassifying a use as a loss
reintroduces the **eat-punishing bug** the spec exists to prevent.

---

## Rot sweep

`item:isRotten()` is the game's own flag (`CFarming_Interact.lua:7`) — no age
arithmetic needed. The sweep runs **once per in-game day** over the player's inventory
**plus every container within 6 tiles**, because a hoard is normally *stored*, not
carried. Sweeping only the player would miss the entire behaviour the metric is meant
to catch.

---

## Bug found by the pipeline test

`tools/test_acq_pipeline.py` executes the **real** `ZBAcq_Ledger.lua` against a stubbed
PZ API, captures its JSONL, and pushes it through the real parser. It caught:

**Container double-counting.** A 13×13 square scan can return the *same* container
object many times — one object spanning tiles, or overlapping geometry — and every
duplicate re-counted its rotten contents. Fixed with identity dedup (`seenCont`).
**Over-counting rot silently deflates the score**, which in a tuning campaign looks
like the agent playing badly rather than a measurement fault.

It also caught a **wrong assertion of mine**: I asserted the sweep should find 2 rotten
apples when the player was *also* holding 2, so 4 was correct. Fixed the test to empty
the player's hands first, and added the complementary case (carried rot is caught too).
Worth recording — the harness is only useful if its failures are trustworthy.

---

## Status

```
18/18 pipeline tests pass   (tools/test_acq_pipeline.py)
22/22 metric tests pass     (learning/metrics/test_acquisition.py)
 8/8  Lua files parse       (tools/luacheck.py)
installed + diff-verified   ~/Zomboid/mods/ZombieAcq
```

**Not yet validated in-game.** The PLAN 4.3 success criterion — ledger vs inventory
delta within 5 % over a 3-day run — requires a real session. Everything up to that
point is verified.

### Known gaps

1. **Water detection uses `getFluidContainer():getAmount()`** — plausible from the API
   scan but **not verified against a real bottle**. First run must confirm water events
   actually fire.
2. **The 6-tile sweep radius is a guess.** A base larger than that will have hoards
   outside it, under-counting rot — the metric's main defence.
3. **Equipping an item into a worn bag** may read as a removal. Should classify as a
   use; needs a real session to confirm it does.
