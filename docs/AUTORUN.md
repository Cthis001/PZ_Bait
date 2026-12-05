# Unattended sessions: `tools/run_session.py` + the ZombieAuto mod

**Status 2026-11-27: working live.** A 3-minute session ran end to end with nobody at the
keyboard, from server start through save and shutdown, then scoring. A death respawns him
as Tom with his exact build (verified live, see below).

## Run it

```
python tools/run_session.py --minutes 20                # one session
python tools/run_session.py --minutes 30 --sessions 4   # back to back, one server
python tools/run_session.py --dry-run                   # preflight only
python tools/run_session.py --minutes 15 --bridge --clear-zombies 60 --during tools/ops_probe.py
```

Close the game first. The script refuses to start while `ProjectZomboid64.exe` is running.

## What happens (measured on the first live run)

| step | how | time |
|---|---|---|
| preflight | refuses if the client is running; kills orphaned `zombie.network.GameServer` java processes, which hold UDP 16261 | <1 s |
| backup | copies `Saves/Multiplayer/itchy` and `db/itchy.db` to `Zomboid/backups_zombie/<stamp>/`; keeps the last 3 | ~15 s |
| server | the same java command as `ProjectZomboidServer.bat`, **plus `-Dzomboid.steam=1`**, with `-servername itchy`. This is the same world the coop host loads. | 71 s |
| join | the supervisor writes `Zomboid/Lua/zombie/autorun.txt` and launches the client. At the main menu ZombieAuto calls `ConnectToServer:connect`, the same call the Join popup makes. | |
| click to start | the supervisor posts a left click to the game window every 4 s until the mod reports `in_game`. No focus change, no cursor movement. | 110 s launch→in game |
| play | the mod starts the ledger, writes a heartbeat every 10 s, and quits to desktop after `--minutes` | exact: session_start→session_end 180.0 s |
| wrap-up | deletes `autorun.txt`, slices the new ledger lines, scores them, writes `learning/runs/<run_id>/` | 2 s |
| server stop | `quit` on the server's console, so the world is saved | ~5 s |

Output per session in `learning/runs/<run_id>/`: `ledger.txt` (only this session's lines),
`result.json` (outcome and per-life breakdown) and `autorun_status.txt`. The server's log is
`learning/runs/server_<stamp>.log`.

## Death: automatic respawn as Tom (live-verified 2026-11-27)

A death no longer ends the session. 15 s after the death, once the ledger has written
`death` and `lost_on_death`, the mod steps through the vanilla respawn flow, one screen every
1.5 s, calling the same methods the buttons call:

`ISPostDeathUI:onRespawn` → `CoopMapSpawnSelect:clickNext` (picks **Muldraugh, KY**) →
`CharacterCreationProfession:onSelectProf(Burger Flipper)` and `addTrait` ×4 → points check
→ NEXT → name **Tom**, male → NEXT → `CoopCharacterCreation:accept`.

Using the game's own screens means clothing, spawn points and XP boosts come out exactly as
for a human player. The build, from SCORING_TEMPLATE v3 as 42.22.2 IDs:

| | ID | cost |
|---|---|---|
| profession | `base:burgerflipper` (grants Keen Cook) | +2 |
| Hearty Appetite | `base:heartyappetite` | −4 |
| Fast Metabolism | `base:weightloss` (grants Underweight) | −2 |
| Gymnast | `base:gymnast` | 5 |
| Cat's Eyes | `base:nightvision` | 3 |

The total is **0 points**; the live run logged `points=0`. The mod refuses to accept a build
with negative points. **10 s after the respawn** it checks the living character's profession and
four traits, and reports `build_ok` in every heartbeat. The supervisor stops the loop if it is
`false`.

**Live result (run `20261127_223613_s1`, 8 min, one `createhorde 40`):** **5 deaths, 5
automatic respawns, `build_ok=true` every time, outcome `time_up`.** Each respawn took
~22 s from death to back in game (15 s wait, then about 7 s of screens). The ledger's lives
split cleanly (`death` → `lost_on_death` → `respawn`, lives 1–6). The server raised no
anti-cheat warnings, and the client logged 2 transient "player is not found" lines (the broken
test logged 226). The server save now holds **Tom Ballinger**, alive. The deaths after the
first were Tom respawning idle into the same 40 zombies, one of them 5 s after spawning. That
is a consequence of a character that doesn't act yet, not a respawn fault. **The 40 test
zombies stay in the saved world** near the Muldraugh spawn points.

**Testing deaths:** `--test-horde N` makes the supervisor type `createhorde 40 Clay` into
the server console N s into the session, repeating every 60 s (at most 5 times) until a death.
**Never kill the player from client Lua.** I tried `p:Kill(nil)`. The client showed a death
and a respawn, but the server never saw either. The respawned character didn't exist on the
server ("player is not found" ×226), and `AntiCheatPlayer` kicked the client after 4
"update failed" warnings ("kicked … suspicious activity"). The server's copy of the character
stayed alive and unharmed, and the account was not banned.

**Still manual:** *joining* with an already-dead character. That only happens if the game
dies between a death and the respawn. It opens the main menu's character creation, which is a
different set of screens.

## Clearing zombies (`--clear-zombies R`)

Spawned zombies are **saved in the world**, so restarting the server never removes them. The
40 test zombies from the horde test killed Tom 9–10 times per 15-minute run. With
`--clear-zombies R` (it needs `--bridge`, for Tom's position), the supervisor types
`removezombies -x X -y Y -z Z -radius R -reanimated true` into the server console when Tom
joins, and again whenever a respawn puts him more than R/2 from the last clear, up to 12
times. The server only holds squares loaded near a player, so the clear only reaches around
Tom. `-reanimated true` also removes his own risen corpses. `-remove` is never used, because
that flag only clears the executor's own connection (javap of RemoveZombiesCommand). With R =
60, deaths per run fell to 1–3, mostly to the probe's own test zombies.

## Outcomes and timeouts

| outcome | meaning |
|---|---|
| `time_up` | normal |
| `respawn_failed` | a death, then the automated respawn errored or took over 90 s. The loop stops. |
| `died` | only with `--no-respawn`: the mod quits 15 s after a death. |
| `connect_failed` / `join_error` | the mod reported a failed connect |
| `join_timeout` | not in game 10 min after launch |
| `hung` | in game but no heartbeat for 120 s |
| `overran` | still running 2 min after `--minutes` |
| `client_exited` | the client closed without the mod quitting it (a crash, or closed by hand) |

The script kills the client on every outcome except `time_up`, `died` and `client_exited`.
The server is always stopped with `quit`.

## Safety

- **A manual launch never auto-joins.** The mod acts only if `autorun.txt` exists, has a
  `run_id`, and its `expires_ms` is in the future. The supervisor deletes the file when every
  session ends (in a `finally` block), and the expiry covers a crash of the supervisor itself.
- **Account:** the client joins as `Clay`, the username that owns the existing character in
  `players.db`, so it is the same character. The password for the dedicated server's account
  was generated once and is kept in `Zomboid/zombie_autorun_account.txt`, outside the project.
  It is not your Steam password.
- **On the dedicated server, Clay is not admin**, unlike the coop host. This is the
  non-admin setup the chat-limit retest (V40) needs.

## Installed config changes (backups next to each file)

- `Server/itchy.ini`: `Mods=ZombieSpikeNV2;ZombieSpikeNV3;ZombieAcq;ZombieAuto` (CRLF kept,
  only that line changed). Backup: `itchy.ini.bak_preauto`.
- `mods/default.txt`: adds `ZombieAcq` and `ZombieAuto` to the main-menu mod list. The join
  code has to run at the main menu, before the server's mod list applies. Backup:
  `default.txt.bak_preauto`.
- `Zomboid/mods/ZombieAuto/`: copy of `mods/ZombieAuto/`.

## Things found on the way (verified in the game files or live)

1. **`+connect ip:port` is not hands-free for a dedicated server.** `MainScreen.lua` passes it
   to `BootstrapConnectPopup`, which opens the username/password form for a non-coop server.
2. **The loading screen's "click to start" waits on a raw mouse button**
   (`GameLoadingState`: `Mouse.isButtonDown(0)` sets `forceDone`). It has no timeout, and Lua
   cannot reach it. Hence the posted click, which works.
3. **`ProjectZomboidServer.bat` starts a non-Steam server**, because the bat lacks
   `-Dzomboid.steam=1` (the client gets it from `ProjectZomboid64.json`). The Steam client then
   reports "The server failed to respond / This Steam client can only connect to Steam
   servers". The supervisor now aborts if the server log says `*** Steam is not enabled`.
4. **`CreateProcess` ignores `cwd` when resolving the exe**, so the java path must be absolute.

## Known gaps

- **Tom doesn't act yet.** The character stands where he logged in. The bridge (PLAN 2.1 → 2.4
  → 2.7) is what makes these sessions worth scoring.
- **The rot sweep re-logs the same rotten food every session** (the Oatmeal and Chicken at the
  spawn point). That food was never credited, so the score doesn't change, but
  `kcal_lost_uncredited` grows each session.
