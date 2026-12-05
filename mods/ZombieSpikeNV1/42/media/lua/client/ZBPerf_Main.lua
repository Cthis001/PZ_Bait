--[[
    ZOMBIE Spike NV1 — harness, modes, indoor patrol, results

    ANSWERS: can we serialise state to disk at 4 Hz without hitching the frame?

    FOUR MODES, ONE VARIABLE EACH. This decomposition is the point of the whole
    exercise: "it's slow" is useless, "serialisation is slow" and "I/O is slow" have
    different fixes (cheaper format vs lower frequency).

        off         no build, no write      -- baseline / control
        build       build, no write         -- serialisation cost ALONE
        write-tiny  40-byte payload, write  -- I/O call overhead ALONE
        full        build + write           -- the real thing

    build - off      = our encoder's cost
    write-tiny - off = the engine's open/write/close cost
    full             should ~= the sum. If it doesn't, that's a finding.

    INDOOR CONFINEMENT (user constraint, enforced in code):
      "Stay in the house. In town, walking outside attracts attention and you lose
       reproducibility."
    A horde loads zombie AI + pathfinding onto the same single core as the render
    thread (V12), so an interrupted soak produces frame gaps caused by the GAME that
    are indistinguishable from gaps caused by OUR WRITES. That is plausible garbage,
    which is worse than no data. Guards: room-bounded waypoints, isOutside() reject,
    isFree() reject, and abort-on-zombie-approach with the run marked TAINTED.
]]

require "ZBPerf_Sampler"
require "ZBPerf_State"

ZBPerf = ZBPerf or {}

ZBPerf.MODES   = { "off", "build", "write-tiny", "full" }
ZBPerf.mode    = "off"
ZBPerf.hz      = 4.0
ZBPerf.STATE_FILE  = "zombie/state.json"
ZBPerf.RESULT_FILE = "zombie_perf/nv1_results.txt"

-- write accounting
ZBPerf.writes        = 0
ZBPerf.buildMsTotal  = 0
ZBPerf.writeMsTotal  = 0
ZBPerf.buildBatch    = 0   -- ms accumulated over the current batch
ZBPerf.writeBatch    = 0
ZBPerf.batchSize     = 100 -- timer is 1ms-granular; batch so the mean is meaningful
ZBPerf.batchCount    = 0
ZBPerf.worstBuildMs  = 0
ZBPerf.worstWriteMs  = 0
ZBPerf.bytesTotal    = 0
ZBPerf.bytesMax      = 0
ZBPerf.bytesMin      = 1e9
ZBPerf.lastWriteMs   = 0
ZBPerf.batchMeans    = {}  -- per-batch means, so we can see drift over 30 min

-- patrol / soak
ZBPerf.patrol      = nil
ZBPerf.soakRunning = false
ZBPerf.soakStartMs = 0
ZBPerf.soakLabel   = "scripted"
ZBPerf.tainted     = nil
ZBPerf.TAINT_DIST  = 15   -- zombie within this many tiles ends the clean run
ZBPerf.PREFLIGHT_DIST = 30

local TINY = string.rep("x", 40)

local function P() return getSpecificPlayer(0) end

local function say(t)
    local p = P()
    if p then pcall(function() p:Say(t) end) end
    print("ZBPERF " .. t)
end
ZBPerf.say = say

-- ===================================================================
-- accounting reset
-- ===================================================================
function ZBPerf.resetCounters()
    ZBPerf.writes, ZBPerf.buildMsTotal, ZBPerf.writeMsTotal = 0, 0, 0
    ZBPerf.buildBatch, ZBPerf.writeBatch, ZBPerf.batchCount = 0, 0, 0
    ZBPerf.worstBuildMs, ZBPerf.worstWriteMs = 0, 0
    ZBPerf.bytesTotal, ZBPerf.bytesMax, ZBPerf.bytesMin = 0, 0, 1e9
    ZBPerf.batchMeans = {}
    ZBPerf.tainted = nil
end

-- ===================================================================
-- the sampled write, called at ZBPerf.hz
-- ===================================================================
function ZBPerf.doSample()
    local p = P()
    if not p then return end
    local mode = ZBPerf.mode
    if mode == "off" then return end

    local payload
    local bc = ZBPerf.bandCost and ZBPerf.bandCost[ZBPerfSampler.zband] or nil
    if mode == "build" or mode == "full" then
        local t0 = getTimestampMs()
        payload = ZBState.build(p)
        local dt = getTimestampMs() - t0
        ZBPerf.buildBatch = ZBPerf.buildBatch + dt
        if dt > ZBPerf.worstBuildMs then ZBPerf.worstBuildMs = dt end
        local n = #payload
        ZBPerf.bytesTotal = ZBPerf.bytesTotal + n
        if n > ZBPerf.bytesMax then ZBPerf.bytesMax = n end
        if n < ZBPerf.bytesMin then ZBPerf.bytesMin = n end
        if bc then
            bc.build = bc.build + dt
            bc.bytes = bc.bytes + n
            if dt > bc.worstBuild then bc.worstBuild = dt end
        end
    elseif mode == "write-tiny" then
        payload = TINY
    end

    if mode == "write-tiny" or mode == "full" then
        local t1 = getTimestampMs()
        -- No :flush() exists on the writer (only :write and :close), so durability
        -- is tied to close(). Every sample must open/write/close; that cost is
        -- unavoidable and is precisely what we are measuring here.
        local ok = pcall(function()
            local w = getFileWriter(ZBPerf.STATE_FILE, true, false) -- overwrite
            if w then
                w:write(payload)
                w:close()
            end
        end)
        local dt = getTimestampMs() - t1
        ZBPerf.writeBatch = ZBPerf.writeBatch + dt
        if dt > ZBPerf.worstWriteMs then ZBPerf.worstWriteMs = dt end
        if bc then bc.write = bc.write + dt end
        if not ok then say("write FAILED -- aborting mode") ; ZBPerf.mode = "off" ; return end
    end

    if bc and (mode == "build" or mode == "full") then
        bc.n = bc.n + 1
    end

    ZBPerf.writes = ZBPerf.writes + 1
    ZBPerf.batchCount = ZBPerf.batchCount + 1
    if ZBPerf.batchCount >= ZBPerf.batchSize then
        local bMean = ZBPerf.buildBatch / ZBPerf.batchCount
        local wMean = ZBPerf.writeBatch / ZBPerf.batchCount
        table.insert(ZBPerf.batchMeans,
            string.format("%.3f/%.3f", bMean, wMean))
        ZBPerf.buildMsTotal = ZBPerf.buildMsTotal + ZBPerf.buildBatch
        ZBPerf.writeMsTotal = ZBPerf.writeMsTotal + ZBPerf.writeBatch
        ZBPerf.buildBatch, ZBPerf.writeBatch, ZBPerf.batchCount = 0, 0, 0
    end
end

-- ===================================================================
-- indoor patrol
-- ===================================================================

--- Collect free, indoor squares belonging to the player's current room.
function ZBPerf.roomSquares()
    local p = P(); if not p then return nil, "no player" end
    local sq = p:getCurrentSquare(); if not sq then return nil, "no square" end
    local room = sq:getRoom()
    if not room then return nil, "not in a room -- stand INSIDE a building" end
    local def = room:getRoomDef()
    if not def then return nil, "room has no RoomDef" end

    -- Bounds via getX/getY/getX2/getY2, as SpawnRateChecker.lua:55-56 does.
    local x1, y1 = def:getX(), def:getY()
    local x2, y2 = def:getX2(), def:getY2()
    local z = sq:getZ()
    local cell = getCell()
    local free, outside = {}, 0
    for x = x1, x2 do
        for y = y1, y2 do
            local s = cell:getGridSquare(x, y, z)
            if s then
                if s:isOutside() then
                    outside = outside + 1
                elseif s:isFree(false) then
                    table.insert(free, s)
                end
            end
        end
    end
    return {
        squares = free, outside = outside,
        name = tostring(room:getName()),
        bounds = string.format("%d,%d..%d,%d", x1, y1, x2, y2),
        z = z,
    }
end

--- Count zombies near the player.
--- IMPORTANT: getNumVisibleZombies() ALONE undercounts badly. Vanilla always sums
--- visible + chasing (SadisticMusicDirector.lua:14 `numVisible + numChasing`), and
--- ISSearchManager.lua:1096-1097 additionally tests getNumVeryCloseZombies().
--- "Visible" appears to mean in the view cone; a zombie chasing you from behind is
--- NOT visible but is very much your problem. Our first loaded run reported a peak
--- of 2 zombies across 20 minutes of outdoor play, which is how this was caught.
function ZBPerf.zombiesNear(dist)
    local p = P(); if not p then return 0 end
    local n = nil
    pcall(function()
        local st = p:getStats()
        n = (st:getNumVisibleZombies() or 0)
          + (st:getNumChasingZombies() or 0)
          + (st:getNumVeryCloseZombies() or 0)
    end)
    if n then return n end
    local sq = p:getCurrentSquare(); if not sq then return 0 end
    local cell, cnt = getCell(), 0
    local r = math.min(dist, 20)
    for dx = -r, r do
        for dy = -r, r do
            local s = cell:getGridSquare(sq:getX()+dx, sq:getY()+dy, sq:getZ())
            if s then
                local mv = s:getMovingObjects()
                if mv then
                    for i = 0, mv:size()-1 do
                        if instanceof(mv:get(i), "IsoZombie") then cnt = cnt + 1 end
                    end
                end
            end
        end
    end
    return cnt
end

--- Go/no-go before a soak. Refuses to start rather than burn 30 minutes on an
--- uninterpretable histogram.
function ZBPerf.preflight()
    local info, err = ZBPerf.roomSquares()
    if not info then
        say("PREFLIGHT FAIL: " .. tostring(err))
        return nil
    end
    local nFree = #info.squares
    local zomb = ZBPerf.zombiesNear(ZBPerf.PREFLIGHT_DIST)
    print(string.format("ZBPERF [PREFLIGHT] room=%s bounds=%s indoor_free_squares=%d",
        info.name, info.bounds, nFree))
    print(string.format("ZBPERF [PREFLIGHT] zombies_visible=%d outside_squares_in_room=%d",
        zomb, info.outside))

    if nFree < 4 then
        say("PREFLIGHT FAIL: only " .. nFree .. " free indoor squares, need >= 4")
        return nil
    end
    if zomb > 0 then
        say("PREFLIGHT FAIL: " .. zomb .. " zombie(s) visible. Move somewhere quiet.")
        return nil
    end

    -- Pick the two furthest-apart free squares for the longest clean walk.
    local a, b, best = info.squares[1], info.squares[2], -1
    for i = 1, nFree do
        for j = i + 1, nFree do
            local s1, s2 = info.squares[i], info.squares[j]
            local d = math.abs(s1:getX()-s2:getX()) + math.abs(s1:getY()-s2:getY())
            if d > best then best, a, b = d, s1, s2 end
        end
    end
    say(string.format("PREFLIGHT READY room=%s A=(%d,%d) B=(%d,%d) %.1fHz",
        info.name, a:getX(), a:getY(), b:getX(), b:getY(), ZBPerf.hz))
    return { a = a, b = b, at = "a", info = info }
end

function ZBPerf.patrolTick()
    if not ZBPerf.soakRunning or not ZBPerf.patrol then return end
    if ZBPerf.soakLabel ~= "scripted" then return end
    local p = P(); if not p then return end
    if ISTimedActionQueue.isPlayerDoingAction(p) then return end

    local tgt = (ZBPerf.patrol.at == "a") and ZBPerf.patrol.a or ZBPerf.patrol.b
    ZBPerf.patrol.at = (ZBPerf.patrol.at == "a") and "b" or "a"
    -- Walk only. No doors, no running: nothing that makes noise or varies load.
    pcall(function()
        ISTimedActionQueue.add(ISWalkToTimedAction:new(p, tgt))
    end)
end

-- ===================================================================
-- LOADED / OUTDOOR MODE
--
-- Everything measured so far is indoors with zero zombies -- a floor, not the
-- operating condition. Tom lives outdoors in town. This mode answers the two
-- questions that floor cannot:
--
--   Q1. Does OUR cost grow with zombie count? (vision scan is the suspect)
--   Q2. Under real load, is our contribution still negligible against the
--       game's own cost?
--
-- DESIGN: arms alternate every ALT_SECONDS. Both arms therefore sample the same
-- fight, the same street, the same horde. Sequential 20-min blocks would compare
-- two different worlds -- the A/B#1 error that nearly failed NV1 falsely.
--
-- No indoor gating here, obviously. The taint check is DISABLED: zombies are the
-- point. Pre-flight only reports; it never refuses.
-- ===================================================================
ZBPerf.loaded      = false
ZBPerf.ALT_SECONDS = 10
ZBPerf.nextAltMs   = 0
ZBPerf.zPeak       = 0
ZBPerf.zSum        = 0
ZBPerf.zSamples    = 0
-- per-band write cost, to answer Q1 directly
ZBPerf.bandCost    = nil

function ZBPerf.resetBandCost()
    ZBPerf.bandCost = {}
    for i = 1, #ZBPerfSampler.ZBANDS do
        ZBPerf.bandCost[i] = { n = 0, build = 0, write = 0, bytes = 0,
                               worstBuild = 0, zsum = 0 }
    end
end

function ZBPerf.startLoaded(minutes)
    local p = P(); if not p then return end
    ZBPerf.loaded     = true
    ZBPerf.soakLabel  = "loaded-outdoor"
    ZBPerf.patrol     = nil          -- you drive; no scripted patrol
    ZBPerf.mode       = "off"        -- arm alternator takes over immediately
    ZBPerf.hz         = 4.0
    ZBPerf.resetCounters()
    ZBPerf.resetBandCost()
    ZBPerf.zPeak, ZBPerf.zSum, ZBPerf.zSamples = 0, 0, 0
    ZBPerfSampler.start()
    ZBPerfSampler.arm = "off"
    ZBPerf.soakRunning = true
    ZBPerf.soakStartMs = getTimestampMs()
    ZBPerf.soakMinutes = minutes or 20
    ZBPerf.nextAltMs   = getTimestampMs() + ZBPerf.ALT_SECONDS * 1000
    say(string.format("LOADED TEST %.0f min -- alternating off/full every %ds. GO OUTSIDE.",
        ZBPerf.soakMinutes, ZBPerf.ALT_SECONDS))
    say("Fight, run, get chased. Taint check is OFF -- zombies are the point.")
end

--- Flip the arm. Called from the tick driver.
function ZBPerf.alternate()
    local a = (ZBPerfSampler.arm == "off") and "full" or "off"
    ZBPerfSampler.arm = a
    ZBPerf.mode = a
    local cell = ZBPerfSampler.pair[a][ZBPerfSampler.zband]
    cell.blocks = cell.blocks + 1
end

-- ===================================================================
-- soak control
-- ===================================================================
function ZBPerf.startSoak(label, mode, minutes)
    local patrol = nil
    if label == "scripted" then
        patrol = ZBPerf.preflight()
        if not patrol then return end
    else
        -- Manual runs still report the venue, but do not gate on it: the player is
        -- driving and may legitimately open doors or fight.
        local info = ZBPerf.roomSquares()
        say("MANUAL soak; venue=" .. (info and info.name or "unknown"))
    end
    ZBPerf.loaded = false
    ZBPerfSampler.arm = nil
    ZBPerf.patrol = patrol
    ZBPerf.soakLabel = label
    ZBPerf.mode = mode
    ZBPerf.hz = 4.0
    ZBPerf.resetCounters()
    ZBPerf.resetBandCost()
    ZBPerfSampler.start()
    ZBPerf.soakRunning = true
    ZBPerf.soakStartMs = getTimestampMs()
    ZBPerf.soakMinutes = minutes or 30
    say(string.format("SOAK START label=%s mode=%s %.0f min @%.1fHz",
        label, mode, ZBPerf.soakMinutes, ZBPerf.hz))
end

function ZBPerf.stopSoak(reason)
    if not ZBPerf.soakRunning then return end
    ZBPerf.soakRunning = false
    ZBPerfSampler.stop()
    ZBPerf.mode = "off"
    say("SOAK STOP (" .. tostring(reason) .. ")")
    ZBPerf.writeResults(reason)
end

-- ===================================================================
-- results
-- ===================================================================
function ZBPerf.writeResults(reason)
    local lines = {}
    local function L(s) table.insert(lines, s) end

    local s = ZBPerfSampler.summary()
    local writes = math.max(1, ZBPerf.writes)
    local buildTotal = ZBPerf.buildMsTotal + ZBPerf.buildBatch
    local writeTotal = ZBPerf.writeMsTotal + ZBPerf.writeBatch

    L("================ ZOMBIE NV1 RESULT ================")
    L("when          : " .. tostring(getTimestampMs()))
    L("label         : " .. tostring(ZBPerf.soakLabel))
    L("mode          : " .. tostring(ZBPerf.mode) .. "  (at stop)")
    L("stop reason   : " .. tostring(reason))
    if ZBPerf.tainted then
        L("*** TAINTED   : " .. ZBPerf.tainted)
        L("*** This run is NOT a clean steady-state measurement. Reported separately.")
    end
    if ZBPerf.patrol and ZBPerf.patrol.info then
        L("venue         : room=" .. ZBPerf.patrol.info.name ..
          " bounds=" .. ZBPerf.patrol.info.bounds)
    end
    L("")
    L("-- frame gaps (render thread) --")
    L("frames        : " .. tostring(s.frames))
    L("elapsed_s     : " .. tostring(s.elapsed_s))
    L("fps_mean      : " .. tostring(s.fps_mean))
    L("gap_mean_ms   : " .. tostring(s.gap_mean_ms))
    L("gap_max_ms    : " .. tostring(s.gap_max_ms) .. " at t+" .. tostring(s.gap_max_at_s) .. "s")
    L("p50_bucket    : " .. tostring(s.p50_bucket))
    L("p99_bucket    : " .. tostring(s.p99_bucket))
    L("GAPS OVER 50ms: " .. tostring(s.gaps_over_50) .. "   <-- THE GATE (must be 0)")
    L("")
    L("-- histogram --")
    for _, h in ipairs(ZBPerfSampler.histogramLines()) do L("  " .. h) end
    L("")
    L("-- worst gaps (>50ms, first 20) --")
    if #ZBPerfSampler.worst == 0 then
        L("  none")
    else
        for _, w in ipairs(ZBPerfSampler.worst) do
            L(string.format("  %d ms at t+%.1fs", w.gap, w.at / 1000.0))
        end
    end
    L("")
    L("-- serialisation vs I/O (batched, 1ms timer granularity) --")
    L("writes        : " .. tostring(ZBPerf.writes))
    L(string.format("build_mean_ms : %.3f   (worst single %d ms)",
        buildTotal / writes, ZBPerf.worstBuildMs))
    L(string.format("write_mean_ms : %.3f   (worst single %d ms)",
        writeTotal / writes, ZBPerf.worstWriteMs))
    L(string.format("total_mean_ms : %.3f", (buildTotal + writeTotal) / writes))
    if ZBPerf.bytesMax > 0 then
        L(string.format("payload bytes : min=%d mean=%.0f max=%d",
            ZBPerf.bytesMin, ZBPerf.bytesTotal / writes, ZBPerf.bytesMax))
    end
    L("")
    L("-- per-batch means (build/write ms, 100 writes each) --")
    L("  " .. table.concat(ZBPerf.batchMeans, "  "))

    if ZBPerf.loaded then
        L("")
        L("-- LOADED TEST: paired arms, compared WITHIN zombie band --")
        L("-- (arms alternated every " .. ZBPerf.ALT_SECONDS ..
          "s so both saw the same fights) --")
        for _, l in ipairs(ZBPerfSampler.pairedLines()) do L("  " .. l) end
        L("")
        L("  delta = full_ms - off_ms, i.e. OUR added frame time at that zombie count.")
        L("  n/a means one arm had <100 frames in that band: not enough to compare.")
        L("")
        L("-- Q1: does OUR cost grow with zombie count? --")
        L(string.format("  %-8s %7s %10s %10s %10s %8s",
            "zombies", "writes", "build_ms", "write_ms", "bytes", "worst"))
        for i = 1, #ZBPerfSampler.ZBANDS do
            local b = ZBPerf.bandCost and ZBPerf.bandCost[i]
            if b and b.n > 0 then
                L(string.format("  %-8s %7d %10.3f %10.3f %10.0f %8d",
                    ZBPerfSampler.ZBAND_NAMES[i], b.n, b.build / b.n,
                    b.write / b.n, b.bytes / b.n, b.worstBuild))
            end
        end
        L("")
        L(string.format("  zombies: peak=%d mean=%.1f over %d samples",
            ZBPerf.zPeak,
            ZBPerf.zSamples > 0 and (ZBPerf.zSum / ZBPerf.zSamples) or 0,
            ZBPerf.zSamples))
    end

    L("==================================================")
    L("")

    local ok, err = pcall(function()
        local w = getFileWriter(ZBPerf.RESULT_FILE, true, true) -- append
        if not w then error("writer nil") end
        for _, l in ipairs(lines) do w:write(l .. "\r\n") end
        w:close()
    end)
    for _, l in ipairs(lines) do print("ZBPERF " .. l) end
    if ok then
        say("results appended to Zomboid/Lua/" .. ZBPerf.RESULT_FILE)
    else
        say("RESULT WRITE FAILED (console only): " .. tostring(err))
    end
end

-- ===================================================================
-- tick driver
-- ===================================================================
ZBPerf.nextSampleMs = 0

function ZBPerf.onTick()
    local now = getTimestampMs()

    if ZBPerf.mode ~= "off" and now >= ZBPerf.nextSampleMs then
        ZBPerf.nextSampleMs = now + (1000.0 / ZBPerf.hz)
        ZBPerf.doSample()
    end

    if ZBPerf.soakRunning then
        -- Refresh the zombie band at 4 Hz, never per frame: the render-tick
        -- sampler must stay cheap or it corrupts its own measurement.
        if ZBPerf.loaded and now >= (ZBPerf.nextZCheckMs or 0) then
            ZBPerf.nextZCheckMs = now + 250
            local z = ZBPerf.zombiesNear(ZBPerf.TAINT_DIST)
            ZBPerfSampler.setZombieCount(z)
            ZBPerf.lastZ = z
            if z > ZBPerf.zPeak then ZBPerf.zPeak = z end
            ZBPerf.zSum = ZBPerf.zSum + z
            ZBPerf.zSamples = ZBPerf.zSamples + 1
            local bc = ZBPerf.bandCost and ZBPerf.bandCost[ZBPerfSampler.zband]
            if bc then bc.zsum = bc.zsum + z end
        end

        -- Alternate arms so both see the same fight.
        if ZBPerf.loaded and now >= ZBPerf.nextAltMs then
            ZBPerf.nextAltMs = now + ZBPerf.ALT_SECONDS * 1000
            ZBPerf.alternate()
        end

        -- Live band coverage, every 60s. Without this you cannot tell whether the
        -- run is gathering the data it needs until it is over -- and the first
        -- loaded run wasted 20 minutes at a peak of 2 zombies for exactly that
        -- reason. Tells you to go find a crowd while there is still time.
        if ZBPerf.loaded and now >= (ZBPerf.nextCoverMs or 0) then
            ZBPerf.nextCoverMs = now + 60000
            local parts, need = {}, {}
            for i = 1, #ZBPerfSampler.ZBANDS do
                local o = ZBPerfSampler.pair["off"][i]
                local f = ZBPerfSampler.pair["full"][i]
                local m = math.min(o.frames, f.frames)
                if m >= 100 then
                    table.insert(parts, ZBPerfSampler.ZBAND_NAMES[i] .. "=OK")
                elseif i > 2 then
                    table.insert(need, ZBPerfSampler.ZBAND_NAMES[i])
                end
            end
            local msg = "bands " .. table.concat(parts, " ")
            if #need > 0 then
                msg = msg .. " | NEED MORE: " .. table.concat(need, ",")
            end
            local mins = (ZBPerf.soakMinutes * 60 - (now - ZBPerf.soakStartMs)/1000) / 60
            say(string.format("%s | z=%d peak=%d | %.0f min left",
                msg, ZBPerf.lastZ or 0, ZBPerf.zPeak, mins))
        end

        -- taint check: only for the controlled indoor runs. In the loaded test
        -- zombies are the entire point, so it is disabled.
        if (not ZBPerf.loaded) and ZBPerf.soakLabel == "scripted"
           and not ZBPerf.tainted then
            local z = ZBPerf.zombiesNear(ZBPerf.TAINT_DIST)
            if z > 0 then
                ZBPerf.tainted = string.format(
                    "%d zombie(s) visible at t+%.1fs", z, (now - ZBPerf.soakStartMs)/1000.0)
                say("TAINTED: " .. ZBPerf.tainted .. " -- patrol stopped, still sampling")
                ISTimedActionQueue.clear(P())
            end
        end
        if (not ZBPerf.loaded) and not ZBPerf.tainted then ZBPerf.patrolTick() end

        local elapsedMin = (now - ZBPerf.soakStartMs) / 60000.0
        if elapsedMin >= ZBPerf.soakMinutes then
            ZBPerf.stopSoak("duration reached")
        end
    end
end

-- ===================================================================
-- quick A/B: 60s per mode, all four, for the Phase B decomposition
-- ===================================================================
ZBPerf.abQueue = nil

function ZBPerf.startAB(secondsPerMode)
    local pf = ZBPerf.preflight()
    if not pf then return end
    ZBPerf.patrol = pf
    ZBPerf.soakLabel = "scripted"
    ZBPerf.abQueue = { "off", "build", "write-tiny", "full" }
    ZBPerf.abSeconds = secondsPerMode or 60
    say("A/B START: " .. table.concat(ZBPerf.abQueue, " -> ") ..
        " @" .. ZBPerf.abSeconds .. "s each")
    ZBPerf.abNext()
end

function ZBPerf.abNext()
    if not ZBPerf.abQueue or #ZBPerf.abQueue == 0 then
        ZBPerf.abQueue = nil
        say("A/B COMPLETE -- compare the four blocks in the results file")
        return
    end
    local m = table.remove(ZBPerf.abQueue, 1)
    ZBPerf.mode = m
    ZBPerf.resetCounters()
    ZBPerfSampler.start()
    ZBPerf.soakRunning = true
    ZBPerf.soakStartMs = getTimestampMs()
    ZBPerf.soakMinutes = ZBPerf.abSeconds / 60.0
    say("A/B mode=" .. m)
end

local origStop = ZBPerf.stopSoak
ZBPerf.stopSoak = function(reason)
    local wasAB = (ZBPerf.abQueue ~= nil)
    origStop(reason)
    if wasAB then ZBPerf.abNext() end
end

-- ===================================================================
-- UI
-- ===================================================================
function ZBPerf.onGameStart()
    print("ZBPERF ======== ZOMBIE SPIKE NV1 LOADED ========")
    print("ZBPERF right-click the ground -> 'ZOMBIE Perf (NV1)'")
    ZBPerf.nextSampleMs = getTimestampMs()
end

function ZBPerf.onFillMenu(playerIdx, context, worldobjects, test)
    if test then return true end
    local p = getSpecificPlayer(playerIdx); if not p then return end
    local root = context:addOption("ZOMBIE Perf (NV1)", nil, nil)
    local sub = ISContextMenu:getNew(context)
    context:addSubMenu(root, sub)

    sub:addOption("0. Preflight check (safe)", p, function() ZBPerf.preflight() end)
    sub:addOption("1. A/B all 4 modes, 60s each", p, function() ZBPerf.startAB(60) end)
    sub:addOption("2. SOAK scripted 30min (full)", p,
        function() ZBPerf.startSoak("scripted", "full", 30) end)
    sub:addOption("3. SOAK manual 30min (full)", p,
        function() ZBPerf.startSoak("manual", "full", 30) end)
    sub:addOption("4. Short scripted 5min (full)", p,
        function() ZBPerf.startSoak("scripted", "full", 5) end)
    sub:addOption("5. LOADED outdoor 20min (paired)", p,
        function() ZBPerf.startLoaded(20) end)
    sub:addOption("6. LOADED outdoor 10min (paired)", p,
        function() ZBPerf.startLoaded(10) end)
    sub:addOption("STOP + write results", p, function() ZBPerf.stopSoak("manual stop") end)
end

Events.OnGameStart.Add(ZBPerf.onGameStart)
Events.OnTick.Add(ZBPerf.onTick)
Events.OnRenderTick.Add(ZBPerfSampler.onRenderTick)
Events.OnFillWorldObjectContextMenu.Add(ZBPerf.onFillMenu)
