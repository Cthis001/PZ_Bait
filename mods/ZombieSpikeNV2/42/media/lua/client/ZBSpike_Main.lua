--[[
    ZOMBIE Spike NV2 — entry point, keybinds, and right-click menu

    Manual trigger only. Nothing runs automatically except environment logging,
    because an unattended mod firing actions on a live server is exactly the
    behaviour the safety rules forbid.

    TWO WAYS TO TRIGGER — use whichever you prefer:

    A) RIGHT-CLICK the ground -> "ZOMBIE Spike (NV2)" submenu.
       Recommended. Nothing to memorise, and no laptop Fn-key problems.

    B) KEYS (in-game, character loaded, no menu open):
         F7  - log environment + nearby objects (safe, read-only, run this FIRST)
         F8  - run the full probe sequence
         F9  - print the NV2 result matrix
         F12 - run ONLY P4 (take item), the critical server-authority probe

    KEY CHOICE IS DELIBERATE. Vanilla B42 already binds:
        F1 Survival Guide    F2 Pause              F3 Normal Speed
        F4 Fast Forward x1   F5 Fast Forward x2    F6 Fast Forward x3
        F10 Screenshot       F11 Debug menu
    F6 was in the first draft of this spike and is "Fast Forward x3" — it would have
    accelerated game time underneath the probes and corrupted every tick-based
    postcondition check. F7/F8/F9/F12 are unbound in vanilla, verified by parsing
    all 82 bindings in media/lua/shared/keyBinding.lua.

    LAPTOP NOTE: many laptops require Fn+F7 etc., or an Fn-Lock toggle. If the keys
    appear to do nothing, use the right-click menu — it is the same code path.
]]

require "ZBSpike_Log"
require "ZBSpike_Probe"

ZBSpikeMain = ZBSpikeMain or {}
ZBSpikeMain.started = false

-- Verified unbound in media/lua/shared/keyBinding.lua.
local KEY_ENV    = Keyboard.KEY_F7
local KEY_RUN    = Keyboard.KEY_F8
local KEY_REPORT = Keyboard.KEY_F9
local KEY_P4     = Keyboard.KEY_F12

function ZBSpikeMain.onGameStart()
    ZBSpikeLog.banner("ZOMBIE SPIKE NV2 LOADED")
    ZBSpikeLog.log("ENV", ZBSpikeLog.env())
    ZBSpikeLog.log("INFO", "Right-click the ground -> 'ZOMBIE Spike (NV2)', or:")
    ZBSpikeLog.log("INFO", "F7=context  F8=run all  F9=report  F12=P4 only (critical)")
    ZBSpikeMain.started = true
end

--- Put a line on the player's screen as well as in the log.
-- The console is easy to miss; these findings need to be visible in-game.
function ZBSpikeMain.say(text)
    local p = getSpecificPlayer(0)
    if p then pcall(function() p:Say(text) end) end
end

--- Read-only context dump. Always safe. Tells us whether the probes can even run.
function ZBSpikeMain.logContext()
    local p = getSpecificPlayer(0)
    if not p then ZBSpikeLog.log("ENV", "no player object"); return end
    local sq = p:getCurrentSquare()
    local info = {
        x = string.format("%.1f", p:getX()),
        y = string.format("%.1f", p:getY()),
        z = p:getZ(),
        health = string.format("%.1f", p:getBodyDamage():getHealth()),
        primary = tostring(p:getPrimaryHandItem() and
                           p:getPrimaryHandItem():getFullType() or "none"),
        invItems = p:getInventory():getItems():size(),
        -- getAccessLevel() is a global in MP, and absent in SP. Guard it.
        accessLevel = tostring((isClient() and getAccessLevel) and getAccessLevel() or "sp/none"),
        square = sq and "ok" or "nil",
    }
    ZBSpikeLog.logKV("ENV", info)
    ZBSpikeLog.log("ENV", ZBSpikeLog.env())

    -- What is actually reachable nearby? Determines which probes will skip.
    if sq then
        local doors, conts, trees, items = 0, 0, 0, 0
        for dx = -4, 4 do
            for dy = -4, 4 do
                local s = getCell():getGridSquare(sq:getX()+dx, sq:getY()+dy, sq:getZ())
                if s then
                    for i = 0, s:getObjects():size()-1 do
                        local o = s:getObjects():get(i)
                        if instanceof(o, "IsoDoor") then doors = doors + 1 end
                        if instanceof(o, "IsoTree") then trees = trees + 1 end
                        local c = o:getContainer()
                        if c then
                            conts = conts + 1
                            items = items + c:getItems():size()
                        end
                    end
                end
            end
        end
        ZBSpikeLog.logKV("NEARBY", {doors=doors, containers=conts,
                                    containerItems=items, trees=trees})
        ZBSpikeMain.say(string.format("SPIKE: doors=%d containers=%d items=%d trees=%d",
                                      doors, conts, items, trees))
        if doors == 0 then
            ZBSpikeLog.log("WARN", "P2 will skip - no door within 4 tiles")
            ZBSpikeMain.say("SPIKE: P2 will SKIP, no door nearby")
        end
        if items == 0 then
            ZBSpikeLog.log("WARN", "P4 will skip - no container item within 4 tiles. THIS IS THE CRITICAL PROBE - move somewhere with loot.")
            ZBSpikeMain.say("SPIKE: P4 will SKIP - no loot nearby. MOVE, P4 is the critical probe.")
        end
        if trees == 0 then
            ZBSpikeLog.log("WARN", "P5 will skip - no tree within 4 tiles")
        end
    end
end

function ZBSpikeMain.runAll()
    ZBSpikeLog.banner("RUNNING ALL PROBES (sequenced)")
    ZBSpikeMain.say("SPIKE: running probes one at a time, ~40s")
    ZBSpikeMain.logContext()
    -- SEQUENCED, not back-to-back. Dispatching them in a row made each probe's
    -- walkAdj clear the previous probe's action (luautils.lua:119-122), which is
    -- what produced the spurious P1/P2 failures in the first run.
    ZBSpikeProbe.runSequenced({
        {name = "P1_walk",      fn = ZBSpikeProbe.p1_walk},
        {name = "P2_door",      fn = ZBSpikeProbe.p2_door},
        {name = "P3_container", fn = ZBSpikeProbe.p3_container},
        {name = "P4_take",      fn = ZBSpikeProbe.p4_take},
        {name = "P5_chop",      fn = ZBSpikeProbe.p5_chop},
        {name = "P6_craft",     fn = ZBSpikeProbe.p6_craft},
    })
end

function ZBSpikeMain.runP4()
    ZBSpikeLog.banner("P4 ONLY")
    ZBSpikeMain.say("SPIKE: P4 take-item probe, the critical one")
    ZBSpikeMain.logContext()
    ZBSpikeProbe.p4_take()
end

function ZBSpikeMain.report()
    ZBSpikeProbe.report()
    ZBSpikeMain.say("SPIKE: matrix written to Zomboid/Lua/zombie_spike/nv2_log.txt")
end

function ZBSpikeMain.onKeyPressed(key)
    if not ZBSpikeMain.started then return end
    if key == KEY_ENV then
        ZBSpikeLog.banner("CONTEXT")
        ZBSpikeMain.logContext()
    elseif key == KEY_RUN then
        ZBSpikeMain.runAll()
    elseif key == KEY_REPORT then
        ZBSpikeMain.report()
    elseif key == KEY_P4 then
        ZBSpikeMain.runP4()
    end
end

--- Right-click menu. The discoverable path — no keys to remember, no Fn issues.
function ZBSpikeMain.onFillWorldObjectContextMenu(playerIdx, context, worldobjects, test)
    if test then return true end
    local playerObj = getSpecificPlayer(playerIdx)
    if not playerObj then return end

    local root = context:addOption("ZOMBIE Spike (NV2)", nil, nil)
    local sub = ISContextMenu:getNew(context)
    context:addSubMenu(root, sub)

    sub:addOption("1. Check context (safe, read-only)", playerObj,
                  function() ZBSpikeLog.banner("CONTEXT"); ZBSpikeMain.logContext() end)
    sub:addOption("2. Run all probes", playerObj,
                  function() ZBSpikeMain.runAll() end)
    sub:addOption("3. Print result matrix", playerObj,
                  function() ZBSpikeMain.report() end)
    sub:addOption("P4 only - take item (critical)", playerObj,
                  function() ZBSpikeMain.runP4() end)
end

--- Tick pump: postcondition checks AND the probe sequencer.
function ZBSpikeMain.onTick()
    ZBSpikeProbe.onTick()
    ZBSpikeProbe.pumpSequencer()
end

Events.OnGameStart.Add(ZBSpikeMain.onGameStart)
Events.OnKeyPressed.Add(ZBSpikeMain.onKeyPressed)
Events.OnTick.Add(ZBSpikeMain.onTick)
Events.OnFillWorldObjectContextMenu.Add(ZBSpikeMain.onFillWorldObjectContextMenu)
