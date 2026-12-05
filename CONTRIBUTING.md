# Contributing

Tom is an LLM-free Project Zomboid B42 (42.22.2) agent: a T0 Lua reflex layer
(`mods/ZombieBridge`) driven by a Python agent (`agent/`). Design notes and the
episode results tables live in `docs/AGENT.md`.

## Layout

| Path | What |
|---|---|
| `mods/ZombieBridge/42/media/lua/` | Bridge mod: reflexes (`ZBB_Reflex`), ops, state, commands |
| `mods/ZombieAuto`, `mods/ZombieAcq` | Autorun and acquisition ledger mods |
| `agent/` | Python agent: `runtime.py`, `routines.py`, `utility.py`, `world.py` |
| `tools/` | `run_session.py` (episode harness), metrics scripts, Lua-side tests |
| `learning/metrics/` | Ledger parsing and metrics |
| `learning/runs/` | Episode output — **not committed** (large) |
| `docs/` | Design docs, verdicts, runbooks |

## Workflow

- `main` is protected. Work on a branch (`<name>/<topic>`), open a PR, CI must pass.
- One person per area at a time where possible (Lua reflexes vs Python
  routines) — `ZBB_Reflex.lua` and `routines.py` are big and conflict easily.
- Fill in the PR template: behaviour change, the episode that motivated it,
  and the measured result.

## Rules

1. **Verify game facts** against the game, not memory: extract classes from
   `projectzomboid.jar` into a scratch folder (`unzip -o -q`) and read them with
   `javap -p [-c]`; check item/recipe scripts in `media/scripts`.
2. **Line endings are deliberate — keep them exactly as they are.**
   `.gitattributes` stores every file byte-for-byte. Check byte counts before
   committing.
   - CRLF: `ZBB_Reflex.lua`, `ZBB_Ops.lua`, `ZBB_State.lua`, `ZBB_Main.lua`,
     `agent/*.py`, `tools/test_bridge.py`, `tools/run_session.py`
   - LF: `ZBB_Cmd.lua`, `ZBAuto_Main.lua`, `docs/AGENT.md`,
     `tools/kill_metrics.py`, `tools/engage_metrics.py`
3. **Never `sed -i` repo files** (it rewrites line endings).
4. **No secrets or personal details** in commits, logs or issues.

## Tests

Need Python 3.14 and `pip install lupa`. Each test file runs as a script:

```
python agent/test_agent.py
python tools/test_bridge.py
```

(CI runs all of them — see `.github/workflows/tests.yml`.)

## Running an episode

Needs the game and the private server. Output goes to `learning/runs/<id>`.

```
python -u tools/run_session.py --minutes 9 --sessions 2 --gap 20 --bridge --reflex \
  --fresh --cam --clear-zombies 60 --start-at rosewood --pack 5-9 \
  --give Base.BaseballBat --during agent/runtime.py
```

Measure with `tools/engage_metrics.py` / `tools/kill_metrics.py` and add a row
to the relevant table in `docs/AGENT.md`.
