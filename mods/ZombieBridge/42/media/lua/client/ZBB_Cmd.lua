-- ===================================================================
-- ZOMBIE Bridge -- cmd.json reader, whitelist validator, dispatcher, ack
-- (PLAN 2.5 + tasks 2.3 / 2.5; 2.4 fills in the op implementations)
--
-- Every command is checked in this order, and the FIRST failure is the
-- reason in ack.json. Nothing reaches the game unless all of it passes:
--   1. file  <= 16 KB, strict JSON (ZBB_Json), top level an object
--   2. envelope: schema == 1, integer seq, issued_ms, ttl_ms (1..60000),
--      mode in enqueue|replace|abort, actions an array of <= 16
--   3. seq > the last seq seen          (an old seq is IGNORED, not acked:
--                                        "readers ignore a consumed seq")
--   4. not expired (issued_ms + ttl_ms), not from the future (> 5 s skew)
--   5. kill switch not engaged
--   6. per action: op in the whitelist; ops cut by SCOPE_TRIM_v3 are
--      "out_of_scope"; every field known, typed and in range; coordinates
--      within MAX_RANGE tiles of Tom; nothing else allowed
-- A command is all-or-nothing: one bad action rejects the whole command, so
-- the agent never gets half a plan executed.
-- ===================================================================
ZBB = ZBB or {}
ZBB.Cmd = ZBB.Cmd or {}
local C = ZBB.Cmd
-- LOAD ORDER: client files load alphabetically, so this file runs BEFORE
-- ZBB_Json.lua. Create the shared table here; ZBB_Json fills the same table
-- later. Only ever use J.x at CALL time, never copy J.x at load time.
ZBB.Json = ZBB.Json or {}
local J = ZBB.Json

C.CMD_FILE  = "zombie/cmd.json"
C.ACK_FILE  = "zombie/ack.json"
C.MAX_ACTIONS = 16
C.MAX_TTL_MS  = 60000
C.MAX_SKEW_MS = 5000
C.MAX_RANGE   = 300           -- tiles from Tom; further is a planner error
C.PENDING = C.PENDING or {}  -- op -> why it is not built yet (filled by ZBB_Ops)
C.RUN_TIMEOUT_MS   = 180000   -- started but never finished -> failed
C.RECENT = 8                  -- commands kept in ack.json "recent"

C.lastSeq = C.lastSeq or -1
C.recent = C.recent or {}     -- { {seq=, results={...}} }, newest last
C.dirty = false

-- ----------------------------------------------------------------- schema
-- field spec: { kind, required, a, b }
--   int/num: a..b range ; str: max length a, pattern b ; enum: set a
--   strs: array of strings, max count a, max length b ; obj: nested spec a
local function f(kind, req, a, b) return { kind = kind, req = req, a = a, b = b } end
local ITEM = "^[%w_]+%.[%w_%-]+$"
local Z = f("int", false, 0, 7)
local XY = { x = f("int", true, 0, 100000), y = f("int", true, 0, 100000), z = Z }
-- zombie online IDs: live (loop check 8, many spawned zombies) they passed
-- 100000 and every stomp/attack at them was refused "out_of_bounds:target" --
-- 1165 refusals in 30 min, T0 retrying 10 times a second
local ZID = 2147483647
local function with(base, extra)
    local t = {}
    for k, v in pairs(base) do t[k] = v end
    for k, v in pairs(extra or {}) do t[k] = v end
    return t
end
local FILTER = f("obj", false, {
    tags = f("strs", false, 8, 32),
    items = f("strs", false, 16, 64),
    max_weight = f("num", false, 0, 50),
    max_count = f("int", false, 1, 100),
})

C.OPS = {
    -- inch: walk only the first INCH tiles of the (fence-routed) way (see inchPath)
    -- adj: an ENGAGE walk -- to a standable square within adj of (x, y), routed
    -- round furniture (ZBB.Ops.approach); no way there fails "no_route"
    walk_to   = with(XY, { inch = f("num", false, 0.5, 20), adj = f("int", false, 0, 3) }),
    run_to    = with(XY),
    sprint_to = with(XY),
    -- a walk that keeps facing zombie `face` (never turn Tom's back on it)
    step_to   = with(XY, { face = f("int", false, -1, ZID) }),
    face      = { x = f("int", true, 0, 100000), y = f("int", true, 0, 100000) },
    -- FENCE HOLD (ZBB_Reflex HOLD): T0 keeps him at (x, y) for `seconds` (0 releases)
    hold      = { x = f("int", true, 0, 100000), y = f("int", true, 0, 100000), seconds = f("int", true, 0, 120) },
    attack    = { target = f("int", false, -1, ZID) },
    aim       = { x = f("int", false, 0, 100000), y = f("int", false, 0, 100000) },
    shove     = {},
    stomp     = { target = f("int", false, -1, ZID), aim = f("int", false, 0, 3), side = f("bool", false), waist = f("bool", false) },
    equip     = { item = f("str", true, 64, ITEM), slot = f("enum", false, { primary = 1, secondary = 1, both = 1 }) },
    unequip   = { slot = f("enum", true, { primary = 1, secondary = 1, both = 1 }) },
    take_items = with({ x = f("int", false, 0, 100000), y = f("int", false, 0, 100000), z = Z }, { filter = FILTER }),
    drop_items = { filter = f("obj", true, FILTER.a) },
    transfer  = { item = f("str", true, 64, ITEM), count = f("int", false, 1, 100),
                  dest = f("enum", true, { floor = 1, container = 1, bag = 1, inventory = 1 }),
                  x = f("int", false, 0, 100000), y = f("int", false, 0, 100000), z = Z },
    search_container = with(XY),
    open_door  = with(XY),
    close_door = with(XY),
    shelter    = with(XY, { leave = f("bool", false) }),   -- leave: out through it (slip out the back)
    climb_fence  = with(XY),
    -- pick a floor item up (a weapon dropped by a vault fall, #59): item on or next to x,y; id first
    take_floor   = with(XY, { item = f("str", true, 64, ITEM), id = f("int", false, 0, 2147483647) }),
    climb_window = with(XY),
    smash_window = with(XY),
    clear_glass  = with(XY),
    eat   = { item = f("str", true, 64, ITEM), portion = f("enum", false, { all = 1, half = 1, quarter = 1 }) },
    -- x,y,z = drink straight from a world water source (sink, barrel)
    drink = { item = f("str", false, 64, ITEM), x = f("int", false, 0, 100000), y = f("int", false, 0, 100000), z = Z,
              allow_tainted = f("bool", false) },
    -- not in PLAN 2.5's 33: water from the world was unreachable without it
    -- (live agent run 3: 24 failed find_water routines)
    fill_water = with(XY, { item = f("str", false, 64, ITEM), allow_tainted = f("bool", false) }),
    bandage = { part = f("str", false, 32, "^[%w_]+$"), item = f("str", false, 64, ITEM),
                replace = f("bool", false) },      -- swap a dirty (useless) bandage for a clean one
    craft = { recipe = f("str", true, 64, "^[%w_ %-]+$"), count = f("int", false, 1, 20) },
    -- not in PLAN 2.5: soak 4 bled out with no bandages; cloth rips into them
    rip = {},
    -- user: 41 dirty rags. x,y = the sink's Wash menu (ISWashClothing); without:
    -- CleanBandage from carried water above `keep` litres (no clean source near)
    wash_rags = { x = f("int", false, 0, 100000), y = f("int", false, 0, 100000), z = Z,
                  max = f("int", false, 1, 50), keep = f("num", false, 0, 20) },
    strip = {},          -- take off worn cotton clothing to rip it (bleeding, nothing else)
    take_curtain = with(XY),
    build = with(XY, { recipe = f("str", true, 64, "^[%w_ %-]+$") }),
    plant = with(XY, { seed = f("str", true, 64, ITEM) }),
    water_crop = with(XY),
    -- not in PLAN 2.5's 33: the trimmed "farm" goal owns plow->seed->water->
    -- harvest, and nothing else could make a plowed plot
    till = with(XY),
    harvest = with(XY),
    forage = { radius = f("int", false, 1, 20), minutes = f("int", false, 1, 30) },
    say   = { text = f("str", true, 200, nil), channel = f("enum", false, { say = 1 }) },
    emote = { name = f("str", true, 32, "^[%w_]+$") },
    idle  = { seconds = f("int", false, 0, 60) },
    -- not in PLAN 2.5: REST (user, 2026-12-04: "If fatigued he needs to find a safe
    -- place to sit and recover"). Sitting regains endurance x5 (javap 42.22.2).
    sit   = {},
    stand = {},
}
-- PLAN 2.5 listed 33; SCOPE_TRIM_v3 removed these four. Named so the agent
-- learns WHY, rather than seeing an "unknown op" for something in the plan.
C.OUT_OF_SCOPE = { repair_vehicle = "vehicles cut (SCOPE_TRIM_v3)",
    enter_vehicle = "vehicles cut (SCOPE_TRIM_v3)", drive_to = "vehicles cut (SCOPE_TRIM_v3)",
    sleep = "SleepAllowed=false on this server" }

local function isInt(v) return type(v) == "number" and v == math.floor(v) end

local function checkField(name, spec, v)
    local k = spec.kind
    if k == "int" or k == "num" then
        if type(v) ~= "number" or (k == "int" and not isInt(v)) then
            return "bad_type:" .. name .. " (want " .. k .. ")"
        end
        if (spec.a and v < spec.a) or (spec.b and v > spec.b) then
            return "out_of_bounds:" .. name
        end
    elseif k == "str" then
        if type(v) ~= "string" then return "bad_type:" .. name .. " (want string)" end
        if #v == 0 then return "empty:" .. name end
        if spec.a and #v > spec.a then return "too_long:" .. name end
        if spec.b and not string.find(v, spec.b) then return "bad_format:" .. name end
    elseif k == "enum" then
        if type(v) ~= "string" or not spec.a[v] then return "bad_value:" .. name end
    elseif k == "bool" then
        if type(v) ~= "boolean" then return "bad_type:" .. name .. " (want bool)" end
    elseif k == "strs" then
        if not J.isArray(v) then return "bad_type:" .. name .. " (want array)" end
        if v.__n > spec.a then return "too_many:" .. name end
        for i = 1, v.__n do
            if type(v[i]) ~= "string" or #v[i] == 0 or #v[i] > spec.b then
                return "bad_value:" .. name .. "[" .. i .. "]"
            end
        end
    elseif k == "obj" then
        if not J.isObject(v) then return "bad_type:" .. name .. " (want object)" end
        for kk, vv in pairs(v) do
            local s2 = spec.a[kk]
            if not s2 then return "unknown_field:" .. name .. "." .. tostring(kk) end
            local e = checkField(name .. "." .. kk, s2, vv)
            if e then return e end
        end
    end
    return nil
end

--- Validate one action table. Returns nil or a reason string.
function C.checkAction(a, px, py)
    if not J.isObject(a) then return "action_not_object" end
    local op = a.op
    if type(op) ~= "string" then return "missing_op" end
    if C.OUT_OF_SCOPE[op] then return "out_of_scope:" .. op .. " (" .. C.OUT_OF_SCOPE[op] .. ")" end
    local spec = C.OPS[op]
    if not spec then return "unknown_op:" .. string.sub(op, 1, 32) end
    for k, v in pairs(a) do
        if k ~= "op" then
            local s = spec[k]
            if not s then return "unknown_field:" .. tostring(k) end
            if v == J.NULL then return "null_field:" .. tostring(k) end
            local e = checkField(k, s, v)
            if e then return e end
        end
    end
    for k, s in pairs(spec) do
        if s.req and a[k] == nil then return "missing_field:" .. k end
    end
    if px and a.x and a.y then
        if math.abs(a.x - px) > C.MAX_RANGE or math.abs(a.y - py) > C.MAX_RANGE then
            return "out_of_range:" .. op .. " target more than " .. C.MAX_RANGE .. " tiles away"
        end
    end
    return nil
end

--- Validate a whole decoded command. Returns nil or a reason.
-- Does NOT check seq ordering, clocks or the kill switch (see C.process).
function C.checkEnvelope(cmd)
    if not J.isObject(cmd) then return "not_an_object" end
    local known = { schema = 1, seq = 1, issued_ms = 1, ttl_ms = 1, mode = 1, actions = 1 }
    for k in pairs(cmd) do
        if not known[k] then return "unknown_field:" .. tostring(k) end
    end
    if cmd.schema ~= 1 then return "bad_schema" end
    if not isInt(cmd.seq) or cmd.seq < 0 then return "bad_seq" end
    if not isInt(cmd.issued_ms) or cmd.issued_ms <= 0 then return "bad_issued_ms" end
    if not isInt(cmd.ttl_ms) or cmd.ttl_ms < 1 or cmd.ttl_ms > C.MAX_TTL_MS then return "bad_ttl_ms" end
    local m = cmd.mode
    if m ~= "enqueue" and m ~= "replace" and m ~= "abort" then return "bad_mode" end
    if not J.isArray(cmd.actions) then return "actions_not_array" end
    if cmd.actions.__n > C.MAX_ACTIONS then return "too_many_actions" end
    if m ~= "abort" and cmd.actions.__n == 0 then return "no_actions" end
    if m == "abort" and cmd.actions.__n > 0 then return "abort_takes_no_actions" end
    return nil
end

-- ----------------------------------------------------------------- acks
local function record(seq, results)
    table.insert(C.recent, { seq = seq, results = results })
    while #C.recent > C.RECENT do table.remove(C.recent, 1) end
    C.dirty = true
end

local function setStatus(r, status, reason)
    if r.status == status and r.reason == reason then return end
    r.status, r.reason = status, reason
    if status == "running" then r.started_ms = getTimestampMs() end
    if status == "completed" or status == "failed" or status == "aborted" then
        r.done_ms = getTimestampMs()
    end
    C.dirty = true
end

local TERMINAL = { completed = 1, failed = 1, rejected = 1, aborted = 1, not_implemented = 1 }

local function putResults(buf, results)
    table.insert(buf, '[')
    for i, r in ipairs(results) do
        if i > 1 then table.insert(buf, ',') end
        table.insert(buf, '{"idx":' .. (i - 1) .. ',"op":' .. J.q(r.op or "?") .. ',"status":' .. J.q(r.status))
        if r.reason then table.insert(buf, ',"reason":' .. J.q(r.reason)) end
        if r.started_ms and r.done_ms then
            table.insert(buf, ',"ms":' .. J.int(r.done_ms - r.started_ms))
        end
        table.insert(buf, '}')
    end
    table.insert(buf, ']')
end

function C.ackDocument()
    local buf = { '{"schema":1,"wall_ms":' .. tostring(getTimestampMs()) }
    local last = C.recent[#C.recent]
    table.insert(buf, ',"ack_seq":' .. (last and J.int(last.seq) or "-1"))
    table.insert(buf, ',"results":')
    putResults(buf, last and last.results or {})
    table.insert(buf, ',"recent":[')
    for i, c in ipairs(C.recent) do
        if i > 1 then table.insert(buf, ',') end
        table.insert(buf, '{"seq":' .. J.int(c.seq) .. ',"results":')
        putResults(buf, c.results)
        table.insert(buf, '}')
    end
    table.insert(buf, ']}')
    return table.concat(buf)
end

function C.writeAck()
    if not C.dirty then return end
    C.dirty = false
    pcall(function()
        local w = getFileWriter(C.ACK_FILE, true, false)
        if w then w:write(C.ackDocument()); w:close() end
    end)
end

-- ----------------------------------------------------------------- ops
-- An implementation returns a timed action to enqueue, or (nil, status,
-- reason) for ops that finish immediately or cannot run.
C.IMPL = C.IMPL or {}

-- INCH (user, 2026-12-04: "For packs Tom needs to inch up towards them so walking
-- shorter distance than normal pathfinding. This should work in conjunction with
-- the attempted pathfinding to move around stair railings and fences"). The way
-- to (x, y) is routed as usual (ZBB.Ops.routeFor: round fences), then cut after
-- a.inch tiles; the agent re-issues the next inch once it has looked again.
--- A square Tom can walk onto: a floor, nothing solid, free (javap 42.22.2
-- IsoGridSquare.TreatAsSolidFloor / isSolid / isSolidTrans / isFree(boolean)).
function C.standable(s)
    local function q(f) local ok, v = pcall(f); if ok then return v end return nil end
    if q(function() return s:TreatAsSolidFloor() end) == false then return false end
    if q(function() return s:isSolid() end) == true then return false end
    if q(function() return s:isSolidTrans() end) == true then return false end
    if q(function() return s:isFree(false) end) == false then return false end
    return true          -- a check that cannot be asked (a stub) does not block
end

function C.inchPath(p, wps, inch)
    local px, py = p:getX(), p:getY()
    local left, out = inch, {}
    for _, wsq in ipairs(wps) do
        local wx, wy = wsq:getX() + 0.5, wsq:getY() + 0.5
        local d = math.sqrt((wx - px) ^ 2 + (wy - py) ^ 2)
        if d <= left then
            table.insert(out, wsq); left = left - d; px, py = wx, wy
        else
            -- the cut square must be one he can stand on (crowd c11 s2,
            -- 20261204_185443_s2: it fell on a blocked square, every walk "stopped"
            -- on its first tick, ~70 re-issues in a minute on one tile). Try along
            -- the line (inch, +1, -1, +2) and a tile either side of each.
            local ux, uy = (wx - px) / math.max(d, 0.01), (wy - py) / math.max(d, 0.01)
            local pick
            for _, l in ipairs({ left, left + 1, left - 1, left + 2 }) do
                if l > 0.5 then
                    for _, side in ipairs({ 0, 1, -1 }) do
                        local s = getCell():getGridSquare(math.floor(px + ux * l - uy * side),
                            math.floor(py + uy * l + ux * side), wsq:getZ())
                        if s and C.standable(s) then pick = s; break end
                    end
                end
                if pick then break end
            end
            if pick then table.insert(out, pick) end
            break
        end
    end
    return out
end

C.IMPL.walk_to = function(p, a)
    local sq = getCell():getGridSquare(a.x, a.y, a.z or 0)
    if not sq then return nil, "failed", "square_not_loaded" end
    -- ENGAGE (see ZBB.Ops.approach): adj given, or an agent walk to a square he
    -- cannot stand on (a zombie by / behind a couch, a counter) -> next to it, round
    -- the furniture. Live 20261205_122849_s2: the plain walk "stopped" every time.
    local adj = a.adj
    if adj == nil and not C.internalCall and not C.standable(sq) then adj = 1 end
    local wps
    if adj and ZBB.Ops and ZBB.Ops.approach then
        local okA, w, why = pcall(ZBB.Ops.approach, p, a.x, a.y, a.z or 0, adj)
        if okA then
            if not w then return nil, "failed", why or "no_route" end
            if #w == 0 then return nil, "completed", "adjacent" end
            wps = w
        end
    end
    -- FENCES (see ZBB.Ops.route): round them by waypoints, fence-free
    if not wps then wps = ZBB.Ops and ZBB.Ops.routeFor and ZBB.Ops.routeFor(p, a) end
    if a.inch then
        wps = C.inchPath(p, wps or { sq }, a.inch)
        if #wps == 0 then return nil, "completed", "inch_zero" end
        if #wps == 1 then return ISWalkToTimedAction:new(p, wps[1]) end
    end
    if wps then
        local acts = {}
        for _, wsq in ipairs(wps) do table.insert(acts, ISWalkToTimedAction:new(p, wsq)) end
        return { actions = acts }
    end
    return ISWalkToTimedAction:new(p, sq)
end

C.IMPL.idle = function(p, a)
    return nil, "completed", nil
end

--- Track a GROUP of timed actions as one result, on the INSTANCES (vanilla
-- classes untouched -- the technique NV2 verified live). An op may need
-- several actions (walk adjacent, transfer out of a bag, the act itself):
--   running   when any of them starts
--   completed when the LAST one performs
--   failed    when any stops before the group completed
-- PRIMARY: vanilla menu functions queue helpers around the real act --
-- onDrinkFluid queues open-recipe, drink, then ISDryMyself, which STOPS itself
-- as a no-op when Tom is dry (live: Tom drank 1 L, thirst 0, yet the op read
-- "failed stopped" because the trailing helper stopped). When an op names its
-- primary action type, the op completes when THAT performs and fails if THAT
-- stops; helpers stopping do not decide the outcome (a helper that stops
-- before the primary ran leaves the primary unqueued -> sweep fails it).
local function trackGroup(actions, r, primary)
    r.group = actions
    r.queued_ms = getTimestampMs()
    local last = actions[#actions]
    r.hasPrimary = primary ~= nil
    local function isPrimary(a) return primary ~= nil and a.Type == primary end
    for _, action in ipairs(actions) do
        local oStart, oPerform, oStop = action.start, action.perform, action.stop
        action.start = function(self, ...)
            if r.status == "queued" then setStatus(r, "running") end
            if oStart then return oStart(self, ...) end
        end
        action.perform = function(self, ...)
            r.performed = (r.performed or 0) + 1
            if (primary and isPrimary(self)) or (not primary and self == last) then
                r.primaryDone = true
                setStatus(r, "completed")
            elseif r.status == "queued" then setStatus(r, "running") end
            if oPerform then return oPerform(self, ...) end
        end
        action.stop = function(self, ...)
            if primary and not isPrimary(self) then
                r.helperStopped = true                -- not decisive on its own
            else
                r.stopped = true
                if r.status ~= "completed" and r.status ~= "aborted" then
                    -- In MP a consuming action can end with a client-side stop
                    -- after the server already did the work (live: "eat" acked
                    -- stopped, apple gone). An op may supply verify(): if the
                    -- WORLD shows the work done, it is done.
                    local okV, done = false, false
                    if r.verify then okV, done = pcall(r.verify) end
                    if okV and done then setStatus(r, "completed", "done_despite_stop")
                    else
                        setStatus(r, "failed", "stopped")
                        -- sprints v3/v4: every walk "stopped" on its first tick for
                        -- 45 minutes, across a server restart, at full health; log
                        -- the body's pose (at most every 5 s) so the cause shows
                        local nowMs = getTimestampMs()
                        if nowMs - (C.lastStopLog or 0) >= 5000 then
                            C.lastStopLog = nowMs
                            pcall(function()
                                local pl = getSpecificPlayer(0)
                                ZBB.State.event("reflex", { act = "op_stopped", type = tostring(self.Type),
                                    pose = ZBB.Ops.pose(pl), x = pl:getX(), y = pl:getY() })
                            end)
                        end
                    end
                end
            end
            if oStop then return oStop(self, ...) end
        end
    end
end

local function queueOf(p)
    local ok, q = pcall(function() return ISTimedActionQueue.getTimedActionQueue(p) end)
    return ok and q or nil
end

--- Run fn (which calls vanilla code that queues actions itself) and return
-- the actions it added. ISTimedActionQueue.add starts an action AT ONCE if
-- the queue was empty, so the caller must treat an already-current action
-- as running (see dispatch).
function C.newActionsFrom(p, fn)
    local q = queueOf(p)
    local before = {}
    if q then for _, a in ipairs(q.queue) do before[a] = true end end
    fn()
    local added = {}
    q = queueOf(p)
    if q then for _, a in ipairs(q.queue) do if not before[a] then table.insert(added, a) end end end
    return added
end

local function abortPending(why)
    for _, c in ipairs(C.recent) do
        for _, r in ipairs(c.results) do
            if not TERMINAL[r.status] then setStatus(r, "aborted", why) end
        end
    end
end

--- IMPL contract. impl(p, action_table) returns ONE of:
--   nil, status, reason           finished immediately (or could not start)
--   <timed action>                the bridge tracks it and queues it
--   { actions = {a1, a2, ...} }   the bridge tracks them and queues them in order
--   { queued = {a1, ...} }        already queued (by vanilla code); bridge tracks them
local function startResult(p, r, impl, a)
    local ok, res, st, why = pcall(impl, p, a)
    if not ok then
        local msg = tostring(res)
        if string.find(msg, "unreachable", 1, true) then
            r.status, r.reason = "failed", "unreachable (no free tile next to the target)"
        else
            r.status, r.reason = "failed", "impl_error: " .. msg
        end
        return
    end
    if res == nil then
        r.status, r.reason = st or "completed", why; return
    end
    if type(res) == "table" and res.ticker then
        -- a per-tick behaviour, not a timed action (melee: vanilla's attack
        -- hook CLEARS the action queue when a swing starts, so a queued
        -- action would be killed by its own success)
        r.status = "running"
        r.started_ms = getTimestampMs()
        r.ticker = res.ticker
        table.insert(C.tickers, r)
        return
    end
    local list, mustQueue
    if type(res) == "table" and res.queued then list, mustQueue = res.queued, false
    elseif type(res) == "table" and res.actions then list, mustQueue = res.actions, true
    else list, mustQueue = { res }, true end
    if #list == 0 then
        r.status, r.reason = "failed", "nothing_queued (vanilla refused: precondition not met)"; return
    end
    r.status = "queued"
    if type(res) == "table" then r.verify = res.verify end
    trackGroup(list, r, type(res) == "table" and res.primary or nil)
    if mustQueue then
        local ok2, err = pcall(function() for _, x in ipairs(list) do ISTimedActionQueue.add(x) end end)
        if not ok2 then r.status, r.reason = "failed", "enqueue_error: " .. tostring(err); return end
    end
    -- the first action may already have begun inside add() (empty queue)
    local q = queueOf(p)
    if q and q.current and r.status == "queued" then
        for _, x in ipairs(list) do if x == q.current then setStatus(r, "running") end end
    end
end

function C.dispatch(p, cmd)
    local results = {}
    if cmd.mode == "abort" or cmd.mode == "replace" then
        abortPending(cmd.mode == "abort" and "abort" or "superseded")
        pcall(function() ISTimedActionQueue.clear(p) end)
    end
    if cmd.mode == "abort" then
        record(cmd.seq, { { op = "abort", status = "completed" } })
        return
    end
    for i = 1, cmd.actions.__n do
        local a = cmd.actions[i]
        local r = { op = a.op, status = "accepted" }
        results[i] = r
        local impl = C.IMPL[a.op]
        if not impl then
            r.status, r.reason = "not_implemented", "op " .. a.op .. " is validated but not built yet ("
                .. (C.PENDING[a.op] or "task 2.4") .. ")"
        else
            startResult(p, r, impl, a)
        end
    end
    record(cmd.seq, results)
end

C.tickers = C.tickers or {}
C.VERIFY_GRACE_MS = 1500
C.TICKER_TIMEOUT_MS = 5000

--- Advance per-tick behaviours. Called EVERY game tick while enabled (not
-- at the 4 Hz poll rate): a swing has to be pressed the tick the weapon is
-- ready. A ticker returns nil to continue, or status, reason to finish.
function C.tickAll(p)
    if #C.tickers == 0 then return end
    local now = getTimestampMs()
    local keep = {}
    for _, r in ipairs(C.tickers) do
        if not TERMINAL[r.status] then
            local ok, st, why = pcall(r.ticker, p, r, now)
            if not ok then
                setStatus(r, "failed", "ticker_error: " .. tostring(st))
            elseif st then
                setStatus(r, st, why)
            elseif now - (r.started_ms or now) > C.TICKER_TIMEOUT_MS then
                setStatus(r, "failed", "timeout")
            end
            if not TERMINAL[r.status] then table.insert(keep, r) end
        end
    end
    C.tickers = keep
end

--- Run one op from INSIDE the game (the T0 reflex layer), through the same
-- validator and implementation as an agent command, but without cmd.json,
-- seq or ack. Returns the result table (status/reason update in place), or
-- nil, reason if the op fails validation.
function C.runInternal(p, a)
    local why = C.checkAction(a, p:getX(), p:getY())
    if why then return nil, why end
    local impl = C.IMPL[a.op]
    if not impl then return nil, "not_implemented" end
    local r = { op = a.op, status = "accepted", internal = true }
    C.internalCall = true                 -- a REFLEX order (flee legs are not routed, see ZBB.Ops.route)
    local okS, err = pcall(startResult, p, r, impl, a)
    C.internalCall = false
    if not okS then error(err) end
    -- internal results are not in C.recent, so the queue sweep must see them
    table.insert(C.internal, r)
    return r
end
C.internal = C.internal or {}

--- Abort everything the AGENT has in flight (the reflex layer preempts it).
function C.preemptAgent(p, why)
    abortPending(why)
    pcall(function() ISTimedActionQueue.clear(p) end)
end

--- Queued actions that silently LEFT the queue without starting (vanilla's
-- isValid() said no, or the queue was reset) fail at once; anything stuck
-- past RUN_TIMEOUT fails. A long walk ahead of an action is legitimate, so
-- there is no fixed start timeout any more.
function C.sweep(p)
    local now = getTimestampMs()
    local inQueue = {}
    local q = p and queueOf(p)
    if q then for _, a in ipairs(q.queue) do inQueue[a] = true end end
    -- agent results AND the reflex layer's internal ones
    local sets = {}
    for _, c in ipairs(C.recent) do table.insert(sets, c) end
    table.insert(sets, { results = C.internal })
    for _, c in ipairs(sets) do
        for _, r in ipairs(c.results) do
            if (r.status == "queued" or r.status == "running") and r.group then
                local present = false
                for _, a in ipairs(r.group) do if inQueue[a] then present = true end end
                if not present and q then
                    -- B42's ISInventoryTransferAction MERGES consecutive transfers
                    -- into the first one, so later members leave the queue without
                    -- ever starting (live: transfer 2 nails -> both moved, yet the
                    -- second action never ran). Something performed and nothing was
                    -- stopped = the work got done.
                    -- live (user, footwork check): Tom cleared a window's glass, the
                    -- action left the queue untracked, and clear_glass was reported
                    -- "dropped_from_queue" -- so the agent gave up on the window and
                    -- went back to the locked door. Ask the op's verify() first, with
                    -- a grace period for the server's change to reach this client.
                    local verified = false
                    if r.verify and not r.primaryDone then
                        local okV, done = pcall(r.verify)
                        verified = okV and done == true
                    end
                    if verified then
                        setStatus(r, "completed", "done_despite_drop")
                    elseif r.verify and not r.primaryDone and (r.dropT == nil or now - r.dropT < C.VERIFY_GRACE_MS) then
                        r.dropT = r.dropT or now            -- look again next tick
                    elseif r.primaryDone then
                        setStatus(r, "completed")
                    elseif not r.hasPrimary and (r.performed or 0) > 0 and not r.stopped then
                        setStatus(r, "completed", "merged_by_vanilla")
                    else
                        -- a helper (the walk there) stopped and vanilla dropped the rest:
                        -- the target was unreachable (live agent run 2: 22 searches)
                        local why = r.status == "queued" and "dropped_from_queue" or "dropped_mid_group"
                        if r.helperStopped and not r.primaryDone then why = "unreachable (walk stopped)" end
                        setStatus(r, "failed", why)
                    end
                elseif r.queued_ms and now - r.queued_ms > C.RUN_TIMEOUT_MS then
                    setStatus(r, "failed", "timeout")
                end
            end
        end
    end
    local keep = {}
    for _, r in ipairs(C.internal) do if not TERMINAL[r.status] then table.insert(keep, r) end end
    C.internal = keep
end

-- ----------------------------------------------------------------- read
function C.readFile()
    local ok, txt = pcall(function()
        local r = getFileReader(C.CMD_FILE, false)
        if not r then return nil end
        local lines = {}
        local line = r:readLine()
        local total = 0
        while line do
            total = total + #line + 1
            if total > J.MAX_BYTES + 1 then r:close(); return string.rep(" ", J.MAX_BYTES + 1) end
            table.insert(lines, line)
            line = r:readLine()
        end
        r:close()
        return table.concat(lines, "\n")
    end)
    if ok then return txt end
    return nil
end

local function rejectWhole(seq, reason)
    record(seq, { { op = "command", status = "rejected", reason = reason } })
end

--- One poll. text: file contents (nil = no file). Returns a short outcome
-- string for logging/tests: "none" | "ignored_old" | "rejected" | "dispatched".
function C.process(p, text, stopped)
    if text == nil or text == "" then return "none" end
    if text == C.lastText then return "none" end            -- unchanged file
    C.lastText = text
    local cmd, err = J.decode(text)
    if cmd == nil then
        rejectWhole(-1, "bad_json: " .. tostring(err)); return "rejected"
    end
    local seq = J.isObject(cmd) and isInt(cmd.seq) and cmd.seq or -1
    if seq >= 0 and seq <= C.lastSeq then return "ignored_old" end
    local e = C.checkEnvelope(cmd)
    if e then
        if seq > C.lastSeq then C.lastSeq = seq end
        rejectWhole(seq, e); return "rejected"
    end
    C.lastSeq = seq
    local now = getTimestampMs()
    if cmd.issued_ms > now + C.MAX_SKEW_MS then rejectWhole(seq, "clock_skew"); return "rejected" end
    if now > cmd.issued_ms + cmd.ttl_ms then rejectWhole(seq, "expired"); return "rejected" end
    if stopped then rejectWhole(seq, "kill_switch"); return "rejected" end
    -- T0 is fighting or fleeing: the agent's plan waits (PLAN 2.3: Lua keeps him alive)
    if ZBB.Reflex and ZBB.Reflex.emergency and ZBB.Reflex.emergency() then
        rejectWhole(seq, "reflex_active:" .. tostring(ZBB.Reflex.current and ZBB.Reflex.current.kind))
        return "rejected"
    end
    if not p or p:isDead() then rejectWhole(seq, "no_live_player"); return "rejected" end
    local px, py = p:getX(), p:getY()
    for i = 1, cmd.actions.__n do
        local why = C.checkAction(cmd.actions[i], px, py)
        if why then rejectWhole(seq, "action[" .. (i - 1) .. "] " .. why); return "rejected" end
    end
    C.dispatch(p, cmd)
    return "dispatched"
end

--- Kill switch engaged: clear the queue once, fail everything in flight.
function C.halt(p)
    abortPending("kill_switch")
    if p then pcall(function() ISTimedActionQueue.clear(p) end) end
end
