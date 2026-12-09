"""
Shared harness for the per-routine op tests (tools/test_op_*.py).

Each routine (forage, build/dismantle, mechanic, boil water, farm) is tested
on its own file, so one can be run, read and judged alone. They all load the
REAL ZombieBridge Lua, in the game's order, over the same stubbed PZ API as
tools/test_bridge.py: its STUBS string is read from that file (one source of
truth), not copied.

    from op_harness import Harness
    h = Harness(extra_stubs=LUA)        # stubs for this routine's game API
    h.run([{"op": "forage"}])           # -> ["failed|nothing_spotted"]
    h.queue_types()                     # -> ["ISWalkToTimedAction", ...]
    h.finish(True)                      # the current action performs
    h.check("name", cond, detail)
    h.done()                            # prints the summary, exits 1 on a failure
"""
import ast
import json
import os
import sys

from lupa import LuaRuntime

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOD = os.path.join(HERE, "mods", "ZombieBridge", "42", "media", "lua")
NOW = 1_000_000_000
X, Y = 10770, 10271


def _lua_files(d):          # the game loads only *.lua, alphabetically
    return [os.path.join(MOD, d, n) for n in sorted(os.listdir(os.path.join(MOD, d))) if n.endswith(".lua")]


def bridge_stubs():
    """The STUBS string of tools/test_bridge.py, without running that file."""
    src = open(os.path.join(HERE, "tools", "test_bridge.py"), encoding="utf-8").read()
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "STUBS" for t in node.targets):
            return ast.literal_eval(node.value)
    raise RuntimeError("STUBS not found in tools/test_bridge.py")


class Harness:
    def __init__(self, extra_stubs=""):
        self.lua = LuaRuntime(unpack_returned_tuples=True)
        self.lua.execute(bridge_stubs())
        self.lua.execute(extra_stubs)
        for p in _lua_files("shared") + _lua_files("client"):
            self.lua.execute(open(p, encoding="utf-8").read())
        self.fails = []
        self.seq = 5000
        self._proc = self.lua.eval("function(t) return ZBB.Cmd.process(_PLAYER, t, false) end")
        self._res = self.lua.eval("""function(seq)
            for _, c in ipairs(ZBB.Cmd.recent) do if c.seq == seq then
                local out = {}
                for i, r in ipairs(c.results) do out[i] = r.status .. "|" .. tostring(r.reason) end
                return table.concat(out, ";") end end
            return nil end""")

    # ---------------------------------------------------------------- commands
    def run(self, actions, mode="enqueue", clear=True):
        self.seq += 1
        if clear:
            self.lua.execute("_QUEUE = {}; _QOBJ.current = nil")
        env = {"schema": 1, "seq": self.seq, "issued_ms": int(self.lua.eval("_MS")), "ttl_ms": 15000, "mode": mode, "actions": actions}
        self._proc(json.dumps(env))
        return self.status()

    def status(self, seq=None):
        s = self._res(seq or self.seq)
        return s.split(";") if s else None

    def queue_types(self):
        n = int(self.lua.eval("#_QUEUE"))
        return [self.lua.eval(f"_QUEUE[{i}].Type") for i in range(1, n + 1)]

    def finish(self, ok=True):
        """The current timed action ends (performs, or stops), and the bridge looks."""
        self.lua.execute(f"_finish({'true' if ok else 'false'})")
        self.poll()

    def poll(self):
        """Time passes (past the verify grace) and the bridge sweeps the queue."""
        self.lua.execute("_MS = _MS + 2000; ZBB.Cmd.sweep(_PLAYER)")

    # ------------------------------------------------------------------ checks
    def check(self, name, cond, detail=""):
        print(f"  [{'ok  ' if cond else 'FAIL'}] {name}" + (f"  -- {detail}" if detail and not cond else ""))
        if not cond:
            self.fails.append(name)

    def done(self, title):
        if self.fails:
            print(f"\n{len(self.fails)} FAILED ({title}): {self.fails}")
            sys.exit(1)
        print(f"\nALL {title.upper()} TESTS PASSED")
