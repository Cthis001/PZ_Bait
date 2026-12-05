"""
ZOMBIE bench 2 — the levers that decide whether an LLM can be in the loop.

L1  thinking mode: Qwen3 emits <think>...</think> by default. /no_think off.
L2  prefix caching: is the ~900-tok static prefix actually cached between calls?
     measured by alternating SAME prefix vs MUTATED prefix.
L3  output length: wall time vs num_predict (the dominant term).
L4  structured output via JSON schema (ollama `format` = schema object).
L5  contention: same measurement while N CPU hog threads simulate the game.
"""
import json, time, statistics, urllib.request, threading, os

OLLAMA = "http://127.0.0.1:11434/api/generate"


def gen(model, prompt, num_predict, gpu=False, fmt=None, think=None, keep="10m"):
    opts = {"temperature": 0, "num_predict": num_predict, "num_ctx": 4096, "seed": 1}
    if not gpu:
        opts["num_gpu"] = 0
    body = {"model": model, "prompt": prompt, "stream": False,
            "options": opts, "keep_alive": keep}
    if fmt is not None:
        body["format"] = fmt
    if think is not None:
        body["think"] = think
    req = urllib.request.Request(OLLAMA, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=900) as r:
        d = json.loads(r.read())
    ns = 1e9
    return {
        "wall": time.perf_counter() - t0,
        "ptok": d.get("prompt_eval_count", 0),
        "pf_s": d.get("prompt_eval_duration", 0) / ns,
        "otok": d.get("eval_count", 0),
        "dec_s": d.get("eval_duration", 0) / ns,
        "text": d.get("response", ""),
        "thinking": d.get("thinking", "") or "",
    }


PREFIX = open(os.path.join(os.path.dirname(__file__), "prefix.txt"),
              encoding="utf-8").read()
VOLATILE = """
STATE tick=%d day=7 14:21 clear
self x=10712 y=9421 health=92 endur=0.81 carry=14.2/22
moodles Hungry2 Thirsty1 Injured1 | ForeArm_L bleeding
skills Woodwork3 Farming1 Mech0 Nimble4 Fitness5 | equipped Axe
inv Water2 Beans1 Plank3
vision zombies=[8812 d7.2 aware los] players=[Dave d8.1]
containers=[counter 10710,9423 unsearched] exits=[door 10709,9430]
last_goal loot_building 4m12s 2of6
Choose the next goal.
"""

GOAL_SCHEMA = {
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

OUT = []


def bench(label, model, prompt, npred, reps=4, gpu=False, fmt=None, think=None):
    rs = []
    for i in range(reps):
        rs.append(gen(model, prompt, npred, gpu=gpu, fmt=fmt, think=think))
    warm = rs[1:]
    rec = {"label": label, "model": model, "dev": "GPU" if gpu else "CPU",
           "ptok": rs[0]["ptok"],
           "wall": statistics.median(x["wall"] for x in warm),
           "wall_max": max(x["wall"] for x in warm),
           "pf_s": statistics.median(x["pf_s"] for x in warm),
           "otok": statistics.median(x["otok"] for x in warm),
           "dec_s": statistics.median(x["dec_s"] for x in warm),
           "think_chars": len(rs[-1]["thinking"]),
           "text": rs[-1]["text"][:160].replace("\n", " ")}
    OUT.append(rec)
    print(f"{label:<34}{rec['dev']} ptok={rec['ptok']:<5} pf={rec['pf_s']:.2f}s "
          f"otok={rec['otok']:<5.0f} dec={rec['dec_s']:.2f}s "
          f"WALL={rec['wall']:.2f}s (max {rec['wall_max']:.2f}) "
          f"think={rec['think_chars']}c", flush=True)
    print(f"      -> {rec['text'][:120]}", flush=True)
    return rec


def hogs(n, stop):
    def spin():
        x = 0
        while not stop.is_set():
            x = (x * 31 + 7) % 1000003
    ts = [threading.Thread(target=spin, daemon=True) for _ in range(n)]
    [t.start() for t in ts]
    return ts


def main():
    print("=" * 110)
    print("L1/L4: thinking mode + schema-constrained output, CPU only")
    print("=" * 110)
    for m in ["qwen3:4b", "qwen3:1.7b"]:
        p = PREFIX + VOLATILE % 1392041
        bench(f"{m} think=ON  free-form", m, p, 200, think=True)
        bench(f"{m} think=OFF free-form", m, p, 200, think=False)
        bench(f"{m} think=OFF +schema", m, p, 60, fmt=GOAL_SCHEMA, think=False)

    print()
    print("=" * 110)
    print("L2: prefix caching — SAME prefix repeatedly vs MUTATED prefix each call")
    print("=" * 110)
    m = "qwen3:4b"
    same = [gen(m, PREFIX + VOLATILE % 1392041, 30, fmt=GOAL_SCHEMA, think=False)
            for _ in range(4)][1:]
    mut = [gen(m, ("//%d\n" % i) + PREFIX + VOLATILE % 1392041, 30,
               fmt=GOAL_SCHEMA, think=False) for i in range(4)][1:]
    sp = statistics.median(x["pf_s"] for x in same)
    mp = statistics.median(x["pf_s"] for x in mut)
    print(f"  SAME prefix   prefill={sp:.3f}s  (ptok={same[0]['ptok']})")
    print(f"  MUTATED prefix prefill={mp:.3f}s (ptok={mut[0]['ptok']})")
    print(f"  => cache saves {mp - sp:.3f}s per call ({(1 - sp / mp) * 100:.0f}% of prefill)")
    OUT.append({"label": "prefix_cache", "same_pf": sp, "mut_pf": mp})

    print()
    print("=" * 110)
    print("L3: wall time vs output tokens (qwen3:1.7b CPU, schema, no-think)")
    print("=" * 110)
    for n in (8, 16, 32, 64, 128):
        r = gen("qwen3:1.7b", PREFIX + VOLATILE % 1392041, n,
                fmt=GOAL_SCHEMA, think=False)
        print(f"  num_predict={n:<5} otok={r['otok']:<5} wall={r['wall']:.2f}s")

    print()
    print("=" * 110)
    print("L5: contention — 6 CPU hog threads simulating the game's load")
    print("=" * 110)
    stop = threading.Event()
    hogs(6, stop)
    time.sleep(1)
    for m in ["qwen3:4b", "qwen3:1.7b", "qwen3:0.6b"]:
        bench(f"{m} CONTENDED schema", m, PREFIX + VOLATILE % 1392041, 60,
              fmt=GOAL_SCHEMA, think=False, reps=3)
    stop.set()

    with open(os.path.join(os.path.dirname(__file__), "bench2_results.json"), "w") as f:
        json.dump(OUT, f, indent=2)


if __name__ == "__main__":
    main()
