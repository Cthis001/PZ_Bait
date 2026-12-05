"""
Live probe for the melee ops only (attack, shove), several trials each.

    python tools/run_session.py --minutes 8 --bridge --clear-zombies 60 --during tools/combat_probe.py

Reuses ops_probe's helpers (state reads, relay, retries). Each trial spawns
ONE zombie with the relay's `createhorde 1`, waits for it to come within
engage range, then issues the op. Verdict per trial = the bridge's ack; the
shove failure reason carries the gate flags (authMelee / h2h / h2hAuth), so a
refusal says which check said no.
"""
from __future__ import annotations

import ops_probe as P

TRIALS = 3


def zombie_within(r):
    s = P.st()
    return s and any(z["dist"] <= r for z in s["vision"]["zombies"])


def armed():
    if not P.inv_count(P.st(), "Base.BaseballBat"):
        P.give("Base.BaseballBat")
    if P.st()["self"]["equipped"]["primary"] != "Base.BaseballBat":
        P.do([{"op": "equip", "item": "Base.BaseballBat", "slot": "primary"}])


def trial(op, n, bare=False):
    P.alive_and_calm(90)
    if bare:
        P.do([{"op": "unequip", "slot": "both"}])
    else:
        armed()
    P.server(f"createhorde 1 {P.USER}")
    near = P.wait_until(lambda s: any(z["dist"] <= 3.5 for z in s["vision"]["zombies"]), 20)
    if not near:
        # a freshly spawned zombie often has not noticed Tom (live: 2 of 3
        # attack trials timed out). Walk up to the nearest one instead.
        s = P.st()
        z = s["vision"].get("nearest_zombie")      # any distance, not just the 21x21 window
        if z and z["dist"] < 40:
            dx = 1 if z["x"] < s["self"]["x"] else -1
            P.do([{"op": "walk_to", "x": int(z["x"]) + dx, "y": int(z["y"]), "z": int(s["self"]["z"])}],
                 timeout=40, tries=1)
        near = P.wait_until(lambda s: any(z["dist"] <= 3.5 for z in s["vision"]["zombies"]), 25)
    if not near:
        P.rec(f"{op}#{n}", "SKIP", "no zombie within 3.5 tiles even after walking toward one")
        return
    a, why = P.status(P.do([{"op": op}], timeout=15, tries=1))
    ok = a == "completed" and (op != "attack" or bare or not why.startswith("no_weapon"))
    label = f"{op}{'(bare)' if bare else ''}#{n}"
    P.rec(label, "PASS" if ok else "FAIL", f"{a} {why}")


def main():
    if not P.B.wait_fresh_state(timeout=30):
        P.rec("setup", "FAIL", "no fresh state.json")
        return
    for n in range(1, TRIALS + 1):
        trial("attack", n)
        trial("shove", n)
    trial("attack", 1, bare=True)


if __name__ == "__main__":
    P.run(main)
