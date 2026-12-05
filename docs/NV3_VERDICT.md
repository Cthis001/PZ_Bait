# NV3 verdict — chat send/receive: **PASSED**, with two limits that don't apply to you yet

**Log:** `~/Zomboid/Lua/zombie_spike/nv3_log.txt` · 6 probes, 10 messages, **zero errors**

## Result matrix

| probe | result | evidence |
|---|---|---|
| P1 say, no UI focus | **PASS** | `ISChat.focused=false` → `ROUND TRIP CONFIRMED in 2 ms` |
| **P6 send from OnTick** | **PASS** | `ROUND TRIP CONFIRMED in 1501 ms` (1500 ms was our own delay → **~1 ms actual**) |
| P2 240-char message | **PASS, not truncated** | sent 249, echoed back **249** |
| P3 three in a row | **PASS, none dropped** | **3 of 3 survived** |
| P4 say + general | **PASS** | both echoed, `attracts` differs |
| P5 shout | **PASS** | `ROUND TRIP CONFIRMED in 1 ms` |

**P6 is the architecturally important one.** Chat sent from an `OnTick` handler with no UI
callback on the stack, round-tripped through the server. That is exactly how Tom will
speak. Combined with the bytecode (`processSayMessage` → `ChatManager.sendMessageToChat`,
zero `ISChat` references), **chat is fully available to autonomous code.**

Round trips are **1–2 ms** on a local coop host. Chat is effectively free; it will never
be a latency concern.

---

## Three predictions I got wrong — and why it matters

I predicted the 200-char limit would truncate and that slow mode would eat 2 of 3
messages. **Neither happened.** The cause:

```
zombie/characters/Capability.class  ->  IgnoreChatSlowMode
Logs/…DebugLog-server.txt:91        ->  "admin password changed via -adminpassword option"
```

**You are the coop host, therefore admin, and admin holds `IgnoreChatSlowMode`.**
`ChatMessageSlowModeTime=3` and `ChatMessageCharacterLimit=200` live in
`zombie/network/ServerOptions` and are enforced **server-side against non-privileged
players** — which the host is not.

### Why this is a trap, not a footnote

**Tom will run on a separate Steam account as an ordinary player.** He will be subject to
both limits; this test measured a privileged account and could not see them. Had I
recorded "limits don't apply" as a verified fact, the planner would have been built to
send 249-char messages in bursts, and Tom would have gone silent in production for
reasons nobody could reproduce on the host account.

**Recorded as V40: the limits are UNVERIFIED for Tom and must be re-tested from his
non-admin account.** Until then the planner assumes the INI values are real:

- **≤ 200 characters per message** (hard-split longer output, never rely on truncation)
- **≥ 3 s between messages** (speech is a rate-limited action, not free)

This suits the persona — Tom "speaks little" — but it must be a designed constraint, not
an accident.

---

## A genuinely useful discovery

Every received message carries flags, and they behave correctly:

```
say     -> local=false  attracts=TRUE    "ZBSAY8836"
general -> local=false  attracts=FALSE   "ZBGEN8836"
shout   -> local=false  attracts=TRUE    "ZBSHOUT1319"
Server  -> local=false  attracts=false  srv=TRUE   (welcome banner)
```

**`isShouldAttractZombies()` distinguishes say/shout from general.** Tom's planner can
weigh *speaking itself as a noise-generating action* — saying something out loud in a
horde has a cost that typing in global chat does not. `isServerAuthor()` cleanly
separates system messages from players, so Tom won't try to answer the welcome banner.

`local=false` on say messages is worth noting: on this coop host, proximity filtering is
apparently not applied client-side. Re-check from Tom's account.

---

## Phase 0 is complete

| Spike | Status |
|---|---|
| NV1 perception writes @4 Hz | **PASSED** (V33–V35, V37) |
| NV2 action enqueue in MP | **PASSED** (V29) |
| NV3 chat send/receive | **PASSED** (V38–V40) |
| NV4 mod under checksum + anti-cheat | **PASSED** (V23) |
| NV6 externally built timed actions | **PASSED** (V29, V31) |

**Every Phase 0 unknown is closed and none forced an architectural redesign.** Tom can
see (2.7 KB state at 4 Hz, zero frame cost), act (walk, door, container, take, craft),
and talk (1–2 ms round trip from tick context).

### The one thing that changed the design

The four-tier latency model survives intact, and **chat joins T0/T1 as a non-LLM-blocked
path** — Tom can acknowledge a player in milliseconds while the planner is still thinking.

### Next: task 4.3, `acquisition_rate` accounting

**17.5 % of the composite score and still only prose.** It is now the highest-risk
unbuilt item, and unlike the spikes it cannot be settled by reading the game files.
