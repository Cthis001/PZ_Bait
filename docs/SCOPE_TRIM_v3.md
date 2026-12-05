# The trim — v3.0 scope

**Decided:** 2026-09-26 · *"okay, lets trim it all back"*

Supersedes the scope in `PLAN.md` v2.0 (40 tasks) and the tuning parameters in task 4.6.
Nothing here changes the **frozen** `SCORING_TEMPLATE.md` weights.

---

## Finding first: the "~25 weights" never existed

`PLAN.md:129` and task 4.6 both say *"CMA-ES over ~25 weights"*. Grepping the whole
document for weight names returns **exactly one** (`w_player`). The number was an
estimate that hardened into a spec.

Where it actually came from: `goal.schema.json` has a **20-goal enum**, and roughly one
utility weight per goal ≈ 20–25. So the real question was never "which weights to cut"
but **"which goals does Tom need?"**

---

## The goal cut: 20 → 9

Every cut is forced by a fact already verified, not by taste.

| cut | reason |
|---|---|
| `sleep` | **`SleepAllowed=false`.** Impossible on this server. |
| `repair_vehicle` | Vehicles are an entire subsystem. **Scored by nothing.** |
| `siphon_fuel` | Same. |
| `chop_wood` | NV2's P5 probe skipped for lack of an axe. Feeds only the 0.15 term. |
| `plant_crop`, `water_crops`, `harvest_crops` | **Sub-steps, not goals.** Collapsed into one `farm` goal that owns its own sequence. |
| `fortify_base` | 0.15 term, and barricading is now the *smallest* part of `base_security`. |
| `secure_shelter` | Overlaps `fortify_base` and `nights survived`. |
| `travel_to` | Not a goal — it is how every other goal moves. |
| `idle` | Not a goal — it is the absence of one. |
| `follow_player` | Social. Scored by nothing in the composite. |

### The surviving 9

```
loot_building   find_water    find_food
forage          farm          craft_item
flee_area       fight_zombies heal_self
```

**Every one maps to a scored term** — verified, nothing orphaned:

| goal | earns |
|---|---|
| `loot_building` | food 0.35 (looted 1.0×) + xp 0.25 |
| `find_water` | food 0.35 (water, capped at 3/day) |
| `find_food` | food 0.35 |
| `forage` | food 0.35 (**1.5×**) + xp 0.25 PlantScavenging |
| `farm` | food 0.35 (**2.0×**) + xp 0.25 Farming |
| `craft_item` | xp 0.25 (Cooking — Tom's preference) + food via cooking |
| `flee_area` | survival 0.30 |
| `fight_zombies` | survival 0.30, and risk to it |
| `heal_self` | survival 0.30 |

> **The test for any future goal: name the term it scores.** If nothing, it does not
> belong in the enum — it belongs in a behaviour tree underneath one that does.

---

## The campaign: 20.8 years → 2.3 months

| parameter | was | now | why |
|---|---|---|---|
| weights | ~25 | **9** | one per surviving goal |
| population | 13 | **10** | `4 + ⌊3·ln(9)⌋` |
| generations | 50 | **25** | 250 evaluations is ample for 9 params; 50 was arbitrary |
| tuning panel | 20 | **4** | full 20 + held-out at promotion only |
| run length | 14 days | **5 days** | long enough to reach farming, short enough to afford |
| parallel | 1 | **3** | P-cores only |

```
10 pop x 4 panel x 25 gens = 1,000 runs x 5 h = 5,000 run-hours
/ 3 parallel = 69 days = 2.3 months
```

**36× faster than the original spec**, and inside the *"this can take a few months"*
budget.

### What the trim costs

**A 4-run tuning panel is noisy.** Only sizeable improvements will surface; marginal
ones drown. That is an accepted trade, mitigated by the two-tier design already in the
plan: **tuning finds the neighbourhood, promotion proves it** on the full 20-run panel
plus held-out seeds, with the paired bootstrap at p < 0.05.

**25 generations finds a good local optimum, not a global one.** For 9 parameters with
a noisy objective, that is the honest ceiling anyway.

---

## Frozen alongside the scoring template

These are scoring-relevant: changing any of them mid-campaign invalidates every earlier
comparison.

```
DayLength    = 3          (1 in-game day = 1 real hour)
run length   = 5 in-game days
parallelism  = 3 instances, P-cores only
tuning panel = 4 runs   |   promotion panel = 20 runs + 10 held-out seeds
goal enum    = the 9 above
```

---

## Two things to verify before trusting any parallel result

1. **Core pinning.** The 12900H is hybrid (6 P + 8 E). PZ is single-core bound (V12), so
   an E-core run is slower than a P-core run and the two are **not comparable** — the
   same reason the gate rejects mixed CPU/GPU comparisons. All instances pin to P-cores.
2. **GPU contention.** Three agents share one 3070 Ti. T2 is 0.58 s for `qwen3:1.7b`
   alone; serialised, three calls could breach the T2 deadline the campaign is measuring.
   **Run one weight-set at 1× and at 3× and confirm the scores agree** before trusting
   any parallel batch. If they diverge, drop to 2×.

---

## Task list: 40 → what actually matters

Deferred, not deleted — each was cut because nothing in the composite scores it:

- **2.5, 2.6, 3.7** vehicle-related work
- **3.8, 5.1, 5.2, 5.4** social/multiplayer beyond what NV3 already proved
- **4.5** skill library (needs ≥30 attempts per alternative — no budget at 1,000 total runs)
- **3.5d, 3.5e** planner refinements that only matter once T3 is load-bearing

**The critical path is unchanged and now shorter:**

```
1.1 -> 1.3(done) -> 2.1 -> 2.4 -> 2.7 -> 3.3 -> 3.4 -> 4.3(done) -> 4.6 -> 4.7
```

`4.5` dropping out removes a dependency from 4.4, and Phase 0 is already closed.
