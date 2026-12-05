"""
PLAN task 2.7 live test: Tom survives on T0 reflexes alone.

    python tools/run_session.py --minutes 10 --bridge --reflex --clear-zombies 60 --during tools/reflex_probe.py

NO AGENT: this script never writes cmd.json. It only
  * hands Tom a kit through the server console relay (bat, food, water,
    bandages), as an admin would,
  * makes it a "moderate-zombie street": `createhorde 2` every HORDE_EVERY s,
  * watches state.json and records what the reflex layer did.

PLAN 2.7 success: survive >= 20 in-game minutes in a moderate-zombie street,
eat/drink on moodles, react to a zombie entering 3 tiles within 200 ms.
(DayLength=3: 1 in-game day = 1 real hour, so 20 in-game minutes = 50 real s;
this probe runs the whole session and reports survival per life.)
"""
from __future__ import annotations

import json
import os
import sys
import time

import ops_probe as P

HORDE_EVERY = 60
KIT = [("Base.BaseballBat", 1), ("Base.Apple", 3), ("Base.WaterBottle", 2), ("Base.Bandage", 4)]


def main():
    s = P.B.wait_fresh_state(timeout=30)
    if not s:
        P.rec("setup", "FAIL", "no fresh state.json")
        return
    if s["bridge"].get("reflex") == "off":
        P.rec("setup", "FAIL", "reflexes are OFF (run with --reflex)")
        return
    for ft, n in KIT:
        P.server(f'additem "{P.USER}" "{ft}" {n}')
    t0 = time.time()
    next_horde = t0 + 20
    seen_seq, events, deaths = 0, [], 0
    life_start_h = s["world"]["age_h"]
    lives = []
    was_dead = False
    samples = []
    while True:
        st = P.st()
        if not st:
            time.sleep(0.2)
            continue
        if st["seq"] != seen_seq:
            seen_seq = st["seq"]
            for e in st.get("events", []):
                if e["t"] in ("reflex", "died", "took_damage"):
                    e = dict(e)
                    e["age_h"] = st["world"]["age_h"]
                    events.append(e)
            dead = st["self"]["dead"]
            if dead and not was_dead:
                deaths += 1
                lives.append(round((st["world"]["age_h"] - life_start_h) * 60, 1))
            if was_dead and not dead:
                life_start_h = st["world"]["age_h"]
            was_dead = dead
            samples.append({"t": round(time.time() - t0, 1), "hp": st["self"]["health"],
                            "near": sum(1 for z in st["vision"]["zombies"] if z["dist"] <= 6),
                            "reflex": st["bridge"].get("reflex"),
                            "moodles": st["self"]["moodles"]})
        if time.time() >= next_horde and not st["self"]["dead"]:
            P.server(f"createhorde 2 {P.USER}")
            next_horde = time.time() + HORDE_EVERY
        # write the running summary every second: the supervisor ends us by TerminateProcess
        if int(time.time() * 4) % 4 == 0:
            summarize(events, deaths, lives, life_start_h, st, samples)
        time.sleep(0.05)


def summarize(events, deaths, lives, life_start_h, st, samples):
    acts = {}
    lat = []
    for e in events:
        if e["t"] == "reflex":
            acts[e["act"]] = acts.get(e["act"], 0) + 1
            if "latency_ms" in e:
                lat.append(e["latency_ms"])
    alive_min = round((st["world"]["age_h"] - life_start_h) * 60, 1) if not st["self"]["dead"] else 0
    out = {
        "deaths": deaths,
        "in_game_minutes_per_finished_life": lives,
        "current_life_in_game_minutes": alive_min,
        "reflex_actions": acts,
        "reaction_latency_ms": {"n": len(lat), "max": max(lat) if lat else None,
                                "mean": round(sum(lat) / len(lat), 1) if lat else None,
                                "over_200": sorted(x for x in lat if x > 200),
                                "all": lat},
        "slow_reactions": [e for e in events if e["t"] == "reflex" and e.get("latency_ms", 0) > 200],
        "damage_events": sum(1 for e in events if e["t"] == "took_damage"),
        "pass_survive_20_ingame_min": (alive_min >= 20) or any(l >= 20 for l in lives),
        "pass_latency_200ms": bool(lat) and max(lat) <= 200,
        "ate_or_drank": acts.get("eat", 0) + acts.get("drink", 0) > 0,
        "samples_tail": samples[-5:],
    }
    with open(os.path.join(P.RUN, "reflex_result.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    return out


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:
        print("reflex probe crashed:", repr(ex), flush=True)
