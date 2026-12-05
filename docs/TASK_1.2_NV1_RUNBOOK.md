# NV1 runbook — perception write throughput

**Mod installed:** `~/Zomboid/mods/ZombieSpikeNV1`
**Enable in:** Mods menu → *"ZOMBIE Spike - NV1 Perception Throughput"*
**All controls:** right-click the ground → **"ZOMBIE Perf (NV1)"**

---

## Before you start

**Be inside a building, in a room with no zombies visible.** A bathroom or small
bedroom is ideal. Pre-flight will refuse to run a scripted test otherwise — by design,
per your constraint: a horde loads zombie AI onto the same core as the render thread, so
an interrupted soak produces frame gaps that cannot be attributed to our writes.

---

## Run order

### 1. Preflight *(safe, instant)*
Menu → **"0. Preflight check"**. Expect:

```
[PREFLIGHT] room=bathroom bounds=10812,9750..10818,9756 indoor_free_squares=23
[PREFLIGHT] zombies_visible=0 outside_squares_in_room=0
PREFLIGHT READY room=bathroom A=(10813,9751) B=(10817,9755) 4.0Hz
```

Fails if you're outdoors, in a room with fewer than 4 free squares, or any zombie is
visible. Move and retry — that's cheaper than a bad result.

### 2. A/B decomposition *(~4 minutes)*
Menu → **"1. A/B all 4 modes, 60s each"**. Runs `off → build → write-tiny → full`
back-to-back, 60 s each, writing four result blocks.

**This is the most informative single test.** It separates:
- `build − off` = **our serialiser's cost**
- `write-tiny − off` = **the engine's file I/O cost**
- `full` ≈ should equal the sum; if not, something non-obvious is happening

### 3. Short soak *(5 minutes)*
Menu → **"4. Short scripted 5min (full)"**. Sanity check before committing 30 minutes.

### 4. Scripted soak *(30 minutes)*
Menu → **"2. SOAK scripted 30min (full)"**. Tom walks a fixed A↔B patrol inside the room.
Leave it alone. **This is the reproducible number.**

### 5. Manual soak *(30 minutes)*
Menu → **"3. SOAK manual 30min (full)"**. Play normally **indoors** — loot, craft, move
items. This is the realism check: the scripted patrol has no inventory churn and no UI
open, so if scripted passes and manual fails, that gap is the finding.

Stop early any time with **"STOP + write results"**.

---

## 6. Loaded outdoor test *(20 minutes — the one that matters for Tom)*

Menu → **"5. LOADED outdoor 20min (paired)"**, then **go outside and get into trouble.**
Fight, get chased, pull a small horde, run between buildings. No indoor gating, and the
taint check is **disabled** — zombies are the point.

### Why this run is built differently

Every clean number so far is indoors with zero zombies. That's a **floor, not Tom's
operating condition.** But outdoors the frame rate swings wildly for reasons that have
nothing to do with us, so the obvious design — 20 min `off`, then 20 min `full` — would
compare two different worlds and blame the difference on our writes. **That is exactly
the A/B#1 error that nearly failed NV1 falsely.**

Instead the harness **alternates arms every 10 seconds**, so both arms sample the same
fights, and tags every frame with the zombie count at the time. The report then compares
`off` vs `full` **within each zombie band** — the only honest comparison available in an
uncontrolled environment.

```
zombies     off_n   off_ms   full_n  full_ms    delta  full_>50
0            1889    16.00     2657    19.00    +3.00         0
5-9          3220    21.98     2427    25.00    +3.02         0
20+           459    45.07      420    48.02    +2.95         0
```

`delta` is **our added frame time at that zombie count**. A second table reports
build/write cost and payload size per band, answering the real question: **does our cost
grow with zombie count?** The vision scan is the suspect — the 40-zombie cap exists for it.

### Verified before you play

`tools/test_paired_sampler.py` simulates a session with a **known injected cost** and
confirms the report recovers it. Injected 3.00 ms; recovered +3.00, +3.00, +3.02, +3.05,
+2.95 across all five bands — **while the simulated game cost swung from 16 ms to 45 ms.**
The method demonstrably separates our cost from the game's.

This test exists because a 20-minute combat session **cannot be reproduced** — zombie
encounters aren't repeatable. A silent bug would be found only afterwards, with no way to
recover the data.

### Reading it

| Signal | Meaning |
|---|---|
| `delta` flat across bands (~3 ms) | **Best case.** Our cost is independent of zombie count; 4 Hz holds everywhere |
| `delta` grows with band | Vision scan scales with zombies → cap it harder, or adaptive rate |
| `delta` ~3 ms but `off_ms` already 45 ms at 20+ | The *game* is the bottleneck, not us. Still fine — but T2/T3 budgets shrink during hordes |
| `n/a` in a band | One arm had <100 frames there; not enough to compare. Get more time at that zombie count |
| `full_>50` high but `delta` small | Spikes are the game's. Cross-check the burst-clustering test as in `NV1_RESULTS.md` |

---

## Results

Appended to **`~/Zomboid/Lua/zombie_perf/nv1_results.txt`** and echoed to the console.

The line that decides it:

```
GAPS OVER 50ms: 0   <-- THE GATE (must be 0)
```

Full block includes the frame-gap histogram, the worst 20 gaps with timestamps, the
build-vs-write split, payload sizes, and per-batch means so drift over 30 minutes is
visible.

Send me the file and I'll write the verdict.

---

## Reading it

| Signal | Meaning | Action |
|---|---|---|
| `GAPS OVER 50ms: 0`, `build_mean` + `write_mean` < 1 ms | **NV1 passes** | Proceed to task 2.2 |
| `build_mean` dominates | Our serialiser | Cheaper format, cache static fields, stagger the vision scan |
| `write_mean` dominates | Engine open/write/close | Drop to 2 Hz, or batch two samples per write |
| Gaps > 50 ms but means are fine | GC or chunk-load interaction | Pre-size tables, reuse buffers. **Do not average the spike away** |
| `*** TAINTED` in the block | A zombie appeared | Result reported but **not** a clean measurement. Re-run somewhere quieter |

---

## What was verified before this shipped

Two test harnesses, both runnable without launching the game:

- **`tools/luacheck.py`** — parses all mod Lua under a real Lua interpreter. 6/6 clean.
- **`tools/test_state_build.py`** — stubs the PZ API and **actually executes**
  `ZBState.build()`, then validates the output with Python's JSON parser and checks
  every field required by `PLAN.md` §2.5.

**The second one earned its keep immediately.** It caught a bug the JSON validator
could not: `string.format("%.4g", 10712.4)` renders as **`1.071e+04`** — perfectly valid
JSON, and coordinate precision silently destroyed. An agent fed those numbers would
path to the wrong tile. Fixed to `%.2f`, with a regression guard added that fails the
test if scientific notation ever reappears in the payload.

API calls verified against the 42.20.4 install, with three corrections from my first draft:

| Wrong | Right | Source |
|---|---|---|
| `getStats():getEndurance()` | `getStats():get(CharacterStat.ENDURANCE)` | `forageSystem.lua:1812` |
| `getMoodleLevel(integerIndex)` | `getMoodleLevel(MoodleType.TIRED)` | `ISFitnessUI.lua:215` |
| `bd:IsInfected()` | not exposed to Lua; field dropped | grep |

The moodle one mattered most: an index-based loop returns **nothing**, so the payload
would have looked valid with every moodle silently missing.

### A bonus the API check turned up

`getStats():getNumVisibleZombies()`, `getNumChasingZombies()` and
`getNumVeryCloseZombies()` already exist. The engine tracks threat for us — cheaper than
iterating 441 squares, and it sees further than our vision window. Now emitted as a
`threat` block, and used for the taint check.

---

## Note on scope

`ZBPerf_State.lua` is **not throwaway**. It builds the real `state.json` from
`PLAN.md` §2.5. If NV1 passes, this file is task 2.2's deliverable — measuring a fake
payload and writing the real one later would leave the result unfounded.
