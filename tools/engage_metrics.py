"""
engage_metrics.py <run_dir> [<run_dir> ...] -- CROWD LOOP per-engagement measures.

User, 2026-12-04: compare per-engagement numbers with kill mode, combined into one
meaningful comparison; "successfully breaking contact separates engagements".

An engagement is a run of blows (completed shove / attack / stomp) with no gap over
ENG_GAP_S between two of them: a gap that long means contact was broken. How it ended:
  died     Tom died during it or within ENG_GAP_S after
  fled     a flee-type reflex (FLEES) ran after its last blow, before the next one
  cleared  neither (the ones in reach were dead or none came on)

Per engagement: blows, kills, knockdowns, ground hits landed / tried on a downed one,
landed ground damage, peak surround. Pooled: swings/kill, standing swings/knockdown, ground damage,
ground landing %, kills per engagement, and the share ending in death -- the same
per-fight numbers as kill_metrics, now counted inside engagements, so kill mode
and crowd mode compare like for like.
"""
from __future__ import annotations

import json
import os
import statistics as st
import sys

ENG_GAP_S = 20
FLEES = {"flee", "horde", "shelter", "slip_out", "back_off", "sidestep", "two_on_him"}
BLOWS = ("shove", "stomp", "attack")


def engagements(run_dir: str) -> list[dict]:
    rows = [json.loads(l) for l in open(os.path.join(run_dir, "agent.jsonl"), encoding="utf-8")]
    t0 = rows[0]["t"]
    blows = [r for r in rows if r.get("kind") == "reflex_end" and r.get("act") in BLOWS
             and r.get("status") == "completed" and r.get("reason") != "target_dead"]
    kills = [r for r in rows if r.get("kind") == "reflex" and r.get("act") == "kill"]
    flees = [r["t"] for r in rows if r.get("kind") == "reflex" and r.get("act") in FLEES]
    surr = [(r["t"], r.get("surr", 0) or 0) for r in rows if r.get("kind") == "reflex" and r.get("act") == "surrounded"]
    deaths = []
    for r in rows:
        if r.get("kind") == "summary" and r.get("dead") and (not deaths or r["t"] - deaths[-1] > 60):
            deaths.append(r["t"])
    groups: list[list[dict]] = []
    for b in blows:
        if groups and b["t"] - groups[-1][-1]["t"] <= ENG_GAP_S:
            groups[-1].append(b)
        else:
            groups.append([b])
    out = []
    for i, g in enumerate(groups):
        a, z = g[0]["t"] - 5, g[-1]["t"]
        nxt = groups[i + 1][0]["t"] if i + 1 < len(groups) else z + 600
        k = sum(int(r.get("n", 1)) for r in kills if a <= r["t"] < nxt - 5)
        sh, kd, stand = 0, 0, 0
        g_try = g_land = 0
        dmg = []
        for r in g:
            if r["act"] in ("shove", "attack") and not r.get("zprone0"):
                sh += 1
                stand += 1
            if r["act"] == "stomp" and r.get("zprone0"):
                if sh:
                    kd += 1
                    sh = 0
                g_try += 1
                if (r.get("hits") or 0) >= 1:
                    g_land += 1
            if (r["act"] == "stomp" and (r.get("hits") or 0) >= 1 and r.get("zhp0") is not None
                    and r.get("zhp1") is not None):
                dmg.append(r["zhp0"] - r["zhp1"])
        died = any(a <= d <= z + ENG_GAP_S for d in deaths)
        fled = any(z < f < min(nxt, z + 60) for f in flees)
        out.append({"min": round((g[0]["t"] - t0) / 60, 1), "dur_s": round(z - g[0]["t"]),
                    "blows": len(g), "stand": stand, "kills": k, "kd": kd, "g_try": g_try, "g_land": g_land, "dmg": dmg,
                    "surr": max([s for t, s in surr if a <= t <= z] or [0]),
                    "end": "died" if died else "fled" if fled else "cleared"})
    return out


def pooled(es: list[dict]) -> dict:
    blows = sum(e["blows"] for e in es)
    kills = sum(e["kills"] for e in es)
    kd = sum(e["kd"] for e in es)
    stand = sum(e["stand"] for e in es)
    dmg = [d for e in es for d in e["dmg"]]
    gt, gl = sum(e["g_try"] for e in es), sum(e["g_land"] for e in es)
    return {"eng": len(es), "kills": kills, "kills/eng": round(kills / len(es), 2) if es else None,
            "swings/kill": round(blows / kills, 1) if kills else None,
            "stand/kd": round(stand / kd, 1) if kd else None,
            "gdmg": round(st.mean(dmg), 2) if dmg else None,
            "gland%": round(100 * gl / gt) if gt else None,
            "died%": round(100 * sum(e["end"] == "died" for e in es) / len(es)) if es else None,
            "fled%": round(100 * sum(e["end"] == "fled" for e in es) / len(es)) if es else None}


if __name__ == "__main__":
    verbose = "-v" in sys.argv
    dirs = [d for d in sys.argv[1:] if d != "-v"]
    allE = []
    for d in dirs:
        es = engagements(d)
        allE += es
        print(os.path.basename(d), pooled(es))
        if verbose:
            for e in es:
                print(f"    {e['min']:>5} min {e['dur_s']:>4} s  blows {e['blows']:>3}  kills {e['kills']}  "
                      f"kd {e['kd']}  ground {e['g_land']}/{e['g_try']}  surr {e['surr']}  {e['end']}")
    if len(dirs) > 1:
        print("POOLED", pooled(allE))
    print("kill mode armed v2 (20261204_072224, 8 x 9): eng 51, kills 50, kills/eng 0.98, "
          "swings/kill 9.5, stand/kd 6.6, gdmg 0.23, gland 54 %, died 12 %")
