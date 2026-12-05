"""
Summarise one agent run:  python tools/agent_report.py <run_dir>

From <run_dir>/agent.jsonl (the agent's own log) and result.json (the
supervisor's acquisition score): time per goal, goal switches, per-op
outcomes with failure reasons, routine success rate, containers searched.
"""
import collections
import json
import os
import sys


def main(run_dir):
    lines = [json.loads(l) for l in open(os.path.join(run_dir, "agent.jsonl"), encoding="utf-8") if l.strip()]
    sent = {}
    ops = collections.defaultdict(collections.Counter)
    for l in lines:
        if l["kind"] == "cmd":
            sent[l["seq"]] = l["actions"][0]["op"] if l["actions"] else "?"
        elif l["kind"] == "ack":
            op = sent.get(l["seq"], "?")
            ops[op][l["status"] + ((":" + l["reason"].split(" ")[0]) if l.get("reason") else "")] += 1
    ends = collections.defaultdict(collections.Counter)
    for l in lines:
        if l["kind"] == "routine_end":
            ends[l["goal"]]["ok" if l["ok"] else "not_ok"] += 1
    summ = [l for l in lines if l["kind"] == "summary"]
    last = summ[-1] if summ else {}
    print(f"run {os.path.basename(run_dir)}: {len(lines)} log lines, {sum(1 for l in lines if l['kind'] == 'cmd')} commands, "
          f"{last.get('switches')} goal switches")
    print("time per goal (minutes):", last.get("goal_minutes"))
    print("containers known / searched:", last.get("known_containers"), "/", last.get("searched"))
    print("routine endings:", {g: dict(c) for g, c in ends.items()})
    print("ops:")
    for op, c in sorted(ops.items()):
        print(f"  {op:18} {dict(c.most_common(6))}")
    rp = os.path.join(run_dir, "result.json")
    if os.path.exists(rp):
        r = json.load(open(rp, encoding="utf-8"))
        print("outcome:", r.get("outcome"), "deaths:", r.get("deaths"))
        for lf in r.get("lives", []):
            b = lf["breakdown"]
            print(f"  life {lf['life']}: rate {b['rate']} kcal_credited {b['kcal_credited']} "
                  f"water {b['water_credited']} raw_acquired {b['kcal_raw_acquired']} by_source {b['by_source_kcal']}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else ".")
