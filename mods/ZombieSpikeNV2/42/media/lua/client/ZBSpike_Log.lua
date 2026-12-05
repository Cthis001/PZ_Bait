--[[
    ZOMBIE Spike NV2 — logger
    Structured, timestamped logging to console + Zomboid/Lua/zombie_spike/nv2_log.txt

    Everything the spike learns lands here. The log file is the deliverable:
    it is what gets read back to decide whether NV2 passed.
]]

ZBSpikeLog = ZBSpikeLog or {}

ZBSpikeLog.FILE      = "zombie_spike/nv2_log.txt"
ZBSpikeLog.buffer    = {}
ZBSpikeLog.runId     = nil
ZBSpikeLog.writeFail = false

local function nowStamp()
    -- real-world clock; getTimestampMs is ms since epoch
    local ms = getTimestampMs and getTimestampMs() or 0
    return tostring(ms)
end

function ZBSpikeLog.env()
    local parts = {}
    table.insert(parts, "isClient=" .. tostring(isClient()))
    table.insert(parts, "isServer=" .. tostring(isServer()))
    table.insert(parts, "isCoopHost=" .. tostring(isCoopHost and isCoopHost() or "n/a"))
    local sp = (not isClient()) and (not isServer())
    table.insert(parts, "singleplayer=" .. tostring(sp))
    if getCore() then
        table.insert(parts, "version=" .. tostring(getCore():getVersion()))
    end
    return table.concat(parts, " ")
end

--- Append one structured line. category is a short tag (ENV/ACTION/RESULT/ERROR).
function ZBSpikeLog.log(category, msg)
    local line = string.format("[%s] [%s] %s", nowStamp(), category, tostring(msg))
    print("ZBSPIKE " .. line)
    table.insert(ZBSpikeLog.buffer, line)
    ZBSpikeLog.flush()
end

--- Log a key=value table on one line, sorted for stable diffs.
function ZBSpikeLog.logKV(category, tbl)
    local keys = {}
    for k in pairs(tbl) do table.insert(keys, k) end
    table.sort(keys)
    local parts = {}
    for _, k in ipairs(keys) do
        table.insert(parts, tostring(k) .. "=" .. tostring(tbl[k]))
    end
    ZBSpikeLog.log(category, table.concat(parts, " "))
end

--- Write the buffer out. Append mode; creates dirs.
-- NV1 note: this is deliberately NOT called at high frequency in this spike.
-- Throughput testing is task 1.2, a separate mod.
function ZBSpikeLog.flush()
    if ZBSpikeLog.writeFail then return end
    local ok, err = pcall(function()
        -- getFileWriter(name, createDirs, append)
        local w = getFileWriter(ZBSpikeLog.FILE, true, true)
        if not w then error("getFileWriter returned nil") end
        for _, line in ipairs(ZBSpikeLog.buffer) do
            w:write(line .. "\r\n")
        end
        w:close()
    end)
    if ok then
        ZBSpikeLog.buffer = {}
    else
        ZBSpikeLog.writeFail = true
        print("ZBSPIKE [ERROR] log flush failed, console only from here: " .. tostring(err))
    end
end

function ZBSpikeLog.banner(title)
    ZBSpikeLog.log("----", "======== " .. title .. " ========")
end
