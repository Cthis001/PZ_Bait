--[[
    ZOMBIE Spike NV3 — chat send/receive

    QUESTION: can Tom talk and listen without the chat UI being focused?

    ALREADY ANSWERED BY BYTECODE, BEFORE THIS RAN.
    Decompiling zombie/Lua/LuaManager$GlobalObject.processSayMessage shows the
    entire method body is:

        if (!msg.isEmpty())
            ChatManager.getInstance().sendMessageToChat(ChatType.say, msg.trim())

    Zero references to ISChat, focus, or the text entry widget. Same for
    processGeneralMessage (ChatType.general) and processShoutMessage (ChatType.shout).
    ISChat.lua:540 is merely ONE caller, not a gatekeeper.

    So this spike is confirmation under real MP conditions, not discovery. What it
    genuinely tests is the part bytecode cannot tell us:
      - does the SERVER accept a mod-originated message (anti-cheat, DoLuaChecksum)?
      - do the rate/length limits bite, and how?
      - can we RECEIVE and parse other players' messages?

    SERVER LIMITS FOUND IN itchy.ini (these are real constraints on Tom's design):
      ChatMessageCharacterLimit = 200
      ChatMessageSlowModeTime   = 3      <-- 3 SECONDS BETWEEN MESSAGES

    SAFETY: manual trigger only. Every probe is one message, sent deliberately.
    Nothing here loops. An unattended chat spammer on a live server would be
    both antisocial and a fast route to being kicked.
]]

ZBChat = ZBChat or {}
ZBChat.LOG = "zombie_spike/nv3_log.txt"
ZBChat.received = {}
ZBChat.sentAt = {}
ZBChat.probeTag = nil

local function stamp()
    local gt = getGameTime()
    return string.format("%d", getTimestampMs())
end

function ZBChat.log(s)
    local line = "[" .. stamp() .. "] " .. s
    print("ZBCHAT " .. line)
    pcall(function()
        local w = getFileWriter(ZBChat.LOG, true, true)
        if w then w:write(line .. "\r\n"); w:close() end
    end)
end

local function say(t)
    local p = getSpecificPlayer(0)
    if p then pcall(function() p:Say(t) end) end
    ZBChat.log(t)
end

-- ===================================================================
-- RECEIVE
-- ===================================================================
--- Events.OnAddMessage(message, tabID) -- ISChat.lua:1176.
--- message is a ChatMessage: getAuthor(), getText(), getTextWithPrefix().
function ZBChat.onAddMessage(message, tabID)
    local ok, err = pcall(function()
        local author = message:getAuthor()
        local text   = message:getText()

        -- Verified present on zombie/chat/ChatMessage (bytecode scan):
        --   isLocal()                -- proximity-limited (say) vs global (general)
        --   isShouldAttractZombies() -- THE gameplay-relevant one: shouting draws them
        --   isServerAuthor()         -- system message, not a player
        -- Tom's planner needs isShouldAttractZombies to weigh talking against noise.
        local isLocal, attracts, srvAuthor = nil, nil, nil
        pcall(function() isLocal   = message:isLocal() end)
        pcall(function() attracts  = message:isShouldAttractZombies() end)
        pcall(function() srvAuthor = message:isServerAuthor() end)

        table.insert(ZBChat.received, {
            author = tostring(author),
            text   = tostring(text),
            tab    = tostring(tabID),
            ms     = getTimestampMs(),
            attracts = attracts,
            isLocal  = isLocal,
        })

        ZBChat.log(string.format(
            "[RECV] tab=%s author=%s local=%s attracts=%s srv=%s text=%q",
            tostring(tabID), tostring(author), tostring(isLocal),
            tostring(attracts), tostring(srvAuthor), tostring(text)))

        -- Echo detection: did OUR OWN message come back through the server?
        -- That is the real proof of a round trip, as opposed to a local-only
        -- insertion into the chat box.
        if ZBChat.probeTag and text and string.find(text, ZBChat.probeTag, 1, true) then
            local sentMs = ZBChat.sentAt[ZBChat.probeTag]
            if sentMs then
                ZBChat.log(string.format(
                    "[ECHO] tag=%s ROUND TRIP CONFIRMED in %d ms -- server accepted and rebroadcast",
                    ZBChat.probeTag, getTimestampMs() - sentMs))
            else
                ZBChat.log("[ECHO] tag=" .. ZBChat.probeTag .. " seen (no send time recorded)")
            end
        end
    end)
    if not ok then ZBChat.log("[RECV][ERROR] " .. tostring(err)) end
end

-- ===================================================================
-- SEND PROBES
-- ===================================================================

--- P1: plain say, chat UI never touched.
function ZBChat.p1_say()
    local tag = "ZB" .. tostring(getTimestampMs() % 100000)
    ZBChat.probeTag = tag
    ZBChat.sentAt[tag] = getTimestampMs()
    ZBChat.log("======== P1 say (no UI focus) ========")
    ZBChat.log("[P1] ISChat.focused=" .. tostring(ISChat and ISChat.focused))
    local ok, err = pcall(function()
        processSayMessage("Tom here. " .. tag)
    end)
    if ok then
        ZBChat.log("[P1] processSayMessage returned cleanly; waiting for echo")
    else
        ZBChat.log("[P1][FAIL] " .. tostring(err))
    end
end

--- P2: does the 200-char limit truncate, reject, or error?
function ZBChat.p2_longMessage()
    ZBChat.log("======== P2 length limit (ChatMessageCharacterLimit=200) ========")
    local tag = "ZBLEN" .. tostring(getTimestampMs() % 10000)
    ZBChat.probeTag = tag
    ZBChat.sentAt[tag] = getTimestampMs()
    local body = tag .. " " .. string.rep("A", 240)
    ZBChat.log("[P2] sending " .. #body .. " chars (limit is 200)")
    local ok, err = pcall(function() processSayMessage(body) end)
    ZBChat.log("[P2] pcall ok=" .. tostring(ok) .. " err=" .. tostring(err))
    ZBChat.log("[P2] check the echo line: truncated at 200, or dropped entirely?")
end

--- P3: slow mode. Three messages as fast as possible.
--- ChatMessageSlowModeTime=3 means the server should swallow 2 of these.
function ZBChat.p3_rateLimit()
    ZBChat.log("======== P3 slow mode (ChatMessageSlowModeTime=3s) ========")
    ZBChat.log("[P3] firing 3 messages back-to-back; expect ~2 to be dropped")
    for i = 1, 3 do
        local tag = "ZBRATE" .. i
        ZBChat.sentAt[tag] = getTimestampMs()
        local ok, err = pcall(function()
            processSayMessage(tag .. " burst " .. i)
        end)
        ZBChat.log(string.format("[P3] send %d pcall_ok=%s err=%s",
            i, tostring(ok), tostring(err)))
    end
    ZBChat.log("[P3] count [RECV] lines with ZBRATE to see how many survived")
end

--- P4: the three chat types. Shout is loud in-world -- it attracts zombies,
--- which is a genuine gameplay consequence Tom's planner must know about.
function ZBChat.p4_channels()
    ZBChat.log("======== P4 channels ========")
    local t = tostring(getTimestampMs() % 10000)
    local probes = {
        { "say",     function() processSayMessage("ZBSAY" .. t) end },
        { "general", function() processGeneralMessage("ZBGEN" .. t) end },
    }
    for _, pr in ipairs(probes) do
        local ok, err = pcall(pr[2])
        ZBChat.log(string.format("[P4] %-8s pcall_ok=%s err=%s",
            pr[1], tostring(ok), tostring(err)))
    end
    ZBChat.log("[P4] shout NOT fired automatically -- it attracts zombies. Use option 5.")
end

--- P5: shout, explicit and separate. Deliberately not bundled into P4.
function ZBChat.p5_shout()
    ZBChat.log("======== P5 shout (ATTRACTS ZOMBIES) ========")
    local tag = "ZBSHOUT" .. tostring(getTimestampMs() % 10000)
    ZBChat.probeTag = tag
    ZBChat.sentAt[tag] = getTimestampMs()
    local ok, err = pcall(function() processShoutMessage(tag) end)
    ZBChat.log("[P5] pcall_ok=" .. tostring(ok) .. " err=" .. tostring(err))
end

--- P6: send from a TIMED ACTION context, i.e. the way Tom will actually do it --
--- from code running on a tick, not from a UI callback. If chat only worked from
--- a menu click this is where it would break.
function ZBChat.p6_fromTick()
    ZBChat.log("======== P6 send from OnTick context ========")
    local tag = "ZBTICK" .. tostring(getTimestampMs() % 10000)
    ZBChat.probeTag = tag
    ZBChat.sentAt[tag] = getTimestampMs()
    ZBChat.pendingTickSend = tag
    ZBChat.tickSendAt = getTimestampMs() + 1500
    ZBChat.log("[P6] queued; will fire from OnTick in ~1.5s with no UI callback on the stack")
end

function ZBChat.onTick()
    if ZBChat.pendingTickSend and getTimestampMs() >= (ZBChat.tickSendAt or 0) then
        local tag = ZBChat.pendingTickSend
        ZBChat.pendingTickSend = nil
        local ok, err = pcall(function()
            processSayMessage(tag .. " sent from OnTick")
        end)
        ZBChat.log("[P6] fired from OnTick pcall_ok=" .. tostring(ok) ..
                   " err=" .. tostring(err))
    end
end

-- ===================================================================
-- REPORT
-- ===================================================================
function ZBChat.report()
    ZBChat.log("======== NV3 REPORT ========")
    ZBChat.log("received messages: " .. #ZBChat.received)
    local rate = 0
    for _, m in ipairs(ZBChat.received) do
        if string.find(m.text or "", "ZBRATE", 1, true) then rate = rate + 1 end
    end
    for i, m in ipairs(ZBChat.received) do
        ZBChat.log(string.format("  %2d tab=%s author=%s len=%d text=%q",
            i, m.tab, m.author, #(m.text or ""), m.text or ""))
    end
    ZBChat.log("ZBRATE messages that survived slow mode: " .. rate .. " of 3")
    ZBChat.log("======== END REPORT ========")
    say("NV3 report written: " .. #ZBChat.received .. " messages received")
end

function ZBChat.runAll()
    ZBChat.log("######## NV3 RUN ALL ########")
    ZBChat.log("isClient=" .. tostring(isClient()) ..
               " isCoopHost=" .. tostring(isCoopHost and isCoopHost() or "n/a"))
    ZBChat.p1_say()
end

-- ===================================================================
-- UI
-- ===================================================================
function ZBChat.onGameStart()
    ZBChat.log("======== ZOMBIE SPIKE NV3 LOADED ========")
    ZBChat.log("processSayMessage type=" .. type(processSayMessage) ..
               " processGeneralMessage=" .. type(processGeneralMessage) ..
               " processShoutMessage=" .. type(processShoutMessage))
end

function ZBChat.onFillMenu(playerIdx, context, worldobjects, test)
    if test then return true end
    local p = getSpecificPlayer(playerIdx); if not p then return end
    local root = context:addOption("ZOMBIE Chat (NV3)", nil, nil)
    local sub = ISContextMenu:getNew(context)
    context:addSubMenu(root, sub)
    sub:addOption("1. say (no UI focus)",        p, ZBChat.p1_say)
    sub:addOption("2. 240-char message",         p, ZBChat.p2_longMessage)
    sub:addOption("3. rate limit: 3 in a row",   p, ZBChat.p3_rateLimit)
    sub:addOption("4. say + general",            p, ZBChat.p4_channels)
    sub:addOption("5. SHOUT (attracts zombies)", p, ZBChat.p5_shout)
    sub:addOption("6. send from OnTick",         p, ZBChat.p6_fromTick)
    sub:addOption("REPORT",                      p, ZBChat.report)
end

Events.OnGameStart.Add(ZBChat.onGameStart)
Events.OnAddMessage.Add(ZBChat.onAddMessage)
Events.OnTick.Add(ZBChat.onTick)
Events.OnFillWorldObjectContextMenu.Add(ZBChat.onFillMenu)
