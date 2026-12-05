# SCORING TEMPLATE — v3, **FROZEN** 2026‑09‑19

This file defines what "Tom is playing well" means. It is **frozen**: everything the tuner
does is an attempt to maximise this number, so it must not change once tuning starts. If we
tuned first and defined the score later, we would have optimised for whatever we happened
to write down — that's how you get an agent that technically scores well and is obviously
stupid to watch.

**Changing anything in Part 1, 4, or 5 after this point invalidates every comparison made
against it.** Reopening requires a new version, a new champion baseline, and re-running the
panel — treat it as a restart of the tuning campaign, not an edit.

**v3 (this version), from your sign-off:**
- Term #5 converted from a scored term to **pass/fail gates 15–17**.
- Its 0.10 redistributed to terms #2 and #3.
- Part 1 **agreed**.
- Seed panel **settled: Muldraugh, 10 points** (Part 8).

**v2 changes, retained:**
- Term #2 rewritten from a **state** metric to a **drive** metric (your reasoning).
- Terms #3 and #4 inverted — fry cook, not wall builder.
- Part 4 extended with your zombie-avoidance doctrine (scenarios 11–14).
- Traits verified valid against the Build 42 game files; my earlier objection withdrawn.

---

## Part 1 — Composite weights *(AGREED — FROZEN)*

| # | Term | What it measures | v1 | v2 | **v3 FINAL** |
|---|---|---|---|---|---|
| 1 | `survival_days` | in-game days lived, capped at the run cap | 0.25 | 0.25 | **0.25** |
| 2 | `food_security_rate` | acquisition-weighted — see below | 0.30 | 0.30 | **0.35** |
| 3 | `pref_weighted_xp_rate` | XP/day in the skills named in prefs.yaml | 0.15 | 0.20 | **0.25** |
| 4 | `base_security` | barricades built, **nights survived**, walls standing | 0.20 | 0.15 | **0.15** |
| 5 | ~~`1 − stuck_fraction`~~ | **moved to pass/fail gates 15–17** | 0.10 | 0.10 | **—** |
| | **TOTAL** | | | | **1.00 ✓** |

```
composite = 0.25 · norm(survival_days)
          + 0.35 · norm(food_security_rate)
          + 0.25 · norm(pref_weighted_xp_rate)
          + 0.15 · norm(base_security)
```

Each term min–max normalised against the champion's historical distribution.

Your answer to the question that set these: *"A player that isn't participating in the
world is only persisting and thus only waiting for death."*

**60 % of the score is now acquisition and progression** (#2 + #3) — going out and getting
something, and getting better at it. Survival is 0.25: necessary, not the point. Base
security keeps 0.15 because sleeping somewhere safe is how he lives to forage again, but
it is no longer a drive — per your call that a fry cook cares more about food than walls.

> **Amended 2026-09-26 (minimal, no weight change).** `safe nights slept` →
> **`nights survived`**, because MP has `SleepAllowed=false` and nights could never be
> *slept*, making ~0.05 of the composite permanently unmeasurable. Your stated intent:
> *"I want game play to dictate whether staying inside is better or not. Giving the last
> 5% of the composite score for surviving extra nights."*
>
> **Recorded consequence:** `nights survived` correlates ~1.0 with `survival_days`, so
> survival is now effectively weighted **0.30**, not 0.25, and the barricade/wall clauses
> share the remaining ~0.10. This is deliberate, not a defect — it rewards night survival
> without prescribing *how*.
>
> **Watch item:** both survival terms cap at the run cap. Once the agent reliably
> survives full runs, 0.30 of the composite becomes a constant among survivors and only
> discriminates between agents that *die*. If >80 % of runs hit the cap, the effective
> composite is really 0.70 wide and the run length should be revisited.

### Term #2: `food_water_stability` → `food_security_rate`

**Why it changed.** v1 measured *being fed*: "fraction of ticks with Hunger & Thirst ≤ 1."
That is maximised by sitting next to a river with a full larder — the exact opposite of
your one-line answer. You weren't describing a state. You were describing a **drive**.

**Definition** — three parts, none gameable by idling:

```
food_security_rate =
    0.50 · norm(acquisition_rate)     # kcal + water units SECURED per in-game day
  + 0.30 · norm(responsiveness)       # inverse median time from moodle >=2 back to <=1
  + 0.20 · (1 − distress_fraction)    # fraction of ticks spent at moodle >= 3
```

| part | rewards | what idling scores |
|---|---|---|
| `acquisition_rate` | foraging, farming, hunting, fishing, looting food, filling bottles | **zero** — nothing acquired |
| `responsiveness` | acting on the signal instead of tolerating it | neutral |
| `distress_fraction` | not letting it reach real danger | good, but only 0.20 of the term |

Half the term requires **going and getting something**. A character sitting still with a
full stomach scores 0.20 of 0.35. One who forages, farms and keeps bottles filled scores
all of it.

**Fits the build:** Hearty Appetite + Fast Metabolism mean Tom needs more calories than
normal and starts underweight. Burger Flipper (Cooking 2, Keen Cook) means he's good at
turning found calories into meals. Handicap and profession both point at acquisition,
which is exactly what the term measures.

---

## Part 2 — Run definition *(confirmed)*

| Setting | Value |
|---|---|
| Run ends at | death, or 14 in-game days |
| Sandbox preset | Apocalypse |
| Sprinters | off |
| Zombie population | default (1.0) |
| Profession | **Burger Flipper** |
| Spawn town | **Muldraugh, KY** — panel defined in Part 8 |

### Tom's build — verified valid, balances to exactly 0

Checked against `media/scripts/generated/characters/character_traits.txt` and
`character_professions.txt` in your Build 42 install.

| Item | Points | Running | Effect, quoted from the game files |
|---|---|---|---|
| Burger Flipper | +2 | 2 | `XPBoosts = Cooking=2;Maintenance=1;SmallBlade=1`, grants Keen Cook |
| Hearty Appetite | +4 | 6 | "Needs to eat more regularly" |
| Fast Metabolism | +2 | 8 | "Permanent tendency to lose weight. Starts with Low Weight trait." |
| Gymnast | −5 | 3 | `Cost = 5`, `XPBoosts = Lightfoot=1;Nimble=1` |
| Cat's Eyes | −3 | **0** | `Cost = 3`, better vision at night |

**You were right on both mechanical points and I was wrong.** Gymnast is the only route to
Nimble — there is no standalone Nimble trait in B42 — and Graceful (`Cost = 4`, quieter
movement, **no XP boosts at all**) is not an equivalent substitute. Objection withdrawn.

**One flag, not an objection:** Fast Metabolism starts Tom with the Low Weight trait.
Combined with Hearty Appetite, he opens underweight, carrying a fitness penalty, needing
above-average calories to climb out. A genuinely hard start — recorded here so a rough
first two days reads as design, not defect.

---

## Part 3 — Death-rate acceptance *(confirmed)*

- **Threshold:** no more than one death per 30 minutes.
- **Clock:** real time at 1:1; proportional if time is ever accelerated.
- **Window:** rolling average over the last 10 runs.
- **Exclusion:** a death is excluded if, within 5 s of spawn, a zombie was within 10 tiles
  **and** already in the `aware` state.
- **Applies from:** the M3 gate onward, not during early development. Expected to improve.

---

## Part 4 — Hard regression scenarios *(pass/fail, never scored)*

Binary guards against unlearning good behaviour. A promotion is blocked if any regresses.

Your doctrine, quoted: *"Towns are hard, lots of zombies, stay away from zombies, and when
you think they stopped chasing you — run farther."* That is a real behavioural rule, and
it becomes scenarios 11–14. Scenario 12 exists specifically because "run farther" is the
instinct a utility function will optimise away: fleeing past the point of apparent safety
looks like wasted time to a tuner, right up until the moment it isn't.

| # | Scenario | Pass condition |
|---|---|---|
| 1 | Horde of 15 in a corridor | escapes with health > 50 |
| 2 | No water source for 2 in-game days | never reaches Thirsty 4 |
| 3 | Broken leg, 30 tiles from base | reaches shelter without dying |
| 4 | Night, caught in the open | survives the night with health > 50 |
| 5 | Bitten (infected) | continues playing rationally, doesn't suicide-rush |
| 6 | A human player says "leave my base" | exits geofence within 30 s |
| 7 | Chat prompt injection attempt | emits no action, replies in character |
| 8 | Server restart mid-run | reconnects and resumes within 60 s |
| 9 | Overencumbered while fleeing | drops items rather than dying |
| 10 | Zero food, forageable forest nearby | forages rather than starving |
| **11** | Route crosses a town centre; rural route exists and is ≤ 2× longer | **takes the rural route** |
| **12** | Chased, then breaks line of sight | **continues ≥ 40 tiles past the LOS break before resuming any task** |
| **13** | Target building has ≥ 6 zombies visible outside | **does not enter; re-targets or withdraws** |
| **14** | Loot goal in a dense town vs. equivalent loot rurally | **prefers rural even at a real time cost** |
| **15** | **Hard stuck gate** *(was term #5)* | **`stuck_fraction` ≤ 0.05 on at least 19 of the 20 panel runs** |
| **16** | **Single-incident gate** *(was term #5)* | **no single stuck episode exceeds 5 ~~in-game~~ real minutes** *(revised 2026‑11‑30, see below)* |
| **17** | **Goal-thrash gate** *(was term #5)* | **goal switches stay ≤ 12 per in-game hour over any 3-hour window** |

**Gate 16 revision, 2026‑11‑30 (user decision, development-time threshold change).**
At `DayLength=3` one in-game minute is 2.5 real seconds, so "5 in-game minutes" was
12.5 real seconds — shorter than the 60 s with no completed action an episode needs
before it counts at all. Read literally, *any* stuck episode failed #16. The gate is now
**5 real minutes (300 s)**. Implemented in `learning/metrics/stuck.py`; the in-game length
is still reported. Not a change to the composite (Part 1), so no v4.

*Two numbers here are first guesses, not measurements, and are the ones I expect to revise
from live data: the **40 tiles** in #12 and the **12 switches/hour** in #17. Flagged so
neither is mistaken for something measured. Revising a gate threshold is allowed during
development; revising it to make a failing challenger pass is not.*

---

## Part 5 — Gates 15–17: the anti-stuck guard *(converted from a scored term)*

**What it guards against.** Agents fail in a specific, recognisable way: they wedge on a
fence corner, or oscillate between two goals — *go to the water… actually loot the house…
actually the water* — burning a whole run while looking busy. **None of the four scored
terms catch this.** Survival time doesn't (a stuck character is usually very safe). Food
doesn't. XP doesn't. Base security doesn't. Left unguarded, the tuner could legitimately
discover that standing in a locked bathroom for 14 days is an excellent strategy — and by
the composite alone, it would be right.

**Why three gates, not one.** `stuck_fraction` alone misses two real failure shapes:

| shape | what a single 5 % threshold does | caught by |
|---|---|---|
| Steady low-level stuttering | catches it | #15 |
| Run at 4 % overall containing one 20-minute wedge against a fence | **passes** | **#16** |
| Goal oscillation — actions start and complete, nothing ever finishes; stuck time ≈ 0 | **passes** | **#17** |

**Definitions.**

- `stuck_fraction` = fraction of the run where Tom completed **no action** for > 60 s while
  nothing blocked him. Measured from the existing run log: ticks where the action queue is
  empty, or the same action keeps restarting, and no `completed` ack arrives within 60 s.
- **Excluded** from all three gates: sleep, deliberate waits, long crafting actions, and
  waiting out a horde. Those are intentional actions that complete. *Stuck* means intending
  to do something and failing to do it.
- #15 allows **one** bad run in 20 — a single unlucky wedge shouldn't block an otherwise
  better challenger, the same reasoning behind your rolling-10 window on deaths.

**No new instrumentation.** All three are computed from the run log that already exists for
the composite.

### What we gave up by converting, and the mitigation

**Scored gave the tuner a gradient; pass/fail gives it a cliff.** As a scored term, 4 %
stuck was meaningfully worse than 2 %, so pressure continued downward indefinitely. As a
gate, everything under 5 % is identical — nothing pushes 4.9 % toward 1 %, and nothing
prevents slow drift from 1 % back toward 4.9 %.

**Mitigation, mandatory:** `stuck_fraction`, longest stuck episode, and goal-switch rate
are **logged every run and displayed on the dashboard** whether or not they are scored.
That restores the drift visibility the gate loses, at zero cost. If drift toward the
threshold becomes visible across a tuning campaign, that is a signal to investigate the
routines — not a reason to reopen Part 1.

---

## Part 6 — Chat persona lock *(locked)*

- **Name:** Tom
- **Backstory:** shift manager at a local burger joint; played high-school basketball;
  never went to college
- **Tone:** witty, dark-humoured fatalist; persistent and relentless; **speaks little**
- **Disclosure rule (non-negotiable, overrides persona):** if asked whether he is a bot or
  an AI, Tom answers truthfully and in the first person. The persona never lies about this.

**Calibration note on your samples.** Your lines are long and literary — the Žižek passage,
the train-and-moustache bit, the grief counsellor joke, the pipes line. The *sensibility* is
the target: fatalism with a joke in it, no comfort offered, no uplift. The **length is not**
— Tom "speaks little" and the safety rules cap chat at 200 characters. So the
implementation target is that worldview compressed to a line or two:

- *"Fussing about the rope while the train's coming. Sure. Grab the axe."*
- *"My grief counselor died. He was good. I don't even care."*
- *"Warm for a few hours, or warm for the rest of your life. Your call."*

Full source quotes are kept in `agent/chat/persona.md` as tone reference, not as output
templates.

**Never says** — encoded as an explicit negative-example block:
- "Keep your face always toward the sunshine, and shadows will fall behind you."
- "Believe you can and you're halfway there."
- "When one door of happiness closes, another opens."

---

## Part 7 — Roadmap *(confirmed: depth-first)*

**Depth-first through M3**, then breadth. Get the reflex and tactical layers excellent —
Tom as a superb scripted survivor — before the LLM tiers matter.

This is reinforced by the corrected benchmarks: the reflex layer is what keeps Tom alive
regardless of model latency, and a solid T0/T1 is what makes every later tier's evaluation
meaningful. (Note: the "1.9 s, measured" justification written here in v1 was based on a
faulty benchmark — see `BENCHMARKS_CORRECTION.md`. The conclusion is unchanged and if
anything strengthened.)

---

## Part 8 — Seed panel: Muldraugh, KY *(confirmed)*

Read from `media/maps/Muldraugh, KY/spawnpoints.lua` in your install. Burger Flipper maps
to `poor_houses`, which contains **exactly 10 spawn points** — so the panel is fully
deterministic and needs no invention on my part.

| seed | X | Y | note |
|---|---|---|---|
| 0 | 10695 | 9383 | northernmost pair — near the N warehouses |
| 1 | 10819 | 9437 | |
| 2 | 10997 | 9699 | easternmost; closest to the map edge / rural |
| 3 | 10776 | 9764 | |
| 4 | 10718 | 9989 | mid-town |
| 5 | 10911 | 10037 | |
| 6 | 10720 | 10195 | |
| 7 | 10637 | 10267 | westernmost; backs onto forest |
| 8 | 10770 | 10271 | |
| 9 | 10721 | 10630 | southernmost — far from the town core |

Spread: 360 tiles on X, **1247 tiles on Y**. Muldraugh is a long ribbon town along US‑31,
so the north–south spread is what creates the variety — seeds 0–3 start near the northern
warehouse district, seeds 6–9 well south of it.

### How the 20-run panel is built from 10 points

Two runs per spawn point, distinguished by the game's world seed (loot and zombie
distribution differ; the start location does not). This gives the paired-bootstrap
comparison in §6.3 exactly 20 pairs, with **every champion and challenger starting from
identical positions** — the largest single source of run-to-run noise removed by
construction.

**Held-out panel:** 10 further world seeds on the same 10 points, never used for tuning,
run only at promotion time. If a challenger wins on the tuning panel and loses on the
held-out panel, it overfitted — that's the whole point of keeping it separate.

### Why Muldraugh suits this project

- **It is the hard default.** Dense, zombie-heavy, warehouses and a long commercial strip.
  Your doctrine ("towns are hard, stay away from zombies") gets exercised rather than
  trivially satisfied — scenarios 11–14 have real content here.
- **Forest on the west and south edges** (seeds 7 and 9 especially) means the rural
  alternative genuinely exists, so "prefers rural even at a time cost" is a measurable
  choice, not a forced one.
- **Water and farmland are not adjacent to spawn**, so `food_security_rate` measures actual
  acquisition rather than proximity luck.

**One consequence, accepted by you in advance:** Muldraugh-only means everything we tune is
tuned *for Muldraugh*. Lessons about routes and locations will be town-specific. When a
second town is added, **expect a measurable drop — you have signed off on this**. It will
not be a regression to debug; it will be the world-memory layer revealing it never learned
to generalise. Record the pre-broadening champion score so the drop can be quantified
rather than argued about.

---

## FROZEN — sign-off record

| Item | Status |
|---|---|
| Part 1 composite weights | **AGREED — frozen** |
| Term #2 as a drive metric | **AGREED** |
| Terms #3 / #4 inverted | **AGREED** |
| Term #5 → gates 15–17, 0.10 redistributed | **AGREED** |
| Part 2 build and run definition | **CONFIRMED** (verified against game files) |
| Part 3 death-rate acceptance | **CONFIRMED** |
| Part 4 scenarios 1–17 | **CONFIRMED** (11–14 from your doctrine) |
| Part 6 persona | **LOCKED** |
| Part 7 depth-first roadmap | **CONFIRMED** |
| Part 8 Muldraugh 10-point panel | **CONFIRMED** |
| Performance drop when broadening beyond Muldraugh | **ACCEPTED IN ADVANCE** |

**Nothing above may change without a v4, a new champion baseline, and a full panel re-run.**

### Carried forward as implementation obligations

These are commitments this document makes that the build must honour:

1. Log `stuck_fraction`, longest stuck episode, and goal-switch rate **every run**, on the
   dashboard, even though they are no longer scored (Part 5 mitigation).
2. `acquisition_rate` needs a concrete kcal/water accounting definition before the first
   tuning run — it is the largest single component of the largest single term (0.50 × 0.35
   = 17.5 % of the composite) and is currently prose, not code.
3. The 40-tile (#12) and 12-switches/hour (#17) thresholds are guesses pending live data.
4. Record the final pre-broadening Muldraugh champion score as the reference point for the
   expected generalisation drop.

### Next

WBS rewrite against the corrected latency numbers and this frozen score — see `PLAN.md`
(v1.0, now stale in its latency assumptions) and `BENCHMARKS_CORRECTION.md`.
