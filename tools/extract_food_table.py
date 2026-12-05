"""
Extract the food nutrition table from the Project Zomboid install.

WHY THIS EXISTS: acquisition_rate credits kcal per item. Hand-maintaining a
calorie table for ~600 items would rot the moment the game patches. We read the
game's own scripts instead, and regenerate whenever the install changes.

Output: learning/data/food_table.json
    { "Base.TinnedBeans": {"kcal": 170.0, "hunger": null,
                           "days_fresh": null, "days_rotten": null,
                           "perishable": false}, ... }

Run:  python tools/extract_food_table.py
"""
import json, os, re, sys

PZ = r"C:/Program Files (x86)/Steam/steamapps/common/ProjectZomboid"
SRC = os.path.join(PZ, "media/scripts/generated/items/food.txt")
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HERE, "learning", "data", "food_table.json")

NUM = r"[-+]?[0-9]*\.?[0-9]+"
FIELDS = {
    "kcal":        re.compile(rf"\bCalories\s*=\s*({NUM})", re.I),
    "hunger":      re.compile(rf"\bHungerChange\s*=\s*({NUM})", re.I),
    "thirst":      re.compile(rf"\bThirstChange\s*=\s*({NUM})", re.I),
    "days_fresh":  re.compile(rf"\bDaysFresh\s*=\s*({NUM})", re.I),
    "days_rotten": re.compile(rf"\bDaysTotallyRotten\s*=\s*({NUM})", re.I),
}
ITEM_RE = re.compile(r"^\s*item\s+([A-Za-z0-9_]+)\s*$", re.M)


def parse(text):
    """Split into `item NAME { ... }` blocks by brace depth.

    A regex alone cannot do this: item blocks contain nested braces, so
    depth counting is required to find the true end of each block.
    """
    out = {}
    for m in ITEM_RE.finditer(text):
        name = m.group(1)
        i = text.find("{", m.end())
        if i < 0:
            continue
        depth, j = 0, i
        while j < len(text):
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        body = text[i:j]
        rec = {}
        for key, rx in FIELDS.items():
            mm = rx.search(body)
            rec[key] = float(mm.group(1)) if mm else None
        # Perishable = the game gives it a rot clock.
        rec["perishable"] = rec["days_rotten"] is not None
        out[name] = rec
    return out


def main():
    if not os.path.exists(SRC):
        print(f"NOT FOUND: {SRC}")
        return 2
    text = open(SRC, encoding="utf-8", errors="replace").read()
    items = parse(text)

    with_kcal = sum(1 for v in items.values() if v["kcal"] is not None)
    with_hunger = sum(1 for v in items.values() if v["hunger"] is not None)
    # The gap that the spec warned about: items we must estimate for.
    fallback = [k for k, v in items.items()
                if v["kcal"] is None and v["hunger"] is not None]
    neither = [k for k, v in items.items()
               if v["kcal"] is None and v["hunger"] is None]
    perish = sum(1 for v in items.values() if v["perishable"])

    print(f"items parsed        : {len(items)}")
    print(f"  with Calories     : {with_kcal}")
    print(f"  with HungerChange : {with_hunger}")
    print(f"  perishable        : {perish}")
    print(f"  NEED FALLBACK     : {len(fallback)}  (hunger but no calories)")
    print(f"  no nutrition data : {len(neither)}")
    if fallback:
        print(f"    e.g. {sorted(fallback)[:8]}")
    if neither:
        print(f"    e.g. {sorted(neither)[:8]}")

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    payload = {
        "_meta": {
            "source": SRC,
            "items": len(items),
            "with_calories": with_kcal,
            "needs_fallback": len(fallback),
            "fallback_items": sorted(fallback),
        },
        "items": {f"Base.{k}": v for k, v in sorted(items.items())},
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=1)
    print(f"\nWROTE {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
