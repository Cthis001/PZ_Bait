# Project ZOMBIE — session handoff

**Written:** 2026-09-26 · **Read this first in a new session.**
Everything below was verified by running it, not recalled.

> **2026-12-05:** this is a September snapshot. Current status and results are in
> `docs/AGENT.md` and the GitHub Projects board. Machine-specific details moved to
> `HANDOFF.local.md` (local only).

> **2026-12-14 handoff (thread "Fix heal_self stall"; PR 78):**
> - **Done:** #75. heal_self scores only when its routine can act, and backs off 60 s after a
>   failure (`--heal both`, the default; agent/utility.py HEAL TACTIC). Point 9 proof run
>   20261214_071846_s1: stuck 1.24 % (was 79 %), longest 64 s, no heal hold; a bite was dressed
>   and food, shelter and water ran after it. Plan and results: docs/ISSUE_75_PLAN.md.
> - **Learned:** 9-minute sprints can't reach the stall (36 tried, 3 forcing levels); it needs
>   hours of calm, real hunger and a looted-out area. `--wound-test` exists for future heal A/Bs.
> - **Open:** gate 17 thrash at point 9 (#79), cigarillo counted as food (#77), crowd deaths
>   (#42, #54: all 3 deaths in the proof run).
>
> **2026-12-13 handoff (thread "Muldraugh panel runs"; PRs 73-74 merged):**
> - **Done:** PLAN 3.4a-d (#29-#32). `--start-at muldraugh:N` starts at seed panel point N (0-9,
>   checked against `spawnpoints.lua`). `gate_report.py` prints days survived, deaths and D6 per run, and
>   "survived >= 3 in-game days in k of N" (`learning/metrics/survival.py`). 3-hour runs now go unattended.
> - **Baselines (agent, reflex, no clearing):** point 4 x3 = 3, 6 and 11 deaths; point 9 = 1 death
>   (bitten; 2.67 days). M3 0 of 4. D6 over the 4 runs: 0.98 per 30 min. Deaths are almost all hordes at
>   endurance 0-3 (#42, #54). Point 9 showed `heal_self` holding Tom still for 2 h after a bite (#75).
> - **For M3 runs use `--minutes 190`:** a full 180 minutes comes out just under 3 in-game days (about 2.97).
> - **Next:** the crowd deaths (#42, #54) and #75, then the M3 panel (10 points, 8 of 10 must pass).
>
> **2026-12-13 handoff (thread "farm, forage, build, boil water"; PRs 66 and 68-71 merged):**
> - **Done:** skill ops proven live (forage, build, dismantle, mechanic, fire, boil, harvest);
>   loot trial PLAN 3.3 10 of 10 (#9); regression scenarios 2, 10 (#35, #37) and 1, 4, 8
>   (#34, PLAN 3.9a) pass live. Night shelter (`--night shelter`, routines.hole_up) is the
>   default; the client rejoins after a server restart by itself.
> - **Open problem seen on the way:** by day in Muldraugh Tom still dies to crowds (4 deaths in
>   the two night-shelter runs, all horde / surrounded drag-downs) -- #42 / #54 territory.
> - **Next plan task:** 3.4a (#29) start runs at the 10 Muldraugh panel points, then 3.4b-d
>   (#30-#32) toward the M3 soak (3.4, #8). Remaining 3.9 work: 3.9c, 3.9e, 3.9f (#36, #38, #39).
> - **How runs go:** the scenario and run commands are in `tools/scenarios.py` (each scenario's
>   comment) and `docs/AGENT.md`; one game session at a time; re-judge with
>   `python tools/scenarios.py --judge RUN NAME` or `--trials NAME DIRS...`.

---

## 1. What this is

An AI agent named **Tom** that plays **Project Zomboid Build 42.20.4** in real time on a
private multiplayer server alongside humans, and measurably improves over time.

**Tom's persona:** shift manager at a shoe store, played high-school basketball, never
college. Witty, dark-humoured fatalist. Persistent and relentless. Speaks little.

**Tom's build** (verified against the game files, balances to exactly 0):
Burger Flipper +2 · Hearty Appetite +4 · Fast Metabolism +2 · Gymnast −5 · Cat's Eyes −3.
He starts underweight and needs above-average calories — a deliberately hard start.

---

## 2. Locations

Machine-specific paths, the server name, the Python path and the hardware are in
**`HANDOFF.local.md`** (not committed; `*.local.*` is gitignored). Ask the project owner
for a copy. The generic layout:

```
<project root>/                         this repository
<PZ install>/                           Steam: steamapps/common/ProjectZomboid/
  media/lua/                            vanilla Lua: grep this before assuming any API
  media/scripts/generated/items/food.txt         nutrition data (722 items)
  media/scripts/generated/characters/            traits + professions (the real source)
  media/maps/Muldraugh, KY/spawnpoints.lua       the 10-point seed panel
  projectzomboid.jar                    Java classes: decompile when Lua has no answer
<Zomboid user dir>/                     ~/Zomboid
  Server/<server>.ini                   server config (Mods=, anti-cheat, sleep, chat limits)
  Server/<server>_SandboxVars.lua       DayLength=3 (1 in-game day = 1 real hour)
  mods/                                 installed mods (copy from repo mods/)
  console.txt                           primary diagnostic for load failures
  Logs/*DebugLog-server.txt             server-side errors (coop spawns a separate process)
```

Python 3.14 with `pip` and `lupa`. A local Ollama with qwen3:0.6b / 1.7b / 4b is only
needed for the benchmark scripts in `bench/`.

---

## 3. Status — Phase 0 CLOSED, all five spikes passed

| spike | question | verdict |
|---|---|---|
| **NV1** | 4 Hz state writing without a frame hitch? | **PASS** — 3.28 ms/sample, frame impact statistically **zero** |
| **NV2** | can a mod enqueue actions in MP and have them persist? | **PASS** — 5/5 probes, zero reverts |
| **NV3** | chat send/receive without the UI focused? | **PASS** — 1–2 ms round trip from `OnTick` |
| **NV4** | mod survives `DoLuaChecksum` + anti-cheat? | **PASS** |
| **NV6** | externally built timed actions, incl. crafting? | **PASS** |

**Tom can see, act, and talk.** No spike forced an architectural redesign.

`PLAN.md` carries **40 verified facts, V1–V40.** Read that table before re-deriving anything.

---

## 4. Code that exists and passes

```
learning/metrics/acquisition.py        253 lines   the acquisition_rate metric
learning/metrics/parse_ledger.py       127 lines   JSONL -> Ledger, use/loss classification
learning/metrics/test_acquisition.py   216 lines   22 tests
learning/data/food_table.json                      722 items, 597 with real Calories
tools/extract_food_table.py            110 lines   regenerates the above from the install
tools/luacheck.py                       50 lines   Lua 5.1 syntax gate (lupa)
tools/test_state_build.py              243 lines   runs ZBPerf_State.lua on a stubbed API
tools/test_paired_sampler.py           112 lines   validates the paired frame-gap sampler
tools/test_acq_pipeline.py             285 lines   runs the REAL ledger Lua end-to-end
mods/ZombieSpikeNV1/  ZBPerf_{Main,Sampler,State}.lua     perception + frame benchmarking
mods/ZombieSpikeNV2/  ZBSpike_{Main,Probe,Log}.lua        action probes
mods/ZombieSpikeNV3/  ZBChat_Main.lua                     chat probes
mods/ZombieAcq/       ZBAcq_Ledger.lua                    acquisition ledger (UNTESTED IN GAME)
```

### Verify everything still works: run these five
```bash
python tools/luacheck.py                      # 8/8 files parse cleanly
python tools/test_state_build.py              # ALL CHECKS PASSED
python tools/test_paired_sampler.py           # PAIRED ACCUMULATOR VERIFIED
python learning/metrics/test_acquisition.py   # ALL TESTS PASSED  (22)
python tools/test_acq_pipeline.py             # ALL PIPELINE TESTS PASSED
```
**All five passed as of 2026-09-26.** If one fails, that is a regression, not a surprise.

---

## 5. THE NEXT TASK

> **2026-11-27: sessions can now run unattended.** `python tools/run_session.py --minutes N`
> starts a dedicated server, joins, starts the ledger, quits, saves and scores the session.
> See `docs/AUTORUN.md`. The manual setup below is superseded for ledger runs.
>
> **2026-11-27: bridge 0.1.0 is live** (PLAN 2.1, 2.2, 2.3, 2.5 and 2.8). It writes
> `state.json` at 3.8 Hz (2.6 ms per build) and reads validated commands from `cmd.json`.
> `walk_to` works end to end, and the kill switch takes 250 ms. Live probe: 13/13. See
> `docs/BRIDGE.md`.
>
> **2026-11-28: task 2.4.** 28 of 30 ops are built and 26 are proven live (judged by world
> change in `state.json`). Run probes with `--clear-zombies 60`: spawned zombies persist in the
> world. Open: `climb_window` (no window has been in range yet), a real `harvest` (needs crops
> to grow), and `forage` / `build` (not built). See "Ops: live status" in `docs/BRIDGE.md`.
>
> **2026-11-28: the T0 reflex layer (task 2.7) is live** (`ZBB_Reflex.lua`, `--reflex`). With no
> agent and 2 zombies a minute, Tom survived 183.6 in-game minutes, reacted within 100 ms in 11
> of 11 engagements, and ate, bandaged and armed himself. Next on the critical path: 3.3/3.4,
> the agent runtime.
>
> **2026-11-28: agent runtime (3.1/3.3/3.4) built.** `agent/runtime.py` runs under the supervisor
> (`--during agent/runtime.py`). It has a utility selector over the 9 goals, generator routines,
> and a world model. Best live run: 50 searches and 3,317 kcal credited in 20 minutes. Not yet
> measured: the 3-in-game-day soak (3.4) and the 6-room-house trial (3.3). See `docs/AGENT.md`.

**Validate the acquisition ledger in a live game.** Everything else is done or deferred.

### Setup
1. In `<Zomboid user dir>/Server/<server>.ini`, set `Mods=ZombieAcq`
2. Enable **ZOMBIE Acquisition Ledger** in the in-game Mods menu (**both** are required:
   in coop the server INI decides what loads, and an unlisted mod silently never loads)
3. Check for orphaned servers first:
   `powershell -NoProfile -Command "Get-Process java -ErrorAction SilentlyContinue"`
   Any `java.exe` alive while PZ is closed holds UDP 16261 and the next launch fails
   during "initializing the save". Kill with `Stop-Process -Id <id> -Force`.
   (`taskkill //PID` does **not** work in git-bash: the `//` is mangled.)

### Run
Right-click ground → **ZOMBIE Acquisition** → **START ledger**. Then ~20 minutes: loot
food, forage, eat something, fill a water bottle, leave perishables in a container.

### Analyse
```bash
python learning/metrics/parse_ledger.py ~/Zomboid/Lua/zombie/acquisition_ledger.jsonl
```

### Three things that must be confirmed — all currently unverified
1. **Water events fire at all.** `getFluidContainer():getAmount()` came from an API scan,
   never seen working on a real bottle.
2. **The 6-tile rot-sweep radius is a guess.** A bigger base leaves hoards outside it.
3. **Equipping into a worn bag** may read as a removal; it should classify as a use.

The PLAN 4.3 success criterion — ledger vs inventory delta within 5 % over a 3-day run —
still needs a real session.

---

## 6. Decisions that are FROZEN — do not change casually

### `SCORING_TEMPLATE.md` v3
```
composite = 0.25 survival_days
          + 0.35 food_security_rate
          + 0.25 pref_weighted_xp_rate
          + 0.15 base_security          (sums to 1.00, verified)

food_security_rate = 0.50 acquisition_rate + 0.30 responsiveness + 0.20 (1 - distress)
```
Amended 2026-09-26: `safe nights slept` → **`nights survived`** (sleep is off in MP).
Consequence recorded: survival is now effectively **0.30** of the composite, because
`nights survived` correlates ~1.0 with `survival_days`. Deliberate.

### `acquisition_rate` — eight decisions, in `docs/ACQUISITION_SPEC.md`
```
rate = (kcal_credited + water_credited) / days_survived
source weights : farmed/hunted/fished 2.0 · foraged 1.5 · looted 1.0
water          : capped 3 units/day, 250 kcal-equivalent each
credit revoked on LOSS (rot/drop/death), PRESERVED on USE (eat/cook/plant)
```

### Campaign parameters (`docs/SCOPE_TRIM_v3.md`)
```
goal enum    : 9 goals (was 20)
weights      : 9, population 10, 25 generations
tuning panel : 4 runs     promotion: full 20 + 10 held-out seeds
run length   : 5 in-game days = 5 real hours
parallel     : 3 instances, P-CORES ONLY
=> 1,000 runs, ~2.3 months  (was 20.8 years)
```
`DayLength`, run length and parallelism are **scoring-relevant**. Changing any of them
mid-campaign invalidates every earlier comparison.

---

## 7. Traps that have already cost time — do not rediscover these

1. **"Queued without error" is not a pass.** Under server authority the server can accept
   then silently revert. NV2 checks at ~4 s *and* ~15 s. A stale Java object reference
   produced a false REVERT that nearly triggered an unnecessary redesign.
2. **Always run a control arm.** NV1's A/B#1 showed 158 ms frame gaps with **zero writes**
   — something else was loading. Without the `off` baseline I would have failed NV1.
3. **`getNumVisibleZombies()` alone undercounts badly.** "Visible" = in the view cone.
   Always sum `visible + chasing + veryClose` (vanilla does). Two 20-minute outdoor runs
   reported `peak=2` before this was found; after the fix, `peak=43`.
4. **In coop, `Server/<server>.ini` `Mods=` decides what loads** — not just the client menu.
   An unlisted mod never loads and produces zero output with no error.
5. **Orphaned `java.exe` holds UDP 16261** and presents as save corruption.
6. **The host account is admin, so chat limits did not apply.** `ChatMessageCharacterLimit=200`
   and `ChatMessageSlowModeTime=3` are real for Tom (an ordinary player) but were bypassed
   by `IgnoreChatSlowMode` during testing. **Assume both apply. Re-test from Tom's account.**
7. **Numbers in specs can be wrong by 100×.** The kcal fallback was specified as
   `|HungerChange| × 1000`; measured against 572 items carrying both fields, the real
   median ratio is **10.6**. Extract data from the install, never hand-enter it.
8. **F6 is vanilla "Fast Forward x3."** Free F-keys: F7, F8, F9, F12.
9. **`python -c` one-liners get flagged for approval and can hang.** Write a script file.
10. **Check claims against the game files before objecting.** A trait-build dispute was
    settled by the files, after grepping the wrong directory first.
11. **`sed -i` in this git-bash converts CRLF files to LF.** It did this to `<server>.ini`. Edit
    game config files with a Python script using `read_bytes`/`write_bytes`. A backup from
    before the ZombieAcq edit is at `Server/<server>.ini.bak_preacq` (see HANDOFF.local.md).

---

## 8. Corrected latency (authoritative — `bench/bench4_results.json`)

| model | CPU | GPU |
|---|---|---|
| qwen3:0.6b | 2.15 s | 0.45 s |
| qwen3:1.7b | 4.07 s | 0.58 s |
| qwen3:4b | 9.42 s | 0.84 s |

`BENCHMARKS.md` is **SUPERSEDED** — its 1.87 s headline was a prompt-cache artifact.
Use `BENCHMARKS_CORRECTION.md` and `LATENCY_BUDGET.md`.

**The hard invariant:** no decision with a sub-second deadline may depend on any process
outside the game's Lua tick. T0 reflex is pure Lua, ~100 ms, and must survive 20 in-game
minutes with the entire Python side switched off.

---

## 9. Read these, in this order

| file | why |
|---|---|
| `PLAN.md` | v2.0, 614 lines. The V1–V40 fact table is the single most useful thing here |
| `SCORING_TEMPLATE.md` | v3 FROZEN. What "better" means |
| `docs/SCOPE_TRIM_v3.md` | the current scope — 9 goals, 2.3-month campaign |
| `docs/ACQUISITION_SPEC.md` | the 8 decisions behind 17.5 % of the score |
| `docs/ACQUISITION_INSTRUMENTATION.md` | why inventory diffing beats event hooks |
| `LATENCY_BUDGET.md` | the four-tier model and the T0 invariant |
| `docs/SLEEP_DISABLED_IMPACT.md` | why sleep being off mattered more than expected |
| `docs/CAMPAIGN_FEASIBILITY.md` | the panel, and the 20.8-year arithmetic |
| `docs/NV1_RESULTS.md`, `NV1_LOADED_RESULTS.md`, `NV3_VERDICT.md` | spike evidence |

---

## 10. Open questions

1. **Tom's separate Steam account / PZ install** is still not set up. Needed for the
   non-admin chat-limit re-test and for parallel instances.
2. **Which 9 weights** exactly? The goals are chosen; their utility-function parameters
   are not yet named.
3. **`WATER_KCAL_EQUIV = 250` is arbitrary** — it sets water's share of the food term.
   Revisit once baseline data exists.
4. **Parallel-instance GPU contention is unmeasured.** Before trusting any parallel batch,
   run one weight-set at 1× and at 3× and confirm the scores agree.
