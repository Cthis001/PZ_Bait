# Unconventional assaults: design note

**Status 2026-12-05: designed, not in the default tactics.** The crowd loop runs the c15 tactics
(`ZB_TACTIC=c15`, the default since the A/B in `AGENT.md`, "Crowd loop 2"). An unconventional
assault uses the terrain to break up a pack, where c15 uses the bait and the approach. It is due
out as its own design. Each sub-category is enabled, tested and measured on its own, against c15.

## Why it is separate

- In the c16–c24 sprints and the 6-life A/B, string-out and vault scored 1.3 kills per life.
  c15 + fixes also scored 1.3, and the original c15 scored 6.5 in 2 lives.
- The terrain tactics fire rarely. Only 1 fence qualified in 6 lives, so they cannot carry a
  life on their own. They belong on top of c15, used only when the terrain allows one.
- Fit: an assault overrides the normal bait or approach only while it runs. Before and after, c15
  rules hold.

## Sub-category A: fence vault (built, gated)

- **Idea:** a pack crossing a low fence crosses it one at a time. Each zombie climbs over and
  falls, so they arrive single file, and prone for a ground hit.
- **Trigger, as built in `agent/routines.py` `_vault_fence`:**
  - At least 3 aware zombies are chasing within 15, and the nearest has 2 or more others within 6.
  - A low fence is in vision or in the remembered `world.fences`.
  - The fence is within `VAULT_SEEK` = 20 of Tom, nearer to him than to the clump, and the clump
    is on Tom's side of it.
  - Past `VAULT_R` = 8, the fence must also lie away from the clump.
- **Action:**
  - Climb the fence (`climb_fence`), then face it.
  - Hold there with op `hold x y seconds` for `VAULT_HOLD` = 40 s plus 5. While holding, within
    4 tiles and health ≥ 50, T0 skips `pair_close` and `still_in_sight`. Horde mode then needs
    4 or more zombies with a clear line.
  - The hold is released when no zombie is chasing, or when health falls below 50.
- **Enable:** `ZB_TACTIC=vault`. This also enables string-out (20-tile walk legs plus a wait).
  Split the two before measuring the vault alone.
- **Measured:**

  | Sprint | Vaults | Kills at the fence |
  |---|---|---|
  | c21 | 1 | 2 of 4 |
  | c22 | 3 | 1, 0, 3 |
  | c23 | 3 | 0 (T0 flees ran him off) |
  | c24 | none qualified | — |
  | A/B arm A, 6 lives | 1 | 0 |

- **Open:**
  - Fences that qualify are rare near the Rosewood spawn. Search a wider area, or route a flee
    toward a known fence.
  - Health lost during the hold: a pack that climbs over in a group still overwhelms him.

## Sub-category B: doorway choke (not built)

- **Idea:** a doorway lets one zombie through at a time. With Tom standing just inside, past
  the door and to one side, the pack queues outside and he fights the leader alone. This is
  `R.CHOKE`-style footwork applied to a doorway.
- **Trigger (proposed):**
  - The same chasing clump as for the vault.
  - A door or doorway within about 15 tiles that is nearer Tom than the clump.
  - The room behind it has no zombies, and no second open way in (window, door) within reach.
- **Action (proposed):**
  - Walk in, and close the door behind him if there is one. A door costs each zombie time to
    thump through, and they come in one at a time. Or stand 1–2 tiles inside an open doorway,
    off its axis.
  - Hold, as for the vault: T0 skips `pair_close` and `still_in_sight` while one zombie is in
    the door.
  - Fight the one in the doorway, with a ground hit for any that falls.
  - Leave when health is below 50, when 2 are inside at once, or when a window breaks.
- **Data already available:** `vision.exits` lists doors and windows. The world map remembers
  buildings and rooms from looting. The `zombie_at_door` reflex reason exists.
- **Risks:**
  - A dead end, where the room has no second exit. Check this before going in.
  - Windows: a pack goes round and comes in through a window.
  - Fleeing inside a building is slower, with furniture in the way (see "Walking round
    furniture" in `AGENT.md`).
- **Measure:** kills per life, and health lost while holding, against c15 in 6-life arms.
