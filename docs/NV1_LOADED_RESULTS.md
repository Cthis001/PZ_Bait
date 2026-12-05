# Loaded outdoor test — runs 1 & 2

**Raw:** `nv1_results.txt` lines 418–560 · 20 min + 10 min · both completed cleanly

## Both ran successfully. One question answered decisively, one not answered at all.

---

## ANSWERED: our frame impact is unmeasurable

| run | band | off_ms | full_ms | **delta** | n (off/full) |
|---|---|---|---|---|---|
| 1 | 0 | 19.21 | 19.36 | **+0.15** | 27668 / 27632 |
| 1 | 1‑4 | 17.62 | 17.77 | **+0.15** | 3922 / 3627 |
| 2 | 0 | 17.30 | 17.24 | **−0.06** | 15199 / 14719 |
| 2 | 1‑4 | 17.67 | 16.82 | **−0.86** | 2113 / 2734 |

**The negative deltas are the useful part.** Our writes cannot make frames *faster* —
−0.86 ms is causally impossible, so it is pure measurement noise. That puts the **noise
floor at roughly ±0.9 ms**, and every delta measured falls inside it.

**Our added frame time is not "small". It is statistically zero**, across 95,000 frames
of real outdoor play with the arms interleaved every 10 s.

### Why, structurally

The write runs on `OnTick` (logic thread), not `OnRenderTick`. **It costs logic time, not
frame time.** The strongest evidence is that build cost varied 2.6× across runs while the
frame delta stayed at zero:

| | build_ms | fps | frame delta |
|---|---|---|---|
| loaded run 1 | **4.698** | 52.4 | +0.15 |
| indoor soak | 2.372 | 59.2 | — |
| loaded run 2 | **1.817** | 57.9 | −0.06 |

Run 1 cost **2× the indoor build time and still added nothing measurable to a frame.**

---

## NOT ANSWERED: does our cost scale with zombie count?

```
run 1: zombies peak=2 mean=0.1  over 4615 samples
run 2: zombies peak=2 mean=0.2  over 2336 samples
```

**Peak of 2, across 30 minutes of outdoor play.** Bands `5‑9`, `10‑19`, `20+` never
populated and do not appear in either report. Q1 is untouched.

### That is a harness bug, not your play

Run 1 shows 189 gaps > 50 ms, 52.4 fps, and an **807 ms stall**. A street with two
zombies on it does not do that. The counter was wrong.

`getStats():getNumVisibleZombies()` **alone undercounts badly.** Vanilla never uses it
alone:

```lua
-- SadisticMusicDirector.lua:12-14
local numVisible = stats:getNumVisibleZombies();
local numChasing = stats:getNumChasingZombies();
local numZombies = numVisible + numChasing;        -- always the SUM

-- ISSearchManager.lua:1096-1097  also tests getNumVeryCloseZombies()
```

"Visible" appears to mean *in the view cone*. **A zombie chasing you from behind is not
visible — and that is most of them during a chase.** So the run that mattered most was
binned as "0 zombies".

**Fixed:** `zombiesNear()` now sums all three counters, matching vanilla.

### Also fixed: you were flying blind

There was no way to tell the run wasn't collecting what it needed until it was over.
Now every 60 s, in-game:

```
bands 0=OK 1-4=OK | NEED MORE: 5-9,10-19,20+ | z=3 peak=7 | 12 min left
```

---

## What run 1's 807 ms stall probably was

Not ours: it lands in an `off` block, and our worst single write across both runs was
**5 ms**. With the counter fixed, the next run will show whether stalls like it correlate
with zombie count — which is the interesting question, since it bears directly on the
T0 reflex budget.

---

## Payload behaved well under load

`min=1959 mean=2592 max=3035` bytes — outdoors with a moving view, versus 2725 indoors.
**Still 4× under the 12 KB budget**, and the max grew only 11% despite a far busier scene.

---

## Status

| Question | Status |
|---|---|
| Does perception writing hitch frames? | **NO — unmeasurable, ±0.9 ms noise floor, 95k frames** |
| Does our cost grow with zombie count? | **YES, +26% — and it does not matter (run 3)** |
| Is the payload budget safe under load? | **YES** — 3.3 KB max at 43 zombies |

---

# Run 3 — the crowd run (counter fixed)

**2.6 min, manual stop, `peak=43 zombies mean=11.1`.** The fix worked: bands that never
existed before are now populated, including a well-sampled `20+`.

## Q1 ANSWERED: cost grows 26%, and it is irrelevant

| band | writes | build | write | **total** | bytes |
|---|---|---|---|---|---|
| 0 | 141 | 2.284 | 0.702 | **2.986** | 2588 |
| 1‑4 | 47 | 2.447 | 0.809 | 3.256 | 2246 |
| 5‑9 | 1 | — | — | *thin* | — |
| 10‑19 | 4 | — | — | *thin* | — |
| **20+** | **113** | 2.867 | 0.894 | **3.761** | 2776 |

**0 → 40+ zombies costs +0.775 ms (+26%).** The vision scan does scale, as suspected —
and the 40-zombie cap holds it: payload grew only 2588 → 2776 bytes (+7%).

## Why the growth doesn't matter

| band | off_ms | full_ms | **delta** | n (off/full) |
|---|---|---|---|---|
| 0 | 17.37 | 17.50 | **+0.13** | 2230 / 2061 |
| 1‑4 | 17.18 | 16.83 | −0.35 | 217 / 710 |
| **20+** | **17.93** | **17.55** | **−0.38** | **1272 / 1648** |

**At 43 zombies our measured frame impact is negative** — causally impossible, therefore
noise. Build cost rose 26% and **frame impact stayed below the noise floor**. That is the
whole point of the `OnTick` vs `OnRenderTick` split: our cost lands on the logic thread,
where there is slack, not on the frame.

The `20+` row is not thin: **2920 paired frames, ~50 s of genuine horde**, arms interleaved.

## Unexpected: the machine barely notices a 43-zombie horde

```
overall fps 57.2   gap_mean 17.48 ms   p99 bucket 16-33 ms
band 0   off_ms 17.37
band 20+ off_ms 17.93      <- the GAME's own cost, +0.56 ms for 40+ zombies
```

**The game itself only costs +0.56 ms going from 0 to 40+ zombies on this hardware.**
The earlier assumption — that hordes would squeeze the T2/T3 budget — is not supported.
The 807 ms stall in run 1 was not horde load.

Only 1 gap > 50 ms in the entire `20+` band across 2920 frames. The 12 gaps in this run
cluster at **t+18.2–19.6 s** (6 in a 1.4 s window, 183 ms peak) — the burst signature of
a chunk load or horde spawn, not a uniform 4 Hz writer.

## Consequences for the plan

| Previously planned | Now |
|---|---|
| Adaptive rate: drop to 2 Hz during hordes | **Unnecessary.** Frame impact is zero at 43 zombies |
| 40-zombie vision cap might need tightening | **Keep as is.** +7% payload, +26% build, both absorbed |
| Hordes will squeeze the T2/T3 LLM budget | **Not on this hardware** — game cost +0.56 ms at 40+ |

**4 Hz stands unconditionally: indoors, outdoors, and in a 43-zombie horde.**

