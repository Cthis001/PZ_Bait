-- ===================================================================
-- ZOMBIE Bridge -- JSON for Kahlua (PZ has no JSON library: zero hits for
-- json.encode / json.decode across media/lua, verified for NV1).
--
-- DECODE is strict on purpose: cmd.json is the only way anything outside the
-- game can make Tom act, so anything ambiguous is an error, never a guess.
--   - duplicate keys, keys starting "__", trailing data -> error
--   - control characters inside strings -> error
--   - nesting deeper than MAX_DEPTH, input over MAX_BYTES -> error
-- Written with byte loops, no anchored string.find(..., init): Kahlua's
-- pattern engine is a reimplementation and "^" with an init offset is the
-- kind of corner it may get wrong.
--
-- Arrays decode to tables with "__n" = length (an empty array and an empty
-- object are otherwise indistinguishable). null decodes to ZBB.Json.NULL.
-- ===================================================================
ZBB = ZBB or {}
ZBB.Json = ZBB.Json or {}
local J = ZBB.Json

J.NULL = J.NULL or setmetatable({}, { __tostring = function() return "null" end })
J.MAX_DEPTH = 8
J.MAX_BYTES = 16384

local byte, sub, char = string.byte, string.sub, string.char

local function fail(msg, i) error("json: " .. msg .. " at byte " .. tostring(i), 0) end

local function skip(s, i)
    local c = byte(s, i)
    while c == 32 or c == 9 or c == 10 or c == 13 do
        i = i + 1
        c = byte(s, i)
    end
    return i
end

local decodeValue

local ESC = { [34] = '"', [92] = "\\", [47] = "/", [98] = "\b", [102] = "\f",
              [110] = "\n", [114] = "\r", [116] = "\t" }

local function decodeString(s, i)          -- s[i] is the opening quote
    i = i + 1
    local parts, np = {}, 0
    local start = i
    while true do
        local c = byte(s, i)
        if c == nil then fail("unterminated string", i) end
        if c == 34 then
            np = np + 1; parts[np] = sub(s, start, i - 1)
            return table.concat(parts), i + 1
        elseif c == 92 then
            np = np + 1; parts[np] = sub(s, start, i - 1)
            local e = byte(s, i + 1)
            if e == 117 then                       -- \uXXXX
                local hex = sub(s, i + 2, i + 5)
                local cp = tonumber(hex, 16)
                if #hex ~= 4 or not cp then fail("bad \\u escape", i) end
                np = np + 1; parts[np] = (cp < 128) and char(cp) or "?"
                i = i + 6
            elseif e and ESC[e] then
                np = np + 1; parts[np] = ESC[e]
                i = i + 2
            else
                fail("bad escape", i)
            end
            start = i
        elseif c < 32 then
            fail("control character in string", i)
        else
            i = i + 1
        end
    end
end

local function isNumChar(c)
    return c and ((c >= 48 and c <= 57) or c == 45 or c == 43 or c == 46 or c == 101 or c == 69)
end

local function decodeNumber(s, i)
    local j = i
    while isNumChar(byte(s, j)) do j = j + 1 end
    local txt = sub(s, i, j - 1)
    local v = tonumber(txt)
    if v == nil or txt == "" then fail("bad number '" .. txt .. "'", i) end
    -- JSON forbids leading "+" and "." ; tonumber accepts them
    local c0 = byte(txt, 1)
    if c0 == 43 or c0 == 46 then fail("bad number '" .. txt .. "'", i) end
    if v ~= v or v == math.huge or v == -math.huge then fail("non-finite number", i) end
    return v, j
end

local function decodeArray(s, i, depth)
    local t, n = {}, 0
    i = skip(s, i + 1)
    if byte(s, i) == 93 then t.__n = 0; return t, i + 1 end
    while true do
        local v
        v, i = decodeValue(s, i, depth)
        n = n + 1; t[n] = v
        i = skip(s, i)
        local c = byte(s, i)
        if c == 44 then i = skip(s, i + 1)
        elseif c == 93 then t.__n = n; return t, i + 1
        else fail("expected , or ]", i) end
    end
end

local function decodeObject(s, i, depth)
    local t = {}
    i = skip(s, i + 1)
    if byte(s, i) == 125 then return t, i + 1 end
    while true do
        if byte(s, i) ~= 34 then fail("expected string key", i) end
        local k
        k, i = decodeString(s, i)
        if sub(k, 1, 2) == "__" then fail("reserved key '" .. k .. "'", i) end
        if t[k] ~= nil then fail("duplicate key '" .. k .. "'", i) end
        i = skip(s, i)
        if byte(s, i) ~= 58 then fail("expected :", i) end
        local v
        v, i = decodeValue(s, skip(s, i + 1), depth)
        t[k] = v
        i = skip(s, i)
        local c = byte(s, i)
        if c == 44 then i = skip(s, i + 1)
        elseif c == 125 then return t, i + 1
        else fail("expected , or }", i) end
    end
end

decodeValue = function(s, i, depth)
    if depth > J.MAX_DEPTH then fail("nesting too deep", i) end
    i = skip(s, i)
    local c = byte(s, i)
    if c == 123 then return decodeObject(s, i, depth + 1)
    elseif c == 91 then return decodeArray(s, i, depth + 1)
    elseif c == 34 then return decodeString(s, i)
    elseif c == 116 and sub(s, i, i + 3) == "true" then return true, i + 4
    elseif c == 102 and sub(s, i, i + 4) == "false" then return false, i + 5
    elseif c == 110 and sub(s, i, i + 3) == "null" then return J.NULL, i + 4
    elseif isNumChar(c) then return decodeNumber(s, i)
    elseif c == nil then fail("unexpected end", i)
    end
    fail("unexpected character", i)
end

--- Decode. Returns value, or nil and a reason. Never raises.
function J.decode(s)
    if type(s) ~= "string" then return nil, "json: not a string" end
    if #s > J.MAX_BYTES then return nil, "json: too large (" .. #s .. " bytes)" end
    local ok, v, i = pcall(decodeValue, s, 1, 0)
    if not ok then return nil, tostring(v) end
    i = skip(s, i)
    if i <= #s then return nil, "json: trailing data at byte " .. i end
    return v
end

function J.isArray(t) return type(t) == "table" and t.__n ~= nil end
function J.isObject(t) return type(t) == "table" and t.__n == nil and t ~= J.NULL end

-- ----------------------------------------------------------------- encode
-- Helpers, not a general encoder: the state builder writes its own document
-- with table.concat for speed (NV1: < 1 ms per build).
function J.q(s)
    s = tostring(s)
    s = string.gsub(s, '[%c"\\]', function(c)
        if c == '"' then return '\\"' end
        if c == "\\" then return "\\\\" end
        if c == "\n" then return "\\n" end
        if c == "\r" then return "\\r" end
        if c == "\t" then return "\\t" end
        return string.format("\\u%04x", byte(c))
    end)
    return '"' .. s .. '"'
end

function J.num(v)
    if v == nil then return "null" end
    if v ~= v or v == math.huge or v == -math.huge then return "null" end
    return string.format("%.2f", v)
end

function J.int(v)
    if v == nil then return "null" end
    return string.format("%d", math.floor(v))
end

function J.bool(v) return v and "true" or "false" end
