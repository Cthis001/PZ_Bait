# `acquisition_rate` — specification

**Status:** decided 2026-09-26 · **Weight:** 0.50 × 0.35 = **17.5 % of the composite**
**Implements:** PLAN task 4.3 → `learning/metrics/acquisition.py`
**Parent:** `SCORING_TEMPLATE.md` term #2 `food_security_rate` (**FROZEN** — this spec
fills in a definition the frozen doc deliberately left as prose; it does not change any
weight)

---

## The formula

```
acquisition_rate = (kcal_credited + water_credited) / days_survived

kcal_credited  = Σ over acquisition events:  kcal(item) × source_weight
                 − Σ over LOSS events:       kcal(item) × source_weight

water_credited = Σ over days:  min(water_units_acquired_that_day, DAILY_WATER_CAP)
                               × WATER_KCAL_EQUIV
```

| constant | value | source |
|---|---|---|
| `source_weight` farmed / hunted / fished | **2.0** | decided |
| `source_weight` foraged | **1.5** | decided |
| `source_weight` looted / traded | **1.0** | decided |
| `DAILY_WATER_CAP` | **3 bottle-units/day** | ≈ actual need |
| `WATER_KCAL_EQUIV` | **250 kcal per unit** | see below |
| denominator | **days survived** | decided |

`WATER_KCAL_EQUIV` exists only to put two different quantities on one axis. 250 makes a
day's water (3 × 250 = 750) worth roughly a third of a day's food (~2000 kcal) — water is
essential but cheap to obtain, so it should not dominate. **Flagged as arbitrary; revisit
once baseline data exists.**

---

## The five decisions, and what each one prevents

### 1. Credit at **acquisition** — the moment it enters inventory from the world

The event is *going out and getting something*, which is the drive being measured.

### 2. Revoke on **LOSS**, never on **USE**

This is the decision that took two passes to get right.

| outcome | credit | why |
|---|---|---|
| eaten | **kept** | consumption is the point |
| cooked into a meal | **kept** | still his calories |
| planted as seed | **kept** | investment, not loss |
| rotted | **revoked** | hoarding perishables is a real mistake |
| dropped / destroyed / left behind | **revoked** | never actually secured |
| stolen or lost on death | **revoked** | not secured |

> **The trap that was avoided.** The first formulation was "credit survives only if still
> held at end of day." Traced against real play: loot beans 08:00 → eat them 19:00 →
> end-of-day check finds nothing held → **credit revoked for eating**. Optimal play would
> have become *loot food and never eat it* — reinstating the exact idling exploit this
> term was rewritten to kill, hidden inside an anti-hoarding rule. **Loss and use must be
> distinguished by event type, not by inventory presence.**

### 2a. AMENDMENT 2026-11-26 — a loss revokes only credit that was granted

Approved by the user after the first live ledger run. The run found one rotten
`CannedMilkOpen` (472 kcal) that was already in the world — never acquired, never
credited — and revoked it anyway, three times over (a separate ledger bug, also fixed).
Score: **−1,216 kcal/day** for a session in which nothing went wrong.

**Rule:** each acquisition opens a credited lot (units × source weight) for that item
type. Uses and losses consume lots oldest-first. A loss revokes the weighted kcal of the
lots it consumes — losing a farmed crop still costs 2.0× — and any units beyond the
outstanding lots score **zero**, reported as `kcal_lost_uncredited`.

- Exploit sweep unchanged (A 3264 · C 1550 · D 750): every loss it models is credited food.
- **Known limit:** items of one type are fungible. Eating a pre-existing can consumes a
  credited lot, so a later loss of the credited can goes unrevoked. Bounded by the
  uncredited food Tom starts near; the ledger cannot tell identical items apart.
- Ledger-side companion fixes: each rotten item is reported once per session (by item ID),
  and only water / tainted water counts as water (petrol and bleach did).

### 2b. LEDGER FIX 2026-11-27: storage is not use, death is a loss

No rule changed; the ledger was failing to apply decisions 1 and 2. The second
live run scored **2,091 kcal/day** for a session in which Tom looted a few snacks
and died. Rebuilt as the fixed ledger would log it, the session scores **50**.

| hole | what happened | fix |
|---|---|---|
| bags | only top-level inventory was diffed: crisps into a fanny pack = "eaten", back out = new loot | snapshot walks into every bag (depth 3); rot sweep and water do too |
| re-pickup | put down → picked up was eaten + re-looted, double credit each time | snapshot keyed by item ID; a known ID coming back is `returned`, and the parser cancels the pair |
| death | whole inventory vanished as "removed" = eaten, credit kept (exploit **E**); respawn kit logged as loot | `OnPlayerDeath` + `isDead()` poll emit `lost_on_death` from the last snapshot; `OnCreatePlayer` baselines silently; parser scores each **life** separately, days from world-age hours |

- **Unverified live:** whether MP keeps an item's ID when it moves between containers.
  If it does not, a re-pickup degrades to the old double credit (no worse than
  before). Every event now logs its IDs, so the next run answers this.
- Crafting transforms were a fourth double credit; see 2c.

### 2c. LEDGER FIX 2026-11-27: crafting moves credit, it never creates it

Opening a can is a B42 craft recipe (`recipes_cannedFood.txt`: `OpenBeans = TinnedBeans`)
run by `ISHandcraftAction`. Diffed naively, the sealed can was "eaten" and the open can
was fresh loot, and the food table gives both the same kcal (beans 170/170, milk 472/472).
**Every opened can was credited twice.**

**Rule:** during a craft (`ISHandcraftAction`, `ISCraftAction`, `ISAddItemInRecipe`), or
whenever an item keeps its ID but changes type, the ledger logs the inputs as `consumed`
and the outputs as `crafted`, sharing one `tick`. The scorer turns each tick into one
transform:

- The inputs' credited lots are used up and their **weighted credit moves to the outputs**.
  A farmed crop cooked into a dish still costs 2.0× if the dish rots.
- Outputs beyond the raw kcal of the carried inputs are **credited as loot at 1.0**. B42
  crafting draws ingredients straight from nearby containers, so opening a can sitting in
  a fridge does acquire it. Reported as `kcal_craft_surplus`.
- Inputs Tom carried but was never credited for (his starting kit) give the outputs no
  credit.
- Adding an ingredient to an existing dish has no new output, so its credit is spent like
  eating, which matches decision 2: cooked = kept.

**Found on the way:** 6 of the 8 timed-action names used for source labels did not
exist in B42 (`ISFishingAction`, `ISCutMeatAction`, `ISPickCropAction`...), so fish and
game would have scored as 1.0× loot. They are replaced with verified names (rod catch
`ISPickupFishAction`, nets, traps, carcass butchery, eggs, foraging), and a test now
checks every name against the install. Actions are now checked every tick instead of
every 2 s, so a short craft can't slip between checks.

- **Still unscored:** milking fills a bucket with milk *fluid*, which the ledger doesn't
  read as food.

### 3. Water is **capped at ~3 units/day**, surplus scores zero

Rivers and taps are infinite, so uncapped water credit is farmable by filling and
emptying a bottle. Capping at roughly real need keeps water meaningful (a day with no
water secured scores zero on that part) without making it a lever.

### 4. Source is **weighted 2.0 / 1.5 / 1.0**

Looting is finite and low-skill; farming, hunting and fishing are renewable and
skill-building. A 2× spread makes renewable acquisition clearly better without making
looting — correct early play — worthless.

### 5. Denominator is **days survived**

> **The second trap avoided.** "Per active hour excluding sleep" was the intuitive
> answer, but the denominator shrinks when Tom sleeps: the same 2000 kcal scores
> **111/h at 6 h sleep and 500/h at 20 h sleep — 4.5×** for doing less. Lying in bed
> becomes a scoring strategy. Days survived has no such gradient, and idle time is
> already penalised by producing nothing.

> **Amended 2026-09-26 after the user reported sleep is off in MP.** Verified:
> `SleepAllowed=false`, `SleepNeeded=false` in `itchy.ini`. **On this server the sleep
> exploit cannot occur at all** — active hours always equal wall-clock hours, so both
> denominators are equivalent up to a factor of 24. The decision is unchanged, but its
> justification is now "simpler and equivalent here," not "blocks an exploit."
> **If sleep is ever re-enabled the original exploit returns and this choice becomes
> load-bearing again.** See `docs/SLEEP_DISABLED_IMPACT.md`.

### 2d. LIVE CHECK 2026-11-27 (third session), and a water fix

The first live session on the fixed mod confirmed:
- **Multiplayer keeps item IDs.** An opened can and a glass were each set down and picked
  back up. Both came back with the same ID, so storage pairing works.
- **Can opening is detected as a craft.** CannedBolognese → CannedBologneseOpen came
  through as one `consumed`/`crafted` pair in a single tick (the open can gets a new ID).
- **Death and respawn both fire.** One `death` event, then `lost_on_death` for the whole
  inventory, including worn clothes, then `respawn` with life 2.

It also exposed a new bug: **water was counted again when a container came back.**
Water was tracked as one inventory-wide total, so a glass set down with 0.2 L read as
−0.2 and picking it back up read as +0.2, a new fill. Water is now tracked per container
ID, and the last level is remembered while the container is away. Containers present in
the inventory are netted together, so pouring one into another adds nothing. A container
never seen before counts from zero, so looting a full bottle still counts as acquiring
water. On that session this halves life 1's water, from 0.4 L to 0.2 L (100 → 50).

`Base.PowerBar` is a power strip (Electronics) in the game's item scripts, not food;
skipping it is correct.

### Clock context (affects nothing above, but sets the scale)

`DayLength = 3` → **1 in-game day = 1 real hour**. The rot sweep (once per in-game day)
and the diff loop (every 2 real seconds ≈ 0.8 in-game minutes) are both correctly sized
for this. **`DayLength` is scoring-relevant** — it changes how much real time Tom has per
in-game day while zombies move in real time — so it must be frozen alongside the
scoring template.

---

## Event taxonomy — what the instrumentation must capture

Each event is `(tick, type, item, kcal_or_units, source, delta)`.

| source tag | triggered by | weight |
|---|---|---|
| `farmed` | harvest from a plot Tom planted | 2.0 |
| `hunted` | butchering an animal Tom killed | 2.0 |
| `fished` | fishing action completes with a catch | 2.0 |
| `foraged` | foraging search yields food | 1.5 |
| `looted` | food taken from a world container | 1.0 |
| `traded` | received from another player | 1.0 |
| `water` | filling a container from a source | capped, separate |

Loss events: `rotted`, `dropped`, `destroyed`, `lost_on_death`.
Use events (credit-preserving, logged for diagnostics only): `eaten`, `cooked`, `planted`.

### Data available — verified in the 42.20.4 install

```
media/scripts/generated/items/food.txt
  Calories          on 597 items      <- the credit value
  HungerChange      on 606 items
  DaysFresh         on 497 items      <- rot tracking
  DaysTotallyRotten on 497 items
  ThirstChange      on 112 items
  FoodType          on 362 items
```

Example: `TinnedBeans { Calories = 170.0, Carbohydrates = 33.0, Lipids = 1.0, Proteins = 7.0 }`

**`Calories` is a real per-item field, not an estimate.** Nutrition is already modelled;
we read it rather than inventing a proxy.

⚠ **34 of 722 food items have `HungerChange` but no `Calories`** (measured, not
estimated — `tools/extract_food_table.py` reports it). A further 91 have neither and are
not food (animal heads, antibiotics, seeds).

**Fallback: `kcal ≈ |HungerChange| × 10.6`.** The conversion factor is measured from the
572 items carrying *both* fields — median ratio 10.6. **The spec's original guess of 1000
was wrong by ~100×**, because it assumed `HungerChange` was a 0–1 fraction; in B42 it is
not. Items with `hunger == 0` (cigarettes, chum, tobacco) are correctly credited **zero**
rather than being treated as food. Every fallback use is logged per item so a systematic
gap shows up in the run report.

---

## Success criteria (PLAN task 4.3)

> kcal and water units credited per acquisition event, reconciled against inventory
> deltas within **5 %** over a 3-day run; foraged/farmed/hunted/looted distinguished.

The reconciliation is the real test: **independently sum inventory kcal deltas and
compare to the event ledger.** A >5 % gap means events are being missed — which is
exactly the failure mode that would quietly corrupt 17.5 % of every score.

---

## Exploit sweep — run before implementation

Four degenerate strategies simulated against the formula (14-day runs):

| strategy | score | outcome |
|---|---|---|
| **A** honest (loot early → farm, eats normally) | **3264** | baseline |
| **B** hoarder (loots 5000/day, eats nothing, half rots) | **3250** | ⚠ near-tie |
| **C** water farmer (50 water units/day) | 1550 | **neutralised by the cap** |
| **D** dies day 4 after a big haul | 750 | **not rewarded** |
| **E** *same as D but without death-loss revocation* | 3750 | rule is load-bearing |

Three of four are cleanly closed. **The hoarder is not** — A beats B by 0.6 %, which is
noise, not a defence.

### What the near-tie reveals

The defence against hoarding is **not the source weight**. Sensitivity analysis:

| farm weight | honest | hoarder | margin |
|---|---|---|---|
| 2.0 | 2514 | 2500 | **+0.6 %** |
| 2.5 | 3014 | 2500 | +20.6 % |
| 3.0 | 3514 | 2500 | +40.6 % |

But raising the weight is a thumb on the scale. The real variable is **how much actually
rots**:

| rot fraction | hoarder | honest | margin |
|---|---|---|---|
| 50 % | 2500 | 2514 | +0.6 % |
| 70 % | 1500 | 2514 | **+67.6 %** |
| 90 % | 500 | 2514 | **+403 %** |

**The metric is only as good as its rot accounting.** A hoarder looting 5000 kcal/day
and eating ~2000 accumulates perishables faster than he can consume them; if rot is
tracked honestly he is punished automatically, with no thumb on the scale needed.

### Consequence — weakness #3 is promoted to a blocker

Rot happens **passively, in containers Tom never opens**. Event hooks alone will miss it.
A **periodic reconciliation sweep over all reachable containers** is therefore not a
nice-to-have: it is the mechanism that distinguishes hoarding from honest play, and
**17.5 % of the composite is only trustworthy if it works.**

Implementation requirement: sweep at least once per in-game day, revoke credit for
anything that crossed `DaysTotallyRotten`, and log the revoked total so a suspicious run
is visible.

**Source weights stay at 2.0 / 1.5 / 1.0** — the near-tie is a rot-accounting problem,
not a weighting problem, and inflating the weight would mask the real defect.

---

## Known weaknesses, recorded rather than hidden

1. **`WATER_KCAL_EQUIV = 250` is arbitrary.** It sets water's share of the term. Revisit
   with baseline data.
2. **Source weights are arbitrary.** 2.0/1.5/1.0 is a starting point, not a finding.
3. **Rot revocation needs a sweep.** Rot happens passively, so the ledger needs periodic
   reconciliation, not just event hooks — an item can rot in a container Tom never opens.
4. **Trading is weighted 1.0 but is not an acquisition skill.** If Tom ends up on a
   server with generous humans this could distort the metric. Watch it; consider 0.5.
5. **Nothing yet credits *preserved* food** (canned, dried, salted) even though
   preservation is the highest-skill food behaviour in B42. Candidate for a later term.
