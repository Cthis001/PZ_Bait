"""
Exercise the PAIRED/BANDED accumulator in ZBPerf_Sampler.lua without the game.

Why this exists: the loaded outdoor test costs 20 minutes of your time and cannot
be repeated under identical conditions -- zombie encounters are not reproducible.
A silent bug in the arm alternation or band bucketing would be discovered only
AFTER the run, with no way to recover the data.

So: simulate a session. Feed synthetic frame gaps with a KNOWN injected cost in
the "full" arm, and confirm the report recovers that cost per band.
"""
import os, re, sys
from lupa import LuaRuntime

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMP = os.path.join(HERE, "mods", "ZombieSpikeNV1", "42", "media", "lua",
                    "client", "ZBPerf_Sampler.lua")

lua = LuaRuntime(unpack_returned_tuples=True)

CLOCK = {"t": 0}
lua.globals().py_now = lambda: CLOCK["t"]
lua.execute("function getTimestampMs() return py_now() end")
lua.execute(open(SAMP, encoding="utf-8").read())

S = lua.globals().ZBPerfSampler
S.start()

# ---- simulate ---------------------------------------------------------
# Ground truth: the game costs BASE ms/frame at a given zombie count, and our
# writes add INJECT ms while the "full" arm is active. Can the report find it?
BASE   = {0: 16.0, 3: 18.0, 7: 22.0, 14: 30.0, 25: 45.0}
INJECT = 3.0
ALT_S  = 10
random_seed = 12345

import random
random.seed(random_seed)

t = 0
arm = "off"
next_alt = ALT_S * 1000
zseq = [0]*60 + [3]*60 + [7]*90 + [14]*60 + [25]*40 + [7]*40 + [0]*30
sec = 0
frame_log = []

for z in zseq:                      # one entry per simulated second
    S.setZombieCount(z)
    base = BASE[z]
    # generate a second's worth of frames
    elapsed = 0.0
    while elapsed < 1000.0:
        gap = base + random.uniform(-1.5, 1.5)
        if arm == "full":
            gap += INJECT
        elapsed += gap
        t += int(round(gap))
        CLOCK["t"] = t
        S.onRenderTick()
        frame_log.append((z, arm, gap))
    sec += 1
    if t >= next_alt:
        next_alt = t + ALT_S * 1000
        arm = "full" if arm == "off" else "off"
        S.arm = arm

# ---- verify -----------------------------------------------------------
lines = list(S.pairedLines().values())
print("PAIRED REPORT")
for l in lines:
    print("  " + l)

fail = 0
print()
print("recovered delta vs injected ground truth (%.2f ms):" % INJECT)
hdr_skipped = False
found_any = False
for l in lines:
    parts = l.split()
    if not hdr_skipped:
        hdr_skipped = True
        continue
    if len(parts) >= 6 and parts[5] not in ("n/a",):
        try:
            d = float(parts[5])
        except ValueError:
            continue
        found_any = True
        err = abs(d - INJECT)
        ok = err < 0.75          # tolerance: sim noise + ms rounding
        print(f"  band {parts[0]:<6} delta={d:+.2f}  err={err:.2f}  {'OK' if ok else '*** OFF'}")
        if not ok:
            fail = 1

if not found_any:
    print("  *** NO BANDS PRODUCED A DELTA -- pairing is broken")
    fail = 1

# arms must both be populated in the busy bands
print()
print("arm balance per band (both arms need frames for a valid comparison):")
for i in range(1, 6):
    o = S.pair["off"][i]
    f = S.pair["full"][i]
    if o.frames or f.frames:
        ratio = min(o.frames, f.frames) / max(1, max(o.frames, f.frames))
        flag = "OK" if ratio > 0.25 else "skewed"
        print(f"  band {S.ZBAND_NAMES[i]:<6} off={int(o.frames):6d} full={int(f.frames):6d}  {flag}")

print()
print("FAIL" if fail else "PAIRED ACCUMULATOR VERIFIED")
sys.exit(1 if fail else 0)
