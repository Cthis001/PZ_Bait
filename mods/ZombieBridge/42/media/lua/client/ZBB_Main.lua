-- ===================================================================
-- ZOMBIE Bridge -- driver (PLAN tasks 2.1 + 2.8)
--
-- ENABLED only when one of these is true, checked every 5 s:
--   * the session supervisor's fresh autorun config says bridge=1
--     (ZBAuto.cfg, which already expires so a stale file never arms it)
--   * zombie/bridge_enable.txt exists (manual development)
-- Disabled, the mod writes nothing and reads nothing: a human playing on
-- the server is never steered by a leftover cmd.json.
--
-- KILL SWITCH (2.8): zombie/bridge_stop.txt exists -> within one poll
-- (250 ms) the queue is cleared, everything in flight is "aborted", and every
-- new command is rejected "kill_switch" until the file is removed. State
-- keeps flowing with "stopped": true so the agent can see why.
--
-- Cadence: state + command poll every POLL_MS (4 Hz, PLAN 2.5). All file
-- I/O is pcall-guarded; a failing write is counted, never raised into
-- the game's tick.
-- ===================================================================
ZBB = ZBB or {}
ZBB.STATE_FILE  = "zombie/state.json"
ZBB.ENABLE_FILE = "zombie/bridge_enable.txt"
ZBB.STOP_FILE   = "zombie/bridge_stop.txt"
ZBB.REFLEX_FILE = "zombie/reflex_enable.txt"
ZBB.POLL_MS     = 250
ZBB.GATE_MS     = 5000

ZBB.enabled, ZBB.stopped = false, false
ZBB.nextPoll, ZBB.nextGate = 0, 0
ZBB.writeFails, ZBB.writes = 0, 0

local function fileExists(path)
    local ok, r = pcall(function() return getFileReader(path, false) end)
    if ok and r then pcall(function() r:close() end); return true end
    return false
end

function ZBB.checkGate()
    local cfg = ZBAuto and ZBAuto.cfg
    local on = (cfg ~= nil and cfg.bridge == "1") or fileExists(ZBB.ENABLE_FILE)
    if on ~= ZBB.enabled then
        ZBB.enabled = on
        print("ZBB: bridge " .. (on and "ENABLED" or "disabled"))
    end
    -- T0 reflexes have their OWN switch: they must run with no agent at all
    local rf = (cfg ~= nil and cfg.reflex == "1") or fileExists(ZBB.REFLEX_FILE)
    if rf ~= ZBB.reflexEnabled then
        ZBB.reflexEnabled = rf
        print("ZBB: T0 reflexes " .. (rf and "ENABLED" or "disabled"))
    end
    if cfg then
        ZBB.Reflex.TEST_THIRST = tonumber(cfg.reflex_test_thirst or "")
        ZBB.Reflex.TEST_HUNGER = tonumber(cfg.reflex_test_hunger or "")
        ZBB.Reflex.KILL_FOCUS = cfg.kill_focus == "1"      -- see ZBB_Reflex KILL_FOCUS
        ZBB.Reflex.HORDE_TACTIC = cfg.horde_tactic or "orig"   -- see ZBB_Reflex HORDE TACTIC
        ZBB.Reflex.FLEE_TACTIC = cfg.flee_tactic or "orig"     -- see ZBB_Reflex FLEE TACTIC (#54)
        ZBB.Ops.GROUND_TACTIC = cfg.ground_tactic or "far"   -- see ZBB_Ops GROUND TACTIC (#4)
        ZBB.Reflex.REGRAB_TACTIC = cfg.regrab_tactic or "orig"   -- see ZBB_Reflex WEAPON DROPPED (#59)
        ZBB.Reflex.DROP_TEST = cfg.drop_test == "1"
        ZBB.Ops.DRINKS = cfg.drinks == "1"   -- see ZBB_Ops waterIn DRINKS (#60)
    end
end

-- rolling build cost over the last BUILD_WINDOW documents. A single sample
-- is meaningless: getTimestampMs is millisecond-grained and the logic thread
-- is shared with the game (NV1 measured means of 1.8-4.7 ms, max not useful).
ZBB.BUILD_WINDOW = 40
ZBB.builds = {}

local function buildStats()
    local n, sum, mx = #ZBB.builds, 0, 0
    for _, v in ipairs(ZBB.builds) do sum = sum + v; if v > mx then mx = v end end
    return (n > 0) and (sum / n) or 0, mx
end

function ZBB.writeState(p)
    local ok, err = pcall(function()
        local avg, mx = buildStats()
        local rs, rc, rl = "off", "", -1
        if ZBB.reflexEnabled then
            rs, rc, rl = ZBB.Reflex.summary()
            rl = rl or -1
        end
        local t0 = getTimestampMs()
        local doc = ZBB.State.build(p, {
            enabled = ZBB.enabled, stopped = ZBB.stopped,
            last_cmd_seq = ZBB.Cmd.lastSeq, write_fails = ZBB.writeFails,
            build_avg_ms = avg, build_max_ms = mx,
            reflex = rs, reflex_counts = rc, reflex_latency_ms = rl })
        table.insert(ZBB.builds, getTimestampMs() - t0)
        if #ZBB.builds > ZBB.BUILD_WINDOW then table.remove(ZBB.builds, 1) end
        local w = getFileWriter(ZBB.STATE_FILE, true, false)
        if not w then error("getFileWriter returned nil") end
        w:write(doc)
        w:close()
    end)
    if ok then ZBB.writes = ZBB.writes + 1
    else
        ZBB.writeFails = ZBB.writeFails + 1
        if ZBB.writeFails <= 3 then print("ZBB ERROR: state write failed: " .. tostring(err)) end
    end
end

function ZBB.onTick()
    local now = getTimestampMs()
    if now >= ZBB.nextGate then
        ZBB.nextGate = now + ZBB.GATE_MS
        ZBB.checkGate()
    end
    if not ZBB.enabled and not ZBB.reflexEnabled then return end
    -- T0: reflexes at 10 Hz, NO file I/O on this path (PLAN 2.3 invariant).
    -- The kill switch stops them too: it idles Tom, full stop (PLAN 2.8).
    if ZBB.reflexEnabled and not ZBB.stopped then ZBB.Reflex.tick(getPlayer()) end
    -- per-tick behaviours (melee) run every tick, not at the 4 Hz poll rate
    if ZBB.Cmd.tickers and #ZBB.Cmd.tickers > 0 and not ZBB.stopped then
        local okT, errT = pcall(ZBB.Cmd.tickAll, getPlayer())
        if not okT then print("ZBB ERROR: tickers: " .. tostring(errT)) end
    end
    -- run_to / sprint_to: re-assert force-run every tick (see ZBB_Ops.walkWith)
    if ZBB.Ops.boost then
        if ZBB.stopped then ZBB.Ops.clearBoost(getPlayer())
        else
            local okB, errB = pcall(ZBB.Ops.applyBoost, getPlayer())
            if not okB then print("ZBB ERROR: boost: " .. tostring(errB)) end
        end
    end
    if now < ZBB.nextPoll then return end
    -- schedule from the previous slot, not from now: "now + 250" lets each
    -- tick's lateness accumulate (first live run measured 3.0 Hz, not 4).
    -- If more than a whole period behind (a stall), resync instead of bursting.
    ZBB.nextPoll = ZBB.nextPoll + ZBB.POLL_MS
    if ZBB.nextPoll <= now then ZBB.nextPoll = now + ZBB.POLL_MS end

    local p = getPlayer()
    if not ZBB.enabled then
        -- reflex-only: keep internal results honest, touch no bridge files
        pcall(ZBB.Cmd.sweep, p)
        -- the kill switch must still work with the bridge's file I/O off
        local stopOnly = fileExists(ZBB.STOP_FILE)
        if stopOnly and not ZBB.stopped then ZBB.stopped = true; ZBB.Cmd.halt(p) end
        if not stopOnly then ZBB.stopped = false end
        return
    end
    local stop = fileExists(ZBB.STOP_FILE)
    if stop and not ZBB.stopped then
        ZBB.stopped = true
        ZBB.Cmd.halt(p)
        ZBB.State.event("kill_switch", { on = true })
        print("ZBB: KILL SWITCH engaged -- queue cleared, commands refused")
    elseif not stop and ZBB.stopped then
        ZBB.stopped = false
        ZBB.State.event("kill_switch", { on = false })
        print("ZBB: kill switch released")
    end

    local ok, err = pcall(function()
        ZBB.Cmd.process(p, ZBB.Cmd.readFile(), ZBB.stopped)
        ZBB.Cmd.sweep(p)
        ZBB.Cmd.writeAck()
    end)
    if not ok then print("ZBB ERROR: command poll: " .. tostring(err)) end

    if p then ZBB.writeState(p) end
end

function ZBB.onPlayerDeath(p)
    if ZBB.enabled then ZBB.State.event("died", {}) end
end

function ZBB.onGameStart()
    print("ZBB: in game, bridge " .. tostring(ZBB.VERSION) .. " waiting for the enable gate")
    ZBB.nextGate = 0
end

Events.OnTick.Add(ZBB.onTick)
-- a step's facing, re-asserted from inside the player update too (ZBB_Ops.refaceInUpdate)
Events.OnPlayerUpdate.Add(function(p)
    if ZBB.Ops and ZBB.Ops.boost and ZBB.Ops.boost.face and not ZBB.stopped then
        pcall(ZBB.Ops.refaceInUpdate, p)
    end
end)
Events.OnPlayerDeath.Add(ZBB.onPlayerDeath)
Events.OnGameStart.Add(ZBB.onGameStart)
