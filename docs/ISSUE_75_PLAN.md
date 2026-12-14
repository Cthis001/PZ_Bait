# Plan: heal_self holds Tom in place after a bite (#75)

Thread "Fix heal_self stall that holds Tom in place", started 2026-12-14. Scope: #75 only.
Out of scope: crowd deaths (#42, #54); the cigarillo counted as food (own issue).

## What the log showed (run 20261213_100709_s1, panel point 9; read on Clay's PC)
- After the bite the T0 reflex bandaged 4 parts (stripped and ripped a shirt). Left:
  UpperArm_L scratched and OPEN, not bandaged; the other parts bandaged with DIRTY rags.
  Carried: 0 clean bandages, 0 rags, 0 dirty bandages.
- utility.features: `bleeding` = flag OR open wound -> True. heal_self then scores the
  "bleeding with nothing carried: strip a shirt and rip it" branch, 0.9 (+ BLEED_HURT * hurt).
- routines.heal_self -> make_bandages strips only for the `bleeding` FLAG, which was False,
  so the routine returned False at once, sending no command: 242 routine ends, ok=false,
  zero commands. The selector picked heal_self again every time (0.9-0.99 against food 0.6,
  water 0.75, loot 0.56). Water 1 tile away went unused for 50 min; hp 60 -> 4, death at 2 h 42.
- The issue's "1112 rest completions" were `idle` acks of the rest routine across the whole
  run, not the hold. The "15 bandage commands" were T0 reflex bandages and blocked acks.

## The fix: a score must only ask for what the routine can do
Behind `ZB_HEAL` / `run_session --heal`, so the arms can be sprinted:
- `orig`  as today.
- `able`  heal_self scores only when its routine can act: a real bleed (the flag the strip
  check uses), or materials carried (clean bandage, rag) or a curtain within 15 tiles.
  An open wound with nothing to dress it scores 0, so loot (which takes rags and bandages),
  food and water come back in.
- `backoff`  a heal_self routine that ends without success sets `world.heal_idle_until`
  (60 s), and heal_self scores 0 until then (the fight_idle pattern).
- `both`  able + backoff.

## Steps
1. Claim #75: assign Cthis001 (done from the cloud); move to In Progress on the board
   (GraphQL, Clay's PC).
2. Code in agent/utility.py, agent/routines.py, tools/run_session.py (`--heal`). Keep CRLF.
3. Offline tests in agent/test_agent.py: the logged state (open scratch, dirty bandages,
   nothing carried) -> orig picks heal_self, able/both do not; backoff after a failed
   heal_self; a real bleed still scores; materials still score. All suites pass.
4. Sprints on Clay's PC (Remote Control), 9 real minutes each, crowd loop so fresh,
   unbandaged lives get scratched: `--pack 3-5 --clear-zombies 40` at panel point 9,
   one sprint per arm (orig, able, backoff, both), repeat once if the signal is unclear.
   Measure per arm: deaths, health lost, heal_self routine ends with no command, stuck
   fraction and longest stuck episode (gates 15/16), hunger/thirst at the end, kills.
   Keep the arm with the best overall survival (deaths, then health, then needs) as default.
5. Branch claude/project-thread-6m93qn, PR from the template, assign and request review
   from Cthis001, merge when CI is green and mergeable.
6. handoff.md (repo HANDOFF.md note + project file).

## Outcome (2026-12-14)
- Sprints: 36 x 9 min, 3 rounds (plain; --wound-test; --wound-test + calm after the wound).
  No stall in any arm, orig included, so no arm separated. The able gate's curtain check
  thrashed (heal 1.38 <-> 0 in 13 s) and was taken out. Default: both.
- Proof run 20261214_071846_s1 (both, 190 min): stuck 1.24 % (79.3 %), longest 64 s (3085 s),
  no heal hold; 3 crowd deaths (#42, #54), first life 1.84 days (2.67). Gate 17 FAIL -> #79.
- Side issue: #77 (a cigarillo counted as food).
