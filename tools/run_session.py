"""
Run Project Zomboid play sessions with nobody at the keyboard.

    python tools/run_session.py --minutes 20              # one session
    python tools/run_session.py --minutes 30 --sessions 4 # back to back
    python tools/run_session.py --dry-run                 # checks only

What one session does:
  1. preflight: refuse if the game client is already running; kill only
     ORPHANED dedicated servers (java running zombie.network.GameServer with
     no client alive) -- they hold UDP 16261 and break the next launch
  2. back up the world (Saves/Multiplayer/<server>) and db/<server>.db
  3. start the dedicated server (same command as ProjectZomboidServer.bat,
     -servername itchy -> the SAME world the coop host loads) and wait for
     "*** SERVER STARTED ****"
  4. write Zomboid/Lua/zombie/autorun.txt with a short expiry, launch the
     client; the ZombieAuto mod joins from the main menu
  5. click through "click to start" (posted to the game window, no focus
     stealing) until the mod reports in_game
  6. the mod starts the ledger, heartbeats, and quits after --minutes or 15 s
     after a death; this script enforces hard timeouts on every stage
  7. delete autorun.txt, slice the new ledger lines, score them, write
     learning/runs/<run_id>/

A death does not end the session: the mod respawns him in game as Tom with
the exact build (see ZBAuto.BUILD) and checks the new character has it.
--no-respawn restores quit-on-death. The loop stops on a failed respawn or a
wrong build. Still manual: JOINING with an already-dead character (only
happens if the game died between a death and the respawn).

Account: the client joins as --user (default "Tom", the username that owns
the existing character in players.db). The server password for that account
is generated once and kept in Zomboid/zombie_autorun_account.txt, outside the
project folder.
"""
from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import json
import math
import re
import os
import random
import secrets
import shutil
import subprocess
import sys
import time
from ctypes import wintypes

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "learning", "metrics"))

GAME = r"C:\Program Files (x86)\Steam\steamapps\common\ProjectZomboid"
ZHOME = os.path.join(os.path.expanduser("~"), "Zomboid")
LUA_DIR = os.path.join(ZHOME, "Lua", "zombie")
# --start-at towns: houses from the game's own media/maps/<town>/spawnpoints.lua (42.22.2)
# (ground-floor ones). Rosewood's: 10 houses; the first is the default start.
TOWNS = {"rosewood": [(7976, 11402, 0), (7822, 11286, 0), (8035, 11560, 0), (8303, 11689, 0),
                      (8495, 11550, 0), (7989, 11755, 0), (8114, 12223, 0), (8431, 12135, 0),
                      (7995, 11414, 0), (8446, 11729, 0)],
         # run #4 (20261203_042923_s1): Rosewood picked clean by game day 46 (99
         # containers, 2 food items). Riverside's ground-floor town-centre houses.
         "riverside": [(6067, 5457, 0), (6021, 5364, 0), (6076, 5375, 0), (6117, 5473, 0),
                       (6167, 5412, 0), (6081, 5344, 0), (6327, 5412, 0), (6408, 5498, 0),
                       (6443, 5562, 0), (6502, 5517, 0)],
         # quietest in two live probes (20261203_100554_s1, …102057_s1): 0 seen in
         # 30 s and 60 s (Riverside 5 and 2, March Ridge 5 and 37). Its
         # spawnpoints.lua has one point; the other two are where Tom stood.
         "irvington": [(1912, 14381, 0), (1890, 14399, 0), (1865, 14403, 0)],
         # PLAN 3.4a: the M3 / tuning seed panel (SCORING_TEMPLATE Part 8), the 10
         # poor_houses points of media/maps/Muldraugh, KY/spawnpoints.lua, in panel
         # order. --start-at muldraugh:N starts at panel point N (0-9).
         "muldraugh": [(10695, 9383, 0), (10819, 9437, 0), (10997, 9699, 0), (10776, 9764, 0),
                       (10718, 9989, 0), (10911, 10037, 0), (10720, 10195, 0), (10637, 10267, 0),
                       (10770, 10271, 0), (10721, 10630, 0)]}
PANEL_TOWN = "muldraugh"
# --probe-towns: the game's own spawnpoints.lua (42.22.2) for each map folder
PROBE_TOWNS = {"Brandenburg": (2152, 6089, 0), "Ekron": (411, 9761, 0), "Echo Creek": (3573, 10899, 0),
               "Fallas Lake": (7213, 8288, 0), "Irvington": (1912, 14381, 0), "March Ridge": (9883, 12812, 0),
               "Valley Station": (12595, 5330, 0), "West Point": (11308, 6671, 0), "Riverside": (6067, 5457, 0),
               "Rosewood": (8303, 11689, 0)}
PROBE_WAIT_S = 30
START_NEAR = 300         # already this close to the start point: no teleport
# a panel start (PLAN 3.4a) is exact: the server's own spawn is in Muldraugh, within
# START_NEAR of most panel points, so with 300 no teleport would ever be sent
PANEL_NEAR = 3
# 3.4d rerun (2026-12-13): after a teleport the harness sleeps 4 s and reads at
# 1 Hz; the agent had walked him 4+ tiles off the panel point by then, so the
# landing was never seen as "there" and read as another respawn: 5 teleports
# a life. A read within ARRIVE_R of where we just sent him is the landing.
ARRIVE_R = 30
RESPAWN_SETTLE_S = 15     # a second far jump this soon after a respawn read is the same respawn
LIFE_JUMP = 100           # Tom moved this far between two 1 Hz reads: a respawn
# sprint v3 (20261130_191207_s1): a teleport sent while a reflex flee was mid-
# sprint left every later walk "stopped" on its first tick, even to a shelf 1
# tile away -- 16 minutes stuck at full health. Teleport only when he is idle
# (no action running or queued), or after START_IDLE_WAIT s of waiting for it.
START_IDLE_WAIT = 30
# 3-hour run 4 (20261201_054316_s1): a respawn teleported to a start house that
# already had a horde of 9-10 round it, and died 36 s later. A landing with
# LANDING_MAX_Z+ zombies within LANDING_R tiles in the first LANDING_CHECK_S s
# counts as a death there, and he goes straight on to the next-best house.
# Death spots are kept across sessions in START_DEATHS.
LANDING_CHECK_S, LANDING_R, LANDING_MAX_Z = 20, 12, 4
# sprint v14 (20261201_142832_s1): a respawn at the server spawn had a horde
# on it and died 32 s in, still waiting -- 10 s, then up to START_IDLE_WAIT for
# him to stop fleeing. With any zombie within LANDING_R, leaving IS the escape:
# teleport after DANGER_DELAY_S, no idle wait.
DANGER_DELAY_S = 3
START_DEATHS = os.path.join(os.path.expanduser("~"), "Zomboid", "zombie_start_deaths.json")



class StartTracker:
    """--start-at: once per life, teleport Tom to the start point unless he is
    already within START_NEAR of it. tick() returns (teleport_now, log_line).

    A new life is a dead state read, or -- soak 5 (20261130_171742_s1) -- a
    jump of LIFE_JUMP+ tiles to somewhere far from the start point: the
    auto-respawn is quicker than the 1 Hz loop, which never read a dead state,
    so every respawn stayed at the server's spawn (Muldraugh, 3,400 tiles off)
    and died there, 5 deaths in 4 minutes, 2 with 0 hours survived.

    Several start points (a town's spawn houses): each new life goes to the one
    furthest from every death so far -- sprint v3 (20261130_191207_s1): all the
    Rosewood deaths were within 120 tiles of the one start house, where each
    respawn was sent straight back. tick() returns the point to teleport to."""

    def __init__(self, start, deaths_path=None, near=START_NEAR):
        self.points = list(start) if isinstance(start, list) else [start]
        self.near = near
        self.start = self.points[0]
        self.deaths = []
        self.deaths_path = deaths_path
        self.sent_at, self.sent_to = None, None
        if deaths_path and os.path.exists(deaths_path):
            try:
                with open(deaths_path, encoding="utf-8") as f:
                    self.deaths = [tuple(d) for d in json.load(f)][-30:]
                if self.deaths:
                    self._choose()
            except (OSError, ValueError, TypeError):
                self.deaths = []
        self.done, self.tries = False, 0
        self.arrive = None                     # where the last teleport sent him, until seen there
        self.last_pos, self.life_t = None, None
        self.busy_since = None
        self.first = True

    def _far(self, x, y):
        return math.hypot(x - self.start[0], y - self.start[1]) > self.near

    def tick(self, me, now, in_game_s, zombie_dists=None):
        msg = None
        # a bad landing (see LANDING_MAX_Z): that house counts as a death, go on at once.
        # One start point (a panel point): there is nowhere else to go, and sending him
        # back into the same crowd helps nothing (3.4d run 3, 09:00: tries 2-3 to the
        # same point), so the reflexes handle it.
        if (len(self.points) > 1 and self.sent_at and now - self.sent_at <= LANDING_CHECK_S and zombie_dists is not None
                and me.get("x") is not None and not me.get("dead")
                and math.hypot(me["x"] - self.sent_to[0], me["y"] - self.sent_to[1]) <= 30
                and sum(1 for d in zombie_dists if d is not None and d <= LANDING_R) >= LANDING_MAX_Z):
            bad = self.sent_to
            self.sent_at = None
            self._died_at(bad)
            self.last_pos = (me["x"], me["y"])
            if self.tries < 5:
                self.tries += 1
                self.sent_at, self.sent_to = now, self.start
                self.arrive = self.start
                return self.start, (f"START: bad landing at {bad[0]},{bad[1]} ({LANDING_MAX_Z}+ zombies within "
                                    f"{LANDING_R}) -> teleportto {self.start} (try {self.tries})")
        if me.get("dead"):
            if self.last_pos:                       # once per death: last_pos is cleared below
                self._died_at(self.last_pos)
            self.done, self.tries, self.life_t = False, 0, None
            self.last_pos = None
            self.arrive = None
            return False, None
        x, y = me.get("x"), me.get("y")
        if x is None:
            return False, None
        if self.arrive and math.hypot(x - self.arrive[0], y - self.arrive[1]) <= ARRIVE_R:
            self.arrive = None                 # our own teleport landed: he is there
            self.done = True
            self.last_pos = (x, y)
            return False, None
        if self.last_pos and self._far(x, y) and math.hypot(x - self.last_pos[0], y - self.last_pos[1]) > LIFE_JUMP:
            if self.life_t is not None and now - self.life_t < RESPAWN_SETTLE_S and not self.done:
                # the same respawn read twice while the client places him (3.4d rerun,
                # 06:15: two "new life" lines 2 s apart, one respawn in agent.jsonl)
                self.last_pos = (x, y)
                return False, None
            self._died_at(self.last_pos)
            self.done, self.tries, self.life_t, self.busy_since = False, 0, now, None
            msg = f"START: a new life at {x:.0f},{y:.0f} (respawn); next start {self.start[0]},{self.start[1]}"
        self.last_pos = (x, y)
        if self.first:
            self.first = False
            # a life left on a start point's CORNER by an old whole-number teleport
            # (stuck: every path fails) -> once, to that point's middle
            for q in self.points:
                if math.hypot(x - q[0], y - q[1]) <= 2 and (abs(x - q[0] - 0.5) > 0.3 or abs(y - q[1] - 0.5) > 0.3):
                    self.start, self.tries = q, 1
                    return q, f"START: on the corner of start point {q[0]},{q[1]} -> its middle"
        if self.done or self.tries >= 5:
            return False, msg
        if not self._far(x, y):
            self.done = True
            return False, msg
        danger = zombie_dists is not None and any(d is not None and d <= LANDING_R for d in zombie_dists)
        if now - max(in_game_s, self.life_t or 0) > (DANGER_DELAY_S if danger else 10):
            busy = bool(me.get("busy") or me.get("action_queue")) and not danger
            if busy:
                self.busy_since = getattr(self, "busy_since", None) or now
                if now - self.busy_since < START_IDLE_WAIT:
                    return False, msg
            self.busy_since = None
            self.tries += 1
            t = f"START: teleportto {self.start} (life start, try {self.tries})"
            self.sent_at, self.sent_to = now, self.start
            self.arrive = self.start
            return self.start, (msg + "; " + t) if msg else t
        return False, msg

    def _choose(self):
        self.start = max(self.points, key=lambda q: min(math.hypot(q[0] - d[0], q[1] - d[1]) for d in self.deaths))

    def _died_at(self, pos):
        """Record a death and choose the start point furthest from all of them."""
        self.deaths.append((pos[0], pos[1]))
        self.deaths = self.deaths[-30:]
        self._choose()
        if self.deaths_path:
            try:
                with open(self.deaths_path, "w", encoding="utf-8") as f:
                    json.dump(self.deaths, f)
            except OSError:
                pass

def parse_start(v):
    """TOWN (all its points, rotated by deaths), TOWN:N (its point N only) or X,Y,Z."""
    v = v.strip().lower()
    if v in TOWNS:
        return TOWNS[v]
    if ":" in v:
        town, n = v.split(":", 1)
        if town not in TOWNS or not n.isdigit() or int(n) >= len(TOWNS[town]):
            raise ValueError(f"--start-at {v}: want TOWN:N with N 0-{len(TOWNS.get(town, [0])) - 1}")
        return TOWNS[town][int(n)]
    x, y, z = (int(n) for n in v.split(","))
    return (x, y, z)


def start_info(v):
    """What a --start-at value means, for the log and result.json:
    (info dict, StartTracker near radius, deaths file or None).
    A panel start is exact (PANEL_NEAR) and keeps no death file: deaths in other
    towns' runs must not move it, and runs on the panel must be repeatable."""
    v = v.strip().lower()
    pts = parse_start(v)
    town = v.split(":", 1)[0]
    info = {"arg": v, "points": pts if isinstance(pts, list) else [pts]}
    if town == PANEL_TOWN:
        info["panel"] = int(v.split(":", 1)[1]) if ":" in v else "all"
        return info, PANEL_NEAR, None
    return info, START_NEAR, START_DEATHS
AUTORUN = os.path.join(LUA_DIR, "autorun.txt")
STATUS = os.path.join(LUA_DIR, "autorun_status.txt")
LEDGER = os.path.join(LUA_DIR, "acquisition_ledger.txt")
ACCOUNT_FILE = os.path.join(ZHOME, "zombie_autorun_account.txt")
BACKUP_ROOT = os.path.join(ZHOME, "backups_zombie")
CAM_FPS = 5                  # --cam: ffmpeg ddagrab frames per second
PACK_DELAY_S = 15            # --pack: after a life's clear, before its first pack
PACK_AFTER_CLEAR_S = 5       # --pack: the clear before a new pack, then this long before it spawns
PACK_QUIET_S = 20            # --pack: none within 30 this long = the pack is over
PACK_MIN_LIFE_S = 30         # --pack: a pack lives at least this long
PACK_CLEAR_R = 40            # --pack: removezombies radius before each new pack
PACK_LIVE_MAX = 14           # --pack: spawned - killed cap (lost packs pile up)
# PACK LEFT (#6): 11 of 58 packs over the 2026-12-06 arms ended "quiet, 0 killed" in
# 31-86 s. The packs did not vanish: the server logged "Horde spawned", and in each
# case Tom walked or ran away (flee_area, loot_building) 30+ tiles from where it was
# put, while the unaware pack stayed. A quiet end with Tom past PACK_LEFT_R from
# the spawn point is logged "left", not "quiet".
PACK_LEFT_R = 30


def undressed_wound(sj: dict) -> bool:
    """WOUND TEST CALM (#75): a part hurt and not bandaged."""
    return any(not b.get("bandaged") and (b.get("open") or b.get("bleeding") or b.get("bitten")
                                         or b.get("scratched") or b.get("cut") or b.get("deep_wound"))
               for b in (sj.get("self") or {}).get("body", []))


def pack_end_kind(me_xy, at_xy):
    """'left' when Tom is past PACK_LEFT_R from where the pack was put, else 'quiet'."""
    if not at_xy:
        return "quiet"
    return "left" if math.hypot(me_xy[0] - at_xy[0], me_xy[1] - at_xy[1]) > PACK_LEFT_R else "quiet"
RUNS = os.path.join(HERE, "learning", "runs")
CLIENT_EXE = "ProjectZomboid64.exe"

SERVER_JAVA = [
    os.path.join(GAME, "jre64", "bin", "java.exe"),   # CreateProcess ignores cwd for the exe
    "--enable-native-access=ALL-UNNAMED",
    "--add-exports=java.base/jdk.internal.misc=ALL-UNNAMED",
    "-XX:+UseZGC", "-XX:-CreateCoredumpOnCrash", "-XX:-OmitStackTraceInFastThrow",
    "-Xmx3072m",
    # Without this the server runs non-Steam ("*** Steam is not enabled") and the
    # Steam client refuses it: "This Steam client can only connect to Steam
    # servers". The client gets it from ProjectZomboid64.json; the .bat omits it.
    "-Dzomboid.steam=1",
    "-Djava.library.path=./natives/;./natives/win64/;./",
    "-cp", "./;projectzomboid.jar",
    "zombie.network.GameServer",
]

SERVER_START_TIMEOUT = 300
JOIN_TIMEOUT = 600          # client launch -> in_game
HEARTBEAT_STALE = 120       # in_game with no status update -> hung
QUIT_GRACE = 120            # past --minutes before we kill the client
CLICK_EVERY = 4.0


def log(msg):
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


# ------------------------------------------------------------------ processes
def ps_json(script: str):
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                         capture_output=True, text=True).stdout.strip()
    if not out:
        return []
    data = json.loads(out)
    return data if isinstance(data, list) else [data]


def client_pids() -> list[int]:
    rows = ps_json("Get-Process ProjectZomboid64 -ErrorAction SilentlyContinue "
                   "| Select-Object Id | ConvertTo-Json")
    return [r["Id"] for r in rows]


def server_pids() -> list[int]:
    rows = ps_json("Get-CimInstance Win32_Process -Filter \"Name='java.exe'\" "
                   "| Where-Object { $_.CommandLine -like '*zombie.network.GameServer*' } "
                   "| Select-Object ProcessId | ConvertTo-Json")
    return [r["ProcessId"] for r in rows]


def kill(pid: int):
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    f"Stop-Process -Id {pid} -Force -ErrorAction SilentlyContinue"])


# ------------------------------------------------------------------ clicking
user32 = ctypes.WinDLL("user32", use_last_error=True) if os.name == "nt" else None
WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON = 0x0201, 0x0202, 0x0001


def windows_of(pids: set[int]) -> list[int]:
    found = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True
    user32.EnumWindows(proc(cb), 0)
    return found


def click_start(pids: set[int]) -> bool:
    """Post a left click near the top-left corner of the game window.

    The loading screen only polls the mouse button, so any position works;
    the corner keeps it clear of the main menu's buttons if the click lands
    early. Posted, not SendInput: no focus change, no cursor movement.
    """
    hwnds = windows_of(pids)
    lp = (20 << 16) | 20
    for h in hwnds:
        user32.PostMessageW(h, WM_LBUTTONDOWN, MK_LBUTTON, lp)
        time.sleep(0.15)
        user32.PostMessageW(h, WM_LBUTTONUP, 0, lp)
    return bool(hwnds)


# ------------------------------------------------------------------ files
def read_status() -> dict:
    """The mod's status file. 3.4d baseline (20261213_015120_s1): a read while the
    mod was rewriting it came back with no state, and the run ended 1 h 45 min in
    as join_timeout. A read with no state is tried again once, 0.2 s later."""
    for i in range(2):
        try:
            with open(STATUS, encoding="utf-8", errors="replace") as f:
                st = dict(l.rstrip("\n").split("=", 1) for l in f if "=" in l)
        except OSError:
            st = {}
        if st.get("state") or i:
            return st
        time.sleep(0.2)
    return st


def account(user: str) -> str:
    if os.path.exists(ACCOUNT_FILE):
        with open(ACCOUNT_FILE, encoding="utf-8") as f:
            d = dict(l.strip().split("=", 1) for l in f if "=" in l)
        if d.get("user") == user and d.get("password"):
            return d["password"]
    pw = secrets.token_urlsafe(12)
    with open(ACCOUNT_FILE, "w", encoding="utf-8") as f:
        f.write(f"user={user}\npassword={pw}\n")
    log(f"created local account file {ACCOUNT_FILE}")
    return pw


def write_autorun(cfg: dict):
    os.makedirs(LUA_DIR, exist_ok=True)
    tmp = AUTORUN + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        for k, v in cfg.items():
            f.write(f"{k}={v}\n")
    os.replace(tmp, AUTORUN)


def remove_autorun():
    for p in (AUTORUN, AUTORUN + ".tmp"):
        try:
            os.remove(p)
        except OSError:
            pass


def backup(server: str, run_id: str, keep: int = 3):
    dst = os.path.join(BACKUP_ROOT, run_id)
    os.makedirs(dst, exist_ok=True)
    src = os.path.join(ZHOME, "Saves", "Multiplayer", server)
    if os.path.isdir(src):
        shutil.copytree(src, os.path.join(dst, server))
    else:
        log(f"no world at {src} yet (fresh/reset world: the server creates it) -- db only")
    shutil.copy2(os.path.join(ZHOME, "db", server + ".db"), dst)
    # rotate only this function's own run backups (YYYYMMDD_HHMMSS...), never
    # anything else kept in the folder (a mod snapshot, a reset)
    olds = sorted(d for d in os.listdir(BACKUP_ROOT)
                  if os.path.isdir(os.path.join(BACKUP_ROOT, d)) and re.match(r"\d{8}_\d{6}", d))
    for d in olds[:-keep]:
        shutil.rmtree(os.path.join(BACKUP_ROOT, d), ignore_errors=True)
    log(f"world backed up -> {dst}")


def fresh_player(server: str, user: str) -> int:
    """KILL LOOP (user, 2026-12-03: "What if Tom starts fresh with each sprint, as
    in he is killed off then respawns"): with the server STOPPED, delete his row
    from the server's players.db -- the join then creates a new Tom (the
    autorun's create path), full health and endurance. A kill from the client
    is never seen by the server (see ZBAuto_Main), so this is the clean way.
    Unarmed baseline 2 s5 started at endurance moodle 2+ carried over from s4."""
    import sqlite3
    db = os.path.join(ZHOME, "Saves", "Multiplayer", server, "players.db")
    if not os.path.exists(db):
        return 0
    con = sqlite3.connect(db)
    try:
        n = con.execute("DELETE FROM networkPlayers WHERE username = ?", (user,)).rowcount
        con.commit()
    finally:
        con.close()
    log(f"fresh start: removed {n} saved character(s) of {user} from players.db")
    return n


# ------------------------------------------------------------------ server
def sandbox_patch(server_name: str, key: str, value):
    """Set one number SandboxVars option for this run (the server reads the file
    at each start). Returns restore(): puts the original bytes back. A copy is
    kept next to it (.zb_orig) in case the run is killed before restore."""
    p = os.path.join(ZHOME, "Server", f"{server_name}_SandboxVars.lua")
    with open(p, "rb") as f:
        orig = f.read()
    new, n = re.subn(rb"(\n[ \t]*" + key.encode() + rb" = )[\d.]+,",
                     lambda m: m.group(1) + str(value).encode() + b",", orig, count=1)
    if n != 1:
        raise RuntimeError(f"{key} not found in {p}")
    with open(p + ".zb_orig", "wb") as f:
        f.write(orig)
    with open(p, "wb") as f:
        f.write(new)
    log(f"sandbox: {key} = {value} for this run ({p})")

    def restore():
        with open(p, "wb") as f:
            f.write(orig)
        os.remove(p + ".zb_orig")
        log(f"sandbox: {key} restored")
    return restore


class Server:
    def __init__(self, name: str, logpath: str):
        self.name, self.logpath, self.proc = name, logpath, None

    def start(self):
        # --fresh restarts the server per session into the SAME appended log:
        # look for SERVER STARTED only after this start's offset (verification
        # 20261203_231457: s2 saw s1's line, "up after 0 s", join_timeout)
        off = os.path.getsize(self.logpath) if os.path.exists(self.logpath) else 0
        self.logf = open(self.logpath, "a", encoding="utf-8", errors="replace")   # "a": a scenario restart keeps the first log
        self.proc = subprocess.Popen(SERVER_JAVA + ["-servername", self.name],
                                     cwd=GAME, stdin=subprocess.PIPE,
                                     stdout=self.logf, stderr=subprocess.STDOUT,
                                     text=True,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        log(f"server starting (pid {self.proc.pid}), log {self.logpath}")
        t0 = time.time()
        while time.time() - t0 < SERVER_START_TIMEOUT:
            if self.proc.poll() is not None:
                raise RuntimeError(f"server exited with {self.proc.returncode}; see {self.logpath}")
            with open(self.logpath, encoding="utf-8", errors="replace") as f:
                f.seek(off)
                text = f.read()
                if "*** SERVER STARTED ****" in text:
                    if "*** Steam is not enabled" in text:
                        self.stop()
                        raise RuntimeError("server started WITHOUT Steam; a Steam client cannot join it")
                    log(f"server up after {time.time() - t0:.0f} s")
                    return
            time.sleep(2)
        raise RuntimeError("server did not report SERVER STARTED in time")

    def command(self, line: str):
        if self.proc and self.proc.poll() is None:
            self.proc.stdin.write(line + "\n")
            self.proc.stdin.flush()

    def stop(self):
        if not self.proc or self.proc.poll() is not None:
            return
        log("stopping server (quit -> saves the world)")
        try:
            self.proc.stdin.write("quit\n")
            self.proc.stdin.flush()
            self.proc.wait(timeout=120)
        except Exception:
            log("server did not exit; killing it")
            self.proc.kill()
        self.logf.close()


# ------------------------------------------------------------------ session
def run_one(args, run_id: str, run_dir: str, server=None) -> dict:
    ledger_start = os.path.getsize(LEDGER) if os.path.exists(LEDGER) else 0
    try:
        os.remove(STATUS)
    except OSError:
        pass

    launch_s = time.time()
    autorun = {
        "run_id": run_id, "join": "1", "ledger": "1",
        "respawn": "0" if args.no_respawn else "1",
        "bridge": "1" if args.bridge else "0",
        "reflex": "1" if args.reflex else "0",
        "kill_focus": "1" if args.kill_focus else "0",
        "horde_tactic": args.horde,
        "flee_tactic": args.flee,
        "ground_tactic": args.ground,
        "regrab_tactic": "grab" if args.regrab == "grab" else "orig",
        "drop_test": "1" if args.drop_test else "0",
        "drinks": "1" if args.water == "drinks" else "0",
        **({"reflex_test_thirst": args.reflex_test_stats, "reflex_test_hunger": args.reflex_test_stats}
           if args.reflex_test_stats is not None else {}),
        "host": args.host, "port": args.port, "user": args.user,
        "password": account(args.user), "minutes": args.minutes,
        # the mod ignores this file after expiry: a manual launch later never joins
        "expires_ms": int((launch_s + JOIN_TIMEOUT + args.minutes * 60 + 600) * 1000),
    }
    write_autorun(autorun)
    exe = os.path.join(GAME, CLIENT_EXE)
    subprocess.Popen([exe], cwd=GAME)
    log("client launched; waiting for the mod to join")

    outcome, last_ms, last_change = "unknown", None, time.time()
    during_proc = None
    cam_proc = None
    relay_pos = 0
    cleared_at, clears, cleared_deaths, death_seen_t = None, 0, 0, 0.0
    pack = {"due": None, "t": None, "n": 0, "quiet": None, "count": 0, "spawned": 0, "killed": 0}
    in_game_s, next_click = None, 0.0
    last_live = 0.0                       # last time the status said he was in game
    driver = None
    start_at = parse_start(args.start_at) if args.start_at else None
    start_meta = None
    if start_at:
        start_meta, near, dpath = start_info(args.start_at)
        starter = StartTracker(start_at, dpath, near)
        p0 = starter.start
        log(f"START: --start-at {start_meta['arg']}"
            + (f" (Muldraugh panel point {start_meta['panel']})" if "panel" in start_meta else "")
            + f": first start {p0[0]},{p0[1]},{p0[2]}, within {near} tiles counts as there")
    else:
        starter = None
    pt = getattr(args, "probe_towns", None)
    probe = ({"towns": [t for t in PROBE_TOWNS if not pt or t.lower().replace(" ", "") in pt], "i": 0,
              "cur": None, "next": 0.0, "wait": getattr(args, "probe_wait", PROBE_WAIT_S)}
             if pt is not None else None)
    if args.scenario:
        sys.path.insert(0, os.path.join(HERE, "tools"))
        from scenarios import ScenarioDriver
        driver = ScenarioDriver(args.scenario, run_dir, args.user, log)
        rejoin = {}

        def after_restart():
            # #8: the client left for the main menu when the server went down
            # (ZBAuto); give it the config back with the time left, and a fresh
            # join window. A rejoin goes through "joining" and the click again.
            left = max(1.0, args.minutes - (time.time() - in_game_s) / 60) if in_game_s else args.minutes
            write_autorun(dict(autorun, minutes=round(left, 2),
                               expires_ms=int((time.time() + JOIN_TIMEOUT + left * 60 + 600) * 1000)))
            rejoin.update(t=time.time(), left=left, back=None)
            log(f"server back: autorun config restored for a rejoin ({left:.1f} min left)")
        driver.hooks = {"before": remove_autorun, "after": after_restart}
    try:
        while True:
            time.sleep(1)
            pids = set(client_pids())
            st = read_status()
            state = st.get("state", "") if st.get("run_id") == run_id else ""
            if st.get("ms") != last_ms:
                last_ms, last_change = st.get("ms"), time.time()

            if not pids and time.time() - launch_s > 60:
                outcome = st.get("reason", "quit") if state == "quitting" else "client_exited"
                log(f"client exited ({outcome})")
                break

            if state in ("connect_failed", "join_error", "create_error", "create_failed"):
                outcome = state
                log(f"join failed: {st}")
                break

            if driver and rejoin.get("t") and rejoin.get("back") is None:
                # #8 rejoin: the loop stood still through the restart; the join
                # window and the heartbeat count from the server's return
                last_change = max(last_change, rejoin["t"])
                if state == "in_game" and st.get("ms") and float(st["ms"]) / 1000 > rejoin["t"]:
                    rejoin["back"] = time.time()
                    # the mod's new session clock: rejoin["left"] minutes from now
                    in_game_s = time.time() - (args.minutes - rejoin["left"]) * 60
                    log(f"rejoined {rejoin['back'] - rejoin['t']:.0f} s after the server came back")
            if state in ("", "joining", "creating", "disconnected"):
                # the join window counts from the launch, a rejoin, or the last
                # time he was seen in game (a bad read, or a drop, mid-run is
                # not a launch that never joined: 20261213_015120_s1)
                since = max(rejoin.get("t") if driver and rejoin.get("t") else launch_s, last_live)
                if time.time() - since > JOIN_TIMEOUT:
                    outcome = "join_timeout"
                    log("never reached the game; giving up")
                    break
                # click-to-start ("press any key") follows the load. A join
                # with no living character (Tom died as the last session
                # ended) goes through the creation screens first, status
                # "creating"; click only once it has accepted, so a click
                # never lands on a creation screen.
                ready = state == "joining" or (state == "creating" and st.get("step") == "accept")
                if ready and time.time() >= next_click:
                    click_start(pids)            # harmless until the click-to-start screen
                    next_click = time.time() + CLICK_EVERY
                continue
            last_live = time.time()

            if in_game_s is None:
                in_game_s = time.time()
                next_horde = in_game_s + args.test_horde if args.test_horde else None
                hordes = 0
                next_spawn = in_game_s + args.spawn_every if args.spawn_every else None
                spawns = 0
                log(f"in game after {in_game_s - launch_s:.0f} s; session {args.minutes} min")
                if args.during:
                    plog = open(os.path.join(run_dir, "during.log"), "w", encoding="utf-8")
                    during_proc = subprocess.Popen([sys.executable, "-u", args.during, run_dir],
                                                   stdout=plog, stderr=subprocess.STDOUT, cwd=HERE)
                    log(f"started {args.during} (pid {during_proc.pid}) -> {run_dir}\\during.log")
                if args.cam:
                    # KILL LOOP (user: "take screen shots and or videos to see what is
                    # happening in game during attacks"): tools/fightcam.py
                    # the game draws with OpenGL: a window grab (BitBlt / PrintWindow)
                    # returned its first frame forever (k1, k2), and the game's own
                    # TakeFullScreenshot (4K PNG on the render thread) stalled it (k3:
                    # 0 kills). ffmpeg's ddagrab (Desktop Duplication) records the
                    # screen as composited: cam.mp4, cam_start.txt = wall time of frame 0
                    cam_proc = subprocess.Popen(
                        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                         f"ddagrab=output_idx=0:framerate={CAM_FPS}", "-vf", "hwdownload,format=bgra,scale=1280:-2",
                         "-t", str(int(args.minutes * 60 + 120)), "-c:v", "libx264", "-preset", "veryfast",
                         "-crf", "28", "-pix_fmt", "yuv420p", os.path.join(run_dir, "cam.mp4")],
                        stdin=subprocess.PIPE, stdout=open(os.path.join(run_dir, "cam.log"), "w", encoding="utf-8"),
                        stderr=subprocess.STDOUT, cwd=run_dir)
                    with open(os.path.join(run_dir, "cam_start.txt"), "w") as cf:
                        cf.write(f"{time.time():.3f} {CAM_FPS}\n")
                    log(f"started screen recording (ffmpeg pid {cam_proc.pid}) -> cam.mp4")
            # START ELSEWHERE (--start-at): the world around the server's spawn
            # (Muldraugh) is looted bare. Each life, once he is in game and
            # not already near it, teleport Tom to the start point.
            if start_at and state == "in_game" and server:
                stl = None
                try:
                    with open(os.path.join(LUA_DIR, "state.json"), encoding="utf-8") as sf:
                        stl = json.load(sf)
                except (OSError, ValueError):
                    pass
                me_ = (stl or {}).get("self") or {}
                zd = [z.get("dist") for z in ((stl or {}).get("vision") or {}).get("zombies", [])] if stl else None
                act, msg = starter.tick(me_, time.time(), in_game_s, zd)
                if msg:
                    log(msg)
                if act:
                    # the tile's MIDDLE (sprints v3-v4): to the whole-number corner,
                    # Tom landed at 7975.96,11401.92 -- in the next square, among
                    # furniture -- and every path failed for 45 minutes
                    server.command(f'teleportto "{args.user}" {act[0] + 0.5},{act[1] + 0.5},{act[2]}')
                    time.sleep(4)
            # PROBE (--probe-towns): teleport to each candidate start in turn, wait
            # PROBE_WAIT_S, log what he sees (the static .lotheader intensity bytes
            # did not tell the towns apart; B42 scales them at runtime)
            if probe is not None and state == "in_game" and server:
                if probe["i"] < len(probe["towns"]) and time.time() >= probe["next"]:
                    stl = None
                    try:
                        with open(os.path.join(LUA_DIR, "state.json"), encoding="utf-8") as sf:
                            stl = json.load(sf)
                    except (OSError, ValueError):
                        pass
                    if probe["cur"] is not None and stl:
                        zs = ((stl.get("vision") or {}).get("zombies") or [])
                        me_ = stl.get("self") or {}
                        d = [z.get("dist") for z in zs if z.get("dist") is not None]
                        log(f"PROBE {probe['cur']}: at {me_.get('x')},{me_.get('y')} seen {len(zs)} "
                            f"within12 {sum(1 for v in d if v <= 12)} within30 {sum(1 for v in d if v <= 30)} "
                            f"dead {bool(me_.get('dead'))}")
                        probe["i"] += 1
                    if probe["i"] < len(probe["towns"]):
                        name = probe["towns"][probe["i"]]
                        x, y, z = PROBE_TOWNS[name]
                        server.command(f'teleportto "{args.user}" {x + 0.5},{y + 0.5},{z}')
                        probe["cur"], probe["next"] = name, time.time() + probe["wait"]
            # REGRESSION SCENARIO (tools/scenarios.py): setup steps when due
            if driver and state == "in_game":
                stl = None
                try:
                    with open(os.path.join(LUA_DIR, "state.json"), encoding="utf-8") as sf:
                        stl = json.load(sf)
                except (OSError, ValueError):
                    pass
                driver.tick(time.time(), stl, server)
            # TEST: a real, server-side death. A Lua kill on the client is not
            # seen by the server and gets the client kicked by anti-cheat.
            if (next_horde and time.time() >= next_horde and state == "in_game"
                    and st.get("deaths", "0") == "0" and server and hordes < 5):
                server.command(f"createhorde 40 {args.user}")
                hordes += 1
                log(f"TEST: createhorde 40 {args.user} (#{hordes})")
                next_horde = time.time() + 60
            # SMALL GROUPS (--spawn-every S --spawn-count N): steady fights for
            # combat checks -- a quiet spawn tests nothing (loop check 2: no
            # fight in 30 min). Only while Tom is alive and in game.
            if (next_spawn and time.time() >= next_spawn and state == "in_game" and server
                    and spawns < args.spawn_max):
                stl = None
                try:
                    with open(os.path.join(LUA_DIR, "state.json"), encoding="utf-8") as sf:
                        stl = json.load(sf)
                except (OSError, ValueError):
                    pass
                if stl and not stl.get("self", {}).get("dead"):
                    server.command(f"createhorde {args.spawn_count} {args.user}")
                    spawns += 1
                    log(f"TEST: createhorde {args.spawn_count} {args.user} (spawn #{spawns})")
                next_spawn = time.time() + args.spawn_every
            # CROWD LOOP PACK (--pack MIN-MAX, user 2026-12-04: "clear a pack of 5 to 9
            # zombies by drawing one or two away"). PACK_DELAY_S after each life's
            # clear (the bat is equipped by then), MIN..MAX zombies at --pack-dist
            # tiles in a random direction: createhorde2 (jar 42.22.2 CommandArgs:
            # -x -y -z -count -radius). A new pack once none is within 30 for
            # PACK_QUIET_S -- cleared, or lost by a flee; an invalid square spawns
            # nothing, so it retries the same way. Each end is logged with the kills
            # agent.jsonl recorded since that pack spawned.
            if args.pack and server and state == "in_game" and pack["due"] and time.time() >= pack["due"]:
                sj = None
                try:
                    with open(os.path.join(LUA_DIR, "state.json"), encoding="utf-8") as f:
                        sj = json.loads(f.read())
                except (OSError, ValueError):
                    pass
                if sj and not sj["self"].get("dead"):
                    now_t = time.time()
                    spawn = pack["t"] is None
                    if not spawn:
                        # all of it killed (c9 s1: 5 of 5 by 1.6 min, then two locals
                        # behind a wall held "within 30" and no pack came for 7 min)
                        k_all = kills_since(run_dir, pack["t"])
                        if k_all >= pack["n"] and now_t - pack["t"] >= PACK_MIN_LIFE_S:
                            pack["killed"] += k_all
                            log(f"PACK end #{pack['count']}: cleared, {k_all} of {pack['n']} killed "
                                f"in {now_t - pack['t']:.0f} s")
                            spawn = True
                        elif (sj["vision"].get("zombies_within_30") or 0) == 0:
                            pack["quiet"] = pack["quiet"] or now_t
                            if now_t - pack["quiet"] >= PACK_QUIET_S and now_t - pack["t"] >= PACK_MIN_LIFE_S:
                                k = kills_since(run_dir, pack["t"])
                                pack["killed"] += k
                                kind = pack_end_kind((sj["self"]["x"], sj["self"]["y"]), pack.get("at"))
                                log(f"PACK end #{pack['count']}: {kind}, {k} of {pack['n']} killed "
                                    f"in {now_t - pack['t']:.0f} s")
                                spawn = True
                        else:
                            pack["quiet"] = None
                    if spawn and pack["t"] is not None:
                        # a NEW pack in a clear area (c3: lost leftovers counted as alive
                        # and skipped every pack in the last 3 minutes)
                        cx, cy, cz = int(sj["self"]["x"]), int(sj["self"]["y"]), int(sj["self"]["z"])
                        server.command(f"removezombies -x {cx} -y {cy} -z {cz} -radius {PACK_CLEAR_R} -reanimated true")
                        # c12: a pack sent straight after the clear vanished (0 of 6, 0 of 8
                        # "quiet" in 30-43 s) -- the clear took it. Spawn PACK_AFTER_CLEAR_S later.
                        pack.update(spawned=0, killed=0, t=None, quiet=None, due=now_t + PACK_AFTER_CLEAR_S)
                        spawn = False
                    if spawn:
                        lo, hi = args.pack
                        n = random.randint(lo, hi)
                        a = random.uniform(0, 2 * math.pi)
                        x = int(sj["self"]["x"] + math.cos(a) * args.pack_dist)
                        y = int(sj["self"]["y"] + math.sin(a) * args.pack_dist)
                        z = int(sj["self"]["z"])
                        if pack["spawned"] - pack["killed"] + n > PACK_LIVE_MAX:
                            log(f"PACK skipped: ~{pack['spawned'] - pack['killed']} left alive")
                            pack.update(t=now_t, n=0, quiet=None)
                        else:
                            server.command(f"createhorde2 -x {x} -y {y} -z {z} -count {n} -radius 2")
                            pack["count"] += 1
                            pack["spawned"] += n
                            pack.update(t=now_t, n=n, quiet=None, at=(x, y))
                            log(f"PACK #{pack['count']}: {n} at {x},{y},{z} ({args.pack_dist} tiles off)")
            # WOUND TEST CALM (#75): the stall needs calm after the wound (12 forced
            # sprints, 0 stalls: a pack came every 1-2 min and flee / loot outscored
            # heal). Once Tom has an undressed wound, clear the packs and send no more
            # this life; the next life's clear re-arms them.
            if args.wound_test and args.pack and server and state == "in_game" and not pack.get("calm"):
                sj = None
                try:
                    with open(os.path.join(LUA_DIR, "state.json"), encoding="utf-8") as f:
                        sj = json.loads(f.read())
                except (OSError, ValueError):
                    pass
                if sj and not sj["self"].get("dead") and undressed_wound(sj):
                    cx, cy, cz = int(sj["self"]["x"]), int(sj["self"]["y"]), int(sj["self"]["z"])
                    server.command(f"removezombies -x {cx} -y {cy} -z {cz} -radius {PACK_CLEAR_R} -reanimated true")
                    pack.update(calm=True, due=None, t=None, quiet=None)
                    log(f"WOUND TEST: undressed wound -> zombies within {PACK_CLEAR_R} cleared, no more packs this life")
            # CLEAR ZOMBIES (--clear-zombies R): the server console's
            # removezombies over a (2R+1)^2 square around Tom, read from
            # state.json. Spawned zombies are SAVED in the world, so a server
            # restart never clears them (40 test zombies killed Tom 10x a run).
            # Repeats after each RESPAWN only. Soak 1 repeated it whenever Tom
            # walked R/2 away, spent all 12 clears on a highway walk, and the
            # 8 respawns in Muldraugh got none.
            # -reanimated true: Tom's own risen corpses go too. Never -remove:
            # that flag only clears the executor's own connection (javap).
            if args.clear_zombies and server and state == "in_game" and clears < 40:
                sj = None
                try:
                    with open(os.path.join(LUA_DIR, "state.json"), encoding="utf-8") as f:
                        sj = json.loads(f.read())
                except (OSError, ValueError):
                    pass
                # a respawn = the mod's death counter went up (soak 2: watching
                # state.json for dead=true never saw one in 24 deaths)
                deaths_now = int(st.get("deaths") or 0) if st else 0
                if deaths_now > cleared_deaths and not death_seen_t:
                    death_seen_t = time.time()
                # only a state written well after the death is the NEW body
                # (the last one may be the old body's final frame)
                fresh = True
                if death_seen_t:
                    try:
                        fresh = os.path.getmtime(os.path.join(LUA_DIR, "state.json")) > death_seen_t + 5
                    except OSError:
                        fresh = False
                # --start-at: clear only once he stands at the start (crowd loop: a
                # clear before the teleport left the start uncleared)
                if sj and start_at:
                    pts = start_at if isinstance(start_at, list) else [start_at]
                    if min(math.hypot(sj["self"]["x"] - q[0], sj["self"]["y"] - q[1]) for q in pts) > 300:
                        sj = None
                if sj and fresh and not sj["self"].get("dead"):
                    x, y, z = int(sj["self"]["x"]), int(sj["self"]["y"]), int(sj["self"]["z"])
                    if cleared_at is None or deaths_now > cleared_deaths:
                        cleared_deaths, death_seen_t = deaths_now, 0.0
                        r = args.clear_zombies
                        server.command(f"removezombies -x {x} -y {y} -z {z} -radius {r} -reanimated true")
                        # ARMED KILL LOOP (--give): a --fresh character starts with nothing,
                        # so each new life gets the test weapon(s) here
                        for it in args.give or []:
                            server.command(f'additem "{args.user}" "{it}" 1')
                            log(f"gave {it} to {args.user} (life {deaths_now})")
                        cleared_at, clears = (x, y), clears + 1
                        if args.pack:
                            if pack["t"] is not None:
                                k = kills_since(run_dir, pack["t"])
                                pack["killed"] += k
                                log(f"PACK end #{pack['count']}: death, {k} of {pack['n']} killed")
                            # the clear removed every pack zombie near him (c2: next pack skipped)
                            pack.update(due=time.time() + PACK_DELAY_S, t=None, quiet=None, spawned=0, killed=0,
                                        calm=False)
                        log(f"cleared zombies within {r} of {x},{y},{z} (#{clears}); "
                            f"{len(sj['vision']['zombies'])} were in view")
            # TEST SETUP RELAY: a --during script may ask for server-console
            # commands by appending lines to <run_dir>/server_cmds.txt. Only two
            # shapes pass -- giving THIS user test items, or a tiny horde. Anything
            # else is logged and dropped: the probe must never get admin powers.
            relay = os.path.join(run_dir, "server_cmds.txt")
            if server and os.path.exists(relay):
                with open(relay, encoding="utf-8") as f:
                    f.seek(relay_pos)
                    lines = f.read().splitlines()
                    relay_pos = f.tell()
                for line in lines:
                    line = line.strip()
                    ok_add = re.fullmatch(r'additem "%s" "[A-Za-z0-9_]+\.[A-Za-z0-9_]+" ([1-9]|1[0-9]|20)'
                                          % re.escape(args.user), line)
                    ok_horde = re.fullmatch(r"createhorde [1-3] %s" % re.escape(args.user), line)
                    if ok_add or ok_horde:
                        server.command(line)
                        log(f"TEST relay -> server: {line}")
                    elif line:
                        log(f"TEST relay REFUSED: {line!r}")
            # (#8: driver.tick above can block through a whole server restart)
            if driver and rejoin.get("t"):
                last_change = max(last_change, rejoin["t"])
            if state == "in_game" and time.time() - last_change > HEARTBEAT_STALE:
                outcome = "hung"
                log("heartbeat stopped; treating the client as hung")
                break
            if time.time() - in_game_s > args.minutes * 60 + QUIT_GRACE:
                outcome = "overran"
                log("client did not quit on time")
                break
    finally:
        remove_autorun()
        if cam_proc and cam_proc.poll() is None:
            try:
                cam_proc.communicate(b"q", timeout=15)      # 'q' finalises the mp4
            except Exception:
                cam_proc.kill()
        if during_proc and during_proc.poll() is None:
            during_proc.terminate()
        for pid in client_pids():
            if outcome not in ("time_up", "died", "client_exited"):
                kill(pid)
        time.sleep(2)
    if during_proc:
        log(f"{args.during} exit code {during_proc.returncode}")

    # ---- results
    new = ""
    if os.path.exists(LEDGER):
        with open(LEDGER, "rb") as f:
            f.seek(ledger_start)
            new = f.read().decode("utf-8", errors="replace")
    lpath = os.path.join(run_dir, "ledger.txt")
    with open(lpath, "w", encoding="utf-8") as f:
        f.write(new)
    result = {"run_id": run_id, "outcome": outcome, "minutes": args.minutes,
              "ledger_lines": sum(1 for l in new.splitlines() if l.strip()),
              "status": read_status(), "lives": []}
    if start_meta:
        result["start_at"] = start_meta
    st = result["status"]
    result["deaths"] = int(st.get("deaths") or st.get("respawned") or 0)
    result["build_ok"] = st.get("build_ok", "n/a" if not result["deaths"] else "unknown")
    if result["ledger_lines"]:
        from parse_ledger import parse_lives
        for lf in parse_lives(lpath):
            days = lf["days_survived"] or 0
            result["lives"].append({"life": lf["life"], "died": lf["died"],
                                    "days_survived": days,
                                    "breakdown": lf["ledger"].breakdown(max(days, 1e-6))})
    if os.path.exists(STATUS):
        shutil.copy2(STATUS, os.path.join(run_dir, "autorun_status.txt"))
    if driver:
        try:
            result["scenario"] = driver.judge()
        except Exception as e:          # noqa: BLE001 -- a judge bug must not lose the run
            result["scenario"] = {"scenario": args.scenario, "passed": False, "detail": f"judge error: {e!r}"}
    with open(os.path.join(run_dir, "result.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, default=str)
    return result


def run_metrics(run_dir: str):
    """Gates 15-17 for a finished run (learning/metrics/stuck.py), saved as
    run_metrics.json. None when the run has no agent log."""
    if not os.path.exists(os.path.join(run_dir, "agent.jsonl")):
        return None
    try:
        sys.path.insert(0, os.path.join(HERE, "learning", "metrics"))
        import stuck
        m = stuck.compute(stuck.load(run_dir))
        if "error" in m:
            return None
        with open(os.path.join(run_dir, "run_metrics.json"), "w", encoding="utf-8") as f:
            json.dump(m, f, indent=2)
        return m
    except Exception as e:          # noqa: BLE001 -- a metrics bug must not end a soak
        log(f"  run metrics failed: {e!r}")
        return None


def sync_mods(src_root=None, dst_root=None) -> list:
    """Copy every changed file of the repo's mods/ into ~/Zomboid/mods. Unarmed
    sprints u3-u6 ran a 15:38 copy of ZBB_Reflex.lua: every Lua fix made after
    that was in the repo and its tests, and never in the game. Returns the
    relative paths copied."""
    import filecmp
    src_root = src_root or os.path.join(HERE, "mods")
    dst_root = dst_root or os.path.join(ZHOME, "mods")
    copied = []
    for dirpath, _dirs, files in os.walk(src_root):
        for fn in files:
            src = os.path.join(dirpath, fn)
            rel = os.path.relpath(src, src_root)
            dst = os.path.join(dst_root, rel)
            if not os.path.exists(dst) or not filecmp.cmp(src, dst, shallow=False):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
                copied.append(rel)
    return copied


def preflight(args) -> bool:
    if client_pids():
        log("the game client is already running -- close it first (not killing your session)")
        return False
    for pid in server_pids():
        log(f"orphaned dedicated server pid {pid} (no client alive) -> killing")
        kill(pid)
    # (no Saves/Multiplayer/<server> is fine: a reset world, made on first start)
    for p in (os.path.join(GAME, CLIENT_EXE),
              os.path.join(ZHOME, "db", args.server + ".db"),
              os.path.join(ZHOME, "mods", "ZombieAuto", "42", "mod.info")):
        if not os.path.exists(p):
            log(f"missing: {p}")
            return False
    ini = open(os.path.join(ZHOME, "Server", args.server + ".ini"), encoding="utf-8").read()
    mods = next((l.split("=", 1)[1] for l in ini.splitlines() if l.startswith("Mods=")), "")
    if args.bridge and "ZombieBridge" not in mods.split(";"):
        log(f"--bridge needs ZombieBridge in the server Mods= (has: {mods})")
        return False
    if "ZombieAuto" not in mods.split(";") or "ZombieAcq" not in mods.split(";"):
        log(f"server Mods= must list ZombieAcq and ZombieAuto (has: {mods})")
        return False
    if not args.dry_run:
        copied = sync_mods()
        if copied:
            log(f"mods synced to the game: {', '.join(copied[:8])}{' ...' if len(copied) > 8 else ''}")
    menu = open(os.path.join(ZHOME, "mods", "default.txt"), encoding="utf-8").read()
    if "ZombieAuto" not in menu:
        log("ZombieAuto is not enabled in the main-menu mod list (mods/default.txt)")
        return False
    return True


def kills_since(run_dir: str, t0: float) -> int:
    """--pack: kills agent.jsonl logged (reflex act=kill) since wall time t0."""
    n = 0
    try:
        with open(os.path.join(run_dir, "agent.jsonl"), encoding="utf-8") as f:
            for line in f:
                if '"kill"' not in line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("kind") == "reflex" and r.get("act") == "kill" and r.get("t", 0) >= t0:
                    n += int(r.get("n", 1))
    except OSError:
        pass
    return n


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--minutes", type=float, default=20)
    ap.add_argument("--sessions", type=int, default=1)
    ap.add_argument("--gap", type=float, default=30, help="seconds between sessions")
    ap.add_argument("--server", default="itchy")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", default="16261")
    ap.add_argument("--user", default="Tom")
    ap.add_argument("--no-respawn", action="store_true",
                    help="quit 15 s after a death instead of respawning as Tom")
    ap.add_argument("--bridge", action="store_true",
                    help="enable the ZombieBridge for this session (state.json/cmd.json/ack.json)")
    ap.add_argument("--during", metavar="SCRIPT",
                    help="run SCRIPT <run_dir> once in game (e.g. tools/bridge_probe.py)")
    ap.add_argument("--reflex", action="store_true",
                    help="enable the T0 reflex layer (fight/flee/eat/drink/bandage in Lua, no agent needed)")
    ap.add_argument("--reflex-test-stats", type=float, default=None, metavar="X",
                    help="TEST: reflexes eat/drink once the raw hunger/thirst stat reaches X (0..1) "
                         "instead of the first moodle, so a short session exercises them")
    ap.add_argument("--clear-zombies", type=int, default=0, metavar="RADIUS",
                    help="removezombies around Tom on joining and after far respawns "
                         "(needs --bridge for his position)")
    ap.add_argument("--test-horde", type=float, default=0, metavar="SECONDS",
                    help="TEST: SECONDS in, spawn 40 zombies on the character from the "
                         "server console (repeats each 60 s, max 5) until he dies")
    ap.add_argument("--spawn-every", type=float, default=0, metavar="SECONDS",
                    help="TEST: every SECONDS while Tom is alive, spawn --spawn-count zombies on him")
    ap.add_argument("--spawn-count", type=int, default=3)
    ap.add_argument("--spawn-max", type=int, default=12)
    ap.add_argument("--scenario", default=None, metavar="NAME",
                    help="TEST: play a regression scenario (tools/scenarios.py --list) and judge it")
    ap.add_argument("--probe-towns", nargs="*", default=None, metavar="TOWN",
                    type=lambda v: v.lower().replace(" ", ""),
                    help="teleport to each PROBE_TOWNS start (all, or those named) and log the zombies seen")
    ap.add_argument("--probe-wait", type=float, default=PROBE_WAIT_S, metavar="SECONDS")
    ap.add_argument("--start-at", default=None, metavar="TOWN|X,Y,Z",
                    help=f"teleport Tom here each life ({', '.join(TOWNS)}; TOWN:N for one point, "
                         f"muldraugh:0-9 = the M3 seed panel)")
    ap.add_argument("--kill-focus", action="store_true",
                    help="KILL LOOP: flee only from 4+ zombies, hunt the rest, damp food/water (T0 and agent)")
    ap.add_argument("--cam", action="store_true",
                    help="KILL LOOP: tools/fightcam.py grabs the game window during fights into <run>/cam")
    ap.add_argument("--fresh", action="store_true",
                    help="KILL LOOP: a new character every session (server restarted, his players.db row removed)")
    ap.add_argument("--give", action="append", default=None, metavar="MODULE.ITEM",
                    help="ARMED KILL LOOP: additem this to Tom each life (needs --clear-zombies)")
    ap.add_argument("--pack", default=None, metavar="MIN-MAX",
                    type=lambda v: tuple(int(x) for x in v.split("-")),
                    help="CROWD LOOP: a pack of MIN..MAX zombies --pack-dist off each life, "
                         "a new one once the area is quiet (needs --clear-zombies)")
    ap.add_argument("--pack-dist", type=int, default=15)
    ap.add_argument("--horde", default="orig", choices=("orig", "look", "n5"),
                    help="#42 A/B: horde tactic (ZBB_Reflex HORDE TACTIC; ZBB_Reflex LOOK BACK)")
    ap.add_argument("--prep", default="strip", choices=("orig", "strip"),
                    help="#43 A/B: bandage prep before a fight (agent/routines.py PREP FROM A SHIRT)")
    ap.add_argument("--flee", default="orig", choices=("orig", "tether"),
                    help="#54 A/B: horde flee route (ZBB_Reflex FLEE TACTIC)")
    ap.add_argument("--ground", default="far", choices=("orig", "far", "settle"),
                    help="#4 A/B: armed ground hits (ZBB_Ops GROUND TACTIC)")
    ap.add_argument("--bodies", default="loot", choices=("orig", "loot"),
                    help="#51 A/B: search the fresh kills when calm (agent/routines.py LOOT THE KILLS)")
    ap.add_argument("--evade", default="pack", choices=("orig", "pack"),
                    help="#57 A/B: no 40-tile evade after a flee while fit to work the pack (agent/utility.py EVADE TACTIC)")
    ap.add_argument("--regrab", default="fetch", choices=("orig", "fetch", "grab"),
                    help="#59 A/B: a dropped weapon -- fetch: the agent goes back for it when calm; "
                         "grab: T0 picks it up once none is close, else as fetch (ZBB_Reflex WEAPON DROPPED)")
    ap.add_argument("--drop-test", action="store_true",
                    help="#59 A/B only: T0 drops the weapon in a flee every 4 min (falls are too rare to measure)")
    ap.add_argument("--food", default="pantry", choices=("orig", "pantry"),
                    help="#60 A/B: hungry with no food near -> walk to the best remembered food container (agent/routines.py PANTRY)")
    ap.add_argument("--water", default="taint", choices=("orig", "sip", "tether", "taint", "drinks"),
                    help="#60 A/B: sip -- thirsty and a clean source within 20 -> drink now; tether -- sip, and "
                         "pantry walks only to food near known water; taint -- sip, and drink tainted water when thirsty with no clean "
                         "source within 40 (agent/utility.py SIP, TAINT); drinks -- taint, and soda and juice count as water "
                         "(ZBB_Ops waterIn DRINKS)")
    ap.add_argument("--skills", default="",
                    help="skill routines to switch on (agent/skills.py; all off by default until a sprint A/B): "
                         "comma list of forage, boil_water, salvage, mechanic, farm")
    ap.add_argument("--rest", default="aware", choices=("orig", "finish", "aware"),
                    help="#5 A/B: finish -- once sitting, rest holds until endurance is fully back; aware -- finish, "
                         "and only aware or near zombies stop a rest (agent/utility.py REST TACTIC)")
    ap.add_argument("--night", default="shelter", choices=("orig", "shelter"),
                    help="#34 scenario 4 (shelter 2 of 2 nights, orig 0 of 2): shelter -- at night (21:00-06:00 in game) get inside a building, "
                         "shut its doors and sit till dawn (agent/routines.py hole_up)")
    ap.add_argument("--heal", default="both", choices=("orig", "able", "backoff", "both"),
                    help="#75 A/B: able -- heal_self scores only when its routine can act; backoff -- a failed "
                         "heal_self scores 0 for 60 s; both (agent/utility.py HEAL TACTIC)")
    ap.add_argument("--switch", default="orig", choices=("orig", "hold", "commit"),
                    help="#79 A/B: hold -- the aware-chaser count is held at its peak for 15 s; commit -- a "
                         "flee_area once picked holds 15 s unless its routine ends (agent/utility.py SWITCH TACTIC)")
    ap.add_argument("--wound-test", action="store_true",
                    help="#75 A/B only: calm and not bleeding, Tom drops every bandage and rag he carries, "
                         "so a scratch stays open with nothing to dress it (agent/routines.py WOUND TEST); "
                         "with --pack, the first undressed wound clears the packs for the rest of that life")
    ap.add_argument("--window", default="retry", choices=("orig", "retry"),
                    help="#22 A/B: retry -- smash a window that shut again after opening; try the next window "
                         "when one can't be reached (agent/routines.py WINDOW TACTIC)")
    ap.add_argument("--tire-test", action="store_true",
                    help="#5 A/B only: calm, every 2.5 min Tom sprints until tired, so rest gets exercised")
    ap.add_argument("--skill-test", action="store_true",
                    help="skill A/B only: calm, every 2.5 min Tom runs the next --skills routine in turn")
    ap.add_argument("--window-test", action="store_true",
                    help="#22 A/B only: calm, every 2.5 min Tom gets in through the nearest window within 25")
    ap.add_argument("--fast-needs", action="store_true",
                    help="#60 A/B only: hunger, thirst and fatigue at the server's Very Fast (x2) for this run")
    ap.add_argument("--farming-speed", type=float, default=None, metavar="X",
                    help="harvest probe only: sandbox FarmingSpeedNew (0.1-100, default 1) for this run, restored after")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if args.start_at:
        try:
            parse_start(args.start_at)
        except ValueError as e:
            ap.error(str(e))
    if args.pack and not args.clear_zombies:
        ap.error("--pack needs --clear-zombies (it rides on the per-life clear)")
    if args.give and not args.clear_zombies:
        ap.error("--give needs --clear-zombies (it rides on the per-life clear)")
    if args.kill_focus:
        os.environ["ZB_KILL_FOCUS"] = "1"        # the --during agent inherits it
    os.environ["ZB_HORDE"] = args.horde          # the --during agent inherits it
    os.environ["ZB_PREP"] = args.prep
    os.environ["ZB_BODIES"] = args.bodies
    os.environ["ZB_EVADE"] = args.evade
    os.environ["ZB_REGRAB"] = args.regrab
    os.environ["ZB_FOOD"] = args.food
    os.environ["ZB_WATER"] = args.water
    _skills = [s for s in args.skills.split(",") if s]
    _bad = sorted(set(_skills) - {"forage", "boil_water", "salvage", "mechanic", "farm"})
    if _bad:
        ap.error("--skills: unknown " + ",".join(_bad))
    os.environ["ZB_SKILLS"] = ",".join(_skills)
    os.environ["ZB_USER"] = args.user              # probes give test items to this account
    os.environ["ZB_REST"] = args.rest
    os.environ["ZB_NIGHT"] = args.night
    os.environ["ZB_HEAL"] = args.heal
    os.environ["ZB_SWITCH"] = args.switch
    os.environ["ZB_WOUND_TEST"] = "1" if args.wound_test else "0"
    os.environ["ZB_WINDOW"] = args.window
    os.environ["ZB_TIRE_TEST"] = "1" if args.tire_test else "0"
    os.environ["ZB_WINDOW_TEST"] = "1" if args.window_test else "0"
    os.environ["ZB_SKILL_TEST"] = "1" if args.skill_test else "0"
    if not preflight(args):
        return 2
    if args.dry_run:
        log("preflight OK (dry run)")
        return 0

    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    os.makedirs(RUNS, exist_ok=True)
    backup(args.server, stamp)
    server = Server(args.server, os.path.join(RUNS, f"server_{stamp}.log"))
    results = []
    # #60 needs study: hunger and thirst at the server's "Very Fast" (x2.0,
    # SandboxOptions.getStatsDecreaseMultiplier, javap 42.22.2); a client-side
    # set is undone by the server within 2 s (3 probes, 2026-12-08)
    restores = []
    if args.fast_needs:
        restores.append(sandbox_patch(args.server, "StatsDecrease", 1))
    if args.farming_speed is not None:
        if not 0.1 <= args.farming_speed <= 100:
            ap.error("--farming-speed: 0.1 to 100")
        # crops grow X times faster; a seeded carrot is ripe within a sprint at 100
        restores.append(sandbox_patch(args.server, "FarmingSpeedNew", args.farming_speed))
    reset = None
    if args.scenario:
        sys.path.insert(0, os.path.join(HERE, "tools"))
        import scenarios as _sc
        area = _sc.SCENARIOS[args.scenario].get("reset_area")
        if area:
            def reset(n):
                # the loot trial (#9): the same full house every trial
                k = _sc.reset_area(os.path.join(ZHOME, "Saves", "Multiplayer", args.server), area,
                                   os.path.join(RUNS, f"{stamp}_reset", f"s{n}"))
                log(f"scenario reset: {k} saved map chunks over {area} moved aside; the server rebuilds them")
    try:
        if args.fresh:
            fresh_player(args.server, args.user)
        if reset:
            reset(1)
        server.start()
        for n in range(1, args.sessions + 1):
            if args.fresh and n > 1:
                server.stop()
                fresh_player(args.server, args.user)
                if reset:
                    reset(n)
                server.start()
            run_id = f"{stamp}_s{n}"
            run_dir = os.path.join(RUNS, run_id)
            os.makedirs(run_dir, exist_ok=True)
            log(f"=== session {n}/{args.sessions} ({run_id}) ===")
            r = run_one(args, run_id, run_dir, server)
            results.append(r)
            for lf in r["lives"]:
                b = lf["breakdown"]
                log(f"  life {lf['life']}{' DIED' if lf['died'] else ''}: "
                    f"rate {b['rate']}  kcal {b['kcal_credited']}  water {b['water_credited']}")
            log(f"  outcome {r['outcome']}, deaths {r['deaths']}, build_ok {r['build_ok']}, "
                f"{r['ledger_lines']} ledger lines -> {run_dir}")
            # PLAN 4.1 / SCORING_TEMPLATE obligation 1: the anti-stuck numbers,
            # every run (the agent is stopped from outside, so compute them here)
            sc = r.get("scenario")
            if sc:
                log(f"  SCENARIO #{sc.get('id')} {sc.get('scenario')}: {'PASS' if sc.get('passed') else 'FAIL'} -- {sc.get('detail')}")
            m = run_metrics(run_dir)
            if m:
                log(f"  gates: stuck_fraction {m['stuck_fraction']} (#15 {'ok' if m['gate15_stuck_fraction'] else 'FAIL'}), "
                    f"longest stuck {m['longest_stuck_s']} s = {m['longest_stuck_game_min']} in-game min "
                    f"(#16 {'ok' if m['gate16_single_episode'] else 'FAIL'}), "
                    f"switches {m['switches_per_game_h_worst_3h']}/in-game h (#17 {'ok' if m['gate17_goal_thrash'] else 'FAIL'})")
            if r["outcome"] != "time_up":
                if r["outcome"] == "respawn_failed":
                    log("respawn failed; see autorun_status.txt in the run folder")
                break
            if r["build_ok"] == "false":
                log("respawned with the WRONG build; stopping so it is not scored")
                break
            if n < args.sessions:
                time.sleep(args.gap)
    finally:
        remove_autorun()
        server.stop()
        for restore in reversed(restores):
            restore()
    return 0 if results and all(r["outcome"] == "time_up" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
