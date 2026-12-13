-- ===================================================================
-- ZOMBIE Autorun -- the in-game half of tools/run_session.py
--
-- The supervisor writes Zomboid/Lua/zombie/autorun.txt (key=value lines),
-- launches the client, and reads zombie/autorun_status.txt back. This mod:
--   main menu : joins the server through the game's own connect call
--               (ConnectToServer:connect, exactly what the Join popup calls)
--   in game   : starts the acquisition ledger, writes a heartbeat,
--               respawns as Tom after a death (his exact build), quits to
--               desktop when the session time is up
--
-- SAFETY: without a config whose expires_ms is still in the future this mod
-- does nothing at all, so launching the game by hand never auto-joins.
--
-- It does NOT get past the "click to start" screen after loading: that waits
-- on a raw mouse button (GameLoadingState) and Lua is not running there. The
-- supervisor posts a click to the window for that one screen.
-- ===================================================================

ZBAuto = ZBAuto or {}
ZBAuto.CONFIG         = "zombie/autorun.txt"
ZBAuto.STATUS         = "zombie/autorun_status.txt"
ZBAuto.MENU_SETTLE_MS = 3000     -- let the main menu finish building first
ZBAuto.HEARTBEAT_MS   = 10000
ZBAuto.DEATH_QUIT_MS  = 15000    -- time for the ledger to log the death first

local function now() return getTimestampMs() end

function ZBAuto.readConfig()
    local ok, cfg = pcall(function()
        local r = getFileReader(ZBAuto.CONFIG, false)
        if not r then return nil end
        local c = {}
        local line = r:readLine()
        while line do
            local k, v = string.match(line, "^%s*([%w_]+)%s*=%s*(.-)%s*$")
            if k then c[k] = v end
            line = r:readLine()
        end
        r:close()
        return c
    end)
    if not ok or not cfg then return nil end
    local exp = tonumber(cfg.expires_ms or "")
    if not exp or now() > exp then return nil end         -- stale or absent
    if not cfg.run_id or cfg.run_id == "" then return nil end
    return cfg
end

--- The last status this mod wrote (key=value), or {}.
function ZBAuto.readStatus()
    local ok, st = pcall(function()
        local r = getFileReader(ZBAuto.STATUS, false)
        if not r then return {} end
        local c = {}
        local line = r:readLine()
        while line do
            local k, v = string.match(line, "^%s*([%w_]+)%s*=%s*(.-)%s*$")
            if k then c[k] = v end
            line = r:readLine()
        end
        r:close()
        return c
    end)
    return (ok and st) or {}
end

ZBAuto.REJOIN_GUARD_MS = 600000   -- a join this recent is still in progress

function ZBAuto.status(state, extra)
    ZBAuto.state = state
    local cfg = ZBAuto.cfg
    pcall(function()
        local w = getFileWriter(ZBAuto.STATUS, true, false)
        if not w then return end
        w:write("run_id=" .. ((cfg and cfg.run_id) or "") .. "\n")
        w:write("state=" .. state .. "\n")
        w:write("ms=" .. tostring(now()) .. "\n")
        if extra then w:write(extra .. "\n") end
        w:close()
    end)
    print("ZBAUTO: " .. state .. (extra and (" " .. extra) or ""))
end

-- -------------------------------------------------------------------
-- MAIN MENU: join
-- -------------------------------------------------------------------
ZBAuto.joinTried = false

--- Live: Tom died in the last seconds of a session, so on the next JOIN the
-- server had no living character and vanilla's ConnectToServer:OnConnected
-- showed the spawn-region screen -- and waited there for 10 minutes. Drive
-- the main menu's creation screens with Tom's build, like a respawn.
function ZBAuto.feCreate()
    local ms = MainScreen and MainScreen.instance
    if not ms then return false end
    local spawn = MapSpawnSelect and MapSpawnSelect.instance
    local prof, main = ms.charCreationProfession, ms.charCreationMain
    local function vis(w) return w ~= nil and w.isVisible ~= nil and w:isVisible() end
    if not (vis(spawn) or vis(prof) or vis(main)) then return false end
    local cfg = ZBAuto.cfg or ZBAuto.readConfig()
    if not cfg or cfg.join ~= "1" then return false end
    ZBAuto.cfg = cfg
    local t = now()
    if t < (ZBAuto.feNext or 0) then return true end
    ZBAuto.feNext = t + ZBAuto.RESPAWN_STEP_MS
    ZBAuto.feStarted = ZBAuto.feStarted or t
    if t - ZBAuto.feStarted > ZBAuto.RESPAWN_TIMEOUT_MS then
        if ZBAuto.state ~= "create_failed" then ZBAuto.status("create_failed", "err=timeout") end
        return true
    end
    local ok, err = pcall(ZBAuto.createStep, spawn, prof, main, "creating")
    if (not ok) or err then
        ZBAuto.status("create_error", "err=" .. tostring(err))
        ZBAuto.feStarted = -1e18            -- stop: the supervisor times out and reports it
    end
    return true
end

function ZBAuto.onFETick()
    if ZBAuto.feCreate() then return end
    if ZBAuto.joinTried then return end
    if isIngameState and isIngameState() then return end
    if not (MainScreen and MainScreen.instance and MainScreen.instance.bottomPanel
            and ConnectToServer and ConnectToServer.instance) then return end
    local t = now()
    ZBAuto.menuSeen = ZBAuto.menuSeen or t
    if t - ZBAuto.menuSeen < ZBAuto.MENU_SETTLE_MS then return end
    -- no config yet: look again every CONFIG_POLL_MS. After a server restart
    -- (scenario #8) the supervisor takes the config away while the server is
    -- down and puts it back once it is up, so the rejoin waits for that.
    if t < (ZBAuto.cfgNext or 0) then return end
    ZBAuto.cfgNext = t + ZBAuto.CONFIG_POLL_MS
    local cfg = ZBAuto.readConfig()
    if not cfg or cfg.join ~= "1" then return end
    ZBAuto.joinTried = true                     -- once per boot, success or not
    ZBAuto.cfg = cfg
    -- joinTried does not survive the Lua RELOAD the game does mid-connect
    -- (connect-state "lua-connected"): the menu is seen again and a second
    -- connect killed the login in progress (live, 2 runs: stuck at
    -- "joining" for 10 min). The status FILE survives: one join per run.
    local last = ZBAuto.readStatus()
    if last.run_id == cfg.run_id and last.state == "joining"
            and now() - (tonumber(last.ms or "") or 0) < ZBAuto.REJOIN_GUARD_MS then
        ZBAuto.state = "joining"
        print("ZBAUTO: join already in progress for " .. cfg.run_id .. "; not connecting again")
        return
    end
    ZBAuto.status("joining", "host=" .. tostring(cfg.host) .. ":" .. tostring(cfg.port))
    local ok, err = pcall(function()
        MainScreen.instance.bottomPanel:setVisible(false)
        -- argument order copied from ServerConnectPopup:onOptionMouseDown
        ConnectToServer.instance:connect(MainScreen.instance.bottomPanel, "",
            cfg.user or "", cfg.password or "", cfg.host or "127.0.0.1", "",
            cfg.port or "16261", cfg.server_password or "", false, true, 1)
    end)
    if not ok then ZBAuto.status("join_error", "err=" .. tostring(err)) end
end

ZBAuto.CONFIG_POLL_MS = 2000

-- -------------------------------------------------------------------
-- SERVER LOST (scenario #8): vanilla's ServerDisconnectState clears every
-- event callback, then calls this global and waits for a click on "Exit to
-- main menu". Show it, then take that exit at once (Core.exitToMenu only
-- sets Core.exiting, which the state's update() acts on); the main menu
-- reloads Lua and onFETick joins again once the config is back.
-- -------------------------------------------------------------------
require "ISUI/ISServerDisconnectUI"
if ISServerDisconnectUI_OnServerDisconnectUI ~= ZBAuto.onServerDisconnectUI then
    ZBAuto.vanillaDisconnectUI = ISServerDisconnectUI_OnServerDisconnectUI
end
function ZBAuto.onServerDisconnectUI(reason)
    if ZBAuto.vanillaDisconnectUI then ZBAuto.vanillaDisconnectUI(reason) end
    local cfg = ZBAuto.cfg or ZBAuto.readConfig()
    if not cfg or cfg.join ~= "1" then return end       -- not a supervised run: leave it to the player
    ZBAuto.cfg = cfg
    if ZBAcq and ZBAcq.running then pcall(ZBAcq.stop) end
    ZBAuto.status("disconnected", "reason=" .. tostring(reason))
    pcall(function() getCore():exitToMenu() end)
end
ISServerDisconnectUI_OnServerDisconnectUI = ZBAuto.onServerDisconnectUI

function ZBAuto.onConnectFailed(msg)
    if ZBAuto.cfg then ZBAuto.status("connect_failed", "msg=" .. tostring(msg)) end
end


-- -------------------------------------------------------------------
-- TOM'S BUILD (SCORING_TEMPLATE v3 Parts 4, 6, 8), as 42.22.2 IDs:
--   base:burgerflipper +2 | heartyappetite -4 | weightloss (Fast
--   Metabolism) -2 | gymnast 5 | nightvision (Cat's Eyes) 3  -> 0 points
-- Names are the Java constants (CharacterProfession.X / CharacterTrait.X),
-- the same ones vanilla Lua compares against.
-- -------------------------------------------------------------------
ZBAuto.BUILD = {
    profession = "BURGER_FLIPPER",
    traits     = { "HEARTY_APPETITE", "WEIGHT_LOSS", "GYMNAST", "NIGHT_VISION" },
    forename   = "Tom",
    female     = false,
    region     = "Muldraugh, KY",
}
ZBAuto.RESPAWN_AFTER_MS   = 15000   -- the ledger logs the death within ~2 s
ZBAuto.RESPAWN_STEP_MS    = 1500    -- one screen per step: each builds on show
ZBAuto.RESPAWN_TIMEOUT_MS = 90000
ZBAuto.BUILD_CHECK_MS     = 10000   -- let the server sync the new character first

-- -------------------------------------------------------------------
-- IN GAME: ledger, heartbeat, timed quit, respawn (or quit) after death
-- -------------------------------------------------------------------
function ZBAuto.onGameStart()
    -- a character made at the join gets the same build check as a respawn
    ZBAuto.createdAtJoin = (ZBAuto.readStatus().state == "creating")
    ZBAuto.cfg = ZBAuto.readConfig()
    ZBAuto.started = false
    ZBAuto.quitting = false
    ZBAuto.deadAt = nil
    ZBAuto.deaths = 0
end

function ZBAuto.quit(reason)
    if ZBAuto.quitting then return end
    ZBAuto.quitting = true
    if ZBAcq and ZBAcq.running then pcall(ZBAcq.stop) end   -- writes session_end
    -- a death is counted when the new character is in (above). Dead and not yet
    -- respawned at the quit (panel run 3, 2026-12-13: dead about 112 s in, at
    -- time_up, deaths=0) still counts.
    local p = getPlayer()
    if ZBAuto.deadAt or (p and p:isDead()) then
        ZBAuto.deaths = (ZBAuto.deaths or 0) + 1
        ZBAuto.deadAt = nil
        ZBAuto.deadAtEnd = true
    end
    ZBAuto.status("quitting", "reason=" .. reason .. "\ndeaths=" .. tostring(ZBAuto.deaths or 0)
        .. (ZBAuto.deadAtEnd and "\ndead_at_end=1" or "")
        .. (ZBAuto.buildOk and ("\nbuild_ok=" .. ZBAuto.buildOk) or ""))
    setGameSpeed(1)
    pauseSoundAndMusic()
    setShowPausedMessage(true)
    getCore():quitToDesktop()
end

-- Does the living player have exactly the build? Returns ok, detail.
function ZBAuto.checkBuild(p)
    local B = ZBAuto.BUILD
    local ok, res = pcall(function()
        local missing = {}
        if p:getDescriptor():getCharacterProfession() ~= CharacterProfession[B.profession] then
            table.insert(missing, B.profession)
        end
        for _, name in ipairs(B.traits) do
            if not p:hasTrait(CharacterTrait[name]) then table.insert(missing, name) end
        end
        return missing
    end)
    if not ok then return false, "check_error=" .. tostring(res) end
    if #res > 0 then return false, "missing=" .. table.concat(res, ",") end
    return true, ""
end

-- One step of the vanilla respawn flow, driven through the same methods the
-- buttons call: ISPostDeathUI:onRespawn -> CoopMapSpawnSelect:clickNext ->
-- CharacterCreationProfession (onSelectProf, addTrait, NEXT) ->
-- CharacterCreationMain NEXT -> CoopCharacterCreation:accept
-- Returns an error string, or nil.
function ZBAuto.respawnStep()
    local B = ZBAuto.BUILD
    local cc = CoopCharacterCreation and CoopCharacterCreation.instance
    if not cc then
        local pd = ISPostDeathUI and ISPostDeathUI.instance and ISPostDeathUI.instance[0]
        if pd and not ZBAuto.rsClicked then
            ZBAuto.rsClicked = true
            ZBAuto.status("respawning", "step=respawn")
            pd:onRespawn()
        end
        return nil
    end
    return ZBAuto.createStep(cc.mapSpawnSelect, cc.charCreationProfession, cc.charCreationMain, "respawning")
end

--- One step through the character-creation screens (spawn region ->
-- profession + traits -> looks + name -> accept). The in-game respawn uses
-- the Coop* screens; a JOIN with no living character uses the main menu's
-- own MapSpawnSelect / charCreationProfession / charCreationMain, which
-- have the same methods (the Coop ones derive from them).
function ZBAuto.createStep(spawn, prof, main, label)
    local B = ZBAuto.BUILD
    if spawn and spawn:isVisible() then
        local idx = nil
        for i, it in ipairs(spawn.listbox.items) do
            if it.item and it.item.region and it.item.region.name == B.region then idx = i end
        end
        if not idx then return "no spawn region " .. B.region end
        spawn.listbox.selected = idx
        ZBAuto.status(label, "step=region")
        spawn:clickNext()
        return nil
    end

    if prof and prof:isVisible() then
        if not ZBAuto.rsBuilt then
            local want = CharacterProfession[B.profession]
            local idx = nil
            for i, it in ipairs(prof.listboxProf.items) do
                if it.item:getType() == want then idx = i end
            end
            if not idx then return "no profession " .. B.profession end
            prof.listboxProf.selected = idx
            prof:onSelectProf(prof.listboxProf.items[idx].item)
            for _, name in ipairs(B.traits) do
                local def = CharacterTrait[name]
                    and CharacterTraitDefinition.getCharacterTraitDefinition(CharacterTrait[name])
                if not def then return "no trait " .. name end
                prof:addTrait(def)
            end
            prof:checkXPBoost()
            ZBAuto.rsBuilt = true
            ZBAuto.status(label, "step=build")
            return nil
        end
        local pts = prof:PointToSpend()
        if pts < 0 then return "build costs too much: points " .. tostring(pts) end
        ZBAuto.status(label, "step=build_next\npoints=" .. tostring(pts))
        prof:onOptionMouseDown({ internal = "NEXT" }, 0, 0)
        return nil
    end

    if main and main:isVisible() then
        if not ZBAuto.rsLooks then
            local desc = MainScreen.instance.desc
            if desc:isFemale() ~= B.female and main.genderCombo then
                main.genderCombo.selected = B.female and 1 or 2
                pcall(main.onGenderSelected, main, main.genderCombo)   -- also re-rolls the name
            end
            main.forenameEntry:setText(B.forename)
            ZBAuto.rsLooks = true
            ZBAuto.status(label, "step=looks")
            return nil
        end
        ZBAuto.status(label, "step=accept")
        main:onOptionMouseDown({ internal = "NEXT" }, 0, 0)
        return nil
    end
    return nil
end

function ZBAuto.onTick()
    local cfg = ZBAuto.cfg
    if not cfg or ZBAuto.quitting then return end
    local t = now()
    local p = getPlayer()

    if not ZBAuto.started then
        if not p then return end
        ZBAuto.started = true
        ZBAuto.startMs = t
        local mins = tonumber(cfg.minutes or "") or 0
        ZBAuto.endMs = (mins > 0) and (t + mins * 60000) or nil
        if cfg.ledger == "1" and ZBAcq and not ZBAcq.running then
            pcall(ZBAcq.start)
        end
        ZBAuto.status("in_game", "minutes=" .. tostring(mins))
        ZBAuto.nextBeat = t + ZBAuto.HEARTBEAT_MS
        if ZBAuto.createdAtJoin then
            ZBAuto.buildOk = "pending"
            ZBAuto.buildCheckAt = t + ZBAuto.BUILD_CHECK_MS
        end
        return
    end

    if ZBAuto.endMs and t >= ZBAuto.endMs then ZBAuto.quit("time_up"); return end

    if not ZBAuto.deadAt and p and p:isDead() then ZBAuto.deadAt = t end
    if ZBAuto.deadAt then
        if p and not p:isDead() then                      -- a new character is in
            ZBAuto.deaths = (ZBAuto.deaths or 0) + 1
            ZBAuto.deadAt = nil
            ZBAuto.buildOk = "pending"
            ZBAuto.buildCheckAt = t + ZBAuto.BUILD_CHECK_MS
            ZBAuto.status("in_game", "respawned=" .. tostring(ZBAuto.deaths)
                .. "\ndeaths=" .. tostring(ZBAuto.deaths) .. "\nbuild_ok=pending")
            ZBAuto.nextBeat = t + ZBAuto.HEARTBEAT_MS
            return
        end
        if cfg.respawn ~= "1" then
            if ZBAuto.state ~= "dead" then ZBAuto.status("dead") end
            if t >= ZBAuto.deadAt + ZBAuto.DEATH_QUIT_MS then ZBAuto.quit("died") end
            return
        end
        if t < ZBAuto.deadAt + ZBAuto.RESPAWN_AFTER_MS then
            if ZBAuto.state ~= "dead" then
                ZBAuto.status("dead")
                ZBAuto.rsClicked, ZBAuto.rsBuilt, ZBAuto.rsLooks = false, false, false
                ZBAuto.nextStep = 0
            end
            return
        end
        if t >= ZBAuto.deadAt + ZBAuto.RESPAWN_AFTER_MS + ZBAuto.RESPAWN_TIMEOUT_MS then
            ZBAuto.quit("respawn_failed"); return
        end
        if t >= (ZBAuto.nextStep or 0) then
            ZBAuto.nextStep = t + ZBAuto.RESPAWN_STEP_MS
            local ok, err = pcall(ZBAuto.respawnStep)
            if (not ok) or err then
                ZBAuto.status("respawn_error", "err=" .. tostring(err))
                ZBAuto.quit("respawn_failed")
            end
        end
        return
    end

    -- NO client-side test kill: killing the local player from Lua is never
    -- seen by the server (B42 MP is server-authoritative), the respawned
    -- character does not exist there, and AntiCheatPlayer kicks after 4
    -- "update failed" (live 2026-11-27). Test deaths come from the server:
    -- run_session.py --test-horde spawns zombies with the console command.

    -- the build is checked BUILD_CHECK_MS after a respawn, once the server
    -- has synced the new character, and carried in every heartbeat after
    if ZBAuto.buildCheckAt and t >= ZBAuto.buildCheckAt and p then
        ZBAuto.buildCheckAt = nil
        local ok, detail = ZBAuto.checkBuild(p)
        ZBAuto.buildOk = tostring(ok) .. (detail ~= "" and ("\n" .. detail) or "")
        ZBAuto.nextBeat = 0
    end

    if t >= ZBAuto.nextBeat then
        ZBAuto.nextBeat = t + ZBAuto.HEARTBEAT_MS
        ZBAuto.status("in_game", "elapsed_s=" .. tostring(math.floor((t - ZBAuto.startMs) / 1000))
            .. "\nledger=" .. tostring(ZBAcq ~= nil and ZBAcq.running == true)
            .. "\ndeaths=" .. tostring(ZBAuto.deaths or 0)
            .. (ZBAuto.buildOk and ("\nbuild_ok=" .. ZBAuto.buildOk) or ""))
    end
end

function ZBAuto.onPlayerDeath(player)
    if ZBAuto.cfg and ZBAuto.started and not ZBAuto.deadAt then
        ZBAuto.deadAt = now()
    end
end

Events.OnFETick.Add(ZBAuto.onFETick)
Events.OnConnectFailed.Add(ZBAuto.onConnectFailed)
Events.OnGameStart.Add(ZBAuto.onGameStart)
Events.OnTick.Add(ZBAuto.onTick)
Events.OnPlayerDeath.Add(ZBAuto.onPlayerDeath)
