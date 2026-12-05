"""
Live probe of the ZombieBridge, run while a session is in game:

    python tools/run_session.py --minutes 5 --bridge --during tools/bridge_probe.py

Checks, against the real game:
  B1 state.json is fresh, parses, carries the core fields, arrives at ~4 Hz
  B2 malformed JSON, an out-of-scope op and an out-of-range walk are each
     rejected with the right reason in ack.json
  B3 walk_to a few tiles away completes AND Tom's position changes
  B4 kill switch: bridge_stop.txt -> state shows stopped within 500 ms
     (PLAN 2.8), a command sent while stopped is rejected 'kill_switch',
     removing the file releases it
  B5 an already-used seq is ignored (no new ack entry)
Writes probe_result.json into the run folder given as argv[1] (or cwd).
"""
from __future__ import annotations

import json
import math
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agent"))
import bridge_io as B  # noqa: E402

out_dir = sys.argv[1] if len(sys.argv) > 1 else "."
results = []


def rec(name, ok, detail=""):
    results.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {detail}", flush=True)


def reason_of(res):
    return (res or [{}])[0].get("reason") or ""


def main():
    # ---------------- B1
    st = B.wait_fresh_state(timeout=30)
    rec("B1 fresh state.json", st is not None, "" if st else "no fresh state in 30 s")
    if not st:
        return
    core = all(k in st for k in ("self", "inventory", "vision", "world", "events", "bridge"))
    rec("B1 core fields present", core, ",".join(st.keys()))
    rec("B1 bridge enabled, not stopped",
        st["bridge"].get("enabled") is True and st["bridge"].get("stopped") is False, str(st["bridge"]))
    seqs, t0 = set(), time.time()
    while time.time() - t0 < 5:
        s = B.read_state()
        if s:
            seqs.add(s["seq"])
        time.sleep(0.05)
    rate = len(seqs) / 5.0
    rec("B1 state rate ~4 Hz", 3.0 <= rate <= 5.0, f"{rate:.1f} Hz")
    # NV1 measured 1.8-4.7 ms means with no frame-time impact; 10 ms is the
    # line where it would start to matter at 4 Hz on the shared logic thread
    secs = {}
    for _ in range(40):                       # 10 s of per-section samples
        s2 = B.read_state()
        if s2:
            for k in ("t_self", "t_inv", "t_vision", "t_world"):
                secs.setdefault(k, []).append(s2["bridge"].get(k, 0))
        time.sleep(0.25)
    sb = B.read_state()["bridge"]
    avg, mx = sb.get("build_avg_ms", 0), sb.get("build_max_ms", 0)
    split = " ".join(f"{k[2:]}={sum(v)/len(v):.1f}" for k, v in secs.items())
    rec("B1 mean build time < 10 ms (NV1: 1.8-4.7)", avg < 10.0, f"mean {avg:.2f} ms, max {mx:.0f} ms; {split}")
    st = B.read_state()
    me = st["self"]
    print(f"      Tom at {me['x']:.1f},{me['y']:.1f} health {me['health']} "
          f"zombies seen {len(st['vision']['zombies'])}", flush=True)

    # ---------------- B2
    B.send_raw("{this is not json")
    time.sleep(1.0)
    ack = B.read_ack()
    last = (ack or {}).get("recent", [{}])[-1] if ack and ack.get("recent") else {}
    rec("B2 malformed JSON rejected 'bad_json'",
        "bad_json" in reason_of(last.get("results")), reason_of(last.get("results")))
    s = B.send([{"op": "sleep"}])
    r = B.wait_for(s, 3)
    rec("B2 sleep -> out_of_scope", "out_of_scope:sleep" in reason_of(r), reason_of(r))
    s = B.send([{"op": "walk_to", "x": int(me["x"]) + 5000, "y": int(me["y"])}])
    r = B.wait_for(s, 3)
    rec("B2 far walk_to -> out_of_range", "out_of_range" in reason_of(r), reason_of(r))

    # ---------------- B3
    # Tom spawns among the 40 test zombies; being hit stops any timed action
    # (first live probe: 'failed stopped' twice, then he died). This checks
    # the BRIDGE, not survival, so wait for a calm moment: alive, nothing
    # within 6 tiles. A respawn usually lands him somewhere quiet.
    def calm():
        s_ = B.read_state()
        if not s_ or s_["self"].get("dead"):
            return None
        if any(z["dist"] < 6 for z in s_["vision"]["zombies"]):
            return None
        return s_
    moved_ok = False
    deadline = time.time() + 120
    attempts = 0
    while not moved_ok and time.time() < deadline and attempts < 8:
        st = calm()
        if not st:
            time.sleep(1)
            continue
        attempts += 1
        dx, dy = ((3, 0), (0, 3), (-3, 0), (0, -3))[attempts % 4]
        x0, y0 = st["self"]["x"], st["self"]["y"]
        tx, ty = int(x0) + dx, int(y0) + dy
        s = B.send([{"op": "walk_to", "x": tx, "y": ty, "z": int(st["self"]["z"])}], ttl_ms=30000)
        r = B.wait_for(s, 40)
        status = (r or [{}])[0].get("status")
        st2 = B.wait_fresh_state(timeout=3)
        dist = math.hypot(st2["self"]["x"] - x0, st2["self"]["y"] - y0) if st2 else 0
        print(f"      walk_to {tx},{ty}: {status} {reason_of(r)} moved {dist:.1f}", flush=True)
        if status == "completed" and dist >= 2:
            moved_ok = True
            rec("B3 walk_to completed and Tom moved", True, f"to {tx},{ty}, moved {dist:.1f} tiles, "
                f"{(r or [{}])[0].get('ms')} ms")
            break
    if not moved_ok:
        rec("B3 walk_to completed and Tom moved", False,
            f"{attempts} attempts in calm moments, none completed" if attempts else "never a calm moment in 120 s")

    # ---------------- B4
    with open(B.STOP, "w") as f:
        f.write("stop")
    t0 = time.time()
    lat = None
    while time.time() - t0 < 3:
        s_ = B.read_state()
        if s_ and s_["bridge"].get("stopped"):
            lat = (time.time() - t0) * 1000
            break
        time.sleep(0.02)
    rec("B4 kill switch seen within 500 ms (PLAN 2.8)", lat is not None and lat <= 500,
        f"{lat:.0f} ms" if lat is not None else "never")
    st = B.read_state()
    s = B.send([{"op": "walk_to", "x": int(st["self"]["x"]) + 2, "y": int(st["self"]["y"])}])
    r = B.wait_for(s, 3)
    rec("B4 command while stopped -> 'kill_switch'", reason_of(r) == "kill_switch", reason_of(r))
    os.remove(B.STOP)
    t0 = time.time()
    released = False
    while time.time() - t0 < 3:
        s_ = B.read_state()
        if s_ and s_["bridge"].get("stopped") is False:
            released = True
            break
        time.sleep(0.05)
    rec("B4 removing the file releases it", released)

    # ---------------- B5
    n_before = len((B.read_ack() or {}).get("recent", []))
    last_seq = (B.read_ack() or {}).get("ack_seq")
    B.send([{"op": "idle"}], seq=last_seq)
    time.sleep(1.0)
    ack = B.read_ack() or {}
    rec("B5 reused seq ignored", ack.get("ack_seq") == last_seq and len(ack.get("recent", [])) == n_before,
        f"ack_seq {ack.get('ack_seq')}")


try:
    main()
finally:
    try:
        os.remove(B.STOP)
    except OSError:
        pass
    ok = all(r["ok"] for r in results) and results
    with open(os.path.join(out_dir, "probe_result.json"), "w", encoding="utf-8") as f:
        json.dump({"passed": bool(ok), "results": results}, f, indent=2)
    print(f"PROBE {'PASSED' if ok else 'FAILED'}: {sum(r['ok'] for r in results)}/{len(results)}", flush=True)
    sys.exit(0 if ok else 1)
