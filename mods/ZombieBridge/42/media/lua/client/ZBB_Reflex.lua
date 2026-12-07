-- ===================================================================
-- ZOMBIE Bridge -- T0 REFLEX LAYER (PLAN task 2.7, LATENCY_BUDGET.md)
--
-- The invariant (PLAN 2.3): no decision with a deadline under 1 s may depend
-- on anything outside the game's own Lua tick. So this layer:
--   * runs at 10 Hz inside OnTick, reads NO file, never waits on Python
--   * keeps Tom alive with the agent, Ollama and cmd.json all absent
--   * PREEMPTS the agent for fights and flights (agent actions -> aborted
--     "reflex:<act>", new commands rejected "reflex_active") but only does the
--     housekeeping reflexes (eat/drink/bandage/arm) when the agent is idle
--   * acts ONLY through ZBB.Cmd.runInternal: the same validator and the same
--     vanilla-path op implementations as an agent command
--
-- Only zombies Tom can REACH (a straight grid line with no wall, closed door
-- or window: ZBB.Ops.reach) count as a fight. Live: Tom swung at the air for
-- minutes at a zombie banging on the far side of a closed door.
--
-- Priorities, evaluated every 100 ms, first match wins:
--   1. a reachable zombie within CLOSE (3) tiles, or >= 2 standing within NEAR:
--        flee   if health < FLEE_HEALTH, >= CROWD (3) standing within NEAR (6),
--               FLANKED (zombies on opposite sides), or 3 hits in 5 s.
--               It runs through the widest gap between them.
--        attack the nearest standing one if a HandWeapon is in hand, else shove
--        stomp  a DOWNED one in reach (a stomp unarmed, a ground hit armed)
--   2. >= 4 within NEAR and health < 50      -> flee before they arrive
--   2b. a zombie behind a CLOSED DOOR next to Tom, none reachable:
--        healthy and only 1 (2 if armed) -> open the door and fight it
--        otherwise                       -> move away from the door
--   3. bleeding, nothing within NEAR         -> bandage
--   4. thirsty / hungry (moodle >= 1), nothing within NEAR, agent idle
--                                            -> drink / eat
--   5. no weapon in hand but one carried, nothing near, agent idle -> equip
-- ===================================================================
ZBB = ZBB or {}
ZBB.Reflex = ZBB.Reflex or {}
local R = ZBB.Reflex

R.PERIOD_MS   = 100
R.CLOSE       = 3.0
R.NEAR        = 6.0
R.CROWD       = 3            -- standing, reachable, within NEAR
-- CONTACT (crowd-death loop, 2026-12-02): standing zombies within this, logged
-- with each bite wait. A shove-at-contact rule was built, sprint-tested (c2-c8)
-- and REMOVED: 20 surround episodes with it, 9 fatal (45%); before it 25 of 98;
-- the control sprint without it 0 of 2. Standing to shove let the rest close.
R.CONTACT = 1.2
R.CROWD_FAR   = 4            -- any, within NEAR, with health < 50
-- PICK OFF (crowd loop c2, 20261204_110508_s1: a pack of 9 chased Tom 5 min,
-- every leg ended in sight, no blow but at the start, dragged down at 56 health.
-- User: "clear a pack ... by drawing one or two away, killing them"). A chase
-- strings out: with 1..PICK_MAX within PICK_LEAD and every other one with a clear
-- line at least PICK_GAP off, turn on the leaders -- even in a horde flee. Armed,
-- health >= PICK_HP, endurance moodle < PICK_ENDUR. ~1.6 tiles/s closing: 10
-- tiles is ~6 s, a knockdown and a ground hit; the crowd rule takes over after.
-- FINISH (crowd loop c3-c5 vs kill mode v2: per blow the same -- standing hit
-- 0.035 vs 0.033, knockdown 8 vs 7 %, ground hits land 73 vs 54 % -- but only 50 %
-- of knocked-down targets got a ground hit (kill mode 67 %), 4.7 a knockdown vs
-- 6.9: crowd / keep-going / flank flees pulled him off them and they stood up).
-- One down within reach, armed, health >= FINISH_HP and no standing one within
-- FINISH_GAP: finish it first (not over a horde flee with one close, not two on him).
R.FINISH_GAP, R.FINISH_HP = 5, 50
-- ...and once started it HOLDS to FINISH_HOLD (crowd c7, 20261204_165242: 18 of 32
-- finishes were cut short 'reflex_escalated' as the next one crossed 5 tiles; a
-- ground hit takes 1-3.6 s with the stance step)
R.FINISH_HOLD = 2.5
R.SIT_ALERT = 12             -- sitting (rest): one in sight this close -> stand
R.PICK_LEAD, R.PICK_GAP, R.PICK_MAX, R.PICK_HP, R.PICK_ENDUR = 4, 10, 2, 50, 2
R.FLANK_RATIO = 0.55         -- |sum of unit vectors| / n below this = flanked (~120 deg+ apart)
R.FLEE_HEALTH = 35
-- PAIR CLOSE (crowd c9 s2 death 1, c10 s1 1.6 min, c10 s2 death: armed, two
-- standing near side by side, he swung at the first and left only on
-- 'taking_hits' -- 5 parts bitten or scratched, 100 -> 13 in 25 s). A kill takes
-- ~10 swings (~10 s); the second is on him long before. One within CLOSE and a
-- second standing within PAIR_GAP behind it: run now, the long (horde) route,
-- so they string out; strung out (the second PAIR_GAP+ behind), fight the first.
R.PAIR_GAP = 3
R.PAIR_SPRINT_D = 1.5           -- see the flee op: a pair_close flee sprints only with one this close
R.FLEE_WALK_D = 8             -- see the flee op: nearest this far or more -> walk, not jog
R.FLEE_DIST   = 9
R.BREACH_HEALTH = 60
R.DOOR_NEAR   = 2.5          -- the blocking door must be this close to Tom
R.COOLDOWN_MS = { eat = 20000, drink = 20000, bandage = 10000, equip = 10000,
                  breach = 15000, avoid_door = 30000, regrab = 5000 }
R.EMERGENCY   = { attack = true, shove = true, flee = true, stomp = true, breach = true,
                  sidestep = true, back_off = true, dodge = true, line_up = true,
                  bandage = true,       -- (the agent's next run_to must not cancel a bandage mid-wrap)
                  shelter = true, slip_out = true }
R.HITS_TO_DISENGAGE = 3      -- this many hits taken ...
R.HIT_WINDOW_MS     = 5000   -- ... within this window -> step back (flee)
-- TEST ONLY: raw-stat triggers for eat/drink (0..1). nil = the real rule
-- (moodle >= 1). Set from the autorun config so a short session can
-- exercise eating and drinking; a normal run never sets them.
R.TEST_THIRST, R.TEST_HUNGER = nil, nil
R.hits = {}
-- live: 109 stomps in 2 minutes, one per second, on downed zombies that did
-- not die while health fell 89 -> 30. After STOMP_MAX blows on one target
-- inside STOMP_WINDOW_MS, leave it alone for STOMP_BAN_MS.
R.STOMP_MAX, R.STOMP_WINDOW_MS, R.STOMP_BAN_MS = 6, 15000, 10000
R.stomps, R.stompBan = {}, {}
-- NO-DAMAGE BAN (crowd c21 s2, 20261205_101753_s2: death). A crawler (prone, not
-- knocked down) took 0 from every landed ground hit; T0 gave up on it, but the
-- AGENT's fight kept sending stomp at it (~20 more) while it bit him, 89 -> 13.
-- A target given up for no damage is refused by the stomp op (ZBB_Ops) for
-- NODMG_BAN_MS, and T0 backs off it.
R.noDmgBan, R.NODMG_BAN_MS = {}, 120000
-- HOLD (crowd c23 s2, 20261205_111734_s2): after a fence vault they came over and
-- fell (stomps), but two up near him fired 'pair_close' and ran him off the fence
-- mid-kill, twice; 'still_in_sight' then kept him off it. The agent sets a hold
-- point (op hold). Within HOLD_R of it and health >= PICK_HP: no pair_close, no
-- still_in_sight, and horde mode only past HOLD_HORDE with a clear line (the ones
-- still behind the fence have none). Flanked / surrounded rules still apply.
R.holdAt, R.HOLD_R, R.HOLD_HORDE = nil, 4, 4
function R.holding(p)
    local h = R.holdAt
    if not h then return false end
    if getTimestampMs() >= h.untilMs then R.holdAt = nil; return false end
    local dx, dy = p:getX() - h.x, p:getY() - h.y
    if dx * dx + dy * dy > R.HOLD_R * R.HOLD_R then return false end
    local ok, hp = pcall(function() return p:getBodyDamage():getHealth() end)
    return (ok and hp or 100) >= R.PICK_HP
end
-- live (horde15_town 2): 109 stomps in a row at one downed zombie, each "failed
-- timeout" after 5 s with Tom not moving -- 9 minutes stuck. The cap above
-- counts blows in a 15 s window, which 5 s failures never fill. STOMP_FAILS
-- failed stomps in a row at one target ban it for STOMP_FAIL_BAN_MS.
R.STOMP_FAILS, R.STOMP_FAIL_BAN_MS = 3, 30000
R.stompFails = {}
-- AIM (user, 2026-12-02, see ZBB.Ops.headOf): a stomp that lands nothing
-- (hits 0) moves the head guess to the next aim for that target; one that
-- connects keeps it. After STOMP_MISSES misses in a row (every aim tried) the
-- target is left alone -- a fight that only makes noise draws more.
R.STOMP_MISSES = 4
R.stompAim = {}
-- UNARMED STAMINA (3-hour run 5): ~100 shoves in 2 minutes to kill 2 zombies took
-- endurance 0 -> 4 (exhausted), and a group of 3 then caught him. A blow costs
-- weight * 0.28 * EnduranceMod * 0.3 * 0.04 endurance (CombatManager.
-- applyMeleeEnduranceLoss, javap 42.22.2): bare hands (1.0, 1.7) ~0.0057, a
-- stomp x2 -- about what a bat swing costs, but bare hands need ~50 blows a
-- kill. Most of those shoves LANDED and knocked nothing down. SHOVE_NO_KD such
-- shoves in a row at one zombie: stop trading blows, step back facing it
-- (BACK_STEPS), then try again; a knockdown (-> stomp) resets the count.
-- user (watching u5): he let up on a zombie that was off balance, and in the
-- 3 s pause a second one ran up -- two on him instead of one down and one
-- coming. u1-u4: of 56 knockdowns, 6 came on shove 5 or later. 5 and 2 s.
R.SHOVE_NO_KD, R.SHOVE_PAUSE_MS = 5, 2000      -- the pause: no blows at it this long (a hit lifts it)
R.shoveNoKd = {}
-- live (stomp-cap run): a flee to a square the pathfinder cannot reach ends
-- "stopped" one tick later, and the same square was chosen again 10 times in
-- a row while the crowd closed in. A flee that FAILS within FLEE_FAIL_MS bans
-- its square for FLEE_BAN_MS; candidates include a shorter hop and back turns.
R.FLEE_SHORT = 5
R.FLEE_FAIL_MS, R.FLEE_BAN_MS = 1000, 8000
R.fleeBad = {}
-- the server runs fast shamblers (Sandbox Speed=2): a jog barely outpaces
-- them, so flee SPRINTS unless tired (endurance moodle at this level or more)
R.SPRINT_TIRED = 2
-- sprint v1 (20261130_175946_s1): tired (endurance 2), every flee a JOG with
-- 2-3 zombies 1.4-2.7 tiles behind -- 8-15 health bitten off per flee, from
-- behind (never defended, RearVulnerability=3), dead on the 3rd. Tired with
-- at most TIRED_STAND standing near and one within CLOSE: face them and fight.
-- And sprint only while one is within SPRINT_NEAR -- a jog keeps a gap the
-- shamblers are not closing, and saves the endurance for when it matters.
R.TIRED_STAND, R.SPRINT_NEAR = 2, 6
-- BLEED BURST (unarmed sprint u7, the one death): tired (endurance 2), three
-- parts bleeding (~0.4 health/s), a pack of 2-3 following. Every flee leg was
-- a JOG that ended with them 6-9 tiles back; three bandages were started and
-- each cut short ~3 s later as they arrived (a bandage is 120 - 4*Doctor ticks
-- per part); tired_stand turned two flees into shoving, which kept them on him.
-- 70 -> 0 in 3 minutes. Bleeding, a flee SPRINTS while the endurance moodle is
-- under BURST_MAX_ENDUR (at 4 he cannot), and tired_stand does not apply:
-- endurance spent opening the bandage gap beats a certain bleed-out.
R.BURST_MAX_ENDUR = 4
-- HORDE SPRINT (crowd-death loop, 2026-12-02). The drag-downs come at the end
-- of a chase: a group stays on him leg after leg, catches him, a bite stops
-- the run. Crowd sprints c3-c7, 399 consecutive flee legs: a SPRINT leg opened
-- the gap to the nearest by a median 3.6 tiles (it closed on 24%), a JOG leg
-- by 1.1 (closed on 41%); jog 1.8 tiles/s, sprint 2.3-3.6 (endurance 2-0).
-- So a horde / crowd / chase flee (t.hordeFlee) sprints at any distance while
-- the endurance moodle is under this and 2+ are after him (a SINGLE pursuer
-- keeps the jog-to-save-endurance rule above).
R.HORDE_SPRINT_MAX_ENDUR = 3
-- crowd sprint c10 (the one death): endurance 3, so every horde flee was a JOG
-- (18 tiles in 13 s, ~1.4/s) and the group was on him at the start of each
-- (0.5-1.0 tiles): three flees stopped by bites, 40 -> 0 in 14 s. At 3 he can
-- still sprint (at 4 he cannot, see BURST_MAX_ENDUR): with one within
-- SPRINT_NEAR, sprint at 3 too. -- REVERTED in c13: measured over 3-hour run
-- 20261202_203539_s1, sprints at 3 made 1.49 tiles/s (median of 80), jogs at 3
-- 1.62 (of 60): no faster, and the sprint spends what endurance is left.
R.STOMP_OTHERS_SEEN = 2       -- unarmed: others in sight that make a stomp chain a trap (see u8)
R.lastHealth = nil
-- live (no-clear check): health drained 100 -> 39 over two minutes with a
-- zombie on Tom -- no single drop reached 0.5 per 100 ms eval, so "taking_hits"
-- never fired -- and 10+ swings in a row "never started". Either one means
-- the fight is lost where he stands.
R.DRAIN_HP, R.DRAIN_WINDOW_MS = 8, 20000     -- this much health lost in the window, zombie near
R.SWING_FAILS_TO_FLEE = 3                    -- consecutive swings that never started
R.hpHist, R.swingFails = {}, 0
R.HIT_WAIT_MAX_MS, R.hitSince = 3000, nil
-- soak 4 (and the user, earlier): 3230 swings in 57 minutes at ONE zombie,
-- every one "completed", Tom never hit (health 100 throughout), the zombie
-- never died. Just after climbing in through a window: the two were on
-- opposite sides of something reach() does not see, so no blow landed and
-- the agent could do nothing (1000+ commands rejected reflex_active). After
-- FUTILE_SWINGS completed swings at one target with no hit taken, leave it
-- alone for FUTILE_BAN_MS -- unless it hurts Tom, which lifts every ban.
R.FUTILE_SWINGS, R.FUTILE_BAN_MS = 15, 60000
R.futile, R.fightBan = {}, {}
-- user: with hit detection, 6 swings that do not connect -> sidestep (still
-- facing it) and re-engage; 6 more misses -> give up on it: retarget, or let
-- the agent loot / leave, and back away from it facing it.
R.MISS_LIMIT = 6
R.miss = {}                  -- target id -> { n = misses in a row, stage = 0|1, t }
R.pendingSide, R.pendingBack = nil, nil
-- live (3rd footwork check): 2.4-2.8-tile back-offs ended facing AWAY
-- (faced -0.98, -0.93) while 1.3-2.0-tile sidesteps kept facing (1.0): over a
-- longer walk the pathfinder turns him (IsoPlayer.update re-derives aiming
-- from input). Every step is short; a back-off is BACK_STEPS short steps,
-- re-facing between them.
R.STEP_DIST, R.BACK_DIST, R.BACK_STEPS = 1.6, 1.6, 2
R.backLeft = 0
R.REFUSED_BACKOFF_MS, R.refusedUntil = 1000, {}
-- user: a player learned to watch for the zombie's attack and sidestep it.
-- IsoZombie.isAttacking() = its State.isAttacking: true in AttackState and in
-- AttackNetworkState (an MP client). The bite lands later, at the anim's
-- AttackCollisionCheck event -- a step out of reach before then is the dodge.
R.DODGE_RANGE, R.DODGE_CD_MS = 2.2, 1500
-- OFF after the 2nd footwork check: 15 of 22 dodges died "stopped" with 0-0.1
-- tiles moved -- on this MP client the zombie shows isAttacking only once its
-- blow is already landing (Tom is in the hit reaction), and each dodge also
-- cancelled Tom's own shove. Kept for a better tell.
R.DODGE_ON = false
-- bandage only with no zombie this close (fast shamblers: 6 tiles is 2 s)
R.BANDAGE_SAFE = 12
R.BLEED_URGENT_HP, R.BANDAGE_SAFE_URGENT = 60, 6   -- below this health, 6 clear tiles are enough
R.BLEED_GAP = 11             -- bleeding, none this close: a keep-going flee waits for the bandage (9 is 3 s for a shambler)
-- 3-hour run 4 (20261201_054316_s1): bitten, then 34 health lost in ONE 10 s
-- horde flee (the zombie 9 tiles off, inside the gap). A HEAVY bleed -- at
-- least HEAVY_BLEED_HP lost over HEAVY_BLEED_MS with nothing within 2 tiles
-- (not bites) -- costs more running than a bite risked bandaging: gap 7.
R.HEAVY_BLEED_HP, R.HEAVY_BLEED_MS, R.BLEED_GAP_HEAVY = 4, 3000, 7
-- 3-hour run #4 (20261203_042923_s1, the one death): bleeding, no bandage, a
-- shirt stripped -- 10 rips started at the urgent 6-tile gap, each cut short
-- 2-8 s in by a flee with 2 chasers back at ~3 tiles (closing ~1.6 tiles/s).
-- A rip takes ~6 s (life 2: sheet -> 10 rags in 6 s), so it needs RIP_GAP
-- clear at any health, and while one is needed a flee that ends inside it
-- runs another leg ('open_gap'), up to RIP_LEGS; after that, the old gap.
R.RIP_GAP, R.RIP_LEGS = 13, 8
-- sprint s8 (20261203_075706_s1, death 2): a rag carried, health 20, two
-- bandages started at the urgent 6-tile gap and were cut short by 'horde'
-- flees from ONE zombie 11.0 tiles off (n 1) -- the horde/keep-going hold-off
-- needed 11. Below BLEED_URGENT_HP with a bandage carried, BLEED_GAP_URGENT
-- clear is enough to stop and bandage (a bandage is quicker than a rip).
R.BLEED_GAP_URGENT = 8
-- sprint s9 (20261203_083303_s1, death 1): bleeding from 21 health, other
-- flees (horde, blocked_ahead) took the time and 2 'open_gap' legs ended at
-- 12.9 and 12.8 -- no strip or rip at all in 100 s. Needed for RIP_WAIT_MS
-- without the gap: the old gap again.
R.RIP_WAIT_MS = 20000
R.ripNeedSince = nil
R.ripLegs = 0
R.lastDodge = {}
-- user: two zombies are an easy fight once they are on the same side. Flanked
-- by exactly two, armed, health >= LINE_UP_HEALTH: back away from the middle
-- of them (facing them) instead of running; again within LINE_UP_CD_MS -> flee.
R.LINE_UP_DIST, R.LINE_UP_HEALTH, R.LINE_UP_CD_MS = 2.5, 50, 4000
R.COOLDOWN_MS.line_up = R.LINE_UP_CD_MS
R.COOLDOWN_MS.rip = 10000
R.COOLDOWN_MS.strip = 10000
R.FOOTWORK = { sidestep = true, back_off = true, dodge = true, line_up = true }
-- HORDE (scenario #1, live 20261130_071449_s1): 15 fast shamblers 20 tiles
-- off. The agent ran (flee_area), but the reflex stopped it for the first
-- arrivals -- 27 s of shoves and stomps (two stomps waited 4-5 s on a zombie
-- getting up) -- and fled only once 3 stood within 6 tiles: 9-tile hops at
-- 1.1 tiles/s through the pack, bitten mid-run, dragged down at health 54.
-- HORDE_N or more with a clear line to Tom within HORDE_RADIUS (HORDE_N_ARMED
-- armed): run NOW, HORDE_FLEE_DIST through the widest gap among all of them,
-- no fighting, no footwork; horde mode holds HORDE_HOLD_MS after the count
-- last reached HORDE_N, fleeing while any of them is still within the radius
-- (so outrunning a few stragglers does not stop him to fight them). Cornered
-- (no square to run to): fight, as before.
-- unarmed 5 -> 3 (night_open 20261130_121828_s1: 5 deaths; unarmed, 3-4 closing
-- while he shoved and stomped took him 100 -> 0 in ~30 s, under the old 5)
R.HORDE_RADIUS, R.HORDE_N, R.HORDE_N_ARMED = 12, 3, 4
-- HORDE TACTIC (#42, 2026-12-06): in the c15 + stomp-reach 6-life validation the
-- horde flee fired at exactly 4 (the armed threshold) 42 of 43 times, every 13-40 s
-- in the worst lives, and only 1 of 43 had a kill in the 30 s after it; lives with
-- 1-2 horde flees took 7-11 kills, the one with 17 took 1. Autorun cfg horde_tactic:
--   orig  as above
--   look  LOOK BACK: when horde mode ends (fit and armed), stand facing where the
--         pack was for up to LOOK_MS, so the ones that come arrive at their own pace
--         (pick-off / the fight take the leaders) instead of the agent walking back
--         into the bunch. Ends when one is within LOOK_CAME, on any T0 want, hurt
--         or tired. An emergency kind: the agent's commands wait meanwhile.
--   n5    fit and armed (health >= HORDE_FIT_HP, endurance moodle < PICK_ENDUR, no
--         open wound): the horde needs HORDE_N_FIT; pair_close / crowd still guard
-- A/B 2026-12-06 (6 lives each, packs 5-9, bat, 9 min): kills per life orig 4.0 (5.3 the
-- day before), look 3.5, n5 3.8; deaths 0 / 0 / 1; health lost per life 18.1 / 0.3 / 13.3
-- (look: every life ended >= 98). A second look arm with the look state fixed
-- (20261206_083712): 2.3 kills per life, 79 of 124 looks ended in a new horde -- standing
-- still lets the pack close in bunched again. Look over 12 lives: 2.9 kills, 0 deaths,
-- 0.8 health lost; orig over 12: 4.7 kills, 1 death, 25 health lost. Threats left alive
-- come first (user, 2026-12-06), so orig stays the default; look and n5 stay selectable.
R.HORDE_TACTIC = "orig"
R.HORDE_N_FIT, R.HORDE_FIT_HP = 5, 70
R.LOOK_MS, R.LOOK_CAME = 20000, 8
R.lookUntil, R.lookAt, R.wasHorde, R.looking = nil, nil, false, false
-- armed 7 -> 4 (crowd c9 s2, 20261204_175605_s2 death 2: a pack of 6 came on
-- bunched, under 7 he stood and swung -- near 1 -> 4 in 10 s -- and fled at 4
-- near and 0.5 tiles, dead 20 s later. User: "When a pack chases it isn't a bad
-- thing he just needs to move far enough out ... Now they are strung out." At 4
-- he runs; PICK OFF fights the 1-2 leaders once the rest are PICK_GAP behind.)
-- KILL FOCUS (user, 2026-12-03: "Temporarily suspend fleeing except from more
-- than three zombies in the area ... Focus on killing"; autorun cfg kill_focus=1).
-- On: the only flee is the horde one, at FOCUS_FLEE_N or more with a clear line
-- within HORDE_RADIUS, armed or not. Every other flee becomes a fight (stomp a
-- downed one, else hit / shove the nearest), and the per-target stomp caps and
-- shove give-ups (which walk away from a fight) are off.
R.KILL_FOCUS = false
-- KILL TECHNIQUE OUTSIDE KILL FOCUS (crowd loop c1, 20261204_105134_s1: ground hits
-- landed 2 of 14 against kill mode's 82 of 152). The stance and miss handling
-- below were built under KILL_FOCUS and gated on it; they are how a blow lands,
-- not when to fight, so they now hold with it off. Policy (flee, caps, give-ups)
-- still follows KILL_FOCUS.
R.KILL_TECH = true
R.FOCUS_FLEE_N = 4
-- see AIM BY DAMAGE (stomp end): a head stomp at endurance 0 takes 0.45+, a
-- body one 0.01-0.3; the game scales both by the ENDURANCE moodle
-- (CombatManager.getHitDamage, javap 42.22.2)
R.STOMP_GOOD_DMG = 0.35
R.STOMP_MISS_ROTATE = 3
-- baseline (8 unarmed sprints 20261203_165905, 856 stomps): a landing at aim 0
-- at endurance 0 took 0.46-0.71, aims 1-3 0.00-0.05 in every sprint -- the
-- rotation only ever moved him onto the body. Under KILL_FOCUS it is off.
-- NO DAMAGE (s7 zombie 20445: 22, s8 zombie 21372: 91 stomps in 110 s, all
-- hits >= 1 and health unchanged): STOMP_ZERO_MAX landings in a row under
-- STOMP_ZERO_DMG ban stomps at it for STOMP_FAIL_BAN_MS.
R.STOMP_ZERO_DMG, R.STOMP_ZERO_MAX = 0.005, 4
-- ZERO, TWICE (#44; validation 20261205_171249_s4 death: tired, 7 stomps on a crawler
-- that took nothing with 3 others near, then flanked and bitten). A crawler (prone,
-- not knocked down) takes 0 from every landed ground hit. STOMP_ZERO_HARD landings
-- in a row under STOMP_ZERO_DMG (true zeros, not weak hits) give it up at once.
R.STOMP_ZERO_HARD = 2
-- WEAK, not just zero (trial t7, 20261203_224644_s1): four zombies died in 3
-- stomps + the finisher (0.30-0.79 each); one (7827) took 23 -- 18 landings
-- of 0.01-0.24, the body, lying against something. Under KILL_FOCUS a landing
-- under STOMP_WEAK_DMG (x the endurance multiplier) counts like a zero one:
-- STOMP_ZERO_MAX in a row and it is left until it stands and falls elsewhere.
R.STOMP_WEAK_DMG = 0.15
-- SIDE STANCE (ZBB_Ops) tried in trial t1 (20261203_211908_s1): 23 of 89 stomps
-- landed, 0.09 a landing -- the body, not the head. Off.
R.STOMP_SIDE = false
-- WAIST STANCE (ZBB_Ops; user idea): under KILL_FOCUS, stomp from on its middle
-- facing the head guess; a clean miss (hits 0) flips the guess 0 <-> 1.
-- Trial t3 (20261203_214907_s1): 70 of 80 stomps landed (88 %), but 0.04 a
-- landing -- the foot comes down on the body. The damage follows where the
-- foot lands, not which bone is targeted. Off: the past-the-head stance (t2:
-- 9.8 swings a kill, 0.31 a landing) stays.
-- t4 by state: the t3 failure was TIMING -- on-ground stomps from the waist did
-- 0.4-0.67. Back on, waiting for the on-ground state (ZBB_Ops SETTLED FIRST).
R.STOMP_WAIST = true
-- NO FLIP (verification 20261203_233937, 8 x 9 min: 12.6 swings a kill against
-- t8's 4.3): in s2 / s5 / s8 one clean miss at aim 0 flipped to aim 1, which then
-- landed on the BODY 4 times (0.01-0.03) until the weak ban -- 5 of 8 zombies
-- in s2. Back at aim 0 the next stomp took 0.71 (s5 29685). A miss at aim 0 is
-- timing, not the wrong end: the aim stays.
R.STOMP_WAIST_FLIP = false
-- t9 (20261204_012932_s1): with no flip and the STOMP_MISSES ban off under
-- KILL_FOCUS, one zombie took 114 clean misses in a row. Under KILL_FOCUS a
-- clean miss counts toward STOMP_ZERO_MAX like a weak landing.
R.ENDUR_MULT = { [0] = 1, [1] = 0.5, [2] = 0.2, [3] = 0.1, [4] = 0.05 }
R.HORDE_FLEE_DIST, R.HORDE_HOLD_MS = 24, 10000     -- 18 -> 24 (user: he ran too short and stopped in sight)
-- KEEP GOING (user, watching live): each flee ran a short way and STOPPED,
-- still in their sight, and the agent's own flee took a second to start --
-- so they caught up. A flee that completes with any zombie still in sight (a
-- clear line within SIGHT_R) runs the next leg at once (the long route, a jog
-- unless one is within SPRINT_NEAR), up to CHASE_LEGS legs, until none is.
R.SIGHT_R, R.CHASE_LEGS, R.CHASE_GAP_MS = 15, 6, 1500
-- ...only while one is CLOSE (user, 2026-12-02: "Zombies don't rush from across
-- the map, they only rush when they get close"). Sprint s2: 107 of 187 legs ran
-- from the nearest 9-15 tiles off; 30 minutes of jogging, never a drink.
R.CHASE_NEAR = 9
-- NO STOPPING BETWEEN LEGS (user, 2026-12-02: "Every choice he hesitates or
-- reverses allows them to close the distance"): a flee leg walked to its end,
-- STOPPED, and only then was the next one planned and pathed. With one still
-- in sight, the next leg now starts while Tom is within LEG_EXTEND of the end
-- of this one -- he never stands at a leg's end. Each flee logs start_ms (from
-- the order to the first 0.3 tiles moved) to measure the lag.
R.LEG_EXTEND = 3
-- RUNNING INTO THEM (sprint s1, the one death): a jog leg begun with one zombie
-- 11 tiles behind ran 16 tiles INTO a horde of 6 that came round ahead; the
-- reflex saw it 7 s before but the leg was "already responding". A running
-- leg with a zombie AHEAD of it (within AHEAD_R, inside ~60 deg of the way he
-- is going) is re-planned at once, at most once per REPLAN_MS.
R.AHEAD_R, R.AHEAD_DOT, R.REPLAN_MS = 6, 0.5, 1000
R.lastReplan = 0
-- JOG BY DEFAULT (user: "I rarely sprint, I jog ... zombies only rush when they
-- get close"): measured, jog legs still opened the gap 1.1-1.5 tiles each, and
-- the sprint spends endurance that a later horde needs (3-hour run 3: 24% of
-- the time at endurance 3-4, 2 drag-downs). A horde/crowd flee sprints only
-- with one within HORDE_SPRINT_NEAR.
R.HORDE_SPRINT_NEAR = 3
R.lastFleeEnd, R.chaseLegs = nil, 0
R.hordeUntil = nil
-- SHELTER (try 3 with horde mode, 20261130_093054_s1): fleeing alone kept him
-- alive 107 s instead of 42, but on open ground the pack kept up -- 2-3 tiles/s,
-- 2-6 health bitten off nearly every flee. Break contact instead: an exterior
-- door within SHELTER_RADIUS, a straight clear run to it, and every zombie in
-- the horde SHELTER_LEAD tiles (+ SHELTER_OPEN_LEAD if the door is shut) further
-- from it than Tom -> run there, step in, shut it (op "shelter").
R.SHELTER_RADIUS, R.SHELTER_LEAD, R.SHELTER_OPEN_LEAD, R.SHELTER_BAN_MS = 20, 2, 2, 30000
-- crowd-death loop c11 (3-hour run 20261202_113222_s1, drag-down 2): a door
-- 16 tiles off, ONE zombie in sight -- 3 s later 6 around him at it. The lead
-- test sees only the horde (a clear line to Tom); ones round a corner from
-- him are not in it. Any OTHER live zombie within SHELTER_CLEAR of the door's
-- outside square rules the door out.
R.SHELTER_CLEAR = 6
R.shelterBad = {}
R.SHELTER_HOLD_MS, R.shelteredAt = 60000, nil     -- no breaching the door for this long after
-- SLIP OUT (horde15_town, 20261130_115748_s1): sheltered behind a door, and 14 s
-- later 17 of them had a clear line to him inside -- the house was a trap
-- (a door broken in, or another way in). Straight after sheltering, leave by
-- another exterior door at least SLIP_SEP tiles from the one he came in by,
-- with no zombie within SLIP_CLEAR of its outside, and shut it behind him:
-- the horde is left at the first door with a house between them.
R.SLIP_RADIUS, R.SLIP_SEP, R.SLIP_CLEAR = 15, 6, 6
R.shelterAt, R.slipped = nil, false

R.nextEval = 0
R.current = nil          -- { kind =, r =, t = }
R.lastTry = {}
R.counts = {}
R.closeSince = nil
R.lastLatency = nil

local function now() return getTimestampMs() end

local TERMINAL = { completed = 1, failed = 1, rejected = 1, aborted = 1, not_implemented = 1 }

function R.emergency()
    local c = R.current
    if R.looking and R.lookUntil and getTimestampMs() < R.lookUntil then return true end   -- LOOK BACK
    return c ~= nil and R.EMERGENCY[c.kind] == true and not TERMINAL[c.r.status]
end

local function atan2(y, x)
    if math.atan2 then return math.atan2(y, x) end
    return math.atan(y, x)
end

--- What is around Tom, within NEAR:
--   near        every live zombie
--   standNear   standing ones Tom can reach; their directions in `angles`,
--               the away vector (ax, ay) = sum of unit vectors zombie -> Tom
--   target      nearest reachable standing one within CLOSE (standClose of them)
--   prone       nearest reachable DOWNED one within CLOSE + 1
--   close       reachable engagements within CLOSE (standing + downed)
--   blockedClose  unreachable ones within CLOSE; `door` the closed door in
--               the way, (bx, by) the away vector from them
function R.threat(p)
    local t = { close = 0, near = 0, nearest = nil, dmin = 1e9, ax = 0, ay = 0, bx = 0, by = 0,
                standNear = 0, standClose = 0, target = nil, tD = 1e9, prone = nil, pD = 1e9, seen = 0,
                blockedClose = 0, door = nil, angles = {}, standList = {}, horde = 0, hAngles = {}, hList = {}, contact = 0 }
    local list = getCell():getZombieList()
    local px, py = p:getX(), p:getY()
    for i = 0, list:size() - 1 do
        local z = list:get(i)
        if not z:isDead() then
            local d = p:DistTo(z)
            if d < t.dmin then t.dmin, t.nearest = d, z end
            local reach, door = false, nil
            if d <= math.max(R.HORDE_RADIUS, R.SIGHT_R) then
                reach, door = ZBB.Ops.reach(p, z)
                if reach then t.seen = t.seen + 1 end           -- in sight (see SIGHT_R)
                if reach and d > R.HORDE_RADIUS then reach = false end
                if reach then
                    -- the horde: every live one (downed ones get up) with a clear line to Tom
                    t.horde = t.horde + 1
                    table.insert(t.hAngles, atan2(z:getY() - py, z:getX() - px))
                    table.insert(t.hList, z)
                end
            end
            if d <= R.NEAR then
                t.near = t.near + 1
                local dx, dy = px - z:getX(), py - z:getY()
                local len = math.sqrt(dx * dx + dy * dy)
                local ux, uy = 0, 0
                if len > 0.01 then ux, uy = dx / len, dy / len end
                if reach then
                    local fban = R.fightBan[z:getOnlineID()]
                    if fban and now() < fban then
                        -- a futile target: not a fight (see FUTILE_SWINGS)
                    elseif ZBB.Ops.prone(z) then
                        local ban = R.stompBan[z:getOnlineID()]
                        local nb = R.noDmgBan[z:getOnlineID()]
                        if d <= R.CLOSE + 1 and d < t.pD and not (ban and now() < ban) and not (nb and now() < nb) then
                            t.prone, t.pD = z, d
                        end
                    else
                        t.standNear = t.standNear + 1
                        table.insert(t.standList, z)
                        if d <= R.CONTACT then t.contact = t.contact + 1 end
                        t.ax, t.ay = t.ax + ux, t.ay + uy
                        table.insert(t.angles, atan2(-uy, -ux))     -- direction Tom -> zombie
                        if d <= R.CLOSE then
                            t.standClose = t.standClose + 1
                            if d < t.tD then t.target, t.tD = z, d end
                        end
                    end
                elseif d <= R.CLOSE then
                    t.blockedClose = t.blockedClose + 1
                    if not t.blockedZ then t.blockedZ = z end
                    t.bx, t.by = t.bx + ux, t.by + uy
                    if door and not t.door then t.door = door end
                end
            end
        end
    end
    t.close = t.standClose + (t.prone and 1 or 0)
    t.sD = 1e9                                -- see FINISH: the nearest standing reachable one
    for _, z in ipairs(t.standList) do local d = p:DistTo(z); if d < t.sD then t.sD = d end end
    -- see PICK OFF: the leaders (any state) within PICK_LEAD, the nearest of the rest
    t.lead, t.tailD = 0, 1e9
    for _, z in ipairs(t.hList) do
        local d = p:DistTo(z)
        if d <= R.PICK_LEAD then t.lead = t.lead + 1 elseif d < t.tailD then t.tailD = d end
    end
    t.pickOff = t.lead >= 1 and t.lead <= R.PICK_MAX and t.tailD >= R.PICK_GAP
    return t
end

--- Zombies on opposite sides: their unit vectors cancel out. Two at 180 deg
-- give 0, at 120 deg 0.5, at 90 deg 0.71; one cluster stays near 1.
function R.flanked(t)
    if t.standNear < 2 then return false end
    return math.sqrt(t.ax * t.ax + t.ay * t.ay) / t.standNear < R.FLANK_RATIO
end

--- The direction (radians) through the middle of the widest gap between the
-- zombies around Tom; nil if none are tracked.
function R.gapDirection(angles)
    local n = #angles
    if n == 0 then return nil end
    if n == 1 then return angles[1] + math.pi end
    local a = {}
    for i = 1, n do a[i] = angles[i] end
    table.sort(a)
    local best, bestMid = -1, nil
    for i = 1, n do
        local lo, hi = a[i], (i < n) and a[i + 1] or (a[1] + 2 * math.pi)
        if hi - lo > best then best, bestMid = hi - lo, (lo + hi) / 2 end
    end
    return bestMid
end

--- Mid swing / shove / stomp. Live (force-run check): a walk queued while
-- the swing animation still plays is stopped on its first tick -- 37 flees
-- "failed stopped" with 0 tiles moved, up to 11 in a row, each right after an
-- attack; each banned a good square until Tom was "cornered" 25 times.
function R.swinging(p)
    local ok, busy = pcall(function()
        return p:isAttackStarted() or p:isPerformingAttackAnimation() or p:isPerformingShoveAnimation()
            or p:isPerformingStompAnimation()
    end)
    return ok and busy and true or false
end

--- In a hit reaction (being bitten). Soak 4: all 13 failed flees and all 15
-- swings that never started carried hitReact=Bite/BiteLEFT/BiteRIGHT/
-- BiteDefended -- the bite animation holds Tom, and an action queued during
-- it dies. Wait it out, then act.
function R.hitReacting(p)
    local ok, v = pcall(function() return p:hasHitReaction() end)
    return ok and v == true
end

local function armed(p)
    local w = p:getPrimaryHandItem()
    return w ~= nil and instanceof(w, "HandWeapon")
end

local function health(p)
    local ok, h = pcall(function() return p:getBodyDamage():getHealth() end)
    return ok and h or 100
end

local function moodle(p, name)
    local ok, lvl = pcall(function() return p:getMoodles():getMoodleLevel(MoodleType[name]) end)
    return ok and lvl or 0
end

--- See PAIR_GAP: two (or more) standing near and the second within PAIR_GAP
-- of the nearest.
function R.pairClose(p, t)
    if (t.standNear or 0) < 2 then return false end
    local d1, d2 = 1e9, 1e9
    for _, z in ipairs(t.standList) do
        local d = p:DistTo(z)
        if d < d1 then d1, d2 = d, d1 elseif d < d2 then d2 = d end
    end
    return d2 - d1 < R.PAIR_GAP
end

local function bleeding(p)
    local ok, res = pcall(function()
        local parts = p:getBodyDamage():getBodyParts()
        for i = 0, parts:size() - 1 do
            local bp = parts:get(i)
            -- any OPEN wound drains (see ZBB_Ops.woundOpen; crowd c8 s1 died of a scratch)
            if ZBB.Ops.woundOpen(bp) then return true end
        end
        return false
    end)
    return ok and res
end

--- A square to run to, FLEE_DIST tiles out. The heading is the middle of the
-- widest gap between the reachable zombies (surrounded: out through the
-- opening, not into the side that is merely thinner); with none tracked, away
-- from the ones behind a wall or door. Turns in 45-degree steps, wanting a
-- free square with a clear straight line to it; failing that, any free square.
function R.fleeTarget(p, t)
    if t.hordeFlee then
        local hx, hy, hz = R.hordeRoute(p, t)
        if hx then return hx, hy, hz end
    end
    local ax, ay
    -- horde: the gap among ALL of them in the radius, and a long run
    local g = R.gapDirection(t.hordeFlee and #t.hAngles > 0 and t.hAngles or t.angles)
    local dists = t.hordeFlee and { R.HORDE_FLEE_DIST, R.FLEE_DIST, R.FLEE_SHORT } or { R.FLEE_DIST, R.FLEE_SHORT }
    if g then ax, ay = math.cos(g), math.sin(g)
    else
        ax, ay = t.bx, t.by
        if math.sqrt(ax * ax + ay * ay) < 0.01 then ax, ay = t.ax, t.ay end
    end
    local len = math.sqrt(ax * ax + ay * ay)
    if len < 0.01 then ax, ay, len = 1, 0, 1 end
    ax, ay = ax / len, ay / len
    local px, py, pz = p:getX(), p:getY(), p:getZ()
    local zz = math.floor(pz)
    for pass = 1, 2 do
        for _, dist in ipairs(dists) do
            for _, turn in ipairs({ 0, 0.785, -0.785, 1.571, -1.571, 2.356, -2.356 }) do
                local c, s = math.cos(turn), math.sin(turn)
                local dx, dy = ax * c - ay * s, ax * s + ay * c
                local x, y = math.floor(px + dx * dist), math.floor(py + dy * dist)
                local bad = R.fleeBad[x .. "," .. y]
                if not (bad and now() < bad) then
                    local sq = getCell():getGridSquare(x, y, pz)
                    local free = sq and (not sq.isFree or sq:isFree(false))
                    if free and (pass == 2 or ZBB.Ops.lineClear(math.floor(px), math.floor(py), x, y, zz)) then
                        return x, y, zz
                    end
                end
            end
        end
    end
    return nil
end

--- Distance from (zx, zy) to the segment (x0, y0)-(x1, y1).
function R.segDist(zx, zy, x0, y0, x1, y1)
    local vx, vy = x1 - x0, y1 - y0
    local wx, wy = zx - x0, zy - y0
    local l2 = vx * vx + vy * vy
    local k = l2 > 0 and math.max(0, math.min(1, (wx * vx + wy * vy) / l2)) or 0
    local dx, dy = zx - (x0 + k * vx), zy - (y0 + k * vy)
    return math.sqrt(dx * dx + dy * dy)
end

--- HORDE ROUTE (sprint v2, 20261130_183450_s1): both deaths were horde flees
-- at night that ran INTO more of them -- 4-5 within 3 tiles mid-run, a bite
-- stopped him, the adjacent count went 2 -> 4 while he stood in the bite
-- reaction, and the next bite was the drag-down (at 74 and 50 health). The gap
-- heading counted only those with a clear line within 12; the rest, round the
-- corners, were not in it. Score every candidate run (ROUTE_DIRS headings x
-- the horde distances, a clear straight line wanted) by how close it passes to
-- ANY live zombie the client knows within ROUTE_SCAN -- the distance from each
-- one AHEAD of him (not behind: the run leaves those) to the path -- and take
-- the one that keeps furthest from all of them, in whole tiles; clearance
-- beyond ROUTE_ENOUGH counts no more; then the longer run, and the heading
-- most directly away from the horde's middle (ROUTE_AWAY per unit of cosine:
-- running across their front lets them cut the corner). nil: none clear.
R.ROUTE_SCAN, R.ROUTE_DIRS, R.ROUTE_ENOUGH, R.ROUTE_AWAY = 30, 16, 8, 8
--- FLEE TACTIC (#54, A/B behind run_session --flee). Both deaths of 2026-12-06
-- (20261206_055748_s4, 20261206_095915_s6) ended a ~40 s chain of horde flee legs
-- 140-165 tiles from where the fight began: each leg ran into more of them (the
-- horde count 3 -> 26), re-planned every second at 1-2 tiles a leg, bitten, dragged
-- down from 100 health. Nothing kept the chain near ground he knew.
--   orig    as above
--   tether  the anchor is where horde mode began (reset after ANCHOR_RESET_MS with
--           none); beyond TETHER_R of it, a heading that leads further away (cosine
--           toward the anchor < 0) loses TETHER_PEN (whole tiles of clearance x 100),
--           and every heading gains ROUTE_HOME per unit of cosine toward it
-- A/B 2026-12-06 (6 lives each, same-day control 20261206_141318): kills per life orig
-- 5.3, tether 3.3; deaths 1 / 0; health lost per life 19.2 / 12.5. Fewer kills (threats
-- left alive come first), so orig stays the default; tether stays selectable.
R.FLEE_TACTIC = "orig"
R.TETHER_R, R.TETHER_PEN, R.ROUTE_HOME, R.ANCHOR_RESET_MS = 20, 400, 8, 60000
R.anchor, R.anchorLast, R.lastTetherLog = nil, nil, nil

-- WEAPON DROPPED (#59; why it falls: ZBB_Ops.findFloorItem). Every eval the
-- real weapon in hand is remembered; when it leaves his hands and is not in
-- his inventory (a vault fall, not an unequip) it is looked for on the floor
-- within DROP_R for up to DROP_LOOK_MS (the world item can show a tick late)
-- -> R.dropped and a weapon_dropped event, which the agent goes back for.
-- REGRAB TACTIC (A/B, run_session --regrab): "orig" leaves the floor to the
-- agent; "grab" picks it up here as soon as none is within REGRAB_SAFE and
-- it lies within REGRAB_R (after the fall Tom is on his knees beside it).
R.REGRAB_TACTIC = "orig"
R.DROP_R, R.DROP_LOOK_MS, R.REGRAB_SAFE, R.REGRAB_R = 2, 3000, 4, 8
-- DROP TEST (A/B only, run_session --drop-test): falls are rare (one in the
-- 3-hour baseline), so the arms drop the weapon themselves -- in a flee,
-- armed, at most once each DROP_TEST_MS -- to measure the recovery.
R.DROP_TEST, R.DROP_TEST_MS = false, 240000
R.held, R.dropLook, R.dropped, R.lastDropTest = nil, nil, nil, nil
function R.watchWeapon(p)
    if p:isDead() then R.held, R.dropLook, R.dropped = nil, nil, nil return end
    local w = p:getPrimaryHandItem()
    if w and instanceof(w, "HandWeapon") and ZBB.Ops.realWeapon(w) then
        R.held, R.dropLook, R.dropped = w, nil, nil
        return
    end
    if R.held then
        local lost = R.held
        R.held = nil
        local okC, kept = pcall(function() return p:getInventory():containsRecursive(lost) end)
        if not (okC and kept) then
            R.dropLook = { it = lost, since = now() }
        end
    end
    local look = R.dropLook
    if not look then return end
    local it = look.it
    local id = it:getID()
    local f = ZBB.Ops.findFloorItem(p:getX(), p:getY(), p:getZ(),
        function(x) return x == it or x:getID() == id end, R.DROP_R)
    if not f and now() - look.since < R.DROP_LOOK_MS then return end
    R.dropLook = nil
    local ev = { item = it:getFullType(), id = id, found = f ~= nil, hopping = R.wasHopping == true,
        x = math.floor(p:getX()), y = math.floor(p:getY()), z = math.floor(p:getZ()) }
    if f then
        ev.x, ev.y, ev.z = f.sq:getX(), f.sq:getY(), f.sq:getZ()
        R.dropped = { item = ev.item, id = id, x = ev.x, y = ev.y, z = ev.z, at = now() }
    end
    ZBB.State.event("weapon_dropped", ev)
end
function R.hordeRoute(p, t)
    local px, py, pz = p:getX(), p:getY(), p:getZ()
    local awx, awy = 0, 0                     -- away from the horde's middle
    for _, z in ipairs(t and t.hList or {}) do awx, awy = awx + px - z:getX(), awy + py - z:getY() end
    local al = math.sqrt(awx * awx + awy * awy)
    if al > 0.01 then awx, awy = awx / al, awy / al else awx, awy = 0, 0 end
    local thx, thy, thd = 0, 0, 0               -- toward the anchor (FLEE TACTIC tether)
    if R.FLEE_TACTIC == "tether" and R.anchor then
        thx, thy = R.anchor.x - px, R.anchor.y - py
        thd = math.sqrt(thx * thx + thy * thy)
        if thd > R.TETHER_R then thx, thy = thx / thd, thy / thd else thx, thy, thd = 0, 0, 0 end
    end
    local zz = math.floor(pz)
    local zs = {}
    local list = getCell():getZombieList()
    for i = 0, list:size() - 1 do
        local z = list:get(i)
        if not z:isDead() then
            local zx, zy = z:getX(), z:getY()
            if math.abs(zx - px) <= R.ROUTE_SCAN and math.abs(zy - py) <= R.ROUTE_SCAN then
                table.insert(zs, { zx, zy })
            end
        end
    end
    local best, bx, by, bestKey = nil, nil, nil, -1
    local rawX, rawY, rawKey = nil, nil, -1e9   -- the pick without the tether (logged)
    for i = 0, R.ROUTE_DIRS - 1 do
        local a = i * 2 * math.pi / R.ROUTE_DIRS
        local ux, uy = math.cos(a), math.sin(a)
        for _, dist in ipairs({ R.HORDE_FLEE_DIST, R.HORDE_FLEE_DIST - 6, R.FLEE_DIST + 3 }) do
            local x, y = math.floor(px + ux * dist), math.floor(py + uy * dist)
            local bad = R.fleeBad[x .. "," .. y]
            if not (bad and now() < bad) then
                local sq = getCell():getGridSquare(x, y, pz)
                local free = sq and (not sq.isFree or sq:isFree(false))
                if free and ZBB.Ops.lineClear(math.floor(px), math.floor(py), x, y, zz) then
                    local clear = 1e9
                    for _, zp in ipairs(zs) do
                        if (zp[1] - px) * ux + (zp[2] - py) * uy > 0 then          -- ahead of him
                            local d = R.segDist(zp[1], zp[2], px, py, x + 0.5, y + 0.5)
                            if d < clear then clear = d end
                        end
                    end
                    local key = math.floor(math.min(clear, R.ROUTE_ENOUGH)) * 100 + dist
                        + R.ROUTE_AWAY * (ux * awx + uy * awy)
                    if key > rawKey then rawX, rawY, rawKey = x, y, key end
                    if thd > 0 then
                        local hc = ux * thx + uy * thy
                        key = key + R.ROUTE_HOME * hc - (hc < 0 and R.TETHER_PEN or 0)
                    end
                    if key > bestKey then best, bx, by, bestKey = true, x, y, key end
                end
            end
        end
    end
    if best and thd > 0 and (bx ~= rawX or by ~= rawY)
        and (not R.lastTetherLog or now() - R.lastTetherLog >= 2000) then
        R.lastTetherLog = now()
        ZBB.State.event("reflex", { act = "tether", d = math.floor(thd + 0.5), x = bx, y = by, rx = rawX, ry = rawY })
    end
    if best then return bx, by, zz end
    return nil
end

--- The exterior door to shelter behind (see SHELTER_RADIUS): nearest first.
-- Returns the door's square or nil. Only while Tom is outdoors.
function R.shelterDoor(p, t)
    R.lastShelterScan = nil
    local here = p:getCurrentSquare()
    if not here or here:getRoom() ~= nil then return nil end
    local px, py, pz = p:getX(), p:getY(), p:getZ()
    local zz, cell = math.floor(pz), getCell()
    local best, bestD = nil, 1e9
    local r = R.SHELTER_RADIUS
    local scan = { doors = 0, far = 0, lead = 0, line = 0, unseen = 0 }     -- why none was chosen (logged)
    R.lastShelterScan = scan
    local inH, unseen = {}, {}
    for _, z in ipairs(t.hList or {}) do inH[z] = true end
    local zl = cell:getZombieList()
    for i = 0, zl:size() - 1 do
        local z = zl:get(i)
        if not inH[z] and not z:isDead() and math.abs(z:getZ() - pz) < 1 then table.insert(unseen, z) end
    end
    for x = math.floor(px) - r, math.floor(px) + r do
        for y = math.floor(py) - r, math.floor(py) + r do
            local sq = cell:getGridSquare(x, y, zz)
            if sq then
                local objs = sq:getObjects()
                for i = 0, objs:size() - 1 do
                    local o = objs:get(i)
                    if instanceof(o, "IsoDoor") then
                        local bad = R.shelterBad[x .. "," .. y]
                        local okC, out = pcall(function()
                            if (bad and now() < bad) or o:isBarricaded() then return nil end
                            if not o:IsOpen() and (o:isLocked() or o:isLockedByKey()) then return nil end
                            return ZBB.Ops.doorSides(o)
                        end)
                        if not okC then out = nil end
                        if out then
                            scan.doors = scan.doors + 1
                            local ox, oy = out:getX() + 0.5, out:getY() + 0.5
                            local dT = math.sqrt((ox - px) * (ox - px) + (oy - py) * (oy - py))
                            local lead = R.SHELTER_LEAD + (o:IsOpen() and 0 or R.SHELTER_OPEN_LEAD)
                            local safe = dT <= r and dT < bestD
                            if not safe then scan.far = scan.far + 1 end
                            for _, z in ipairs(t.hList or {}) do
                                if not safe then break end
                                local zx, zy = ox - z:getX(), oy - z:getY()
                                local dz = math.sqrt(zx * zx + zy * zy)
                                if dz <= dT + lead then safe = false; scan.lead = scan.lead + 1 end
                            end
                            for _, z in ipairs(unseen) do
                                if not safe then break end
                                local zx, zy = ox - z:getX(), oy - z:getY()
                                if zx * zx + zy * zy <= R.SHELTER_CLEAR * R.SHELTER_CLEAR then
                                    safe = false; scan.unseen = scan.unseen + 1
                                end
                            end
                            if safe then
                                if ZBB.Ops.lineClear(math.floor(px), math.floor(py), out:getX(), out:getY(), zz) then
                                    best, bestD = sq, dT
                                else scan.line = scan.line + 1 end
                            end
                        end
                    end
                end
            end
        end
    end
    return best
end

--- The exterior door to SLIP OUT by: not the shelter door, SLIP_SEP+ tiles
-- from it, no live zombie within SLIP_CLEAR of its outside square; nearest to
-- Tom first. nil if none.
function R.exitDoor(p)
    if not R.shelterAt then return nil end
    local px, py, pz = p:getX(), p:getY(), p:getZ()
    local zz, cell = math.floor(pz), getCell()
    local zl = cell:getZombieList()
    local best, bestD = nil, 1e9
    local r = R.SLIP_RADIUS
    for x = math.floor(px) - r, math.floor(px) + r do
        for y = math.floor(py) - r, math.floor(py) + r do
            local sx, sy = x - R.shelterAt[1], y - R.shelterAt[2]
            local sq = (sx * sx + sy * sy >= R.SLIP_SEP * R.SLIP_SEP) and cell:getGridSquare(x, y, zz) or nil
            if sq then
                local objs = sq:getObjects()
                for i = 0, objs:size() - 1 do
                    local o = objs:get(i)
                    if instanceof(o, "IsoDoor") then
                        local bad = R.shelterBad[x .. "," .. y]
                        local okC, out = pcall(function()
                            if (bad and now() < bad) or o:isBarricaded() then return nil end
                            if not o:IsOpen() and (o:isLocked() or o:isLockedByKey()) then return nil end
                            return ZBB.Ops.doorSides(o)
                        end)
                        if okC and out then
                            local ox, oy = out:getX() + 0.5, out:getY() + 0.5
                            local clear = true
                            for k = 0, zl:size() - 1 do
                                local z = zl:get(k)
                                if not z:isDead() then
                                    local zx, zy = z:getX() - ox, z:getY() - oy
                                    if zx * zx + zy * zy < R.SLIP_CLEAR * R.SLIP_CLEAR then clear = false; break end
                                end
                            end
                            local dx, dy = ox - px, oy - py
                            local d = dx * dx + dy * dy
                            if clear and d < bestD then best, bestD = sq, d end
                        end
                    end
                end
            end
        end
    end
    return best
end

--- A square `dist` tiles from Tom along (ux, uy): free, and a clear straight
-- line to it. nil if not.
function R.stepTarget(p, ux, uy, dist)
    local px, py, pz = p:getX(), p:getY(), p:getZ()
    local zz = math.floor(pz)
    local x, y = math.floor(px + ux * dist), math.floor(py + uy * dist)
    if x == math.floor(px) and y == math.floor(py) then return nil end
    local sq = getCell():getGridSquare(x, y, pz)
    if sq and (not sq.isFree or sq:isFree(false)) and ZBB.Ops.lineClear(math.floor(px), math.floor(py), x, y, zz) then
        return x, y, zz
    end
    return nil
end

--- A step that keeps facing `z`: "side" = left/right of it first, then the
-- back diagonals, then straight back; "back" = straight back first.
function R.stepAround(p, z, prefer, dist)
    local dx, dy = z:getX() - p:getX(), z:getY() - p:getY()
    local l = math.sqrt(dx * dx + dy * dy)
    if l < 0.01 then dx, dy, l = 1, 0, 1 end
    dx, dy = dx / l, dy / l
    local side = { { -dy, dx }, { dy, -dx } }
    local diag = { { (-dy - dx) * 0.707, (dx - dy) * 0.707 }, { (dy - dx) * 0.707, (-dx - dy) * 0.707 } }
    local back = { { -dx, -dy } }
    local order = prefer == "back" and { back, diag, side } or { side, diag, back }
    for _, group in ipairs(order) do
        for _, c in ipairs(group) do
            local x, y, zz = R.stepTarget(p, c[1], c[2], dist or R.STEP_DIST)
            if x then return x, y, zz end
        end
    end
    return nil
end

--- Two zombies on opposite sides: step OFF the line between them,
-- perpendicular to it, on the side Tom already stands -- then both are in
-- front of him. (Backing away from their midpoint walks him toward one of
-- them whenever he is not exactly in the middle.)
function R.lineUpTarget(p, a, b)
    local ux, uy = -(b:getY() - a:getY()), b:getX() - a:getX()
    local l = math.sqrt(ux * ux + uy * uy)
    if l < 0.01 then return nil end
    ux, uy = ux / l, uy / l
    local side = (p:getX() - a:getX()) * ux + (p:getY() - a:getY()) * uy
    if side < 0 then ux, uy = -ux, -uy end
    local x, y, zz = R.stepTarget(p, ux, uy, R.LINE_UP_DIST)
    if x then return x, y, zz end
    return R.stepTarget(p, -ux, -uy, R.LINE_UP_DIST)
end

local function zombieById(id)
    local list = getCell():getZombieList()
    for i = 0, list:size() - 1 do
        local z = list:get(i)
        if not z:isDead() and z:getOnlineID() == id then return z end
    end
    return nil
end

--- KILL LOOP: what one blow did. zhp0/zhp1 = the target's health at the
-- start and the end of the blow (nil zhp1 + zgone: no longer in the cell
-- list), zdead, zprone0/zprone (down before / after), and what scales the
-- damage: CombatManager.getHitDamage (javap 42.22.2) multiplies a stomp by
-- (0.7-1.0 + Strength * 0.2) * the shoes' StompPower (barefoot 0.5), then by
-- 0.5 / 0.2 / 0.1 / 0.05 at ENDURANCE moodle 1-4 and again at TIRED 1-4.
function R.blowFields(p, c, ev)
    ev.zid = c.zid
    ev.zhp0 = c.zhp0 and math.floor(c.zhp0 * 1000 + 0.5) / 1000 or nil
    ev.zprone0 = c.zprone0
    local list = getCell():getZombieList()
    local z = nil
    for i = 0, list:size() - 1 do
        local o = list:get(i)
        if o:getOnlineID() == c.zid then z = o; break end
    end
    if z then
        local okH, zh = pcall(function() return z:getHealth() end)
        if okH and zh then ev.zhp1 = math.floor(zh * 1000 + 0.5) / 1000 end
        ev.zdead = z:isDead() or nil
        ev.zprone = ZBB.Ops.prone(z)
    else
        ev.zgone = true
    end
    ev.en = moodle(p, "ENDURANCE")
    ev.tired = moodle(p, "TIRED")
end

--- A zombie within DODGE_RANGE starting its attack on Tom (see DODGE_RANGE).
function R.lunging(p)
    local list = getCell():getZombieList()
    for i = 0, list:size() - 1 do
        local z = list:get(i)
        if not z:isDead() and p:DistTo(z) <= R.DODGE_RANGE then
            local ok, v = pcall(function() return z:isAttacking() and z:getTarget() == p end)
            if ok and v then
                local last = R.lastDodge[z:getOnlineID()]
                if not (last and now() - last < R.DODGE_CD_MS) then return z end
            end
        end
    end
    return nil
end

local function start(p, kind, a, why, latency)
    local r, err = ZBB.Cmd.runInternal(p, a)
    R.lastTry[kind] = now()
    -- an emergency CUT SHORT by this one never reached the end-of-action log
    -- (live: a line_up overtaken by a flee left no reflex_end): log it now
    local old = R.current
    if old and old ~= nil and R.EMERGENCY[old.kind] then
        local ev = { act = old.kind, status = old.r.status, reason = old.r.reason,
            dur_ms = now() - old.t, cut = true, start_ms = old.moveMs, hits = old.r.hits,
            moved = old.sx and math.floor(math.sqrt((p:getX() - old.sx) ^ 2 + (p:getY() - old.sy) ^ 2) * 10 + 0.5) / 10 or nil }
        if old.zid then R.blowFields(p, old, ev) end
        ZBB.State.event("reflex_end", ev)
    end
    if not r then
        ZBB.State.event("reflex", { act = kind, why = why, result = "refused: " .. tostring(err),
            target = type(a.target) == "number" and a.target or nil })
        R.refusedUntil[kind] = now() + R.REFUSED_BACKOFF_MS    -- never a 10 Hz refusal loop again
        return false
    end
    R.current = { kind = kind, r = r, t = now(), target = a.target or a.face, why = why,
                  dest = a.x and (a.x .. "," .. a.y) or nil, sx = p:getX(), sy = p:getY(), hp0 = health(p) }
    -- KILL LOOP (user, 2026-12-03: "unarmed kill takes 50 shoves and stomps ... should
    -- only be about 10"): every blow logs the target's health before and after
    if kind == "shove" or kind == "attack" or kind == "stomp" then
        local zid = a.target or R.targetId
        local z = zid and zombieById(zid)
        R.current.zid = zid
        if z then
            local okH, zh = pcall(function() return z:getHealth() end)
            R.current.zhp0 = okH and zh or nil
            R.current.zprone0 = ZBB.Ops.prone(z)
        end
    end
    R.counts[kind] = (R.counts[kind] or 0) + 1
    local fields = { act = kind, why = why }
    if latency then fields.latency_ms = latency; R.lastLatency = latency end
    -- swarm deaths (Rosewood sprint 3): every one came on the 3rd-5th horde
    -- flee in a row, the run slowing 3.7 -> 1.8 tiles/s. Log what each flee
    -- started from, so a lost one can be told apart (tired, cut off, too many).
    -- the unarmed stamina drain (3-hour run 5: ~100 shoves in 2 minutes, endurance
    -- 0 -> 4): endurance and health on every blow too
    if kind == "shove" or kind == "attack" or kind == "stomp" then
        fields.endur = moodle(p, "ENDURANCE")
        fields.hp = math.floor(R.current.hp0 + 0.5)
        -- what else was about (u8: a stomp chain while a pack closed in left no trace of it)
        local th = R.lastThreat
        if th then
            fields.near, fields.stand, fields.seen, fields.horde = th.near, th.standNear, th.seen, th.horde
            fields.surr = ZBB.Ops.surrounding(p)
        end
    end
    if kind == "flee" or kind == "shelter" or kind == "slip_out" then
        local th = R.lastThreat
        fields.hp = math.floor(R.current.hp0 + 0.5)
        fields.endur = moodle(p, "ENDURANCE")
        fields.op = a.op
        fields.surr = ZBB.Ops.surrounding(p)
        local sc = R.lastShelterScan
        if kind == "flee" and why == "horde" and sc then
            fields.doors, fields.d_lead, fields.d_line, fields.d_unseen = sc.doors, sc.lead, sc.line, sc.unseen
        end
        if th then
            fields.n = th.horde
            fields.dmin = math.floor(th.dmin * 10 + 0.5) / 10
        end
        if a.x then
            local dx, dy = a.x + 0.5 - p:getX(), a.y + 0.5 - p:getY()
            fields.dist = math.floor(math.sqrt(dx * dx + dy * dy) * 10 + 0.5) / 10
        end
    end
    ZBB.State.event("reflex", fields)
    return true
end

local function cooled(kind)
    local t = R.lastTry[kind]
    return t == nil or now() - t >= (R.COOLDOWN_MS[kind] or 0)
end

local function agentIdle(p)
    local ok, busy = pcall(function() return ISTimedActionQueue.isPlayerDoingAction(p) end)
    return not (ok and busy)
end

--- One evaluation. Returns the action kind started, or nil.
function R.eval(p)
    if not p or p:isDead() then R.current = nil; return nil end
    local c = R.current
    if c and c.kind == "flee" and not c.moveMs and c.sx
        and math.sqrt((p:getX() - c.sx) ^ 2 + (p:getY() - c.sy) ^ 2) >= 0.3 then
        c.moveMs = now() - c.t                    -- see LEG_EXTEND: the lag before he moves
    end
    if c and TERMINAL[c.r.status] then
        -- how it ENDED, for the log (live: 109 stomps in 2 minutes and no
        -- way to tell why they were not killing)
        if R.EMERGENCY[c.kind] then
            -- dur_ms: "ms" is the event's own timestamp (S.event sets it)
            -- moved: tiles covered, so a flee's speed (walk vs run vs sprint) shows in the log
            local mv = nil
            if c.sx then mv = math.floor(math.sqrt((p:getX() - c.sx) ^ 2 + (p:getY() - c.sy) ^ 2) * 10 + 0.5) / 10 end
            local lost = c.hp0 and (math.floor((c.hp0 - health(p)) * 10 + 0.5) / 10) or nil
            local faced = nil
            if c.kind == "sidestep" or c.kind == "back_off" or c.kind == "dodge" or c.kind == "line_up" then
                -- did Tom keep facing it? (dot of his forward vector and the way to it)
                pcall(function()
                    local z = c.target and zombieById(c.target)
                    if z then
                        local fd = p:getForwardDirection()
                        local dx, dy = z:getX() - p:getX(), z:getY() - p:getY()
                        local l = math.sqrt(dx * dx + dy * dy)
                        if l > 0.01 then faced = math.floor((fd:getX() * dx + fd:getY() * dy) / l * 100 + 0.5) / 100 end
                    end
                end)
            end
            local faceMin = nil
            if faced ~= nil and ZBB.Ops.lastStep and ZBB.Ops.lastStep.faceMin then
                faceMin = math.floor(ZBB.Ops.lastStep.faceMin * 100 + 0.5) / 100
            end
            local ev = { act = c.kind, status = c.r.status, reason = c.r.reason,
                dur_ms = now() - c.t, moved = mv, hits = c.r.hits, hp_lost = lost, faced = faced,
                face_min = faceMin, aim = c.r.aim, side = c.r.side, waist = c.r.waist, sd = c.r.sd, hd = c.r.hd, zst = c.r.zst, zfl = c.r.zfl, settle_ms = c.r.settle_ms, restand = c.r.restand, d0 = c.r.d0, backed = c.r.backed, armside = c.r.armside, both = c.r.both, start_ms = c.moveMs }
            if c.zid then R.blowFields(p, c, ev) end
            ZBB.State.event("reflex_end", ev)
            if (c.kind == "attack" or c.kind == "shove") and c.target and c.r.hits ~= nil
                and (c.r.status == "completed" or c.r.reason == "target_never_in_reach")
                and c.r.reason ~= "target_dead" then
                local m = R.miss[c.target]
                if not m or now() - m.t > 30000 then m = { n = 0, stage = 0 } end
                m.t = now()
                if c.r.hits > 0 then m.n, m.stage = 0, 0 else m.n = m.n + 1 end
                R.miss[c.target] = m
                if m.n >= R.MISS_LIMIT then
                    m.n = 0
                    if m.stage == 0 then
                        m.stage = 1
                        R.pendingSide = c.target
                    else
                        R.miss[c.target] = nil
                        R.fightBan[c.target] = now() + R.FUTILE_BAN_MS
                        R.pendingBack, R.backLeft = c.target, R.BACK_STEPS
                        ZBB.State.event("reflex", { act = "give_up", why = "misses", target = c.target,
                            misses = R.MISS_LIMIT * 2 })
                    end
                end
            end
            if c.kind == "shelter" and c.r.status ~= "completed" and c.dest then
                R.shelterBad[c.dest] = now() + R.SHELTER_BAN_MS      -- locked after all, blocked, overtaken
            end
            if c.kind == "shelter" and c.r.status == "completed" then
                R.shelteredAt, R.slipped = now(), false
                local sx, sy = string.match(c.dest or "", "(-?%d+),(-?%d+)")
                R.shelterAt = sx and { tonumber(sx), tonumber(sy) } or nil
            end
            if c.kind == "slip_out" and c.r.status ~= "completed" and c.dest then
                R.shelterBad[c.dest] = now() + R.SHELTER_BAN_MS
            end
            if c.kind == "flee" and c.r.status == "completed" then R.lastFleeEnd = now() end
            if c.kind == "flee" and c.r.status == "failed" and c.dest and now() - c.t < R.FLEE_FAIL_MS then
                R.fleeBad[c.dest] = now() + R.FLEE_BAN_MS
            end
            if c.kind == "flee" and c.r.status == "failed" then
                local e = ZBB.State.events[#ZBB.State.events]
                if e then e.pose = ZBB.Ops.pose(p) end
            end
            if c.kind ~= "flee" then
                if c.r.status == "failed" and tostring(c.r.reason):find("swing_never_started", 1, true) then
                    R.swingFails = R.swingFails + 1
                elseif c.r.status == "completed" then
                    R.swingFails = 0
                end
            end
            if c.kind == "attack" and c.target and c.r.hits == nil then
                local f = R.futile[c.target]
                if not f or now() - f.t > 30000 then f = { n = 0, t = now() } end
                if c.r.status == "completed" and c.r.reason ~= "target_dead" then f.n, f.t = f.n + 1, now() end
                R.futile[c.target] = f
                if f.n >= R.FUTILE_SWINGS then
                    R.fightBan[c.target] = now() + R.FUTILE_BAN_MS
                    R.futile[c.target] = nil
                    ZBB.State.event("reflex", { act = "give_up", why = "futile_target", target = c.target, swings = f.n })
                end
            end
            if c.kind == "shove" and c.target and c.r.status == "completed" and (c.r.hits or 0) >= 1 then
                local sz = zombieById(c.target)
                if sz and ZBB.Ops.prone(sz) then R.shoveNoKd[c.target] = nil
                else R.shoveNoKd[c.target] = (R.shoveNoKd[c.target] or 0) + 1 end
            end
            if c.kind == "stomp" and c.target then
                if c.r.status == "failed" then
                    local nf = (R.stompFails[c.target] or 0) + 1
                    R.stompFails[c.target] = nf
                    if nf >= R.STOMP_FAILS then
                        R.stompBan[c.target] = now() + R.STOMP_FAIL_BAN_MS
                        R.stompFails[c.target] = nil
                        ZBB.State.event("reflex", { act = "give_up", why = "stomp_fails", target = c.target, fails = nf })
                    end
                elseif c.r.status == "completed" then
                    R.stompFails[c.target] = nil
                end
                if c.r.status == "completed" and c.r.hits ~= nil and c.r.reason ~= "target_dead" then
                    local sa = R.stompAim[c.target] or { aim = 0, miss = 0, mrow = 0 }
                    -- AIM (kill sprints k2 + k4, 159 stomps): a landing at aim 0
                    -- (the head along the fall) took 0.49-0.50 of a zombie's ~1.6
                    -- health on average, aims 1-3 only 0.04-0.18 -- the body. ONE
                    -- miss used to move the aim off 0 for good: 19-33 blows a kill
                    -- against 4-8. A miss is mostly timing (still falling) or the
                    -- body on furniture, not a wrong guess: the aim moves only
                    -- after STOMP_MISS_ROTATE misses in a row, and back to the
                    -- best one (sa.best, a landing of STOMP_GOOD_DMG+) once known.
                    local dmg = (ev.zhp0 and ev.zhp1) and (ev.zhp0 - ev.zhp1) or nil
                    local good = R.STOMP_GOOD_DMG * (R.ENDUR_MULT[moodle(p, "ENDURANCE")] or 1)
                    if c.r.hits <= 0 then
                        sa.miss, sa.mrow = sa.miss + 1, (sa.mrow or 0) + 1
                        if (R.KILL_FOCUS or R.KILL_TECH) and c.r.hits == 0 then sa.zero = (sa.zero or 0) + 1 end
                        if (R.KILL_FOCUS or R.KILL_TECH) and R.STOMP_WAIST then
                            if c.r.hits == 0 and R.STOMP_WAIST_FLIP then sa.mrow, sa.aim = 0, (sa.aim == 0) and 1 or 0 end
                        elseif sa.mrow >= R.STOMP_MISS_ROTATE and not (R.KILL_FOCUS or R.KILL_TECH) then
                            sa.mrow = 0
                            sa.aim = (sa.aim + 1) % ZBB.Ops.AIMS
                            if sa.aim == sa.best then sa.aim = (sa.aim + 1) % ZBB.Ops.AIMS end
                        end
                    else
                        sa.miss, sa.mrow = 0, 0
                        local weakCut = (R.KILL_FOCUS or R.KILL_TECH) and R.STOMP_WEAK_DMG * (R.ENDUR_MULT[moodle(p, "ENDURANCE")] or 1) or R.STOMP_ZERO_DMG
                        if dmg and dmg < weakCut then sa.zero = (sa.zero or 0) + 1 else sa.zero = 0 end
                        if dmg and dmg < R.STOMP_ZERO_DMG then sa.nil0 = (sa.nil0 or 0) + 1 else sa.nil0 = 0 end
                        if dmg and dmg >= good then
                            sa.best = sa.aim
                        elseif sa.best ~= nil then
                            sa.aim = sa.best
                        end
                    end
                    sa.lastDmg = dmg
                    R.stompAim[c.target] = sa
                    if (sa.zero or 0) >= R.STOMP_ZERO_MAX or (sa.nil0 or 0) >= R.STOMP_ZERO_HARD then
                        R.stompBan[c.target] = now() + R.STOMP_FAIL_BAN_MS
                        R.noDmgBan[c.target] = now() + R.NODMG_BAN_MS
                        R.pendingBack, R.backLeft = c.target, R.BACK_STEPS
                        R.stompAim[c.target] = nil
                        ZBB.State.event("reflex", { act = "give_up", why = "stomp_no_damage", target = c.target,
                            landed = sa.zero, zeros = sa.nil0 })
                    elseif sa.miss >= R.STOMP_MISSES and not R.KILL_FOCUS then
                        R.stompBan[c.target] = now() + R.STOMP_FAIL_BAN_MS
                        R.stompAim[c.target] = nil
                        ZBB.State.event("reflex", { act = "give_up", why = "stomp_misses", target = c.target,
                            misses = sa.miss })
                    end
                end
                local s = R.stomps[c.target] or { n = 0, t = now() }
                if now() - s.t > R.STOMP_WINDOW_MS then s.n, s.t = 0, now() end
                s.n = s.n + 1
                R.stomps[c.target] = s
                if s.n >= R.STOMP_MAX and not R.KILL_FOCUS then R.stompBan[c.target] = now() + R.STOMP_BAN_MS end
            end
        end
        R.current, c = nil, nil
    end

    local hp = health(p)
    -- KILL LOOP: every kill, as the game counts them (IsoGameCharacter.getZombieKills)
    local okK, kills = pcall(function() return p:getZombieKills() end)
    if okK and type(kills) == "number" then
        if R.lastKills and kills > R.lastKills then
            ZBB.State.event("reflex", { act = "kill", kills = kills, n = kills - R.lastKills,
                en = moodle(p, "ENDURANCE"), armed = armed(p) })
        end
        R.lastKills = kills
    end
    -- count hits: a health drop between evals is a hit taken
    if R.lastHealth and hp < R.lastHealth - 0.5 then
        table.insert(R.hits, now())
        R.futile, R.fightBan = {}, {}         -- something CAN hurt Tom: every zombie counts again
    end
    R.lastHealth = hp
    local t = R.threat(p)                     -- after the hit check: a hit lifts fight bans
    R.lastThreat = t
    -- SITTING (see ZBB_Ops IMPL.sit): one in sight within SIT_ALERT -> up at once
    if t.seen > 0 and t.dmin <= R.SIT_ALERT and not (R.lastStandUp and now() - R.lastStandUp < 2000) then
        local okS, sitting = pcall(function() return p:isSitOnGround() end)
        if okS and sitting then
            pcall(function() p:StopAllActionQueue(); p:setVariable("forceGetUp", true) end)
            R.lastStandUp = now()
            ZBB.State.event("reflex", { act = "stand_up", dmin = math.floor(t.dmin * 10 + 0.5) / 10 })
        end
    end
    -- one short of the drag-down (see ZBB.Ops.surrounding): log it, at most once
    -- a second, with what Tom is doing -- the sudden deaths had no trail
    local surr = ZBB.Ops.surrounding(p)
    -- Issue 3 (fences): log every hop, and what Tom was doing (agent walk or a reflex)
    local okF, hopping = pcall(function() return p:isCurrentState(ClimbOverFenceState.instance()) end)
    hopping = okF and hopping == true
    if hopping and not R.wasHopping then
        R.counts.fence_hop = (R.counts.fence_hop or 0) + 1
        local ev = { doing = c and not TERMINAL[c.r.status] and c.kind or "agent",
            hp = math.floor(hp + 0.5), x = math.floor(p:getX()), y = math.floor(p:getY()), near = t.near, dmin = t.dmin < 1e8 and t.dmin or nil }
        local okD, dg = pcall(ZBB.Ops.hopDiag, p)
        if okD and dg then for k, v in pairs(dg) do ev[k] = v end end
        ZBB.State.event("fence_hop", ev)
    end
    R.wasHopping = hopping
    R.watchWeapon(p)
    if R.DROP_TEST and c and c.kind == "flee" and not TERMINAL[c.r.status] and armed(p)
        and (R.lastDropTest == nil or now() - R.lastDropTest >= R.DROP_TEST_MS) then
        R.lastDropTest = now()
        pcall(function() p:dropHandItems() end)
        ZBB.State.event("drop_test", { x = math.floor(p:getX()), y = math.floor(p:getY()) })
    end
    if surr >= 2 and now() - (R.lastSurrLog or 0) >= 1000 then
        R.lastSurrLog = now()
        ZBB.State.event("reflex", { act = "surrounded", surr = surr, hp = math.floor(hp + 0.5),
            doing = c and c.kind or "none", standClose = t.standClose, near = t.near })
    end
    local recent = {}
    for _, h in ipairs(R.hits) do if now() - h <= R.HIT_WINDOW_MS then table.insert(recent, h) end end
    R.hits = recent
    table.insert(R.hpHist, { t = now(), hp = hp })
    while #R.hpHist > 0 and now() - R.hpHist[1].t > R.DRAIN_WINDOW_MS do table.remove(R.hpHist, 1) end
    local hpMax = hp
    for _, h in ipairs(R.hpHist) do if h.hp > hpMax then hpMax = h.hp end end
    local draining = hpMax - hp >= R.DRAIN_HP
    -- REACTION LATENCY is measured per ENGAGEMENT: from the eval that first
    -- sees a zombie inside CLOSE (it was not there 100 ms earlier, so the true
    -- entry is at most one PERIOD before) to the response being issued. The
    -- first live run measured "since first close" on every repeat swing and
    -- reported 2765 ms for a fight that had been going on for seconds.
    if t.close > 0 then
        if not R.closeSince then
            R.closeSince, R.latencyReported = now(), false
            -- already fleeing (or fighting) when this zombie arrived: the
            -- response is under way this very tick. Live run 2: these showed
            -- up as 300-625 ms because a flee is (by design) not interrupted
            -- by a fight, so the NEXT action came only after the flee ended.
            if c and R.EMERGENCY[c.kind] and not TERMINAL[c.r.status] then
                R.latencyReported = true
                R.lastLatency = R.PERIOD_MS
                ZBB.State.event("reflex", { act = c.kind, why = "already_responding", latency_ms = R.PERIOD_MS })
            end
        end
    else
        R.closeSince, R.latencyReported = nil, false
    end

    -- HORDE: see HORDE_N. Decided before footwork and fights -- it overrides both.
    local hordeN = R.KILL_FOCUS and R.FOCUS_FLEE_N or (armed(p) and R.HORDE_N_ARMED or R.HORDE_N)
    if R.HORDE_TACTIC == "n5" and not R.KILL_FOCUS and armed(p) and hp >= R.HORDE_FIT_HP
        and moodle(p, "ENDURANCE") < R.PICK_ENDUR and not bleeding(p) then
        hordeN = R.HORDE_N_FIT
    end
    if t.horde >= hordeN then
        if not (R.hordeUntil and now() < R.hordeUntil) then
            ZBB.State.event("reflex", { act = "horde", n = t.horde, armed = armed(p) })
        end
        R.hordeUntil = now() + R.HORDE_HOLD_MS
    end
    -- c13 s1: the hold kept him jogging from ONE zombie 12 off; the pack caught up
    -- together and he ran again (43 horde flees, no pick-off). Fit and armed, the
    -- hold lasts only while more than PICK_MAX are within the radius: 1-2 he fights.
    local holdMin = R.KILL_FOCUS and R.FOCUS_FLEE_N - 2
        or ((armed(p) and hp >= R.PICK_HP and moodle(p, "ENDURANCE") < R.PICK_ENDUR) and R.PICK_MAX or 0)
    if R.holding(p) then holdMin = math.max(holdMin, R.HOLD_HORDE) end
    local hordeOn = R.hordeUntil ~= nil and now() < R.hordeUntil
        and t.horde > holdMin
    t.hordeFlee = hordeOn
    -- FLEE TACTIC tether: where this run of horde mode began
    if hordeOn then
        if not R.anchor or not R.anchorLast or now() - R.anchorLast > R.ANCHOR_RESET_MS then
            R.anchor = { x = p:getX(), y = p:getY() }
            if R.FLEE_TACTIC == "tether" then
                ZBB.State.event("reflex", { act = "anchor", x = math.floor(p:getX()), y = math.floor(p:getY()) })
            end
        end
        R.anchorLast = now()
    end
    -- LOOK BACK (HORDE TACTIC look): note where the pack is; arm the look when horde mode ends
    if hordeOn then
        local sx, sy, n = 0, 0, 0
        for _, z in ipairs(t.hList or {}) do sx, sy, n = sx + z:getX(), sy + z:getY(), n + 1 end
        if n > 0 then R.lookAt = { x = sx / n, y = sy / n } end
        if R.lookUntil then ZBB.State.event("reflex_end", { act = "look", outcome = "horde" }) end
        R.wasHorde, R.lookUntil, R.looking = true, nil, false
    elseif R.wasHorde then
        R.wasHorde = false
        if R.HORDE_TACTIC == "look" and R.lookAt then
            R.lookUntil = now() + R.LOOK_MS
            ZBB.State.event("reflex", { act = "look", why = "horde_ended", n = t.horde })
        end
    end
    if hordeOn then R.pendingSide, R.pendingBack = nil, nil end

    -- 0. FOOTWORK (user). A zombie starting its attack on Tom: step out of it.
    --    Not mid-swing (a walk then dies), not while fleeing or dodging already.
    if not hordeOn and not (c and (c.kind == "flee" or c.kind == "dodge") and not TERMINAL[c.r.status])
        and not R.swinging(p) and not R.hitReacting(p) then
        local lz = R.DODGE_ON and R.lunging(p) or nil
        if lz then
            local x, y, zz = R.stepAround(p, lz, "side")
            if x then
                R.lastDodge[lz:getOnlineID()] = now()
                if c and not TERMINAL[c.r.status] then c.r.status, c.r.reason = "aborted", "reflex_escalated" end
                ZBB.Cmd.preemptAgent(p, "reflex:dodge")
                return start(p, "dodge", { op = "step_to", x = x, y = y, z = zz, face = lz:getOnlineID() }, "zombie_attacking")
                    and "dodge" or nil
            end
        end
    end
    -- 6 misses in a row at one zombie: sidestep (facing it) and try again;
    -- given up on it: back away from it, facing it, if it is still close
    -- (user: a zombie Tom knocked down gets stomped FIRST -- never step off it)
    if not (c and not TERMINAL[c.r.status]) and not R.swinging(p) and not t.prone then
        local pend, kind = R.pendingSide, "sidestep"
        if not pend then pend, kind = R.pendingBack, "back_off" end
        if pend then
            if kind == "sidestep" then R.pendingSide = nil
            else
                R.backLeft = R.backLeft - 1
                if R.backLeft <= 0 then R.pendingBack = nil end      -- another short step next eval
            end
            local pz = zombieById(pend)
            -- a back-off from one he can now REACH (the door opened) and has not
            -- given up on is over: that is a fight again
            if pz and kind == "back_off" and not (R.fightBan[pend] and now() < R.fightBan[pend])
                and (ZBB.Ops.reach(p, pz)) then
                R.pendingBack, pz = nil, nil
            end
            if pz and (kind == "sidestep" or p:DistTo(pz) <= R.CLOSE + 1) then
                local x, y, zz = R.stepAround(p, pz, kind == "sidestep" and "side" or "back",
                    kind == "sidestep" and R.STEP_DIST or R.BACK_DIST)
                if x then
                    ZBB.Cmd.preemptAgent(p, "reflex:" .. kind)
                    return start(p, kind, { op = "step_to", x = x, y = y, z = zz, face = pend },
                        kind == "sidestep" and "misses" or "gave_up") and kind or nil
                end
            end
        end
    end

    -- 1/2. emergencies
    local want, why, args = nil, nil, nil
    local pick = t.pickOff and armed(p) and hp >= R.PICK_HP and moodle(p, "ENDURANCE") < R.PICK_ENDUR
        and not R.flanked(t) and (t.target or t.prone)
    local finishing = c and c.kind == "stomp" and c.why == "finish" and not TERMINAL[c.r.status]
    local finish = t.prone and armed(p) and hp >= R.FINISH_HP and surr < 2
        and t.sD >= (finishing and R.FINISH_HOLD or R.FINISH_GAP)
    if finish then
        local pid = t.prone:getOnlineID()
        want, why, args = "stomp", "finish",
            { op = "stomp", target = pid, aim = R.stompAim[pid] and R.stompAim[pid].aim or 0, side = R.STOMP_SIDE or nil, waist = ((R.KILL_FOCUS or R.KILL_TECH) and R.STOMP_WAIST) or nil }
    elseif hordeOn and pick then
        if t.prone then
            local pid = t.prone:getOnlineID()
            want, why, args = "stomp", "pick_off",
                { op = "stomp", target = pid, aim = R.stompAim[pid] and R.stompAim[pid].aim or 0, side = R.STOMP_SIDE or nil, waist = ((R.KILL_FOCUS or R.KILL_TECH) and R.STOMP_WAIST) or nil }
        else
            want, why, args = "attack", "pick_off", { op = "attack", target = t.target:getOnlineID() }
        end
    elseif hordeOn then
        want, why = "flee", "horde"
    elseif t.close > 0 or t.standNear >= 2 then
        -- low health: run -- unless it is ONE zombie with no other in sight.
        -- Soak 5 death 3: a single pursuer cut 3 bandages short and the head
        -- bite bled him 10 -> 0 over 40 s of 9-tile flees. Running turns his
        -- back, and a bite from behind is never defended (testDefense, javap
        -- 42.22.2: FRONT only) and hits harder (RearVulnerability=3): face it.
        local lone = t.standNear <= 1 and t.horde <= 1
        if t.close > 0 and hp < R.FLEE_HEALTH and not lone then want, why = "flee", "low_health"
        elseif t.standNear >= R.CROWD then want, why = "flee", "crowd"
        -- TWO ON HIM (crowd-death loop c12; 3-hour runs 20261202_152005_s1 min 3.5
        -- and 101, 20261202_113222_s1 min 65.7): armed, two standing, not flanked
        -- -> he kept swinging; both got into attack range (surrounding 2) and he
        -- left only after 3 hits ('taking_hits', 4-7 s later), at 0.5 tiles, with
        -- 3-4 bleeding wounds: 100 -> 0 in ~30 s twice, a drag-down once. Two
        -- attacking him at once is one short of a drag-down: go at the first.
        elseif surr >= 2 and t.close > 0 then want, why = "flee", "two_on_him"
        -- live (user): Tom stood his ground while zombies closed in from
        -- two sides. Zombies on opposite sides cannot all be kept in front.
        elseif R.flanked(t) and t.standNear == 2 and armed(p) and hp >= R.LINE_UP_HEALTH and cooled("line_up") then
            want, why = "line_up", "two_flanking"
        elseif R.flanked(t) then want, why = "flee", "flanked"
        elseif not R.KILL_FOCUS and armed(p) and t.close > 0 and R.pairClose(p, t) and not R.holding(p) then
            want, why = "flee", "pair_close"
        -- UNARMED AND TWO OR MORE (unarmed sprint u2, death 1): bare hands take
        -- ~50 blows a kill (BareHands 0.2-0.4 damage), so a pair is a fight he
        -- cannot win: 33 s of shoves at health 51-59 with 2 standing near, then
        -- a flee too late (neck and torso bleeding). Fresh, he outruns them;
        -- tired, TIRED_STAND below still makes him face them.
        elseif not armed(p) and t.standNear >= 2 then want, why = "flee", "unarmed_group"
        -- live run 1: 58 hits taken standing and swinging, then dead. Trading
        -- blows is losing: after a run of hits, break contact.
        elseif t.close > 0 and #R.hits >= R.HITS_TO_DISENGAGE then want, why = "flee", "taking_hits"
        -- ...and a drain that is his own BLEEDING is no reason to run from one
        -- (c10 s2 death: one down, one standing on him, bleeding -- the downed one
        -- made horde 2, so he ran with the standing one at his back: 6 hits from
        -- behind, 83 -> 0. One STANDING is "lone" here.)
        elseif draining and not ((lone or t.standNear <= 1) and bleeding(p)) then want, why = "flee", "health_draining"
        elseif t.close > 0 and R.swingFails >= R.SWING_FAILS_TO_FLEE then want, why = "flee", "cant_swing"
        elseif t.target then
            local tid = t.target:getOnlineID()
            if armed(p) then want, why, args = "attack", "zombie_close", { op = "attack", target = tid }
            elseif not R.KILL_FOCUS and (R.shoveNoKd[tid] or 0) >= R.SHOVE_NO_KD and t.seen >= 2 then
                -- unarmed sprint u3 death 1: the back-off stepped him into a second
                -- zombie (surrounded, 74 -> 0 in 25 s). Another in sight: leave.
                R.shoveNoKd[tid] = nil
                want, why = "flee", "unarmed_group"
                ZBB.State.event("reflex", { act = "give_up", why = "shoves_no_knockdown", target = tid,
                    shoves = R.SHOVE_NO_KD, endur = moodle(p, "ENDURANCE"), seen = t.seen })
            elseif not R.KILL_FOCUS and (R.shoveNoKd[tid] or 0) >= R.SHOVE_NO_KD then
                -- see SHOVE_NO_KD: step back from it, facing it, instead of another
                R.shoveNoKd[tid] = nil
                R.fightBan[tid] = now() + R.SHOVE_PAUSE_MS       -- else the back-off is cancelled as "a fight again"
                R.pendingBack, R.backLeft = tid, R.BACK_STEPS
                ZBB.State.event("reflex", { act = "give_up", why = "shoves_no_knockdown", target = tid,
                    shoves = R.SHOVE_NO_KD, endur = moodle(p, "ENDURANCE") })
                return nil
            else want, why, args = "shove", "zombie_close_unarmed", { op = "shove" } end
            R.targetId = tid
        -- live (user): Tom knocked zombies down, then stood off while they
        -- got back up. A downed zombie is the cheapest kill there is.
        -- UNARMED, DOWNED ONE, OTHERS COMING (unarmed sprint u8, the one death): a
        -- stomp chain on one zombie at full health while others came on, bitten
        -- mid-stomp (99 -> 94); the horde flee fired at 0.6 tiles, surrounded,
        -- 88 -> 0 in 25 s. Bare-hand stomps are slow kills: with another standing
        -- within NEAR, or 2 more in sight, leave it and go. Armed, stomp as before.
        elseif t.prone and not armed(p) and (t.standNear >= 1 or t.seen - 1 >= R.STOMP_OTHERS_SEEN) then
            want, why = "flee", "down_others_coming"
        elseif t.prone then
            local pid = t.prone:getOnlineID()
            want, why, args = "stomp", "zombie_down",
                { op = "stomp", target = pid, aim = R.stompAim[pid] and R.stompAim[pid].aim or 0, side = R.STOMP_SIDE or nil, waist = ((R.KILL_FOCUS or R.KILL_TECH) and R.STOMP_WAIST) or nil }
        end
    end
    -- tired: a jog does not outrun them (see TIRED_STAND); face one or two
    if want == "flee" and why ~= "horde" and why ~= "two_on_him" and t.target and t.standNear <= R.TIRED_STAND
        and not R.flanked(t) and moodle(p, "ENDURANCE") >= R.SPRINT_TIRED
        and not (bleeding(p) and moodle(p, "ENDURANCE") < R.BURST_MAX_ENDUR) then
        local tid = t.target:getOnlineID()
        if armed(p) then want, why, args = "attack", "tired_stand", { op = "attack", target = tid }
        else want, why, args = "shove", "tired_stand", { op = "shove" } end
        R.targetId = tid
    end
    -- keep going (see SIGHT_R): a flee just ended, one still in sight
    if t.seen == 0 then R.chaseLegs = 0 end
    if not want and t.seen > 0 and t.dmin <= R.CHASE_NEAR and R.lastFleeEnd and now() - R.lastFleeEnd < R.CHASE_GAP_MS
        and R.chaseLegs < R.CHASE_LEGS and not (c and not TERMINAL[c.r.status]) and not R.holding(p) then
        want, why = "flee", "still_in_sight"
        R.chaseLegs, R.lastFleeEnd = R.chaseLegs + 1, nil
    end
    -- ...and bleeding with a rip to make: until RIP_GAP is clear (see RIP_GAP)
    local needRip = bleeding(p) and not ZBB.Ops.findCarried(p, nil, function(x) return x:isCanBandage() end)
        and (ZBB.Ops.findCarried(p, nil, ZBB.Ops.ragSource) or ZBB.Ops.wornRagSource(p))
    if not needRip or t.dmin > R.RIP_GAP then R.ripLegs = 0 end
    if not needRip then R.ripNeedSince = nil elseif not R.ripNeedSince then R.ripNeedSince = now() end
    local ripWaited = R.ripNeedSince ~= nil and now() - R.ripNeedSince >= R.RIP_WAIT_MS
    if not want and needRip and t.dmin <= R.RIP_GAP and R.lastFleeEnd and now() - R.lastFleeEnd < R.CHASE_GAP_MS
        and R.ripLegs < R.RIP_LEGS and not ripWaited and not (c and not TERMINAL[c.r.status]) then
        want, why = "flee", "open_gap"
        R.ripLegs, R.lastFleeEnd = R.ripLegs + 1, nil
    end
    local ripGapOk = t.dmin > R.RIP_GAP or ((R.ripLegs >= R.RIP_LEGS or ripWaited)
        and ((hp < R.BLEED_URGENT_HP and t.dmin > R.BANDAGE_SAFE_URGENT) or t.dmin > R.BLEED_GAP))
    -- ...and before this leg ends (see LEG_EXTEND). Sprint s1: horde legs never
    -- chained (74 of 74 started from a stop) -- a horde flee is WANTED all the
    -- while one runs; near the end of a running leg, a wanted flee starts now.
    local chain = false
    if c and c.kind == "flee" and not TERMINAL[c.r.status] and c.dest then
        local dx, dy = string.match(c.dest, "(-?[%d%.]+),(-?[%d%.]+)")
        dx, dy = tonumber(dx), tonumber(dy)
        local nearEnd = dx and math.sqrt((p:getX() - dx - 0.5) ^ 2 + (p:getY() - dy - 0.5) ^ 2) <= R.LEG_EXTEND
        local ahead = false
        if dx and now() - R.lastReplan >= R.REPLAN_MS then
            local vx, vy = dx + 0.5 - p:getX(), dy + 0.5 - p:getY()
            local vl = math.sqrt(vx * vx + vy * vy)
            if vl > 1 then
                for _, z in ipairs(t.hList or {}) do
                    local zx, zy = z:getX() - p:getX(), z:getY() - p:getY()
                    local zl = math.sqrt(zx * zx + zy * zy)
                    if zl <= R.AHEAD_R and zl > 0.01 and (zx * vx + zy * vy) / (zl * vl) > R.AHEAD_DOT then
                        ahead = true; break
                    end
                end
            end
        end
        if ahead then
            R.lastReplan = now()
            want, why, chain = "flee", (want == "flee" and why or "blocked_ahead"), true
        elseif nearEnd and want == "flee" then
            chain = true
        elseif nearEnd and not want and t.seen > 0 and t.dmin <= R.CHASE_NEAR and R.chaseLegs < R.CHASE_LEGS
            and not R.holding(p) then
            want, why, chain = "flee", "still_in_sight", true
            R.chaseLegs = R.chaseLegs + 1
        end
    end
    -- 3-hour run 2 (20261130_233824_s1): bitten, then two long flees with NO
    -- zombie near (11.7, 14.9 tiles) took him 69 -> 43 -> 8 -> dead: the horde
    -- hold and the keep-going legs never left T0 idle for the bandage. Bleeding
    -- under BLEED_URGENT_HP with none within BLEED_GAP: bandage first.
    -- (and death 4: keep-going legs at 82 and 53 health lost 28.5 and 29.7 each,
    -- none within 13 -- running makes a bite bleed faster: a keep-going leg
    -- waits for the bandage at ANY health)
    local heavy = false
    if t.dmin > 2 then
        for _, h in ipairs(R.hpHist) do
            if now() - h.t <= R.HEAVY_BLEED_MS and h.hp - hp >= R.HEAVY_BLEED_HP then heavy = true; break end
        end
    end
    local gap = heavy and R.BLEED_GAP_HEAVY or R.BLEED_GAP
    if hp < R.BLEED_URGENT_HP and gap > R.BLEED_GAP_URGENT and bleeding(p)
        and ZBB.Ops.findCarried(p, nil, function(x) return x:isCanBandage() end) then
        gap = R.BLEED_GAP_URGENT
    end
    if want == "flee" and ((why == "horde" and (hp < R.BLEED_URGENT_HP or heavy)) or why == "still_in_sight")
        and t.dmin > gap and bleeding(p) then
        want, why = nil, nil
    end
    if not want and t.near >= R.CROWD_FAR and hp < 50 then
        want, why = "flee", "crowd_approaching"
    end
    -- 2a. SLIP OUT the far side straight after sheltering (see SLIP_RADIUS)
    if not want and R.shelterAt and not R.slipped and R.shelteredAt and now() - R.shelteredAt < R.SHELTER_HOLD_MS
        and not (c and not TERMINAL[c.r.status]) and not R.swinging(p) then
        local here = p:getCurrentSquare()
        if here and here:getRoom() ~= nil then
            local dsq = R.exitDoor(p)
            R.slipped = true                  -- one try per shelter
            if dsq then
                ZBB.Cmd.preemptAgent(p, "reflex:slip_out")
                return start(p, "slip_out", { op = "shelter", leave = true, x = dsq:getX(), y = dsq:getY(),
                    z = dsq:getZ() }, "after_shelter") and "slip_out" or nil
            end
        end
    end
    -- 2b. a zombie behind a closed door next to Tom, nothing reachable. Live
    -- (user): Tom stood at the door swinging at the air, starving and
    -- dehydrating. Either open it and fight, or leave.
    if not want and t.close == 0 and t.blockedClose > 0 and t.door then
        local dsq = t.door:getSquare()
        local ddx, ddy = p:getX() - (dsq and dsq:getX() + 0.5 or 0), p:getY() - (dsq and dsq:getY() + 0.5 or 0)
        if dsq and math.sqrt(ddx * ddx + ddy * ddy) <= R.DOOR_NEAR then
            -- live (Rosewood sprint): a shelter shut the door on the horde and the
            -- very next eval breached it to fight the first one -- the horde poured in
            local sheltered = R.shelteredAt ~= nil and now() - R.shelteredAt < R.SHELTER_HOLD_MS
            local fightable = hp >= R.BREACH_HEALTH and t.standNear == 0 and not sheltered
                and t.blockedClose <= (armed(p) and 2 or 1)
                and not (t.door.isLocked and t.door:isLocked())
                and not (t.door.isBarricaded and t.door:isBarricaded())
            if fightable and cooled("breach") then
                want, why, args = "breach", "zombie_behind_door",
                    { op = "open_door", x = dsq:getX(), y = dsq:getY(), z = dsq:getZ() }
            elseif not fightable and cooled("avoid_door") then
                R.lastTry.avoid_door = now()
                -- user: never turn Tom's back on them, even unreachable: back away facing
                if t.blockedZ then
                    local x, y, zz = R.stepAround(p, t.blockedZ, "back", R.BACK_DIST)
                    if x then
                        ZBB.Cmd.preemptAgent(p, "reflex:back_off")
                        R.pendingBack, R.backLeft = t.blockedZ:getOnlineID(), R.BACK_STEPS - 1
                        return start(p, "back_off", { op = "step_to", x = x, y = y, z = zz,
                            face = t.blockedZ:getOnlineID() }, "zombie_at_door") and "back_off" or nil
                    end
                end
                want, why = "flee", "zombie_at_door"
            end
        end
    end
    -- crowd-death loop c11 (3-hour run 20261202_113222_s1): the bite-wait timer
    -- was cleared only when a reflex WANTED something as the reaction ended; a
    -- reaction that ended with nothing wanted left it set (waits of 47-337 s
    -- logged), and the next bite then got no wait at all -- the flee queued in
    -- the reaction died on its first tick (12 flees stopped by a bite).
    if R.hitSince and not R.hitReacting(p) then
        if now() - R.hitSince >= 500 then
            ZBB.State.event("reflex", { act = "hit_wait", wait_ms = now() - R.hitSince, surr = surr,
                contact = t.contact })
        end
        R.hitSince = nil
    end
    -- KILL FOCUS: no flee but the horde one -- fight instead (see KILL_FOCUS)
    if R.KILL_FOCUS and want == "flee" and why ~= "horde" then
        local was = why
        chain = false
        -- the STANDING one first (k1, the one death: two standing ones bit him
        -- 75 -> 0 while he stomped a downed third, 12 stomps for no damage)
        if t.target then
            local tid = t.target:getOnlineID()
            R.targetId = tid
            if armed(p) then want, why, args = "attack", "focus_" .. was, { op = "attack", target = tid }
            else want, why, args = "shove", "focus_" .. was, { op = "shove" } end
        elseif t.prone then
            local pid = t.prone:getOnlineID()
            want, why, args = "stomp", "focus_" .. was,
                { op = "stomp", target = pid, aim = R.stompAim[pid] and R.stompAim[pid].aim or 0, side = R.STOMP_SIDE or nil, waist = ((R.KILL_FOCUS or R.KILL_TECH) and R.STOMP_WAIST) or nil }
        else
            want, why, args = nil, nil, nil
        end
    end
    local plainTarget = nil
    if want and R.refusedUntil[want] and now() < R.refusedUntil[want] then
        -- refused a moment ago: a T0 bug, not a reason to spin; try the plain op
        -- c13 (3-hour run 20261202_203539_s1): the plain stomp then had NO target,
        -- so the stomp caps never counted it -- 611 stomps in 10 min at endurance
        -- 4, every one refused "out_of_bounds:target" then landing on the ground.
        -- The caps keep the target the reflex meant.
        plainTarget = args and args.target
        if want == "attack" or want == "stomp" then args = { op = want, aim = args and args.aim } else want = nil end
    end
    -- LOOK BACK (HORDE TACTIC look): nothing wanted, horde mode just ended
    if R.lookUntil then
        local fit = armed(p) and hp >= R.PICK_HP and moodle(p, "ENDURANCE") < R.PICK_ENDUR and not bleeding(p)
        local out = nil
        if want then out = "reflex"
        elseif now() >= R.lookUntil then out = "timeout"
        elseif not fit then out = "unfit"
        elseif t.seen > 0 and t.dmin <= R.LOOK_CAME then out = "came" end
        if out then
            R.lookUntil, R.looking = nil, false
            ZBB.State.event("reflex_end", { act = "look", outcome = out, dmin = t.seen > 0 and math.floor(t.dmin * 10 + 0.5) / 10 or nil })
        elseif not (c and not TERMINAL[c.r.status]) and not R.swinging(p) then
            -- stand still facing the pack; R.emergency() holds the agent's commands meanwhile
            if not R.looking then
                R.looking = true
                ZBB.Cmd.preemptAgent(p, "reflex:look")
                pcall(function() ISTimedActionQueue.clear(p) end)
            end
            pcall(function() p:faceLocation(R.lookAt.x, R.lookAt.y) end)
            return "look"
        end
    end
    if want then
        -- already doing exactly this emergency: let it finish
        if c and c.kind == want and not TERMINAL[c.r.status] and not chain then return nil end
        -- heading for a door to shut behind him: nothing cuts that short
        if c and (c.kind == "shelter" or c.kind == "slip_out") and not TERMINAL[c.r.status] then return nil end
        -- fleeing beats fighting; fighting does not interrupt a flee
        -- nor a step that is under way (sidestep, back off, dodge, line up)
        if c and R.FOOTWORK[c.kind] and want ~= "flee" and not TERMINAL[c.r.status] then return nil end
        if c and c.kind == "flee" and want ~= "flee" and not TERMINAL[c.r.status] then return nil end
        -- a flee queued mid-swing dies on its first tick: let the swing finish
        if want == "flee" and R.swinging(p) then return nil end
        -- anything queued during a bite reaction dies too
        -- (capped: a reaction flag stuck for HIT_WAIT_MAX_MS must not freeze T0)
        if R.hitReacting(p) then
            R.hitSince = R.hitSince or now()
            if now() - R.hitSince < R.HIT_WAIT_MAX_MS then return nil end
        end
        if c and not TERMINAL[c.r.status] then c.r.status, c.r.reason = "aborted", "reflex_escalated" end
        ZBB.Cmd.preemptAgent(p, "reflex:" .. want)
        local latency = nil
        if R.closeSince and not R.latencyReported then
            latency = (now() - R.closeSince) + R.PERIOD_MS     -- worst case incl. detection lag
            R.latencyReported = true
        end
        if want == "line_up" then
            R.lastTry.line_up = now()
            local a, b = t.standList[1], t.standList[2]
            local x, y, zz = R.lineUpTarget(p, a, b)
            if x then
                local nearest = (p:DistTo(a) <= p:DistTo(b)) and a or b
                return start(p, "line_up", { op = "step_to", x = x, y = y, z = zz, face = nearest:getOnlineID() },
                    why, latency) and "line_up" or nil
            end
            want, why = "flee", "flanked"
        end
        -- sprint v3: sheltered (door shut behind him), and 0.2 s later the horde
        -- flee ran him back OUT of the house -- horde mode is decided before
        -- the slip-out. Just after a shelter, indoors: leave by another door
        -- (slip out), or with none safe, stay put unless one is within reach.
        local here = p:getCurrentSquare()
        if want == "flee" and why == "horde" and R.shelteredAt and now() - R.shelteredAt < R.SHELTER_HOLD_MS
            and here and here:getRoom() ~= nil and t.close == 0 then
            local esq = (not R.slipped) and R.exitDoor(p) or nil
            R.slipped = true
            if esq then
                return start(p, "slip_out", { op = "shelter", leave = true, x = esq:getX(), y = esq:getY(),
                    z = esq:getZ() }, "after_shelter", latency) and "slip_out" or nil
            end
            return nil
        end
        -- c11 s2 (20261204_185443_s2): armed and fit, the horde flee (now at 4)
        -- took a door (shelter), slipped out another, sheltered again -- 4 cycles
        -- in 30 s while a pack of 6 closed from 7 to 0.4 tiles. Fit and armed he
        -- runs in the open so they string out (PICK OFF); shelter is for unarmed,
        -- hurt or tired.
        local fitArmed = not R.KILL_FOCUS and armed(p) and hp >= R.PICK_HP
            and moodle(p, "ENDURANCE") < R.PICK_ENDUR
        if want == "flee" and why == "horde" and not fitArmed then
            local dsq = R.shelterDoor(p, t)
            if dsq then
                R.swingFails = 0
                return start(p, "shelter", { op = "shelter", x = dsq:getX(), y = dsq:getY(), z = dsq:getZ() },
                    why, latency) and "shelter" or nil
            end
        end
        if want == "flee" then
            -- sprint v5 (20261130_204006_s1): 'crowd_approaching' (4+ within 6,
            -- hurt) fled in 5-tile hops, four in a row, the group 3-5 tiles behind
            -- each time, until a horde formed and the drag-down took him. A
            -- crowd is broken off like a horde: the long route, scored against all.
            if why == "crowd" or why == "crowd_approaching" or why == "still_in_sight" or why == "two_on_him"
                or why == "blocked_ahead" or why == "pair_close" then
                t.hordeFlee = true
            end
            local x, y, z = R.fleeTarget(p, t)
            if not x then
                -- nowhere to run: fight instead
                want = armed(p) and "attack" or "shove"
                return start(p, want, { op = want }, "cornered", latency) and want or nil
            end
            local en = moodle(p, "ENDURANCE")
            -- c11 (drag-down 4 of 20261202_113222_s1): indoors after a shelter, 4
            -- within 6 broke in, none with a clear line (horde 0) -> a jog at
            -- endurance 2, stopped by a bite after 1.5 tiles. A crowd counts
            -- every one near, seen or not.
            local op = ((en < R.SPRINT_TIRED and t.dmin < R.SPRINT_NEAR)
                        or (t.hordeFlee and math.max(t.horde, t.near) >= 2 and en < R.HORDE_SPRINT_MAX_ENDUR
                            and t.dmin < R.HORDE_SPRINT_NEAR)
                        or (bleeding(p) and en < R.BURST_MAX_ENDUR and t.dmin < R.BLEED_GAP)) and "sprint_to" or "run_to"
            -- WALK, NOT JOG, WHEN THEY ARE FAR (crowd c13 s1, 20261204_195058_s1: 24
            -- jogs at endurance 2, many from one zombie 12 off; moodle 2 for half
            -- the life, so pick-off and rest never came). Nearest FLEE_WALK_D+ off
            -- and not bleeding: walk -- a shambler does not gain on a walk.
            if op == "run_to" and t.dmin >= R.FLEE_WALK_D and not bleeding(p) then op = "walk_to" end
            -- PAIR CLOSE JOGS (crowd c14, 20261204_201844: all 23 pair_close flees
            -- sprinted, endurance moodle 2 for ~40 % of the time, and every blow at
            -- moodle 2 is x0.2 -- 18 swings a kill against 4.4 in c12). It strings
            -- the pair out, it is not an escape: jog unless one is within PAIR_SPRINT_D.
            if why == "pair_close" and op == "sprint_to" and t.dmin >= R.PAIR_SPRINT_D and not bleeding(p) then
                op = "run_to"
            end
            R.swingFails = 0
            if why == "health_draining" then R.hpHist = {} end    -- one flee per drain, not one per eval
            return start(p, "flee", { op = op, x = x, y = y, z = z }, why, latency) and "flee" or nil
        end
        local okS = start(p, want, args or { op = want }, why, latency)
        if okS and (want == "attack" or want == "shove") and R.current then
            R.current.target = R.current.target or R.targetId
        end
        if okS and want == "stomp" and R.current then R.current.target = R.current.target or plainTarget end
        return okS and want or nil
    end

    -- 2c. BLEEDING BADLY: bandage at the first gap, over the agent. Live (loop
    -- check 4): armed, 4 bandages carried, bled ~1.3 health/s for a minute
    -- while fleeing -- housekeeping needed 12 clear tiles AND an idle agent.
    if not c and bleeding(p) and ((hp < R.BLEED_URGENT_HP and t.dmin > R.BANDAGE_SAFE_URGENT) or t.dmin > gap)
        and cooled("bandage") and ZBB.Ops.findCarried(p, nil, function(x) return x:isCanBandage() end) then
        ZBB.Cmd.preemptAgent(p, "reflex:bandage")
        return start(p, "bandage", { op = "bandage" }, "bleeding_badly") and "bandage" or nil
    end
    -- ...NO BANDAGE, cloth carried: rip it at the same gap (unarmed sprint u4:
    -- two fresh respawns with no bandages took a shirt off to rip, the flee
    -- cut heal_self short before the rip, and both bled out over 2-3 min
    -- with the shirt in the bag). The bandage rule above takes the rag next.
    if not c and bleeding(p) and ripGapOk
        and cooled("rip") and not ZBB.Ops.findCarried(p, nil, function(x) return x:isCanBandage() end)
        and ZBB.Ops.findCarried(p, nil, ZBB.Ops.ragSource) then
        ZBB.Cmd.preemptAgent(p, "reflex:rip")
        return start(p, "rip", { op = "rip" }, "bleeding_no_bandage") and "rip" or nil
    end
    -- ...NOTHING carried to bandage or rip: take a worn cotton layer off at the
    -- same gap (sprints s4, s6: two bleed-outs, 0 bandages, 0 rags, a bite
    -- bleeding 3.5 min through flee legs while the agent's strip-and-rip lost
    -- to thirst and the flee). The rip rule above takes it next.
    if not c and bleeding(p) and ripGapOk
        and cooled("strip") and not ZBB.Ops.findCarried(p, nil, function(x) return x:isCanBandage() end)
        and not ZBB.Ops.findCarried(p, nil, ZBB.Ops.ragSource) and ZBB.Ops.wornRagSource(p) then
        ZBB.Cmd.preemptAgent(p, "reflex:strip")
        return start(p, "strip", { op = "strip" }, "bleeding_nothing_carried") and "strip" or nil
    end

    -- REGRAB (#59, tactic grab): the dropped weapon, once none is close. Gone
    -- from the floor (the agent took it, or someone did) -> forgotten.
    if R.REGRAB_TACTIC == "grab" and not c and R.dropped and not armed(p) and t.dmin > R.REGRAB_SAFE
        and cooled("regrab") then
        local d = R.dropped
        if not ZBB.Ops.findFloorItem(d.x, d.y, d.z, function(x) return x:getID() == d.id end, 1) then
            R.dropped = nil
        elseif math.sqrt((d.x + 0.5 - p:getX()) ^ 2 + (d.y + 0.5 - p:getY()) ^ 2) <= R.REGRAB_R then
            ZBB.Cmd.preemptAgent(p, "reflex:regrab")
            return start(p, "regrab", { op = "take_floor", x = d.x, y = d.y, z = d.z, item = d.item, id = d.id },
                "dropped") and "regrab" or nil
        end
    end
    -- 3-5. housekeeping: never while something is near, never over the agent
    if c or t.near > 0 or not agentIdle(p) then return nil end
    if bleeding(p) and t.dmin > R.BANDAGE_SAFE and cooled("bandage") and ZBB.Ops.findCarried(p, nil, function(x) return x:isCanBandage() end) then
        return start(p, "bandage", { op = "bandage" }, "bleeding") and "bandage" or nil
    end
    local function stat(name)
        local ok, v = pcall(function() return p:getStats():get(CharacterStat[name]) end)
        return ok and v or 0
    end
    local thirsty = moodle(p, "THIRST") >= 1 or (R.TEST_THIRST ~= nil and stat("THIRST") >= R.TEST_THIRST)
    local hungry = moodle(p, "HUNGRY") >= 1 or (R.TEST_HUNGER ~= nil and stat("HUNGER") >= R.TEST_HUNGER)
    if thirsty and cooled("drink") then
        if ZBB.Ops.findCarried(p, nil, function(x) return ZBB.Ops.waterIn(x) > 0 end) then
            return start(p, "drink", { op = "drink" }, "thirsty") and "drink" or nil
        end
    end
    if hungry and cooled("eat") then
        -- safe food only (no rotten, raw meat or poison); bugs last
        local food = ZBB.Ops.findCarried(p, nil, function(x) return ZBB.Ops.safeFood(x) and not ZBB.Ops.grimFood(x) end)
            or ZBB.Ops.findCarried(p, nil, ZBB.Ops.safeFood)
        if food then
            local okS = start(p, "eat", { op = "eat", item = food:getFullType() }, "hungry")
            if okS and ZBB.State.events[#ZBB.State.events] then ZBB.State.events[#ZBB.State.events].item = food:getFullType() end
            return okS and "eat" or nil
        end
    end
    if not armed(p) and cooled("equip") then
        -- a real weapon (not a spoon); any HandWeapon only if that is all there is
        local w = ZBB.Ops.findCarried(p, nil, function(x) return ZBB.Ops.realWeapon(x) end)
            or ZBB.Ops.findCarried(p, nil, function(x) return instanceof(x, "HandWeapon") end)
        if w then return start(p, "equip", { op = "equip", item = w:getFullType() }, "unarmed") and "equip" or nil end
    end
    return nil
end

--- Called every tick by ZBB_Main; evaluates at PERIOD_MS.
function R.tick(p)
    local t = now()
    if t < R.nextEval then return end
    R.nextEval = t + R.PERIOD_MS
    local ok, err = pcall(R.eval, p)
    if not ok then
        R.errors = (R.errors or 0) + 1
        if R.errors <= 3 then print("ZBB ERROR: reflex: " .. tostring(err)) end
    end
end

function R.summary()
    local c = R.current
    local parts = {}
    for k, v in pairs(R.counts) do table.insert(parts, k .. "=" .. v) end
    table.sort(parts)
    return (c and not TERMINAL[c.r.status]) and c.kind or "idle", table.concat(parts, ","), R.lastLatency
end
