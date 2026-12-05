# PZ_Bait — Tom, a Project Zomboid agent

**Tom** is an AI agent that plays **Project Zomboid Build 42 (42.22.2)** in real
time on a private multiplayer server, and is measured episode by episode as he
improves. Survival runs **without an LLM**: a fast Lua reflex layer inside the game
plus a Python utility agent that decides what to do next. An LLM is planned later
for chatting with players and for long-term goals; it is too slow to control
survival actions.

The plan, milestones and task status are in [`PLAN.md`](PLAN.md) (v2.1).

The current focus is **crowd combat** (PLAN task 3.10, its own milestone): clearing a pack of 5–9 zombies by
baiting one or two away at a time, killing them, and repeating, while fleeing
when flanked and resting to recover when tired or hurt.

## How it works

```
 Project Zomboid (B42)                      Python agent (agent/)
 ┌──────────────────────────────┐   file    ┌────────────────────────────┐
 │ ZombieBridge mod (Lua)        │  bridge   │ runtime.py   main loop      │
 │  ZBB_State   world snapshot   │ ───────►  │ utility.py   goal scoring   │
 │  ZBB_Reflex  T0 reflexes      │           │ routines.py  bait, fight,   │
 │              (flee, swing,    │ ◄───────  │              rest, loot ... │
 │               bandage, ...)   │  commands │ world.py     memory / map   │
 │  ZBB_Ops / ZBB_Cmd  actions   │           └────────────────────────────┘
 └──────────────────────────────┘
```

- **T0 reflexes (Lua, every tick):** react to immediate danger: flee when
  flanked or a pair closes in, swing at the right moment, bandage open wounds.
- **Agent (Python, ~1 s):** scores goals (fight, bait, rest, eat, loot, …) and
  runs the best routine as a series of bridge commands.
- **Harness (`tools/run_session.py`):** starts episodes, spawns packs, records
  video and logs to `learning/runs/<id>` (not committed).

## Recent results (crowd loop, 9-minute episodes × 2 lives, Rosewood)

| Episode | Kills | Deaths | Packs fully cleared | Swings per kill |
|---|---|---|---|---|
| c12 | 12 | 0 | 5 of 5, twice | 4.4 |
| c13 | 2 | 0 | — | 14.5 |
| c14 | 5 | 0 | — | 18.2 |
| c15 | 13 | 0 | **7 of 7** | 5.6 |

Kill-mode baseline: 9.5 swings per kill. No deaths in the last 8 lives.

**Open:** packs of 8–9 not yet cleared within 9 minutes; resting hasn't yet
been seen working live. Next milestone after crowd combat: **M3**, Tom surviving
3 in-game days on his own (PLAN tasks 3.3, 3.4, 3.9). Full history and analysis: [`docs/AGENT.md`](docs/AGENT.md).

## Repository layout

| Path | What |
|---|---|
| `mods/ZombieBridge/` | Bridge mod: state, reflexes, ops, commands |
| `mods/ZombieAuto/`, `mods/ZombieAcq/` | Autorun and acquisition-ledger mods |
| `agent/` | Python agent and its tests |
| `tools/` | Episode harness, metrics scripts, Lua-side tests |
| `learning/metrics/` | Ledger parsing and run metrics |
| `docs/` | Design notes, verdicts, runbooks |
| `bench/` | Earlier latency / LLM benchmarks |

## Getting started

Tests need Python 3.14 and `lupa`, but not the game:

```
pip install lupa
python agent/test_agent.py
python tools/test_bridge.py
```

Running live episodes needs Project Zomboid B42, the mods copied into the
game's `mods` folder, and a server. See [`CONTRIBUTING.md`](CONTRIBUTING.md)
for the episode command, workflow and the house rules (game facts verified
with `javap`, line endings preserved exactly).

## License and credits

MIT, see [`LICENSE`](LICENSE). The code was written with the help of Claude
(Anthropic). Project Zomboid and its files belong to The Indie Stone and are not
part of this repository or covered by this license.
