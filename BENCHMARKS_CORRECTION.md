# CORRECTION — the 1.87 s headline was wrong (2026‑09‑19, later same day)

`BENCHMARKS.md` claims a **1.87 s** CPU goal selection and builds a "T2 reactive tier"
on it. **That number is an artifact of a broken benchmark.** Two separate bugs, both
mine, both in the direction that flatters the result.

Scripts: `bench/bench3_realloop.py`, `bench/bench4_device.py`.
Raw: `bench/bench3_results.json`, `bench/bench4_results.json`, `bench/bench4.log`.

---

## Bug 1 — the benchmark sent the *same prompt twice* and called it a cache hit

`bench2_levers.py` measured repetitions of a **byte-identical prompt**, tail included.
It reported `prefill = 0.175 s` and concluded prefix caching was nearly free.

Real play never re-sends an identical prompt. The static prefix repeats, but the
**volatile state tail is novel on every single call** — new tick, new coordinates, new
zombie list. The novel tail must be prefilled from scratch, every time.

`bench3` measured that properly (stable prefix + freshly generated tail):

| condition | prefill | wall |
|---|---|---|
| qwen3:1.7b CPU, identical prompt (bench2's condition) | 0.21 s | **3.47 s** |
| qwen3:1.7b CPU, **novel tail (real condition)** | 4.64 s | **7.70 s** |

Prefill went from 0.21 s to 4.64 s — **22× worse** — purely from measuring the right thing.

## Bug 2 — the "GPU" rows in bench3 were not on the GPU

bench3's GPU and CPU rows came back nearly identical (4b: 12.27 s vs 12.47 s). That's
impossible, and the impossibility is the tell: **Ollama does not re-offload a model that
is already resident when a later request changes `num_gpu`.** The model had been loaded
CPU-only by the preceding row and stayed that way.

`bench4` forces `keep_alive: 0`, sleeps, then reloads under the intended device.

---

## The corrected numbers

Real operating condition: stable cached prefix, **novel ~150-token state tail**,
schema-constrained, `think=False`, ~900-token prompt, 6 consecutive calls, warm.

| model | device | prefill | decode | **wall (median)** | wall (max) |
|---|---|---|---|---|---|
| qwen3:0.6b | CPU | 1.21 s | 0.87 s | **2.15 s** | 2.35 s |
| qwen3:0.6b | **GPU** | 0.10 s | 0.31 s | **0.45 s** | 0.48 s |
| qwen3:1.7b | CPU | 2.47 s | 1.50 s | **4.07 s** | 4.37 s |
| qwen3:1.7b | **GPU** | 0.12 s | 0.40 s | **0.58 s** | 0.64 s |
| qwen3:4b | CPU | 6.01 s | 3.34 s | **9.42 s** | 10.11 s |
| qwen3:4b | **GPU** | 0.20 s | 0.59 s | **0.84 s** | 0.88 s |

Sustained 8 back-to-back CPU calls (1.7b): `[5.29, 5.62, 5.42, 5.43, 5.01, 5.47, 5.56, 5.21]`
— **no degradation over a sustained loop**, which is the one piece of good news here.

### What changed vs. BENCHMARKS.md

| BENCHMARKS.md said | Actually |
|---|---|
| 1.7b CPU goal selection = **1.87 s** | **4.07 s** (2.2× worse) |
| 4b CPU = 4.44 s | **9.42 s** (2.1× worse) |
| "prefill is 0.17 s, prompt size is irrelevant" | Prefill is **2.5–6 s on CPU** and is the **largest single term** |
| "output tokens dominate everything" | **False on CPU.** Prefill > decode in every CPU row |
| GPU ≈ 0.7 s | Roughly right by luck — **0.45–0.84 s** confirmed on real offload |

**The "prefix must be byte-stable" rule survives and still matters** — it's what keeps
prefill at 2.5 s instead of ~7 s. It just isn't the 150× lever bench2 claimed.

### What was right and stays right

- `think=False` is mandatory. With thinking on, both models burned the entire budget
  reasoning and returned an **empty answer**. Still the single biggest footgun.
- Schema-constrained output forces an early stop and guarantees validity. Keep it.
- Contention cost is modest (+0.8 s with 6 hog threads).
- Every model returned enum-valid JSON. Quality is still unmeasured — one state is not
  an evaluation.

---

## Prefill is the CPU bottleneck, and it is structural

On CPU, prefill is 59–64 % of wall time. It scales with tail length (measured, 1.7b CPU):

| tail | prompt tok | wall |
|---|---|---|
| ~2 events | 917 | 4.88 s |
| ~6 events | 960 | 5.27 s |
| ~20 events | 1107 | 7.18 s |
| ~60 events | 1516 | 13.56 s |

**~150 ms of wall time per extra 10 tokens of state on CPU.** Every field added to the
state tail has a directly measurable latency price. On GPU that slope is ~30× shallower
and state richness is essentially free.

This inverts a design assumption: on CPU the agent must be **stingy about what it tells
the model**, which is exactly backwards from what makes an agent play well.

---

## Addendum — `latency_bench.py` full run (finished after bench4)

Its **CPU rows carry the same cache-hit bug** as bench2 (it reports "prefill
910 tok @ 9785 tps" on a CPU row — impossible; that's a cache hit, not a prefill).
Disregard its CPU walls. **`bench4_results.json` remains the authoritative table.**

Its **GPU rows are sound** and add three numbers we did not have:

### GPU decode rate — output length still costs, even on GPU

| model | output | wall (GPU) |
|---|---|---|
| qwen3:1.7b | 23 tok (schema) | **0.40 s** |
| qwen3:1.7b | 250 tok (prose) | **3.91 s** |
| qwen3:4b | 24 tok (schema) | **0.74 s** |
| qwen3:4b | 250 tok (prose) | **6.84 s** |

Measured GPU decode: **1.7b ≈ 66 tok/s, 4b ≈ 37 tok/s.** So the schema/short-output rule
is not a CPU-only workaround — on GPU a 250-token answer still costs 6.8 s and blows the
budget. **Keep outputs short on every device.**

### Cold-start penalty is severe and must be pre-warmed

| | cold (first call after load) | warm |
|---|---|---|
| qwen3:4b CPU schema | **19.52 s** | 5.67 s |
| qwen3:4b CPU 250-tok | — | 52.99 s |
| qwen3:4b CPU micro | 2.13 s | 0.89 s |

**A 19.5 s first call would look exactly like a hung agent.** The runtime must issue a
throwaway warm-up call at startup, and after any model swap or idle eviction, before the
agent is allowed to join a server. This is a task, not a footnote.

### Latency floor

`micro_floor` (29-token prompt, 4-token output): **0.10 s GPU / 0.28–0.89 s CPU.** That is
the absolute per-call overhead ceiling on how fast any LLM tier can ever be here — useful
as the sanity bound when someone proposes "just call it more often."
