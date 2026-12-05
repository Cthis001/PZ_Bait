"""
fightcam.py <run_dir> <seconds> -- KILL LOOP (user, 2026-12-03: "take screen
shots and or videos to see what is happening in game during attacks").

The game draws with OpenGL: a Windows grab of its window (BitBlt, PrintWindow
with PW_RENDERFULLCONTENT) returned its first frame -- the photosensitivity
warning -- for the whole of sprints k1 and k2. So the MOD takes the shots:
ZBB_Reflex (cfg cam=1) calls Core.TakeFullScreenshot every CAM_MS while a
zombie is within CAM_R, which writes a full-size PNG to Zomboid/Screenshots.

This script moves each new PNG from there into <run_dir>/cam/ as a WIDTH-wide
JPEG named by its wall time in ms, and writes cam/frames.jsonl: the file, the
time, Tom's health and the zombies within 5 tiles (from state.json, read as
the shot is filed -- within ~0.5 s of it).

tools/fightcam.py --gif <cam_dir> <t0_ms> <t1_ms> makes a GIF of a window.
"""
from __future__ import annotations

import json
import os
import sys
import time

from PIL import Image

ZHOME = os.path.join(os.path.expanduser("~"), "Zomboid")
SHOTS = os.path.join(ZHOME, "Screenshots")
STATE = os.path.join(ZHOME, "Lua", "zombie", "state.json")
WIDTH = 960
NEAR = 5.0


def read_state():
    for _ in range(3):
        try:
            with open(STATE, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            time.sleep(0.03)
    return None


def file_new(cam, meta, t_start, seen):
    n = 0
    try:
        names = os.listdir(SHOTS)
    except OSError:
        return 0
    for name in sorted(names):
        if not name.lower().endswith(".png") or name in seen:
            continue
        path = os.path.join(SHOTS, name)
        try:
            mt = os.path.getmtime(path)
            if mt < t_start:
                seen.add(name)
                continue
            if time.time() - mt < 0.5:          # still being written
                continue
            img = Image.open(path)
            img.load()
        except (OSError, ValueError):
            continue
        if img.width > WIDTH:
            img = img.resize((WIDTH, int(img.height * WIDTH / img.width)))
        out = f"{int(mt * 1000)}.jpg"
        img.convert("RGB").save(os.path.join(cam, out), quality=75)
        st = read_state()
        hp, zs = None, []
        if st:
            hp = st.get("self", {}).get("health")
            zs = [{k: z.get(k) for k in ("id", "dist", "prone", "aware")}
                  for z in st.get("vision", {}).get("zombies", []) if z.get("dist", 99) <= NEAR]
        meta.write(json.dumps({"f": out, "t": round(mt, 2), "hp": hp, "z": zs}) + "\n")
        meta.flush()
        seen.add(name)
        try:
            os.remove(path)
        except OSError:
            pass
        n += 1
    return n


def run(run_dir: str, seconds: float) -> None:
    cam = os.path.join(run_dir, "cam")
    os.makedirs(cam, exist_ok=True)
    t_start = time.time() - 5
    t_end = time.time() + seconds
    seen, total = set(), 0
    with open(os.path.join(cam, "frames.jsonl"), "a", encoding="utf-8") as meta:
        while time.time() < t_end:
            k = file_new(cam, meta, t_start, seen)
            if k:
                total += k
                print(f"{time.strftime('%H:%M:%S')} filed {k} (total {total})", flush=True)
            time.sleep(0.3)
        time.sleep(1.0)
        total += file_new(cam, meta, t_start, seen)
    print(f"done: {total} shots", flush=True)


def gif(cam: str, t0_ms: int, t1_ms: int, ms_per_frame: int = 500) -> str:
    names = sorted(n for n in os.listdir(cam) if n.endswith(".jpg") and t0_ms <= int(n[:-4]) <= t1_ms)
    frames = [Image.open(os.path.join(cam, n)) for n in names]
    out = os.path.join(cam, f"fight_{t0_ms}.gif")
    if frames:
        frames[0].save(out, save_all=True, append_images=frames[1:], duration=ms_per_frame, loop=0)
    return out


if __name__ == "__main__":
    if sys.argv[1] == "--gif":
        print(gif(sys.argv[2], int(sys.argv[3]), int(sys.argv[4])))
    else:
        run(sys.argv[1], float(sys.argv[2]))
