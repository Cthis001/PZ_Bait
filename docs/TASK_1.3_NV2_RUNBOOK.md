# Task 1.3 — NV2 spike: run procedure

**Question:** can a client-side mod enqueue `ISTimedAction`s that a Build 42 dedicated
server **accepts and keeps**, given the 42.13.1 server-authority shift (V8)?

**Why it's first:** everything in the WBS after task 2.4 assumes the answer is yes. If it
is no, the project changes shape — see R3 in `PLAN.md`.

**Status:** mod written, API-verified against the local 42.20.3 install, Lua‑parsed clean,
installed to `~/Zomboid/mods/ZombieSpikeNV2`. **Not yet run — that part needs you.**

---

## What was verified before writing a line of test logic

Every API call in the spike was grepped out of *your* install rather than assumed. Three
were wrong on the first pass and got corrected:

| Call | First attempt | Corrected to | Source |
|---|---|---|---|
| Axe check | `getCategories():contains("Axe")` | `hasTag(ItemTag.CHOP_TREE)` + `isBroken()` + `isEnduranceSufficientForAction()` | `ISChopTreeAction.lua:5‑11` |
| Version | `getCore():getVersionNumber()` | `getCore():getVersion()` | `ISVersionWaterMark.lua:80` |
| Access level | `player:getAccessLevel()` | global `getAccessLevel()`, MP‑only, guarded | `AdminContextMenu.lua:23` |

Confirmed present and used with the correct signature: `ISWalkToTimedAction:new(character,
location, additionalTest, additionalContext)`, `ISOpenCloseDoor:new(character, item)`,
`ISInventoryTransferAction:new(character, item, srcContainer, destContainer, time)`,
`ISChopTreeAction:new(character, tree)`, `ISTimedActionQueue.add`, `luautils.walkAdj`,
`getFileWriter(name, createDirs, append)`, `hasTag`, `IsOpen`, `getObjectIndex`,
`getFullType`, `getInventory():contains`.

Build 42 uses the **versioned mod layout** (`ModName/42/mod.info` + `42/media/lua/…`),
confirmed against PZwiki and the vanilla `examplemod`.

---

## The design decision that matters

**"The action was queued without error" is not a pass.** Under V8 the server can accept a
client-side change and silently revert it. So every probe verifies the **world actually
changed**, on a delay, and the critical one checks **twice**:

- **P4 at ~4 s** — did the item land in the inventory?
- **P4 at ~15 s** — is it *still* there?

If the first passes and the second fails, the probe reports **`REVERTED — SERVER
REJECTED`**, which is the specific finding that would sink the current design. An
immediate-only check would miss it entirely and give a false green.

---

## Probes

| # | Probe | Tests | Verdict weight |
|---|---|---|---|
| P1 | `walk_to` 5 tiles north | baseline movement | **go/no-go** |
| P2 | open nearest door | shared client+server action | **go/no-go** |
| P3 | read a container | read-only perception | informational |
| P4 | **take an item from a container** | **inventory authority + AntiCheatProtectionType3** | **go/no-go, critical** |
| P5 | chop a tree | long looped action, world object removal | scope |
| P6 | craft | B42 rebuilt crafting; likely UI-bound | scope |

**NV2 passes iff P1, P2 and P4 pass with zero `REVERTED`.** P5/P6 inform how much of the
33-op whitelist is reachable, not whether the project proceeds.

Safety: no admin powers, no debug menu, no teleport, no spawning. Every probe uses a
vanilla action a normal player can perform, triggered manually by a keypress.

---

## How to trigger it

**Two ways. Use whichever you like — same code path.**

### A) Right-click menu *(recommended)*

In-game, **right-click on the ground** → a **"ZOMBIE Spike (NV2)"** submenu appears with:

1. *Check context (safe, read-only)*
2. *Run all probes*
3. *Print result matrix*
4. *P4 only — take item (critical)*

Nothing to memorise, and no laptop Fn-key problems.

### B) Keyboard

The **F7 / F8 / F9 / F12** keys on the top row of your keyboard, pressed while in-game
with your character loaded (not in a menu):

| Key | Does |
|---|---|
| **F7** | Log environment + what's nearby — **run this first** |
| **F8** | Run the full probe sequence |
| **F9** | Print the NV2 result matrix |
| **F12** | Run only P4 (take item), the critical probe |

**On a laptop these usually need `Fn` held** (e.g. `Fn`+`F7`), unless Fn-Lock is on. If the
keys seem dead, use the right-click menu.

> ### Why not F6, as the first draft said
> Vanilla B42 binds **F6 to "Fast Forward x3"**. The probes verify their postconditions on
> tick-based delays — fast-forwarding game time underneath them would have corrupted every
> result, and the failure would have looked like a real NV2 finding. All 82 vanilla
> bindings in `media/lua/shared/keyBinding.lua` were parsed to pick genuinely free keys.
> Vanilla also uses F1 (guide), F2 (pause), F3 (normal speed), F4/F5 (fast forward x1/x2),
> F10 (screenshot), F11 (debug). F7/F8/F9/F12 are unbound.

**Feedback appears three ways:** your character *says* a short status line in-game, the
console prints `ZBSPIKE …` lines, and everything lands in the log file.

---

## Running the test

### 1. Single-player baseline first *(establishes the control)*

1. Launch PZ → **Mods** → enable **"ZOMBIE Spike - NV2 Action Enqueue"** → restart if asked.
2. Start any SP world. Spawn somewhere with **loot and a door** — a house kitchen is ideal.
3. **Check context** (right-click → option 1, or **F7**). Your character says a line like
   `SPIKE: doors=2 containers=5 items=11 trees=0`. **If `items=0`, move** — P4 is the whole
   point and it will skip.
4. **Run all probes** (right-click → option 2, or **F8**). Tom walks, opens a door, takes an
   item, maybe chops a tree.
5. Wait ~20 s for the delayed checks, then **Print result matrix** (option 3, or **F9**).

Expected in SP: **P1, P2, P4 all PASS** — no server, so no authority to reject anything.
If a probe fails *here*, it's a bug in the spike, not a finding about NV2. Tell me and I'll
fix it before you waste a server session.

### 2. Dedicated server — the actual test

6. Start the local dedicated B42.20 server with the mod in **both** `Mods=` and
   `WorkshopItems=` (task 1.5 territory; leave `DoLuaChecksum=true` so we test the real
   configuration).
7. Join with the modded client, repeat steps 3–5.
8. **Then run "P4 only"** (right-click → option 4, or **F12**) two or three more times on
   different containers — inventory authority is the thing most likely to behave
   inconsistently.
9. **Relog.** Reconnect and check the item is still there. A revert can land on rejoin
   rather than in-session.

### 3. Collect

- `~/Zomboid/Lua/zombie_spike/nv2_log.txt` ← the deliverable
- `~/Zomboid/console.txt` ← Lua errors land here
- The server console window ← anti-cheat entries land here

Paste the log back and I'll write up the NV2 verdict and update R3 / M0 in `PLAN.md`.

---

## Reading the result

```
[MATRIX] P4_take  PASS                          queued=true started=true completed=true
[MATRIX] P4_take  REVERTED -- SERVER REJECTED   queued=true started=true completed=true
[MATRIX] P4_take  FAIL (no world change)        queued=true started=true completed=false
```

- **PASS** → NV2 clear for that op; proceed as planned.
- **REVERTED** → the server took it back. **This is the R3 scenario.** Fallback order:
  (a) server-companion mod applies the change authoritatively; (b) narrow the op whitelist
  to what does work; (c) single-player only for M3/M4 and reassess MP.
- **FAIL, `completed=false`** → the action never finished. Usually a precondition
  (too far away, wrong tool, path blocked) rather than server rejection. Re-run from a
  better position before concluding anything.
- **SKIPPED** → nothing suitable was nearby. Move and retry; not a finding.

## Known limitations

- **P6 is API discovery only.** B42 rebuilt crafting around `CraftRecipe`/entities, and I
  won't fabricate a recipe call I can't verify. It logs what's reachable from Lua; the
  real craft probe follows once that output says what exists.
- Probes share one action queue and run sequentially. Re-running "run all" while actions
  are still resolving will contaminate results — print the matrix first.
- The log writer uses `getFileWriter` at low frequency. **This is not an NV1 throughput
  test** — that's task 1.2, deliberately separate.
