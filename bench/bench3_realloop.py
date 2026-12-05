"""
bench3: the ACTUAL T2 operating condition, which bench1/bench2 never measured.

bench2 reported prefill = 0.175 s. That was a FULL cache hit: the identical prompt
was sent twice, tail included. Real play never does that -- the static prefix repeats
but the volatile state tail is NOVEL on every single call.

prefill_results.json meanwhile shows a ~1030-token COLD prefill costing 7.3 s (1.7b CPU)
and 18.3 s (4b CPU). If the novel tail behaved like that, the whole "1.9 s loop" claim
collapses.

So the decisive question: with a byte-stable cached prefix, what does a NOVEL ~150-token
tail actually cost? That number, plus decode, IS the control-loop latency.

Also measures: tail length sweep, context growth, and back-to-back sustained calls.
"""
import json, time, statistics, urllib.request, random, os, sys

OLLAMA = "http://127.0.0.1:11434/api/generate"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bench3_results.json")
RESULTS = []

SCHEMA = {
    "type": "object",
    "properties": {
        "goal": {"type": "string", "enum": [
            "loot_building", "find_water", "find_food", "secure_shelter", "sleep",
            "craft_item", "chop_wood", "plant_crop", "water_crops", "harvest_crops",
            "repair_vehicle", "siphon_fuel", "forage", "fortify_base", "flee_area",
            "fight_zombies", "heal_self", "travel_to", "idle", "follow_player"]},
        "x": {"type": "integer"}, "y": {"type": "integer"},
    },
    "required": ["goal", "x", "y"],
}

PREFIX = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "prefix.txt"),
              encoding="utf-8").read()


def gen(model, prompt, npred, gpu, fmt=SCHEMA, ctx=4096):
    opts = {"temperature": 0, "num_predict": npred, "num_ctx": ctx, "seed": 1}
    if not gpu:
        opts["num_gpu"] = 0
    body = {"model": model, "prompt": prompt, "stream": False, "options": opts,
            "think": False, "keep_alive": "10m"}
    if fmt:
        body["format"] = fmt
    req = urllib.request.Request(OLLAMA, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=900) as r:
        d = json.loads(r.read())
    wall = time.perf_counter() - t0
    ns = 1e9
    return {"wall": wall,
            "ptok": d.get("prompt_eval_count", 0),
            "pf_s": d.get("prompt_eval_duration", 0) / ns,
            "otok": d.get("eval_count", 0),
            "dec_s": d.get("eval_duration", 0) / ns,
            "text": d.get("response", "")[:120]}


def volatile_tail(n_events=6, seed=None):
    """A NOVEL state tail, different every call -- like real play."""
    r = random.Random(seed)
    zs = ", ".join(f"{r.randint(8000,9999)} @{r.uniform(2,20):.1f} "
                   f"{'aware' if r.random()<.4 else 'unaware'}" for _ in range(r.randint(1, 5)))
    ev = " ".join(f"{r.choice(['took_damage','heard_noise','item_taken','door_opened'])} "
                  f"@{r.randint(1390000,1399999)}" for _ in range(n_events))
    return f"""
CURRENT STATE (tick {r.randint(1300000,1400000)}, day {r.randint(1,14)}, {r.randint(0,23)}:{r.randint(10,59)}):
self: x={r.randint(10600,10800)} y={r.randint(9300,9500)} health={r.randint(30,100)} endurance={r.random():.2f} carry={r.uniform(1,22):.1f}/22.0
moodles: Hungry {r.randint(0,4)}, Thirsty {r.randint(0,4)}, Tired {r.randint(0,4)}, Panic {r.randint(0,4)}
skills: Woodwork {r.randint(0,6)}, Farming {r.randint(0,6)}, Mechanics {r.randint(0,6)}, Nimble {r.randint(0,6)}
equipped: Base.{r.choice(['Axe','Crowbar','BaseballBat','Screwdriver'])}
inventory: Water x{r.randint(0,4)}, CannedBeans x{r.randint(0,3)}, Bandage x{r.randint(0,4)}
vision r=20: zombies=[{zs}]
containers=[counter ({r.randint(10600,10800)},{r.randint(9300,9500)}) unsearched]
last_goal: {r.choice(['loot_building','find_water','forage','fortify_base'])} running {r.randint(0,9)}m
recent_events: {ev}
Choose the next goal.
"""


def bench(label, model, gpu, prompt, npred=24, reps=4, ctx=4096, novel_tail=False,
          tail_events=6):
    """rep0 primes the prefix cache; reported stats come from warm reps."""
    gen(model, PREFIX + volatile_tail(seed=999), 4, gpu, ctx=ctx)  # prime prefix
    rows = []
    for i in range(reps):
        p = PREFIX + volatile_tail(seed=i, n_events=tail_events) if novel_tail else prompt
        rows.append(gen(model, p, npred, gpu, ctx=ctx))
    agg = {
        "label": label, "model": model, "dev": "GPU" if gpu else "CPU",
        "novel_tail": novel_tail, "ctx": ctx,
        "ptok": rows[-1]["ptok"],
        "wall_med": round(statistics.median(r["wall"] for r in rows), 3),
        "wall_max": round(max(r["wall"] for r in rows), 3),
        "pf_med_s": round(statistics.median(r["pf_s"] for r in rows), 3),
        "otok": statistics.median(r["otok"] for r in rows),
        "dec_med_s": round(statistics.median(r["dec_s"] for r in rows), 3),
        "sample": rows[-1]["text"].replace("\n", " ")[:80],
    }
    RESULTS.append(agg)
    print(f"  {label:<44} ptok={agg['ptok']:<5} pf={agg['pf_med_s']:<6} "
          f"dec={agg['dec_med_s']:<6} WALL={agg['wall_med']:<6} (max {agg['wall_max']})",
          flush=True)
    return agg


def main():
    models = ["qwen3:0.6b", "qwen3:1.7b", "qwen3:4b"]
    fixed = PREFIX + volatile_tail(seed=42)

    print("\n### Q1: cache HIT (bench2's condition) vs NOVEL TAIL (real condition)")
    for m in models:
        for gpu in (False, True):
            d = "GPU" if gpu else "CPU"
            bench(f"{m} {d} identical-prompt (cache hit)", m, gpu, fixed, novel_tail=False)
            bench(f"{m} {d} NOVEL TAIL (real loop)", m, gpu, None, novel_tail=True)

    print("\n### Q2: how much does tail LENGTH cost? (1.7b CPU)")
    for ev in (2, 6, 20, 60):
        bench(f"qwen3:1.7b CPU novel tail ~{ev} events", "qwen3:1.7b", False, None,
              novel_tail=True, tail_events=ev)

    print("\n### Q3: sustained back-to-back (does it degrade?) 1.7b CPU x8")
    gen("qwen3:1.7b", PREFIX + volatile_tail(seed=1), 4, False)
    walls = []
    for i in range(8):
        r = gen("qwen3:1.7b", PREFIX + volatile_tail(seed=100 + i), 24, False)
        walls.append(round(r["wall"], 2))
    print(f"  sustained walls: {walls}")
    RESULTS.append({"label": "sustained_8x_1.7b_cpu", "walls": walls,
                    "med": round(statistics.median(walls), 3),
                    "max": round(max(walls), 3)})

    with open(OUT, "w") as f:
        json.dump(RESULTS, f, indent=2)
    print("\nWROTE " + OUT)


if __name__ == "__main__":
    main()
