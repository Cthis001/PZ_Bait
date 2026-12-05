"""
Honest prefill benchmark.

llm_bench.py reuses identical prompts, so Ollama's prefix cache serves the
prompt for free and prefill looks like 20,000 tok/s. That is a lie for our
workload IF the prompt changes every call.

This measures:
  cold   = unique prompt every call (nothing cached)  -> worst case
  shared = fixed system+menu prefix, unique tail      -> what a real design gets
           (the shared prefix IS cacheable; only the tail is re-prefilled)

Usage: python bench/prefill_bench.py
"""
import json, os, random, statistics, string, sys, time, urllib.request

OLLAMA = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
MODELS = ["qwen3:1.7b", "qwen3:4b"]
REPEATS = 3

PREFIX = (
    "You are the strategic planner for a Project Zomboid survivor named Tom. "
    "Choose exactly one goal: LOOT_BUILDING, FIND_WATER, FIND_FOOD, FLEE, FIGHT, "
    "FORTIFY, SLEEP, CRAFT, FARM, REPAIR_VEHICLE, FORAGE, TRAVEL, HELP_PLAYER, "
    "WITHDRAW, IDLE. Reply with the goal name only.\n"
) * 6  # ~750 tokens of stable prefix


def rand_state(n_tokens: int) -> str:
    """Unique pseudo-state text of roughly n_tokens."""
    words = []
    while len(words) < n_tokens:
        words.append(random.choice(["zombie", "counter", "fridge", "door", "player",
                                    "tile", "aware", "unsearched", "bleeding", "rain"]))
        words.append(str(random.randint(1000, 99999)))
    return " ".join(words[:n_tokens])


def call(model, prompt, num_gpu, num_predict=1):
    body = {"model": model, "prompt": prompt, "stream": False, "think": False,
            "keep_alive": "10m",
            "options": {"num_predict": num_predict, "temperature": 0.0,
                        "num_ctx": 4096, "num_gpu": num_gpu, "num_thread": 8}}
    req = urllib.request.Request(OLLAMA + "/api/generate",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=600) as r:
        out = json.loads(r.read())
    return {"wall_s": time.perf_counter() - t0,
            "ptok": out.get("prompt_eval_count", 0),
            "pdur": out.get("prompt_eval_duration", 0) * 1e-9}


def main():
    rows = []
    for model in MODELS:
        for backend, num_gpu in (("cpu", 0), ("gpu", 99)):
            for mode in ("cold_900", "shared_prefix_150tail"):
                try:
                    if mode == "cold_900":
                        mk = lambda: rand_state(880) + "\nGOAL:"          # noqa: E731
                    else:
                        mk = lambda: PREFIX + rand_state(150) + "\nGOAL:"  # noqa: E731
                    call(model, mk(), num_gpu)                              # warm model
                    if mode != "cold_900":
                        call(model, mk(), num_gpu)                          # seed prefix cache
                    runs = [call(model, mk(), num_gpu) for _ in range(REPEATS)]
                except Exception as e:                                       # noqa: BLE001
                    print(f"FAIL {model} {backend} {mode}: {e}", file=sys.stderr)
                    continue
                ptok = runs[0]["ptok"]
                pdur = statistics.median(r["pdur"] for r in runs)
                wall = statistics.median(r["wall_s"] for r in runs)
                rows.append({"model": model, "backend": backend, "mode": mode,
                             "prompt_tok": ptok, "prefill_s": round(pdur, 3),
                             "prefill_tps": round(ptok / max(pdur, 1e-6), 1),
                             "wall_s": round(wall, 3)})
                print(f"{model:>10} {backend:>3} {mode:<22} ptok={ptok:>5} "
                      f"prefill={pdur:>6.3f}s ({ptok/max(pdur,1e-6):>7.1f} t/s) "
                      f"wall={wall:>6.3f}s", flush=True)

    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "prefill_results.json"), "w") as f:
        json.dump(rows, f, indent=2)
    print("\nwrote bench/prefill_results.json")


if __name__ == "__main__":
    main()
