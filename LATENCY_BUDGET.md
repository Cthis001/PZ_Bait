# LATENCY BUDGET — what runs where, and what the LLM can never touch

Written to answer directly: *"Will survival actions still act within milliseconds, or is
everything now contingent on LLM speed?"*

**Answer: survival is not, and never was, contingent on LLM speed.** The benchmark
correction changed one tier's budget. It did not move survival into the LLM's path.

---

## The tiers, with measured numbers

| Tier | Runs where | Rate | Reaction | LLM? | Owns |
|---|---|---|---|---|---|
| **T0 Reflex** | **Inside the game, Lua** | 10 Hz | **~100 ms** | **Never** | Swing, dodge, flee, shove, eat, drink, bandage, close door, drop pack |
| **T1 Tactical** | Python, file IPC | 2 Hz | ~250–500 ms | **Never** | Run the current routine: walk here, search that, chop this |
| **T2 Reactive** | Python + LLM | event-triggered | **0.58 s GPU / 4.07 s CPU** | Yes | "Should I still be in this house?" "A player spoke to me." |
| **T3 Deliberative** | Python + LLM | 30–120 s | 0.84 s GPU / 9.42 s CPU | Yes | Next few hours: where to base, what to farm |
| **T4 Reflection** | Offline, between runs | per death | unlimited | Yes | Post-mortems, lesson extraction |

**T0 does not wait for anything.** It is Lua running inside the game process, on the
game's own tick. It does not read `state.json`, does not cross the file boundary, does not
know the Python agent exists. A zombie entering 3 tiles triggers a response in roughly one
game tick. If the Python process is killed, if Ollama is uninstalled, if the model is
still loading — **T0 keeps Tom alive and fighting**, blind but functional.

That was the design in PLAN.md v1.0 and it survives unchanged. It is the reason the
architecture is safe to build on a machine whose LLM latency I got wrong by 2×.

---

## What the correction actually changed

Only **T2**, and only its budget:

| | claimed | corrected |
|---|---|---|
| T2 on CPU | 1.87 s | **4.07 s** |
| T2 on GPU | (unmeasured) | **0.58 s** |

The consequence is about **conversational and situational responsiveness**, not survival:

- A player types "Tom, behind you" → Tom's *reply and goal change* take 0.6 s (GPU) or
  4 s (CPU). **But Tom already turned and swung at 100 ms, via T0.**
- A routine fails ("door is locked") → the re-plan takes 0.6–4 s. Meanwhile T1 has already
  stopped, and T0 is still watching for threats.

So the honest framing is: **the LLM controls what Tom is trying to do. Lua controls
whether Tom is alive to do it.**

---

## The rule that keeps this true

> **No decision with a deadline under 1 second may depend on any process outside the
> game's own Lua tick.**

This is a hard architectural invariant, not a guideline. Concretely it forbids:

- T0 consulting `state.json`, the Python agent, or the model for any reason
- Any "just ask the LLM, it's fast enough now" shortcut into combat, fleeing, or eating
- Blocking the game tick on a file read

And it requires:

- T0 is **testable with the entire Python side switched off** (task 2.7 success criterion:
  survives 20 in-game minutes with the agent stopped)
- Every T2/T3 call is **async and cancellable**; a pending LLM call never delays T0 or T1
- A model that stalls (or a 19.5 s cold start) degrades Tom to "competent but
  unimaginative", never to "standing still while being eaten"

---

## Cold start is the one real hazard

Measured: the first call after a model load is **19.52 s** (4b CPU) versus 5.67 s warm.
That is not a survival risk — T0 and T1 are already running — but an unwarmed agent that
joins a server and stands mentally idle for 20 seconds looks broken to other players.

**Requirement:** issue a throwaway warm-up call at startup, and after any model swap or
idle eviction, *before* the agent is allowed to join a server. Tracked as a WBS task, not
a footnote.
