# Sleep disabled in MP — impact analysis

**Trigger:** user reported *"in multiplayer sleep is turned off."*
**Verified in `~/Zomboid/Server/itchy.ini` and `itchy_SandboxVars.lua`:**

```
SleepAllowed = false      (itchy.ini:197)
SleepNeeded  = false      (itchy.ini:200)
DayLength    = 3          (SandboxVars:53)  -> "1 Hour" real time per in-game day
```

`DayLength` decoded from `Sandbox.json:27-37`: option3 = 1 hour.

---

## Verdict by area

| area | impact | action |
|---|---|---|
| Rot-sweep cadence | **none** — 1 in-game day = 60 real min, sweep timing is fine | none |
| Acquisition diff loop | **none** — 2 real sec = 0.8 in-game min, far below any rot clock | none |
| `acquisition_rate` denominator | **decision unchanged, reasoning invalidated** | doc fix |
| Tom's trait build | **none** — no sleep traits in his build | none |
| Fatigue stat | **unresolved, needs a session** | verify |
| `base_security` (frozen) | ⚠ **contains an unmeasurable clause** | **your call** |
| Tuning-campaign wall clock | ⚠ **potentially infeasible** | **your call** |

---

## 1. The denominator decision survives — but not for the recorded reason

Spec decision 5 chose **days survived** over *active hours excluding sleep*, because
the sleep-excluding version shrank the denominator when Tom rested, making
"lie in bed" a scoring strategy (4.5× for doing less).

**With `SleepAllowed=false` that exploit cannot exist.** There is no sleep; active
hours always equal wall-clock hours, so the two denominators differ only by a constant
factor of 24.

The decision stands. The *justification* changes from "blocks an exploit" to "simpler,
and equivalent here." Recorded so a future reader doesn't re-derive a defence against
an impossible attack — and so that **if sleep is ever re-enabled, the original exploit
returns and days-survived is then load-bearing.**

## 2. Fatigue — needs one in-game check

Only **three traits** are disabled when sleep is off
(`CharacterCreationProfession.lua:890`): `INSOMNIAC`, `NEEDS_LESS_SLEEP`,
`NEEDS_MORE_SLEEP`. **Nothing found disables the fatigue stat itself.**

Tom's `state.json` already emits `stats.fatigue`. If fatigue climbs monotonically with
no way to clear it:

- the planner may chase an emergency it can never resolve
- any future metric keyed on a fatigue moodle would be permanently pinned

**To verify:** start the acquisition ledger, play ~30 real minutes (half an in-game day),
and watch `stats.fatigue` in `~/Zomboid/Lua/zombie/state.json`. If it rises and never
falls, the planner needs an explicit "fatigue is unactionable on this server" rule.

## 3. ⚠ The frozen scoring template has an unmeasurable clause

```
SCORING_TEMPLATE.md:34  (FROZEN)
| 4 | base_security | barricades built, SAFE NIGHTS SLEPT, walls standing | 0.15 |
```

**"Safe nights slept" cannot happen.** If it is roughly a third of `base_security`,
about **0.05 of the composite** would score a constant zero for champion *and*
challenger — 5 % of the signal spent on a term that can never discriminate.

The template is **FROZEN**, and the freeze exists for a good reason. But a frozen
metric that cannot be evaluated is worse than an amended one, and this is a defect in
the spec rather than a change of mind.

**Recommended:** replace the clause with **"safe nights *survived indoors*"** — same
intent (sleeping somewhere safe is how he lives to forage again), measurable without
sleep, and it preserves the weight so nothing else shifts. Minimal edit, no
redistribution.

## 4. ⚠ Wall-clock cost of the tuning campaign

At `DayLength = 1 hour`, one in-game day costs one real hour:

| run length | per run | 20-run panel | champion + challenger |
|---|---|---|---|
| 7 in-game days | 7 h | 5.8 days | **11.7 days per iteration** |
| 14 in-game days | 14 h | 11.7 days | **23.3 days per iteration** |

**CMA-ES over ~25 weights needs many iterations.** At 23 days each, the campaign as
planned is not feasible.

| DayLength | per tuning iteration (14-day runs) |
|---|---|
| option1 — 15 min | 5.8 days |
| option2 — 30 min | 11.7 days |
| **option3 — 1 hour (current)** | **23.3 days** |

**But shortening the day is not a speed-up — it is a different game.** Food rot and
crop growth run on the in-game clock while zombies move in real time, so a 15-minute
day gives Tom 4× less real time to accomplish anything per in-game day. Any baseline
measured at 60 min would be invalid at 15 min.

**Therefore `DayLength` is a scoring-relevant parameter and must be frozen alongside
the scoring template, chosen *before* the first tuning run.**

Options, in preference order:

1. **Shorten the run, not the day.** 7 in-game days at 1 h = 11.7 days/iteration.
   Muldraugh spawn panels mostly differentiate in the first week anyway.
2. **Reduce the panel.** 10 runs instead of 20 halves the cost but widens the
   confidence interval — directly weakens the `p < 0.05` promotion gate.
3. **Accept 15-minute days** and re-baseline everything, knowing it is a different
   difficulty curve.
4. **Parallel instances.** The machine has 14 cores / 40 GB; PZ is single-core bound
   (V12), so 3–4 concurrent servers are plausible. **Highest leverage, and it does not
   distort the game** — but it needs the separate-install work already planned, and
   each instance costs ~5 GB RAM.

---

## Nothing to change in code today

The acquisition instrumentation is unaffected: its clocks are already correct at this
day length, and no part of it assumes sleep. Items 3 and 4 are decisions for you, not
defects to patch.
