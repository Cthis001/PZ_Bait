"""
ZOMBIE latency benchmark.

Answers one question: what is the wall-clock cost of an LLM decision at each
of the four candidate designs, on CPU and on the 3070 Ti?

Designs (increasing speed, decreasing expressiveness):
  D1 "verbose"   ~900 prompt tok, 250 output tok   -- the PLAN.md v1 planner
  D2 "terse"     ~900 prompt tok,  24 output tok   -- minimal JSON goal
  D3 "cached"    ~150 delta tok,   24 output tok   -- prefix-cached prompt
  D4 "classify"  ~150 delta tok,    1 output tok   -- single-token goal pick

Usage:  python bench/llm_bench.py            (writes bench/results.json + .md)
"""
import json, os, statistics, sys, time, urllib.request

OLLAMA = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
MODELS = ["qwen3:1.7b", "qwen3:4b"]
REPEATS = 3

FILLER = ("Tile 10710,9423 counter unsearched. Tile 10711,9423 fridge unsearched. "
          "Zombie 8812 at 7.2 tiles, aware, line of sight. Player Dave at 8.1 tiles. ")


def _tok_pad(target_tokens: int) -> str:
    """Rough filler sized to ~target_tokens (~4 chars/token)."""
    s = FILLER * (target_tokens // 20 + 1)
    return s[: target_tokens * 4]


SYSTEM = (
    "You are the strategic planner for a Project Zomboid survivor named Tom. "
    "Choose exactly one goal from this menu: LOOT_BUILDING, FIND_WATER, FIND_FOOD, "
    "FLEE, FIGHT, FORTIFY, SLEEP, CRAFT, FARM, REPAIR_VEHICLE, FORAGE, TRAVEL, "
    "HELP_PLAYER, WITHDRAW, IDLE.\n"
)

DESIGNS = {
    # name: (prompt_tokens, max_output_tokens, keep_alive_prefix)
    "D1_verbose":  (900, 250),
    "D2_terse":    (900,  24),
    "D3_cached":   (150,  24),
    "D4_classify": (150,   1),
}


def call(model: str, prompt: str, num_predict: int, num_gpu: int, system: str = SYSTEM):
    body = {
        "model": model,
        "prompt": prompt,
        "system": system,
        "stream": False,
        "think": False,
        "keep_alive": "10m",
        "options": {
            "num_predict": num_predict,
            "temperature": 0.0,
            "num_ctx": 4096,
            "num_gpu": num_gpu,       # 0 = pure CPU, 99 = offload all layers
            "num_thread": 8,
        },
    }
    req = urllib.request.Request(
        OLLAMA + "/api/generate",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=600) as r:
        out = json.loads(r.read())
    wall = time.perf_counter() - t0
    ns = 1e-9
    return {
        "wall_s": round(wall, 3),
        "prompt_tok": out.get("prompt_eval_count", 0),
        "prefill_s": round(out.get("prompt_eval_duration", 0) * ns, 3),
        "out_tok": out.get("eval_count", 0),
        "decode_s": round(out.get("eval_duration", 0) * ns, 3),
        "load_s": round(out.get("load_duration", 0) * ns, 3),
        "text": (out.get("response") or "")[:80],
    }


def main():
    results = []
    for model in MODELS:
        for backend, num_gpu in (("cpu", 0), ("gpu", 99)):
            for dname, (ptok, otok) in DESIGNS.items():
                prompt = _tok_pad(ptok) + "\nGOAL:"
                try:
                    call(model, prompt, otok, num_gpu)          # warm/load
                    runs = [call(model, prompt, otok, num_gpu) for _ in range(REPEATS)]
                except Exception as e:                            # noqa: BLE001
                    print(f"FAIL {model} {backend} {dname}: {e}", file=sys.stderr)
                    continue
                med = lambda k: round(statistics.median(r[k] for r in runs), 3)  # noqa: E731
                row = {
                    "model": model, "backend": backend, "design": dname,
                    "prompt_tok": runs[0]["prompt_tok"], "out_tok": med("out_tok"),
                    "prefill_s": med("prefill_s"), "decode_s": med("decode_s"),
                    "wall_s": med("wall_s"),
                    "prefill_tps": round(runs[0]["prompt_tok"] / max(med("prefill_s"), 1e-6), 1),
                    "decode_tps": round(med("out_tok") / max(med("decode_s"), 1e-6), 1),
                }
                results.append(row)
                print(f"{model:>10} {backend:>3} {dname:<12} "
                      f"wall={row['wall_s']:>7.3f}s  "
                      f"prefill={row['prefill_s']:>6.3f}s ({row['prefill_tps']:>7.1f} t/s)  "
                      f"decode={row['decode_s']:>6.3f}s ({row['decode_tps']:>6.1f} t/s)",
                      flush=True)

    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "results.json"), "w") as f:
        json.dump(results, f, indent=2)

    lines = ["| model | backend | design | prompt tok | out tok | prefill s | decode s | **wall s** | prefill t/s | decode t/s |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r['model']} | {r['backend']} | {r['design']} | {r['prompt_tok']} | "
                     f"{r['out_tok']:.0f} | {r['prefill_s']:.3f} | {r['decode_s']:.3f} | "
                     f"**{r['wall_s']:.3f}** | {r['prefill_tps']} | {r['decode_tps']} |")
    with open(os.path.join(here, "results.md"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\nwrote bench/results.json and bench/results.md")


if __name__ == "__main__":
    main()
