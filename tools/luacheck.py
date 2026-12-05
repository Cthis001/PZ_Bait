"""
Syntax-check the ZOMBIE spike Lua against a real Lua 5.1 parser (lupa/LuaJIT),
which is what Project Zomboid uses (Kahlua/Lua 5.1 semantics).

This does NOT run the mod -- PZ globals don't exist here. It only proves the
files PARSE. A syntax error discovered in-game costs a full client restart and
a server reconnect; discovering it here costs a second.
"""
import sys, os, glob

try:
    import lupa
except ImportError:
    print("lupa not installed; cannot syntax-check")
    sys.exit(2)

from lupa import LuaRuntime

MOD = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mods")

lua = LuaRuntime(unpack_returned_tuples=True)
# Lua 5.1 has loadstring; 5.2+ uses load. lupa may build against either.
checker = lua.eval("""
function(src, name)
    local loader = loadstring or load
    local fn, err = loader(src, name)
    if fn == nil then return err end
    return nil
end
""")

files = sorted(glob.glob(os.path.join(MOD, "**", "*.lua"), recursive=True))
if not files:
    print(f"no lua files found under {MOD}")
    sys.exit(2)

fail = 0
for path in files:
    src = open(path, encoding="utf-8").read()
    rel = os.path.relpath(path, MOD)
    err = checker(src, "@" + rel)
    if err is not None:
        print(f"SYNTAX ERROR  {rel}\n              {err}")
        fail += 1
    else:
        print(f"parses OK     {rel}  ({len(src.splitlines())} lines)")

print()
print(f"{len(files) - fail}/{len(files)} files parse cleanly")
sys.exit(1 if fail else 0)
