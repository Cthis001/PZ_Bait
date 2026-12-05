"""
ZOMBIE latency bench: can an LLM sit in a real-time control loop?

Measures, on THIS machine, the three terms that make up planner wall-clock:
    total = prefill(prompt_tokens) + decode(output_tokens) + overhead

Scenarios:
  naive   : ~900-token prompt rebuilt every call, 250-token prose+JSON output
  cached  : ~800-token STATIC prefix (cached) + ~150-token volatile suffix,
            ~20-token strict-JSON output
  micro   : tiny prompt, 8-token output  (floor of what's achievable)

Each scenario runs on GPU (ollama default) and CPU-only (num_gpu=0).
Prefix-cache benefit is measured by issuing the same static prefix twice.
"""
import json, time, statistics, sys, urllib.request

OLLAMA = "http://127.0.0.1:11434/api/generate"
RESULTS = []


def gen(model, prompt, num_predict, gpu=True, num_thread=None, keep=True, fmt=None):
    opts = {"temperature": 0, "num_predict": num_predict, "num_ctx": 4096, "seed": 1}
    if not gpu:
        opts["num_gpu"] = 0
    if num_thread:
        opts["num_thread"] = num_thread
    body = {"model": model, "prompt": prompt, "stream": False, "options": opts,
            "think": False,  # qwen3 is a hybrid reasoner; thinking tokens would
                             # dominate decode time and are useless for a control loop
            "keep_alive": "10m" if keep else 0}
    if fmt:
        body["format"] = fmt
    req = urllib.request.Request(
        OLLAMA, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=900) as r:
        d = json.loads(r.read())
    wall = time.perf_counter() - t0
    ns = 1e9
    pe_n = d.get("prompt_eval_count", 0)
    pe_t = d.get("prompt_eval_duration", 0) / ns
    ev_n = d.get("eval_count", 0)
    ev_t = d.get("eval_duration", 0) / ns
    return {
        "wall_s": wall,
        "prompt_tok": pe_n, "prefill_s": pe_t,
        "prefill_tps": pe_n / pe_t if pe_t > 0 else 0,
        "out_tok": ev_n, "decode_s": ev_t,
        "decode_tps": ev_n / ev_t if ev_t > 0 else 0,
        "load_s": d.get("load_duration", 0) / ns,
        "text": d.get("response", "")[:400],
    }


# ---------------------------------------------------------------- prompts
STATIC_PREFIX = """You are the strategic planner for an AI that plays Project Zomboid.
You pick ONE goal. You never emit coordinates you invented. You never explain.

PERSONA: Tom. Former shoe-store shift manager. Played high-school basketball, never
went to college. Dark-humoured fatalist, relentless, speaks little.

GOAL ENUM (choose exactly one):
loot_building, find_water, find_food, secure_shelter, sleep, craft_item, chop_wood,
plant_crop, water_crops, harvest_crops, repair_vehicle, siphon_fuel, forage,
fortify_base, flee_area, fight_zombies, heal_self, travel_to, idle, follow_player

STANDING PRIORITIES (from prefs.yaml):
farming 0.9, mechanics 0.4, carpentry 0.5, foraging 0.6, looting 0.2, combat 0.3

LESSONS FROM PAST RUNS (support count in brackets):
[12] Dying to a horde in an open street is the #1 death cause. Prefer indoor routes.
[9]  Thirst kills before hunger. Always top up water when passing a source.
[8]  Do not start a fight with more than 3 zombies without a wall or door between us.
[7]  Searching a house takes ~6 in-game minutes; abandon if a horde is within 30 tiles.
[6]  Carrying over 80% capacity drops endurance fast and gets us killed while fleeing.
[5]  Night travel is far more lethal than day travel. Sleep indoors, barricaded.
[5]  Farming needs a water source within 20 tiles or the trips eat the whole day.
[4]  Broken doors attract zombies to a base; repair or barricade before sleeping.
[4]  A single axe outperforms any blunt weapon for both wood and defence early on.
[3]  Do not loot buildings inside another player's claimed safehouse geofence.

WORLD MEMORY (verified locations):
water_pump (10688, 9402) verified day3; well (10740, 9480) verified day5;
forge (10701, 9455); mechanic_shop (10755, 9390); farm_plot (10692, 9410) 6 crops;
cleared_buildings: 14 listed, 3 with unsearched containers remaining.

RULES:
- Never attack another player.
- Never enter a claimed safehouse.
- If health < 40 or more than 4 zombies are aware, the reflex layer overrides you.
- Output must match the schema exactly. No prose.
""" + ("-" * 40 + "\n") * 6

VOLATILE = """
CURRENT STATE (tick 1392041, day 7, 14:21, clear, 24C):
self: x=10712 y=9421 z=0 health=92 endurance=0.81 carry=14.2/22.0
moodles: Hungry 2, Thirsty 1, Tired 0, Panic 0, Injured 1
body: ForeArm_L bleeding, unbandaged
skills: Woodwork 3, Farming 1, Mechanics 0, Aiming 2, Nimble 4, Fitness 5
equipped: Base.Axe
inventory: Water x2 (0.8), CannedBeans x1, Bandage x0, Plank x3
vision r=20: zombies=[8812 @7.2 aware los], players=[Dave @8.1],
containers=[counter (10710,9423) unsearched], exits=[door (10709,9430) unlocked]
last_goal: loot_building (running 4m12s, 2 of 6 containers searched)
recent_events: took_damage 4.0 from zombie @1392012

Choose the next goal.
"""

SHORT_SCHEMA_HINT = 'Respond ONLY with {"goal":"<enum>","x":<int>,"y":<int>}\n'
LONG_HINT = ('Respond with the goal, target coordinates, a rationale of at least '
             '150 words explaining your reasoning step by step, and three contingencies.\n')


def run(model, label, gpu, prompt, npred, reps=3, fmt=None, threads=None):
    runs = []
    for i in range(reps):
        r = gen(model, prompt, npred, gpu=gpu, num_thread=threads, fmt=fmt)
        runs.append(r)
        print(f"    rep{i}: wall={r['wall_s']:.2f}s  prefill {r['prompt_tok']}tok"
              f"@{r['prefill_tps']:.0f}tps={r['prefill_s']:.2f}s  "
              f"decode {r['out_tok']}tok@{r['decode_tps']:.1f}tps={r['decode_s']:.2f}s",
              flush=True)
    # report the median of reps 2..n (rep0 warms the prefix cache)
    warm = runs[1:] if len(runs) > 1 else runs
    agg = {
        "model": model, "scenario": label, "device": "GPU" if gpu else "CPU",
        "threads": threads,
        "wall_s": statistics.median(x["wall_s"] for x in warm),
        "cold_wall_s": runs[0]["wall_s"],
        "prompt_tok": runs[0]["prompt_tok"],
        "prefill_s": statistics.median(x["prefill_s"] for x in warm),
        "prefill_tps": statistics.median(x["prefill_tps"] for x in warm),
        "out_tok": statistics.median(x["out_tok"] for x in warm),
        "decode_s": statistics.median(x["decode_s"] for x in warm),
        "decode_tps": statistics.median(x["decode_tps"] for x in warm),
        "sample": runs[-1]["text"][:200],
    }
    RESULTS.append(agg)
    print(f"  => {model} {label} {agg['device']}: WARM WALL {agg['wall_s']:.2f}s "
          f"(cold {agg['cold_wall_s']:.2f}s)\n", flush=True)
    return agg


def main():
    models = sys.argv[1:] or ["qwen3:4b"]
    naive = STATIC_PREFIX + VOLATILE + LONG_HINT
    cached = STATIC_PREFIX + SHORT_SCHEMA_HINT + VOLATILE
    micro = "Pick one word from: loot, water, flee, farm. Current: thirsty. Word:"

    for m in models:
        for gpu in (True, False):
            dev = "GPU" if gpu else "CPU"
            print(f"### {m} on {dev}", flush=True)
            try:
                print("  [naive] 900tok prompt, 250tok prose output", flush=True)
                run(m, "naive_long_output", gpu, naive, 250)
                print("  [cached] static prefix + volatile tail, 24tok JSON output",
                      flush=True)
                run(m, "cached_short_json", gpu, cached, 24, fmt="json")
                print("  [micro] tiny prompt, 4tok output (latency floor)", flush=True)
                run(m, "micro_floor", gpu, micro, 4)
            except Exception as e:
                print(f"  !! {m}/{dev} failed: {e}", flush=True)

    with open("bench/latency_results.json", "w") as f:
        json.dump(RESULTS, f, indent=2)

    print("\n" + "=" * 100)
    hdr = f"{'model':<12}{'scenario':<20}{'dev':<5}{'p_tok':>6}{'pf_tps':>9}{'o_tok':>7}{'dec_tps':>9}{'WALL_s':>9}"
    print(hdr); print("-" * 100)
    for r in RESULTS:
        print(f"{r['model']:<12}{r['scenario']:<20}{r['device']:<5}{r['prompt_tok']:>6}"
              f"{r['prefill_tps']:>9.0f}{r['out_tok']:>7}{r['decode_tps']:>9.1f}{r['wall_s']:>9.2f}")
    print("=" * 100)


if __name__ == "__main__":
    main()
