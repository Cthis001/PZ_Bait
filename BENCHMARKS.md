> ## ⚠️ SUPERSEDED — see `BENCHMARKS_CORRECTION.md`
>
> The 1.87 s headline below is **an artifact of a broken benchmark** (it re-sent a
> byte-identical prompt, so prefill was a full cache hit; real play always has a novel
> state tail). The GPU rows were also not actually on the GPU.
>
> Corrected real-loop numbers: **1.7b CPU = 4.07 s**, 4b CPU = 9.42 s,
> **4b GPU = 0.84 s**. Prefill, not decode, dominates on CPU.
>
> Kept for the record because the `think=False` and schema findings below are still
> valid and important.

# ZOMBIE — Measured latency findings (2026‑09‑19)

All numbers measured **on your machine** (i9‑12900H, 14C/20T, 40 GB, RTX 3070 Ti Laptop),
via Ollama, with `temperature=0, seed=1, num_ctx=4096`. CPU rows use `num_gpu=0`.
Median of warm repetitions; rep 0 discarded (it warms the cache).
Scripts: `bench/latency_bench.py`, `bench/bench2_levers.py`. Raw: `bench/*_results.json`, `bench/bench2.log`.

---

## Headline

**My 36‑second estimate in PLAN.md v1.0 was wrong by roughly 20×.**
A schema‑constrained, no‑think goal selection on **CPU only** completes in **1.87 s**
(2.71 s while the CPU is contended). The LLM *can* be in a 1–2 s decision loop.

It still cannot be in the 200 ms reflex loop, and nothing in these numbers changes that.

---

## 1. The four levers, measured

### Lever A — output tokens dominate everything

Prefill of a ~870‑token prompt costs **0.07–0.18 s**. Decode costs **~65 ms/token** (4B CPU)
or **~33 ms/token** (1.7B CPU). Wall time is therefore ≈ *decode tokens × per‑token cost*.
Prompt size is almost irrelevant; **output size is the entire budget**.

| qwen3:1.7b CPU, schema, no‑think | wall |
|---|---|
| num_predict=8 | **0.63 s** |
| num_predict=16 | **1.17 s** |
| num_predict=32 (emitted 26) | **1.83 s** |
| num_predict=64 (emitted 26) | 1.82 s |
| num_predict=128 (emitted 26) | 1.81 s |

Past the point where the model naturally stops, raising the cap costs nothing. The lever is
making the model *want* to stop sooner — which schema-constrained output does for free.

### Lever B — prefix caching is worth 25 seconds a call

| | prefill |
|---|---|
| Same 869‑token static prefix every call | **0.175 s** |
| Prefix mutated by 1 token at the front | **25.708 s** |

**A one‑token change at the front of the prompt costs 25.5 s.** This is the single most
important engineering constraint in the whole project:

> The static prefix (persona, goal enum, rules, lessons, world memory) must be
> **byte‑identical** on every call, and all volatile state must be **appended at the end**.

Any design that interpolates the current tick into the system prompt, re‑sorts the lessons
list, or regenerates the world‑memory block per call silently pays 25 s per decision. This is
a landmine I would not have found without measuring, and it belongs in the linter, not the docs.

### Lever C — Qwen3 "thinking" mode is a trap

Qwen3 emits `<think>…</think>` by default.

| | output | think chars | wall |
|---|---|---|---|
| qwen3:4b think=**ON** | **0 answer tokens** (200 spent thinking) | 664 | **25.62 s** |
| qwen3:4b think=OFF, free‑form | 200 tokens of prose | 0 | 25.31 s |
| qwen3:4b think=OFF, **+schema** | 33 tokens of JSON | 0 | **4.44 s** |
| qwen3:1.7b think=**ON** | **0 answer tokens** | 710 | 13.51 s |
| qwen3:1.7b think=OFF, free‑form | 4 tokens | 0 | 0.30 s |
| qwen3:1.7b think=OFF, **+schema** | 26 tokens of JSON | 0 | **1.87 s** |

With thinking on, both models burned the entire budget on reasoning and returned an **empty
answer**. Thinking must be explicitly disabled, and that must be asserted in a test — a model
or Ollama upgrade flipping the default back would take the agent from 1.9 s to "never responds".

### Lever D — schema‑constrained output does double duty

Attaching a JSON schema both **guarantees validity** and **cuts wall time ~6×** (25.3 s → 4.4 s
on 4B) by forcing an early stop. In bench 1 the *unconstrained* 1.7B emitted malformed garbage
(`{"The next goal is to secure_shelter.":""`); with the schema attached, every single call across
both benches returned well‑formed, enum‑valid JSON. Structure is a performance feature here, not
just a correctness one.

---

## 2. Model × device matrix (schema, no‑think, warm cache)

| model | CPU idle | **CPU contended** (6 hog threads) | GPU |
|---|---|---|---|
| qwen3:4b | 4.44 s | **5.12 s** | ~0.69 s |
| qwen3:1.7b | 1.87 s | **2.71 s** | ~0.71 s |
| qwen3:0.6b | ~0.99 s | **1.82 s** | ~0.44 s |

Contention cost is modest — **+0.8 s** for 1.7B with six threads spinning. The 20‑thread CPU
absorbs the game and the model simultaneously, which is the thing I was most worried about.

GPU makes the 4B as fast as the 1.7B on CPU (~0.7 s). Per your Q4 answer: **CPU is the
default and the contract; `--gpu` is an optional flag.** The plan must remain correct if the
flag is never used.

---

## 3. Answer to "can the LLM ever be in control?"

**Partly yes — and this changes the architecture from v1.0.** But "in control" has to be split
into three questions with three different answers.

| Decision | Deadline | LLM? |
|---|---|---|
| A zombie lunges; a player swings at you | **100–200 ms** | **Never.** No model on any hardware makes this. Pure Lua reflex. |
| "Should I keep looting this house or leave?" | **1–3 s** | **Yes.** 1.87 s measured, 2.71 s contended. This is the change from v1.0. |
| "What should I do for the next ten minutes?" | 10–60 s | Yes, comfortably — 4B or GPU if you want more depth. |
| "Why did I die, and what should change?" | offline | Yes, unlimited. |

So the revised design is **four tiers, not three**:

- **T0 Reflex — Lua, 10 Hz, no LLM.** Dodge, swing, flee, eat, bandage, close door.
  Deadline 100 ms. Owns the character whenever it fires, and can preempt everything above.
- **T1 Tactical — Python behaviour trees, 2 Hz, no LLM.** Runs the current routine.
  Deadline 50 ms.
- **T2 Reactive planner — qwen3:1.7b, schema, no‑think, CPU. ~1.9 s.** *(new tier)*
  Triggered by events, not a timer: a player speaks to us, a routine fails, health crosses
  a threshold, a new player appears, the current goal completes. This is the tier that makes
  the agent feel responsive to people and to changing danger.
- **T3 Deliberative planner — qwen3:4b (or 1.7B), 30–120 s cadence.** Long‑horizon goal
  and base strategy. Can afford 5 s.

**The honest caveat on "respond to player actions as quickly as feasible":** 1.9 s is the time
to *choose a goal*. It is not the time to *act*. If a player swings at Tom, T0 must already be
moving before T2 has any opinion. The LLM makes Tom **smart**; only the reflex layer keeps him
**alive**. Every design decision downstream follows from that split, and I'd rather over‑state
it now than have you discover it when Tom stands still for two seconds during a horde.

A further caveat: these are single‑request latencies with a warm model and a warm cache.
**T2 and T3 share one CPU.** If a T3 call is mid‑flight when a T2 trigger fires, the T2 call
queues behind it. Mitigations: run T2 and T3 as **two separate Ollama model instances** (1.7B +
4B, ~4 GB RAM total — you have 40), give T2 absolute priority, and allow T2 to cancel an
in‑flight T3. This must be load‑tested, and it's a task in the revised WBS.

---

## 4. What this changes in PLAN.md v1.0

| v1.0 said | Measurement says | Consequence |
|---|---|---|
| Planner ~36 s, strictly out of the loop | 1.87 s CPU / 2.71 s contended | New **T2 reactive tier**; LLM becomes genuinely interactive |
| Qwen3‑4B Q4_K_M as the planner model | 4B = 4.4 s; **1.7B = 1.9 s** and equally schema‑valid | **1.7B for T2**, 4B for T3/offline |
| GBNF grammar via llama.cpp | Ollama's `format` schema already achieves it | Drop the llama.cpp dependency for v1; Ollama is sufficient |
| Prompt size matters | Prefill is 0.17 s; **prefix stability** matters 150× more | New hard rule + automated test on prefix byte‑stability |
| "12 tok/s decode" assumed | 1.7B ≈ 30 tok/s, 4B ≈ 8 tok/s measured | Budgets revised |
| Planner cadence 60–120 s | Event‑triggered at 1.9 s is affordable | Cadence becomes a trigger policy, not a timer |

**Unchanged and still true:** the reflex layer is non‑negotiable; the LLM picks from a closed
enum and never emits raw actions; the utility‑AI baseline must work with the LLM switched off.
The measurement made the LLM tier better, not load‑bearing.

---

## 5. Open measurement debt

These are cheap and belong in Phase 0:

1. **Same test with PZ actually running** (not synthetic hog threads) — PZ is single‑core
   bound, so the interference profile differs. Must confirm PZ frame time moves < 10 %.
2. **Two concurrent Ollama models** (1.7B + 4B resident) — RAM and scheduling behaviour.
3. **Long‑context decay** — these were ~870‑token prompts. At 3–4 k of accumulated state,
   decode slows measurably. Needs a sweep at realistic context sizes.
4. **Quality, not just speed** — every model returned `loot_building` for the same state.
   That is plausible, but one state is not an evaluation. Build the 50‑state golden set
   (task 3.5) and check whether 1.7B's *decisions* are actually as good as 4B's, since that,
   not latency, is the real reason to prefer one.
