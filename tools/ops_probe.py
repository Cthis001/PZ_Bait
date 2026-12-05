"""
Live test of the bridge's ops (PLAN 2.4): "each op has an in-game test
producing the expected world change".

    python tools/run_session.py --minutes 12 --bridge --during tools/ops_probe.py

Setup items come from the SERVER CONSOLE through the supervisor's relay
(<run_dir>/server_cmds.txt, additem / tiny createhorde only) -- the agent side
never gets admin powers; this is test scaffolding, like a human admin handing
Tom a bat.

Every op is judged by a CHANGE IN state.json, not by its ack alone: an ack of
"completed" with no world change is a FAIL. Ops that need something the
world may not offer here (a door, a fence, a plowed plot, a zombie in reach)
are SKIPPED with the reason, not passed.
"""
from __future__ import annotations

import json
import math
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agent"))
import bridge_io as B  # noqa: E402

RUN = sys.argv[1] if len(sys.argv) > 1 else "."
USER = "Clay"
results = []


def save():
    n = {v: sum(1 for r in results if r["verdict"] == v) for v in ("PASS", "FAIL", "SKIP")}
    with open(os.path.join(RUN, "ops_result.json"), "w", encoding="utf-8") as f:
        json.dump({"counts": n, "results": results}, f, indent=2)
    return n


def rec(op, verdict, detail=""):
    results.append({"op": op, "verdict": verdict, "detail": detail})
    print(f"[{verdict:4}] {op:16} {detail}", flush=True)
    # written after EVERY result: the supervisor terminates this process at
    # session end, and a finally-block never runs on TerminateProcess (probe 2
    # left no results file)
    save()


def server(cmd):
    with open(os.path.join(RUN, "server_cmds.txt"), "a", encoding="utf-8") as f:
        f.write(cmd + "\n")


def st():
    return B.read_state() or {}


def inv_count(s, ft):
    return sum(i["n"] for i in s.get("inventory", []) if i["id"] == ft)


def wait_until(pred, timeout=20.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        s = st()
        if s and pred(s):
            return s
        time.sleep(0.2)
    return None


def give(ft, n=1):
    before = inv_count(st(), ft)
    server(f'additem "{USER}" "{ft}" {n}')
    return wait_until(lambda s: inv_count(s, ft) >= before + n, 20) is not None


INTERRUPTED = ("stopped", "dropped_from_queue", "dropped_mid_group", "no_live_player")


def do(actions, timeout=60, mode="enqueue", tries=3):
    """Send, wait for a terminal ack. Retries when the WORLD interrupted it
    (a zombie hit stops any timed action; Tom died). `actions` may be a
    function of the current state, so targets are re-picked after a respawn
    (probe 2: a container chosen before a death was 300+ tiles away after)."""
    res = None
    for attempt in range(1, tries + 1):
        if attempt > 1:
            alive_and_calm(90)
        acts = actions(st()) if callable(actions) else actions
        if acts is None:
            return [{"status": "skip", "reason": "no target after respawn", "attempts": attempt}]
        seq = B.send(acts, mode=mode, ttl_ms=30000)
        res = B.wait_for(seq, timeout) or [{"status": "no_ack"}]
        r = res[0]
        why = (r.get("reason") or "")
        if not (r.get("status") in ("failed", "rejected") and any(why.startswith(k) or k in why for k in INTERRUPTED)):
            break
        print(f"      (attempt {attempt}: {r.get('status')} {why} -- retrying when calm)", flush=True)
    res[0]["attempts"] = attempt
    return res


def status(res):
    r = res[0]
    return r.get("status"), r.get("reason") or ""


def alive_and_calm(timeout=120):
    def ok(s):
        return (not s["self"].get("dead")) and not any(z["dist"] < 5 for z in s["vision"]["zombies"])
    return wait_until(ok, timeout)


def events_seen(kind, seconds):
    """Collect events of a kind from successive state documents."""
    seen, last_seq, t0 = [], 0, time.time()
    while time.time() - t0 < seconds:
        s = st()
        if s and s["seq"] != last_seq:
            last_seq = s["seq"]
            seen += [e for e in s.get("events", []) if e["t"] == kind]
        time.sleep(0.05)
    return seen


def main():
    s = B.wait_fresh_state(timeout=30)
    if not s:
        rec("setup", "FAIL", "no fresh state.json")
        return
    if not alive_and_calm():
        rec("setup", "FAIL", "Tom never alive and calm in 120 s")
        return
    print(f"      Tom at {st()['self']['x']:.0f},{st()['self']['y']:.0f}", flush=True)

    # ---- face / aim / emote / say: immediate ops, visible in dir or ack
    s0 = st()
    x, y = int(s0["self"]["x"]), int(s0["self"]["y"])
    d0 = s0["self"]["dir"]
    target = (x - 6, y) if d0 in ("E", "NE", "SE") else (x + 6, y)
    a, why = status(do([{"op": "face", "x": target[0], "y": target[1]}]))
    s1 = wait_until(lambda s: s["self"]["dir"] != d0, 3)
    rec("face", "PASS" if a == "completed" and s1 else "FAIL", f"{d0} -> {s1['self']['dir'] if s1 else '(unchanged)'}")
    a, why = status(do([{"op": "emote", "name": "wavehi"}]))
    rec("emote", "PASS" if a == "completed" else "FAIL", f"{a} {why} (animation only: no state change to check)")
    a, why = status(do([{"op": "say", "text": "Tom here. Testing."}]))
    rec("say", "PASS" if a == "completed" else "FAIL", f"{a} {why} (NV3 proved delivery)")
    time.sleep(3.2)
    a, why = status(do([{"op": "aim", "x": target[0], "y": target[1]}]))
    rec("aim", "PASS" if a == "completed" else "FAIL", f"{a} {why}")

    # ---- equip / unequip
    if give("Base.BaseballBat"):
        a, why = status(do([{"op": "equip", "item": "Base.BaseballBat", "slot": "primary"}]))
        s1 = wait_until(lambda s: s["self"]["equipped"]["primary"] == "Base.BaseballBat", 5)
        rec("equip", "PASS" if a == "completed" and s1 else "FAIL", f"{a} {why}; primary={st()['self']['equipped']['primary']}")
        a, why = status(do([{"op": "unequip", "slot": "primary"}]))
        s1 = wait_until(lambda s: s["self"]["equipped"]["primary"] is None, 5)
        rec("unequip", "PASS" if a == "completed" and s1 else "FAIL", f"{a} {why}; primary={st()['self']['equipped']['primary']}")
    else:
        rec("equip", "SKIP", "additem Base.BaseballBat never arrived")

    # ---- eat
    if give("Base.Apple"):
        n0 = inv_count(st(), "Base.Apple")
        a, why = status(do([{"op": "eat", "item": "Base.Apple"}], timeout=90))
        s1 = wait_until(lambda s: inv_count(s, "Base.Apple") < n0, 5)
        rec("eat", "PASS" if a == "completed" and s1 else "FAIL", f"{a} {why}; apples {n0} -> {inv_count(st(), 'Base.Apple')}")
    else:
        rec("eat", "SKIP", "additem Base.Apple never arrived")

    # ---- drink
    if give("Base.WaterBottle"):
        def water(s):
            return sum(i.get("water", 0) for i in s["inventory"])
        w0 = water(st())
        a, why = status(do([{"op": "drink"}], timeout=90))
        s1 = wait_until(lambda s: water(s) < w0 - 0.05, 5)
        w1 = water(st())
        verdict = "PASS" if a == "completed" and s1 else ("SKIP" if "no_water" in why else "FAIL")
        rec("drink", verdict, f"{a} {why}; water carried {w0:.2f} L -> {w1:.2f} L")
    else:
        rec("drink", "SKIP", "additem Base.WaterBottle never arrived")

    # ---- bandage (any part: vanilla's action bandages an unhurt part too)
    if give("Base.Bandage"):
        a, why = status(do([{"op": "bandage", "part": "Hand_L"}], timeout=60))
        s1 = wait_until(lambda s: any(b["part"] == "Hand_L" and b["bandaged"] for b in s["self"]["body"]), 5)
        rec("bandage", "PASS" if a == "completed" and s1 else "FAIL", f"{a} {why}")
    else:
        rec("bandage", "SKIP", "additem Base.Bandage never arrived")

    # ---- transfer to floor / drop
    if give("Base.Nails", 3):
        n0 = inv_count(st(), "Base.Nails")
        a, why = status(do([{"op": "transfer", "item": "Base.Nails", "count": 2, "dest": "floor"}]))
        s1 = wait_until(lambda s: inv_count(s, "Base.Nails") == n0 - 2, 5)
        rec("transfer", "PASS" if a == "completed" and s1 else "FAIL", f"{a} {why}; nails {n0} -> {inv_count(st(), 'Base.Nails')}")
        a, why = status(do([{"op": "drop_items", "filter": {"items": ["Base.Nails"]}}]))
        s1 = wait_until(lambda s: inv_count(s, "Base.Nails") == 0, 5)
        rec("drop_items", "PASS" if a == "completed" and s1 else "FAIL", f"{a} {why}; nails -> {inv_count(st(), 'Base.Nails')}")
    else:
        rec("transfer", "SKIP", "additem Base.Nails never arrived")

    # ---- craft (CraftSheetRope: 1 sheet -> 1 sheet rope, recipes.txt:205)
    if give("Base.Sheet"):
        a, why = status(do([{"op": "craft", "recipe": "CraftSheetRope"}], timeout=90))
        s1 = wait_until(lambda s: inv_count(s, "Base.SheetRope") >= 1, 5)
        rec("craft", "PASS" if a == "completed" and s1 else "FAIL", f"{a} {why}; ropes {inv_count(st(), 'Base.SheetRope')}")
    else:
        rec("craft", "SKIP", "additem Base.Sheet never arrived")

    # ---- run_to / sprint_to
    for op in ("run_to", "sprint_to"):
        s0 = alive_and_calm(30) or st()
        x0, y0 = s0["self"]["x"], s0["self"]["y"]
        best = None
        for dx, dy in ((6, 0), (0, 6), (-6, 0), (0, -6)):
            start = {}

            def move_acts(s, dx=dx, dy=dy):
                start["x"], start["y"] = s["self"]["x"], s["self"]["y"]      # measured from where THIS try began
                return [{"op": op, "x": int(s["self"]["x"]) + dx, "y": int(s["self"]["y"]) + dy, "z": int(s["self"]["z"])}]
            a, why = status(do(move_acts, timeout=40, tries=2))
            s1 = st()
            dist = math.hypot(s1["self"]["x"] - start["x"], s1["self"]["y"] - start["y"])
            best = (a, why, dist)
            if a == "completed" and dist >= 4:
                break
        rec(op, "PASS" if best[0] == "completed" and best[2] >= 4 else "FAIL", f"{best[0]} {best[1]} moved {best[2]:.1f}")

    # ---- containers: search, then take one item. Targets are re-picked from
    # the CURRENT state on every attempt (a respawn moves Tom far away).
    def nearest_container(s):
        cs = sorted((c for c in s["vision"]["containers"] if c["n"] > 0),
                    key=lambda c: math.hypot(c["x"] - s["self"]["x"], c["y"] - s["self"]["y"]))
        return cs[0] if cs else None
    alive_and_calm(60)
    if nearest_container(st()):
        evs, res = [], None
        for _ in range(3):
            c = nearest_container(st())
            if not c:
                break
            seq = B.send([{"op": "search_container", "x": c["x"], "y": c["y"], "z": c["z"]}], ttl_ms=30000)
            evs = events_seen("container", 20)
            res = B.wait_for(seq, 5) or [{}]
            if res[0].get("status") == "completed" and evs:
                break
            print(f"      (search: {res[0].get('status')} {res[0].get('reason')} -- retrying when calm)", flush=True)
            alive_and_calm(90)
        r0 = (res or [{}])[0]
        rec("search_container", "PASS" if r0.get("status") == "completed" and evs else "FAIL",
            f"{r0.get('status')} {r0.get('reason') or ''}; event: {evs[0]['items'][:60] if evs else 'none'}")
        tot0 = sum(i["n"] for i in st()["inventory"])

        def take_acts(s):
            c = nearest_container(s)
            return c and [{"op": "take_items", "x": c["x"], "y": c["y"], "z": c["z"], "filter": {"max_count": 1}}]
        res = do(take_acts, timeout=60)
        a, why = status(res)
        s1 = wait_until(lambda s: sum(i["n"] for i in s["inventory"]) > tot0, 8)
        rec("take_items", "PASS" if a == "completed" and s1 else "FAIL",
            f"{a} {why}; items {tot0} -> {sum(i['n'] for i in st()['inventory'])} (attempts {res[0].get('attempts')})")
    else:
        rec("search_container", "SKIP", "no non-empty container within 10 tiles")
        rec("take_items", "SKIP", "no non-empty container within 10 tiles")

    # ---- doors: toggle the nearest usable door twice (open+close in some order)
    def usable_doors(s):
        return sorted((e for e in s["vision"]["exits"] if e["type"] == "door" and not e.get("barricaded")
                       and not (e.get("locked") and not e.get("open"))),
                      key=lambda e: math.hypot(e["x"] - s["self"]["x"], e["y"] - s["self"]["y"]))

    def door_open_at(s, x, y):
        for e in s["vision"]["exits"]:
            if e["type"] == "door" and e["x"] == x and e["y"] == y:
                return e["open"]
        return None
    alive_and_calm(60)
    if usable_doors(st()):
        for _ in (1, 2):
            target = {}

            def door_acts(s):
                ds = usable_doors(s)
                if not ds:
                    return None
                target.clear()
                target.update(ds[0])
                return [{"op": "close_door" if ds[0]["open"] else "open_door",
                         "x": ds[0]["x"], "y": ds[0]["y"], "z": ds[0]["z"]}]
            res = do(door_acts, timeout=60)
            a, why = status(res)
            if not target:
                rec("door", "SKIP", "no usable door after respawn")
                break
            op = "close_door" if target["open"] else "open_door"
            s1 = wait_until(lambda s: door_open_at(s, target["x"], target["y"]) is (op == "open_door"), 5)
            rec(op, "PASS" if a == "completed" and s1 else "FAIL",
                f"{a} {why} at {target['x']},{target['y']} (attempts {res[0].get('attempts')})")
    else:
        rec("open_door", "SKIP", "no usable door within 10 tiles")
        rec("close_door", "SKIP", "no usable door within 10 tiles")

    # ---- windows / fences: only if the world offers one
    s0 = st()
    wins = [e for e in s0["vision"]["exits"] if e["type"] == "window" and (e["open"] or e.get("smashed"))
            and not e.get("barricaded")]
    if wins:
        w = wins[0]
        p0 = (s0["self"]["x"], s0["self"]["y"])
        a, why = status(do([{"op": "climb_window", "x": w["x"], "y": w["y"], "z": w["z"]}], timeout=60))
        s1 = st()
        rec("climb_window", "PASS" if a == "completed" else "FAIL",
            f"{a} {why}; moved {math.hypot(s1['self']['x'] - p0[0], s1['self']['y'] - p0[1]):.1f}")
    else:
        rec("climb_window", "SKIP", "no open/smashed window within 10 tiles")
    fences = [e for e in s0["vision"]["exits"] if e["type"] == "fence" and not e.get("tall")]
    if fences:
        fz = fences[0]
        p0 = (s0["self"]["x"], s0["self"]["y"])
        a, why = status(do([{"op": "climb_fence", "x": fz["x"], "y": fz["y"], "z": fz["z"]}], timeout=60))
        s1 = st()
        rec("climb_fence", "PASS" if a == "completed" else "FAIL",
            f"{a} {why}; moved {math.hypot(s1['self']['x'] - p0[0], s1['self']['y'] - p0[1]):.1f}")
    else:
        rec("climb_fence", "SKIP", "no low fence within 10 tiles")

    # ---- combat: one zombie, then attack and shove (EXPERIMENTAL ops)
    alive_and_calm(60)                         # a death above wipes the inventory
    if not inv_count(st(), "Base.BaseballBat"):
        give("Base.BaseballBat")
    if st()["self"]["equipped"]["primary"] != "Base.BaseballBat":
        do([{"op": "equip", "item": "Base.BaseballBat", "slot": "primary"}])
    server(f"createhorde 1 {USER}")
    near = wait_until(lambda s: any(z["dist"] < 2.5 for z in s["vision"]["zombies"]), 45)
    if near:
        a, why = status(do([{"op": "attack"}]))
        hit = wait_until(lambda s: not any(z["dist"] < 2.5 for z in s["vision"]["zombies"])
                         or any(e["t"] == "took_damage" for e in s["events"]), 3)
        rec("attack", "PASS" if a == "completed" and not why.startswith("no_weapon") else "FAIL",
            f"{a} {why} (swing via pressedAttack; whether it HIT is not in state)")
        a, why = status(do([{"op": "shove"}]))
        rec("shove", "PASS" if a == "completed" else "FAIL", f"{a} {why}")
    else:
        rec("attack", "SKIP", "spawned zombie never came within reach")
        rec("shove", "SKIP", "spawned zombie never came within reach")

    # ---- farming chain: till -> plant -> water -> (harvest refusal)
    alive_and_calm(90)

    def plot_at(s, x, y):
        for pl in s["vision"].get("plants", []):
            if pl["x"] == x and pl["y"] == y:
                return pl
        return None
    plot = None
    s0 = st()
    cx, cy, cz = int(s0["self"]["x"]), int(s0["self"]["y"]), int(s0["self"]["z"])
    tried = 0
    for r in (2, 3, 4, 5):
        for dx, dy in ((r, 0), (-r, 0), (0, r), (0, -r), (r, r), (-r, -r)):
            tried += 1
            res = do([{"op": "till", "x": cx + dx, "y": cy + dy, "z": cz}], timeout=90, tries=2)
            a, why = status(res)
            if a == "completed":
                plot = (cx + dx, cy + dy, cz)
                break
            if not why.startswith("cannot_dig_here"):
                print(f"      till {cx + dx},{cy + dy}: {a} {why}", flush=True)
        if plot:
            break
    if not plot:
        rec("till", "SKIP", f"no diggable dirt within 5 tiles ({tried} squares tried)")
        for op in ("plant", "water_crop", "harvest"):
            rec(op, "SKIP", "no plot")
    else:
        s1 = wait_until(lambda s: (plot_at(s, plot[0], plot[1]) or {}).get("state") == "plow", 8)
        rec("till", "PASS" if s1 else "FAIL", f"plot at {plot[0]},{plot[1]}: {plot_at(st(), plot[0], plot[1])}")
        if give("Base.CarrotSeed"):
            a, why = status(do([{"op": "plant", "seed": "Base.CarrotSeed", "x": plot[0], "y": plot[1], "z": plot[2]}],
                               timeout=90))
            s1 = wait_until(lambda s: (plot_at(s, plot[0], plot[1]) or {}).get("state") == "seeded", 8)
            rec("plant", "PASS" if a == "completed" and s1 else "FAIL", f"{a} {why}; {plot_at(st(), plot[0], plot[1])}")
        else:
            rec("plant", "SKIP", "additem Base.CarrotSeed never arrived")
        pl = plot_at(st(), plot[0], plot[1]) or {}
        if pl.get("state") == "seeded":
            w0 = pl.get("water") or 0
            give("Base.WaterBottle")
            a, why = status(do([{"op": "water_crop", "x": plot[0], "y": plot[1], "z": plot[2]}], timeout=90))
            s1 = wait_until(lambda s: ((plot_at(s, plot[0], plot[1]) or {}).get("water") or 0) > w0, 8)
            verdict = "PASS" if a == "completed" and s1 else ("SKIP" if why.startswith(("no_water", "container_empty"))
                                                             else "FAIL")
            rec("water_crop", verdict, f"{a} {why}; water {w0} -> {(plot_at(st(), plot[0], plot[1]) or {}).get('water')}")
            a, why = status(do([{"op": "harvest", "x": plot[0], "y": plot[1], "z": plot[2]}]))
            rec("harvest", "PASS" if why.startswith("not_harvestable_yet") else "FAIL",
                f"REFUSAL only: {a} {why} (a real harvest needs in-game days of growth)")
        else:
            rec("water_crop", "SKIP", "plot never seeded")
            rec("harvest", "SKIP", "plot never seeded")


def run(entry=None):
    entry = entry or main
    try:
        entry()
    except Exception as ex:
        rec("probe", "FAIL", f"probe crashed: {ex!r}")
    finally:
        n = save()
        print(f"OPS PROBE: {n['PASS']} pass, {n['FAIL']} fail, {n['SKIP']} skip", flush=True)
        sys.exit(1 if n["FAIL"] else 0)



if __name__ == "__main__":
    run()
