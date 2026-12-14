"""
ZOMBIE agent runtime (PLAN 3.1 + 3.3 + 3.4): the LLM-free baseline.

    python agent/runtime.py <run_dir> [--weights agent/weights.json] [--minutes N]

or under the session supervisor:

    python tools/run_session.py --minutes 30 --bridge --reflex --clear-zombies 60 --during agent/runtime.py

Loop (one process, no threads):
  every 0.25 s  read state.json, update the world model
  every 1.0 s   features -> utility scores -> goal (with hysteresis)
  every 0.5 s   advance the goal's routine: send its next command, collect acks

The T0 reflex layer inside the game handles anything with a deadline under a
second. When it is fighting or fleeing the bridge rejects commands
"reflex_active:*"; the executor just waits and resends -- the routine never
sees it.

Logs one JSON object per line to <run_dir>/agent.jsonl: goal changes with
all 9 scores, every command and its result, a summary every 10 s. Stops on
<run_dir>/agent_stop, on a stale state (> STALE_STOP_S), or after --minutes.
A state stale for > STALE_WAIT_S pauses it (a server restart, a rejoin).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import bridge_io as B          # noqa: E402
import routines as R           # noqa: E402
import utility as U            # noqa: E402
from world import World        # noqa: E402

TERMINAL = {"completed", "failed", "rejected", "aborted", "not_implemented"}
CMD_TIMEOUT_S = 90
REFLEX_RETRY_S = 1.0


class Bridge:
    """The real file bridge (bridge_io). Tests substitute a fake."""
    def read_state(self):
        return B.read_state()

    def send(self, actions, mode="enqueue"):
        return B.send(actions, mode=mode, ttl_ms=30000)

    def results(self, seq):
        return B.results_for(B.read_ack(), seq)


# Scenario #8 (live 20261211_030720_s1): the server restarted, the client was
# back 65 s after it, but the agent had quit at 60 s stale. Wait instead: no
# decisions and no summaries while the state is old, stop only after 10 min.
STALE_WAIT_S = 60
STALE_STOP_S = 600


class Executor:
    """Runs one routine generator against the bridge."""
    def __init__(self, bridge, log):
        self.bridge, self.log = bridge, log
        self.gen = None
        self.goal = None
        self.pending = None          # (seq, actions, sent_at)
        self.retry_at = 0.0
        self.done = True
        self.result = None
        self.cmds = 0

    def start(self, goal, gen):
        if self.pending:
            # abort only what is still IN FLIGHT: a satisfied need (thirst
            # dropped as the drink finished) switches goals before its ack is
            # read, and aborting a finished command is noise
            res = self.bridge.results(self.pending[0])
            if res is None or not all(r.get("status") in TERMINAL for r in res):
                self.bridge.send([], mode="abort")
                self.log("abort", goal=self.goal, reason="goal_change")
        self.goal, self.gen, self.pending, self.done, self.result = goal, gen, None, False, None
        self._advance(None)

    def _advance(self, res):
        try:
            actions = self.gen.send(res) if res is not None else next(self.gen)
        except StopIteration as stop:
            self.done, self.result, self.pending = True, bool(stop.value), None
            self.log("routine_end", goal=self.goal, ok=self.result)
            return
        self._send(actions)

    def _send(self, actions):
        try:
            seq = self.bridge.send(actions)
        except OSError as e:
            # a failed write must not leave the routine with nothing in
            # flight (it would wait forever): resend like a reflex rejection
            self.pending = (None, actions, time.time())
            self.retry_at = time.time() + REFLEX_RETRY_S
            self.log("send_error", goal=self.goal, err=repr(e)[:200])
            return
        self.pending = (seq, actions, time.time())
        self.cmds += 1
        self.log("cmd", goal=self.goal, seq=seq, actions=actions)

    def tick(self):
        if self.done or not self.pending:
            return
        seq, actions, sent = self.pending
        if self.retry_at and time.time() < self.retry_at:
            return
        if self.retry_at:
            self.retry_at = 0.0
            self._send(actions)
            return
        res = self.bridge.results(seq)
        if res is None or not all(r.get("status") in TERMINAL for r in res):
            if time.time() - sent > CMD_TIMEOUT_S:
                self.log("cmd_timeout", goal=self.goal, seq=seq)
                # abort what hangs in the game first: live (no-clear check 1)
                # one hung search left every later command queued behind it --
                # 3 timeouts in a row, 5 minutes stuck at full health
                try:
                    self.bridge.send([], mode="abort")
                except OSError:
                    pass
                self._advance([{"status": "failed", "reason": "agent_timeout"}])
            return
        r0 = res[0]
        self.log("ack", goal=self.goal, seq=seq, status=r0.get("status"), reason=r0.get("reason"))
        if r0.get("status") == "rejected" and (r0.get("reason") or "").startswith("reflex_active"):
            self.retry_at = time.time() + REFLEX_RETRY_S      # T0 has the wheel; resend after it
            return
        self._advance(res)


class Agent:
    def __init__(self, bridge, run_dir, weights, log_path=None):
        self.bridge = bridge
        self.world = World(os.path.join(run_dir, "world.json") if run_dir else None)
        self.sel = U.Selector(weights)
        self.log_f = open(log_path, "a", encoding="utf-8") if log_path else None
        self.ctx = R.Ctx(self.world)
        self.ctx.log = self.log
        self.ex = Executor(bridge, self.log)
        self.goal_minutes = {}
        self.switches = 0
        self.last_state_seq = 0
        # backoff after a routine FAILS: live run 1 restarted a failing explore
        # every second (54 commands/min); PLAN 3.8 caps APM at 60
        self.fail_streak = {}
        self.next_start = 0.0
        self.last_state_t = time.time()
        # TEST (user 2026-12-01, "test unarmed live"): for the first N minutes
        # drop every weapon Tom carries, so the unarmed fixes (shove limit,
        # weapon first, stamina logging) meet real fights. 0 = off.
        self.unarmed_s = float(os.environ.get("ZB_TEST_UNARMED_MIN", "0") or 0) * 60
        self.t_start = time.time()
        self.last_disarm = 0.0

    def log(self, kind, **kw):
        if self.log_f:
            kw.update(t=round(time.time(), 2), kind=kind)
            self.log_f.write(json.dumps(kw, default=str) + "\n")
            self.log_f.flush()

    def observe(self):
        st = self.bridge.read_state()
        if st and st.get("seq") != self.last_state_seq:
            # the first document read may be a LEFTOVER from the last run (live:
            # the agent started on the click-to-start screen, saw the old file
            # unchanged for 60 s and quit before Tom spawned); live = changed
            if self.last_state_seq:
                self.live = True
            self.last_state_seq, self.last_state_t = st["seq"], time.time()
            self.ctx.state = st
            self.world.observe(st)
            # T0's decisions, so a run can be audited without a probe
            for e in st.get("events", []):
                if e.get("t") in ("reflex", "reflex_end", "fence_hop", "route", "weapon_dropped", "drop_test"):
                    key = json.dumps(e, sort_keys=True)
                    seen = getattr(self, "_seen_ev", None)
                    if seen is None:
                        seen = self._seen_ev = {}
                    if key in seen:
                        continue
                    seen[key] = 1
                    if len(seen) > 500:
                        seen.clear()
                    self.log(e["t"], **{k: v for k, v in e.items() if k != "t"})
        return self.ctx.state

    def decide(self):
        st = self.ctx.state
        if not st or st["self"].get("dead") or not getattr(self, "live", False):
            return                      # never act on a leftover document
        f = U.features(st, self.world)
        before = self.sel.current
        if self.ex.done and self.ex.goal:
            g = self.ex.goal
            if self.ex.result:
                self.fail_streak[g] = 0
            elif not getattr(self.ex, "_counted", False):
                self.fail_streak[g] = self.fail_streak.get(g, 0) + 1
                self.next_start = time.time() + min(30.0, 3.0 * 2 ** (self.fail_streak[g] - 1))
            self.ex._counted = True
            if time.time() < self.next_start and self.sel.current == g:
                # same goal would just fail again: wait, unless something more urgent wins
                s = self.sel.scores(f)
                if max(s, key=s.get) == g:
                    return
        goal, scores = self.sel.choose(f, self.ex.done)
        if goal != before or self.ex.done:
            if goal != before:
                self.switches += 1
                self.log("goal", goal=goal, prev=before, scores={k: round(v, 3) for k, v in scores.items()},
                         features={k: (round(v, 3) if isinstance(v, float) else v) for k, v in f.items()})
            self.ex.start(goal, R.ROUTINES[goal](self.ctx))
            self.ex._counted = False

    def test_disarm(self, now):
        st = self.ctx.state
        if (not self.unarmed_s or now - self.t_start > self.unarmed_s or not st
                or st["self"].get("dead") or not getattr(self, "live", False) or now - self.last_disarm < 15):
            return
        f = U.features(st, self.world)
        if not f.get("armed"):
            return
        self.last_disarm = now
        # transfer->floor uses vanilla dropItem, which unequips a HELD item and
        # drops it in one action (live: unequip + drop_items lost the race to
        # the reflex re-arming Tom, and drop_items skips equipped items)
        types = {i["id"] for i in st.get("inventory", []) if i.get("weapon") or i.get("makeshift")}
        held = (st["self"].get("equipped") or {}).get("primary")
        if held:
            types.add(held)
        acts = [{"op": "transfer", "item": t, "count": 10, "dest": "floor"} for t in sorted(types)][:6]
        if not acts:
            return
        try:
            seq = self.bridge.send(acts)
            self.log("test_disarm", seq=seq, holding=(st["self"].get("equipped") or {}).get("primary"))
            # the bridge holds ONE command: this replaced whatever the routine had
            # in flight (u1: a search hung to the 90 s timeout) -- resend it after
            if self.ex.pending:
                self.ex.retry_at = now + 4.0
        except OSError as e:
            self.log("send_error", goal="test_disarm", err=repr(e)[:200])

    def run(self, minutes=None, stop_file=None):
        t0 = last_decide = last_tick = last_sum = last_save = time.time()
        while True:
            now = time.time()
            if minutes and now - t0 > minutes * 60:
                self.log("stop", why="minutes"); break
            if stop_file and os.path.exists(stop_file):
                self.log("stop", why="stop_file"); break
            self.observe()
            if not getattr(self, "live", False) and now - t0 > 1200:
                self.log("stop", why="state_never_live"); break
            stale = now - self.last_state_t if self.ctx.state and getattr(self, "live", False) else 0
            if stale > STALE_STOP_S:
                self.log("stop", why="state_stale"); break
            if stale > STALE_WAIT_S:
                if not getattr(self, "paused", None):
                    self.paused = now
                    self.log("state_stale_wait", stale_s=round(stale))
                time.sleep(0.5)
                continue
            if getattr(self, "paused", None):
                # back: what was in flight went to the old game -- start afresh
                self.log("state_back", after_s=round(now - self.paused))
                self.paused = None
                self.ex.done, self.ex.pending, self.ex.gen, self.ex.goal = True, None, None, None
            # one bad tick must not end a 3-hour run (soak 1 died on a
            # transient file error at 84 min and Tom ran unattended after)
            try:
                if now - last_decide >= 1.0:
                    last_decide = now
                    self.decide()
                    self.test_disarm(now)
                    if self.sel.current:
                        self.goal_minutes[self.sel.current] = self.goal_minutes.get(self.sel.current, 0) + 1 / 60
                if now - last_tick >= 0.5:
                    last_tick = now
                    self.ex.tick()
                self.errors = 0
            except Exception as e:          # noqa: BLE001
                self.errors = getattr(self, "errors", 0) + 1
                self.log("error", err=repr(e)[:300], streak=self.errors)
                if self.errors >= 50:
                    raise
                time.sleep(0.5)
            if now - last_sum >= 10 and self.ctx.state:
                last_sum = now
                m = self.ctx.state["self"]
                self.log("summary", goal=self.sel.current, hp=m["health"], dead=m["dead"],
                         age_h=(self.ctx.state.get("world") or {}).get("age_h"),
                         hour=(self.ctx.state.get("world") or {}).get("hour"),
                         zmap=len(self.ctx.world.zombies),          # Issue 4: zombies remembered
                         stats={k: round(v, 3) for k, v in m.get("stats", {}).items() if k in ("hunger", "thirst", "sickness", "food_sickness",
                                                                        "poison", "zombie_infection")},
                         # wounds, compact: a bleed-out despite bandaging (horde15_town 3) had no trail
                         wounds=[{k: v for k, v in b.items() if v not in (False, None, 0, 0.0)}
                                 for b in m.get("body", []) if any(b.get(k) for k in (
                                     "bleeding", "open", "bandaged", "deep_wound", "bitten", "scratched", "bandage_dirty",
                                     "burnt", "glass", "cut", "infected_wound", "fracture"))
                                 or b.get("hp", 100) < 100],
                         pressure=round(getattr(self.sel, "_p", 0.0) or 0.0, 2),
                         # where he is: back-and-forth shows as path length >> net
                         # displacement (user, 2026-12-01: "he moves back and forth a lot")
                         x=round(m.get("x", 0.0), 1), y=round(m.get("y", 0.0), 1),
                         # time-to-first-weapon per life, and stamina (unarmed drain)
                         holding=(m.get("equipped") or {}).get("primary"),
                         endur=(m.get("moodles") or {}).get("ENDURANCE", 0),
                         intents={k: (v["x"], v["y"]) for k, v in self.world.intents.items()},
                         cmds=self.ex.cmds, switches=self.switches,
                         known_containers=len(self.world.containers),
                         searched=sum(1 for c in self.world.containers.values() if c.get("searched")),
                         goal_minutes={k: round(v, 2) for k, v in self.goal_minutes.items()},
                         # the 6-room loot trial (#9): the house he is in, and what he carries
                         indoors=(self.ctx.state.get("world") or {}).get("indoors"),
                         building=self.ctx.state.get("vision", {}).get("building"),
                         carry={"food": sum(i["n"] for i in self.ctx.state.get("inventory", []) if i.get("food")),
                                "water": round(sum(i.get("water", 0.0) for i in self.ctx.state.get("inventory", [])), 2),
                                "weapon": any(i.get("weapon") for i in self.ctx.state.get("inventory", []))
                                or bool((m.get("equipped") or {}).get("primary"))})
            if now - last_save >= 30:
                last_save = now
                self.world.save()
            time.sleep(0.05)
        self.world.save()
        if self.ex.pending:
            try:
                self.bridge.send([], mode="abort")
            except OSError:
                pass
        self.log_run_metrics()

    def log_run_metrics(self):
        """PLAN 4.1 / SCORING_TEMPLATE obligation 1: stuck_fraction, the longest
        stuck episode and the goal-switch rate, every run, from this run's log."""
        if not self.log_f:
            return
        try:
            self.log_f.flush()
            sys.path.insert(0, os.path.join(os.path.dirname(HERE), "learning", "metrics"))
            import stuck as ST
            m = ST.compute(ST.load(self.log_f.name))
            self.log("run_metrics", **m)
            with open(os.path.join(os.path.dirname(self.log_f.name), "run_metrics.json"), "w", encoding="utf-8") as f:
                json.dump(m, f, indent=2)
        except Exception as e:          # noqa: BLE001 -- metrics must never break a run's shutdown
            self.log("error", err="run_metrics: " + repr(e)[:200])


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir", nargs="?", default=".")
    ap.add_argument("--weights", default=None)
    ap.add_argument("--minutes", type=float, default=None)
    a = ap.parse_args(argv)
    os.makedirs(a.run_dir, exist_ok=True)
    agent = Agent(Bridge(), a.run_dir, U.load_weights(a.weights), os.path.join(a.run_dir, "agent.jsonl"))
    agent.log("start", weights=agent.sel.w, heal=U.HEAL_TACTIC, switch=U.SWITCH_TACTIC)
    try:
        agent.run(a.minutes, os.path.join(a.run_dir, "agent_stop"))
    finally:
        agent.world.save()


if __name__ == "__main__":
    main()
