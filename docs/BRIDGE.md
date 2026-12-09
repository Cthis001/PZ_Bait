# ZOMBIE Bridge: status and contract as built

**Version 0.1.0 · updated 2026-11-28 · PLAN tasks 2.1, 2.2, 2.3, 2.5 and 2.8 built; 2.4: 28 of 30 ops
built, 26 proven live (see "Ops: live status").**

Mod: `mods/ZombieBridge/` (installed copy: `Zomboid/mods/ZombieBridge/`, and listed in the
server's `Mods=`). Python side: `agent/bridge_io.py`. Tests: `tools/test_bridge.py` (stubbed
game, 144 checks), `tools/bridge_probe.py` (contract, live), `tools/ops_probe.py` (every op,
live, judged by world change) and `tools/combat_probe.py` (melee trials, live).

```
python tools/run_session.py --minutes 5 --bridge --during tools/bridge_probe.py
python tools/run_session.py --minutes 15 --bridge --clear-zombies 60 --during tools/ops_probe.py
```

## Files (all in `Zomboid/Lua/zombie/`)

| file | direction | written by | how |
|---|---|---|---|
| `state.json` | game → agent | bridge, 4 Hz | overwritten in place |
| `cmd.json` | agent → game | `bridge_io.send()` | temp file + `os.replace` |
| `ack.json` | game → agent | bridge, when a status changes | overwritten in place |
| `bridge_enable.txt` | you → game | by hand | its existence enables the bridge (development) |
| `bridge_stop.txt` | anyone → game | by hand / agent | **kill switch**: its existence stops the bridge |

**Atomicity, as built rather than as planned.** PLAN 2.5 says tmp → rename. PZ Lua can't
rename (the writer has only `write` and `close`), so the game overwrites its files in place.
Both of its documents end with the closing brace, so a half-written file can't parse:
`bridge_io.read_json` re-reads until `json.loads` succeeds. Python can rename, so `cmd.json`
is atomic.

## When it is active

The bridge does nothing unless the session supervisor's autorun config (`--bridge`, which
sets `bridge=1`) or `bridge_enable.txt` turns it on. Disabled, it reads and writes nothing,
so a person playing normally on the server is never steered by a leftover `cmd.json`.

## state.json

The §2.5 shape, plus what the agent needs to track its own commands:

- **`self`**
  - position, direction, health, dead, carry/carry_max, infected
  - `stats`: 0–1 values, including hunger and thirst
  - `moodles`: only those above 0
  - `body`: injured parts only (bleeding, bandaged, bitten, scratched, deep wound, fracture)
  - `skills`: only those above 0
  - `equipped`: primary and secondary
  - `action_queue`: the action names in the queue
  - `busy`
- **`inventory`**: aggregated by type (`n`, total `weight`, worst `cond`, a `food` flag),
  one level into bags with an `in` field
- **`vision`**: a 21×21 window. Each list is capped:

  | list | cap | fields |
  |---|---|---|
  | zombies | 40 | `id`, position, `dist`, `aware` (targeting Tom), `los`, `crawl` |
  | plants | 20 | farm plots: `state` (plow/seeded/…), `seed`, `water`, `harvest` |
  | players | 16 | name, position, `dist` |
  | containers | 20 | type, item count `n`, `searched` |
  | exits | 20 | doors and windows: open, locked, barricaded; smashed for windows |
  Plus `nearest_zombie` (position and distance at ANY range, from the cell's zombie list) and
  `zombies_within_30`. The 21×21 window alone hid a zombie 12 tiles away.
- **`world`**: hour, day, month, world-age hours, temperature, daylight, rain, snow, fog,
  indoors, room
- **`events`**: since the last document. `took_damage` (with amount), `died`, `kill_switch`.
- **`bridge`**: version, enabled, stopped, `last_cmd_seq`, write failures, `build_ms`, and the
  rolling `build_avg_ms` / `build_max_ms` over the last 40 builds

Every engine call was checked against the 42.22.2 jar. Each field is wrapped in its own
`pcall`, so a missing API costs one `null`, not the document.

## cmd.json → ack.json

```json
{"schema":1,"seq":1795850000000,"issued_ms":1795850000000,"ttl_ms":15000,
 "mode":"enqueue","actions":[{"op":"walk_to","x":10779,"y":9764,"z":0}]}
```

The checks run in this order, and the **first failure becomes the reason**. A command is
all-or-nothing: one bad action rejects the whole command, and the reason names the action's
index.

1. The file is at most 16 KB and strict JSON. That rules out duplicate keys, control
   characters, trailing data and nesting deeper than 8.
2. Envelope: `schema` 1, integer `seq`, `issued_ms`, `ttl_ms` between 1 and 60000, `mode`
   one of `enqueue`, `replace` or `abort`, and at most 16 actions. No unknown fields.
3. **`seq` must be larger than the last one seen.** An old `seq` is *ignored*, not acked.
   `bridge_io` uses wall-clock milliseconds, so this survives game restarts.
4. The command hasn't expired, and isn't more than 5 s in the future.
5. The kill switch isn't engaged, and Tom is alive.
6. Each action: the op is on the whitelist, every field is known, typed and in range, and
   coordinates are within 300 tiles of Tom.

**Whitelist: 29 ops.** PLAN 2.5 listed 33. SCOPE_TRIM_v3 removed `repair_vehicle`,
`enter_vehicle`, `drive_to` and `sleep`, which are rejected as `out_of_scope:<op> (why)`.
Anything else is `unknown_op`.

**Statuses** in `ack.json` (`ack_seq`, `results`, and `recent` for the last 8 commands):

| status | meaning | terminal |
|---|---|---|
| `queued` | added to the game's action queue | no |
| `running` | the action's `start()` fired | no |
| `completed` | the op's **primary** action performed; or the op finishes at once (`idle`, `face`); reason `merged_by_vanilla` or `done_despite_stop` when the world shows it done (below) | yes |
| `failed` | with a reason: `stopped`, `dropped_from_queue`, `timeout` (180 s), `unreachable`, `square_not_loaded`, a precondition (`locked`, `not_carried:…`, `cannot_dig_here`…), `impl_error` | yes |
| `aborted` | `superseded` by a `replace`, by an `abort`, or by the kill switch | yes |
| `rejected` | validation failed: one entry for the whole command, with the reason | yes |
| `not_implemented` | validated, but the op isn't built yet (task 2.4) | yes |

**Which ops act, and how each was proven: see "Ops: live status" below.**

## Ops: live status (task 2.4)

Every op calls the same vanilla code a human's click does. That means the context-menu
function where one exists (`eatItem`, `applyBandage`, `equipWeapon`, `dropItem`,
`onDrinkFluid`, `walkToPlant`); otherwise the timed action that menu would queue. There are no
synthetic clicks, teleports or direct inventory edits. Melee goes through
`IsoPlayer:pressedAttack()`, the Java input path.

"Live" means `tools/ops_probe.py` or `tools/combat_probe.py` saw the **world** change in
`state.json`: an ack of `completed` with nothing changed counts as a FAIL. Test items came
from the server console through the supervisor's relay, which accepts only `additem` for this
user and `createhorde` of at most 3.

| op | vanilla path | live |
|---|---|---|
| `walk_to` | `ISWalkToTimedAction` | PASS: moved 3.0 tiles |
| `run_to`, `sprint_to` | walk + `setRunning` / `setSprinting` | PASS: 6 tiles, 3 runs each |
| `face` | `faceLocation` | PASS: direction E → W |
| `aim` | `setIsAiming` + face | PASS (ack only) |
| `idle` | none | PASS (ack only) |
| `say` | `processSayMessage` (NV3); the bridge enforces 3 s between messages | PASS (ack; NV3 proved delivery) |
| `emote` | `playEmote`, radial-menu names only | PASS (ack; it's an animation) |
| `equip` / `unequip` | `equipWeapon` / `unequipItem` | PASS: primary hand bat ↔ empty, 3 runs |
| `eat` | `eatItem` (opening recipe when the item is sealed) | PASS: apple 1 → 0, 2 runs |
| `drink` | `onDrinkFluid` (opening recipe when sealed) | PASS: 1.00 L → 0.00 L |
| `bandage` | `applyBandage`; picks the wound and the bandage itself | PASS: Hand_L bandaged, 2 runs |
| `transfer` | `dropItem` / `transferIfNeeded` / transfer action | PASS: nails 3 → 1, 2 runs |
| `drop_items` | `dropItem` per matching item | PASS: nails → 0, 3 runs |
| `craft` | HandcraftLogic → `HandcraftStartMultiple` (NV2 P6) | PASS: sheet → sheet rope, 3 runs |
| `search_container` | walk + `ZBBSearchAction`; contents arrive as a `container` event | PASS: real contents, 2 runs |
| `take_items` | walk + one transfer per match (filter, weight cap) | PASS: inventory +1, 2 runs |
| `open_door` / `close_door` | `walkAdjWindowOrDoor` + `ISOpenCloseDoor` / `ISOpenCloseWindow` | PASS: door state toggled, 2 runs |
| `climb_fence` | `walkAdjFence` + `ISClimbOverFence`; the bridge works out the direction | PASS: moved over, 2 runs |
| `climb_window` | `walkAdjWindowOrDoor`, then `ISRemoveBrokenGlass` if the frame is smashed and still glazed, then `ISClimbThroughWindow`; verified by Tom's square changing | **not proven**: no open window in range yet (stub-tested) |
| `smash_window` *(new)* | `walkAdjWindowOrDoor` + `ISSmashWindow` (vanilla `onSmashWindow`); for a window that's locked (`isLocked` / `isPermaLocked`), which `open_door` now refuses | stub-tested |
| `clear_glass` *(new)* | `walkAdjWindowOrDoor` + `ISRemoveBrokenGlass` (vanilla `onRemoveBrokenGlass`) | stub-tested |
| `till` *(new)* | `farmingPlot` (the dig cursor's object) → `ISPlowAction` | PASS: plot state `plow` |
| `plant` | `walkToPlant` + `ISSeedActionNew` | PASS: plot `seeded`, Carrots |
| `water_crop` | equip the water container + `ISWaterPlantAction` | PASS: plot water 0 → 20 |
| `harvest` | `walkToPlant` + `ISHarvestPlantAction` | refusal only (`not_harvestable_yet`); a real harvest needs in-game days of growth |
| `attack` | ticker: aim, wait for `isWeaponReady`, `pressedAttack`; walks to an unaware target up to 4 tiles away | PASS: 3 swings (probe run 3 + combat run 2); 3 trials skipped when no zombie came within 3.5 tiles |
| `shove` | ticker: `setIsAiming(false)` + `setDoShove(true)` + `pressedAttack` | PASS: 5 of 5 trials across 2 combat runs |
| `stomp` *(new)* | ticker: walk to a downed zombie (`isProne` / `isKnockedDown` / `isOnFloor`) until it's within 1.2 tiles, then shove (unarmed) or attack (armed). Vanilla's `CombatManager.calculateAttackVars` aims at the floor for a prone target by itself, so a shove becomes a stomp and a swing a ground hit. Ends `target_stood_up` if it gets up | stub-tested |
| `forage` *(new)* | `ISSearchManager:toggleSearchMode(true)`, then the nearest spotted forage icon as `ISForageIcon:doForage` does it: walkAdj (keepActions) + `ISForageAction`; `nothing_spotted` while none is; `search_mode_off:<why>` names the game's refusal (zombie close, running...). At level 0 an icon is spotted only within ~3 tiles after 2.5 s standing | **proven live** 2026-12-09 (Rosewood, try 27) + `tools/test_op_forage.py` |
| `build` *(new)* | B42 build entity: `ISBuildIsoEntity:new` + `tryBuild` (walk, `ISBuildAction`), e.g. `Campfire` (3 stones); state lists campfires as `vision.campfires` | **proven live** 2026-12-09 + `tools/test_op_build.py` |
| `dismantle` *(new)* | `ISDisassembleMenu.disassemble` (`canScrapObject`, `ISMoveablesAction` scrap); its walk clears the queue, so send it alone; furniture must be emptied first (`container_not_empty`) | **proven live** 2026-12-09 (shelves) + `tools/test_op_build.py` |
| `mechanic` *(new)* | `ISVehiclePartMenu.onUninstallPart` / `onInstallPart`, gated by `canUninstallPart` / `canInstallPart`; driving stays out of scope; a refusal names the check (`needs_recipe:Basic Mechanics` for seats, `missing_tools`, `locked_needs_key`...) | **proven live** 2026-12-09 (a van's battery) + `tools/test_op_mechanic.py` |
| `fire` *(new)* | campfire menu: `ISCampingMenu.onAddFuel` (wood before paper), `onLightFromLiterature` / `Petrol` / `Kindle` | **proven live** 2026-12-09 + `tools/test_op_boil.py` |
| `boil` *(new)* | a cookable pot of tainted water into a lit fire's container (`ISInventoryTransferAction`); Java's `InventoryItem.update` swaps TaintedWater for Water past item heat 1.6; asked again: `still_tainted`, then takes it back. Boilable = the `base:cookable` tag (what Java tests), so a pet water dish counts | **proven live** 2026-12-09 (a water dish, clean in 6 s) + `tools/test_op_boil.py` |

The skill routines (forage, build/dismantle, mechanic, boil water, farm) each have their own op
file (`ZBB_Ops<Routine>.lua`), their own stub test (`tools/test_op_<routine>.py`, sharing
`tools/op_harness.py`) and their own live probe (`ZB_PROBE=<name>` with `tools/skill_probe.py`).
The agent's routines for them are in `agent/skills.py` (`agent/test_skills.py`), off unless
`run_session --skills` names them. State adds `vision.vehicles` and, per inventory item,
`tainted` litres and `pot`.

### Multiplayer facts the live runs taught (each is now a test)

1. **Vanilla merges consecutive inventory transfers** into the first action. The later
   actions leave the queue without starting, so a group whose actions performed and none
   stopped is `completed` (`merged_by_vanilla`).
2. **Menu functions queue helpers around the real act.** For example, `onDrinkFluid` queues
   the opening recipe, then the drink, then `ISDryMyself`, which stops itself as a no-op.
   So each op names its **primary** action, and only that action decides the result.
3. **A consuming action can end with a client-side `stop()` after the server did the work.**
   This happened with eat, drink, bandage and plant: acked "stopped", yet the item was used.
   Each op supplies a `verify()` that reads the world: is the item gone, the water lower, the
   part bandaged, the plot seeded, the door open? If so, the op is `completed`
   (`done_despite_stop`).
4. **A spawned water bottle is sealed.** Drinking it needs the opening recipe, just as the
   "Open and Drink" menu option uses.
5. **Melee:** `DoAttack()` returns `false` for bare hands and bypasses the input path. The
   attack hook won't swing unless `isAuthorizeMeleeAction()`, which only the input/animation
   path sets. And `doShove` is recomputed from input every frame. So both melee ops go
   through `pressedAttack()`, and they run as per-tick tickers, not timed actions, because
   the attack hook clears the action queue when a swing starts.
6. **Spawned zombies are saved in the world.** A server restart never clears them. The
   supervisor's `--clear-zombies R` runs `removezombies -x -y -z -radius R -reanimated true`
   around Tom, and again after a far respawn. Deaths per run fell from 9–10 to 2–3.

## T0 reflex layer (PLAN 2.7): `ZBB_Reflex.lua`

**The invariant (PLAN 2.3): no decision with a deadline under 1 s depends on anything outside
the game's Lua tick.** The reflex layer runs at 10 Hz inside `OnTick`, never reads a file
(a test counts file calls across 50 fight ticks: zero), and never waits on Python. It keeps
Tom alive with no agent, no Ollama and no `cmd.json`. It acts only through
`ZBB.Cmd.runInternal`: the same validator and the same vanilla-path op implementations as an
agent command.

It has its own switch: `--reflex` (autorun `reflex=1`) or `zombie/reflex_enable.txt`. It works
with the bridge's file I/O off. The kill switch stops it too.

Priorities, evaluated every 100 ms, with the first match winning:

| # | condition | reflex |
|---|---|---|
Only zombies Tom can **reach** count as a fight (see the ops section).

| # | condition | reflex |
|---|---|---|
| 1 | a reachable zombie within 3 tiles (or 2+ standing within 6), and health < 35, or **3+ standing within 6**, or **flanked** (their unit vectors cancel: \|Σ\|/n < 0.55, about 120° or more apart), or 3+ hits in 5 s | **flee** through the middle of the widest gap between them, 9 tiles, preferring a square with a clear straight line; if cornered, fight |
| 1 | a standing zombie in reach, otherwise | **attack** it (by id) if a weapon is in hand, else **shove** |
| 1 | only a **downed** zombie within 4 | **stomp** it (unarmed) or ground-hit it (armed) |
| 2 | 4+ zombies within 6 tiles and health < 50 | **flee** before they arrive |
| 2b | none reachable, but one within 3 behind a **closed door** within 2.5 tiles of Tom | health ≥ 60, no standing zombie near, at most 1 behind it (2 if armed), door not locked or barricaded: **breach** (`open_door`, then the fight rules take over); otherwise **flee** from the door (every 30 s at most) |
| 3 | bleeding, nothing within 6, agent idle | **bandage** |
| 4 | thirsty / hungry (moodle ≥ 1), nothing within 6, agent idle | **drink** / **eat** (skips rotten food) |
| 5 | unarmed but carrying a weapon, nothing near, agent idle | **equip** |

**Precedence over the agent.** A fight or flight preempts the agent: its queued actions become
`aborted: reflex:<act>`, and its new commands get `rejected: reflex_active:<act>` until the
emergency ends. The housekeeping reflexes (3–5) never preempt it: they run only when its
queue is idle, with cooldowns of 10–20 s so a failure doesn't loop.

**Reaction latency** is measured per engagement: from the 10 Hz evaluation that first sees a
zombie inside 3 tiles, plus one period (100 ms) for the worst-case detection lag, to the
response being issued. It's reported in a `reflex` event and in `bridge.reflex_latency_ms`.
The first live run measured "since first close" on every repeat swing and reported 2765 ms for
a fight seconds old. That's fixed and tested.

**Live run 1** (`20261128_070335_s1`; 10 min; no agent; `createhorde 2` every 60 s):

| | result |
|---|---|
| lives, in in-game minutes | **54.6, 125.4**, and 40.2+ still alive at the end. PLAN 2.7 asks for ≥ 20. |
| reflex actions | 92 attacks, 206 shoves (unarmed after each death: the kit is lost), 36 flights; it also equipped the bat by itself |
| damage events | 84, which led to the "3 hits in 5 s → disengage" rule |
| ate / drank | no: hunger and thirst never reached a moodle in 4 in-game hours. The test-only `--reflex-test-stats X` triggers on the raw stat so a short run exercises them |

**Live runs 2 and 3**, after adding: disengage on hits, latency measured per engagement, an
engagement that starts mid-flee counted as already responding, and `--reflex-test-stats 0.04`:

| | run 2 (`…072005_s1`) | **run 3 (`…073434_s1`)** |
|---|---|---|
| lives, in in-game minutes | 46.8, 104.4, 22.2, 37.8+ | **183.6**, then 45.6+ still alive |
| reaction latency | 29 engagements, mean 204, max 625 ms (the mid-flee case, then fixed) | **11 engagements, all ≤ 100 ms** |
| damage events | 112 | **15** |
| reflexes fired | attack 42, shove 116, flee 14, bandage 4, eat 1, equip 1 | attack 17, shove 66, flee 7, eat 1, equip 1 |
| bridge errors | 0 | 0 |

**PLAN 2.7, judged on run 3:**
- **Survive ≥ 20 in-game minutes, Python off, moderate zombies: met.** Tom lasted 183.6
  minutes with no agent and two zombies every real minute.
- **React within 200 ms to a zombie entering 3 tiles: met.** Every engagement was within 100 ms.
- **Eat and drink on moodles: half proven.** Eating fired live, and bandaging fired 4 times
  in run 2. Drinking hasn't triggered live yet, because thirst never reached the test
  threshold; the drink op itself is proven live through the op probe.

## Kill switch (PLAN 2.8)

Creating `bridge_stop.txt` takes effect within one poll (250 ms). The action queue is cleared,
everything in flight becomes `aborted: kill_switch`, every new command is `rejected:
kill_switch`, and state shows `stopped: true` plus a `kill_switch` event. Deleting the file
releases it. PLAN 2.8 also names an in-game key and an admin `!bot stop`; neither is built yet.

## Tests

`tools/test_bridge.py` runs the real Lua under lupa, with the files loaded **in the game's
order** (shared/, then client/ alphabetically). It has 74 checks:
- 300 random JSON documents round-trip correctly
- 20 malformed documents are each refused with a reason
- **the 200-case fuzz corpus from PLAN 2.3: 200 of 200 rejected with a reason, zero Lua
  errors**
- the specific reasons are the right ones
- the full lifecycle: queued, running, completed, failed, never-started, replace, abort,
  old seq, all-or-nothing
- state fields and caps (40 of 100 zombies)
- the enable gate and the kill switch

A mutation check confirmed the suite fails if any of these is removed: the unknown-field
check, the range check, or the out-of-scope check.

## Live result: run `20261127_231842_s1`, probe 13/13

| check | result |
|---|---|
| 2.1 version logged | `ZOMBIE Bridge 0.1.0 (schema 1) loaded on server` and `... loaded on client` |
| B1 fresh state with core fields | pass |
| B1 rate | **3.8 Hz** (target 4; it was 3.0 before the scheduling fix) |
| B1 build cost | **mean 2.60 ms**, max 4 ms. Vision scan 2.1, self 0.3, inventory 0.1, world 0.1. NV1 measured 1.8–4.7 ms. |
| B2 rejections | `bad_json`, `out_of_scope:sleep (SleepAllowed=false on this server)`, `out_of_range:walk_to` |
| B3 `walk_to` | **completed, Tom moved 3.0 tiles in 2,586 ms** |
| B4 kill switch | seen in **250 ms** (PLAN 2.8: ≤ 500 ms; 174 ms on the previous run); a command while stopped got `kill_switch`; deleting the file released it |
| B5 reused seq | ignored, no new ack |
| bridge errors in the client log | **0** |

The first build of a session takes 17–36 ms. That's Kahlua warming up, and it doesn't happen
again.

## Found on the first live runs

1. **Load order.** The game loads `client/` files alphabetically, so `ZBB_Cmd.lua` ran before
   `ZBB_Json.lua`. Its load-time `local J = ZBB.Json` was `nil`, and every command poll
   errored, 231 times. The test had loaded the files in the order I wrote them, so it hid the
   bug. Fixed: every module shares one `ZBB.Json` table and looks helpers up at call time.
   The test now loads files exactly as the game does, and reproduced the bug before the fix.
2. **Build cost: a 16.7 ms mean on the second run.** The cause was a `pcall` plus a new closure
   around every engine call, including inside the 441-square scan, which runs over every object
   on every square: thousands per build. The fix is one `pcall` per section, with direct calls
   inside the loops, as NV1 did. Results are collected into a local list and emitted afterwards,
   so an error loses entries but never breaks the JSON (tested). The mean is now **2.60 ms**. The
   bridge reports a 40-build rolling average and max, plus per-section times, because a single
   millisecond-grained sample says little.
3. **The rate was 3.0 Hz, not 4.** The poll was scheduled at "now + 250 ms", so each tick's
   lateness added up. It's now scheduled from the previous slot, and resyncs after a stall.
