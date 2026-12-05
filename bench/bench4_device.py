"""
bench4: DECISIVE. Fixes the confound in bench3.

bench3's GPU and CPU rows were near-identical -> per-request num_gpu does NOT take
effect on an already-resident model. Ollama keeps the model loaded with whatever
offload it first got. So bench3's "GPU" rows are really CPU rows.

Fix: keep_alive=0 to force an unload, then reload under the intended device, then
measure the SUSTAINED novel-tail loop (the real operating condition).

This answers the only question that matters:
  in the real loop (stable prefix + novel state tail every call), what is wall time,
  on CPU vs on genuine GPU offload, per model?
"""
import json, time, statistics, urllib.request, random, os

GEN = "http://127.0.0.1:11434/api/generate"
HERE = os.path.dirname(os.path.abspath(__file__))
PREFIX = open(os.path.join(HERE, "prefix.txt"), encoding="utf-8").read()

SCHEMA = {"type": "object", "properties": {
    "goal": {"type": "string", "enum": [
        "loot_building", "find_water", "find_food", "secure_shelter", "sleep",
        "craft_item", "chop_wood", "plant_crop", "water_crops", "harvest_crops",
        "repair_vehicle", "siphon_fuel", "forage", "fortify_base", "flee_area",
        "fight_zombies", "heal_self", "travel_to", "idle", "follow_player"]},
    "x": {"type": "integer"}, "y": {"type": "integer"}},
    "required": ["goal", "x", "y"]}


def post(url, body, timeout=900):
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read())
    return d, time.perf_counter() - t0


def unload(model):
    try:
        post(GEN, {"model": model, "prompt": "x", "keep_alive": 0,
                   "options": {"num_predict": 1}}, timeout=120)
    except Exception:
        pass
    time.sleep(3)


def gen(model, prompt, gpu, npred=24):
    opts = {"temperature": 0, "num_predict": npred, "num_ctx": 4096, "seed": 1,
            "num_gpu": (99 if gpu else 0)}
    d, wall = post(GEN, {"model": model, "prompt": prompt, "stream": False,
                         "options": opts, "think": False, "format": SCHEMA,
                         "keep_alive": "10m"})
    ns = 1e9
    return {"wall": wall, "ptok": d.get("prompt_eval_count", 0),
            "pf_s": d.get("prompt_eval_duration", 0) / ns,
            "otok": d.get("eval_count", 0),
            "dec_s": d.get("eval_duration", 0) / ns,
            "text": d.get("response", "")[:100]}


def tail(seed):
    r = random.Random(seed)
    zs = ", ".join(f"{r.randint(8000,9999)} @{r.uniform(2,20):.1f} "
                   f"{'aware' if r.random()<.4 else 'unaware'}"
                   for _ in range(r.randint(1, 5)))
    return f"""
CURRENT STATE (tick {r.randint(1300000,1400000)}, day {r.randint(1,14)}, {r.randint(0,23)}:{r.randint(10,59)}):
self: x={r.randint(10600,10800)} y={r.randint(9300,9500)} health={r.randint(30,100)} endurance={r.random():.2f} carry={r.uniform(1,22):.1f}/22.0
moodles: Hungry {r.randint(0,4)}, Thirsty {r.randint(0,4)}, Tired {r.randint(0,4)}, Panic {r.randint(0,4)}
skills: Woodwork {r.randint(0,6)}, Farming {r.randint(0,6)}, Mechanics {r.randint(0,6)}
equipped: Base.{r.choice(['Axe','Crowbar','BaseballBat'])}
inventory: Water x{r.randint(0,4)}, CannedBeans x{r.randint(0,3)}, Bandage x{r.randint(0,4)}
vision r=20: zombies=[{zs}]
last_goal: {r.choice(['loot_building','find_water','forage','fortify_base'])} running {r.randint(0,9)}m
Choose the next goal.
"""


def loop(model, gpu, n=6):
    unload(model)
    gen(model, PREFIX + tail(999), gpu, npred=4)      # load under intended device + prime prefix
    rows = [gen(model, PREFIX + tail(i), gpu) for i in range(n)]
    walls = [r["wall"] for r in rows]
    agg = {"model": model, "dev": "GPU" if gpu else "CPU",
           "ptok": rows[-1]["ptok"],
           "wall_med": round(statistics.median(walls), 2),
           "wall_p90": round(sorted(walls)[int(.9 * (len(walls) - 1))], 2),
           "wall_max": round(max(walls), 2),
           "pf_med": round(statistics.median(r["pf_s"] for r in rows), 2),
           "dec_med": round(statistics.median(r["dec_s"] for r in rows), 2),
           "otok": statistics.median(r["otok"] for r in rows),
           "walls": [round(w, 2) for w in walls],
           "sample": rows[-1]["text"].replace("\n", " ")[:70]}
    print(f"  {model:<12}{agg['dev']:<5} ptok={agg['ptok']:<6}pf={agg['pf_med']:<7}"
          f"dec={agg['dec_med']:<7}WALL med={agg['wall_med']:<7}max={agg['wall_max']}",
          flush=True)
    print(f"      walls: {agg['walls']}  -> {agg['sample']}", flush=True)
    return agg


if __name__ == "__main__":
    res = []
    print("### REAL LOOP: stable prefix + NOVEL tail, forced device reload\n")
    for m in ["qwen3:0.6b", "qwen3:1.7b", "qwen3:4b"]:
        for gpu in (False, True):
            try:
                res.append(loop(m, gpu))
            except Exception as e:
                print(f"  !! {m} gpu={gpu}: {e}", flush=True)
    with open(os.path.join(HERE, "bench4_results.json"), "w") as f:
        json.dump(res, f, indent=2)
    print("\n" + "=" * 78)
    print(f"{'model':<12}{'dev':<6}{'prefill_s':>11}{'decode_s':>10}{'WALL_med':>10}{'WALL_max':>10}")
    for r in res:
        print(f"{r['model']:<12}{r['dev']:<6}{r['pf_med']:>11}{r['dec_med']:>10}"
              f"{r['wall_med']:>10}{r['wall_max']:>10}")
    print("=" * 78)
