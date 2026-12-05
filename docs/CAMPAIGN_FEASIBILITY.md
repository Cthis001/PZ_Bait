# Tuning campaign feasibility — the panel, and why parallelism is not the answer

**Written:** 2026-09-26, in response to *"what is the panel"* and *"expand the options"*

---

## Part 1 — What "the panel" is

From the **frozen** `SCORING_TEMPLATE.md` Part 8, read out of
`media/maps/Muldraugh, KY/spawnpoints.lua`:

> Burger Flipper maps to `poor_houses`, which contains **exactly 10 spawn points** — so
> the panel is fully deterministic and needs no invention on my part.

| seed | X | Y | note |
|---|---|---|---|
| 0 | 10695 | 9383 | |
| 1 | 10819 | 9437 | |
| 2 | 10997 | 9699 | |
| 3 | 10776 | 9764 | |
| 4 | 10718 | 9989 | |
| 5 | 10911 | 10037 | |
| 6 | 10720 | 10195 | |
| 7 | 10637 | 10267 | westernmost; backs onto forest |
| 8 | 10770 | 10271 | |
| 9 | 10721 | 10630 | far south of core |

**A "20-run panel" = 2 world seeds × 10 fixed spawn points.** One evaluation of one
weight-set means playing all 20, because a single run is dominated by spawn luck —
spread is 360 tiles in X and 1247 in Y, which is the difference between "backs onto
forest" and "surrounded by town."

Champion and challenger start from **identical** positions, which removes the largest
noise source. A separate held-out set of 10 world seeds is used only at promotion:
win on tuning but lose on held-out = overfit.

---

## Part 2 — The arithmetic nobody had done

`DayLength` is now confirmed as **a full day = 1 real hour**.

PLAN 4.6 specifies **CMA-ES over ~25 weights**. Standard population heuristic
`4 + ⌊3·ln(n)⌋` gives **13 candidates per generation**, and **each candidate needs a
full 20-run panel**.

```
runs per generation = 13 candidates x 20 panel     =    260 runs
50 generations                                     = 13,000 runs
at 14 in-game days x 1 real hour                   = 182,000 run-hours
```

| parallelism | 50 generations | 100 generations |
|---|---|---|
| 1× (serial) | **20.8 years** | 41.6 years |
| 4× parallel | **5.2 years** | 10.4 years |

> **Parallelism does not save this.** 4× on a multi-year problem is still multi-year.
> The campaign as currently specified is not a laptop-scale problem, and no amount of
> instance-juggling changes that.

This is the finding. The panel question turned out to be the small half.

---

## Part 3 — Parallel instances: real numbers, and a real catch

Measured on this machine:

```
i9-12900H : 6 P-cores (12 threads) + 8 E-cores = 14 physical / 20 logical
RAM       : 39.7 GB total, 19.2 GB free
Server heap: -Xmx3072m per instance  (ProjectZomboid64.json)
```

**≈4.5 GB per instance** (3 GB heap + ~1.5 GB JVM/OS overhead).

| instances | RAM | fits? |
|---|---|---|
| 2 | 9.0 GB | yes |
| 3 | 13.5 GB | yes |
| 4 | 18.0 GB | yes, near today's free headroom |
| 6 | 27.0 GB | only if little else is running |

### The binding constraint is P-cores, not RAM

PZ is single-core bound (V12). The 12900H is **hybrid**: E-cores are materially slower
than P-cores. Reserving one P-core for the OS and the agent's Python/Ollama leaves
**4 instances with headroom, 5 at a squeeze.**

> ⚠ **Runs on E-cores are not comparable to runs on P-cores.** The promotion gate
> already rejects mixed-device comparisons (the CPU/GPU rule from Q4); the same logic
> applies here. A challenger that happened to run on P-cores would beat an identical
> champion on E-cores. **Every run in a comparison must be pinned to the same core
> class** — otherwise parallelism manufactures a bias that looks like a result.

### ⚠ The catch nobody would notice until the data was wrong

**Four concurrent agents share one GPU.** T2 planning is 0.58 s for `qwen3:1.7b` on the
3070 Ti; four agents calling Ollama serialise, so worst case ≈2.3 s — **breaching the
T2 deadline the campaign exists to measure.**

Parallelism speeds the campaign while degrading the latency it is measuring. If Tom
misses T2 deadlines only when four instances run, the tuner will attribute that to bad
weights.

**Mitigations:** cap concurrency at 2–3; or run the smaller `qwen3:0.6b` (0.45 s GPU)
during tuning and the larger model only at promotion; or stagger planner ticks so calls
interleave rather than collide. **Must be measured, not assumed** — this is exactly the
class of error the bench4 device-forcing bug already produced once.

---

## Part 4 — The levers that actually work, in order of power

Baseline for comparison: 50 generations, 4× parallel.

### Lever 1 — Fewer weights *(biggest effect, and free)*

| weights | population | campaign (6-run panel, 5-day runs) |
|---|---|---|
| **5** | 8 | **125 days** |
| 8 | 10 | 156 days |
| 12 | 11 | 172 days |
| 25 | 13 | 203 days |

Population grows only logarithmically, so the direct saving looks modest — **but
dimensionality also drives how many generations are needed, and the risk of overfitting
a 20-run panel with 25 free parameters is severe.** Tuning 5–8 weights that matter beats
tuning 25 that mostly don't.

### Lever 2 — Smaller tuning panel, full panel only at promotion

| tuning panel | campaign (5-day runs, 50 gens, 4×) |
|---|---|
| 4 | 0.37 years (135 d) |
| **6** | **0.56 years (203 d)** |
| 10 | 0.93 years |
| 20 | 1.86 years |

Cost: a smaller panel is noisier, so weak improvements get lost. Mitigate by using the
**full 20-run panel + held-out seeds at promotion only** — which the plan already
requires.

### Lever 3 — Shorter runs

| run length | campaign (50 gens, 4×, 20-run panel) |
|---|---|
| 3 days | 1.11 years |
| 5 days | 1.86 years |
| 7 days | 2.60 years |
| 14 days | 5.19 years |

**Caution:** run length interacts with the score. `survival_days` is capped at the run
cap, so a 3-day run caps survival at 3 and compresses the term. Short runs also never
reach farming, which the 2.0× source weight deliberately rewards — **a 3-day campaign
would tune an agent that never learns to farm.**

### Lever 4 — Parallel instances

**4× at best, and it is the only lever that does not distort the game** — provided the
core-pinning and GPU-contention caveats above are respected.

### Combined, realistic

```
8 weights, 6-run tuning panel, 5-day runs, 50 generations, 3x parallel
  -> roughly 5-6 months of continuous running
```

That fits the *"this can take a few months"* budget — but only with all four levers
pulled together. **Any one of them alone leaves the campaign infeasible.**

---

## Recommendation

1. **Cut the weight count before anything else.** Pick the 5–8 weights with a
   mechanism-level reason to matter. This is free, it is the strongest lever, and it is
   also the main defence against overfitting.
2. **Two-tier evaluation:** 6-run panel during tuning, full 20-run + held-out at
   promotion. Already half-specified in the plan.
3. **5-day runs, not 14 or 3.** Long enough to reach farming, short enough to be
   affordable. Then freeze it — run length is scoring-relevant.
4. **3 parallel instances, all pinned to P-cores.** Leaves a P-core for the agent
   stack, keeps GPU contention to 3 concurrent planner calls.
5. **Measure GPU contention before trusting any parallel result.** Run the same
   weight-set 1× and 3× and confirm the scores agree. If they don't, the parallelism is
   biasing the campaign and the concurrency must come down.

**Freeze `DayLength`, run length, and parallelism alongside the scoring template.** All
three are scoring-relevant, and changing any of them mid-campaign invalidates every
comparison made before the change.
