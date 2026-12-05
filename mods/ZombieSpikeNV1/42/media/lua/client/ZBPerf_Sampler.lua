--[[
    ZOMBIE Spike NV1 — frame-gap sampler

    Measures the thing that actually matters: does our disk write stall a FRAME?

    Sampled on Events.OnRenderTick, not OnTick. OnRenderTick is the render thread
    (vanilla uses it in JoyPadSetup.lua:1262, ISRemoveItemTool.lua:74), which is
    where a hitch is visible to the player. Sampling on OnTick would measure the
    logic tick and miss render stalls entirely.

    WHY A HISTOGRAM, NOT A MEAN:
    A good mean with occasional 80 ms spikes is a FAILURE -- players feel the spike,
    not the average. The gate in TASK_1.2_NV1_PLAN.md is "no gap > 50 ms", which a
    mean cannot express. So we bucket and keep the tail.

    TIMER RESOLUTION CAVEAT:
    getTimestampMs() is millisecond-granular. A single 4 Hz write may cost 0.3 ms,
    i.e. BELOW the clock's resolution. Never trust one sample; accumulate over many
    and divide (see ZBPerf_Main batched timing), and watch the tail for spikes.
]]

ZBPerfSampler = ZBPerfSampler or {}

-- Bucket upper bounds in ms. 16.7 ms = one frame at 60 fps.
ZBPerfSampler.BUCKETS = { 8, 16, 33, 50, 100, 250, math.huge }
ZBPerfSampler.BUCKET_NAMES = { "<8", "8-16", "16-33", "33-50", "50-100", "100-250", ">250" }

function ZBPerfSampler.reset()
    ZBPerfSampler.counts   = {}
    for i = 1, #ZBPerfSampler.BUCKETS do ZBPerfSampler.counts[i] = 0 end
    ZBPerfSampler.frames   = 0
    ZBPerfSampler.lastMs   = nil
    ZBPerfSampler.sumGap   = 0
    ZBPerfSampler.maxGap   = 0
    ZBPerfSampler.maxGapAt = 0
    ZBPerfSampler.over50   = 0
    ZBPerfSampler.startMs  = getTimestampMs()
    -- Keep the worst few gaps with timestamps so a spike can be correlated
    -- against what the game was doing.
    ZBPerfSampler.worst    = {}
    ZBPerfSampler.running  = false
    ZBPerfSampler.resetPaired()
end

-- ===================================================================
-- PAIRED / BANDED ACCUMULATION  (for the outdoor loaded test)
--
-- Outdoors the frame rate swings for reasons that have nothing to do with us:
-- hordes, chunk streaming, combat animation, line of sight. Running "off" for
-- 20 minutes and then "full" for 20 minutes would compare two different worlds
-- and blame the difference on our writes. That is precisely the A/B#1 error.
--
-- Instead the harness ALTERNATES arms every few seconds, so both arms sample the
-- same fight, the same street, the same horde. And every frame is additionally
-- tagged with how many zombies were visible at the time, so we can answer the
-- question that actually matters:
--
--     "does our cost GROW with zombie count, and does it grow faster than the
--      game's own cost does?"
--
-- Comparing A vs B WITHIN a zombie band is the only honest comparison available
-- in an uncontrolled environment.
-- ===================================================================

ZBPerfSampler.ZBANDS      = { 1, 5, 10, 20, math.huge }
ZBPerfSampler.ZBAND_NAMES = { "0", "1-4", "5-9", "10-19", "20+" }

function ZBPerfSampler.resetPaired()
    ZBPerfSampler.arm   = nil   -- "off" or "full", set by the driver
    ZBPerfSampler.zband = 1     -- index into ZBANDS, refreshed at 4 Hz (not per frame)
    ZBPerfSampler.pair  = {}
    for _, a in ipairs({ "off", "full" }) do
        ZBPerfSampler.pair[a] = {}
        for i = 1, #ZBPerfSampler.ZBANDS do
            ZBPerfSampler.pair[a][i] =
                { frames = 0, sum = 0, over50 = 0, max = 0, blocks = 0 }
        end
    end
end

--- Cheap: called at 4 Hz from the tick driver, never per frame.
function ZBPerfSampler.setZombieCount(n)
    for i = 1, #ZBPerfSampler.ZBANDS do
        if n < ZBPerfSampler.ZBANDS[i] then
            ZBPerfSampler.zband = i
            return
        end
    end
    ZBPerfSampler.zband = #ZBPerfSampler.ZBANDS
end

ZBPerfSampler.reset()

function ZBPerfSampler.start()
    ZBPerfSampler.reset()
    ZBPerfSampler.running = true
end

function ZBPerfSampler.stop()
    ZBPerfSampler.running = false
end

--- Called every render tick. Must stay cheap: this runs at frame rate, and an
--- expensive sampler would corrupt the very measurement it is taking.
function ZBPerfSampler.onRenderTick()
    if not ZBPerfSampler.running then return end
    local now = getTimestampMs()
    local last = ZBPerfSampler.lastMs
    ZBPerfSampler.lastMs = now
    if not last then return end

    local gap = now - last
    if gap < 0 then return end  -- clock went backwards; discard rather than pollute

    ZBPerfSampler.frames = ZBPerfSampler.frames + 1
    ZBPerfSampler.sumGap = ZBPerfSampler.sumGap + gap

    for i = 1, #ZBPerfSampler.BUCKETS do
        if gap < ZBPerfSampler.BUCKETS[i] then
            ZBPerfSampler.counts[i] = ZBPerfSampler.counts[i] + 1
            break
        end
    end

    if gap > 50 then
        ZBPerfSampler.over50 = ZBPerfSampler.over50 + 1
        -- Record the offender with a timestamp relative to run start.
        if #ZBPerfSampler.worst < 20 then
            table.insert(ZBPerfSampler.worst,
                { gap = gap, at = now - ZBPerfSampler.startMs })
        end
    end

    if gap > ZBPerfSampler.maxGap then
        ZBPerfSampler.maxGap = gap
        ZBPerfSampler.maxGapAt = now - ZBPerfSampler.startMs
    end

    -- paired/banded accumulation: same fight, both arms, tagged by zombie count
    local arm = ZBPerfSampler.arm
    if arm then
        local cell = ZBPerfSampler.pair[arm][ZBPerfSampler.zband]
        cell.frames = cell.frames + 1
        cell.sum    = cell.sum + gap
        if gap > 50 then cell.over50 = cell.over50 + 1 end
        if gap > cell.max then cell.max = gap end
    end
end

--- Paired report: arm A vs arm B compared WITHIN each zombie band.
function ZBPerfSampler.pairedLines()
    local out = {}
    table.insert(out, string.format("%-8s %8s %8s %8s %8s %8s %9s",
        "zombies", "off_n", "off_ms", "full_n", "full_ms", "delta", "full_>50"))
    local anyData = false
    for i = 1, #ZBPerfSampler.ZBANDS do
        local o = ZBPerfSampler.pair["off"][i]
        local f = ZBPerfSampler.pair["full"][i]
        if o.frames > 0 or f.frames > 0 then
            anyData = true
            local om = (o.frames > 0) and (o.sum / o.frames) or 0
            local fm = (f.frames > 0) and (f.sum / f.frames) or 0
            local delta = "n/a"
            -- A delta is only meaningful when BOTH arms saw the same conditions.
            -- Require a minimum sample in each, else report n/a rather than noise.
            if o.frames >= 100 and f.frames >= 100 then
                delta = string.format("%+.2f", fm - om)
            end
            table.insert(out, string.format("%-8s %8d %8.2f %8d %8.2f %8s %9d",
                ZBPerfSampler.ZBAND_NAMES[i], o.frames, om, f.frames, fm, delta, f.over50))
        end
    end
    if not anyData then table.insert(out, "  (no paired data -- not a paired run)") end
    return out
end

--- Percentile from the bucket histogram. Returns the bucket UPPER BOUND, so it is
--- an over-estimate -- stated plainly rather than implying false precision.
function ZBPerfSampler.percentileBucket(p)
    local target = ZBPerfSampler.frames * p
    local cum = 0
    for i = 1, #ZBPerfSampler.BUCKETS do
        cum = cum + ZBPerfSampler.counts[i]
        if cum >= target then
            return ZBPerfSampler.BUCKET_NAMES[i]
        end
    end
    return "n/a"
end

function ZBPerfSampler.summary()
    local f = ZBPerfSampler.frames
    if f == 0 then return { frames = 0 } end
    local elapsedS = (getTimestampMs() - ZBPerfSampler.startMs) / 1000.0
    return {
        frames      = f,
        elapsed_s   = string.format("%.1f", elapsedS),
        fps_mean    = string.format("%.1f", f / math.max(0.001, elapsedS)),
        gap_mean_ms = string.format("%.2f", ZBPerfSampler.sumGap / f),
        gap_max_ms  = ZBPerfSampler.maxGap,
        gap_max_at_s = string.format("%.1f", ZBPerfSampler.maxGapAt / 1000.0),
        gaps_over_50 = ZBPerfSampler.over50,
        p50_bucket  = ZBPerfSampler.percentileBucket(0.50),
        p99_bucket  = ZBPerfSampler.percentileBucket(0.99),
    }
end

function ZBPerfSampler.histogramLines()
    local out = {}
    local f = math.max(1, ZBPerfSampler.frames)
    for i = 1, #ZBPerfSampler.BUCKETS do
        local c = ZBPerfSampler.counts[i]
        if c > 0 then
            table.insert(out, string.format("%-9s %7d  %5.2f%%",
                ZBPerfSampler.BUCKET_NAMES[i] .. "ms", c, 100.0 * c / f))
        end
    end
    return out
end
