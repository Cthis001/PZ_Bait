# NV2 run #1 — findings

**Date:** 2026‑09‑20 · **Game:** 42.20.4 b0bbce05d5 · **Log:** `nv2_log.txt` (123 lines)
**Environments:** singleplayer, then coop host (`isClient=true isCoopHost=true accessLevel=user`)

## Verdict: **inconclusive — two harness bugs, both now fixed. Re-run required.**

The headline `REVERT` line is a **false positive of my own check**, not a server rejection.
The P1/P2 failures are **my sequencing bug**, not server authority. Neither the pass nor
the fail column from run #1 should be trusted; what the run *did* produce is solid
evidence about how B42 MP actually behaves, and a much better harness.

---

## What genuinely passed (trustworthy)

| Finding | Evidence |
|---|---|
| **A client mod CAN enqueue a timed action in MP and have it complete** | `P4_take enqueued OK` → `started` → `perform() fired`, in both SP and coop (lines 85/93/94) |
| **The taken item IS kept** | MP: `invItems` 7 → **8** before the probe (line 67), still **8** at the next context read (line 109) |
| **Container reads work in MP** | `P3_container PASS`, 4 items, `type=counter` (line 91) |
| **B42 crafting is reachable from Lua** | `craftRecipeCount=969 hasCraftLogic=true hasCraftRecipeGlobal=true hasISCraftAction=true` (line 89) — 969 recipes enumerable, so P6 is not UI‑locked after all |
| **File logging works** | 123 lines written, no `getFileWriter` failures, in both environments |

---

## Bug 1 — the `REVERT` was an object‑identity artifact

**The contradiction that exposed it:**

| Source | Says |
|---|---|
| `invItems` before P4 (line 67) | 7 |
| `invItems` after P4 (line 109) | **8** — item present |
| `PERSIST` check (line 117) | `still held: false` → **REVERT** |

Both cannot be true. The inventory *count* is the ground truth, so the identity check is
wrong.

**Cause.** In MP, `ISInventoryTransferAction` runs through a **server transaction** —
`isItemTransactionDone(self.transactionId)` / `isItemTransactionRejected(...)` at
`ISInventoryTransferAction.lua:161‑166` — and the client's Java `InventoryItem` object is
**replaced** by the round‑trip. My check was:

```lua
local still = p:getInventory():contains(item)   -- the ORIGINAL object reference
```

The original reference stops matching even though an equivalent item is genuinely held.
In SP there is no transaction, no replacement, so the same check returned `true` (line 50)
— which is exactly why it passed the SP control and only broke in MP. **A check that only
fails in the environment you're testing is the most dangerous kind.**

**Fix.** Persistence is now measured by **count of that item type**, never by object
identity:

```lua
local heldByCount = (invNow > invBefore) and (typeNow > typeBefore)
```

The identity comparison is still logged, as `sameObjectRef`, purely as a diagnostic — with
the annotation *"item kept; object identity changed (normal MP transaction)"*. It no longer
drives the verdict.

**This was the single most important bug in the spike.** Left in place it would have
reported `SERVER REJECTED` on every MP inventory operation and triggered the R3 redesign
fallback — re‑architecting the project around a server‑companion mod — to fix a bug in my
own test harness.

---

## Bug 2 — probes cannibalised each other

```
line 20:  P1_walk enqueued OK
line 21:  ======== P2 open_door ========
line 22:  P1_walk STOPPED before completing     <-- 1 ms later
```

`luautils.walkAdj()` calls **`ISTimedActionQueue.clear(playerObj)`** unless `keepActions`
is passed (`luautils.lua:119‑122`). `runAll()` dispatched all six probes back‑to‑back, so:

- P2's `walkAdj` cleared P1's walk → `P1_walk FAIL`
- P4's `walkAdj` cleared P2 before it ever started → `P2_door started=false`

Both reported as failures. Neither had anything to do with the server.

**Fix.** A **sequencer**: probes run one at a time, each waiting for
`ISTimedActionQueue.isPlayerDoingAction(p)` to go false *and* for that probe's delayed
postcondition checks to drain, before the next starts.

---

## Also learned

- **P5 skipped correctly** — no axe equipped. The B42 `hasTag(ItemTag.CHOP_TREE)` gate I
  corrected before the first run behaved exactly as intended.
- **The double‑check design was right, and it caught its own flaw.** Checking twice is what
  surfaced the contradiction. A single immediate check would have shown a clean green and
  hidden the identity problem until much later, in much more expensive circumstances.
- **The `[REVERT]` log line fired twice** (lines 118, 122) for two different P4 runs — the
  delayed‑check bookkeeping is working correctly, it was just being fed a bad predicate.

---

## Re‑run instructions

Mod is rebuilt, Lua‑parsed, and reinstalled. **Same procedure as before.** Differences:

- "Run all probes" now takes **~40 s** instead of ~20 s (probes are sequenced).
- Wait for `sequencer: all probes complete -- print the matrix now` before printing.
- **Equip an axe** and stand near a tree if you want P5 to produce a result.
- Watch for the new `P4_PERSIST` line. `heldByCount=true sameObjectRef=false` is **normal
  and healthy in MP** — that is the transaction behaviour, correctly identified.

The one result that would still be a genuine R3 finding:
**`heldByCount=false`** — the item count going up and then back down.

### On the test environment

Run #1's "MP" was **coop host** (`isCoopHost=true`), not a true dedicated server.

**But this matters much less than I first wrote**, and checking the code says why:

- `ISInventoryTransferAction` branches on **`isClient()`**, never on `isCoopHost()`.
- `isCoopHost()` appears **twice in the entire vanilla Lua tree** — a joypad list box
  (`ISJoyPadListBox.lua:12`) and a debug-connect gate (`ConnectToServer.lua:271`). Neither
  touches actions, inventory, or authority.
- Run #1 logged `isClient=true isServer=false`, so the **server-transaction path at
  `ISInventoryTransferAction.lua:161-166` was genuinely taken** — which is precisely why
  the item object got replaced and my identity check broke.

So coop host **did** exercise the client-authority code path. A remote machine runs the
same Lua branch. What a remote dedicated server adds is not a different code path but
**real network conditions**: latency, packet loss, and a server process that isn't sharing
memory with the client. Those can change *timing and failure modes*, not which branch runs.

**Practical consequence:** coop-on-another-machine is a valid NV2 test. A local dedicated
server is also valid. Neither is disqualified by being "coop".

### Bonus: NV4 was answered for free

Your coop session wrote `Zomboid/Server/itchy.ini`, which contains:

```ini
DoLuaChecksum=true
Mods=ZombieSpikeNV2
SafetySystem=true
AntiCheatSafety=2  AntiCheatSpeed=2  AntiCheatNoClip=4  AntiCheatHit=2
AntiCheatPacketException=4  AntiCheatPermission=2  AntiCheatXP=2
AntiCheatSafeHouse=2  AntiCheatPlayer=2  AntiCheatChecksum=2
```

**The mod loaded and ran with `DoLuaChecksum=true` and ten anti-cheat systems active, and
was not kicked.** That is **NV4 answered: yes** — a server-listed client mod passes Lua
checksum validation. Task 1.5 can be closed on this evidence.

**Correction for `PLAN.md` V9:** B42 renamed the anti-cheat settings. The plan lists the
B41 names `AntiCheatProtectionType1..24`; the real B42 names are the `AntiCheat<Domain>`
keys above, with integer severity values rather than booleans.
