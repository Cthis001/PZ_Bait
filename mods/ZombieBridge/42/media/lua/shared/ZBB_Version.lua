-- ZOMBIE Bridge -- version marker (PLAN task 2.1).
-- In shared/ so BOTH the client and the dedicated server load it: the 2.1
-- success test is "loads on client and server, logs version". The server log
-- line proves the server's Mods= list really carries the bridge.
ZBB = ZBB or {}
ZBB.VERSION = "0.1.0"
ZBB.SCHEMA  = 1

local side = "client"
if isServer and isServer() then side = "server" end
print("ZBB: ZOMBIE Bridge " .. ZBB.VERSION .. " (schema " .. ZBB.SCHEMA .. ") loaded on " .. side)
