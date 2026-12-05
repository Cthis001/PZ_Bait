"""
Python side of the ZOMBIE Bridge file contract (PLAN 2.5).

    state.json  game -> agent   4 Hz   read_state()
    cmd.json    agent -> game   <=4 Hz send()
    ack.json    game -> agent          read_ack(), wait_for()

ATOMICITY. PZ Lua cannot rename files (getFileWriter has write/close only),
so the game overwrites state.json and ack.json in place. A reader can catch
one half-written. Both documents end with the closing brace, so a torn read
can never parse: read_json() simply retries until json.loads succeeds.
Python CAN rename, so cmd.json is written to a temp file and os.replace()d:
the game never sees a partial command.

SEQ. The game keeps the last seq it saw and ignores anything not larger. Lua
state resets when the game restarts, but this side may not, so seq is
wall-clock milliseconds, kept strictly increasing within the process.
"""
from __future__ import annotations

import json
import os
import time

LUA_DIR = os.path.join(os.path.expanduser("~"), "Zomboid", "Lua", "zombie")
STATE = os.path.join(LUA_DIR, "state.json")
CMD = os.path.join(LUA_DIR, "cmd.json")
ACK = os.path.join(LUA_DIR, "ack.json")
STOP = os.path.join(LUA_DIR, "bridge_stop.txt")
ENABLE = os.path.join(LUA_DIR, "bridge_enable.txt")

_last_seq = 0


def read_json(path: str, tries: int = 20, gap: float = 0.01):
    """Return the parsed document, or None if absent/unreadable after retries."""
    for _ in range(tries):
        try:
            with open(path, encoding="utf-8") as f:
                return json.loads(f.read())
        except FileNotFoundError:
            return None
        except (json.JSONDecodeError, UnicodeDecodeError, PermissionError):
            time.sleep(gap)          # caught a half-written file; it'll be whole next read
    return None


def read_state():
    return read_json(STATE)


def read_ack():
    return read_json(ACK)


def next_seq() -> int:
    global _last_seq
    s = int(time.time() * 1000)
    if s <= _last_seq:
        s = _last_seq + 1
    _last_seq = s
    return s


def write_atomic(path: str, text: str):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    # Windows refuses the replace while the game has cmd.json open for its
    # poll (soak 1: WinError 5 after 84 minutes killed the agent). Retry.
    for i in range(40):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == 39:
                raise
            time.sleep(0.025)


def send(actions: list[dict], mode: str = "enqueue", ttl_ms: int = 15000,
         seq: int | None = None, issued_ms: int | None = None) -> int:
    """Write one command. Returns its seq."""
    seq = next_seq() if seq is None else seq
    doc = {"schema": 1, "seq": seq,
           "issued_ms": int(time.time() * 1000) if issued_ms is None else issued_ms,
           "ttl_ms": ttl_ms, "mode": mode, "actions": actions}
    write_atomic(CMD, json.dumps(doc, separators=(",", ":")))
    return seq


def send_raw(text: str):
    """Write arbitrary bytes as cmd.json (tests: malformed input)."""
    write_atomic(CMD, text)


def results_for(ack: dict | None, seq: int):
    if not ack:
        return None
    for c in ack.get("recent", []):
        if c.get("seq") == seq:
            return c.get("results")
    return None


TERMINAL = {"completed", "failed", "rejected", "aborted", "not_implemented"}


def wait_for(seq: int, timeout: float = 30.0, terminal: bool = True):
    """Poll ack.json until `seq` shows up (and, if terminal, every result is final)."""
    t0 = time.time()
    res = None
    while time.time() - t0 < timeout:
        res = results_for(read_ack(), seq)
        if res is not None and (not terminal or all(r.get("status") in TERMINAL for r in res)):
            return res
        time.sleep(0.1)
    return res


def wait_fresh_state(min_seq: int = 0, timeout: float = 10.0):
    """A state document newer than min_seq, written within the last 2 s."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = read_state()
        if st and st.get("seq", 0) > min_seq and time.time() * 1000 - st.get("wall_ms", 0) < 2000:
            return st
        time.sleep(0.1)
    return None
