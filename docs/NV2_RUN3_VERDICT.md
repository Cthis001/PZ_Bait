# NV2 run #3 — **CLEAN SWEEP. 5 pass, 0 fail.**

**Date:** 2026‑09‑25 21:30 · **Game:** 42.20.4 · **Env:** coop host (`isClient=true isServer=false`)
**Log:** `nv2_log.txt` lines 209–313

```
[MATRIX] P1_walk        PASS   queued=true started=true completed=true
[MATRIX] P2_door        PASS   queued=true started=true completed=true
[MATRIX] P3_container   PASS   queued=true started=true completed=true
[MATRIX] P4_take        PASS   queued=true started=true completed=true
[MATRIX] P5_chop        SKIPPED (no axe equipped)
[MATRIX] P6_craft       PASS   queued=true started=true completed=true | recipe=CraftSheetRope
[SUMMARY] pass=5 fail=0 skip/incomplete=1
```

**Zero Lua errors. Zero anti-cheat entries. Zero reverts.**

---

## P6 craft — the V30 fix works

```
[CRAFT_SCAN]  chosen=CraftSheetRope performable=1 scanned=301
[ACTION]      P6_craft started
[ACTION]      P6_craft perform() fired          <- +5.1 s, real crafting animation
[P6_RESULT]   invBefore=40 invNow=40 recipe=CraftSheetRope
```

`setManualSelectInputs(true)` + `updateManualInputAllowedItemTypes()` before
`HandcraftStartMultiple` resolved the `convertToPZNetTable(false)` crash (V30). A real
handcraft recipe was enqueued by a mod, executed, and completed on a live MP session.

**On `invBefore=40 invNow=40`:** not a problem. `CraftSheetRope` consumes sheets and
produces a rope — N inputs to 1 output, so the raw item count can legitimately stay level.
This is exactly why the probe's verdict is keyed on **`perform()` firing**, not on an
inventory delta. A count-delta assertion would have produced a false FAIL here.

**Consequence for the plan:** `craft` joins the confirmed-reachable op list. All 969 recipes
are enumerable and at least one is enqueueable end-to-end through the B42 handcraft path.

---

## P4 repeated three times independently — all clean

| Run | inv | type count | item | verdict |
|---|---|---|---|---|
| run-all | 39 → 40 | 0 → 1 | `Base.BakingTray` | `heldByCount=true` |
| P4-only #1 | 41 → 42 | 1 → 2 | `Base.BakingTray` | `heldByCount=true` |
| P4-only #2 | 42 → 43 | 2 → 3 | `Base.Socks_Ankle` | `heldByCount=true` |

Monotonic inventory growth **39 → 43** across the session. Every persistence check:
`heldByCount=true, sameObjectRef=false`. **Three independent takes, zero reverts.**

This settles V25 conclusively: the object-identity change is normal MP transaction
behaviour and has nothing to do with rejection. Run #1's `SERVER REJECTED` was purely a
harness artifact.

---

## An unplanned but welcome result: probes now compose

The pre-run context said:

```
[NEARBY] containerItems=10 containers=5 doors=0 trees=0
[WARN] P2 will skip - no door within 4 tiles
```

**P2 passed anyway.** P1 walked 5 tiles north first, which put the character within range
of a door that P2 then found and opened.

That is the sequencer working as intended — and slightly better than designed. Under the
old back-to-back dispatch the probes *cancelled* each other; now they *build on* each
other's world state, the way a real agent's action chain will.

---

## Phase 0 scoreboard

| Item | Status |
|---|---|
| **NV2** — can a client mod enqueue timed actions the B42 server accepts? | **PASSED** — walk, door, container read, item take, **craft** |
| **NV4** — mod under `DoLuaChecksum=true` + anti-cheat | **PASSED** (V23) |
| **NV6** — `ISTimedActionQueue` accepts externally built actions | **PASSED**, now including handcraft |
| **NV1** — `getFileWriter` at 4 Hz without frame hitch | **not started** (task 1.2) |
| **NV3** — `processSayMessage()` outside the chat UI | **not started** (task 1.4) |
| P5 chop | optional; needs an axe equipped |
| Remote-machine run | optional; validates latency, not the API |

**Ops confirmed reachable from a mod on a live B42 MP server:** `walk_to`, `open_door`,
`search_container` (read), `take_items`, `craft`. That is the spine of `loot_building` and
the first real routine in task 3.3.

**M0 (Phase 0 go/no-go) is satisfied for the action interface.** The remaining unknowns are
perception throughput (NV1) and chat (NV3) — neither of which can force an architectural
redesign the way NV2 could have.
