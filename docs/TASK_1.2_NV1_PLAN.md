# Task 1.2 / NV1 — Perception write throughput: test plan

**The question:** can a client Lua mod serialise game state to disk at **4 Hz** without
hitching the render thread?

**Why it can force a redesign:** `state.json` at 4 Hz is the *entire* perception channel in
`PLAN.md`. If the write stalls the frame, the agent is unplayable — not slow, unplayable,
because PZ is single-core bound (V12) and a blocked main thread is a visible stutter. NV2
proved we can *act*; NV1 decides whether we can *see*.

**Status:** plan only. No code written yet — deliberately, see "Why plan first" below.

---

## What the game actually gives us (verified, not assumed)

| Capability | Finding | Consequence for the design |
|---|---|---|
| Timers | `getTimestampMs()` and `getTimeInMillis()` both exist and are used by vanilla (`ISChat.lua:469`, `UnitTestsTimedActionsPanel.lua:105`) | Millisecond resolution only. **A single 4 Hz write may be under 1 ms and therefore unmeasurable directly** — must measure in batches |
| Render-thread hook | **`Events.OnRenderTick` exists** (`JoyPadSetup.lua:1262`, `ISRemoveItemTool.lua:74`) | This is the thread a hitch actually shows up on. Frame-gap sampling goes here, *not* on `OnTick` |
| Writer API | `getFileWriter(name, createDirs, append)`, methods `:write()` and `:close()` **only** | **No `:flush()`.** Durability is tied to `close()`, so we cannot hold one writer open and flush per frame — every sample must open/write/close |
| JSON encoder | **None in PZ Lua.** Zero hits for `json.encode`/`toJSON` tree-wide | Serialisation is hand-rolled string building. That cost is *ours*, not the engine's, and must be measured separately from I/O |
| `table.concat` | Present and used by vanilla (`ModSelectorModel.lua:354`) | Use it. Repeated `..` in a loop is O(n²) in Lua and would pollute the measurement with our own bug |

### The two consequences that shape the whole test

1. **Serialisation and I/O must be timed separately.** They have different fixes: a slow
   encoder means change the format; slow I/O means change the frequency or the channel.
   Measuring only the total tells us which knob to turn — nothing.
2. **1 ms timer resolution is coarser than the thing being measured.** A single write may
   be 0.3 ms. So: accumulate over N writes and divide, and separately watch *frame gaps*
   for the spike that a mean would hide.

---

## What "pass" means

The success criterion from `PLAN.md` task 1.2, made precise:

| # | Criterion | Threshold | Why this number |
|---|---|---|---|
| 1 | Mean added frame time | **< 1 ms** | At 60 fps the budget is 16.7 ms; 1 ms is ~6 % |
| 2 | **p99 frame gap** | **no gap > 50 ms** over a 30-min run | A 50 ms gap is a visible stutter. **This is the real gate** |
| 3 | Sustained rate | **4 Hz held for 30 min** | 7,200 writes, the actual operating condition |
| 4 | Payload | **≤ 12 KB p99** | The `state.json` size budget already in the plan |
| 5 | Frame-gap distribution vs baseline | **p99 within +10 % of mod-off** | Catches a regression the mean hides |

**Criterion 2 is the one that matters.** A good mean with occasional 80 ms spikes is a
failure; players feel the spike, not the average.

---

## Method

### Phase A — baseline with the mod idle (the control)

Sample frame gaps on `OnRenderTick` for 5 minutes with serialisation **off**. Without this
we cannot attribute anything: PZ stutters on its own during chunk loads, and blaming our
writes for the engine's hitches would be the same class of error as run #1's false REVERT.

### Phase B — decompose the cost

Four modes, each 5 minutes, one variable changed at a time:

| Mode | Serialise? | Write? | Isolates |
|---|---|---|---|
| `off` | no | no | baseline (Phase A) |
| `build` | yes | **no** | **serialisation cost alone** |
| `write-tiny` | 40-byte payload | yes | **I/O call overhead alone** |
| `full` | yes | yes | the real thing |

`build` minus `off` = our encoder. `write-tiny` minus `off` = the engine's I/O. `full`
should ≈ the sum; if it does not, something non-obvious is happening and that is itself a
finding.

### Phase C — frequency and format sweep

Only if `full` fails. Rates **1, 2, 4, 8 Hz**; formats **JSON vs compact CSV line**.
Produces the fallback answer rather than a bare "it doesn't work": *what rate is safe, and
does a cheaper format buy enough*.

### Phase D — 30-minute soak at the chosen setting

Full duration, real gameplay (walking, looting, combat — not standing still). Reports the
frame-gap histogram, not just the mean. **Standing still in an empty room would pass a test
the agent would fail in play.**

---

## Instrumentation

- **Frame gaps** sampled on `OnRenderTick`, bucketed into a histogram
  (`<8, 8-16, 16-33, 33-50, 50-100, >100 ms`) so the tail is visible without logging
  every frame.
- **Batched timing**: accumulate `getTimestampMs()` deltas over 100 writes, report the
  mean, and track the single worst write separately.
- **Payload size** in bytes per write: min / mean / p99.
- **Results written on demand only** — the results file must never itself be part of the
  measurement. (An earlier version of this idea had the logger flushing every sample,
  which would have measured the logger.)
- **Right-click menu + keybinds**, same pattern as the NV2 spike, since that worked well.

## Deliverables

```
mods/ZombieSpikeNV1/42/media/lua/client/
    ZBPerf_Sampler.lua     -- OnRenderTick frame-gap histogram
    ZBPerf_Serializer.lua  -- the real state builder (becomes production code)
    ZBPerf_Main.lua        -- mode switching, menu, results dump
docs/NV1_RESULTS.md        -- the verdict
```

**The serialiser is not throwaway.** It builds the actual `state.json` from `PLAN.md`
§2.5 — 20×20 vision window, 40-zombie cap, inventory, moodles. If NV1 passes, this file
*is* task 2.2's deliverable. Measuring a fake payload and then writing the real one later
would leave the result unfounded.

---

## Expected outcomes and what each one means

| Outcome | Reading | Action |
|---|---|---|
| `full` passes all 5 criteria | Bridge design confirmed end to end | Proceed to 2.2; NV1 closed |
| Serialisation dominates | Our code, our problem | Cheaper format, cache static fields, stagger the vision scan across frames |
| I/O dominates | Engine open/write/close cost is the wall | Drop to 2 Hz, or batch two samples per write |
| Occasional >50 ms spikes only | Likely GC or chunk-load interaction | Pre-size tables, reuse buffers, re-measure. **Do not average the spike away** |
| Fails at every rate | The file channel cannot carry perception | **Real redesign**: shared-memory or a lower-fidelity push. This is the R6 scenario |

### A constraint the soak protocol imposes on the *product*, not just the test

The indoor requirement is a testing constraint, but it exposes a real one: **Tom will spend
most of his life outdoors, in town, attracting attention.** The clean-room number NV1
produces is therefore a *floor*, not the operating condition.

So the results must report **two figures**, and the plan must not conflate them:

- **Clean indoor baseline** — attributable, reproducible, the gate for "is file IPC viable".
- **Loaded estimate** — one deliberately noisy run (outdoors, zombies present) reported
  separately, to size the headroom.

If the clean number passes at 4 Hz with no margin, that is a **warning**, not a pass: real
play will be worse, and the safe rate should be chosen with the loaded figure in hand.
This becomes a note on task 2.2 rather than a new blocking task.

---

## Why plan first

NV2 cost two wasted game sessions to two harness bugs — a false `REVERT` from an
identity check that only broke in MP, and probes cancelling each other via `walkAdj`. Both
were *measurement* defects that looked like *findings*. The false REVERT nearly triggered
an architectural redesign.

NV1 is more vulnerable to that failure mode, not less: it measures milliseconds with a
millisecond-resolution clock, on a thread that stutters for unrelated reasons. A
plausible-looking wrong number here is easy to produce and expensive to believe.

So the control (Phase A) and the decomposition (Phase B) exist before any code. If the
result cannot be attributed, it is not a result.

---

## Open question for you — before I write it

~~How do you want the 30-minute soak driven?~~ **ANSWERED: both.** Scripted patrol for
comparability, one manual session as a sanity check.

---

## Soak protocol — indoor confinement *(from your constraint)*

> *"Stay in the house if possible. In town, if you walk outside you will attract attention
> and lose the reproducibility."*

This is the single most important constraint on the harness, and it is not a convenience —
it is what makes the measurement *valid*. Reasoning:

**A horde destroys the experiment.** Combat spawns zombie AI, pathfinding, and animation
load on the same single core the render thread uses (V12). A 30-minute soak that attracts
attention produces frame gaps caused by *the game*, and I would have no way to separate
them from gaps caused by *my writes*. The histogram would be garbage, and — worse — it
would be *plausible* garbage. That is exactly the failure mode that cost two sessions on
NV2: a measurement defect wearing the costume of a finding.

**So indoor confinement is enforced in code, not left to discipline:**

| Guard | Implementation | Verified API |
|---|---|---|
| Patrol stays inside one building | Waypoints generated **only** from the current room's bounds | `square:getRoom():getRoomDef():getX()/getY()/getX2()/getY2()` — `SpawnRateChecker.lua:55‑56` |
| Never step outside | Reject any candidate square where `isOutside()` is true | `square:isOutside()`, 5 vanilla uses |
| Never target a blocked tile | Reject unless `isFree(false)` | `square:isFree()`, 4 vanilla uses |
| **Abort the soak if zombies approach** | Scan `getMovingObjects()` for `IsoZombie` within 15 tiles; on hit, **stop the patrol, mark the run TAINTED, keep sampling** | `instanceof(obj,"IsoZombie")`, `player:DistTo(z)` — `FenrisScenario.lua:508` |
| Windows/doors stay shut | Patrol never issues a door or window action | by omission |

**On the abort:** a tainted run is **not discarded silently** — it is labelled `TAINTED:
zombie within N tiles at T` in the results, and its histogram is reported separately from
clean runs. A soak that was interrupted is still evidence about interruption; it is just
not evidence about steady-state write cost. Silently dropping it would hide how often the
condition occurs.

### Patrol shape

A **fixed A↔B walk between two points inside the same room**, both validated indoors and
free, repeated for the duration. Deliberately boring:

- Identical every run ⇒ two soaks are comparable, which was the whole point of scripting it.
- No doors, no combat, no containers ⇒ the only varying load is our own serialisation.
- Walking (not running) ⇒ no extra noise, no endurance drain, no attention.

**Choose a small interior room** — a bathroom or bedroom is ideal. Bigger rooms mean longer
walks, which is fine, but a room with an exterior door is a risk if pathing clips a
doorway. The harness will log the room name and bounds so the venue is recorded with the
result.

### The manual session

Run **second**, after the scripted soak is clean. Play however you like *indoors* — loot
the house, craft, rearrange inventory. This is the realism check: scripted patrol is
lighter than real play (no inventory churn, no UI open), so if scripted passes and manual
fails, the gap between them is the finding.

Manual runs are logged as `MANUAL` and never averaged together with scripted runs.

### Pre-flight check

Before any soak the harness prints a go/no-go:

```
[PREFLIGHT] room=bedroom bounds=10812,9750..10820,9758 indoor_free_squares=41
[PREFLIGHT] zombies_within_30=0   outside_squares_in_patrol=0
[PREFLIGHT] READY -- patrol A=(10814,9752) B=(10818,9756), 4.0 Hz, 30 min
```

If `zombies_within_30 > 0`, it refuses to start. Better to move house than to burn 30
minutes producing an uninterpretable histogram.
