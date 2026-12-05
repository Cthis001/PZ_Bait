# NV2 run #2 — **NV2 PASSES**

**Date:** 2026‑09‑20 23:56 · **Game:** 42.20.4 · **Env:** coop host (`isClient=true isServer=false`)
**Log:** `nv2_log.txt` lines 168–208

## Verdict: **NV2 PASSED. Proceed with the planned architecture. R3 does not trigger.**

```
[MATRIX] P1_walk        PASS    queued=true started=true completed=true
[MATRIX] P2_door        PASS    queued=true started=true completed=true
[MATRIX] P3_container   PASS    queued=true started=true completed=true
[MATRIX] P4_take        PASS    queued=true started=true completed=true
[MATRIX] P5_chop        SKIPPED (no axe)
[MATRIX] P6_craft       FAIL    <- my bug, fixed below
[SUMMARY] pass=4 fail=1 skip=1
```

**Gate: P1, P2, P4 PASS with zero REVERTED. All three pass. Zero reverts.**

---

## The decisive line

```
[P4_PERSIST] heldByCount=true invBefore=8 invNow=9 typeBefore=1 typeNow=2
             sameObjectRef=false
             note=item kept; object identity changed (normal MP transaction)
```

This is exactly the prediction from run #1's post-mortem, confirmed:

- **`heldByCount=true`** — the item was genuinely acquired and kept through the
  server transaction. **The server did not reject it.**
- **`sameObjectRef=false`** — the Java object *was* replaced by the round-trip,
  precisely as V25 said.

Run #1 reported this same situation as `REVERTED — SERVER REJECTED`. It was never a
rejection; it was my identity check misreading a normal MP transaction. **Had that bug
shipped, it would have triggered the R3 redesign — re-architecting the whole project
around a server-companion mod — to work around a flaw in my own test harness.**

## Both run #1 bugs confirmed fixed

| Bug | Run #1 | Run #2 |
|---|---|---|
| Probes cancelling each other via `walkAdj` | `P1_walk FAIL`, `P2_door started=false` | **Both PASS** — sequencer works |
| Identity-based persistence check | false `REVERT` | **`heldByCount=true`**, revert correctly absent |

---

## What is now proven about the architecture

| Capability | Status | Evidence |
|---|---|---|
| Enqueue a walk action in MP | **works** | P1 PASS |
| Enqueue a world-object action (door) | **works** | P2 PASS |
| Read container contents | **works** | P3 PASS, 6 items, `sidetable` |
| **Take an item — and keep it** | **works** | P4 PASS, `heldByCount=true` |
| Mod loads under `DoLuaChecksum=true` + 10 anti-cheat systems | **works** | V23, run #1 |
| Anti-cheat entries triggered | **none observed** | no anti-cheat lines in `console.txt` |

**The file-IPC + `ISTimedActionQueue` bridge design in `PLAN.md` is viable.** Tasks 2.4
and beyond can proceed on evidence rather than assumption.

---

## P6 craft — my bug, now fixed

```
[CRAFT_SCAN] chosen=RipClothing performable=1 scanned=251
[ERROR] P6 could not build a handcraft action:
        expected argument of type KahluaTable, got Boolean
```

**Root cause,** traced through vanilla source:

1. `ISHandcraftAction.FromLogicMultiple()` initialises `local manualInputs = false`
   and only replaces it with a table if `handcraftLogic:isManualSelectInputs()` is true
   (`ISHandcraftAction.lua:303-305`).
2. `ISHandcraftAction:new` then calls `convertToPZNetTable(manualInputs)`
   (`ISHandcraftAction.lua:400`), which **throws on a boolean**.
3. The vanilla UI never hits this because `ISHandCraftPanel.lua:355` calls
   `o.logic:setManualSelectInputs(true)` at construction.

**Fix:** replicate the UI's setup before starting the craft —

```lua
chosen:setManualSelectInputs(true)
chosen:updateManualInputAllowedItemTypes()   -- ISWidgetHandCraftControl.lua:354
```

Also raised the recipe-scan cap: run #2 found only `RipClothing` performable because the
scan aborted at 251 of 969. It now scans the full set and stops early only once a
candidate is found.

**This does not affect the NV2 verdict.** Crafting is scope information (which of the 33
ops are reachable), not a go/no-go criterion.

---

## Why the log "didn't update"

It did — at **23:56**, the run above.

The later 00:20 session reached the main menu and exited without entering a world
(`console.txt` shows `loading ZombieSpikeNV2` then no `ZBSPIKE` lines). The spike only
arms on `OnGameStart`, so nothing ran and nothing was written. Not a bug.

---

## Remaining Phase 0 work

| Item | Status |
|---|---|
| **NV2** | **PASSED** ✅ |
| NV4 | PASSED (run #1, V23) |
| NV6 | PASSED for walk/door/transfer; crafting pending the P6 fix |
| NV1 (file I/O at 4 Hz) | not started — task 1.2, separate mod |
| NV3 (chat send) | not started — task 1.4 |
| P5 chop | optional; needs an axe equipped |
| Remote-machine run | optional; validates latency, not the API |
