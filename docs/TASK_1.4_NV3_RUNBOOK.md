# NV3 runbook — chat send/receive

**Installed:** `~/Zomboid/mods/ZombieSpikeNV3` · **Server INI:** `Mods=ZombieSpikeNV3`
**Controls:** right-click ground → **"ZOMBIE Chat (NV3)"**

---

## NV3 is already answered. This run is confirmation.

I decompiled `zombie/Lua/LuaManager$GlobalObject.processSayMessage` from
`projectzomboid.jar`. The **entire method body** is:

```java
if (!msg.isEmpty())
    ChatManager.getInstance().sendMessageToChat(ChatType.say, msg.trim());
```

**Zero references to `ISChat`, focus, or the text-entry widget.** `ISChat.lua:540` is
merely *one caller*, not a gatekeeper. Same body for `processGeneralMessage`
(`ChatType.general`) and `processShoutMessage` (`ChatType.shout`).

So the NV3 question — *"does chat work outside the chat UI focus path?"* — is **yes, by
construction**. What the run genuinely tests is what bytecode cannot show:

1. Does the **server** accept a mod-originated message under `DoLuaChecksum=true`?
2. How do the **rate and length limits** actually behave?
3. Can we **receive and parse** other players' messages?

---

## Server limits found in `itchy.ini` — real constraints on Tom

```
ChatMessageCharacterLimit = 200
ChatMessageSlowModeTime   = 3      <-- 3 SECONDS BETWEEN MESSAGES
```

**The 3-second slow mode is a design constraint, not a detail.** Tom cannot hold a
fast back-and-forth. It also suits the persona — "speaks little" — but it means the
planner must treat speech as a scarce, rate-limited action, and must never queue a
burst of messages expecting them all to land.

---

## Run order

Right-click ground → **"ZOMBIE Chat (NV3)"**:

| # | Probe | What it proves |
|---|---|---|
| 1 | **say (no UI focus)** | Round trip: sent from a menu callback, echoed back by the server |
| 2 | **240-char message** | Does the 200 limit truncate, drop, or throw? |
| 3 | **rate limit: 3 in a row** | How many of 3 survive slow mode? Expect ~1 |
| 4 | **say + general** | Both channels reachable |
| 5 | **SHOUT** | ⚠️ **Attracts zombies.** Separate on purpose — don't fire it in a bad spot |
| 6 | **send from OnTick** | **The important one.** Fires 1.5 s later from a tick with no UI callback on the stack — exactly how Tom will do it |
| — | **REPORT** | Dumps everything received |

Run 1, then 6, then the rest. **Probe 6 is the one that matters for the architecture.**

Wait ~5 s between probes or slow mode will eat them.

---

## Results

`~/Zomboid/Lua/zombie_spike/nv3_log.txt`

The line that proves a real round trip:

```
[ECHO] tag=ZB12345 ROUND TRIP CONFIRMED in 47 ms -- server accepted and rebroadcast
```

**Echo, not "sent without error", is the pass condition.** NV2's false REVERT taught
that a clean return proves nothing under server authority — the server can accept and
silently discard. Only seeing our own message come *back* proves it landed.

---

## Bonus found in `ChatMessage` (bytecode scan)

```
isLocal()                 -- proximity-limited (say) vs global (general)
isShouldAttractZombies()  -- shouting draws them
isServerAuthor()          -- system message, not a player
```

`isShouldAttractZombies()` is directly useful: **Tom's planner can weigh talking against
noise**, and can tell a player's shout from a system alert when deciding whether to
respond. All three are now logged on every received message.

---

## Safety

Manual trigger only; nothing loops. Every probe sends one deliberate message. An
unattended chat loop on a live server would be antisocial and a fast route to a kick.
Shout is deliberately separated from probe 4 so it can never fire by accident.
