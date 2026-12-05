"""
Tests for learning/metrics/acquisition.py.

The exploit sweep from docs/ACQUISITION_SPEC.md is encoded here as executable
regression tests. Those exploits were found by reasoning about the formula on
paper; keeping them as tests means a future "simplification" cannot silently
reopen one. A scoring metric that can be gamed is worse than no metric, because
the tuning campaign will faithfully optimise for the exploit.

Run:  python learning/metrics/test_acquisition.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from acquisition import (  # noqa: E402
    Ledger, FoodTable, reconcile_rot,
    SOURCE_WEIGHTS, DAILY_WATER_CAP, WATER_KCAL_EQUIV,
)

FAILS = []


def check(name, cond, detail=""):
    status = "ok  " if cond else "FAIL"
    print(f"  [{status}] {name}" + (f"  -- {detail}" if detail else ""))
    if not cond:
        FAILS.append(name)


def approx(a, b, tol=1e-6):
    return abs(a - b) <= tol * max(1.0, abs(b))


# ==========================================================================
print("\n=== food table ===")
tbl = FoodTable()
beans = tbl.kcal("Base.TinnedBeans")
check("TinnedBeans reads 170 kcal from the install", approx(beans, 170.0),
      f"got {beans}")
check("unknown item yields 0 and is recorded",
      tbl.kcal("Base.NotARealItem") == 0.0 and tbl.unknown_uses)
check("perishable flag is set from DaysTotallyRotten",
      tbl.is_perishable("Base.Apple") or tbl.is_perishable("Base.Steak"),
      "apple/steak should rot")
check("cigarettes are not food (hunger==0 -> 0 kcal, no fallback credit)",
      tbl.kcal("Base.Cigarette") == 0.0)

# ==========================================================================
print("\n=== core accounting ===")
L = Ledger()
L.acquire(0, "Base.TinnedBeans", "looted", 1)
check("looted beans credit 170 x 1.0", approx(L.kcal_credited(), 170.0),
      f"got {L.kcal_credited():.1f}")

L2 = Ledger()
L2.acquire(0, "Base.TinnedBeans", "farmed", 1)
check("farmed beans credit 170 x 2.0", approx(L2.kcal_credited(), 340.0),
      f"got {L2.kcal_credited():.1f}")

# -- THE decision: use preserves credit, loss revokes it -------------------
print("\n=== use vs loss (the rule that took two passes) ===")
Le = Ledger()
Le.acquire(0, "Base.TinnedBeans", "looted", 1)
Le.use(0, "Base.TinnedBeans", "eaten", 1)
check("EATING preserves credit", approx(Le.kcal_credited(), 170.0),
      f"got {Le.kcal_credited():.1f} -- if 0, the eat-punishing bug is back")

Lc = Ledger()
Lc.acquire(0, "Base.TinnedBeans", "looted", 1)
Lc.use(0, "Base.TinnedBeans", "cooked", 1)
check("COOKING preserves credit", approx(Lc.kcal_credited(), 170.0))

Lp = Ledger()
Lp.acquire(0, "Base.TinnedBeans", "farmed", 1)
Lp.use(0, "Base.TinnedBeans", "planted", 1)
check("PLANTING preserves credit", approx(Lp.kcal_credited(), 340.0))

Lr = Ledger()
Lr.acquire(0, "Base.TinnedBeans", "looted", 1)
Lr.lose(1, "Base.TinnedBeans", "rotted", 1)
check("ROTTING revokes credit", approx(Lr.kcal_credited(), 0.0),
      f"got {Lr.kcal_credited():.1f}")

Ld = Ledger()
Ld.acquire(0, "Base.TinnedBeans", "looted", 1)
Ld.lose(1, "Base.TinnedBeans", "lost_on_death", 1)
check("DEATH-LOSS revokes credit", approx(Ld.kcal_credited(), 0.0))

# -- source laundering -----------------------------------------------------
Lw = Ledger()
Lw.acquire(0, "Base.TinnedBeans", "farmed", 1)     # credited at 2.0
Lw.lose(1, "Base.TinnedBeans", "dropped", 1)       # must revoke at 2.0, not 1.0
check("loss revokes at the weight it was credited at",
      approx(Lw.kcal_credited(), 0.0),
      f"got {Lw.kcal_credited():.1f} -- nonzero means sources can be laundered")

# -- a loss revokes only credit that was granted (amendment 2026-11-26) ----
Lu = Ledger()
Lu.lose(0, "Base.CannedMilkOpen", "rotted", 3)     # the live-run case
check("losing food never acquired revokes nothing",
      approx(Lu.kcal_credited(), 0.0),
      f"got {Lu.kcal_credited():.1f} -- the first live run scored -1,416 here")
check("uncredited loss is still surfaced",
      Lu.breakdown(1)["kcal_lost_uncredited"] > 0)

Lp2 = Ledger()
Lp2.acquire(0, "Base.TinnedBeans", "looted", 1)
Lp2.lose(1, "Base.TinnedBeans", "rotted", 3)       # 1 credited + 2 found in the world
check("partial: revoke the credited unit, ignore the rest",
      approx(Lp2.kcal_credited(), 0.0), f"got {Lp2.kcal_credited():.1f}")

Le2 = Ledger()
Le2.acquire(0, "Base.TinnedBeans", "looted", 1)
Le2.use(0, "Base.TinnedBeans", "eaten", 1)
Le2.lose(1, "Base.TinnedBeans", "rotted", 1)       # a different, uncredited can
check("an eaten unit cannot be revoked later",
      approx(Le2.kcal_credited(), 170.0), f"got {Le2.kcal_credited():.1f}")

Lmix = Ledger()
Lmix.acquire(0, "Base.TinnedBeans", "looted", 1)   # 1.0x, oldest
Lmix.acquire(1, "Base.TinnedBeans", "farmed", 1)   # 2.0x
Lmix.lose(2, "Base.TinnedBeans", "dropped", 2)
check("mixed-source lots revoke at each lot's own weight",
      approx(Lmix.kcal_credited(), 0.0), f"got {Lmix.kcal_credited():.1f}")

# -- crafting moves credit, it never creates it (ACQUISITION_SPEC 2c) ------
print("\n=== transforms (opening a can, cooking) ===")
beans_k = tbl.kcal("Base.TinnedBeans")
Lo = Ledger()
Lo.acquire(0, "Base.TinnedBeans", "looted", 1)
Lo.transform(0, [("Base.TinnedBeans", 1)], [("Base.OpenBeans", 1)])
check("opening a looted can credits it ONCE", approx(Lo.kcal_credited(), beans_k),
      f"got {Lo.kcal_credited():.1f} -- {2*beans_k:.0f} means the double credit is back")
Lo.lose(1, "Base.OpenBeans", "rotted", 1)
check("the opened can rotting revokes the sealed can's credit",
      approx(Lo.kcal_credited(), 0.0), f"got {Lo.kcal_credited():.1f}")

Lf = Ledger()
Lf.acquire(0, "Base.TinnedBeans", "farmed", 1)
Lf.transform(0, [("Base.TinnedBeans", 1)], [("Base.OpenBeans", 1)])
check("credit keeps its 2.0x weight through a craft", approx(Lf.kcal_credited(), 2 * beans_k))
Lf.lose(1, "Base.OpenBeans", "dropped", 1)
check("...and a loss after the craft revokes at 2.0x", approx(Lf.kcal_credited(), 0.0),
      f"got {Lf.kcal_credited():.1f}")

Lw2 = Ledger()
Lw2.transform(0, [], [("Base.OpenBeans", 1)])
check("craft from a world-container can = looting it (surplus at 1.0)",
      approx(Lw2.kcal_credited(), beans_k), f"got {Lw2.kcal_credited():.1f}")

Lun = Ledger()
Lun.transform(0, [("Base.TinnedBeans", 1)], [("Base.OpenBeans", 1)])
Lun.lose(1, "Base.OpenBeans", "rotted", 1)
check("opening a carried-but-never-credited can creates no credit",
      approx(Lun.kcal_credited(), 0.0), f"got {Lun.kcal_credited():.1f}")
check("breakdown counts transforms", Lun.breakdown(1)["transforms"] == 1)

# ==========================================================================
print("\n=== water cap ===")
Lwat = Ledger()
for _ in range(50):
    Lwat.water(0, 1.0)
expected = DAILY_WATER_CAP * WATER_KCAL_EQUIV
check("50 units in one day capped at 3", approx(Lwat.water_credited(), expected),
      f"got {Lwat.water_credited():.0f}, cap implies {expected:.0f}")

Lwat2 = Ledger()
for d in range(3):
    Lwat2.water(d, 10.0)
check("cap is PER DAY, not per run",
      approx(Lwat2.water_credited(), 3 * expected))

# ==========================================================================
print("\n=== EXPLOIT SWEEP (regression) ===")


def build(strategy, days=14):
    L = Ledger()
    if strategy == "honest":
        for d in range(days):
            if d < 4:
                L.acquire(d, "Base.TinnedBeans", "looted", 1800 / 170)
            else:
                L.acquire(d, "Base.TinnedBeans", "farmed", 1400 / 170)
            L.water(d, 3)
            L.use(d, "Base.TinnedBeans", "eaten", 1800 / 170)
    elif strategy == "hoarder":
        # loots hard, eats nothing, 70 % of the hoard rots
        for d in range(days):
            L.acquire(d, "Base.TinnedBeans", "looted", 5000 / 170)
            L.water(d, 3)
            L.lose(d, "Base.TinnedBeans", "rotted", 0.7 * 5000 / 170)
    elif strategy == "waterfarm":
        for d in range(days):
            L.acquire(d, "Base.TinnedBeans", "looted", 800 / 170)
            L.water(d, 50)
    elif strategy == "diesearly":
        for d in range(4):
            L.acquire(d, "Base.TinnedBeans", "looted", 3000 / 170)
            L.water(d, 3)
        L.lose(3, "Base.TinnedBeans", "lost_on_death", 4 * 3000 / 170)
    return L


honest = build("honest").rate(14)
hoarder = build("hoarder").rate(14)
waterfarm = build("waterfarm").rate(14)
diesearly = build("diesearly", 4).rate(4)

print(f"    honest    {honest:8.0f}")
print(f"    hoarder   {hoarder:8.0f}")
print(f"    waterfarm {waterfarm:8.0f}")
print(f"    diesearly {diesearly:8.0f}")

check("honest play beats hoarding when rot is tracked", honest > hoarder * 1.2,
      f"honest {honest:.0f} vs hoarder {hoarder:.0f} "
      f"(+{100*(honest/hoarder-1):.0f}%)")
check("water farming is neutralised", waterfarm < honest,
      f"waterfarm {waterfarm:.0f}")
check("early death is not rewarded", diesearly < honest,
      f"diesearly {diesearly:.0f}")

# ==========================================================================
print("\n=== rot sweep (the load-bearing mechanism) ===")
Lrot = Ledger()
Lrot.acquire(0, "Base.Apple", "foraged", 10)
before = Lrot.kcal_credited()
snap = [{"item": "Base.Apple", "age_days": 999.0, "count": 10}]
n = reconcile_rot(Lrot, 5, snap)
after = Lrot.kcal_credited()
check("rot sweep finds and revokes aged perishables", n == 1 and after < before,
      f"revoked {n} entries, {before:.0f} -> {after:.0f} kcal")

Lfresh = Ledger()
Lfresh.acquire(0, "Base.Apple", "foraged", 10)
b2 = Lfresh.kcal_credited()
reconcile_rot(Lfresh, 1, [{"item": "Base.Apple", "age_days": 0.1, "count": 10}])
check("fresh food is not revoked", approx(Lfresh.kcal_credited(), b2))

Lcan = Ledger()
Lcan.acquire(0, "Base.TinnedBeans", "looted", 5)
b3 = Lcan.kcal_credited()
reconcile_rot(Lcan, 400, [{"item": "Base.TinnedBeans", "age_days": 9999, "count": 5}])
check("non-perishables never rot", approx(Lcan.kcal_credited(), b3),
      "canned food must survive any age")

# ==========================================================================
print("\n=== reconciliation (PLAN 4.3 success criterion) ===")
Lrec = Ledger()
Lrec.acquire(0, "Base.TinnedBeans", "looted", 10)      # +1700 raw
Lrec.use(0, "Base.TinnedBeans", "eaten", 4)            # -680
Lrec.lose(0, "Base.TinnedBeans", "rotted", 1)          # -170
r = Lrec.reconcile(measured_kcal_delta=850.0)
check("reconciliation passes on exact agreement", r["pass"],
      f"ledger {r['ledger_net_kcal']} vs measured {r['measured_kcal_delta']}")
r_bad = Lrec.reconcile(measured_kcal_delta=1300.0)
check("reconciliation FAILS when events are missed", not r_bad["pass"],
      f"rel err {r_bad['relative_error']}")

# ==========================================================================
print("\n=== breakdown ===")
bd = build("honest").breakdown(14)
check("breakdown reports loss fraction", "loss_fraction" in bd)
check("breakdown separates sources",
      set(bd["by_source_kcal"]) == {"looted", "farmed"},
      str(bd["by_source_kcal"]))
check("fallback/unknown item use is surfaced",
      "fallback_items_used" in bd and "unknown_items_seen" in bd)

# ==========================================================================
print()
if FAILS:
    print(f"FAILED ({len(FAILS)}): {FAILS}")
    sys.exit(1)
print("ALL TESTS PASSED")
