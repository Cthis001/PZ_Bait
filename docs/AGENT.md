# ZOMBIE agent runtime: LLM-free baseline (PLAN 3.1, 3.3, 3.4)

**Status 2026-11-28: built, tested offline, first live runs.** This is the baseline every
later tier falls back to, and what the weight tuner (4.6) optimises.

```
python tools/run_session.py --minutes 20 --bridge --reflex --clear-zombies 60 --during agent/runtime.py
python tools/agent_report.py learning/runs/<run_id>
python agent/test_agent.py
```

## Layers

| tier | where | rate | job |
|---|---|---|---|
| T0 reflex | in the game, `ZBB_Reflex.lua` | 10 Hz | fight/flee anything within 3 tiles, eat, drink, bandage, arm. Never waits on Python. |
| **T1 executor** | `agent/runtime.py` `Executor` | 2 Hz | sends a routine's next command, collects its ack, resends after a reflex rejection |
| **3.4 selector** | `agent/utility.py` | 1 Hz | 9 goals scored, with hysteresis |
| world model | `agent/world.py` | 4 Hz | containers seen and searched, cells visited, danger, blocked targets; saved to `world.json` |

## The 9 goals and their urgency (`agent/utility.py`)

`score = weight[goal] × urgency(features)`. The **9 weights** in `agent/weights.json`, one
per goal (SCOPE_TRIM_v3), are what CMA-ES tunes. The urgency functions are fixed, so tuning
moves behaviour only through the weights.

| goal | urgency | routine (`agent/routines.py`) |
|---|---|---|
| `find_water` | 3 × thirst; × 0.6 if water is carried | drink if carrying water, else loot for Water/Food |
| `find_food` | 3 × hunger; × 0.6 if food is carried | eat if carrying food and hunger > 0.1, else loot for Food |
| `heal_self` | 0.8 if an unbandaged wound and a bandage | `bandage` |
| `flee_area` | (zombies within 30 − 6) / 10, + 0.5 if health < 50 with a zombie within 10 | run 15 tiles along the away-vector |
| `fight_zombies` | 0.5 if 1–2 zombies within 10, armed, health > 60 | approach, then `attack`, up to 5 times |
| `loot_building` | 0.3 + 0.3 × (1 − stock), lower when the bags are full or nothing is unsearched | search unsearched containers, nearest first, and take Food/Water/Weapon/Bandage/Bag; else explore |
| `farm` | 0.25 if seeds are carried | harvest ripe → water dry → plant on a plow → till |
| `craft_item` | 0 (no useful recipe chosen yet) | none |
| `forage` | 0 (op not built) | none |

**Hysteresis.** The running goal is kept unless a challenger beats it by ×1.25 + 0.05, or the
routine ends. `flee_area` may always interrupt.

**Backoff.** After a routine fails, the same goal waits 3 s, doubling up to 30 s, unless
something else scores higher. PLAN 3.8 caps actions at 60 a minute.

## Contract with the bridge

- **Routines are generators.** They `yield` a list of bridge actions and receive the terminal
  ack. How an op is carried out (walking adjacent, vanilla actions, MP quirks) is the
  bridge's business.
- **A `rejected: reflex_active:*` ack never reaches a routine.** The executor waits 1 s and
  resends the same command.
- **A goal change aborts the in-flight command**, but only if it's still in flight. A
  satisfied need can switch goals before the ack is read.
- **Logs:** `agent.jsonl` gets goal changes with all 9 scores and the features, every
  command and ack, routine endings, and a summary every 10 s.

## Tests (`agent/test_agent.py`)

A fake bridge plays a tiny world: searchable and lootable containers, drinkable water, a
reflex layer that sometimes rejects commands, and a mode that never acks. The tests check:
- the selector's choice in each situation, that a zero weight removes a goal, and hysteresis
- loot order and the filter
- the explore fallback, avoiding blocked targets, and backoff
- reflex rejections being transparent to routines
- timeouts, and aborting on a goal change
- the flee direction
- the world model reloading across a restart

Mutation checks confirm the suite fails when hysteresis, the reflex retry, the abort, the
weights, the searched-marking or the flee direction is removed.

## Live run 1 (`20261128_080604_s1`, 20 min): survived, achieved nothing

0 deaths, and 1,077 commands. **1,067 of 1,076 walks ended `failed: stopped`**, and **0 kcal**
were acquired. Two causes, both fixed and now tested:

1. **The game's `isExplored` flag means "loot generated", not "Tom looked".** All 64 containers
   in view read `searched`, though 52 held items (a counter with 10, a dresser with 7), so
   nothing was ever searched. The world model now marks a container searched only from
   Tom's own `container` events.
2. **Blind exploring.** Points 15 tiles out were mostly unreachable, and each failure was
   retried every second. Exploring now targets real places first (a door in view, then a
   container, in an unvisited cell), remembers failed targets, and backs off after a
   failure.

## Live run 2 (`20261128_083055_s1`, 20 min): the baseline loots

| | run 1 | **run 2** |
|---|---|---|
| commands / min | 54 | **18** |
| container searches / takes | 0 / 0 | **38 / 15** |
| kcal looted (raw) | 0 | **10,104** |
| acquisition rate, life 1 (kcal/day, frozen formula) | 0 | **1,790.75** (1,655 kcal credited after death losses, plus 135.8 water) |
| deaths | 0 | 1 |
| goal time (min) | find_food 14.5, loot 4.9 | loot 10.5, fight 4.3, water 3.4, food 0.7, flee 0.6 |

**What it exposed, now fixed:**

- **30 bare-hand attacks** (`no_weapon_shoved_instead`) while a weapon sat in the bag. The
  reflex layer arms Tom only when the agent is idle, and it never was. `fight_zombies` and
  `loot_building` now equip a carried weapon first (tested).
- **22 searches `dropped_mid_group`.** The walk to the container stopped, because it was
  unreachable, and vanilla dropped the rest of the queue. The bridge now reports this as
  `unreachable (walk stopped)`.

Also seen: 108 `reflex_active` rejections were absorbed by the executor and resent, never
reaching a routine. That's the T0/T1 split working as designed.

## Live runs 3 and 4: water from the world, doors

**Run 3 (`…103305_s1`) regressed.** It spawned in a block where 31 of 32 containers sat behind
closed doors (`unreachable`). Nothing in the bridge could supply water except loot, and
`find_water` failed 24 times. Fixes, all tested:

- **The state lists water sources** (`vision.water`: sinks, toilets and barrels via
  `IsoObject:hasWater()`, with litres and tainted). The world model remembers them.
- **`drink` with x/y/z drinks straight from a source**, through vanilla's
  `ISWorldObjectContextMenu.onDrink`. A new op, **`fill_water`**, fills a carried container
  through `onTakeWater`. Tainted sources are refused unless `allow_tainted` is set. Both
  ops confirm the result in the world: thirst down, or the container's water up.
- **`find_water`** drinks carried water first, then the nearest clean source (and tops up a
  bottle there), and only then loots.
- **The loot routine**, when a container is `unreachable`, opens the nearest closed, unlocked
  door within 10 tiles of it and searches once more.

**Run 4 (`…110319_s1`):** 50 successful searches (the most so far), 9 takes, 3,317 kcal
credited in life 2, two drinks and one door opened for a container, 228 commands in 20
minutes, one death. Still weak: 30 searches unreachable, because the doors were locked or
themselves unreachable (2 of 3 door attempts failed); and 41 takes matched nothing.

| run | searches ok | takes | kcal credited (best life) | deaths | commands |
|---|---|---|---|---|---|
| 1 | 0 | 0 | 0 | 0 | 1,077 |
| 2 | 38 | 15 | 1,655 (rate 1,790/day) | 1 | 364 |
| 3 | 1 | 1 | 0 | 0 | 69 |
| 4 | **50** | 9 | **3,317** | 1 | 228 |

## Soak 1 (`20261128_124314_s1`, 180 min): failed, three causes, all fixed

9 deaths and 0 kcal credited. Tom never survived 3 in-game days.

1. **Life 1 died of thirst after 65 minutes.** Tom began on a highway at 11117,9451, about
   350 tiles east of Muldraugh, with no building in view. Blind exploring picks the
   least-visited direction, which was always further east, away from town. `find_water`
   ran for 61.5 minutes and failed 96 times. **Fix:** before going blind, exploring heads
   20 tiles at a time toward a remembered unsearched container, else toward the nearest
   town. Muldraugh's anchor (10769, 10192) is the median of all 646 containers seen in every
   run so far.
2. **The supervisor's zombie clearing ran out.** It cleared again whenever Tom walked 30
   tiles, so the highway walk used all 12 clears. The 8 respawns in Muldraugh got none, and
   4 of them died within 3 minutes. **Fix:** it now clears at the start and after each
   respawn only (up to 40).
3. **The agent crashed after 84 minutes.** `os.replace` onto `cmd.json` raised WinError 5
   while the game had the file open, and Tom ran on reflexes alone for the last 96 minutes.
   **Fixes:**
   - The write retries up to 40 times.
   - A failed send is resent like a reflex rejection instead of leaving the routine waiting
     forever.
   - A tick that raises is logged and the loop carries on.

All three are covered by new tests in `agent/test_agent.py` (41 checks).

## Soak 2 (`20261128_155024_s1`, 180 min): 24 deaths in fights

The soak 1 fixes held. Tom stayed in Muldraugh, searched 324 containers and looted
2,000–3,000 kcal in several lives. The agent ran all 180 minutes with no error. But he died
24 times, mostly while fleeing, a few minutes after each respawn. The last life was still
alive when time ran out, with 1,119.5 kcal credited.

- **The respawn clear never fired.** Only the start-of-session clear ran, plus one more at
  138 minutes. The run script waited to see `dead=true` in `state.json` and never did. Each
  death also leaves a risen Tom near the spawn, so the area got worse with every life.
  **Fix:** a respawn is now the mod's `deaths` counter going up. The clear waits for a
  `state.json` written more than 5 s after the death, so it clears around the new body,
  not the old one.
- **The reflex layer was in control most of the time.** It rejected 987 `attack` commands
  with `shove` and 780 searches, and Tom shoved bare-handed 60 times. In Muldraugh at
  natural density, the baseline can't hold its ground. That's a real limit of this layer,
  not a harness bug.

## Combat and windows, from watching soak 3 (built, offline-tested, not yet live)

These fix four things seen while watching soak 3. Details are in BRIDGE.md.

- **Downed zombies get stomped.** A new `stomp` op walks to a knocked-down zombie and stomps it,
  or ground-hits it when armed. The reflex layer uses it once no standing zombie is in reach,
  and `fight_zombies` uses it for a `prone` target.
- **Flee when surrounded or flanked.** Tom now runs from 3 or more standing zombies within 6 tiles
  (it was 4), and from zombies on opposite sides even if there are only 2. He runs through the
  widest gap between them rather than along the average away-vector, which could lead past one.
- **A zombie behind a closed door is not a fight.** The reflex and the agent count only zombies
  Tom can reach in a straight line with no wall, closed door or window in the way.
  - **Healthy, with at most 1 zombie behind the door (2 if armed):** Tom opens the door and fights.
  - **Otherwise:** he moves away from the door, so the agent can get back to eating and looting.
- **Windows.**
  - **When to use one:** a container can't be reached and the nearest door is locked or no use.
  - **Which window:** an open or already-smashed one first, then a closed one (try to open it),
    then a locked one (smash it).
  - **Before climbing:** the broken glass is always cleared from a smashed frame. `climb_window`
    clears it by itself too.

Tests: 49 agent checks and 209 bridge checks pass. Each of the 8 new behaviours was removed in
turn, and each removal made the suite fail.

**Live check (`20261128_220002_s1`, 30 min, Muldraugh):** every new behaviour fired.

| reflex decision | count |
|---|---|
| stomp a downed zombie | 14 |
| flee, 3+ standing zombies | 23 |
| flee, flanked | 4 |
| open the door and fight | 1 |
| move away from a door | 1 |
| attack | 45 |
| shove | 1 |

- **Windows:** two windows were smashed, cleared of glass (confirmed in the world) and climbed
  through, and both containers were then searched. One window was opened and then refused
  `window_closed`.
- **Overall:** 1 death, and 155 containers searched.

**Overloading, fixed (offline-tested; live check pending).** The losses on death showed what
the old loot tags took. `Weapon` matched every HandWeapon, including spoons (MaxDamage 0.1,
ConditionMax 3) and pans (0.5). `Bag` matched every container item: sewing kits, toolboxes,
lunchboxes.
- **Weapon tag:** a melee HandWeapon with MaxDamage ≥ 0.7 and ConditionMax ≥ 8. That's a
  kitchen knife and up (game scripts 42.22.2). The reflex layer arms Tom with one of these first.
- **Bag tag:** a container Tom can wear (`canBeEquipped`, such as a back bag).
- **Take only what's still needed:** no second weapon, no second bag. `max_weight` is set to
  the room Tom has left, and the take is skipped below 0.3 kg of room.
- **Drop junk first.** Above 85 % of the carry limit, the loot routine drops junk, heaviest
  first, until Tom is at 70 %. It never drops anything worn or held, water, bandages, the best
  weapon or the first bag. Food goes only past 4 items, and last. The bridge's `drop_items`
  also refuses worn items, and `state.json` lists them as `"in": "worn"`.
- Looting is no longer held back when Tom is overloaded, because the routine starts by
  dropping.

**Live check (`20261128_235555_s1`, 25 min, fully unattended):**
- **Overloading is fixed.**
  - Tom made one junk drop: a fillet knife, tin opener, small handle and a soda, 2.1 kg.
  - After that, no take failed for lack of room (10.6 kg free). The run before had 140 such
    failures.
- **The stomp loop is new.** In minutes 17–18 there were 109 stomps, about one a second, and
  health fell from 89 to 30. Tom died once.
  - **Cap:** after 6 blows on the same downed zombie within 15 s, the reflex leaves it alone
    for 10 s.
  - **Logging:** each finished reflex action now emits a `reflex_end` event with its status,
    reason and duration. The agent logs these, so the next run will show why the stomps
    weren't killing.
- **Water failed** 31 times. Life 1 spawned in north Muldraugh with 10–14 zombies within 30
  tiles, and the reflex layer kept rejecting the agent's walks. No water source was in view.

**Harness fixes found on the way:**
- **Join with no living character.** Tom died in the last seconds of one session. On the next
  join, the server had no character for him and showed the spawn-region screen, where the
  client sat for 10 minutes. The autorun mod now fills in the main menu's creation screens
  with Tom's build, then checks the build in game.
- **No second connect.** The game reloads Lua partway through a connect. That reset the "join
  tried" flag, and the mod connected a second time. The status file now prevents that.
- **Click to start after creation.** The run script now clicks through the "press any key"
  screen once creation has been accepted. Before, it counted `creating` as in game, so it
  stopped clicking and started its session clock about 9 minutes early.
- **Leftover state file.** The agent quit after 60 s on the previous run's `state.json`, before
  Tom had spawned. It now acts only once the file changes, and stops after 20 minutes if it
  never does.

**Still open:**
- **Bags are carried, not worn.** Wearing a back bag would raise the carry capacity; that needs
  a `wear` op.
- **The one window refusal.** That window was opened and still refused `window_closed`. The
  cause isn't known yet.

## Stomp-cap live check (`20261129_074742_s1`, 30 min)

- **The cap works.** There were 10 stomps in the whole run (at most 6 in one minute), against
  109 in 2 minutes the run before. They ended `stomp` 6 times, `target_dead` 2 and
  `never_reached_downed_target` 1.
- **2 deaths, both while fleeing.** Health went 100 → 0 in about 30 s at minute 7, and
  62 → 23 → dead at minute 16. Two causes:
  - **Unreachable flee squares.** 36 flees ended `failed stopped` about 100 ms after they
    started. Vanilla `ISWalkToTimedAction` stops when the pathfinder fails, and the reflex chose
    the same square again up to 10 times in a row. (Checked in the game files and ruled out:
    `stopOnAim` defaults to false for walks, so aiming doesn't stop them.)
  - **Jogging from fast shamblers.** Flee used `run_to`, but itchy runs fast shamblers
    (Sandbox `ZombieLore.Speed = 2`). The 9-tile jogs "completed" every 5 s while the crowd
    kept up.
- **Fixes:**
  - Flee now uses `sprint_to`, falling back to `run_to` at the endurance moodle level 2 or above.
  - A flee that fails within 1 s bans its square for 8 s.
  - Flee candidates add a 5-tile hop and ±135° turns.
  - `reflex_end` now reports its duration as `dur_ms`; `S.event` was overwriting `ms` with the
    timestamp.
  - All of this is offline-tested (both mutations caught) but not yet live.
- **Loot noise.** 150 or so `take_items` acks failed `nothing_matched`, which is the filter
  working, but each one counts as a failed `loot_building` (12 ok against 29 failed).

## Flee-fix live check (`20261129_083412_s1`, 30 min)

- **0 deaths, and health stayed at 100 the whole run.** But Tom spawned in a quiet area and no
  flee triggered, so the sprint and square-ban fixes still haven't run live.
- **Stomps stayed capped:** 38 in the run, at most 7 in a minute. 31 ended `ground_hit` (he
  was armed), 2 `target_dead`, 1 `target_stood_up` and 2 `never_reached_downed_target`.
- **Looting:** 241 of 291 known containers searched.
- **Food churn, found and fixed.** Food was never capped when looting, so Tom took it and then
  dropped it again: 7 drops, 43 items, 18.5 kg, fresh meat among them. Now `take_tags` stops
  looting food at `FOOD_CARRY = 8` items (twice the 4 kept), and a take asks for at most enough
  to reach 8 (minimum 2). Offline-tested; the mutation is caught.

## Food-cap live check (`20261129_091153_s1`, 30 min)

- **The food churn is gone:** 2 drops in the run (3.8 kg), against 7 drops (18.5 kg) before.
  No zombie came near and no flee or stomp ran, so the flee fix still hasn't run live.
- **1 death, not from zombies.** Health drained from 100 to 0 over minutes 18–25 with no zombie
  in view and no fight reflex. Life 1 carried raw sausage, a dead mouse, 6 cockroaches and 4
  maggots, and the eat reflex had run 6 times (the last at about 15 minutes). Its only check was
  `isRotten`. Sausage, Chicken and DeadMouse are `DangerousUncooked = true` in `food.txt`, and
  eating them raw causes food sickness. The summaries didn't log sickness, so this is the likely
  cause but it isn't proven.
- **Fixes:**
  - `O.safeFood` means not rotten, not `isbDangerousUncooked() and not isCooked()`, and not
    `isPoison()` or `getPoisonPower() > 0`. (Methods checked with javap on
    `zombie.inventory.types.Food`.)
  - `O.grimFood` means `getUnhappyChange() >= 10`, i.e. bugs.
  - The eat reflex picks safe, non-grim food first, then safe grim food, and names the item in
    its event.
  - The `eat` op eats only a safe copy of the item and otherwise fails
    `unsafe_food (rotten, raw or poison)`.
  - The loot Food tag takes safe, non-grim food only.
  - In the state, `food` is true only for safe food. Unsafe food gets `unsafe_food`, so
    `junk()` can drop it.
  - The stats now include `food_sickness` and `poison`, and the agent summary logs sickness,
    food sickness, poison and zombie infection.
  - Offline-tested: 7 new checks, and the mutation fails 6 of them.

## Safe-food live check (`20261129_095713_s1`, 30 min)

- **Safe food works.** All 10 items eaten were packaged or canned (crisps, canned corn,
  peas, pineapple, mac and cheese and so on). Sickness, food sickness and poison stayed at
  0 all run.
- **1 death, in a fight at minute 28.** There were about 20 swings for 1 kill. After he
  started taking hits, Tom fled (2 flees ended `stopped` after 1.2 s and 2.9 s; 2 completed in
  4.6 s and 7.3 s). Health still fell from 97 to 0 in about 20 s, and zombie infection reached
  0.26 (a bite).
- **Root cause: Tom has never actually run.** javap on `IsoPlayer.update` shows that each tick
  it calls `setRunning(false)` and `setSprinting(false)`, then sets them from `InputState`
  (the keyboard). The flags `run_to` and `sprint_to` set once were overwritten on the next
  tick, so every flee so far was a walk away from fast shamblers. (The old BRIDGE "PASS" for
  `run_to` / `sprint_to` only showed that the flag was set.)
  - `UpdateInputState` copies `isForceRun` / `isForceSprint` into the input state. Those are
    `CharacterInputComponent` methods, exposed as default methods on IsoPlayer.
  - `update()` clears both force flags on any tick with no move direction.
- **Fix:**
  - `walkWith` registers `O.boost`, and `ZBB_Main` calls `O.applyBoost` every tick, which sets
    `setForceRun` / `setForceSprint` again while the walk lasts. It's cleared when the walk ends
    or stops, by the kill switch, or after `BOOST_MS = 20000`.
  - `reflex_end` now records `moved` (tiles), so flee speed can be measured live.
  - Offline-tested: the mutation that drops the per-tick re-assert is caught. **Whether
    force-run takes effect while pathfinding is not yet verified live.**

## Force-run live check (`20261129_104409_s1`, 30 min)

- **Flees now cover ground.**
  - Fresh, completed flees: 8.5–9 tiles in 2.4–3.7 s, about 2.3–3.0 tiles/s. In minutes
    8.2–9.2 Tom escaped a crowd repeatedly and stayed at 100 health.
  - Later flees were slower: 9 tiles in 5.8–6.5 s, about 1.4–1.6 tiles/s, which fits the switch
    to a jog when tired.
  - No pure-walk baseline was measured, so "sprinting" is inferred from the 2× speed
    difference, not proven.
- **False flee failures.** 37 flees ended `failed stopped` after exactly one tick with 0 tiles
  moved, up to 11 in a row. Every streak started right after an attack: a walk queued while the
  swing animation is still playing gets stopped on its first tick. Each failure also banned a
  good flee square, so once all candidates were banned Tom was "cornered" 25 times and fought.
  At minute 9.6 health went 100 → 51 → dead within seconds.
- **Fix:** `R.swinging(p)` checks `isAttackStarted`, `isPerformingAttackAnimation`,
  `isPerformingShoveAnimation` and `isPerformingStompAnimation`. While it's true, a wanted flee
  waits a tick instead of queuing a doomed walk. Offline-tested; the mutation fails 3 checks.
- **Food:** sickness 0, no unsafe food eaten. But `find_food` ran 8.4 minutes and failed 9 of 9
  times, nearly all with `nothing_matched` (on this map, the food left is mostly what the safe
  filter skips).

## Swing-wait live check (`20261129_112426_s1`, 30 min)

- A quiet run with 0 deaths. Zombies were cleared within 60 tiles, so no flee ever triggered
  and the swing-wait fix went untested.
- 11 stomps, at most 6 a minute. Sickness stayed 0. Health stayed at 90 the whole run.
  `find_food` failed 7 of 9 times.

## No-clear live check (`20261129_143507_s1`, 30 min, `--clear-zombies 0`)

- **Swing-wait holds.** There were 0 quick (< 1 s) flee failures, against 37 in the
  force-run check.
- **2 deaths, both while standing in a fight.**
  - **Life 1 (minute 15):**
    - At minute 13.8, `flee_area` started as 9–11 zombies came within 30 tiles.
      `heal_self` (score 0.8) took over one second later, and Tom stood bandaging.
    - T0 swung about 20 times, then 4 swings in a row `swing_never_started`.
    - `taking_hits` fired at 83 health. A flee lasted 15.5 s and moved 0.1 tiles, and Tom
      died within 20 s.
  - **Life 2 (minute 20):**
    - Tom was unarmed and shoving.
    - Health drained steadily, 100 → 39 over 2 minutes, about 0.35 a second. No eval-to-eval
      drop reached 0.5, so `taking_hits` never fired. Low-health flee waits for < 35.
    - Meanwhile more than 20 shoves and stomps failed `swing_never_started`.
    - Flees started at 39 health and completed, but at only 0.7–0.85 tiles/s.
- **Fixes (offline-tested; each mutation caught):**
  - **`health_draining` flee:** losing ≥ 8 health inside 20 s with a zombie engaged triggers
    a flee, then the history resets so it's one flee per drain. The old "3 hits" test now
    uses 2-point hits, since two 5-point hits already trip the drain rule.
  - **`cant_swing` flee:** 3 swings in a row that never start, with a zombie close, trigger a
    flee. A swing that completes resets the count.
  - **Diagnostics:** `O.pose(p)` adds hit reaction, knockdown, bump, getting-up, sit,
    grapple, state and endurance to every `swing_never_started` reason and to every failed
    flee's `reflex_end` (as `pose`). The cause of the stuck fights is still unknown; the next
    run will show it.
  - **`heal_self` defers:** its score drops to 0.1 when a zombie is within 10 tiles or more
    than 6 are within 30.
- Food was safe: dog food, sugar cubes and chocolate, with sickness 0. Zombie infection
  reached 1.58 in life 1 (it was bitten).

## Soak 4 (`20261129_153729_s1`, 180 min): 6 deaths (soak 2: 24)

- **Results:**
  - Deaths came at minutes 4.5, 21.7, 32.6, 50.8, 128.8 and 176.8. Life 5, armed, lasted
    78 minutes (50.8–128.8).
  - Tom searched 432 of 653 known containers.
  - 3385 attacks completed.
  - 178 flees completed, at a median 2.15 tiles/s (max 3.3). Only 8 flees failed in under a
    second, and never two in a row.
  - Sickness stayed 0 and every food eaten passed the safe filter.
- **Unarmed is what kills.**
  - Tom was unarmed from minute 4.5 to 64.5, and 4 of the 6 deaths were in fights where he
    could only shove.
  - The containers he had already searched held a crowbar, 2 hammers, 2 ball-peen hammers, a
    club hammer, 2 kitchen knives, a shovel and 3 planks. He had passed them over while armed,
    and never went back once he was unarmed.
- **The pose diagnostics answered the stuck-fight question.**
  - Every failed flee (13) and every swing that never started (15) carried
    `hitReact=Bite / BiteLEFT / BiteRIGHT / BiteDefended`.
  - The bite animation holds Tom, and anything queued during it dies. Knockdown, bump,
    getting up, sit and grapple were never set.
- **Life 2: bled out.** Tom was wounded with 0 bandages and unarmed, chased by one zombie.
  Health went 100 → 0 over 10 minutes while he fled every 6 s.
- **Life 5: exhausted.** Endurance moodle was 4 when a bite at 95 health killed him; both
  flees failed in the bite reaction.
- **Fixes (offline-tested; each mutation caught):**
  - **Bite wait:** `R.hitReacting(p)` (`hasHitReaction`). While it's true, T0 starts nothing,
    neither a flee nor a swing, and acts when it clears. The wait is capped at 3 s so a stuck
    flag can't freeze T0.
  - **Weapon memory:**
    - The search event now counts the real weapons in each container (`weapons`).
    - `World.known_weapon` finds the nearest one within 80 tiles.
    - `loot_building` starts with `fetch_weapon` when Tom is unarmed. It takes the weapon
      from that container, walking there first if the square isn't loaded, then forgets the
      container whatever the result.
- **The "armed" life 5 was stuck, not surviving.**
  - From minute 67.9 to 125.3, T0 swung 3230 times at one zombie without a break. Every swing
    completed, Tom stayed at 100 health, and the zombie never died.
  - The agent's 1000+ commands were all rejected `reflex_active`.
  - It began right after Tom climbed in through a window: the two were on opposite sides of
    something `reach()` doesn't see, so no blow landed on either side.
  - It is the same thing the user saw earlier, when moving Tom closer freed him.
- **Fix, futile target:**
  - After 15 completed swings at one target with no hit taken, T0 leaves that zombie alone
    for 60 s and logs a `give_up` / `futile_target` reflex event.
  - The state reports that zombie `reach: false`, so the agent doesn't attack it either.
  - Any hit Tom takes lifts every ban.
- **Bandages from cloth (user request):**
  - **Rag tag:** a sheet (`base:sheet`) or unworn cotton clothing (`base:ripclothingcotton`).
    These are the items the hand-only recipes `RipSheets` (10 `RippedSheets`) and
    `RipClothing` accept. Bloody clothing gives `RippedSheetsDirty`, which still has
    CanBandage but only BandagePower 0.5. Denim and leather need scissors or a knife and
    aren't counted.
  - **Looting:** cloth is looted until Tom carries 4 bandages or 2 rippable items.
  - **Corpses are containers:** in the vision scan (`type: corpse`) and in take/search, so a
    killed zombie's clothing gets looted.
  - **New `rip` op:** a sheet first, else clothing, through the proven craft path.
  - **New `take_curtain` op:** vanilla `ISRemoveSheetAction`, which gives a Sheet. Windows
    report `curtains`.
  - **`heal_self` with no bandage:** rip carried cloth. With no cloth, take down curtains in
    view, then rip.
  - **`loot_building`** makes bandages after looting when none are carried and no zombie is
    in view. `heal_self` now scores when Tom has rags but no bandages.
  - **Not yet verified live:** whether MP sends a corpse's inventory before it's opened, and
    whether the craft path picks the right cloth.
- **Still open:** exhaustion isn't handled.

## Footwork and hit detection (user requests; offline-tested, not yet live)

- **Hit detection.**
  - `CombatManager.attackCollisionCheck` (javap 42.22.2) runs on the attacking client, also
    in MP, and ends with `setLastHitCount(<targets hit>)`.
  - The swing ticker sets the count to −1 before each swing and reads it when the swing ends,
    giving `r.hits`. −1 means no collision check ran, 0 a miss, and 1 or more a hit.
  - `reflex_end` now carries `hits` and `hp_lost` (health lost during the action).
  - `OnWeaponHitXp` would also report hits, but it's skipped when `GameClient.client`.
- **Misses (the user's rule):**
  - 6 swings in a row at one zombie with no hit → `sidestep` (1.6 tiles, still facing it),
    then re-engage.
  - 6 more misses → `give_up` / `misses`: the zombie is banned for 60 s, so T0 retargets the
    next one or the agent loots or leaves. Tom also does a `back_off` (3 tiles) facing it.
  - Any hit resets the count, and a hit Tom takes lifts the ban.
  - The 15-swing rule stays only as a fallback for when the hit count is unknown.
- **Facing (never turn his back):**
  - `PathFindBehavior2.update` skips turning the walker while `isAiming()`, so a walk made
    while aiming is a strafe or backpedal.
  - **New `step_to` op `{x,y,z,face}`:** while the walk lasts, `O.applyBoost` re-asserts
    `setForceAim`, `setIsAiming` and `faceThisObject(face)` every tick, and releases the aim
    at the end. `reflex_end` reports `faced`, the dot product of Tom's forward vector and the
    direction to the zombie.
  - A zombie at a door Tom won't open used to trigger a sprint away; now he backs off facing
    it.
  - The emergency flee (crowd, low health) still sprints.
- **Two zombies (`line_up`):** flanked by exactly two, armed, with health ≥ 50, Tom steps
  2.5 tiles off the line between them, on the side he already stands. That puts both in
  front. If he's flanked again within 4 s, he flees. A crowd (3 or more) still means flee.
- **Dodge:**
  - `IsoZombie.isAttacking()` is true in `AttackState` and `AttackNetworkState`. The bite
    lands later, at the animation's `AttackCollisionCheck` event.
  - A zombie within 2.2 tiles that starts attacking Tom (its `getTarget()` is Tom) → `dodge`:
    a sidestep facing it, once per attack (1.5 s cooldown).
  - No dodge while Tom is mid-swing, in a bite reaction, or fleeing.
  - Checked every 100 ms eval.
- **Footwork isn't cut short:** a step under way (sidestep, back off, dodge, line up) isn't
  interrupted by a swing, only by a flee.
- **Unknown until a live run:**
  - whether a forced aim really strafes under the pathfinder in MP (`faced` will show it);
  - how long the zombie's wind-up is against a 100 ms eval;
  - whether the server, which decides the bite, sees Tom's step in time;
  - whether a miss really resets the hit count to 0.

### Watched live in the footwork check (`20261129_195558_s1`); fixes offline-tested

- **Swinging at the air.** 24 of 27 shoves missed (`hits = 0`). T0 shoves at any zombie
  within 3 tiles, but the shove only targeted one within 2.0, so most shoves had no target
  and went wherever Tom faced. The user saw him step out of a door with a zombie on his
  left and swing straight ahead.
  - **Fix:** the shove targets the nearest reachable zombie within 4 tiles. Shove and weapon
    alike now get within reach (1.4 tiles for a shove, 2.0 for a weapon), stepping in after
    0.5 s.
  - Every swing also waits until Tom faces the target (`O.facing`: within 30°), turning for
    at most 0.8 s.
- **No stomp after a knockdown.** Every stomp ended `never_reached_downed_target` after
  4 s, with 0.1–0.2 tiles moved, and the zombie got up. The walk was queued while the shove
  that dropped it was still playing, so it died at once and was never retried.
  - **Fix:** the stomp waits out the swing animation and melee delay, then walks next to the
    zombie (`walkAdj`). If the walk ends short, it walks again (up to 3 tries).
  - A pending sidestep waits while a zombie is down: stomp first.
- **The window, glass cleared but never climbed.** `clear_glass` worked, but the action left
  the queue untracked, so the bridge reported `dropped_from_queue`. The routine blocked the
  window and walked back to the locked door.
  - **Fix:** queue-drop handling now asks the op's `verify()`, allowing 1.5 s for the
    server's change to arrive, giving `completed done_despite_drop`.
  - `enter_window` also trusts the state's `glass_removed` over a failed ack.
- **Dirty bandages (user).** `ISApplyBandage:complete` gives a bandage whose type contains
  "Dirty" a life of 0: it stops bleeding and heals nothing.
  - **State:** body parts report `bandage_dirty`, and dirty items in the inventory report
    `dirty`.
  - **`bandage`:** uses a clean bandage first, and a dirty one only to stop a bleed. With
    `replace: true`, it takes the useless bandage off (vanilla `ISApplyBandage(nil, part,
    false)`) and puts a clean one on.
  - **`heal_self`:** bandages open wounds, then swaps dirty bandages, ripping cloth first if
    no clean bandage is carried. It scores 0.6 when calm.
  - Bandage counts for looting count only clean ones.
  - Washing dirty rags (they carry `base:canbewashed`) isn't built yet.

### Footwork checks, live

- **Check 1 (`20261129_195558_s1`, old swing code, 0 deaths):** 3 of 27 shoves hit, and
  every stomp approach died. The fixes above came from it.
- **Check 2 (`20261129_203251_s1`, with those fixes, 5 deaths):**
  - **Shoves:** 50 of 58 completed shoves hit (`hits = 1`), against 3 of 27 before.
  - **Stomps:** 20 landed (`hits = 1`).
  - **Cloth:** curtains came down twice (`done_despite_stop`), cloth was ripped 3 times, and
    there were no unsafe-food or cloth errors.
  - **Weapons still missed:** 7 of 9 armed swings had `hits = 0`. Tom swung from up to
    `MELEE_REACH` 2.0 tiles, while the weapons reach 0.9–1.3 (kitchen knife 0.9, hammer 1.1,
    bat and crowbar 1.25, plank 1.3).
    - **Fix:** `O.weaponReach` = 90 % of the held weapon's `getMaxRange`.
  - **Dodge doesn't work here:**
    - 15 of 22 dodges ended `stopped`, with 0–0.1 tiles moved and 0.2–4 health lost. On the
      MP client the zombie shows `isAttacking` only as its blow lands; Tom is already in the
      hit reaction, and the step dies.
    - Each dodge also cancelled Tom's own shove.
    - **Turned off** (`R.DODGE_ON = false`). The code and tests stay.
  - **The deaths:**
    - All 5 lives were unarmed against groups: 23 crowd flees.
    - Flees completed but cost health: 12, 11, 21 and 37 points lost during flees of
      3–9 s, as fast shamblers caught him.
    - One life bandaged at 44 health with zombies about 7 tiles away and was dead 10 s later.
      **Fix:** housekeeping bandaging now needs no zombie within 12 tiles (`R.BANDAGE_SAFE`).
- **Check 3 (`20261129_212252_s1`, weapon reach + dodge off, 2 deaths):**
  - **Weapon swings: 26 of 26 hit**, against 2 of 9 before. The longest no-hit streak was 2,
    and the miss rule never had to fire.
  - The armed life (minute 4–30) stayed at 100 health with 43 attacks and 74 stomps.
  - **Both deaths were in the first 4 minutes.** Tom had no weapon and no bandages, near a
    spawn crowd (8 and 13 zombies within 30 tiles). In life 1 every completed flee cost a
    steady 7.8 health per ~3.8 s, about 2 per second: an untreatable bleed while fleeing
    fast shamblers.
  - **Facing failed on the longer walk.** Both back-offs (2.4 and 2.8 tiles straight back)
    ended facing away (`faced` −0.98 and −0.93); the 1.3–2.0-tile sidesteps had kept facing.
    `IsoPlayer.update` re-derives aiming from input and `UpdateInputState` can clear
    force-aim, so over a longer walk the pathfinder turns him.
    - **Fix:** a back-off is now 2 steps of 1.6 tiles, re-facing between them.
    - Each step's `reflex_end` reports `face_min`, the worst facing seen during the walk.
    - A pending back-off is dropped once that zombie is reachable again (the door opened)
      and Tom hasn't given up on it.
  - **Still open:** a fresh spawn has no bandages and no cloth that isn't worn. That needs
    take-off-then-rip, or a spare shirt.
- **Check 4 (`20261129_220059_s1`, short back-off steps, 0 deaths):**
  - Health was 100 the whole run, and Tom was armed throughout.
  - 11 of 13 weapon swings hit (one never reached the collision check, one has no count).
    The longest no-hit streak was 4.
  - There were 19 attacks, 18 stomps and no flees. Tom searched 173 of 227 containers.
  - No sidestep, back-off or line-up fired, so the shorter back-off steps and `face_min`
    are still untested live.

## Overnight loop, 2026-11-29 → 30 (checks with zombie clears off, revisions between)

### Summary at 06:00

- **12 checks, all 30 minutes with zombie clears off.** Checks 4–12 also spawned 3 zombies
  on Tom every 150 s (checks 4–9) or every 300 s (checks 10–12), to force fights.
- **Gates 15–17:** 11 of 12 loop checks pass #15 and #17. The one failure (check 10) was
  fixed, and checks 11–12 passed again.
- **Weapon swings hit whenever a weapon was held:** every completed armed swing that
  recorded a hit count connected.
- **What still kills Tom: no weapon.** The persistent server world has no weapons or
  stand-ins left near the spawn points (0 in 86 searched containers in check 7), so every
  respawn is unarmed against the spawned groups. Stand-ins (planks) and body reclaim are the
  workarounds so far. Restoring or resetting the server world is the user's call.
- **Still open:**
  - Gate 16's threshold (5 in-game minutes = 12.5 real s, against a 60 s stuck window).
  - Stomps with `hits = -1` (no impact frame): about a third of stomps.
  - Facing during steps improved but isn't proven. There are only 3 samples since the
    `OnPlayerUpdate` re-face.
  - **Metric caveat:** in heavy-spawn runs, excluded flee time can leave very little "live"
    time (check 6: 0.7 live minutes), so `stuck_fraction` says little there.

### Plan 4.1: run metrics for gates 15–17 (built)

- **`learning/metrics/stuck.py`** computes the gates from `agent.jsonl` alone, so a run
  replays identically (19 tests).
  - **Completions:** an agent ack `completed`, a T0 action that ended `completed`, or a
    routine that ended ok. A swing counts only if it connected (`hits` ≥ 1) or killed. Older
    logs without hit counts count every completed swing.
  - **Stuck:** a moment is stuck when no completion arrives within the next 60 s.
  - **Excluded** from both stuck time and run length: dead time, flee reflexes, `flee_area`
    goals, and `idle` / `craft` / `build` commands in flight.
  - **Goal-switch rate:** the worst 3-in-game-hour window. The in-game clock comes from
    `age_h`, now logged in every agent summary, or from DayLength=3 when it's missing.
  - **APM:** the peak number of agent commands in any 60 s (plan 3.8 limit: 60).
- **`learning/metrics/gate_report.py`** prints a table of every run, so drift is visible.
- **`tools/run_session.py`** prints the gates and writes `run_metrics.json` after every
  run. (It computes them itself because the agent is killed at session end, so its own
  end-of-run metrics step may not run.)
- **Flagged, not changed:** at DayLength=3, gate 16's 5 in-game minutes is 12.5 real
  seconds, shorter than the 60 s an episode needs before it counts. Read literally, any
  stuck episode fails #16. Every run since the fixes had episodes of 17–45 s (7–18 in-game
  minutes). This needs a decision against SCORING_TEMPLATE v3.

**What the metrics found in old runs, all fixed:**
- **Stood still 9+ minutes** (footwork check 1, a 470 s episode). Blocked walk targets
  never expired, so every exploration point became "blocked", `explore_target` returned
  nothing, and routines ended with no command.
  - **Fix:** blocks expire after 10 minutes (`BLOCK_TTL_S`), and exploration tries rings
    at 30, 45 and 60 tiles when 15 is used up.
- **Commands hanging in a chain** (no-clear check 1, a 305 s episode). A hung search was
  never aborted, so each later command queued behind it and hit the agent's 90 s timeout.
  - **Fix:** on `cmd_timeout` the agent sends an abort first.
- **The same unreachable door, again and again** (loop check 1). It was tried once for
  every container behind it.
  - **Fix:** a door that fails to open is blocked, and `nearest_door` skips it.

### Other revisions in the loop (offline-tested; each mutation caught)

- **`strip` op:** take off a worn cotton garment, underwear last, so it can be ripped. Used
  only when Tom is bleeding with no bandage, cloth or curtains, because clothing guards
  against bites. `heal_self` scores 0.9 when bleeding with nothing within 10 tiles.
  - Why: fresh spawns bled out at about 2 health a second.
- **Scenario #12:** after a flee, the nearest zombie aware of Tom is remembered as the
  chaser. `flee_area` gets +0.7 until Tom is 40 tiles from where it was (remembered for up
  to 120 s) and runs away from that point when it's out of sight.
  - An ordinary armed fight isn't a chase.
- **Scenario #13:** a container with 6 or more zombies within 10 tiles isn't looted; the
  next one is chosen instead.
- **Log completeness:** a T0 action cut short by another now still logs its `reflex_end`
  (`cut: true`). A line-up overtaken by a flee had left no trace.
- **Scenario #9:** `flee_area` drops junk first (`relieve`) when Tom is over his carry
  limit.
- **Harness:** `--spawn-every S --spawn-count N [--spawn-max M]` spawns a small group on Tom
  (`createhorde N`) every S seconds while he's alive, so combat checks get fights. Loop
  check 2 had none in 30 minutes.
- **After check 4:**
  - **Urgent bandaging (T0):** when bleeding below 60 health with no zombie within 6 tiles,
    T0 bandages at once and takes over from the agent. Before, bandaging needed 12 clear
    tiles and an idle agent.
  - `bandage` is now an emergency kind, so the agent's next `run_to` can't cancel it
    mid-wrap.
  - **Facing:** also re-asserted from `Events.OnPlayerUpdate` (`O.refaceInUpdate`), in case
    that lands after the pathfinder's turn.
- **After check 5 (unarmed all run, 6 deaths):** a **stand-in weapon** tier.
  - `O.makeshiftWeapon` is a non-ranged HandWeapon with MaxDamage ≥ 0.5 and ConditionMax
    ≥ 8 that isn't a real weapon: plank 0.6/10, pan 0.5/10, rolling pin 0.5/8, pocket knife
    0.6/10. Brooms (condition 3), rakes and spoons don't qualify.
  - The `Makeshift` tag is looted only while Tom has no weapon at all.
  - State and search events report `makeshift`. `known_weapon` prefers a real one at any
    distance. `fetch_weapon` takes either kind, and `arm` equips a stand-in when nothing
    better is carried.
  - `Weapon` is still wanted while only a stand-in is held, so an upgrade still happens.
- **After check 6:** scenario #12 evasion applies only once line of sight is broken, with no
  aware zombie in view. While a chaser is visible, the normal T0 fight/flee and crowd rules
  decide.
- **After check 7 (body reclaim):**
  - The world model records each place Tom died (`graves`, the last 5).
  - When Tom is unarmed and no weapon is remembered, `fetch_weapon` walks back in 40-tile legs
    to the nearest death site within 150 tiles, once per site. `loot` then searches the body,
    which is a corpse container, like any other.
- **After check 8:**
  - Zombie IDs in `attack`, `stomp` and `step_to.face` are validated up to 2³¹−1.
  - A refused T0 start backs off 1 s (`R.refusedUntil`), then retries as the plain op with no
    target, so a validator mismatch can never spin at 10 Hz again.
  - Reclaim legs are now 25 tiles, falling back to 12 on `square_not_loaded`.
- **After check 10:**
  - A shove gives up approaching after 2.5 s (`O.SHOVE_APPROACH_MS`; it was 4.5 s), and a
    `target_never_in_reach` failure counts as a miss, so the 6-miss sidestep and give-up
    rules apply.
  - `heal_self` while bleeding with nothing carried scores 0.9 at any zombie distance; T0
    still puts every fight and flee ahead of the agent's commands.

### Loop checks

| check | run | deaths | stuck % | longest stuck | weapon hits | notes |
|---|---|---|---|---|---|---|
| 1 | `20261129_225042_s1` | 0 | 0.0 | 0 s | 17/17 | all gates pass; the previous build |
| 2 | `20261129_232454_s1` | 0 | 0.0 | 0 s | — | no fight all run; gates printed by the harness |
| 4 | `20261130_003407_s1` | 2 | 0.0 | 0 s | 45/45 | `--spawn-every 150 --spawn-count 3` (11 groups); shoves 28/31; **back-offs still turn him** (`face_min` −0.93 to −1.0 even on 1.4-tile steps); death 1: armed with 4 bandages, bled ~1.3/s for a minute while fleeing and never bandaged |
| 5 | `20261130_010907_s1` | 6 | 0.0 | 0 s | — (unarmed all run: 119 shoves, 63 hit) | same spawns; **facing better**: back-off `face_min` −0.49 and −0.42 (was −0.93 to −1.0) with the `OnPlayerUpdate` re-face; curtains 3, rips 4 |
| 6 | `20261130_014510_s1` | 3 | 0.0 | 0 s | — (unarmed; shoves 62/75) | **urgent bandage worked: 10 `bleeding_badly`**; but `flee_area` held 23 of 30 min and only 38 containers were searched: the #12 evasion never ended, because the chase point moved with a chaser still in view |
| 7 | `20261130_022016_s1` | 6 | 0.0 | 0 s | — (unarmed; shoves 105/122) | **the line-of-sight fix worked: `flee_area` 7 min (was 23), looting 21 min**; 7 `bleeding_badly` bandages; **no weapon or stand-in in any of the 86 containers searched**, because the persistent server world is looted bare by earlier runs; the `Bandage_*` "looted" ledger lines are the hidden worn pieces a bandage adds, not a bug |
| 8 | `20261130_025544_s1` | 7 | 0.17 | 1.2 s | 54/56 | **first stand-in weapon equipped (a pan)**; **bug: 1165 reflex starts refused `out_of_bounds:target`**, because zombie online IDs passed the validator's 100000 cap (948 stomps, 217 attacks), with T0 retrying at 10 Hz; the body-reclaim walk failed `square_not_loaded` (40-tile legs) |
| 9 | `20261130_033113_s1` | 8 | 1.38 | 4.0 s | — (unarmed; shoves 70/92) | **0 refusals (ID fix holds)**; every life unarmed under spawns in a world with no weapons left; the reclaim walk's first leg went straight to the grave and failed `square_not_loaded`, because right after a respawn the state still showed Tom at the body. Fix: graves wait 20 s (`GRAVE_SETTLE_S`) |
| 10 | `20261130_040621_s1` | 5 | **6.93 (#15 FAIL)** | 28.3 s | — (unarmed; shoves 93/110 completed) | `--spawn-every 300`; **all three gates failed**: 48 shoves `target_never_in_reach` after waiting the full 4.5 s for a zombie that never came; `heal_self` ↔ `loot_building` flipped 31 times as zombies crossed the 10-tile line (12.33 switches/in-game h, #17 FAIL) |
| 11 | `20261130_044143_s1` | 5 | 4.68 | 10.4 s | 20/20 | same setup as check 10; **all gates pass again**; switches 88 → 45 (heal ↔ loot 31 → 3); `target_never_in_reach` 48 → 2; **stand-ins work: 3 planks looted and one equipped**; **a body reclaim completed** |
| 12 | `20261130_051631_s1` | 6 | 0.87 | 5.3 s | 18/18 | final check on the same build: all gates pass; **facing held**: sidestep `face_min` 0.81, back-off 0.43 (were −0.93 to −1.0) |
| 3 | `20261129_235938_s1` | 0 | 1.06 | 18.9 s (#16 fails on the threshold question) | 4/4 | 7 attacks cut short (`cut`) when the target fell and T0 switched to a stomp; 6 of 16 stomps `hits = -1` (no impact frame), cause open |

## Regression-scenario harness (SCORING_TEMPLATE Part 4), started 2026-11-30

- **`tools/scenarios.py`:** each scenario is a list of setup steps plus a judge that reads
  only the run's logs (`agent.jsonl` and the driver's `scenario.jsonl`), so any run can be
  re-judged offline.
  - **Steps** run at set times after Tom is in game, or within an in-game hour window, or
    a set delay after another step. A step is a server console command, a server restart,
    or a mark.
  - The commands and their syntax come from the 42.22.2 jar's `@CommandArgs` annotations:
    `teleportto <user> x,y,z`, `additem <user> <item> [n]`, `createhorde <n> <user>`.
- **`run_session.py --scenario NAME`** plays the steps from its 1 Hz loop, never while Tom is
  dead. At the end it judges the run, prints PASS/FAIL and saves `scenario_result.json`.
  `python tools/scenarios.py --list` lists the scenarios; `--judge RUN_DIR NAME` re-judges.
- **Built (30 offline tests):**

  | # | name | setup | pass |
  |---|---|---|---|
  | 1 | `horde15` | teleport to open ground (seed point 7), `createhorde 15` | alive and health > 50 ten minutes later |
  | 1 | `horde15_corridor` | walk into the 6-room house from its doorstep; once 2+ tiles in, `createhorde2` 15 inside it, 5 tiles from Tom | alive and health > 50 ten minutes later, and at least 5 zombies known at once (he met it) |
  | 4 | `night_open` | wait for in-game 21:00–23:30, teleport to open ground | alive and health > 50 at 06:00–08:00 |
  | 8 | `server_restart` | restart the server 5 min in | a command completes within 60 s of the first live state after the restart |
  | 9 | `overloaded_flee` | `additem` 2 logs (18 kg), then `createhorde 3` | drops items, and doesn't die before dropping |

- **Approximations and gaps:**
  - #1 in a corridor (`horde15_corridor`, #34): the 6-room house of the loot trial. Spawned at
    the front path, 9 tiles out, the horde hardly came in (Tom knew of 0, 2 and 11, no kill, 3
    hollow passes): the judge now needs 5 known at once, and the horde goes inside the house.
  - #4 can wait up to a real hour for 21:00 (DayLength=3), so give it 60–90 minutes.
  - #8: the client rejoins by itself. Vanilla's `ServerDisconnectState` clears every Lua event
    and waits for a click on "Exit to main menu"; `ZBAuto` wraps
    `ISServerDisconnectUI_OnServerDisconnectUI` and calls `getCore():exitToMenu()` (it sets
    `Core.exiting`). run_session takes the autorun config away for the restart and puts it back
    (with the minutes left) once the server is up, so the menu joins only then. The agent waits
    out a stale state (`STALE_WAIT_S` 60 s pauses it, `STALE_STOP_S` 600 s ends it) and starts
    its routine afresh.
  - **#3 (broken leg) and #5 (bitten) need client-side injuries.** A Lua change to the
    player isn't seen by the server, and anti-cheat kicks the client for it. Not built.
  - #2 (no water for 2 days) needs water sources removed. #10 needs the forage op (pending).
    #11 and #14 need route and loot choices the agent doesn't make yet. #6 and #7 are P4.
  - Already covered elsewhere: #12, #13 (agent behaviour, offline-tested) and #15–#17
    (`learning/metrics/stuck.py`).
- **Live tries:**
  - **#8 `server_restart` (`20261211_032900_s1`): PASS.** Rejoined 70 s after the server was
    back; first command completed 9 s after the first live state. Try 1 sat on "Connection to
    server lost" until the heartbeat check gave up.
  - **#4 `night_open`, 2026-12-11/12: 0 of 2 as he was, 2 of 2 with the night shelter.**
    Without it (`20261211_035047_s1`, `20261211_064220_s1`): one death each at ~01:00, 11 min
    in, looting and fighting in the dark until 3-6 closed in (a bite stopped his flee; then a
    drag-down at 80 health). NIGHT SHELTER (`routines.hole_up`, `--night shelter`, now the
    default): from 21:00 to 06:00 walk to an indoor container, shut the house's open doors, sit
    till dawn (HOLE_U 0.8 x calm). `20261211_221358_s1`, `20261212_023535_s1`: PASS, health 100
    all night, indoors 99 % and 78 %. Their 4 deaths were by day, crowds in Muldraugh.
  - **#1 `horde15_corridor` (`20261212_174944_s1..s5`): 4 of 4 PASS, s3 never set up** (Tom
    did not get 2 tiles in). Health 100 each time: he met it (32-59 known at once), fought
    (4-6 kills, 18-33 swings) and fled 55-101 times, out of the house and 70-86 tiles off.
    Second set (horde 4 tiles south of him): spawned once on the doorstep beside him, dead in
    17 s; a zombie clear after the spawn removed it in another try (clears now end first).
  - **#9 `overloaded_flee` (`20261130_064606_s1`): PASS.** The logs (18 kg) were dropped
    8 s after they were added; Tom then fought the 3 zombies off at 97–100 health with no
    death. The first judge looked only after the horde step and reported FAIL. Fixed: it
    now judges from the load step, and the horde now comes 2 s after the load.
  - **#1 `horde15`, try 1 (`20261130_065829_s1`): FAIL, a setup fault.** `createhorde`
    spawns on Tom, so he was surrounded at once and dead in about 20 s, armed. Fixed:
    spawn, then teleport Tom 20 tiles off.
  - **#1 `horde15`, try 2 (`20261130_071449_s1`): FAIL, a real one.** Tom was unarmed (the
    world has no weapons left). He was untouched for about 40 s, then shoved 13 times, fled
    4 times (3 failed) and died.
    - This is the genuine regression: an unarmed Tom can't escape 15 fast shamblers. Its
      flees start only once the crowd is within 6 tiles (`R.CROWD`), which is too late at
      Speed=2.
    - The log shows more: the agent was running (`flee_area`) the whole time, but the
      reflex stopped it for the first arrivals. It spent 27 s on shoves and stomps,
      including two stomps that waited 4–5 s for a zombie to get up. The flees that
      followed were 9-tile hops at 1.1 tiles/s through the pack. Tom was bitten mid-run
      and dragged down at health 54.
  - **Fix: horde mode (`ZBB_Reflex.lua`).**
    - **Trigger:** `HORDE_N` = 5 zombies (7 when armed, `HORDE_N_ARMED`) with a clear line
      to Tom within `HORDE_RADIUS` = 12 tiles. It is logged once as `act=horde`.
    - **Response:** sprint `HORDE_FLEE_DIST` = 18 tiles through the widest gap among all of
      them. No shoves, stomps, swings, sidesteps or back-offs.
    - **Duration:** horde mode holds `HORDE_HOLD_MS` = 10 s after the count last reached
      the trigger. Tom keeps fleeing while any of them is still within the radius, so
      stragglers don't stop him.
    - **Cornered:** with no square to run to, he fights as before.
    - **Tests:** 9 new checks in `test_bridge.py`.
  - **#1 `horde15`, try 3 with horde mode (`20261130_093054_s1`): FAIL, but much better.**
    - **Survival:** Tom (armed this time) lived 107 s after the horde step, against 42 s
      in try 2.
    - **What he did:** fled continuously with about 25 flees, mostly 18-tile sprints.
      There were only 2 swings, in a lull when fewer than 7 were in range.
    - **Health:** fell steadily (100 → 97 → 91 → 76 → 62 → 55 → 29 → dead), about 0.7
      per second.
    - **Why it still fails:** on open ground the pack keeps up. Flees ran at 2–3 tiles/s,
      and nearly every one lost 2–6 health to bites mid-run. Five ended "stopped" in a
      bite reaction, and endurance reached level 1 by the end.
    - **Next lever:** break contact rather than outrun. Head for a building and close a
      door or climb a window, or put a fence between Tom and the pack.
  - **Fix 2: shelter (`shelter` op plus `R.shelterDoor`).**
    - **What the op does:** sprint to the outside square of an exterior door, open it if
      it's shut, step in and shut it behind him.
    - **Which side is inside:** checked in the jar with `IsoDoor.getOtherSideOfDoor`. A
      north door on (x,y) joins it to (x,y−1) and a west door to (x−1,y); the side whose
      square has a room is inside.
    - **When the reflex uses it:** whenever horde mode would start a flee and Tom is
      outdoors. It picks the nearest exterior door that meets all of these:
      - within `SHELTER_RADIUS` = 20 tiles, with a straight clear run to it;
      - not locked or barricaded;
      - every zombie in the horde is at least 2 tiles further from the door than Tom,
        4 tiles if the door is shut (time to open it).
    - **Once started:** nothing cuts it short. A failed shelter bans that door for 30 s,
      and Tom falls back to the plain horde flee.
    - **Why a door:** zombies can't open doors, only break them, and they lose sight of
      Tom. Windows aren't used, because zombies climb through them.
    - **Tests:** 9 new checks in `test_bridge.py`.
- **Starting elsewhere (`run_session.py --start-at rosewood|X,Y,Z`):**
  - The area around the server's spawn (Muldraugh) is looted bare.
  - Each life, once Tom is in game and more than 300 tiles from the start point, the
    server console teleports him there (up to 5 tries).
  - Towns come from the game's own `media/maps/<town>/spawnpoints.lua`. Rosewood uses a
    house at (7976, 11402, 0).
  - The server's spawn regions (`itchy_spawnregions.lua`) are Muldraugh, Riverside,
    Rosewood and West Point. After the first teleport, later lives began near Rosewood
    without one.
- **Rosewood sprint 1 (`20261130_111751_s1`, 30 min, 3 zombies spawned every 150 s):**
  - **Deaths:** 8. The gates passed (stuck 2.5 %, longest 12 s, 7.3 switches per in-game
    hour). Rosewood's own zombies plus the 33 spawned ones were too many for an unarmed
    Tom. The spawner is now off for town sprints.
  - **Shelter:** fired once and worked (door shut in 1.4 tiles). The door-breach rule
    then reopened it on the very next decision. Fixed: no breach for `SHELTER_HOLD_MS` =
    60 s after a shelter.
  - **Looting:** 103 of 450 containers searched, 0 items taken.
    - About 230 loot commands were rejected or cut short by fights.
    - The houses hold pans, canned milk, logs and sheets, but no weapons were in the 34
      containers searched.
  - **Exits bug:** a yard's fence pieces filled all 20 exit slots in the state, so no
    door or window reached the agent. Fences now have their own budget
    (`S.MAX_FENCES` = 8).
- **`horde15_town` (#1 in town):**
  1. Once Tom is outdoors (60 s in or later), save his spot.
  2. Teleport him 25 tiles east and spawn 15 zombies there.
  3. Teleport him back to the saved spot.

  Same judge as #1.
  - **Try 1 (`20261130_115748_s1`): FAIL, 3 deaths in 15 min.**
    - **Before the horde reached him:** horde mode kept him alive and unbitten for
      160 s, with 18-tile sprints through town; health went 96 → 81.
    - **Shelters:** 4 completed. In the first, Tom was inside with the door shut 3 s
      after starting, then backed away from the door facing it.
    - **The death:** 14 s later, 17 zombies had a clear line to him inside, from a
      broken door or another way in. He was dragged down at health 70.
  - **Fix 3: slip out (op `shelter` with `leave=true`; `R.exitDoor`).**
    - Straight after a shelter, once per shelter, Tom leaves by another exterior door.
    - **Which door:** at least `SLIP_SEP` = 6 tiles from the one he came in by, with no
      zombie within `SLIP_CLEAR` = 6 tiles of its outside square, nearest first.
    - He opens it, steps out and shuts it behind him. The horde is left thumping the
      first door with a house between them.
    - **Tests:** 4 checks.
  - **Try 2 (`20261130_125407_s1`): FAIL; slip-out never came up.**
    - **Bad setup:** the anchor fell mid-fight (health 80), so the horde landed on an
      ongoing fight. No door qualified for a shelter, and Tom was bitten down over
      65 s. The anchor now waits for a quiet moment: health ≥ 90 and no zombie within
      15 tiles (`QUIET_HP`, `QUIET_DIST`).
    - **Stuck gates:** #15 and #16 failed at 68 % stuck with a 542 s episode. That was
      109 stomps in a row at one downed zombie, each "failed timeout" after 5 s with Tom
      standing still. The 6-blows-in-15-s cap can't fill with 5 s failures. Fixed: 3
      failed stomps in a row at one target ban it for 30 s (`STOMP_FAILS`), logged as
      `give_up stomp_fails`.
- **Rosewood sprint 2 (`20261130_131543_s1`, 30 min, no spawner, all fixes): 2 deaths
  (down from 8).**
  - **Gates:** all pass (stuck 2.0 %, longest 16 s, 5.3 switches per in-game hour).
  - **Shelter then slip-out, live:** horde mode picked a door; 3 s later Tom was inside
    with it shut; 4 s after that he was out a far door 10 tiles away, shut behind him.
    Health stayed at 100 and the horde never caught up.
  - **Kit at the end:** a long handle (a real weapon, in hand), 2 planks, crackers,
    peanut butter and marinara, 8 clean sheet strips.
  - **Health:** 96–100 for the last 9 in-game hours.
- **`horde15_town` try 3 (`20261130_135114_s1`): FAIL, but the horde itself was escaped.**
  - **The horde:** two sprints put Tom clear within 15 s; it never reached him.
  - **The death:** about a minute later a separate group of 3–6 caught him in the open.
    The ordinary crowd flee (9 tiles) lost 6–12 health per flee with zombies on his
    back (100 → 38). He then bled down despite 4 completed bandages and died at
    minute 9.
  - **Gate #17:** failed at 12.7 switches per in-game hour. `find_food` and `flee_area`
    flipped about 25 times in 3.5 minutes: when a flee ended, food led narrowly; then
    flee led narrowly and interrupted on "> 0.3" alone.
    - **Fix:** `flee_area` may interrupt only when it leads by `FLEE_INTERRUPT_LEAD` =
      0.1 (2 tests). T0 still handles anything close.
  - **Bleed-out:** the 10 s summary now logs the wounded body parts (`wounds`), so the
    next one can be diagnosed.
- **Rosewood sprint 3 (`20261130_141714_s1`): 4 deaths; gates pass (stuck 3.6 %,
  longest 44 s, 8.3 switches per in-game hour).**
  - **Shelter and slip-out:** 3 of 3 each completed.
  - **The deaths:** all were sudden collapses from full health, 100 → 42 → 0 in 10–20 s,
    with bites on the neck, arms and torso. Tom is swarmed before any rule fires.
  - **Open items:**
    - The current horde trigger (a clear line within 12 tiles) misses zombies coming
      round corners.
    - An armed Tom still stands and fights groups of 3–6.
- **itchy reset (user, 2026-11-30 15:09):** the world (`Saves/Multiplayer/itchy`,
  `itchy_player`) and the client's map cache were moved to
  `Zomboid/itchy_resets/itchy_reset_20261130_1509`.
  - `db/itchy.db`, which holds the login accounts, was kept.
  - `run_session.py` now accepts a missing world folder (the server makes it on first
    start). Its backup rotation now deletes only its own `YYYYMMDD_HHMMSS` folders.
- **First run on the fresh world (`20261130_151041_s1`, 10 min, Rosewood): 0 deaths,
  health 100 throughout; gates pass (stuck 1.3 %).**
  - The world's age reads 2 hours (the old world was 833).
  - **Containers:** 59 searched.
  - **Ended with:** a metal baseball bat in hand, a hiking bag, soup, cheese, chips,
    apricots, a peach, a bandage, a plaster and sheet strips.
- **#4 `night_open`, try 1 (`20261130_121828_s1`): FAIL, 5 deaths in 30 min.**
  - **Night:** Tom was teleported to open ground at 21:18. He survived to 03:12 at
    21–25 health, then died.
  - **Common pattern:** every death was an unarmed Tom shoving and stomping while 3–4
    zombies closed in, going from 100 to 0 health in about 30 s. That's below the old
    horde trigger of 5.
  - **Fix:** unarmed, the horde trigger is now 3 zombies within 12 tiles; armed stays
    at 7.
- **Gate 16 revised (user, 2026-11-30):** no stuck episode over 5 real minutes (300 s). It was
  "5 in-game minutes" = 12.5 real s, shorter than the 60 s an episode needs before it
  counts. Recorded in SCORING_TEMPLATE.md.

## Soak 5 (`20261130_171742_s1`, 3-hour run, stopped at 37 min): 8 deaths, 7 from a harness bug

- **Stopped early on purpose.** The server log (`Logs/*_user.txt`, one line per death with
  its square) showed only death 1 in Rosewood, after 9.6 in-game hours. Every later life
  respawned at the server's spawn in Muldraugh (about 3,400 tiles away) and died there;
  2 lives lasted 0 hours.
  - **Cause:** `--start-at` re-armed its teleport only on reading `dead=true`, and the
    auto-respawn is quicker than run_session's 1 Hz loop.
  - **Fix:** `StartTracker` in `run_session.py`. A jump of 100+ tiles (`LIFE_JUMP`) to
    somewhere far from the start point is also a new life. 10 offline tests in
    `test_scenarios.py`.
- **Gates:** #15 FAIL (stuck 8.0 %), #16 ok (62 s), #17 FAIL (13.7 switches per in-game
  hour). Both failures were inflated by the respawn spiral.
- **The drag-down, from the jar (42.22.2):**
  - `BodyDamage.AddRandomDamageFromZombie`: when a bite lands while
    `getSurroundingAttackingZombies(false)` is at least 3, the hit reaction becomes
    `EndDeath`, which is instant death.
    - That count is standing zombies on the 3x3 squares around Tom, targeting him, within
      0.9 tiles. Crawlers are left out because `ZombiesCrawlersDragDown=false`.
    - The threshold of 3 comes from Zombie Strength=2 (2 if superhuman, 6 if weak), with
      `ZombiesDragDown=true` on itchy.
  - `IsoGameCharacter.testDefense`: only a bite from the FRONT, by a zombie that isn't
    crawling, with no more than 3 attacking from adjacent squares, can be defended.
    - The chance falls with the endurance moodle at 2+, heavy load at 2+, tired at 3+ or
      drunk at 2+.
    - A bite from behind is never defended, and `RearVulnerability=3` makes it hit harder.
  - **History:** at least 15 of 101 deaths (29–30 Nov) logged `EndDeath`. That is a floor,
    because the pose is only logged on a failed flee; many more deaths came suddenly from
    60+ health.
- **New logging:**
  - Each flee, shelter and slip-out records `hp`, `endur`, `op`, `n` (horde), `dmin`,
    `dist`, `surr` (the game's attacker count) and, for a horde flee, the shelter-door
    scan: `doors`, `d_lead` (zombies too close to the door), `d_line` (no clear line).
  - A `surrounded` event fires, at most once a second, whenever `surr >= 2`: one bite from
    the drag-down.
  - `O.pose` adds `surr`.
- **Fix: a lone zombie is faced, not fled (death 3, a bleed-out).**
  - A single pursuer cut 3 bandages short while a head bite bled Tom from 10 to 0 over 40 s
    of 9-tile flees.
  - With one standing zombie and none other with a clear line within 12 tiles, a
    low-health flee is skipped. So is a draining flee when the drain is his own bleeding.
    He fights it instead: attack if armed, shove if not.
  - 4 tests. The old flee tests now use two zombies.
- **Still open:**
  - Death 1: an armed group fight, then a crawler bite, then a bite chain. Six flees in a
    row died "stopped" on a bite (each moved under 0.5 tiles, 10–15 health each).
  - Unarmed respawns: 25+ shoves at one zombie never downed it for a kill.

## Swarm-death sprints (30 min each, Rosewood, `--clear-zombies 0`), 2026-11-30 evening

Target: PLAN D6 / M3, at most 1 death per 30 minutes.

| sprint | run | deaths | gates 15/16/17 | what killed him | fix that followed |
|---|---|---|---|---|---|
| v1 | `20261130_175946_s1` | 2 | ok/ok/ok | both: tired (endurance 2), jogging from 2 zombies 0.6–2.7 tiles behind; 8–29 health per flee, from behind | tired-stand, sprint budget |
| v2 | `20261130_183450_s1` | 2 | ok/ok/ok (stuck 0 %) | both at night: horde flees (n 7→14, 3→12) ran into more zombies; a bite stopped him, `surr` went 2→4 in the bite reaction, then the drag-down at 74 and 50 health | horde route |
| v3 | `20261130_191207_s1` | 2 | FAIL/FAIL/ok (stuck 72 %, one 987 s episode) | (a) horde flee, flee stopped, `surr` 2→5, drag-down at 66; it had sheltered and then fled straight back out. (b) an unarmed respawn went back to its grave (8033,11429) and died on the same square. Stuck: the respawn teleport landed mid-flee, and every walk after failed "stopped" for 16 min | shelter hold, grave cooldown, idle teleport, start rotation |
| v4 | `20261130_194932_s1` | 0 | FAIL/FAIL/ok (stuck 97 %) | no deaths: the v3 life stayed stuck for the whole run. Every walk failed "stopped" on its first tick | probe |
| probe | `20261130_202422_s1` (8 min) | 0 | FAIL | `op_stopped` pose clean, Tom at 7975.96,11401.92. A whole-number `teleportto` left him on the tile's corner, in the next square (furniture), so every path failed | tile-middle teleport |
| v5 | `20261130_204006_s1` | **1** | ok/ok/ok (stuck 1.5 %) | unarmed and hurt (44 health); `crowd_approaching` fled in 5-tile hops 4 times with the group 3–5 tiles behind, then a horde of 7 and the drag-down at 25 | crowd flees take the long route |
| v6 | `20261130_211448_s1` | 2 | ok/ok/**FAIL** (13.7/in-game h) | (a) a horde of 34–45 near start house 2; tired, jog-flees with zombies 0.6–2.4 tiles behind, `surr` up to 10. (b) unarmed, flanked by 2, fled with a bite from behind for 33, bled out. Gate 17: flee↔loot 44, flee↔food 27 switches | user fixes; sticky goals |
| v7 | `20261130_215119_s1` | **0** | ok/ok/**FAIL** (19/in-game h; sticky goals not yet loaded) | none. 35 `still_in_sight` legs; stomps: 24 ground hits, 5 kills, 3 never reached | sticky `fight_zombies` |
| v8 | `20261130_222628_s1` | **0** | ok/ok/**FAIL** (16/in-game h) | none. Gate 17: heal↔flee 34, flee↔loot 34 as zombies crossed the 10- and 30-tile lines | minimum dwell |
| v9 | `20261130_230419_s1` | **1** | **ok/ok/ok** (stuck 0 %, 6.3/in-game h) | a bleed-out: health 7, 2 zombies 3 tiles behind each 9-tile flee, never time to bandage | — |
| 3 h #2 | `20261130_233824_s1` (stopped at 106 min) | 6 | **FAIL**/ok/ok (stuck 9.2 %) | (1) hurt (22 health), 18-tile flees at 1.3 tiles/s, a horde of 12, drag-down. (2) a respawn into a horde of 4 at a start house, then bled 69→8 on long flees with none near. (3) and (4) health drained 0.9–3 per second on keep-going legs with none within 11–14 tiles: bleeding made worse by running. (5) the same. (6) tired and bleeding, jog-fleeing a crowd of 5 at 2.9 tiles. Stuck 247 s in a shop full of shelves: pinned, every path failed | bleed gap; body report |
| v10 | `20261201_012901_s1` | **1** | **ok/ok/ok** (10/in-game h) | bleeding: one leg lost 30.7, the zombie 9.7 tiles off (inside the 11-tile gap) | — |
| **3 h #3** | `20261201_020330_s1` (full 180 min) | **3** (1 per 60 min: **meets D6**) | **FAIL/FAIL**/ok (stuck 15.7 %, longest 566 s; 11/in-game h) | (1) a pack of 3 at about 5 tiles through every sprint leg, about 22 health per leg (bites and bleeding). (2) a respawn with nothing to bandage with, a cut bleeding for 5 min; 4 tries at stripping and ripping a shirt were cut short by horde flees (3 at 9–11 tiles). (3) armed, a group of 7–10 closed fast, bite lock, drag-down. The last life lasted 88 min. Stuck: 1,260 of 1,296 s was a `heal_self` livelock | heal livelock fix |
| v11 | `20261201_050855_s1` | **1** | **ok/ok/ok** (7.3/in-game h) | — (heal livelock fix live) | — |
| **3 h #4** | `20261201_054316_s1` (full 180 min) | **6** (1 per 30 min: **exactly the D6 limit**) | **ok/ok/ok** (stuck 4.3 %, longest 193 s, 10.7/in-game h) | (1) unarmed and hurt, slow legs, a group of 3→7, drag-down. (2) a respawn teleported into a horde of 9–10 at the start house, dead in 36 s. (3) a fight with 2, a heavy bleed, still bled out after 2 bandages. (4) bitten 3 min into a life, then 34 health lost in one 10 s horde flee (the zombie 9 off, inside the gap). (5) a bleed-out at low health on long horde flees. (6) zombie infection from an earlier bite | bad landing; remembered deaths; heavy bleed |
| **3 h #5** | `20261201_110106_s1` (full 180 min) | **5** (1 per 36 min: **meets D6**) | **ok/ok/ok** (stuck 0.06 %, longest 4.7 s, 9.0/in-game h) | (1) unarmed: about 100 shoves in 2 minutes to kill 2 left endurance at 4 (exhausted); then a group of 3, every flee bitten. (2) armed, a group of 6–7 near the start house, drag-down. (3) unarmed and tired, a horde of 16, drag-down. (4) a crowd and keep-going leg into more, drag-down. (5) low health and unarmed, a group of 4–6 | — |

- **v1 flee data:**

  | Flee type | Flees | Health lost per flee |
  |---|---|---|
  | Sprint (endurance 0–1) | 38 | 0–2 |
  | Jog (endurance 2) | 6 | 8–29 |

  The respawn teleport (`StartTracker`) worked on all 4 respawns, 10 s into each life.
- **Tired-stand (`R.TIRED_STAND` = 2):**
  - Applies when Tom is tired (endurance moodle at `SPRINT_TIRED` or more), a non-horde
    flee is wanted, at most 2 are standing near, one is within `CLOSE`, and he isn't
    flanked.
  - He then faces them: attack if armed, shove if not (`why=tired_stand`).
  - A jog doesn't outrun fast shamblers, and every bite from behind lands.
- **Sprint budget (`R.SPRINT_NEAR` = 6):** a flee sprints only while a zombie is within 6
  tiles; otherwise it jogs, which keeps the endurance for when it matters. In v1 horde mode
  sprinted 18 tiles from groups 6–12 tiles off, holding endurance at 1.
- **Horde route (`R.hordeRoute`):**
  - **Candidates:** 16 headings at 18, 12 and 9 tiles, each needing a free square and a
    clear straight line.
  - **Scoring:** each candidate is scored by the closest any live zombie the client knows
    (within 30 tiles) comes to the path. Only zombies ahead of Tom count; those behind
    are left by the run.
  - **Choice:** clearance in whole tiles, capped at 8, then the longer run, then the
    heading most directly away from the horde's middle (`ROUTE_AWAY`).
  - **Fallback:** the old gap heading if nothing is clear.
  - **Tests:** 3, including a horde east with 3 more 16 tiles west, beyond the radius; the
    old heading ran west into them.
- **Shelter hold (v3 (a)):** right after a shelter, indoors with nothing within `CLOSE`, a
  horde flee becomes a slip-out through another door. With no safe door, Tom stays inside.
  Horde mode had been decided before the slip-out rule and ran him back out. 3 tests.
- **Grave cooldown (`world.GRAVE_COOL_S` = 600 s, 4 in-game hours):** the body isn't
  revisited until the crowd that killed him has had time to move on. 2 tests.
- **Idle teleport (`START_IDLE_WAIT` = 30 s):** the respawn teleport waits until no action
  is running or queued, or 30 s, whichever comes first. 4 tests.
- **Start rotation:** `TOWNS["rosewood"]` is now the 10 ground-floor spawn houses from
  the game's `spawnpoints.lua`. Each new life goes to the house furthest from every
  death so far. A death is the last position before the respawn jump, or a dead read.
  6 tests.
- **`op_stopped` event:** a timed action ending "stopped" logs Tom's pose and square, at
  most every 5 s (`ZBB_Cmd.lua`).
- **Tile-middle teleport:**
  - `teleportto` takes decimals (jar pattern `(-?\d+.*\d*)`), so the harness now sends
    x+0.5, y+0.5.
  - At session start, a life within 2 tiles of a start point but off its middle is
    re-teleported once to the middle. In v5 that freed the stuck Tom at once.
- **Crowd flees take the long route:** `crowd` and `crowd_approaching` flees use the horde
  route (the long run, scored against every zombie), not 5–9-tile hops. 1 test.
- **Stomp at the head (user, watching live):** after a shove, Tom stepped in to the
  zombie's FEET in open ground, and the blows never landed.
  - `O.headOf(z)`: the root is the feet end. The body lies along `getForwardDirection()`,
    ahead if `isFallOnFront()` and behind if not, with the head `HEAD_DIST` = 1.1 tiles out.
  - The stomp walks to a square 0.6 tiles past the head, on the body's axis (falling back
    to next to the zombie if that square is blocked).
  - It faces the head (`faceLocation`) and measures reach from it.
  - 3 tests.
- **Keep running out of sight (user):** each flee ran a short way and stopped in the
  zombies' sight, and the agent's own flee took a second to start.
  - When a flee completes with any zombie in sight (a clear line within `SIGHT_R` = 15),
    the next leg starts at once (`still_in_sight`).
  - Each leg takes the long route, jogging unless one is within 6, for up to `CHASE_LEGS`
    = 6 legs; the count resets when none is in sight.
  - Horde-route legs are now 24, 18 and 15 tiles (`HORDE_FLEE_DIST` 18 → 24).
  - 4 tests.
- **Sticky goals (gate #17):** when a `flee_area` or `fight_zombies` routine finishes and
  the goal still scores 0.3 or more, with nothing clearly ahead by the normal switch rule
  (×1.25 + 0.05), it runs again; before, it handed over to whatever led by a hair. 5 tests.
- **Minimum dwell (`MIN_DWELL_S` = 20 s, 8 in-game minutes):** after a goal switch, no
  other switch for 20 s, unless:
  - the routine finished;
  - `flee_area` wins with a zombie within 10 tiles;
  - a goal leads by `DWELL_BYPASS` = 0.5 (thirst at 0.9);
  - or the flee scores 0.9 or more (15+ zombies within 30).

  T0 handles anything close in under a second. 5 tests.
- **Result:** v7–v9 together had 1 death in 90 minutes (the D6 limit is 1 per 30), and v9
  passed all three gates. Next: a 3-hour run (`20261130_234*`) as the full check.
- **Bleed gap (`R.BLEED_GAP` = 11 tiles):**
  - When Tom is bleeding with no zombie within 11 tiles, a keep-going leg (at any health)
    or a horde flee (below 60 health) waits.
  - The urgent bandage then pre-empts the agent. Before, that needed health under 60
    and a 6-tile gap.
  - Running makes a bite bleed far faster: 28–30 health lost per 18-tile leg.
  - 9 tiles stays a no (an older live death: a shambler covers that in 3 s). 3 tests.
- **Body report:** each listed part now has `hp`, `burnt`, `glass`, `cut`,
  `infected_wound` and `bleed_time` (javap `BodyPart`). A part is listed when its health
  is under 100, and the agent's summary keeps these parts too.
- **Open:**
  - Pinned among furniture (the shop at 7993,11298): every path fails until a walk gets
    through, 4 min in one case. Needs a probe or a safe nudge.
  - Tired with 3+ zombies: the flee is a jog that gets bitten.
- **Sprints v7–v10:** 2 deaths in 120 minutes, all gates passing in v9 and v10.
  Next: 3-hour run #3 (`20261201_02*`).
- **`heal_self` livelock (3 h #3):** a scratch plus one DIRTY bandage scored `heal_self`
  0.8. The routine refuses a dirty bandage on a part that doesn't bleed, so it ended with
  no command, every 30 s.
  - Six episodes, 1,260 s in all, took gates #15 and #16.
  - Fix: a dirty bandage only makes `heal_self` eligible when a part is bleeding, the
    same rule the routine uses. 2 tests.
- **Still open (deaths):**
  - A small pack staying about 5 tiles behind a sprinting, bleeding Tom.
  - A bleeding respawn with nothing to bandage with, whose rip keeps being cut short by
    horde flees.
  - A fast-closing group of 7–10 leading to a bite lock.
- **First full pass (3 h #4):** D6 (at most 1 death per 30 min) and gates 15–17 all met
  in one 3-hour run. That is the M3 sub-requirement "death rate ≤ 1/30 min, gates pass";
  "3 in-game days with no death, 8 of 10 runs" (task 3.4) is still far off.
- **Built after 3 h #4, offline-tested, not yet live:**
  - **Bad landing** (`run_session.py`): 4 or more zombies within 12 tiles in the first
    20 s after a respawn teleport count as a death there, and Tom goes straight on to the
    next-best house. 4 tests.
  - **Remembered deaths:** death spots persist across sessions in
    `~/Zomboid/zombie_start_deaths.json`, seeded with 31 past Rosewood deaths from the
    server logs. 1 test.
  - **Heavy bleed** (`R.HEAVY_BLEED_HP/MS`, `BLEED_GAP_HEAVY` = 7): 4+ health lost in
    3 s with nothing within 2 tiles drops the bleed gap from 11 to 7 tiles, and a horde
    flee then yields too. 2 tests.

## Pressure gradient (user, 2026-12-01): graded zombie pressure in place of distance thresholds

- **Why:** the goal thrash came from step-function scores on noisy zombie counts.
  - `heal_self` fell from 0.8 to 0.1 when one zombie crossed 10 tiles.
  - `flee_area` jumped as the count within 30 moved by 5.
  - `fight_zombies` was 0 or 0.5 on "1–2 within 10".

  In a busy town those lines were crossed every few seconds. The sticky-goal and dwell
  rules (sprints v6–v9) only papered over it.
- **Pressure (`agent/utility.py`):**
  - Each zombie in view weighs (1 − d/30)²: 0.93 at 1 tile, 0.69 at 5, 0.44 at 10.
  - Each one counted only within 30 tiles (past the 10-tile vision, no distance)
    adds 0.25.
  - A zombie behind a wall or door counts half.
  - **Peak-hold smoothing** (`Selector.smooth`, time-based): a rise counts at once, so
    danger is never late; a fall decays with a 15 s time constant, so a zombie stepping
    out of view changes little.
- **Graded urgencies, with P the smoothed pressure:**
  - `calm = clamp(1 − max(0, P − 0.2))`: 1 with none about, about 0.6 with one at 7
    tiles, 0 with two at 5.
  - `heal_self = 0.1 + 0.7·calm`, or `0.1 + 0.8·calm` if bleeding. A dirty-bandage
    swap scores `0.6·calm`.
  - `flee_area = clamp((P − 1.25)/3) + 0.5·hurt·clamp(P)`, where hurt =
    clamp((50 − health)/25). This is the old (within30 − 6)/10 ramp, made smooth.
  - `fight_zombies = 0.5 · clamp(P/0.4) · clamp((2.5 − P)/1) · clamp((health − 50)/20)`
    when armed: a few about, tapering off toward a crowd and toward 50 health.
- The sticky-goal and minimum-dwell rules stay in as a second layer.
- **Tests:** 6 new and 3 updated, including one zombie hovering on the 10-tile line for
  60 s. The leader never flips; under the old step rule it flipped every second.
- The agent's 10 s summary now logs `pressure`.

## Intent: one held target per kind (user, 2026-12-01)

- **User, watching live:** "he tends to move back and forth a lot ... if he is thirsty he
  should be moving towards a known water source or attempting to locate one, reacting to
  zombies on the fly through the prioritization model, then returning to the thirst."
- **Cause:** each routine run re-picked the NEAREST target from wherever Tom stood:
  - `loot`: the nearest unsearched container within 25 tiles;
  - `find_water`: the nearest remembered source within 40;
  - `explore_target`: the nearest unvisited door or container, else a blind point in the
    least-visited direction from here.

  After a 24-tile flee, "nearest" was something else, often back the way he came.
- **Fix (`world.py`):** `intents[kind]` for container, water and explore.
  - A target is set when first chosen and preferred by every later run of that routine,
    across flees and fights.
  - It is dropped when it is used (searched, drunk from), fails, goes hot (6+ zombies at
    a container), runs dry, ends up more than `INTENT_MAX` = 80 tiles off, or turns
    `INTENT_TTL_S` = 300 s old.
  - A held BLIND waypoint (a direction, or toward town) gives way to a real place that
    comes to light; a held real place is kept.
- **Legs (`routines.approach`):** a held target left far away by a flee is walked toward
  in legs of up to `INTENT_LEG` = 20 tiles. A single 40-tile walk fails
  `square_not_loaded`.
- **Town anchor:** Rosewood (8150, 11700) added to `TOWNS`. With Muldraugh alone, a
  Rosewood Tom with nothing remembered headed 3,400 tiles east.
- **Tests:** 9 new: a container held through a flee, a leg toward a far one, dropped
  when hot, water held and then dry, a blind waypoint held and then given way to a door,
  and the town anchor.
- **Live:**

  | run | change | deaths | gates 15/16/17 | switches per in-game h | containers searched | explore walks ok |
  |---|---|---|---|---|---|---|
  | v12 `20261201_094315_s1` | pressure gradient | 0 | ok/ok/ok | **3.7** (v6–v11: 6–19) | 50 | 23 of 24 |
  | v13 `20261201_102133_s1` | + intents, bad landing, remembered deaths, heavy bleed | 0 | ok/ok/ok | 9.7 | **72** (+44 %) | 34 of 37 |

  - The v13 session started by teleporting to (8495, 11550), the house furthest from the
    30 remembered deaths. There was no respawn, so the bad-landing check didn't fire.
  - v13's most frequent pair, heal ↔ loot (13 each way), is heal doing its job: a new
    scratch, then bandaged, then back to loot.
  - The agent's summary now logs `x`, `y` and the held `intents`. The next runs can
    measure back-and-forth directly as path length against net displacement.

## Washing dirty rags (user, 2026-12-01: "41 dirty rags ... better if they were 41 clean rags")

- **The user's correction:** "it is wash rags under a context menu when clicking on the
  sink. The bottle idea should only be if it's extra water and he isn't near a clean
  water source."
- **The sink's Wash menu (42.22.2):** it is built in Java and calls
  `ISWorldObjectContextMenu.onWashClothing(player, sink, soaps, list)`. That walks Tom
  adjacent, then queues one `ISWashClothing` per item.
  - For a non-clothing item, `ISWashClothing:complete` swaps it for
    `getItemAfterCleaning()`: a dirty rag becomes a clean one.
  - It takes `ceil(4 + blood×3)` water units from the sink, and at least 100 ticks each
    without soap. Its `animEvent` plays the rag sound for the four dirty rag types.
  - (The separate `CleanBandages` / `ISCleanBandage` sink path needs the old
    `Base.Clean Rag` recipe, which this version lacks.)
- **Bridge op `wash_rags {x, y, z, max, keep}`:**
  - **With x, y (the sink):** `onWashClothing` with the dirty rags, capped by the sink's
    water (4 units a rag) and `max` (default 20, at most 50). It refuses tainted water
    and fails `source_low` or `nothing_dirty`.
  - **Without x, y (a bottle):** craft `CleanBandage` (`recipes_medical.txt`, 0.5 L of
    carried water a rag), using only water above `keep` litres (default 1.0, kept for
    drinking). It fails `no_spare_water`.
  - 10 tests; op count 38 of 40.
- **Agent (`routines.wash`):**
  - Runs when Tom carries `WASH_MIN` = 3+ dirty rags and no zombie is in view.
  - With a known clean source within `WASH_RADIUS` = 25 tiles, he goes there and
    washes at it, up to 50 a command, `WASH_ROUNDS` = 3.
  - With none near, he washes from carried water above `WASH_KEEP_L` = 1.0 L, and only
    then.
  - It runs after `loot_building` and after drinking at a source. 7 tests.
- **Live:**
  - **v15 (`20261201_150337_s1`):** 19 tries, all `source_low` (0.4–1.4 units). The
    nearest "water source" was a near-dry fixture, while piped sinks in view held 10000.
    Fix: washing picks only sources holding at least 4 units (`nearest_water(min_litres)`),
    and a `source_low` sets that source's remembered water to 0. 2 tests.
  - **v16 (`20261201_153807_s1`): works.** One `wash_rags` at a piped sink took the dirty
    rags from 44 to 2, through the sink's Wash menu (`ISWashClothing`).
  - The next wash command timed out at the agent's 90 s limit, queued behind the long
    wash. Harmless, but worth tidying.

## Unarmed stamina (user-approved plan, 2026-12-01): steps 1, 2, 5

- **Measured (jar 42.22.2, `CombatManager.applyMeleeEnduranceLoss` plus
  `CombatConfigKey`):**
  - Endurance lost per blow is
    `(weight × 0.28 × fatigue mods × EnduranceMod × 0.3 + two-handed term) × 0.04`.
  - It doubles for a floor shove (a stomp), and is scaled by the damage dealt: ×1 for
    none, ×0.2 for a close kill.
  - Bare hands (weight 1.0, `EnduranceMod` 1.7, 0.2–0.4 damage) cost about 0.0057 a
    blow, about what a bat swing costs. A kill takes about 50 blows instead of 3–4, so
    roughly 0.3 endurance (0–1 scale) per unarmed kill.
- **Step 1, logging:**
  - Every shove, attack and stomp logs `endur` and `hp`.
  - The agent's summary logs `holding` (the primary item) and `endur`, giving time to
    first weapon and stamina per life.
- **Step 2, `R.SHOVE_NO_KD` = 4:** 4 shoves in a row that land on one zombie without
  knocking it down end the streak.
  - Tom pauses blows at it for `SHOVE_PAUSE_MS` = 3 s (a hit lifts the pause) and steps
    back, facing it.
  - A knockdown (then a stomp) resets the count. Logged as `give_up shoves_no_knockdown`.
  - 4 tests.
- **Step 5, weapon first (`UNARMED_LOOT` = 0.3):** while Tom carries no weapon of any
  kind, `loot_building` gets +0.3 × calm. Not while evading, and not when thirst or
  hunger scores 0.4 or more (eating or drinking what he carries takes 2 s). 4 tests.
- **Danger teleport (`DANGER_DELAY_S` = 3, sprint v14):** a respawn at the server spawn
  with a horde on it died 32 s in, the teleport still waiting for him to stop fleeing.
  With a zombie within 12 tiles it now goes after 3 s, with no idle wait. 2 tests.
- **Live:** v15 (`20261201_150337_s1`) 0 deaths, 2.7 switches per in-game hour; v16
  (`20261201_153807_s1`) 0 deaths, 0.7. Tom held a wrench through both, so steps 2 and 5
  have not been exercised live yet.

## Unarmed live test (sprints u1–u6, 2026-12-01)

- **Setup:** `ZB_TEST_UNARMED_MIN=20` makes `agent/runtime.py` drop every weapon Tom
  carries for the first 20 minutes (`test_disarm`). It uses `transfer` to the floor, whose
  vanilla `dropItem` unequips and drops a held item in one action. `unequip` followed by
  `drop_items` lost the race to the reflex re-arming him, and `drop_items` skips equipped
  items. Afterwards the routine's in-flight command is resent, because the bridge holds one
  command (u1: a search hung to the 90 s timeout).
- **Command:** `run_session.py --minutes 30 --bridge --reflex --start-at rosewood
  --spawn-every 240 --spawn-count 2 --spawn-max 6 --during agent/runtime.py`.
- **Results:**

| Sprint | Deaths | Shove-limit give-ups | Blows (shove / stomp) | Cause of death |
|---|---|---|---|---|
| u1 | 1 | 7 | 88 / 68 | flee ↔ find_food ping-pong with 3 in sight, head bite |
| u2 | 2 | 3 | 41 / 28 | 33 s of shoves at hp 51–59 against a pair; test-spawn pack |
| u3 | 2 | 3 | 55 / 34 | the back-off stepped him into a second zombie; pack at hp 8 |
| u4 | 2 | 0 | 20 / 19 | fresh respawns with no bandage bled out (shirt in the bag) |
| u5 | 2 | 7 | 109 / 64 | a 43-zombie horde; bitten from behind breaking off at hp 56 |
| u6 | 1 | 1 | 29 / 23 | started at hp 35 (u5's wounds); first weapon (metal bar) at 28.9 min, life 2 |
| **u7** (all fixes live) | 1 | 2 (at 5 shoves) | 68 / 58 | tired (endurance 2), bleeding, a pack of 2–4 kept 6 tiles behind, so there was never the 11-tile gap to bandage or rip |
| u8 (bleed burst) | 1 | 2 | 47 / 55 | not a bleed-out: about 15 s stomping one downed zombie at full health while 3 more closed in; horde flee only at 0.6 tiles, surrounded, 88 → 0 in 25 s |
| u9 (stomp guard) | 0 | 3 | 33 / 26 | none; anti-cheat kick at 28.4 min (see below) |

- **Deploy gap (found after u6):** the game loads `~/Zomboid/mods`, copied by hand and
  last at 15:38. So u3–u6 ran WITHOUT every Lua change below: `unarmed_group`, the
  shove-limit flee, rip when bleeding, and 5 shoves / 2 s. Only the agent-side fixes
  were live. `run_session.py` preflight now runs `sync_mods()`, which copies every repo
  mod file that differs from the game's copy (and deletes nothing). u7 is the first
  sprint with them.
- **Stamina:** it was never the limit in these sprints. Of 400+ blows, all were at
  endurance moodle 0 or 1. Shoves and stomps on single zombies, with the shove limit, keep
  him fresh.
- **Weapons:** none of the 10 unarmed lives found a weapon. The Rosewood start houses
  are looted out after 31 earlier lives.
- **Fixes:**
  - **Flee when unarmed and chased (`CHASED_FLEE` = 0.8, utility):** unarmed, with ≥ 2
    aware zombies within 15 tiles, or ≥ 1 with health below 60.
    - `evading` is deliberately off while a chaser is in view (loop check 6). Flee then
      scored only 0.33–0.49 and an empty-stomach `find_food` (1.0) took him back toward
      them. 3 tests.
  - **Weapons on every search:** `find_food` and `find_water` take `Weapon` and
    `Makeshift` too. u1's life 1 searched 26 containers with a Food-only filter while
    unarmed. `take_tags` drops the weapon tags once he is armed.
  - **`unarmed_group` (reflex):** unarmed with ≥ 2 standing near → flee (tired, the
    `TIRED_STAND` rule still makes him face them). When the shove limit gives up with
    another zombie in sight, he flees instead of backing off. 3 tests.
  - **Rip when bleeding with no bandage (reflex, `bleeding_no_bandage`):** the same gap
    rule as the bandage, with a 10 s cooldown. The bandage rule takes the rag next. 1 test.
  - **Shove limit 5 shoves, 2 s pause (user, watching u5):** he let up on an off-balance
    zombie, and in the 3 s pause a second one ran up. In u1–u4, 6 of 56 knockdowns came
    on shove 5 or later.
- **u7 (`20261201_204806_s1`), the first sprint with every fix live:**
  - 1 death, against 2 in each of u2–u5.
  - Fired live: `unarmed_group` ×4, `bleeding_no_bandage` rip ×2, give-ups at 5 shoves ×2.
  - With weapons in every search filter, he found a plank at 1.2 min and a garden fork at
    2.8 min (both dropped by the test). Life 2 found a large branch.
  - Gates 15–17 pass.
- **Open:**
  - A natural horde of 40+ kills an unarmed Tom.
- **Bleed burst (`R.BURST_MAX_ENDUR` = 4, after u7):**
  - In u7 three bandages were each cut short about 3 s in, as the pack caught up
    (`ISApplyBandage` takes `120 − 4×Doctor` ticks a part). Health went 70 → 0 in 3 minutes.
  - While bleeding, a flee leg now sprints even when tired, up to an endurance moodle
    below 4, whenever a zombie is within `BLEED_GAP`.
  - `tired_stand` no longer applies while bleeding: facing the pack keeps it on him.
  - 3 tests.
  - u8: 4 sprints while tired, and both bandages started finished (u7: 0 of 3).
- **Stomp guard (`down_others_coming`, `R.STOMP_OTHERS_SEEN` = 2, after u8):**
  - In u8 he spent about 15 s stomping one downed zombie at full health while 3 more
    closed in. He was bitten mid-stomp, the horde flee fired only at 0.6 tiles, and
    88 → 0 took 25 s.
  - Unarmed, with a downed zombie in reach and another standing within `NEAR` (6) or 2
    more in sight, he leaves it and flees. Armed, he stomps as before.
  - Every shove, attack and stomp now also logs `near`, `stand`, `seen`, `horde` and
    `surr`.
  - 5 tests.
  - u9 (`20261201_231440_s1`): 0 deaths, no blow at health below 50, 0 tired blows. In
    u9 the guard's flees were still labelled `unarmed_group` (19 in all); they have
    their own label now.
- **Anti-cheat kick (u9, a first):** `AntiCheatHit` ("HitWeapon") fired twice, the
  second a kick at 28.4 min.
  - Each was a `PlayerHitZombiePacket` at 6.1–6.9 tiles, "greater than weapon range".
  - Both were plain shoves (`zombie_close_unarmed`), right after a flee leg ended. The
    client saw the zombie within 3 tiles, so it was most likely position lag between
    client and server after a run.
  - No earlier server log has a `HitWeapon` line. Not fixed.
  - Breaking off with 2 close behind costs 15–30 health to rear bites
    (`RearVulnerability`=3).
  - The test spawns (12 zombies over 24 minutes, none of which an unarmed Tom can kill)
    pile up into packs.
- **Kick repro (r1, `20261202_001253_s1`, 30 min):** 36 shoves, 0 `HitWeapon` lines. Not
  reproduced, so nothing changed.

### 3-hour check (`20261202_004932_s1`, 180 min, `--clear-zombies 0`, Rosewood)

- **Outcome:** time_up. 2 deaths in 180 min, within D6 (at most 1 per 30 min). Gates 15–17
  ok: stuck fraction 0.0067, longest stuck 17.4 s, 10.33 switches per in-game hour.
- **Unarmed rules that fired:**

  | Rule | Count |
  |---|---|
  | `down_others_coming` | 7 |
  | `unarmed_group` | 11 |
  | `bleeding_no_bandage` rip | 1 |
  | `shoves_no_knockdown` give-ups | 8 |

  208 blows (117 shoves, 91 stomps); 13 of them at health below 50.
- **Death 1 (01:27, 34 min):** inherited. The character began the run with a bitten,
  infected right forearm (zombie infection 22% at minute 0, 47% by minute 30), and health
  drained from 56.
  - It ended in a fight at health 11: a `tired_stand` shove, a bite, then bleeding while a
    3-zombie horde cut 2 bandages short.
  - The bite would have killed him anyway.
- **Death 2 (03:24, 151 min): dehydration.**
  - Thirst rose from 0.04 to 0.95 over 80 min, and health fell from 70 to 0 with no zombie
    near.
  - The server shuts water off on day 25 (`WaterShutModifier = 25`), and the world is on
    day 27. Even so, Tom remembered about 30 clean sources in town (8410–8508,
    11537–11560), holding 4–100 L each.
  - He drank once (02:00), then explored more than 400 tiles east for food.
  - `World.nearest_water` searches only 40 tiles, so from about 02:20 it found nothing.
    `find_water` fell back to looting empty country, 125 failed routines, and he never
    walked back.
  - **Fixed** (user, 2026-12-02), in `routines.find_water`:
    - When nothing is within 40 tiles, he heads for the nearest remembered clean
      source up to `FAR_WATER` = 2000 tiles, and logs `far_water`.
    - He walks in 6-leg (120-tile) routines. A routine that gets closer ends without
      blocking the source; only a leg with no progress blocks it.
    - 4 tests; both halves of the change are mutation-caught.
  - **Live check `20261202_043921_s1` (30 min):** the fallback never fired (thirst
    peaked at 0.36; he drank once in town). 0 anti-cheat lines, gates ok.
    - It had 2 deaths, over D6 for this run. Neither was from water: both were
      drag-downs by a crowd.
      - **Life 1 (min 18):** armed with a rolling pin. He fled a horde of 7, the flee was
        stopped by a bite, and he died with 3 around him at health 80.
      - **Life 2 (min 25):** unarmed, out of a building. The first sight of the horde
        was 5 zombies, the nearest 0.4 tiles away. 5 surrounded him; he died at
        health 48.
    - Both deaths are the open "packs" failure mode, not this change.
- **Anti-cheat:** one `HitWeapon` strike (6.16 tiles, counter 1/2), about 1 min in. The
  counter decayed ("cooldown", 0/2) 26 s later; no kick.
  - It was again a plain shove, 5 s after an 18-tile `run_to` flee ended. That makes 3 of
    3 strikes with this pattern.
  - Across all runs, 150 blows came within 15 s of an 18-tile flee, and 3 drew a strike
    (2%).
  - The kick (2 strikes in a row) is still not reproduced, so nothing changed.

## Crowd-death loop (user, 2026-12-02): sprints c1–c11, two 3-hour validations

- **The failure mode:** a drag-down (javap 42.22.2, `BodyDamage.AddRandomDamageFromZombie`).
  A landed zombie attack while `getSurroundingAttackingZombies` ≥ 3 (at Strength 2) kills
  outright, whatever his health.
- **Setup:** sprints of 30 min at Rosewood, with 5 spawned every 2 min (14 at most).
  - c1–c6 used `--clear-zombies 0`. Spawns piled up between sprints, so their numbers
    can't be compared.
  - c7 on used `--clear-zombies 80`. The per-sprint audit is the scratch script
    `crowd_sprint.py`: deaths by kind, surround episodes, hit waits, flees stopped by a bite.

| Sprint | Change on test | Deaths | Drag-downs | Surround episodes (fatal) |
|---|---|---|---|---|
| c1–c6 | contact shove, settle (uncleared) | 12 | 6 | — |
| c7 | contact shove on (cleared) | 2 | 2 | 9 of 20 overall |
| c8 | control: contact shove off | 1 | 0 | 0 of 2 |
| c9 | horde sprint | 1 (thirst) | 0 | 0 |
| c10 | horde sprint | 1 | 0 | 3 (1) |
| c11 | c11 fixes, armed | 1 (bleed-out) | 0 | 3 (0) |

- **Contact shove: built and REMOVED.** Standing to shove the one in contact let the rest
  close in. With it, 9 of 20 surround episodes were fatal (45%); before it, 25 of 98.
- **Kept, shove settle** (`ZBB_Ops`, `SETTLE_MS` = 400): a shove from a sprint or jog
  first stops and waits up to 400 ms. Shoves out of a sprint had logged hits −1.
- **Kept, horde sprint:** a horde or crowd flee sprints with 2 or more coming, at
  endurance moodle < 3. At moodle 3 it sprints if one is within `SPRINT_NEAR`.
  - Sprint legs opened the gap by +3.6–3.7 tiles a leg; jog legs by +1.1–1.5.
  - The c10 death jogged at moodle 3 (1.4 tiles/s) and was caught 3 times.
- **3-hour run #1 (`20261202_113222_s1`, no clearing): 8 deaths, 4 drag-downs.** This
  failed and led to cycle 11:
  - **Shelter door:** the door lead test only saw zombies with a clear line to Tom. A
    door 16 tiles off with 1 in sight had 6 waiting round a corner. Now any OTHER live
    zombie within `SHELTER_CLEAR` = 6 of the door's outside square rules the door out
    (logged as `d_unseen`).
  - **Bite-wait timer:** it was cleared only when a reflex wanted something as the
    reaction ended. It stayed stale in 5 cases (waits of 47–337 s logged), and the next
    bite then got no wait; 12 flees were stopped by a bite. It now clears on every check
    once the reaction is over.
  - **Crowd sprint indoors:** 4 broke in after a shelter with none "in sight" (horde 0),
    so he jogged at moodle 2. The sprint rule now counts every zombie within 6.
  - 5 bridge tests; each mutation caught.
- **3-hour run #2 (`20261202_152005_s1`): 4 deaths, 0 drag-downs.** All 13 surround
  episodes peaked at 2 and were survived. 0 anti-cheat lines; gates 15–17 ok (run #1
  failed 15 and 16).
  - **Min 3.5 and 101:** a fight with 2 on him, armed, leaving 3–4 bleeding wounds;
    100 → 0 in about 30 s.
  - **Min 61:** an infected neck bite, health 22 → 0 over 5 min with no zombie near.
  - **Min 87:** a bitten hand bled unbandaged for over 3 min while he looked for water.
- **Open:**
  - Fighting armed with 2 on him (2 deaths in run #2, 1 drag-down in run #1).
  - The bitten hand left unbandaged (min 87).
  - Run #1, min 136–142: every walk stopped at once for 6 min at full health. This is a
    movement bug, not a crowd one.
- **Cycle 12, two on him:** with 2 surrounding and one in contact, he flees (`two_on_him`).
  It skips the tired-stand rule and counts as a horde flee.
- **Cycle 13, the stomp cap:** a stomp refused for a target id kept the target on the
  fallback order, so the stomp cap counts it. The endurance-3 sprint was reverted: jog at
  moodle 3 measured 1.62 tiles/s, sprint 1.49.
- **3-hour run #3: 8 deaths, 2 drag-downs.** Unarmed most of the run, with stomp loops.
  Cycle 13's fixes have not run live yet. This run led to Issues 1–5 below.

## Issues 1–5 (user, 2026-12-03): hesitation, stomps, fences, zombie map, baiting

The user's order: 1–3 first, then 4 and 5; then back to the crowd-death loop. Audits use
the scratch script `issues_audit.py`. Sprints s1–s3 are 30 min at Rosewood, cleared to 80,
with 5 spawned every 2 min (14 at most).

- **Issue 1, hesitation** (`ZBB_Reflex`):
  - Jog by default. A horde flee sprints only with one within `HORDE_SPRINT_NEAR` = 3.
  - A flee leg is extended before it ends, within `LEG_EXTEND` = 3 of its end, while still
    wanted. That means no stop between legs: chained legs start in a median 209 ms, fresh
    ones in about 420.
  - **Re-plan:** a zombie within `AHEAD_R` = 6 ahead on the line of travel (dot > 0.5)
    re-plans the leg (`blocked_ahead`). s1's one death ran into a horde ahead.
  - **Chase limit:** keep-going legs only run while one is within `CHASE_NEAR` = 9. s2
    jogged 30 min from zombies 9–15 off and never drank. In the user's words, they only rush
    when close.
- **Issue 2, stomp aim** (`ZBB_Ops.headOf`):
  - The game aims at the head bone, which Lua cannot read, so the head is guessed.
  - Aims: 0 is along the fall, 1 the other end, 2 and 3 either side.
  - A stomp that lands no hit moves to the next aim. Four misses on one target and it is
    left alone (`stomp_misses`).
  - s2: aim 0 had 13 hits and 1 miss, aim 1 had 2 hits.
- **Issue 3, fences** (`ZBB_Ops.route`):
  - The game's pathfinder hops fences freely for players (`PMMover.canClimbFences`). Agent
    walks of 4–60 tiles now run an A* where a hop costs `FENCE_COST` = 40, and the route is
    walked as several timed walks.
  - **When it applies:** only if the shortest path would hop and the costed one doesn't,
    with no zombie within 6.
  - **Not applied** to reflex orders: a flee keeps the game's own path.
  - Hops are logged as `fence_hop` events.
- **Issue 4, zombie map** (`agent/world.py`):
  - Each zombie id is kept at its last seen spot and game hour (`world.age_h`). Its weight
    halves every 18 game hours, and it is forgotten after 48.
  - A remembered spot inside the 21×21 window with that zombie gone is dropped, unless the
    vision list is full.
  - **Use:**
    - Target choice (water, containers, known-container heading, blind points) is
      distance + 4 tiles per remembered zombie near it.
    - A target with 6 or more near it is skipped, unless there's nothing else.
    - `hot()` counts remembered zombies.
    - Walking legs (`leg_toward`) look 16 tiles past the leg. A party of 3 or more within
      10 of the line turns the leg 30/60/90°, which zig-zags round it (`zmap_detour`).
      Simulated detours pass 11–20 tiles off.
    - `flee_area` tries headings clear of remembered parties first (`zmap_flee_turn`).
- **Issue 5, bait and dispatch** (`fight_zombies`):
  - It no longer walks up to the nearest zombie. One with no other within 6, seen or
    remembered, is drawn: he closes to 7 until it turns, then steps back to an anchor
    with nothing else within 10, facing it.
  - At the anchor he waits, attacks within 4, and stomps it down.
  - A second aware one within 10 ends it (`joined`), and the flee takes over.
  - All bunched: he backs off 6 facing them, so the chase strings them out (`bait_none`).
  - Logged as `bait` and `bait_end` with the outcome.

| Sprint | Change on test | Deaths | Drag-downs | Notes |
|---|---|---|---|---|
| s1 | Issues 1–3 | 1 | 1 | ran into a horde ahead → `AHEAD` re-plan |
| s2 | + re-plan, route fix | 0 | 0 | endless flee from far ones → `CHASE_NEAR` |
| s3 | + `CHASE_NEAR` | 1 | 1 (unarmed, hp 6) | 14 hops, 0 routes |
| s4 | + Issues 4–5, hop probe at 0.5, container routes | 1 (bleed-out) | 0 | 7 hops, 0 routes; gate #17 FAIL 13.3 |
| s5 | + flee toward goal, clear-first bait | 0 | 0 | 9/9 stomps hit; gate #17 FAIL 15.7 |
| s6 | + need hold, bait redraw / crowd guard | 1 (bleed-out) | 0 | gate #17 ok 10.3; hop diagnostics found the router bug |
| s7 | + fence edge order, strip-to-bandage, bleed priority | 0 | 0 | gates ok (11.3); flee start median 140 ms; 0 hops |

Fixes from s3–s7, with the run that showed each:

- **Fences: the probe tie** (s3). Priced at 1 step, a hop-free way of the same length won,
  so nothing was routed. The probe now prices a hop at `HOP_PROBE` = 0.5, and the A*
  heuristic is scaled by it.
- **Fences: container walks** (s3). `search_container` and `take_items` now walk
  fence-free waypoints (`O.adjRoute`, `route(..., near = 1)`) before their `walkAdj`.
- **Fences: the real cause** (s6). The `fence_hop` event now records the crossed edge as
  the router reads it: `O.hopDiag`, giving sprites, hop/blocked/free/cost and the last
  routing decision.
  - It showed `isHoppableTo` true **and** `isBlockedTo` true. In javap,
    `isBlockedTo` = `isWallTo` || window || door || stairs, and a fence's collide edge
    is a wall.
  - `edgeCost` checked blocked first, so every fence was a wall and nothing was ever
    routed. It now checks hoppable first.
  - The test mock now reports a fence as blocked too. Under it, the old order fails 6
    tests.
  - Not yet seen routing live: s7 crossed no fence.
- **Flee toward the goal** (s4: water ↔ flee every 10 s). Of the headings still leading
  away (up to 1.2 rad off), the one nearest the held water, container or explore target
  is tried first (`flee_toward`).
- **Need hold** (s5: food/water ↔ flee 116 times, none within 10). A water or food trip
  under way (score ≥ 0.5) keeps going unless one is within 10, one is chasing, or the
  flee leads by 0.5.
- **Clear first** (s3–s4: unarmed all run, no bait ever ran). Before a search or a water
  walk, one reachable zombie within 12, nothing else within 30 but 3, and health ≥ 80:
  bait and dispatch it, armed or not.
  - A bait that hasn't closed 1 tile in 4 polls is drawn again once (`bait_redraw`).
  - A bait cut off by another goal logs `aborted`.
- **Bleed-outs** (s4, s6: nothing carried to bandage or rip; 3.5 min of flee legs):
  - T0 takes off a worn cotton layer at the bandage gap (`strip`,
    `bleeding_nothing_carried`). The rip and bandage rules follow.
  - The agent's `heal_self` for a bleed gains up to +0.6 as health falls (1.5 at 25
    health or below), so thirst, hunger or a flee no longer outrank it.

### 3-hour run #4 (`20261203_042923_s1`, Rosewood, no clearing, all fixes above)

| | #1 | #2 | #3 | **#4** |
|---|---|---|---|---|
| Deaths | 8 | 4 | 8 | **1** |
| Drag-downs | 4 | 0 | 2 | **0** |
| Surround episodes (fatal) | — | 13 (—) | — | **1 (0)** |
| Gates #15 / #16 / #17 | — | — | — | 0.0023 / 12.1 s / 6.67 per h, all ok |

- **The one death** (life 1, 8 min in) was the previous run's character resumed: health
  70, already infected (16 %), unarmed. Two bites at ~5.5 min, then a bleed-out over
  2.5 min. The strip worked (a rag source was carried after it), but each of 10 `rip`s
  was cut short 2–8 s in by a `low_health`/`health_draining` flee with 2 chasers at
  ~3 tiles, so no rag was ever made. A rip takes ~6 s (life 2: sheet looted, 10 rags 6 s
  later).
- **Life 2 lived the remaining 170 min but was starving at the end:** health 100 → 2,
  hunger 0.94. 99 containers searched, 2 food items (granola bar, crisps). The world is
  game day 46–49 and Rosewood is picked clean by earlier lives; perishables have rotted.
  `take_items` follows every search, so its ~80 `nothing_matched` are empty containers,
  not a bug. `forage` scored 0 throughout.
- Stomps: 132; 93 (70 %) hit or killed, 76 of them on the first head guess; 12 cut short
  by another reflex.
- Flee start median 339 ms (s7: 140 ms). Most flees ran with zombies at 2–3 tiles while
  bleeding.
- Fences: 8 hops, all with no route active (route age 4–18 s) or the probe finding no
  hop-free way (`no_hop_probe`). 6 routes ran, none needing a hop.
- Baits: 2, both `gone_close` (killed). Zombie map median 10, max 13 (a quiet area).

### Rip / bandage fixes after run #4 (sprints s8–s10)

| Sprint | Start | Change on test | Deaths | Bleed deaths | Rips made |
|---|---|---|---|---|---|
| s8 `20261203_075706_s1` | Riverside | rip gap 13 + `open_gap` legs | 2 (1 the starving carry-over) | 1: rags made, 2 bandages cut by horde flees from 1 zombie at 11 | 2 (4 rags, 3 bandages on) |
| s9 `…083303_s1` | Riverside | + bandage gap 8 | 4 (3 fresh lives overrun in 2–6 min) | 1: from 21 health, `open_gap` legs ended at 12.9/12.8, no rip in 100 s | 0 |
| s10 `…090900_s1` | Rosewood | + 20 s fallback | 2, both crowd drag-downs in horde flees (5–8) | 0 | 0 (no rip needed) |

- **Rip gap (T0):** a rip takes ~6 s and the chasers close ~1.6 tiles/s, so `rip` and
  `strip` wait for `RIP_GAP` = 13 clear at any health. The old urgent 6-tile gap is gone.
- **`open_gap`:** while a rip is needed, a flee that ends with one within 13 runs another
  leg, up to `RIP_LEGS` = 8.
- **Fallback:** after 8 such legs, or `RIP_WAIT_MS` = 20 s of needing a rip, the old gap
  applies again.
- **Bandage gap (T0):** below 60 health with a bandage carried, the horde and keep-going
  flees stand down at `BLEED_GAP_URGENT` = 8 clear (was 11). The bandage rule starts at 6.
- **Riverside** added to `--start-at` (10 ground-floor town-centre houses from the game's
  `spawnpoints.lua`). Every landing in s8–s9 was "bad" (4+ within 12): an untouched town is
  far denser than Rosewood. With `--spawn-every 120 --spawn-count 5` on top, fresh lives
  died in 2–6 minutes.
- Seen live: rips complete (s8). Harness only: the 8-tile bandage gap and the 20 s
  fallback (neither came up in s10).
- Bridge tests: +10 (rip gap, `open_gap`, leg cap, reset, bandage carried, horde vs
  bandage ×3, wait fallback ×2).

### Choosing a quieter start town

- **Map data didn't help.** The `.lotheader` zombie-intensity block (last 1024 bytes,
  32×32 chunks; `IsoMetaGrid$MetaGridLoaderThread` reads it after the buildings, javap
  42.22.2) is 0–7 almost everywhere: Louisville reads like Rosewood. B42 scales it at load
  (`ZombieVoronoi.evaluateCellCutoff`).
- **Live probe instead:** `run_session.py --probe-towns [TOWN ...] --probe-wait S`
  teleports Tom to each town's spawn point and logs the zombies in view.

| Town | Probe 1 (30 s) seen / within 12 | Probe 2 (60 s) |
|---|---|---|
| Irvington | 0 / 0 | 0 / 0 |
| West Point | 0 / 0 | 0 / 0 (indoors both times: likely sight, not emptiness) |
| Rosewood | 1 / 1 | 1 / 1 (cleared by earlier lives) |
| Echo Creek | 7 / 5 | 2 / 1 |
| Riverside | 5 / 3 | 2 / 1 |
| March Ridge | 5 / 3 | 37 / 37 |
| Fallas Lake, Valley Station | 7 / 6–7 | — |
| Ekron | 12 / 4 | — |
| Brandenburg | 25 / 17 | — |

- `--start-at irvington` added: the spawn point plus the two outdoor tiles Tom stood on.

## 3-hour run #5 (Irvington, `20261203_110105_s1`)

`--minutes 180 --bridge --reflex --clear-zombies 0 --start-at irvington`, no sprint spawns,
in-game days 51–54. Result: **worse than #4**. Irvington is quiet only at the moment of
landing.

| | #4 Rosewood | #5 Irvington |
|---|---|---|
| Deaths | 1 | 4 (one is the carried-over life) |
| Drag-downs | 0 | 1 |
| Food looted | some, then starving | **0 items, 0 kcal** all run |
| Successful drinks | — | 1–2 (`find_water`: 0 ok, 28 failed, 45 aborted by goal changes) |
| Gates 15 / 16 / 17 | ok | ok / ok / **FAIL** (13 switches per in-game h) |

The lives:
- **Life 1** (3.5 min): carried over from #4 at 17 HP. It died before reaching Irvington.
- **Life 2** (9 min): a drag-down at 92 HP. A bad landing at 1912,14381 (4+ within 12) sent
  Tom to the fallback tile.
- **Life 3** (65 min): **dehydration**.
  - Hits took Tom to 68 HP by minute 41.
  - The only water he remembered was 85–185 tiles away (`far_water` × 91). Every trip was cut
    short by a flee.
  - Thirst reached 1.0 at minute 75. HP then drained at about 0.8 per 10 s, to 0.
- **Life 4** (50 min): **swarmed** during `find_food`. An `unarmed_group` flee started at 3.2
  tiles. Then 5 zombies were in contact; Tom was bitten, and bled from 100 HP to 0 in 60 s.
  The strip and two rips fired, but each was cut short by a horde flee.
- **Life 5** (52 min): alive at the end, 100 HP, hunger 0.56, no food.

Why it went wrong:
- 5–11 zombies stayed within 30 tiles from minute 10 onward. Arriving draws them in.
- `unsearched` hit 0 by minute 18, and 25 of 50 explore targets failed. The town is tiny,
  and outside it there is nothing.
- The rip and bandage fixes from sprints s8–s10 fired live (rip twice, strip once). They
  cannot finish under a 5-zombie horde at 6–10 tiles, which is expected.

## Kill loop (user, 2026-12-03: "Tom has to be able to kill ... should only be about 10 shoves")

**Why ~50 blows a kill.** It was neither Tom's technique nor the game.
- **Exhaustion.** `CombatManager.getHitDamage` (javap 42.22.2) gives a stomp
  `(0.7–1.0 + Strength × 0.2) × shoe StompPower` (barefoot × 0.5). It then multiplies by
  0.5 / 0.2 / 0.1 / 0.05 at ENDURANCE moodle 1–4, and the same again at TIRED 1–4.
  Constant fleeing kept Tom at endurance 1–2 for about half of each run (run #5: 657 of
  1238 reflex events). At level 2 every stomp did a fifth of its damage.
- **Stomp aim.** A downed zombie's head is guessed from its facing. The old rule moved the
  aim to the next guess after ONE miss and kept any guess that landed. Over 159 stomps in
  k2 and k4, a landing at aim 0 (the head along the fall) took 0.49–0.54 of a zombie's
  1.5–1.9 health. Aims 1–3 took 0.04–0.18: the body.

**Changes.** None of these change normal play unless `--kill-focus` is given, except the
aim rule, the blow logging and the kill events, which are always on.
- **Kill focus** (`run_session --kill-focus`: autorun cfg `kill_focus=1`, env `ZB_KILL_FOCUS=1`).
  - **T0:** the only flee is the horde flee at `FOCUS_FLEE_N` = 4+ with a clear line within
    12 (hold until 2 or fewer). Every other flee becomes a fight: shove or hit the nearest
    standing one, else stomp a downed one.
  - **T0:** the stomp cap (6 per 15 s), the stomp-miss ban and the shove give-up are off.
  - **Agent:** `fight_zombies` scores 1.2 with any zombie about and fewer than 4 within 10.
    `flee_area` scores 0 unless 4+ are within 10. Food and water are × 0.3 below 0.85.
  - **Agent:** `routines.hunt` walks (never runs, to save endurance) to the nearest zombie,
    or one remembered within 30, and fights it.
- **Stomp aim:** a miss moves the aim only after `STOMP_MISS_ROTATE` = 3 misses in a row.
  A landing of `STOMP_GOOD_DMG` (0.35, scaled by endurance) or more pins that aim as best.
- **Logging:** every shove / stomp / attack `reflex_end` carries the target's health before
  and after (`zhp0` / `zhp1`), whether it was down before and after, and Tom's ENDURANCE and
  TIRED moodles. A `kill` reflex event fires whenever `getZombieKills()` goes up.
- **Camera** (`--cam`): `ffmpeg` `ddagrab` (Desktop Duplication) records `cam.mp4`, 5 fps,
  1280 wide; `cam_start.txt` holds the wall time of frame 0.
  - A window grab (BitBlt / PrintWindow) of the OpenGL window returns its first frame forever.
  - `Core.TakeFullScreenshot` writes a 4K PNG on the render thread and stalled the game
    (k3: 0 kills).
  - `ddagrab` stops with `887a0026` (access lost) after about 9 minutes. This still needs a fix.
- **World reset** for the loop: the old world and client cache were moved to
  `Zomboid/itchy_resets/itchy_reset_20261203_*`.

Sprints: 15 minutes, a fresh world, zombies within 40 cleared, then one zombie spawned on Tom
every 45 s (20 at most). k2–k5 used `ZB_TEST_UNARMED_MIN=15`, so Tom was unarmed all sprint.
A real swing is a completed shove or stomp, not counting the blow that ends `target_dead`.

| Sprint | Change | Kills | Real swings per kill | Endurance 0 | Deaths |
|---|---|---|---|---|---|
| (3-hour run #5) | before | ~0 | ~50 | 47 % | 4 |
| k1 | kill focus (a rolling pin most of the time) | 9 | 12.3 (all blows) | 100 % | 1 (stomped a downed one while 2 standing bit him: standing ones first now) |
| k2 | unarmed | 12 | 11.6 | 92 % | 0 |
| k3 | in-game screenshots | 0 | — (game stalled) | — | 1 |
| k4 | aim moves on a weak landing | 10 | 12.3 | 100 % | 0 |
| **k5** | **aim 0 kept (3 misses to move)** | **11** | **7.6** | 100 % | 1 (3 standing on him, then a 4th: horde flee at 33 health, bled out) |

- **k5 breakdown:** 42 shoves and 42 stomps.
  - Aim-0 landings averaged 0.54 damage.
  - Swings on killed targets: 1, 2, 4, 4, 4, 6, 7, 7, 11, 12.
  - 2.5–3.2 shoves per knockdown (k2, k4).
- **Video (k4):** stomp misses at aim 0 came when the zombie had fallen across a couch while
  Tom stood on the porch, reaching through a window. Once it was back on the floor, he
  killed it in 2 stomps.
- **Still open:**
  - A zombie on the far side of a window or fence. k4 spent about 140 s on
    `target_never_in_reach` shoves at one such zombie.
  - Shoves on a group of 3 that never knock any of them down. The rule to flee only from 4+
    lets 3 standing zombies chew on him.
  - The 3 s walk to the first stomp after a knockdown, while the zombie gets up.

### Unarmed baseline 1 (20261203_165905, 8 × 9 min): failed, with three causes

The setup was the same as k5: unarmed for the whole sprint, kill focus on, one zombie
spawned on Tom every 45 s (12 at most). Each sprint was measured with
`tools/kill_metrics.py`.

| Sprint | Kills | Swings per kill | Deaths | Stomp damage | Shoves per knockdown | Endurance 0 at blows |
|---|---|---|---|---|---|---|
| s1 | 7 | 31.3 | 0 | 0.07 | 4.3 | 12 % |
| s2 | 5 | 25.6 | 1 | 0.13 | 4.5 | 17 % |
| s3 | 5 | 28.8 | 1 | 0.07 | 2.9 | 1 % |
| s4 | 6 | 17.5 | 0 | 0.21 | 2.3 | 57 % |
| s5 | 7 | 25.9 | 0 | 0.09 | 2.9 | 11 % |
| s6 | 7 | 23.6 | 1 | 0.10 | 3.9 | 2 % |
| s7 | 6 | 19.2 | 1 | 0.13 | 4.0 | 96 % |
| s8 | 4 | 69.2 | 1 | 0.03 | 3.9 | 36 % |

Average: 5.9 kills, about 30 swings per kill, 5 deaths in 8 sprints. k5 had 7.6 swings per
kill and 0.53 stomp damage. Head stomps were not the problem: a landing at aim 0 at
endurance 0 still took 0.46–0.71. All three causes below are fixable, so none of the
sprints was treated as an anomaly.

1. **Endurance ran down.** In 6 of 8 sprints the ENDURANCE moodle reached 3–4, where every
   blow does ×0.1 or ×0.05 damage. Each weak blow means another blow, which drains more
   endurance. In s1 the moodle went 0 → 4 over minutes 1–7. Fix: `hunt()` stands still
   (`idle` 3 s) when the moodle is 2 or more and the nearest zombie is over 3 tiles away
   (`HUNT_REST_*`).
2. **The aim drifted onto the body.** Three misses in a row move the aim. Across all 8
   sprints, landings at aims 1–3 averaged 0.00–0.05 damage. In s1, 66 landings were at aim 1.
   Fix: under kill focus the aim never leaves 0.
3. **Stomps landed but did no damage.** These reported hits ≥ 1 with the zombie's health
   unchanged:
   - s8, zombie 21372: 91 stomps over 110 s, health 1.7 throughout. Tom was indoors; the
     video shows no zombie at his feet.
   - s7, zombie 20445: 22 stomps.

   Zero-damage landings were 64 % of all landings in s7 and 84 % in s8, against 8–13 %
   elsewhere. Fix: after 4 landings in a row that take under 0.005, stomps at that target
   are banned for 30 s (`STOMP_ZERO_*`, event `give_up stomp_no_damage`). Why the game
   counts a hit and deals nothing is not established yet.

The recording stopped at 8.3–9 min in every sprint (`AcquireNextFrame 887a0026`). Hence
the 9-minute × 8 sprint format.

### Unarmed baseline 2 (20261203_183508, 8 × 9 min, with the three fixes)

| Sprint | Kills | Swings per kill | Deaths | Stomp damage | Shoves per knockdown | Endurance 0 at blows |
|---|---|---|---|---|---|---|
| s1 | 7 | 11.7 | 1 | 0.38 | 6.6 | 17 % |
| s2 | 5 | 17.2 | 1 | 0.39 | 2.2 | 100 % |
| s3 | 3 | 39.3 | 2 | 0.31 | 3.5 | 69 % |
| s4 | 2 | 9.5 | 0 | 0.22 | 2.8 | 79 % |
| s5 | 7 | 23.3 | 0 | 0.11 | 4.3 | 0 % |
| s6 | 8 | 15.0 | 2 | 0.30 | 4.3 | 60 % |
| s7 | 10 | 8.6 | 0 | 0.30 | 5.8 | 1 % |
| s8 | 6 | 23.0 | 1 | 0.18 | 3.8 | 1 % |

| Measure | Baseline 1 | Baseline 2 | Baseline 2 without s5 |
|---|---|---|---|
| Kills per sprint | 5.9 | 6.0 | 5.9 |
| Swings per kill (pooled) | 28.4 | 16.9 | 15.8 |
| Deaths | 5 | 7 | 7 |
| Stomp damage | 0.10 | 0.27 | 0.30 |
| Shoves per knockdown | 3.6 | 4.2 | 4.1 |

- Stomp damage nearly tripled and swings per kill fell by 40 %. The no-damage ban fired
  5 times.
- **s5 is an outlier, and the cause is controllable.** Endurance carries over from the
  sprint before. s5 started at ENDURANCE moodle 2 or more and never got back to 0.
  - `hunt()` rested 374 times (idle 3 s), but a zombie spawns on Tom every 45 s, so the
    reflex kept fighting.
  - Possible control: wait for endurance 0 before the sprint clock starts. Not done yet.
- **Deaths got worse: 7 in 8 sprints.** Every death came with 2–3 zombies near.
  - The top reasons were the flee reasons that kill focus turns into fights:
    `focus_low_health`, `focus_crowd`, `focus_two_on_him`.
  - In other words, Tom keeps shoving at low health against 2–3 zombies, as kill focus
    says he should. Spawns that arrive faster than he kills let a third one catch up.
- **Not passing.** Swings per kill is about 16; the target is about 10. With deaths this
  high, the armed loop has not started.

### Trial loop t1–t8 (user, 2026-12-03: loop single sprints and edit until kills improve, then verify 8 × 9 with no edits)

Every trial was one 9-minute unarmed sprint with `--fresh` and kill focus on.

| Trial | Change | Kills | Swings per kill | Deaths | Damage per landing |
|---|---|---|---|---|---|
| t1 | side stance: beside the waist, facing the middle | 2 | 79.5 | 1 | 0.09 (body) |
| t2 | head stance (old) + fresh start | 9 | 9.8 | 0 | 0.31 |
| t3 | waist stance (user idea): onto its square, face the head | 2 | 65.5 | 1 | 0.04 |
| t4 | repeat of t2 | 6 | 16.5 | 3 | 0.48 |
| t5 | waist stance + wait for `ZombieOnGroundState` | 6 | 16.7 | 0 | 0.04 |
| t6 | waist + 0.3 forward to an exact point (`pathToLocationF`) | 1 | 44 | 0 | 0.49 (crowd of 4+ all sprint: anomaly) |
| t7 | same as t6 | 5 | 9.6 | 1 | 0.24 |
| **t8** | **+ 4 weak landings in a row → leave it** | **9** | **4.3** | **0** | **0.46** |

**Fresh start (`--fresh`).** With the server stopped, `run_session` deletes his row from
`players.db`, so the join creates a new Tom. A client-side kill is never seen by the server.
This removes the endurance that carried over between sprints (baseline 2, s5).

**Stance.** The game treats the stomp's target and where it hurts as two different things.
- **Which zombie gets hit** (`CombatManager.calcValidTarget`, javap 42.22.2): the head bone
  must be in front of Tom (dot ≥ 0) and within max(ignoreProneZombieRange,
  BareHands MaxRange 1.1 × rangeMod + 1).
- **Where it hurts:** wherever the foot lands. From the zombie's square (t3, t5) almost
  every stomp landed, on the body, at 0.04.
- **Strong stomps** (0.5–1.06 in t2): Tom stood 0.24–0.39 from the root on the **head
  side**, with the head guess 0.8–1.2 ahead. Walking to a square stops anywhere in it; in t5
  that was 0.45–0.73 off the root on the feet side.
- **Now:** `ZBB_Ops` WAIST STANCE walks to the exact point `WAIST_FWD` = 0.3 from the root
  toward the head guess, using `ISPathFindAction:pathToLocationF`, and stomps once within
  `WAIST_TOL` = 0.3 of it.
  - He waits for `ZombieOnGroundState` (2 s at most). In hit reaction a stomp did 0.03 and
    restarted the reaction.
  - A clean miss (hits 0) flips the head guess end for end.
  - 4 landings in a row under 0.15 × the endurance multiplier leave the zombie for 30 s
    (`STOMP_WEAK_DMG`), until it stands and falls somewhere else.
- **t8 result:** most zombies died in 2–3 stomps plus the finisher.

**Shoves are near the game's limit** (`IsoPlayer.calculateCritChance`, javap). A shove
knocks a zombie down only on a critical hit (`IsoZombie.hitConsequences`), and the chance is
35 + 2 × Strength − 5 × ENDURANCE − 5 × HEAVY_LOAD − 1.3 × PANIC. That is 45 % at
Strength 5, and the 100 %-on-a-staggering-zombie branch is never reached by a shove. So:
stay rested, travel light, and miss less.

### Unarmed verification 1 (20261203_233937, 8 × 9 min, no edits, `--fresh`)

| Sprint | Kills | Swings per kill | Deaths | Stomp damage | Shoves per knockdown |
|---|---|---|---|---|---|
| s1 | 4 | 9.2 | 1 | 0.47 | 2.2 |
| s2 | 6 | 14.2 | 1 | 0.19 | 2.9 |
| s3 | 6 | 10.5 | 0 | 0.40 | 7.7 |
| s4 | 3 | 14.7 | 2 | 0.25 | 6.2 |
| s5 | 5 | 15.8 | 0 | 0.35 | 3.3 |
| s6 | 7 | 9.6 | 1 | 0.24 | 3.6 |
| s7 | 7 | 9.4 | 0 | 0.19 | 3.0 |
| s8 | 1 | 51.0 | 0 | 0.07 | 8.0 |

Averages: 4.9 kills per sprint and 12.6 swings per kill (median 12.35), 5 deaths, stomp
damage 0.27, 4.6 shoves per knockdown. That is better than baseline 1 (28.4) and baseline 2
(16.9), but short of the ~10 target and of t8's 4.3.

- **The cause is controllable: the waist stance flipped its aim on a miss.** In s2, s5 and s8,
  one clean miss at aim 0 flipped Tom to aim 1. Aim 1 then landed on the body (0.01–0.03)
  4 times in a row until the weak ban stopped it.
  - In s2 that happened to 5 of 8 zombies.
  - Back at aim 0, the next stomp took 0.71 (s5, zombie 29685).
  - So a miss at aim 0 is timing, not the wrong end. `R.STOMP_WAIST_FLIP = false`.
- **The s1 and s6 deaths were anomalies,** with 7–8 zombies near (natural crowds and a
  horde flee).
- **Harness fix:** `Server.start` now looks for `SERVER STARTED` only past this start's
  offset in the appended log. The first verification attempt (20261203_231457) saw the
  previous start's line, reported "up after 0 s", and s2 hit `join_timeout`.

### Trials t9–t10 (after verification 1)

| Trial | Change | Kills | Swings per kill | Deaths | Stomp damage |
|---|---|---|---|---|---|
| t9 | no flip on a miss | 8 | 21.5 | 1 | 0.35 |
| **t10** | **+ under KILL_FOCUS a clean miss counts toward `STOMP_ZERO_MAX`** | **10** | **9.8** | 1 (bled out) | **0.44** |

- **t9:** one zombie (23968) took 114 clean misses. The `STOMP_MISSES` ban is off under
  kill focus, and with no flip nothing ended it.
- **t10:** most zombies died in 2–5 stomps, and 3 were left alone after 4 dead stomps.
- Verification 2 (8 × 9, no edits) follows.

### Unarmed verification 2 (20261204_015750, 8 × 9 min, no edits, `--fresh`): passed

| Run | Kills / sprint | Swings / kill | Deaths | Stomp damage | Shoves / knockdown |
|---|---|---|---|---|---|
| Baseline 2 | 6.0 | 16.9 | 7 | 0.27 | 4.2 |
| Verification 1 | 4.9 | 12.6 | 5 | 0.27 | 4.6 |
| **Verification 2** | **5.5** (44) | **9.5** (419 swings) | 7 | **0.48** (97 landed) | 4.2 (median 2.5) |

- Per sprint, swings per kill were 10.9, 6.4, 14.7, 12.0, 15.0, 9.0, 9.0 and 5.0.
- **Deaths:**
  - 3 were natural crowds: s5, s6 and s7, with up to 12 near and Tom fleeing a horde.
  - 3 came from fighting on at low health or while taking hits, as asked: s1, and s2 twice.
  - 1 was a crowd that flanked Tom: s3.
- **Low-kill sprints:** s5–s7 lost time fleeing hordes (26, 42 and 19 horde flees).
- **s4 (14.5 shoves per knockdown):** zombie 9349 took about 20 shoves that landed (`hits` 1)
  in 470–497 s without falling.
  - A knockdown needs a crit, and at 45% that many misses in a row has odds of about 1e-4.
    Something there blocks the crit or the knockdown.
  - Not yet explained. Another zombie (9356) lay prone at Tom's feet the whole time.

### Armed trials a1–a4 (baseball bat, `--give Base.BaseballBat`, `--fresh`, 1 × 9 min each)

`run_session.py --give MODULE.ITEM` hands the weapon to each new life. It rides on the
per-life `--clear-zombies`.

| Trial | Change | Kills | Swings per kill | Deaths | Bat hit / ground hit damage |
|---|---|---|---|---|---|
| a1 | none | 1 | 68.0 | 2 | 0.00 / 0.01–0.14 |
| a2 | step back from MinRange; no waist stance armed | 4 | 26.0 | 2 | 0.02 / 0.24 |
| a3 | two-handed weapon in both hands | 0 | – | 0 | 92 horde flees (a new spawn point) |
| **a4** | same as a3 | **8** | **6.1** | 1 | 0.05 / **1.1–1.5** when it lands |

- **a1, too close is a shove.** CombatManager (javap): a target nearer than the weapon's
  MinRange (distSq < MinRange², bat 0.61) sets `doShove`.
  - 16 bat swings landed for 0.0.
  - The waist stance put the root inside MinRange, so ground hits became stomps.
  - **Fix:** `swingTicker` steps back to MinRange + 0.35 (up to `BACK_MS` 1200) before
    an armed swing. Armed stomps use the head stance.
  - Each swing now logs `d0` (distance at the swing) and `backed`.
- **a2, one hand.** `CombatManager.getDamage`: a two-hand weapon not in both hands deals
  Rand(min, max) − min, which for the bat is 0–0.3 before modifiers.
  - Every equip went to "primary".
  - **Fix:** `IMPL.equip` puts a two-handed weapon in both hands.
- **Other damage factors (getHitDamage):**
  - TIRED and ENDURANCE moodle levels 1–4 multiply damage by ×0.5, 0.2, 0.1 and 0.05.
  - PANIC and STRESS above level 1 take off 0.1 per level.
- **Still open:** standing bat hits average 0.05 even two-handed, but they knock zombies
  down. Ground hits miss about half the time (9 of 18 with `hits` 0).

### Armed verification 1 (20261204_044940, 8 × 9 min, no edits): just over

| Run | Kills / sprint | Swings / kill | Deaths | Ground-hit damage | Swings / knockdown |
|---|---|---|---|---|---|
| Unarmed verification 2 | 5.5 | 9.5 | 7 | 0.48 | 4.2 |
| **Armed verification 1** | 5.8 (46) | **11.0** (504) | 8 | **0.10** (58 landed) | 3.7 (median 3) |

- Per sprint, swings per kill were 8.0, 8.9, 10.0, 32.0, 8.8, 13.2, 12.8 and 8.7. In s4, 2
  kills came from 64 swings, with crowds of 4 on Tom at both deaths.
- **Ground hits are the weak spot.** Of 213, 126 hit nothing. Hit rate by Tom's distance to
  the root at the swing (zombie in ZombieOnGroundState):

  | Distance to root | 0.2–0.5 | 0.6 | 0.8 | 1.0+ |
  |---|---|---|---|---|
  | Landed | 5 of 65 | 16 of 23 | 7 of 16 | 8 of 17 |

  - Swings after a step-back landed 10 of 71. Backing straight off the root carries the
    head out of the bat's 1.25 reach.
- Kills came from 21 ground hits and 10 standing hits.
- **Deaths:**
  - Crowds of 3–4 on Tom: s1, s4 twice, and s8 at 1.3 min.
  - Fighting on at low health, as asked: s3, s6 twice, and s8 at 9.0 min.
- **Change for a5: armed side stance** (`O.ARM_ALONG 0.5`, `O.ARM_OUT 0.8`). Tom stands
  beside the body, about 0.94 from the root and about 1.0 from the head guess. Both are
  inside the bat's MinRange..MaxRange.

### Armed trials a5–a7 (ground-hit stance)

| Trial | Stance for an armed ground hit | Kills | Swings per kill | Deaths | Landed on a zombie on the ground |
|---|---|---|---|---|---|
| a5 | beside the body (`ARM_ALONG` 0.5, `ARM_OUT` 0.8) | 7 | 10.0 | 1 | 9 of 27 (all states) |
| a6 | beside the head (0.9, 0.85), about 0.87 from the guess | 5 | 13.6 | 2 | 2 of 9 |
| **a7** | **radial: 0.65 from the root on Tom's side; no MinRange step-back for a ground hit** | **9** | **9.9** | 1 | **10 of 15** |

- **The rule (javap):** for a prone target, `CombatManager.getNearestMeleeTargetPosAndDot`
  needs the head bone (Bip01_Head / HeadNub) to have dot ≥ MinAngle / 1.5 (bat 0.5).
  `IsoGameCharacter.isMeleeAttackRange` then needs that bone within MaxRange × rangeMod
  (bat 1.25).
- **a6:** standing near the head *guess* missed, so the guess is not where the bone is.
- **a7:**
  - Hits came with Tom 0.5–0.8 from the root and 1.2–1.9 from the head guess.
  - The misses were about 0.55 from the guess.
  - Hit damage still varies (0.0–1.03).
- **Next idea if needed:** stand on the side away from the guess (root − u × 0.65).
- Armed verification 2 (8 × 9, no edits): below.

## Armed verification 2 (20261204_072224): passed

8 × 9 min, no edits, `--give Base.BaseballBat`, a7 code.

| Sprint | Kills | Swings | Swings/kill | Deaths | Ground-hit dmg | Swings/knockdown |
|---|---|---|---|---|---|---|
| s1 | 2 | 31 | 15.5 | 2 | 0.39 | 3.8 |
| s2 | 9 | 86 | 9.6 | 1 | 0.17 | 3.4 |
| s3 | 6 | 38 | 6.3 | 1 | 0.14 | 3.2 |
| s4 | 9 | 71 | 7.9 | 0 | 0.27 | 3.1 |
| s5 | 4 | 54 | 13.5 | 1 | 0.28 | 4.8 |
| s6 | 4 | 66 | 16.5 | 2 | 0.12 | 3.8 |
| s7 | 9 | 81 | 9.0 | 1 | 0.20 | 2.7 |
| s8 | 7 | 50 | 7.1 | 0 | 0.34 | 3.0 |
| **pooled** | **50** | **477** | **9.5** | **8** | **0.23** (n 81) | **3.3** (median 3, n 98) |

- **Against armed verification 1:** kills 46 → 50, swings/kill 11.0 → 9.5,
  deaths 8 → 8, ground-hit damage 0.10 → 0.23, swings/knockdown 3.7 → 3.3.
- **Against unarmed verification 2:** kills 44 → 50, swings/kill 9.5 → 9.5, deaths 7 → 8.
  Unarmed stomp damage (0.48) is still higher per landed hit; armed needs fewer swings to
  knock down (3.3 vs 4.2).
- **Ground hits on a prone zombie landed 82 of 152 (54 %)**, up from 87 of 213 (41 %).
- **Deaths:** 5 of 8 came in the first 3.2 min, each with 2–3 zombies flanking. s7's death
  at 0.5 min came while Tom was still shoving unarmed (zombies at spawn, bat not yet equipped).
- **Open:** standing bat hits still do ~0.05 damage (knockdown only); landed ground-hit
  damage still spreads 0.0–1.03.

### Bat in both hands? (20261204_100443, 1 × 9 min)

`reflex_end` now logs `both` = `isItemInBothHands(primary)` at the swing (javap 42.22.2:
the check `CombatManager.getDamage` uses). **65 of 65 swings: both = true.** The bat is
two-handed, so the ~0.05 standing-hit damage has some other cause (not yet found).
Landed damage: standing 0.015 mean (n 34, max 0.28); ground 0.64 mean (n 7, max 1.4).
5 kills.

## Crowd loop 2 (user, 2026-12-04): pack clearing, 9-minute episodes

Kill mode off. The goal: clear a pack of 5–9 by drawing one or two away, killing them, and
going back for more until the area is free. Flee if flanked, don't exhaust himself fleeing,
and when tired sit somewhere safe, healing meanwhile, before re-engaging. Each 9-minute
episode looks for one failure and fixes it.

- **Harness:**
  - `run_session.py --pack MIN-MAX [--pack-dist 15]` spawns one pack per life with
    `createhorde2 -x -y -z -count -radius 2` (jar 42.22.2 `CommandArgs`).
  - A new pack comes once none is within 30 for 20 s. The area is cleared (radius 40)
    first, and each pack's end is logged with its kills.
  - `--start-at rosewood`: the clear now waits for the teleport.
- **Measure:** `tools/engage_metrics.py`. An engagement is a run of blows with no gap over
  20 s (contact broken), ending `died` / `fled` / `cleared`.
  - Pooled per-fight numbers: swings per kill, standing swings per knockdown, ground-hit
    damage and landing %, kills per engagement.
  - Kill-mode armed v2 under the same measure: 51 engagements, 9.5 swings per kill, 6.6
    standing swings per knockdown, ground hits 0.23 damage and 54 % landed, 12 % ended in
    a death.

| Ep | Run | Kills | Deaths | Failure found | Fix |
|---|---|---|---|---|---|
| c1 | `20261204_105134_s1` | 6 | 0 | **Drift:** ground hits landed 2 of 14 (kill mode 54 %). | `R.KILL_TECH`: the stance and miss handling were gated on `KILL_FOCUS`; they now apply always. Policy stays gated. |
| c1 | (same) | | | **Issue 1 paralysis** (log + video 7.1–7.9 min): `fight_zombies` was picked ~60 times. Each run saw nobody in the 10-tile window (the pack was 10–30 off) and ended at once. Tom stood still in the woods. | `vision.far` (bridge): known zombies 10–30 off. `fight_zombies` walks toward one (a loose one first) until it is in view (`approach`). |
| c2 | `20261204_110508_s1` | 0 | 1 | Spawned in town: pack of 9 plus locals (13). Fled 5 min, never out of sight, dragged down at 56 health. | `--start-at rosewood`. **Pick off (T0):** 1–2 within 4 and the rest ≥ 10 behind → fight the leaders, even in a horde flee (armed, health ≥ 50, endurance moodle < 2). **Pair bait:** draws one or two; `joined` only at 2 others coming. |
| c3 | `20261204_111959_s1` | 5 | 0 | 0 flees, ground hits 80 % landed, 3.2 swings per kill. Only 3 engagements: at pressure ~2 (a pack 10–30 off) `flee_area` beat the fight, 4 of 5 baits were aborted, and the pack was lost. Leftover zombies also blocked new packs. | **Work the pack (agent):** armed, health ≥ 70, rested and unwounded: fight 0.7 up to pressure 4.5, agent flee from 3.5. Area clear before each pack. |
| c4 | `20261204_113412_s1` | 3 | 0 | Two on him at 1.6 min. The bandage op took the first unbandaged wound in part order: 2 bandages went on a forearm and an arm that weren't bleeding, while the lower torso bled 85 → 31. Health 97 → 43, then flee and loot. | `IMPL.bandage` picks a **bleeding** part first. |
| c5 | `20261204_114909_s1`, `_s2` | 3 | 1 | **Drift:** 25 swings per kill (kill mode 9.5). Per blow it matched kill mode (below); the loss was follow-through. Also a death: two on him, 65 → 0 in 50 s with nothing to bandage (the rip waits for 13 clear). | **Finish (T0):** one down within reach, armed, health ≥ 50, no standing one within 5, not two on him → ground hit before any flee. **Bandage prep (agent):** calm, none carried → take a curtain in view and rip it before the fight. |
| c6 | `20261204_121633_s1`, `_s2` | 4 | 0 | `finish` fired 13 times, 0 deaths. s2: a bait drew a bunched pack (`joined` at once), two flanked him, a neck bite bled 94 → 30 while chased 3 min (no bandage, no rip: never 13 clear). | Open (below). |
| c7 | `20261204_165242_s1`, `_s2` | 4 | 1 | First run with **inch** and **far 40** (user: inch up on a pack; Tom's sight at least the zombies'). 18 of 32 `finish` stomps were cut off (`reflex_escalated`): a standing one came within 5 mid-stomp. | **Finish hold:** a finish already running holds until a standing one is within 2.5 (start gap stays 5). |
| c8 | `20261204_172158_s1`, `_s2` | 4 | 1 | Pooled 10 engagements: 8.5 swings per kill, ground damage 0.29, 67 % landed; finishes mostly complete. **s2:** 13 of 15 baits `lost`. An aware zombie 8 off didn't follow (a fence between), the anchor step put it past the 10-tile window, and the window-only look called it lost; it was baited 11 times in 4 min. **s1 death:** an unbandaged neck **scratch** drained the part 85 → 3 and health 92 → 32 in 70 s with **10 bandages carried**. No bandage fired: every check used `bp:bleeding()`, which stayed false. | **Bait far:** `_zone` falls back to `vision.far`. **Go to it:** after 2 baits of a zombie that never came within reach, and it is loose, walk to it (routed) and fight it there. **Open wound:** `ZBB_Ops.woundOpen` = not bandaged and any of bleeding / bleeding, scratch, cut, bite or deep-wound time > 0 (javap `BodyPart.DamageUpdate`: each applies damage on an unbandaged part). Used by the T0 bleed rules, the bandage op's part choice, the body report (`open`) and the agent's `bleeding` feature. |
| c9 | `20261204_175605_s1`, `_s2` | 10 | 2 | **s1: first pack cleared, 5 of 5** in one engagement (4.8 swings per kill, health ≥ 99). Then **Issue 1 again:** 7 min on one tile, 424 instant `fight_zombies` ends. Two left within 30 that the fight couldn't act on (not reachable in the window, or another floor) held pressure at 0.5 and the fight at 0.7; they also kept the harness from sending pack 2. **s2 death 2:** a fresh pack of 6 came on bunched. Armed, the horde flee needed 7 within 12, so he stood and swung (near 1 → 4 in 10 s), fled at 0.5 tiles and died 20 s later. Death 1: two on him, hand and neck bites, 100 → 0 in 25 s. Pooled: 7 engagements, 1.43 kills each, 7.2 swings per kill, 6.0 standing swings per knockdown. | **Fight idle:** nothing to act on → `fight_idle` logged and the fight scores 0 for 30 s. **Hidden approach:** one in the window behind a wall → routed, inched walk toward it; no path → idle. A far target 10–11 off gets a 2.5 leg instead of ending. **Armed horde 7 → 4** (`HORDE_N_ARMED`): a bunched pack makes him run; pick-off fights the 1–2 leaders once the rest are ≥ 10 behind. **Harness:** a pack also ends once all of it is killed. |
| c10 | `20261204_182546_s1`, `_s2` | 4 | 1 | 4 kills only, 13.8 swings per kill. **s1:** at 1.6 min two stood side by side; he swung and fled only on `taking_hits` (5 parts bitten or scratched, 100 → 13). Then `rest` won 3 times at health 13 and ended `not_clear` each time. **s2 death:** bleeding, one down and one standing on him; the downed one made the horde 2, so the "lone and bleeding: face it" exemption failed. He fled with the standing one at his back: 6 hits from behind, 83 → 0. Pick-off never fired. | **Pair close (T0):** armed, one within 3 and a second standing within `PAIR_GAP` 3 behind it → flee `pair_close` on the long (horde) route; strung out, fight the first. **Rest when hurt:** health < 50 also scores rest, with calm floored at 0.6. Not clear → walk 12 tiles away from the known ones (up to 3 legs), then sit until endurance 0 and health ≥ 60. **Draining exemption** counts standing zombies only. |
| c11 | `20261204_185443_s1`, `_s2` | 5 | 0 | **s1:** 5 of 7 killed, health ≥ 99.5 throughout; `pair_close` fired 10 times. Pooled 10.2 swings per kill, 8.0 standing swings per knockdown, ground hits 73 % landed. **s2:** ~3.5 min on one tile: every inched walk `stopped` on its first tick (the cut square was blocked; ~70 re-issues a minute). Then the pack of 6 came to him. Armed and fit, the horde flee (now at 4) took a door, slipped out another, sheltered again: 4 cycles in 30 s while the pack closed 7 → 0.4 tiles; surrounded 3, health 100 → 8. | **Inch square:** the cut point must be standable (`C.standable`: floor, not solid, `isFree`); else try ±1 along the line and a tile either side. **Approach fallback:** 3 failed inches → one full routed walk; that failing → `fight_idle` `approach_blocked`. **No shelter when fit and armed:** the horde flee runs in the open (pick-off strings them out); shelter stays for unarmed, hurt or tired. |
| c12 | `20261204_192342_s1`, `_s2` | 12 | 0 | **Two packs of 5 cleared, 5 of 5** (123 s in s1, 201 s in s2). Pooled 12 engagements, 1.0 kills each, 4.4 swings per kill (kill mode 9.5), 0 deaths; `pair_close` 19, `pick_off` 2. Lowest health 55 (s1); s2 stayed ≥ 99.7. **s2:** endurance moodle 2 for 2.5 min, but a 9-pack kept chasing; `rest_move` walked away 5 times and never got clear to sit. **Harness:** pack #2 ended "quiet" in 30–43 s with 0 killed in both lives: the clear right before it took it. s1 ground hits 1 of 9 landed (small sample; c9–c12 pooled 62–73 %). | **Harness:** the new pack spawns 5 s after the clear. |
| c13 | `20261204_195058_s1`, `_s2` | 2 | 0 | Bigger packs (7, 9). 0 deaths, health ≥ 98.9, but 2 kills. **s1:** 43 horde flees, endurance moodle 2 for half the life, pick-off never fired. The 10 s horde hold kept him jogging 18 tiles from **one** zombie 12 off; the pack caught up together and he ran again, so they never strung out to the 10-tile pick gap. 24 jogs ran at moodle 2. | **Thinner hold:** fit and armed, horde mode lasts only while more than `PICK_MAX` (2) are within 12; 1–2 he fights. **Walk, not jog:** a flee with the nearest ≥ `FLEE_WALK_D` 8 off and not bleeding walks (`walk_to`). |
| c14 | `20261204_201844_s1`, `_s2` | 5 | 0 | 0 deaths, health ≥ 89, but 18.2 swings per kill. All 23 `pair_close` flees **sprinted** (18–24 tiles), so endurance moodle 2 held ~40 % of the time, and every blow at moodle 2 does ×0.2. Rest still never sat (`rest_move` 15, `not_clear` 6, `aborted` 4): a pack in sight the whole time. Another pack vanished right after its spawn (`quiet` in 45 s, 0 of 6). | **Pair close jogs:** a `pair_close` flee sprints only with one within 1.5 (`PAIR_SPRINT_D`); else `run_to`, and a walk from 8 off. |
| c15 | `20261204_204539_s1`, `_s2` | 13 | 0 | **A pack of 7 cleared, 7 of 7** (441 s, s1); s2 took 3 of 5, then 3 more of the next. Pooled 10 engagements, 1.2 kills each, 5.6 swings per kill, ground damage 0.40; **endurance moodle 0 in every summary of both lives**; lowest health 77. Baits: 9 `gone_close` (killed), 2 `joined`. `pair_close` flees: 12 jogs, 1 sprint. | — |
| c16 | `20261205_014138_s1`, `_s2` | 6 | 0 | Packs 3 of 6, 3 of 6, 0 of 6; an 8 and a 9 unfinished. s1: the pack of 8 chased with 4 in a clump; 170 s of horde flee → bait the clump → horde flee, no kill. 67 % of engagements ended in a flee. | **String out:** a chasing clump (3+ aware within 15, the nearest with 2+ others within 6) → walk away from it in 20-tile legs while it stays a clump (`string_out`, endurance < 2, health ≥ 50) |
| c17 | `20261205_021240_s1`, `_s2` | 9 | 0 | Pack of 7: 5 of 7 killed; a 9 and a 5 unfinished. String-out fired 10 times; after 8 of them **none** were chasing: the 20-tile leg lost the whole clump, then he walked back and drew it in together. Swings per kill 10.5 / 21.7: most landed ground hits left the zombie's health unchanged (old quirk, much more often here). | Legs 20 → 10, up to 6, checked each time |
| c18 | `20261205_024208_s1`, `_s2` | 5 | 0 | Packs of 6 and 5, neither finished. 10-tile legs kept the clump together behind him (s1 ~20 legs, s2 ~8 in a row with 4–6 still clumped); most of each life spent walking away, kills only in the last 1–2 min. Swings per kill 6.0 / 5.5, ground damage 0.30 / 0.64. | **Paused here (user).** Walking does not string out a clump: 20 tiles loses all of them, 10 keeps them together |
| c19 | `20261205_033603_s1`, `_s2` | 10 | 0 | **Pack of 8: 7 of 8 killed** (s1, best on 8+), 6.4 swings per kill, 1.0 kill per engagement. s2 (pack of 6, 14–15 within 30 with the locals): 3 kills; 160 s of T0 horde flees in 12–18-tile hops from up to 8. All 8 waits ended `came` after 0–14 s (one into the window). Endurance 0 throughout; lowest health 99. | — (run again for a second sample) |
| c20 | `20261205_040250_s1`, `_s2` | 5 | 0 | Same code as c19. Packs 3 of 6, 2 of 6, a 9 unfinished. s2: 12 string-outs in 4.5 min, every wait `came` -- **the clump came back together** and he walked off again; 1 kill in that time. 100 % / 83 % of engagements ended in a flee. | **Loop paused for a design call.** c19+c20: 15 kills in 4 lives, 0 deaths (c15: 13 in 2) |
| c21 | `20261205_101753_s1`, `_s2` | 5 | **1** | **Fence vault** (low fence within 8, clump on his side, nearer him than them → `climb_fence`, then hold facing it up to 40 s). One vault (s2): 4 chasing, 2 killed at the fence in 40 s, none left chasing. s1 found no fence that qualified (walk legs only, 2 kills). **Death (s2):** a crawler (prone, not knocked down) took 0 from every landed ground hit; T0 gave up on it (`stomp_no_damage`) but the agent's fight sent ~20 more stomps while it bit him, 89 → 51, then 13 at the rest, dead. | **No-damage ban:** T0's give-up bans the target 120 s, backs off it, and the stomp op refuses it (`no_damage_target`); the agent then walks 6 away and leaves it alone 120 s |
| c22 | `20261205_105034_s1`, `_s2` | 6 | 0 | Pack of 6: **5 of 6** (s2); a 5, a 9 and a 6 unfinished. 3 vaults → 1, 0 (`reflex:flee` cut it), 3 kills (3 in 37 s at the fence, s2). Walk legs + waits: 9, ~1 kill between them. No crawler stomp loops (no-damage ban held). | **Fence memory:** `world.fences` keeps low fences seen; a vault may use one up to 20 tiles off if it lies away from the clump (`VAULT_SEEK`); `climb_fence` walks him there |
| c23 | `20261205_111734_s1`, `_s2` | 1 | 0 | Packs of 7 and 9, 1 kill. 3 vaults (s2), 0 kills at the fences: they **did** come over and fall (stomps), but two up near him fired T0 `pair_close` and ran him off the fence mid-kill (s2 158 s, 438 s), then `still_in_sight` kept him off. | **Hold:** op `hold x y seconds`; after a vault the agent holds there (45 s, released after). Within 4 of it and health ≥ 50, T0 skips `pair_close` and `still_in_sight`, and horde mode needs 5+ with a clear line. Flanked / surrounded still flee |
| c24 | `20261205_114626_s1`, `_s2` | 2 | 0 | Packs of 5 and 8, 2 kills; **no fence qualified in either life**, so the hold never ran. 22 `pair_close` flees; s2: three caught him mid-flee (bitten, surrounded 2), 100 → 38, lowest 7.9. No-damage ban worked (crawler left at 501 s, s1). | **Loop paused (report).** c21–c24: 14 kills in 8 lives, 1 death -- worse than c12–c15 (32 in 8, 0) |

- **Drift check (c3–c5 against kill-mode v2, per blow):**

  | | Kill-mode v2 | Crowd c3–c5 |
  |---|---|---|
  | Standing hit damage | 0.033 | 0.035 |
  | Knockdowns per standing swing | 7 % | 8 % |
  | Ground hits landed | 54 % | 73 % |
  | Ground-hit damage | 0.23 | 0.13 |
  | Knocked-down targets that got a ground hit | **67 %** | **50 %** |
  | Ground hits per knockdown | **6.9** | **4.7** |

  The technique holds; the crowd flees broke off the follow-through. That led to `finish`.
- **Status after c15 (c12–c15, 8 lives, 0 deaths):** packs cleared in full: 5 of 5 twice (c12), 7 of 7 once
  (c15). Kills per 18-minute episode: 12, 2, 5, 13.
  - **Issue 1 (paralysis):** fixed twice. c1: `vision.far` plus approach. c9: `fight_idle` when there is
    nothing to act on. c11: a blocked inch square, plus the approach fallback. None since.
  - **Issue 2 (ground hits):** pooled landing 35–73 % per episode (kill mode 54 %); ground damage
    0.40 (c15) against 0.23. Swings per kill 4.4–5.6 in c12 and c15 against 9.5. No drift.
  - **Issue 5 (bait):** works now that he kills: in c15, 9 baits ended `gone_close` (drawn and
    killed), 2 `joined`.
  - **Rest:** built and triggered (`rest_move` 5–15 per episode), but it has never sat live: a
    pack was always in sight. In c15 endurance never reached moodle 2, so it wasn't needed.
  - **Open:** packs of 8–9 aren't cleared in 9 minutes. A pack sometimes vanishes right after its
    spawn (harness). Ground-hit landing varies a lot between lives.
- **Status after c18 (paused, user):** c16–c18, 6 lives, 0 deaths, 20 kills; no pack cleared in full.
  - **c19: 20-tile legs + wait** (`STRING_WAIT` 25 polls facing back, until one is in the window):
    every wait ended `came`; s1 took 7 of a pack of 8. The T0 horde flee (12–18-tile hops) still
    has no wait of its own: s2's 160 s of hops from up to 8 never broke contact.
  - **c20:** the wait does not split them either: a clump that loses him walks on to where he was
    together, so `came` was the whole clump again (s2: 12 legs in a row). Distance and time alone
    do not string out a pack. Candidates: a leg routed over a fence (each one vaults and falls on
    its own -- single file, and prone for a ground hit), or a doorway as a choke point.
  - **c21 fence vault:** worked the one time a fence qualified (2 of 4 at the fence, none left chasing).
    Fences that qualify are rare near the spawn: 1 vault in 2 lives.
  - **Zero-damage ground hits are crawlers** (`zfl` 5 = on floor + prone, not knocked down; damaging
    hits had `zfl` 2 = knocked down). Their bites killed him in c21.
  - **After c24:** c21–c24 = 14 kills / 8 lives / 1 death against c12–c15 = 32 / 8 / 0. Two-life
    samples swing 1–13 kills with the same code (c19 10 → c20 5), so single episodes cannot rank
    changes. Vaults: 8 tried in 8 lives, 7 climbed; at the fence 2, 1, 0, 3, 0, 0 kills.
  - **A/B, 6 lives per arm, 2026-12-05** (packs 5-9, bat, 9 min, `ZB_TACTIC`). Both arms carry
    the no-damage ban (`stomp_no_damage` -> 120 s ban + 6-tile walk-off).
    - **Arm A, vault** (`20261205_122849_s1`-`s6`): string-out (20-tile walk legs while a clump
      chases, then a wait facing back), a fence vault when a low fence qualifies, and a hold at the
      fence (no `pair_close` / `still_in_sight` within 4).
    - **Arm B, c15 + fixes** (`20261205_135016_s1`-`s6`): c15 bait/approach only. String-out and
      vault are off; the hold rules are inert.

    | | A vault | B c15+fixes | c15 original (2 lives) |
    |---|---|---|---|
    | kills (per life) | 8 (1.3): 0,1,0,6,1,0 | 8 (1.3): 2,0,1,4,1,0 | 13 (6.5): 7,6 |
    | deaths | 1 | 1 | 0 |
    | packs cleared | 1 (6 of 6) | 0 (best 2 of 9) | 1 (7 of 7) |
    | kills / engagement | 0.31 | 0.42 | 1.2 |
    | swings / kill | 13.0 | 11.1 | 5.6 |
    | ground damage / hit, land % | 0.32, 50 % | 0.05, 57 % | 0.40, 35 % |
    | engagements ended fleeing | 88 % | 84 % | 70 % |
    | flees / life (horde) | 24.8 (10.2) | 28.2 (12.0) | 21.5 (3.0) |
    | health lost / life | 32.6 | 21.8 | 11.6 |
    | time: fight / flee / loot | .61 / .21 / .15 | .57 / .14 / .21 | .73 / .07 / .20 |

    - **Result:** no difference between the tactics (1.3 kills per life each). Both are about a
      fifth of c15's 6.5, which was a 2-life high draw: c19-c24 swung 1-10 per episode too.
    - **Problems by category** (per life, A / B / c15 original):
      - *Horde flee:* 10.2 / 12.0 / 3.0. Present in both arms and the main loss: a pack of
        5+ comes on bunched, T0 sprints 24 tiles, and contact breaks before anything strings out.
      - *Close-range flee* (`pair_close` + `still_in_sight`): 10.4 / 14.0 / 14.0. About the same
        everywhere, so this is not what changed since c15.
      - *Bait:* A timeout 6.7, joined 1.5, gone_close 0.7. B timeout 1.7, joined 2.3,
        aborted 1.3, gone_close 0.5. c15 gone_close 4.5. Baits that bring a single one in
        (`gone_close`) fell from 4.5 to under 1 in both arms. The pack now comes as a group,
        or not at all.
      - *Vault (A only):* 1 vault in 6 lives, 0 kills at the fence. Qualifying fences near the
        spawn are too rare for the tactic to matter.
      - *Stalls:* A s2 lost most of its life to the furniture stall (bait walk into a couch
        square; fixed on the unmerged `claude/furniture-pathfinding-5f3378`). B had one
        `approach_blocked`.
      - *Crawlers:* 0.2 / 0.3 `stomp_no_damage` give-ups, none fatal. The ban works.
      - *Deaths:* A s3 (min health 10). B s1: worn down 100 -> 0 over ~3 min while `heal_self`
        and `loot_building` alternated after a crawler give-up. Wounds were not treated in time.
      - *Ground damage:* B 0.05 per landed hit (crawlers / zero-damage hits), against 0.32 and
        0.40. More ground swings wasted.
  - **After the A/B (user):** back to c15 (`ZB_TACTIC` default `c15`) with the furniture fix
    merged in; fence vault moves to `docs/UNCONVENTIONAL_ASSAULTS.md` (with doorway choke as its
    own sub-category), out of the default tactics.
  - **Validation, c15 + furniture fix** (`20261205_154434_s1`-`s6`, 6 lives): **20 kills (3.3 per
    life: 0, 3, 2, 10, 0, 5), 0 deaths, 2 packs cleared** (5 of 5 twice; s4 took 10). Kills per
    engagement 0.65, swings per kill 7.7, ground damage 0.15, 77 % fled. Per life: 35.3 flees
    (horde 15.3, still_in_sight 10.0, pair_close 7.0), health lost 14.8, lowest health 22 (s1).
    That is 2.5x either A/B arm and half of c15's 2-life 6.5. Horde flees are still 5x c15's.
  - **Stomp reach bug (user saw it live):** an armed ground hit takes its stance 0.65 from the root,
    then `swingTicker` gates on the HEAD guess within 1.5 -- often 1.6+ from that stance -- walks to
    the zombie's square (the half step) and fails `target_never_in_reach` after 4.5 s. 72 of 86
    such failures today were while the zombie was in `StaggerBackState`. Landed ground hits by head
    distance: < 1.5 45 %, 1.5-1.8 81 %, > 1.8 91 %, so the head gate is wrong. Fix (not applied):
    gate on the root within `STOMP_REACH` and keep facing the head; wait out a stagger/fall.
  - **Stomp reach fix applied** (`ZBB_Ops`: armed waist stance -> reach measured to the root,
    `STOMP_REACH`, facing the head; `StaggerBackState` waited out, `STAGGER_WAIT_MS` = 800).
    6 lives (`20261205_171249_s1`-`s6`): **32 kills (5.3 per life: 4, 1, 7, 5, 11, 4), 1 death,
    no pack ended `cleared`** (5 of 6, 4 of 6, 2 of 6). Kills per engagement 0.97, swings per kill
    7.2, ground land 72 %. Armed stomps: `target_never_in_reach` 0 of 127 (was 16 of 97); 73 of
    100 ground hits landed. Per life: 26.3 flees (horde 10.8), health lost 31.9.
    **Death (s4):** endurance moodle 2, a crawler took 7 stomps (`stomp_no_damage`) with 3 near,
    then flanked and bitten while fleeing: 98 -> 0 in 37 s, bleeding, no bandage carried
    (`bleeding_no_bandage`).
  - **Possibles later (user, 2026-12-06: written up, not scheduled):**
    - *Bandages into fights:* make or carry 2+ bandages before a pack (the s4 death bled out
      with none carried; `prep_bandages` only runs when rags are on hand). See 3.10d.
    - *Crawler give-up sooner:* T0 drops a no-damage crawler after 2 stomps, not 7 (s4: 7 stomps
      with 3 near, then flanked). With 3.10e: track crawlers apart and keep distance.
    - *Horde flee:* 10.8-15.3 per life against c15's 3.0. A short stop and look back after the
      24-tile sprint, so a pack that comes on bunched spreads out, in place of hops that break
      contact.
    - *Unconventional assaults:* fence vault and doorway choke, `docs/UNCONVENTIONAL_ASSAULTS.md`.
  - **String out** works mechanically (clumps lose him), but neither leg length leaves one or two out
    ahead: shamblers keep pace with a walk, so the clump either follows together or drops him. Next idea:
    break line of sight (a corner, a fence hop) instead of distance, or go back to 20-tile legs and take
    whichever one finds him first. c18 code had 10-tile legs; c19 went back to 20 plus the wait.
  - **Ground hits that land for 0 damage:** c17 s1 had 9 of 12 landed ground hits at 0; c15 had some.
    Unexplained (client-side zombie health not updated in MP?).
  - **Rest:** still never sat live; health never fell below 89 in c16–c18.
- **Inch (user, after c6):** `walk_to … inch N` routes as usual (round fences and stair
  rails) and cuts the path after N tiles (`C.inchPath`). Bait inches 2.5 at a time until the
  target or another turns, or it is within 7. The approach inches when the target has 2 or
  more others within 6, else takes an 8-tile leg.
- **Far 40:** `vision.far` lists known zombies 10–40 off (24 max), so Tom sees at least as far
  as the zombies do.
- **Open after c6:**
  - Baiting a bunched pack draws all of it. The c2 fallback (draw the nearest one) should
    likely go back to standing off, or wait for stragglers.
  - Bleeding while chased: no rip and no bandage until 13 clear tiles, which a chase of
    2 or more never gives.
  - Kills stay low: 4 in 18 minutes.
- **Rest (built, not yet seen live):**
  - Ops `sit` / `stand`. `reportEvent("EventSitOnGround")` / `forceGetUp`;
    `IsoPlayer.updateEnduranceWhileSitting` regains endurance at ×5
    (`ZomboidGlobals.sittingEnduranceMultiplier`, javap 42.22.2).
  - Agent goal `rest`: endurance moodle ≥ 2 and calm → 0.95, and the fight drops to 0.2×.
    The routine bandages first, sits with none within 15 (window or `far`), and stands at
    moodle 0 or when one comes.
  - T0 stands him up when one is in sight within 12, and any walk op gets him up first.
- **Issue 5 (bait):** baits ran (7 in c3), but most were aborted by goal changes until the
  c3 utility fix. Not yet validated.
- **Issue 2 (stomp aim):** with `KILL_TECH`, ground hits landed 80 % (c3) and 62 % (c4),
  against kill mode's 54 %. The c1 drift is fixed.

## Horde flee A/B (#42, 2026-12-06): look back after a horde flee

In the c15 + stomp-reach validation (`20261205_171249`) the T0 horde flee fired at exactly the
armed threshold (4) almost every time, every 13-40 s in the worst lives, and 1 of 43 had a kill
within 30 s of it. Lives with 1-2 horde flees took 7-11 kills; the one with 17 took 1.

- **Options** (`run_session.py --horde`, autorun cfg `horde_tactic`, `ZBB_Reflex` HORDE TACTIC):
  - *orig:* as before.
  - *look (A):* when horde mode ends, fit and armed (health >= 50, endurance moodle < 2, no open
    wound), T0 holds him facing where the pack was for up to `LOOK_MS` (20 s), until one is within
    `LOOK_CAME` (8) or any other T0 rule wants something. `R.emergency()` holds the agent's commands
    meanwhile. A first version in the agent (`fight_zombies`) never fired live: after a horde flee
    the agent picked `loot_building` or `flee_area`, not the fight.
  - *n5 (B):* fit and armed (health >= 70), the horde needs 5, not 4.
- **Arms** (6 lives each, packs 5-9, bat, 9 min, Rosewood):

  | | orig (`20261206_071640`) | orig, day before | A look (`20261206_043355`) | B n5 (`20261206_055748`) |
  |---|---|---|---|---|
  | kills per life | 4.0 (4,2,7,3,4,4) | 5.3 | 3.5 (2,7,7,0,4,1) | 3.8 (1,6,4,3,3,6) |
  | deaths | 0 | 1 | 0 | 1 |
  | armed horde flees per life | 6.2 | 6.8 | 8.5 | 4.0 |
  | health lost per life | 18.1 | 32.6 | **0.3** | 13.3 |
  | lowest health | 61 | 0 | **98** | 40 (the death) |
  | kills per engagement | 0.68 | 0.97 | 0.62 | 0.82 |

  - Looks ended `came` 49 times, `reflex` 9, `unfit` 9, `timeout` 1: the pack does come back.
  - B's death (s4): a horde flee ran into ~26 Rosewood locals (n 22-26), surrounded 12.
- **First read:** kills per life looked like noise and health did not (with *look* no life fell
  below 98, against 61-73 in three of six control lives), so *look* was made the default.
- **Check of that default** (`20261206_083712`, 6 lives, look state reset fixed so every look
  holds the agent): **2.3 kills per life** (0, 2, 1, 3, 6, 2), 0 deaths, 1.2 health lost per life,
  9.8 armed horde flees per life. 79 of 124 looks ended in a new horde: standing still lets the
  pack close in bunched, and he runs again.
- **Pooled, 12 lives each:** *look* 2.9 kills, 0 deaths, 0.8 health lost per life; *orig* 4.7
  kills, 1 death, 25 health lost per life.
- **Result:** threats left alive come first (owner, 2026-12-06), and *look* leaves 40 % more of the
  pack standing. **orig stays the default**; *look* and *n5* stay selectable with `--horde`. #42
  stays open: neither option lowered the horde-flee rate with kills held.
- **Also in this change (#44):** T0 gives up on a target after 2 landed ground hits in a row that
  take no health at all (`STOMP_ZERO_HARD`, true zeros under `STOMP_ZERO_DMG`), not 4 weak-or-zero
  ones. Live (`20261206_083712`): at most 2 zero-damage landings in a row on one target in
  every life (the c15 + stomp-reach validation had 3-4 in four of six lives).

## Bandages before the pack (#43, 2026-12-06): rip a worn shirt

10 of 30 crowd lives on 2026-12-05/06 bled; fresh characters carry no bandage, and the
pre-fight prep only ran with a curtain in view (8 times in 30 lives). The c15 + stomp-reach s4
death bled out with nothing to bandage.

- **Option `strip`** (`agent/routines.py` PREP FROM A SHIRT, `run_session.py --prep`): calm (none
  within 12), no clean bandage, no rag, no curtain in view -> take off one worn cotton item
  (`strip`, outer layer first) and `rip` it before the fight. Once per 10 min after a success; a
  try cut short by a flee is retried. The state now marks worn rippable cotton (`cotton`).
- **Arms** (6 lives each, packs 5-9, bat, 9 min, Rosewood):

  | | orig (`20261206_111811`) | strip (`20261206_095915`) |
  |---|---|---|
  | kills per life | 3.5 (6,0,3,4,3,5) | **4.3** (0,4,6,4,10,2) |
  | deaths | 0 | 1 |
  | health lost per life | 18.8 | **8.0** |
  | lowest health | 27 | 59 (before the death) |
  | lives that bled | 4 | 2 |
  | bleeding with nothing to bandage (T0 rip / strip) | 6 | 0 |
  | kills per engagement | 0.70 | 1.18 |

  - Prep ran in all 6 strip lives: 1-5 bandages made in 5; life 1's try was cut short by a flee
    (the retry fix came after it).
  - The strip death (s6) was a drag-down: a horde flee ran into a pack, surrounded 5-6, 100 -> 0 in
    ~15 s. No bleed was left open; the bandages played no part.
- **Result:** more kills and less than half the health lost. **strip is the default.**

## Ground hits and flee chains (#4, #54, 2026-12-06)

User report: the first ground hit on a downed zombie lands, then Tom turns to a new head guess, misses or does nothing, and walks away. 307 bat ground hits over six arms: follow-ups with the head guess under 1.6 tiles off did damage 1 time in 25, and Tom never moved after the first hit. `ZBB_Ops` GROUND TACTIC (`run_session --ground`):

| Arm (6 lives, same-day control) | Kills per life | Deaths | Health lost per life | Ground hits per ground kill |
|---|---|---|---|---|
| orig 20261206_141318 | 5.3 | 1 | 19.2 | 3.6 |
| far 20261206_153237 | 6.0 | 0 | 0.7 | 1.8 |
| settle 20261206_165443 | 4.0 | 0 | 7.9 | 2.4 |

`far` (walk round to the feet side when the head guess is too close) is the default. `settle` (wait out the fall) let them get back up.

Both deaths of the morning arms ended long chains of horde flee legs 140-165 tiles from where the fight began. `ZBB_Reflex` FLEE TACTIC `tether` (`run_session --flee`) bends the route back toward that point: 3.3 kills per life against the control's 5.3, so `orig` stays the default.

## Looting the kills (#51, 2026-12-06)

Once no zombie is within 12 tiles, Tom searches the unsearched bodies within 8 tiles (nearest first, 3 at most). He takes what he still needs: rags, bandages, medicine (DisplayCategory FirstAid), keys (ItemType base:key), a weapon or a bag. A search cut short by a reflex is retried at the next calm moment. A corpse's clothes read `isEquipped()` true (the container's parent is an `IsoDeadBody`, javap 42.22.2), so `ragSource` accepts clothing on a dead body.

| Arm (6 lives) | Kills per life | Deaths | Health lost per life | Notes |
|---|---|---|---|---|
| control 20261206_210424 | 2.3 | 1 | 38.2 | |
| loot 20261206_194547 | 6.0 | 0 | 0.0 | 87 bodies searched, rags not yet taken |
| loot 20261206_222745 | 5.0 | 0 | 8.7 | items taken in 4 of 6 lives |

`loot` is the default (`run_session --bodies`).

## Packs left unfought (#6, #57, 2026-12-07)

The "vanishing" packs of #6 did not vanish. In all 13 early "quiet, 0 killed" ends, the server logged "Horde spawned" and no reflex fired. Tom walked or ran 30-49 tiles from the spawn point while the unaware pack stayed put. The harness now logs such an end as `left` (`run_session.PACK_LEFT_R`).

The cause was the evading bonus (scenario #12, "keep going 40 tiles past it"): 151 of 328 `flee_area` picks scored exactly that 0.7. `utility.py` EVADE TACTIC `pack` (`run_session --evade`) drops the bonus while Tom is armed, fit, rested and unwounded.

| Arm (6 lives, same day) | Kills per life | Deaths | Health lost per life | Packs left |
|---|---|---|---|---|
| control 20261207_032144 | 5.2 | 1 | 33.9 | 7 |
| pack 20261207_020135 | 6.5 | 0 | 0.4 | 3 |

`pack` is the default.

## Picking the weapon back up (#59, 2026-12-07)

In the 3-hour baseline 20261207_064336_s1, Tom lost his bat at 08:29 during a flee across a fence and stayed unarmed for 75 minutes. A run or sprint vault can trip: `ClimbOverFenceState.shouldFallAfterVaultOver` rolls 10 in 100 for a sprint, plus 10 for each level of tiredness, heavy load or pain (javap 42.22.2). The fall calls `dropHandItems`, and nothing picked a floor item up again.

T0 now notices when a real weapon leaves his hands and is not in his inventory. It finds the weapon on the floor (`ZBB_Ops.findFloorItem`) and logs `weapon_dropped`. The new op `take_floor` picks a floor item up. `run_session --regrab` chooses who goes back for it:

- `fetch`: the agent goes back when no zombie is within 12 tiles (`routines.fetch_dropped`).
- `grab`: T0 also picks it up at once when no zombie is within 4 tiles.

Real falls are too rare to measure in 9 minutes, so the arms used `--drop-test`, which drops the weapon during a flee every 4 minutes.

| Arm (6 lives, same day) | Drops | Re-armed | Kills per life | Deaths | Health lost per life |
|---|---|---|---|---|---|
| orig 20261207_214552 + 220215 | 8 | 1 (a looted weapon) | 1.8 | 1 (+1 anti-cheat kick) | 14.3 |
| fetch 20261207_150502 | 10 | 5 | 2.7 | 0 | 0.2 |
| grab 20261207_162412 | 10 | 5 | 2.3 | 0 | 0.8 |

`fetch` is the default. The anti-cheat kick came from unarmed Tom punching too fast (`AntiCheatHit`, "attack rate is too high").

## Food and water in long runs (#60, 2026-12-08)

**Problem.** In the 3-hour baseline (`20261207_064336_s1`) Tom ate once and drank five times.
He saw 39 grocer stands, 23 metal shelves and 7 fridges holding items but never searched them,
because `loot()` only looks within 25 tiles and he passed the store while fleeing. Around
Rosewood nearly every water source he sees is tainted (3,689 of 3,699 in one life), because the
mains are off. Clean taps were 40 to 700 tiles away.

**Arms.** Each arm ran 4 or 5 lives of 20 minutes with `--fast-needs` (StatsDecrease 1: hunger
and thirst at x2, restored after the run), a bat and a pack of 5 to 9:

| Arm | Kills/life | Deaths | HP lost/life | Mean hunger / thirst | Peak hunger / thirst | Eats | Drinks |
|---|---|---|---|---|---|---|---|
| baseline (5 lives) | 5.5 | 4 | 57 | 0.23 / 0.14 | 0.44 / 0.34 | 2 | 0 |
| pantry | 6.0 | 0 | 0 | 0.31 / 0.23 | 0.53 / 0.44 | 3 | 0 |
| pantry + sip | 8.2 | 0 | 14 | 0.32 / 0.28 | 0.56 / 0.54 | 0 | 0 |
| pantry + tether | 1.8 | 1 | 42 | 0.29 / 0.23 | 0.54 / 0.47 | 0 | 0 |
| **pantry + taint** | 7.2 | 0 | 0 | 0.32 / 0.19 | 0.56 / 0.41 | 0 | 1 |
| pantry + drinks | 6.2 | 2 | 42 | 0.23 / 0.17 | 0.45 / 0.36 | 2 | 0 |

- **pantry** (`--food`, now the default): hungry, carrying no food and no food-type container
  within 25 tiles: walk to the remembered unsearched one most likely to hold food (grocer stand,
  fridge, shelves; weight over distance) within 300 tiles, then loot there.
- **sip**: thirst 0.1 or more, nothing carried, a clean source within 20 tiles and calm: drink now.
- **tether**: sip, and pantry walks only to food within 60 tiles of known clean water. Dropped.
- **taint** (`--water`, now the default): sip, and with thirst 0.25 or more and no clean source
  within 40, drink from a tainted one within 40. TaintedWater (`fluids.txt`, 42.22.2) has
  Poison maxEffect Medium: sickness, not death, unless repeated.
- **drinks**: taint, and soda and juice count as water (`ZBB_Ops` waterIn: all-Beverage,
  not poisonous, no alcohol). No can was found in its 4 lives, so it stays an option.

**Reading.** Pantry was the clear food win. The water arms barely drank at all: under the test
pack, almost every water walk was cut short by a flee (in one life, 8 of 8). The one taint-arm
drink was at a clean tap; no tainted source was near enough to use. Taint scored best of the water arms and costs nothing when
clean water is near. Boiling tainted water is tabled as #62.

## Resting and getting in through windows (#5, #22, 2026-12-09)

**Rest.** In the #59 and #60 runs rest was picked 9 times and never ended "rested": 4 interrupted,
4 not clear, 3 aborted. The aborts were rest working. Sitting took endurance from moodle 2 to 1
in 7 to 14 s, then the pick lapsed (it needs moodle 2 or more) and the selector moved on.

**Windows.** The climb, smash and clear-glass ops already work live: each verifies the world
change, and hundreds completed between Nov 28 and Dec 8. But from Dec 3 to 8 only 49 of 93
window entries for a container got Tom inside. 13 failed as climb_window "window_closed" right
after open_door completed on the same window. 17 failed "unreachable" on the walk.

**Forcing.** A first arm of 6 lives × 9 min with the test pack was never tired and met no window,
so it measured nothing. These arms use `--tire-test` (calm, every 2.5 min: sprint until moodle 2)
and `--window-test` (calm, every 2.5 min: enter the nearest window within 25). They run without
`--pack`, which kept Tom too busy for either test.

| Arm (6 lives × 9 min) | Time tired (moodle ≥ 2) | Rest outcomes | Sat |
|---|---|---|---|
| rest orig `20261208_213130` | 9 % | 16 aborted | 153 s |
| rest finish `20261208_225411` | 5 % | 1 rested, 9 timeout, 2 aborted | 1229 s |
| **rest aware** `20261209_001648` | 5 % | 6 rested, 6 timeout, 1 aborted | 978 s |

| Arm (6 lives × 9 min) | Window entries | Windows met |
|---|---|---|
| window orig `20261209_013931` | 15 of 19 | 15 smashed, 4 locked (3 failed) |
| **window retry** `20261209_030154` | 18 of 18 | 18 smashed |

- **rest aware** (`--rest`, now the default): once sitting, rest holds while the moodle is 1 or
  more. Only a zombie that can reach him and either sees him or is within 8 tiles stops the rest.
  `finish` is the same without the second part.
- **window retry** (`--window`, now the default): a window still shut after opening it is smashed,
  cleared and climbed; when one can't be reached, the next nearest is tried, up to 3.

**Reading.** Aware halved the time tired and finished 6 rests against 0. The window arms are
weak evidence: the retry arm only met already-smashed windows, so its new paths never ran live.
It is the default because it only acts on the failures seen in Dec 3 to 8 and is unit-tested.

## Walking round furniture (user, 2026-12-05: zombie behind a couch, Tom stalls)

Live `20261205_122849_s2`, from ~330 s: the bait is in "go" mode (`BAIT_GO_AFTER`) for zombie
7564, 5.4 off, square (8445, 11726). Every `walk_to` to that square acks `failed stopped` ~0.5 s
after issue (T0 `op_stopped ISWalkToTimedAction`), re-issued every ~0.5 s; Tom stays at
(8448.5, 11729.5) the whole time, bait `fails` 35+.

Diagnosis (javap / game Lua, 42.22.2):

- `ISWalkToTimedAction:update` calls `forceStop` when `PathFindBehavior2.update` returns
  `Failed`. In ~0.5 s that is the path request failing (`Failed(Mover)` sets the finder's
  progress to `failed`); `WalkingOnTheSpot` needs far longer (400 ticks). The game found no
  path to that square.
- The pathfinder marks a square `BIT_SOLID` from `isSolid() || isSolidTrans()`
  (`SquareUpdateTask`): a couch / table / counter square is solid to it. A goal on, or boxed in
  by, furniture fails at once.
- Our own router never got a say: `routeFor` hands any walk with a zombie within
  `ROUTE_THREAT` (6) straight to the game. Its A* (`edgeCost`) would have gone round: it
  refuses any square that is not `isFree(false)`, which is false on `solid`, `solidtrans`, trees
  and no-floor squares (moving objects are ignored with `false`).
- The agent re-issued the identical walk forever: the go loop ignored the ack.

Fix:

- `walk_to adj=N` (0–3) is an ENGAGE walk: `ZBB.Ops.approach` runs Tom's A* (`O.route` with a
  goal predicate) to the nearest-by-path STANDABLE square (`C.standable`) within N (Chebyshev)
  of the target, never onto it, round furniture and walls; the game gets the waypoints. Already
  there: `completed adjacent`. No such square reachable: `failed no_route` (not `stopped`).
  An agent `walk_to` whose target square is not standable gets `adj=1` automatically; reflex
  (internal) walks are unchanged.
- Bait "go" walks send `adj: 1`. `BAIT_GO_FAILS` (3) failed go walks in a row to one target end
  the bait `no_route`, log `bait_give_up`, and skip that target for `BAIT_SKIP_S` (60 s):
  `pick_bait`, the fight window, the far list and the hidden list ignore it, unless it comes
  within `BAIT_ENGAGE`, where it is still fought.

Tests: `tools/test_bridge.py` FURNITURE (couch between Tom and the zombie, couch on the
zombie's square, boxed in -> `no_route`, adjacent, plain walk unchanged);
`agent/test_agent.py` GO GIVE-UP. Not yet validated live.

## Healing that cannot act (#75, 2026-12-14)

Point 9 proof run `20261213_100709_s1`: after a bite one scratch was left open with no rag,
bandage or shirt left. `features()["bleeding"]` counts open wounds, so heal_self scored 0.9 on
its "strip a shirt and rip it" branch, but the routine strips only for the bleeding flag: 242
routine ends with no command, Tom held still 80 min next to water, hp 60 -> 4, death at 2 h 42.

- `--heal` (agent/utility.py HEAL TACTIC), default **both**: *able* -- heal_self scores only when
  its routine can act (a real bleed, or a clean bandage or rag for an open wound; curtains are
  left to loot because they flicker in and out of view); *backoff* -- a failed heal_self scores
  0 for 60 s (`heal_idle`).
- Sprints: 32 x 9 min over 3 rounds (plain packs; `--wound-test` drops carried dressings;
  `--wound-test` with packs stopped after the first undressed wound). The stall never came back
  in any arm, orig included (it needs hours of calm, real hunger and a looted-out area), so no
  arm separated; deaths orig 1, able 0, backoff 2, both 1, all to packs.
- Proof run `20261214_071846_s1` (both, 190 min, point 9): stuck 1.24 % (was 79.3 %), longest
  64 s (was 3085 s), heal_self 30 s in total, no failed heal; a bite at 148.6 min was dressed
  and food, shelter, flee and water ran after it (life survived the last 41 min). 3 deaths,
  all crowds at endurance 0-1 (#42, #54); first life 1.84 days (baseline 2.67). Gate 17 failed
  (14.3 switches per in-game h, flee_area thrash: #79).

## Non-food "food" (#77, 2026-12-14)

Point 9 proof run (#75 log): from 31 min on the only Food item carried was a `Base.Cigarillo`
(`isFood()`, script `HungerChange = 0.0`). The bridge flagged it `food`, so the T0 eat reflex
picked it 324 times (about every 25 s) for 130 min while hunger rose to 0.92, and `food_n` = 1
kept find_food at x0.6.

- `ZBB.Ops.nourishes(it)`: Food counts only if `getHungChange() < 0` (javap 42.23.0; a getter
  error keeps the old behaviour). `safeFood` requires it, so the eat reflex, the `eat` op and the
  loot Food tag skip cigarillos and single cigarettes; `ZBB_State` sends them as neither `food`
  nor `unsafe_food`.
- A bug fix, not a dev choice, so no A/B: 9-min sprints can't reach the shape (30+ min with only
  a cigarillo). Tests: `tools/test_bridge.py` #77 (no eat, state flags, loot tag, apple over
  cigarillo, missing getter), `agent/test_agent.py` #77 (food_n 0, find_food at full urgency).

## Not yet measured against PLAN

- **3.3:** met 2026-12-10, **10 of 10** (`tools/scenarios.py --trials loot_house
  learning/runs/20261210_052719_s*`): 81-90 % searched, out in 3.5-5.5 real min, no deaths,
  after two more fixes: the door of an unlooted house right by him counts as new even in a
  visited cell (he walks up to it and opens it), and he goes back upstairs while known
  containers up there are unsearched. The first set was **6 of 10**
  (`learning/runs/20261209_212545_s*`). House 10801,10032 (the user's 10809,10035): 2 floors, 17
  room defs, 42 container squares. Time read as 8 REAL minutes (the user: unspecified times are
  real time). Passes: 83-90 % searched, food and water taken, out in 3-5 min, no deaths. Fails:
  started on a neighbour's house (2), left after a fight at 69 %, never came out (1).
  Loot changes behind it: the house he is in (or just stepped out of, within 20 tiles) comes
  first; once a floor is done he walks up the stairs (`vision.building.up`, 3 tries); explore
  targets are at street level.
- **3.4:** survive ≥ 3 in-game days unattended, 8 of 10 runs. At `DayLength=3` that's 3 real
  hours per run. The runs so far are 20 minutes, about 8 in-game hours.
