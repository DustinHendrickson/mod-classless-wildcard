#!/usr/bin/env python3
"""Load the whole addon under Lua 5.1 against a stubbed WoW API and drive it
with server messages, without a game client.

syntaxcheck.py proves the addon parses and test_statpanel.py proves one pair of
text helpers. This goes further: it runs the file top to bottom the way the
client would, feeds it the same pipe-delimited messages the server sends, and
clicks its buttons, so a nil field or a wrong branch in a message handler
fails here instead of as a red error box in game.

The WoW API is faked with one generic "stub" object: any CapitalCase method
works (Show/Hide/IsShown/SetText/GetText/SetScript/Enable/Disable track their
state, size getters return numbers, everything else returns another stub), and
lowercase fields behave like a plain table so the addon's own bookkeeping on
frames is untouched. Only the API calls whose return values the addon reads
are spelled out.

Covered flows:
  * the Archetypes button and flyout (Classless only, mirrors the NPC's
    "Apply a starter archetype" menu)
  * the first-login wizard: path page, archetype page, sizing, empty slate

Run:  python3 test_addon_flow.py
"""
import io
import os
import re
import sys

try:
    from lupa.lua51 import LuaRuntime
except ImportError:
    sys.exit("needs lupa: python3 -m pip install --user lupa")

HERE = os.path.dirname(os.path.abspath(__file__))
ADDON = os.path.join(HERE, "ClasslessWildcard", "ClasslessWildcard.lua")
PREFIX = "CWCL"
PLAYER = "Tester"

STUBS = r'''
SENT = {}      -- every addon message the addon sent, in order
FRAMES = {}    -- every CreateFrame result, in order

local NUMERIC = {
    GetWidth = true, GetHeight = true, GetLeft = true, GetRight = true, GetTop = true,
    GetBottom = true, GetScale = true, GetEffectiveScale = true, GetStringWidth = true,
    GetStringHeight = true, GetFrameLevel = true, GetID = true, GetValue = true,
    GetAlpha = true, GetNumPoints = true, GetSpacing = true, GetHorizontalScroll = true,
    GetVerticalScroll = true, GetVerticalScrollRange = true,
}

local Stub
local StubMT = {}
StubMT.__index = function(self, k)
    if type(k) ~= "string" or not k:sub(1, 1):match("%u") then
        return nil -- the addon's own fields on frames read as a plain table
    end
    if k == "Show" then return function(s) rawset(s, "__shown", true) end end
    if k == "Hide" then return function(s) rawset(s, "__shown", false) end end
    if k == "IsShown" or k == "IsVisible" then return function(s) return rawget(s, "__shown") end end
    -- as in the client, giving up focus runs the box's focus-lost handler
    if k == "SetFocus" then return function(s) rawset(s, "__focus", true) end end
    if k == "ClearFocus" then return function(s)
        if not rawget(s, "__focus") then return end
        rawset(s, "__focus", false)
        local f = rawget(s, "__scripts").OnEditFocusLost
        if f then f(s) end
    end end
    if k == "SetScript" then return function(s, n, f) rawget(s, "__scripts")[n] = f end end
    if k == "HookScript" then return function(s, n, f)
        local old = rawget(s, "__scripts")[n]
        rawget(s, "__scripts")[n] = old and function(...) old(...); return f(...) end or f
    end end
    if k == "GetScript" then return function(s, n) return rawget(s, "__scripts")[n] end end
    -- as in the client, setting the scroll runs the frame's OnVerticalScroll
    if k == "SetVerticalScroll" then return function(s, v)
        rawset(s, "__vscroll", v)
        local f = rawget(s, "__scripts").OnVerticalScroll
        if f then f(s, v) end
    end end
    if k == "GetVerticalScroll" then return function(s) return rawget(s, "__vscroll") or 0 end end
    if k == "RegisterEvent" then return function(s, e) rawget(s, "__events")[e] = true end end
    if k == "SetText" then return function(s, t) rawset(s, "__text", t) end end
    if k == "GetText" then return function(s) return rawget(s, "__text") end end
    if k == "Enable" then return function(s) rawset(s, "__enabled", true) end end
    if k == "Disable" then return function(s) rawset(s, "__enabled", false) end end
    if k == "IsEnabled" then return function(s) return rawget(s, "__enabled") ~= false and 1 or nil end end
    if k == "Click" then return function(s, ...) local f = rawget(s, "__scripts").OnClick; if f then f(s, ...) end end end
    if k == "GetName" then return function(s) return rawget(s, "__name") end end
    if k == "GetParent" then return function(s) return rawget(s, "__parent") end end
    if k == "SetParent" then return function(s, p) rawset(s, "__parent", p) end end
    if k == "GetObjectType" then return function(s) return rawget(s, "__kind") end end
    if k == "SetHeight" then return function(s, v) rawset(s, "__h", v) end end
    if k == "SetWidth" then return function(s, v) rawset(s, "__w", v) end end
    if k == "SetAlpha" then return function(s, v) rawset(s, "__alpha", v) end end
    if k == "SetScale" then return function(s, v) rawset(s, "__scale", v) end end
    if k == "GetAlpha" then return function(s) return rawget(s, "__alpha") or 1 end end
    if k == "SetFrameLevel" then return function(s, v) rawset(s, "__level", v) end end
    if k == "SetID" then return function(s, v) rawset(s, "__id", v) end end
    if k == "EnableMouse" then return function(s, v) rawset(s, "__mouse", v and true or false) end end
    if k == "GetID" then return function(s) return rawget(s, "__id") or 0 end end
    if k == "SetFrameStrata" then return function(s, v) rawset(s, "__strata", v) end end
    if k == "GetFrameStrata" then return function(s) return rawget(s, "__strata") or "MEDIUM" end end
    if k == "SetToplevel" then return function(s, v) rawset(s, "__toplevel", v and true or false) end end
    if k == "GetFrameLevel" then return function(s) return rawget(s, "__level") or 0 end end
    if k == "SetTexCoord" then return function(s, ...) rawset(s, "__coord", {...}) end end
    if k == "SetPoint" then return function(s, ...) rawset(s, "__point", {...}) end end
    if k == "SetChecked" then return function(s, v) rawset(s, "__checked", v and true or false) end end
    if k == "SetAttribute" then return function(s, n, v) local a = rawget(s, "__attributes") or {} a[n] = v rawset(s, "__attributes", a) end end
    if k == "GetAttribute" then return function(s, n) local a = rawget(s, "__attributes") return a and a[n] end end
    if k == "GetChecked" then return function(s) return rawget(s, "__checked") and 1 or nil end end
    if k == "ClearAllPoints" then return function(s) rawset(s, "__point", nil) end end
    if k == "SetTexture" then return function(s, ...) rawset(s, "__tex", {...}) return true end end
    if k == "SetVertexColor" or k == "SetStatusBarColor" then return function(s, r, g, b) rawset(s, "__rgb", {r, g, b}) end end
    if k == "SetValue" then return function(s, v) rawset(s, "__value", v) end end
    if k == "SetShadowColor" or k == "SetShadowOffset" then return function() end end
    if k == "GetFont" then return function() return "Fonts\\FRIZQT__.TTF", 12, "" end end
    if k == "GetCenter" then return function() return 0, 0 end end
    if k == "GetPoint" then return function() return "CENTER", nil, "CENTER", 0, 0 end end
    -- these take a NAME and set the global, which is how Blizzard's own code
    -- finds "<tab>Flash"; the generic fallback below dropped it
    if k == "CreateTexture" or k == "CreateFontString" then
        -- the draw layer is kept, so a test can check what draws over what
        return function(s, name, layer, ...)
            local o = Stub(k, name, s)
            rawset(o, "__layer", layer)
            return o
        end
    end
    if NUMERIC[k] then
        return function(s)
            if k == "GetHeight" then return rawget(s, "__h") or 0 end
            if k == "GetWidth" then return rawget(s, "__w") or 0 end
            return 0
        end
    end
    return function(s, ...) return Stub(k, nil, s) end
end
StubMT.__call = function(self, ...) return Stub("called") end

function Stub(kind, name, parent)
    local o = { __kind = kind or "Frame", __shown = true, __scripts = {}, __events = {},
                __text = "", __name = name, __parent = parent }
    setmetatable(o, StubMT)
    if type(name) == "string" then rawset(_G, name, o) end
    return o
end

function CreateFrame(kind, name, parent, template)
    local f = Stub(kind, name, parent)
    rawset(f, "__template", template)
    FRAMES[#FRAMES + 1] = f
    return f
end

-- any other CapitalCase global (UIParent, GameTooltip, Minimap, SpellBookFrame,
-- saved variables ...) springs into being as a stub on first touch
setmetatable(_G, { __index = function(t, k)
    -- the client does NOT define these until something creates them, and an
    -- addon checking `if _G["SpellBookSkillLineTab9"] then` has to see nil
    if type(k) == "string" and k:match("^SpellBookSkillLineTab%d") then
        return nil
    end
    if type(k) == "string" and k:sub(1, 1):match("%u") then
        local v = Stub(k)
        rawset(t, k, v)
        return v
    end
    return nil
end })

-- WoW's Lua aliases
tinsert, tremove = table.insert, table.remove
UISpecialFrames = {}
format, strlower, strupper, strlen, strsub, strfind, strmatch, gsub, strrep =
    string.format, string.lower, string.upper, string.len, string.sub, string.find, string.match, string.gsub, string.rep
floor, ceil, abs, max, min = math.floor, math.ceil, math.abs, math.max, math.min
function wipe(t) for k in pairs(t) do t[k] = nil end return t end
function strtrim(s) return (s:gsub("^%s+", ""):gsub("%s+$", "")) end
function strjoin(d, ...) return table.concat({ ... }, d) end
function strsplit(delim, s)
    local out, from = {}, 1
    local a, b = string.find(s, delim, from, true)
    while a do
        out[#out + 1] = string.sub(s, from, a - 1)
        from = b + 1
        a, b = string.find(s, delim, from, true)
    end
    out[#out + 1] = string.sub(s, from)
    return unpack(out)
end

-- API calls whose return values the addon reads
function SendAddonMessage(prefix, msg, channel, target) SENT[#SENT + 1] = msg end
function GetNumRaidMembers() return 0 end
function GetNumPartyMembers() return 0 end
function UnitName() return "''' + PLAYER + r'''" end
function UnitLevel() return 80 end
function UnitStat() return 10, 10, 0, 0 end
function UnitPower(unit, kind) if kind and POWER and POWER[kind] then return POWER[kind] end return 100 end
function UnitPowerMax() return 100 end
function UnitPowerType() return 0, "MANA" end
function UnitClass() return "Paladin", "PALADIN", 2 end
NOW = 100
function GetTime() return NOW end
function GetSpellInfo(id) return "Spell " .. tostring(id), "Rank 1", "Interface\\Icons\\INV_Misc_QuestionMark", 0, false, 0, 0, 0, 0 end
function GetCoinTextureString(c) return tostring(c) .. "c" end
function GetBindingKey() return nil end
function GetBindingAction() return "" end
function GetCurrentBindingSet() return 1 end
function SetBinding() return true end
function SaveBindings() end
function IsShiftKeyDown() return nil end
function InCombatLockdown() return false end
function GetCursorPosition() return 0, 0 end
function GetScreenWidth() return 1024 end
function GetScreenHeight() return 768 end
function MicroButtonTooltipText(a) return tostring(a) end
-- The real thing, both call shapes: a post-hook that runs after the original
-- and cannot change what it returned. It was a no-op here, which meant every
-- hook the addon installs was untested -- including the one that repairs the
-- character sheet, which has no other way to run.
function hooksecurefunc(a, b, c)
    local tbl, name, fn
    if type(a) == "string" then tbl, name, fn = _G, a, b else tbl, name, fn = a, b, c end
    local orig = rawget(tbl, name)
    if type(orig) ~= "function" or type(fn) ~= "function" then return end
    rawset(tbl, name, function(...)
        local out = { orig(...) }
        fn(...)
        return unpack(out)
    end)
end
-- The action bar: Blizzard's own ActionButton_UpdateUsable, line for line from
-- FrameXML ActionButton.lua (3.3.5a), so the addon's hook on it installs and
-- runs. ACTIONS[slot] = book slot of the spell on it; USABLE[slot] = what the
-- client's own copy says, { isUsable, notEnoughMana }.
ACTIONS, USABLE, POWER = {}, {}, {}
function GetActionInfo(action)
    if ACTIONS[action] then return "spell", ACTIONS[action] end
    return nil
end
function IsUsableAction(action)
    local u = USABLE[action]
    if u == nil then return 1, nil end
    return u[1], u[2]
end
-- Units the target and focus frames show: UNITS[unit] = { guid, class }.
UNITS = {}
function UnitGUID(u) return UNITS[u] and UNITS[u].guid end
function UnitClassification(u) return UNITS[u] and UNITS[u].class or "normal" end
function UnitCanAttack(a, u) return UNITS[u] and UNITS[u].hostile and 1 or nil end
function UnitPlayerControlled(u) return UNITS[u] and UNITS[u].player and 1 or nil end
function UnitCreatureType(u) return UNITS[u] and UNITS[u].ctype or "Beast" end
-- The target frame's border: Blizzard's TargetFrame_CheckClassification, line
-- for line from FrameXML TargetFrame.lua (3.3.5a), so the addon's hook on it
-- installs and runs.
for _, n in ipairs({ "TargetFrame", "FocusFrame" }) do
    local f = Stub("Frame", n)
    f.unit = n == "TargetFrame" and "target" or "focus"
    f.showClassification = true
    f.borderTexture = Stub("Texture")
    f.threatIndicator = Stub("Texture")
end
function TargetFrame_CheckClassification (self, forceNormalTexture)
	local texture;
	local classification = UnitClassification(self.unit);
	if ( classification == "worldboss" or classification == "elite" ) then
		texture = "Interface\\TargetingFrame\\UI-TargetingFrame-Elite";
	elseif ( classification == "rareelite" ) then
		texture = "Interface\\TargetingFrame\\UI-TargetingFrame-Rare-Elite";
	elseif ( classification == "rare" ) then
		texture = "Interface\\TargetingFrame\\UI-TargetingFrame-Rare";
	end
	if ( texture and not forceNormalTexture) then
		self.borderTexture:SetTexture(texture);
		self.haveElite = true;
		if ( self.threatIndicator ) then
			self.threatIndicator:SetTexCoord(0, 0.9453125, 0.181640625, 0.400390625);
			self.threatIndicator:SetWidth(242);
			self.threatIndicator:SetHeight(112);
			self.threatIndicator:SetPoint("TOPLEFT", self, "TOPLEFT", -22, 9);
		end
	else
		self.borderTexture:SetTexture("Interface\\TargetingFrame\\UI-TargetingFrame");
		self.haveElite = nil;
		if ( self.threatIndicator ) then
			self.threatIndicator:SetTexCoord(0, 0.9453125, 0, 0.181640625);
			self.threatIndicator:SetWidth(242);
			self.threatIndicator:SetHeight(93);
			self.threatIndicator:SetPoint("TOPLEFT", self, "TOPLEFT", -24, 0);
		end
	end
end
function ActionButton_UpdateUsable(self)
    local name = self:GetName()
    local icon = _G[name.."Icon"]
    local normalTexture = _G[name.."NormalTexture"]
    local isUsable, notEnoughMana = IsUsableAction(self.action)
    if ( isUsable ) then
        icon:SetVertexColor(1.0, 1.0, 1.0)
        normalTexture:SetVertexColor(1.0, 1.0, 1.0)
    elseif ( notEnoughMana ) then
        icon:SetVertexColor(0.5, 0.5, 1.0)
        normalTexture:SetVertexColor(0.5, 0.5, 1.0)
    else
        icon:SetVertexColor(0.4, 0.4, 0.4)
        normalTexture:SetVertexColor(1.0, 1.0, 1.0)
    end
end
SOUNDS = {}
function PlaySound(name) table.insert(SOUNDS, name) end
function PlaySoundFile(path) table.insert(SOUNDS, path) end
function StaticPopup_Show(which, a1) LAST_POPUP = which; LAST_POPUP_ARG = a1; LAST_POPUP_FRAME = {}; return LAST_POPUP_FRAME end
function GetItemInfo() return nil end
function GetItemCount() return 0 end
function GetComboPoints() return 0 end
function UnitHealth() return 100 end
function UnitHealthMax() return 100 end
function UnitIsDeadOrGhost() return nil end
function GetNumShapeshiftForms() return 0 end
function IsAddOnLoaded() return nil end
MAX_SKILLLINE_TABS = 8
-- the spellbook, as the game reports it: twelve skill lines, the twelfth with
-- fifteen spells so the addon's page has to turn
BOOKTYPE_SPELL = "spell"
SPELLBOOK_PAGENUMBERS = { 1, 1, 1, 1, 1, 1, 1, 1 }
NUM_TABS = 12
function GetNumSpellTabs() return NUM_TABS end
function GetSpellTabInfo(i)
    if i < 1 or i > NUM_TABS then return nil end
    return "Line " .. i, "Interface\\Icons\\Tab" .. i, (i - 1) * 20, (i == 12) and 15 or 4
end
function GetSpellName(slot, book) return "Spell" .. tostring(slot), "Rank " .. tostring(slot % 3 + 1) end
-- slot 226 has no texture: the stock book draws an empty square there, and the
-- addon must leave that square alone rather than cover it
function GetSpellTexture(slot) if slot == 226 then return "" end return "Interface\\Icons\\Spell" .. tostring(slot) end
function GetCVarBool(name) return true end
function GetKnownSlotFromHighestRankSlot(slot) return slot end
-- Blizzard's own two, because the overlay calls them rather than working the
-- same sums out again. Copied from Interface\FrameXML\SpellBookFrame.lua.
SPELLS_PER_PAGE = 12
function SpellBook_GetTabInfo(line)
    local name, texture, offset, num, hiOffset, hiNum = GetSpellTabInfo(line)
    if not GetCVarBool("ShowAllSpellRanks") then
        offset, num = hiOffset or offset, hiNum or num
    end
    return name, texture, offset, num
end
function SpellBook_GetSpellID(id)
    local line = SpellBookFrame.selectedSkillLine or 1
    local _, _, offset = SpellBook_GetTabInfo(line)
    local page = (SPELLBOOK_PAGENUMBERS and SPELLBOOK_PAGENUMBERS[line]) or 1
    local slot = id + (offset or 0) + SPELLS_PER_PAGE * (page - 1)
    if not GetCVarBool("ShowAllSpellRanks") then
        return GetKnownSlotFromHighestRankSlot(slot), slot
    end
    return slot, slot
end
-- Interface\FrameXML\SpellBookFrame.xml gives every spell button a NAME and
-- an ID, and they are not the same number. The names run down the left column
-- and then the right; the IDs run in spell order. They agree only on 1 and 12,
-- and SpellButton_OnEnter/_OnClick pass the ID, never the name's number.
SPELL_BUTTON_ID = { 1, 7, 2, 8, 3, 9, 4, 10, 5, 11, 6, 12 }
for i = 1, 12 do
    local b = Stub("Button", "SpellButton" .. i)
    b:SetID(SPELL_BUTTON_ID[i])
    _G["SpellButton" .. i] = b
end

-- Interface\FrameXML\PaperDollFrame.lua, the three branches that ask
-- UnitHasMana("player") and go quiet when it says no.
MANA_PER_INTELLECT = 15
ARMOR_PER_AGILITY = 2
BLOCK_PER_STRENGTH = 0.5
DEFAULT_STAT4_TOOLTIP = "Increases your mana pool by %d and your spell critical strike chance by %.2f%%."
MANA_REGEN_FROM_SPIRIT = "Grants %d mana every 5 sec."
MANA_REGEN_TOOLTIP = "Mana regen %d, %d while casting."
MANA_REGEN = "Mana Regen"
NOT_APPLICABLE = "N/A"
HIGHLIGHT_FONT_COLOR_CODE = "|cffffffff"
FONT_COLOR_CODE_CLOSE = "|r"
HAS_MANA = false
function UnitHasMana(unit) return HAS_MANA end
function UnitStat(unit, index) return 98, 98, 0, 0 end
function GetSpellCritChanceFromIntellect(unit) return 3.92 end
function GetUnitManaRegenRateFromSpirit(unit) return 20.0 end
function GetManaRegen() return 40.0, 12.0 end
function GetDodgeChance() return 12.3456 end
PET_HAPPY = false   -- not nil: assigning nil leaves the _G metatable to
                    -- auto-stub a table on the next read, and a table is true
function GetPetHappiness() if PET_HAPPY then return PET_HAPPY end return nil end
function UnitExists(unit) return unit ~= "pet" or PET_HAPPY ~= false end
function UnitRangedAttackPower() return 1000, 0, 0 end
PET_BONUS_TOOLTIP_RANGED_ATTACK_POWER = "Increases your pet's attack power by %d."
PET_BONUS_TOOLTIP_SPELLDAMAGE = "Increases your pet's spell damage by %d."
function PaperDollFrame_SetRangedAttackPower(statFrame)
    statFrame.tooltip = "Ranged Attack Power"
    statFrame.tooltip2 = "Increases ranged damage."
end
function PaperDollFrame_UpdateStats() end
-- a GameTooltip that remembers what was drawn into it
TIP = {}
GameTooltip = Stub("GameTooltip", "GameTooltip")
function GameTooltip:SetOwner(owner) TIP = {}; TIP.owner = owner end
function GameTooltip:GetOwner() return TIP.owner end
function GameTooltip:SetText(t) TIP[table.getn(TIP) + 1] = tostring(t) end
function GameTooltip:AddLine(t) TIP[table.getn(TIP) + 1] = tostring(t) end
function GameTooltip:AddDoubleLine(a, b) TIP[table.getn(TIP) + 1] = tostring(a) .. " " .. tostring(b) end
function GameTooltip:Show() TIP.shown = true end
function GameTooltip:Hide() TIP.shown = false end
function GameTooltip:IsOwned(o) return TIP.owner == o and TIP.shown == true end
function TipText() return table.concat(TIP, " | ") end
-- A spell link drawn the way the client draws it, line by line into
-- GameTooltipTextLeftN / TextRightN, from SPELL_TIPS[id]. A REAL function, so
-- the addon's hooksecurefunc on it installs: on a stub it found nothing to hook
-- and the tooltip corrections never ran here at all.
SPELL_TIPS = {}
HYPERLINKS = 0
for i = 1, 8 do
    Stub("FontString", "GameTooltipTextLeft" .. i)
    Stub("FontString", "GameTooltipTextRight" .. i)
end
function GameTooltip:SetHyperlink(link)
    -- as in the client: the link a shown tooltip already holds toggles it off
    if TIP.shown and TIP.link == link then TIP.shown = false; return end
    TIP.link = link
    HYPERLINKS = HYPERLINKS + 1
    local cleared = rawget(GameTooltip, "__scripts").OnTooltipCleared
    if cleared then cleared(GameTooltip) end
    local lines = SPELL_TIPS[tonumber(tostring(link):match("^spell:(%d+)")) or 0] or {}
    for i = 1, 8 do
        local l = lines[i] or {}
        _G["GameTooltipTextLeft" .. i]:SetText(l[1] or "")
        _G["GameTooltipTextRight" .. i]:SetText(l[2] or "")
    end
    TIP.shown = true
end
function GameTooltip:IsShown() return TIP.shown == true end
-- Auras on a unit, each { name, count, spellId }, and the buff tooltip drawn
-- the way the client does: the row's own name and text, which the addon may
-- then replace. UnitAura returns the 3.3.5 shape, spellId eleventh.
UNIT_AURAS = {}
function UnitAura(unit, i, filter)
    local a = (UNIT_AURAS[unit] or {})[i]
    if not a then return nil end
    return a[1], "", "icon", a[2], nil, 0, 0, "player", nil, nil, a[3]
end
function GameTooltip:ClearLines() TIP = {} end
function GameTooltip:SetUnitAura(unit, i, filter)
    TIP = {}
    local a = (UNIT_AURAS[unit] or {})[i]
    if a then TIP[1] = a[1]; TIP[2] = "the row's own text" end
    TIP.shown = true
end
function GameTooltip:SetUnitBuff(unit, i, filter) GameTooltip:SetUnitAura(unit, i, filter) end
SPELL_RECAST_TIME_SEC = "%.3g sec cooldown"
SPELL_RECAST_TIME_MIN = "%.3g min cooldown"
SPELL_CAST_TIME_SEC = "%.3g sec cast"
SPELL_CAST_TIME_MIN = "%.3g min cast"
SPELL_RANGE = "%s yd range"
RAGE = "Rage"
MANA = "Mana"

for i = 1, 6 do CreateFrame("Frame", "PlayerStatFrameLeft" .. i) end

function PaperDollStatTooltip(self)
    if not self.tooltip then return end
    GameTooltip:SetOwner(self, "ANCHOR_RIGHT")
    GameTooltip:SetText(self.tooltip)
    if self.tooltip2 then GameTooltip:AddLine(self.tooltip2) end
    GameTooltip:Show()
end

function PaperDollFrame_SetAttackPower(statFrame)
    statFrame.tooltip = "Attack Power"
    statFrame.tooltip2 = "Increases damage."
end

function UpdatePaperdollStats(prefix, index)
    if index == "PLAYERSTAT_BASE_STATS" then
        for i = 1, 5 do PaperDollFrame_SetStat(_G[prefix .. i], i) end
    else
        PaperDollFrame_SetAttackPower(_G[prefix .. 3])
    end
end

function PaperDollFrame_SetStat(statFrame, statIndex)
    statFrame.tooltip = "Stat " .. statIndex
    if statIndex == 4 then
        if UnitHasMana("player") then
            statFrame.tooltip2 = format(DEFAULT_STAT4_TOOLTIP, 1190, 3.92)
        else
            statFrame.tooltip2 = nil
        end
    elseif statIndex == 5 then
        statFrame.tooltip2 = "Health regen line."
        if UnitHasMana("player") then
            statFrame.tooltip2 = statFrame.tooltip2 .. "\n" .. format(MANA_REGEN_FROM_SPIRIT, 100)
        end
    end
end
function PaperDollFrame_SetManaRegen(statFrame)
    local text = _G[statFrame:GetName() .. "StatText"]
    if not UnitHasMana("player") then
        if text then text:SetText(NOT_APPLICABLE) end
        statFrame.tooltip = nil
        statFrame.tooltip2 = nil
        return
    end
    text:SetText(200)
end

PICKED = {}
function PickupSpell(slot, book) PICKED[#PICKED + 1] = slot end
'''

# A current-server state packet: mode, AE, TE, pity, chance, scrolls, level,
# deadline, rebirth on, rebirth cost, rerolls, universal resources, scroll
# cost, scroll buy allowed, free-reroll level.
def state(mode, ae=12, te=3, level=20, rerolls=0, scroll_buy=0, free_reroll=10):
    return "S|%d|%d|%d|0|10|0|%d|5|1|50|%d|1|5000|%d|%d" % (
        mode, ae, te, level, rerolls, scroll_buy, free_reroll)


class Harness:
    def __init__(self):
        self.rt = LuaRuntime(unpack_returned_tuples=True)
        self.rt.execute(STUBS)
        self.rt.execute(io.open(ADDON, encoding="utf-8").read())
        self.g = self.rt.globals()
        self.CW = self.g.ClasslessWildcard_API
        self.events = None
        for f in list(self.g.FRAMES.values()):
            if f["__events"]["CHAT_MSG_ADDON"] and f["__scripts"]["OnEvent"]:
                self.events = f
        assert self.events, "no frame listens for CHAT_MSG_ADDON"
        self.failures = 0

    def recv(self, msg):
        """Deliver one server message exactly as the client would."""
        self.events["__scripts"]["OnEvent"](self.events, "CHAT_MSG_ADDON", PREFIX, msg, "WHISPER", PLAYER)

    def click(self, button):
        button["__scripts"]["OnClick"](button)

    def sent(self):
        return [str(m) for m in self.g.SENT.values()]

    def clear_sent(self):
        self.rt.execute("SENT = {}")

    def check(self, cond, label):
        print("    %s %s" % ("ok  " if cond else "FAIL", label))
        if not cond:
            self.failures += 1


def test_archetypes(h):
    print("--- Archetypes button and flyout")
    CW, g = h.CW, h.g
    btn, fly, wizard = CW.archBtn, CW.archFly, g.ClasslessWildcardWizard
    h.check(btn["__shown"] is False and fly["__shown"] is False, "hidden before any state arrives")

    h.recv(state(0))
    h.check(btn["__shown"] is True, "Classless: Archetypes button shown")
    h.check(CW.buyScrollBtn["__shown"] is False, "Classless: Buy Scroll hidden (shares the slot)")

    h.clear_sent()
    h.click(btn)
    h.check("ARCH" in h.sent(), "click asks the server for the list (ARCH)")
    h.check(fly["__shown"] is True, "flyout opens")
    h.check(str(fly.intro["__text"]) == "Loading...", "flyout says Loading... until the reply")

    h.recv("AR|1|Blade Dancer|Fast melee striker: rogue strikes backed by warrior mobility.|26|71|0")
    h.recv("AR|2|Battle Mage|Armored caster: fireballs up close, sword in hand.|26|71|1")
    h.recv("ARE|")
    rows = fly.rows
    h.check(rows[1]["__shown"] is True and rows[2]["__shown"] is True and rows[3]["__shown"] is False,
            "two rows shown, the rest hidden")
    name1 = str(rows[1].name["__text"])
    h.check("Blade Dancer" in name1 and "26 abilities, 71 talent ranks" in str(rows[1].counts["__text"]),
            "row shows the name, and the counts on their own line: %r" % str(rows[1].counts["__text"]))
    h.check(rows[1]["__h"] == 58 and rows[2]["__h"] == 58, "rows are sized from their text (%s)" % rows[1]["__h"])
    h.check("Following" in str(rows[2].name["__text"]) and str(rows[2].apply["__text"]) == "Stop",
            "the followed archetype is tagged and offers Stop")
    h.check(str(rows[1].apply["__text"]) == "Follow", "an unfollowed archetype offers Follow")
    h.clear_sent()
    h.click(rows[2].apply)
    h.check("ARCHAPPLY 0" in h.sent(), "Stop sends ARCHAPPLY 0")
    h.click(btn)
    h.check(str(rows[2].desc["__text"]).startswith("Armored caster"), "row shows the description")
    h.check(fly["__w"] == 950 and fly["__h"] == 600, "flyout is the panel's size, whatever the list (%sx%s)" % (fly["__w"], fly["__h"]))
    h.check(str(fly.intro["__text"]) == str(fly.INTRO), "intro text restored once the list arrives")
    h.check(wizard["__shown"] is False, "wizard stays closed (reply went to the flyout)")

    # Build: the archetype's build order in its own window, levels from the server
    h.clear_sent()
    h.click(rows[1].view)
    plan = CW.archPlan
    h.check(plan["__shown"] is True and "ARCHPLAN 1" in h.sent() and str(plan["title"]["__text"]) == "Blade Dancer",
            "Build opens the window titled for the archetype and asks for its plan: %r" % h.sent())
    h.check(plan["loading"]["__shown"] is True, "it says Loading until the plan arrives")
    h.recv("APA|1|1752:0:1;772:1:4;")
    h.recv("APA|1|133:3:0;")
    h.recv("APT|1|12294:2:3:3:10;")
    h.recv("APA|2|999:0:1;")   # another archetype's reply is ignored
    h.recv("APE|1")
    prow = plan["rows"]
    texts = [(str(prow[i]["level"]["__text"]), str(prow[i]["rank"]["__text"]), prow[i]["spellId"]) for i in (1, 2, 3, 4)]
    h.check(plan["loading"]["__shown"] is False and texts[0] == ("Lv 1", "", 1752) and texts[1][0] == "Lv 4"
            and texts[2][0].endswith("+|r") and texts[3] == ("Lv 10", "|cffaaaaaa3/3|r", 12294) and prow[5] is None,
            "abilities then talents, in order, with their levels and the talent's ranks: %r" % texts)
    hdr = [str(x["text"]["__text"]) for x in plan["headers"].values()]
    h.check(hdr[0].startswith("Abilities") and "3" in hdr[0] and hdr[1].startswith("Talents") and "3 ranks" in hdr[1],
            "each section is headed with its count: %r" % hdr)
    prow[1]["__scripts"]["OnEnter"](prow[1])
    h.check(h.rt.eval("HYPERLINKS") > 0, "hovering a row shows the spell's own tooltip")
    prow[1]["__scripts"]["OnLeave"](prow[1])
    h.check(plan["follow"]["__shown"] is True and str(plan["follow"]["__text"]) == "Follow",
            "opened from the panel it offers Follow")
    h.click(plan["done"])
    h.check(plan["__shown"] is False, "Close closes it")
    h.click(rows[2].view)
    h.check(str(plan["follow"]["__text"]) == "Stop", "for the followed archetype it offers Stop")
    plan["__shown"] = False

    h.clear_sent()
    h.click(rows[1].apply)
    h.check(g.LAST_POPUP == "CW_CLASSLESS_ARCHETYPE" and h.sent() == [],
            "Follow asks first and sends nothing yet: %r %r" % (g.LAST_POPUP, h.sent()))
    g.StaticPopupDialogs["CW_CLASSLESS_ARCHETYPE"]["OnAccept"](g.LAST_POPUP_FRAME)
    h.check("ARCHAPPLY 1" in h.sent(), "Follow sends ARCHAPPLY with the archetype id")
    h.check(fly["__shown"] is False, "flyout closes after Apply")
    h.check(str(CW.tab) == "HERO", "panel switches to the Hero tab to show the purchase")

    h.recv("OK|ARCH")
    h.recv(state(0, ae=2))
    h.check(CW.state.ae == 2, "OK + state refresh land without error")

    # a fresh list replaces the old one
    h.click(btn)
    h.recv("AR|3|Ranger of the Light|Hybrid archer-paladin.|25|71|0")
    h.recv("ARE|")
    h.check(rows[1]["__shown"] is True and rows[2]["__shown"] is False, "a new reply replaces the cached list")
    h.check("Ranger" in str(rows[1].name["__text"]), "row 1 is the new archetype")
    h.check(fly.list.scroll["__h"] == 58 and fly.list.child["__h"] == 58, "one row: the list is one row tall, nothing to scroll")

    # the shipped realm sends eighteen: rows are made on demand and the list
    # scrolls instead of growing the flyout past the panel
    for i in range(1, 19):
        h.recv("AR|%d|Build %d|Description %d.|24|71|0" % (i, i, i))
    h.recv("ARE|")
    h.check(rows[18] is not None and rows[18]["__shown"] is True and rows[19] is None,
            "eighteen rows exist and show, no nineteenth")
    h.check("Build 18" in str(rows[18].name["__text"]), "row 18 is the last archetype")
    h.check(fly.list.child["__h"] == 18 * 62 - 4, "scroll child holds all eighteen (%s)" % fly.list.child["__h"])
    h.check(fly.list.scroll["__h"] == 600 - 88 - 24, "visible list fills the page under the header (%s)" % fly.list.scroll["__h"])
    h.check(fly["__h"] == 600, "and the flyout stays the panel's size (%s)" % fly["__h"])
    h.clear_sent()
    h.click(rows[13].apply)
    g.StaticPopupDialogs["CW_CLASSLESS_ARCHETYPE"]["OnAccept"](g.LAST_POPUP_FRAME)
    h.check("ARCHAPPLY 13" in h.sent(), "a row past the old six still applies its own id")
    h.click(btn)

    # empty realm
    h.recv("ARE|")
    h.check(rows[1]["__shown"] is False, "a reply with no rows clears the list")
    h.check("No archetypes" in str(fly.intro["__text"]), "empty list says so instead of Loading...")
    h.check(fly["__h"] == 600 and fly.list.scroll["__h"] == 46, "empty: one row of list, the flyout unchanged (%s)" % fly.list.scroll["__h"])

    # the other flyouts close it and it closes them
    h.click(CW.helpBtn)
    h.check(fly["__shown"] is False and CW.helpFly["__shown"] is True, "Help closes the flyout")
    h.click(btn)
    h.check(fly["__shown"] is True and CW.helpFly["__shown"] is False, "Archetypes closes Help")
    g.ClasslessWildcardStats["__shown"] = True
    h.click(btn)  # toggles closed
    h.check(fly["__shown"] is False, "clicking again closes the flyout")

    # Wildcard and undecided hide everything
    h.click(btn)
    h.recv(state(1, rerolls=6, scroll_buy=1))
    h.check(btn["__shown"] is False and fly["__shown"] is False, "Wildcard: button and flyout hidden")
    h.check(CW.buyScrollBtn["__shown"] is True, "Wildcard: Buy Scroll takes the slot")
    h.recv(state(255))
    h.check(btn["__shown"] is False, "no path yet: button hidden")
    h.recv(state(0))
    h.check(btn["__shown"] is True, "back on Classless: button returns")


def intro_step(h, dt):
    """Advance the clock and run the intro's frame handler once."""
    f = h.CW.intro.f
    h.rt.execute("NOW = NOW + %r" % dt)
    f["__scripts"]["OnUpdate"](f, dt)


SUBLEVEL_RE = re.compile(
    r':CreateTexture\(\s*[^,()]+,\s*"[A-Z]+"\s*,\s*[^,()]+,\s*-?\d+\s*\)'   # a fourth argument
    r'|:SetDrawLayer\(\s*"[A-Z]+"\s*,')                                      # a second argument


def sublevel_lines(text):
    return [n for n, line in enumerate(text.split("\n"), 1)
            if SUBLEVEL_RE.search(line) and not line.lstrip().startswith("--")]


def test_draw_layers(h):
    """3.3.5 has no draw sublevels: CreateTexture never reads a fourth argument
    and SetDrawLayer reads only the layer (Wow.exe, 2026-10-13). A sublevel
    asked for is silently dropped, and two regions on one layer then draw in
    no fixed order. That is how the panel's opaque backing covered its art."""
    print("--- draw layers: nothing relies on a sublevel the client ignores")
    src = io.open(ADDON, encoding="utf-8").read()
    hits = sublevel_lines(src)
    h.check(not hits, "no CreateTexture or SetDrawLayer asks for a sublevel (lines %s)" % hits)
    # the rule is live: it catches both shapes, and not a plain call
    h.check(sublevel_lines('x = f:CreateTexture(nil, "BACKGROUND", nil, -8)\n'
                           'y:SetDrawLayer("ARTWORK", 2)\n'
                           'z = f:CreateTexture(nil, "BORDER")') == [1, 2],
            "the rule flags a fourth argument and a two-argument SetDrawLayer, nothing else")
    # The panel's art is the only thing on its BACKGROUND, under the
    # backdrop's border on BORDER. Nothing may sit under it: the file itself
    # is opaque, so there is no backing texture to fight it for the layer.
    panel_regions = re.findall(r'\nframe\.(\w+) = frame:CreateTexture\(nil, "(\w+)"', src)
    h.check(panel_regions == [("art", "BACKGROUND")],
            "the panel draws one texture, its art, on BACKGROUND (%s)" % panel_regions)
    try:
        from PIL import Image
        alpha = Image.open(os.path.join(HERE, "ClasslessWildcard", "panel_bg.tga")).convert("RGBA").getchannel("A")
        lo = alpha.getextrema()[0]
        h.check(lo == 255, "panel_bg.tga is opaque everywhere, so it needs no backing (lowest alpha %s)" % lo)
    except ImportError:
        h.check(False, "Pillow is needed to read panel_bg.tga: python3 -m pip install --user pillow")

    # the reveal's shadow frame goes where the reveal goes, one level under it
    reveal = h.CW.revealFrame
    under = reveal.under
    reveal["__scripts"]["OnShow"](reveal)
    h.check(under["__shown"] is True and under["__level"] < reveal["__level"],
            "the reveal's shadow frame shows with it, beneath it (%s < %s)" % (under["__level"], reveal["__level"]))
    reveal["__scripts"]["OnHide"](reveal)
    h.check(under["__shown"] is False, "and hides with it")


def test_intro(h):
    """A brand-new Hero sees the intro once, after the race cinematic, and
    the path wizard follows it. Narration first, then the crest lands and
    the title, rule, line and question come up."""
    print("--- intro: a staged sequence, once, before the wizard")
    CW, g = h.CW, h.g
    I, wizard, frame = CW.intro, CW.wizard, g.ClasslessWildcardFrame
    f, T = I.f, I.T
    frame["__shown"] = False
    wizard["__shown"] = False
    h.rt.execute("ClasslessWildcardCharDB = {}")

    def at(t):
        """Step the clock to t seconds into the sequence, frame by frame."""
        now = float(g.NOW) - float(I.t0)
        while now < t - 1e-9:
            dt = min(0.05, t - now)
            intro_step(h, dt)
            now += dt

    # the state packet lands while the race cinematic is still playing
    h.rt.execute('CinematicFrame = CreateFrame("Frame"); CinematicFrame:Show()')
    h.recv(state(255, level=1))
    h.check(f["__shown"] is not True and wizard["__shown"] is False and I.pending is True,
            "during the cinematic nothing shows; the intro is pending")
    h.rt.execute("CinematicFrame:Hide()")
    h.events["__scripts"]["OnEvent"](h.events, "CINEMATIC_STOP")
    h.check(f["__shown"] is True and str(I.phase) == "in", "the cinematic ending starts the intro")
    h.check(I.dim["__alpha"] == 0 and I.crest["__alpha"] == 0 and I.bars[1]["__h"] == 1,
            "it starts clear: no dark, no bars, no crest")

    # a click in the first instant is ignored: it is the click that opened the world
    f["__scripts"]["OnMouseDown"](f)
    h.check(str(I.phase) == "in" and I.landed is None, "an instant click does nothing")

    B = [I.BEATS[k] for k in (1, 2, 3)]
    at(T.DIM + 0.1)
    h.check(I.dim["__alpha"] > 0.7 and I.bars[1]["__h"] == I.BAR and I.bars[2]["__h"] == I.BAR,
            "the world darkens and the letterbox closes in (%s of %s)" % (I.bars[1]["__h"], I.BAR))
    h.check(I.beats[1]["__alpha"] == 0, "a beat of quiet before the first line (%s)" % I.beats[1]["__alpha"])
    at(B[0].t0 + 1.2)
    h.check(I.beats[1]["__alpha"] == 1 and I.beats[2]["__alpha"] == 0, "the first line of narration is up, alone")
    h.check(str(I.hint["__text"]) == "Click to skip" and I.hint["__alpha"] > 0, "the bar offers a skip")
    at(B[1].t0 + 1.2)
    h.check(I.beats[1]["__alpha"] == 0 and I.beats[2]["__alpha"] == 1, "then the second, the first gone")
    at(B[2].t0 + 1.2)
    h.check(I.beats[3]["__alpha"] == 1 and "bound to none" in str(I.beats[3]["__text"]), "then the third")
    h.check(I.crest["__alpha"] == 0 and I.title["__alpha"] == 0, "no crest and no title during the narration")

    at(T.CREST + 0.2)
    h.check(I.crest["__alpha"] > 0 and I.crest["__w"] > I.CREST and I.landed is None,
            "the crest falls in, still large (%s)" % I.crest["__w"])
    at(T.LAND + 0.05)
    h.check(I.landed is not None and I.crest["__w"] == I.CREST, "it lands at its size")
    h.check(I.flash["__alpha"] > 0.3, "with a flash (%s)" % I.flash["__alpha"])
    pt = I.stage["__point"]
    h.check(pt[4] != 0 or pt[5] != 0, "and a kick of the stage (%s, %s)" % (pt[4], pt[5]))
    at(T.TITLE + 0.5)
    pt = I.stage["__point"]
    h.check(pt[4] == 0 and pt[5] == 0, "the kick settles")
    h.check(I.rays["__alpha"] > 0 and any(e["__alpha"] > 0 for e in I.embers.values()),
            "the starburst is up and embers are rising")
    h.check(I.title["__alpha"] == 1 and I.titleFrame["__scale"] == 1, "the title has punched in and settled")
    at(T.SHINE + 0.4)
    h.check(I.shine["__alpha"] > 0, "the shine is crossing the title")
    at(max(T.SHINE + 0.85, T.RULE + 0.65))
    h.check(I.shine["__alpha"] == 0, "and has passed")
    h.check(I.rule["__alpha"] == 1 and I.rule["__w"] == I.RULE_W, "the rule has unrolled to full width")
    at(T.SUB + 0.7)
    h.check(I.sub["__alpha"] == 1, "the line under it is up")
    at(max(T.QUESTION + 0.9, T.HINT + 0.1))
    h.check(I.question["__alpha"] == 1, "and the question that leads to the choice")
    h.check(str(I.hint["__text"]) == "Click to begin" and I.hint["__alpha"] > 0, "the bar now says begin")
    h.check(wizard["__shown"] is False, "the wizard has not opened yet")

    # a click now ends it: fade out, then the wizard
    f["__scripts"]["OnMouseDown"](f)
    h.check(str(I.phase) == "out", "a click starts the fade out")
    intro_step(h, 0.3)
    h.check(f["__shown"] is True and f["__alpha"] < 1, "mid-fade it is still up and dimming (%s)" % f["__alpha"])
    intro_step(h, 0.6)
    h.check(f["__shown"] is False and wizard["__shown"] is True, "when the fade ends the wizard opens")
    h.check(h.g.ClasslessWildcardCharDB.introSeen is True, "and the character is marked as having seen it")

    # next login: straight to the wizard
    wizard["__shown"] = False
    h.recv(state(255, level=1))
    h.check(f["__shown"] is False and wizard["__shown"] is True, "a Hero who has seen it goes straight to the wizard")

    # a click during the narration skips to the crest, and the landing still plays
    wizard["__shown"] = False
    I.Play(True)
    h.check(f["__shown"] is True, "/cw intro replays it")
    at(B[0].t0 + 1.2)
    f["__scripts"]["OnMouseDown"](f)
    h.check(str(I.phase) == "in", "a click in the narration does not end it")
    intro_step(h, 0.05)
    h.check(I.beats[1]["__alpha"] == 0, "the narration is gone")
    at(T.LAND + 0.1)
    h.check(I.landed is not None, "the crest falls and lands straight away")

    # Escape ends it at any point, and a replay never opens the wizard
    f["__scripts"]["OnKeyDown"](f, "ESCAPE")
    intro_step(h, 1.0)
    h.check(f["__shown"] is False and wizard["__shown"] is False, "Escape ends a replay without the wizard")

    # left alone it ends by itself
    I.Play(True)
    at(T.AUTO + 0.1)
    h.check(str(I.phase) == "out", "it ends on its own after the timeline")
    intro_step(h, 1.0)
    h.check(f["__shown"] is False, "and is gone")


def test_wizard(h):
    print("--- first-login wizard: path page, then archetype page")
    CW, g = h.CW, h.g
    wizard, frame, rows = CW.wizard, g.ClasslessWildcardFrame, CW.wizArchRows
    frame["__shown"] = False
    h.rt.execute("ClasslessWildcardCharDB = {}")
    h.recv(state(255, level=1))
    h.check(CW.intro.f["__shown"] is True and wizard["__shown"] is False, "no path chosen at level 1: the intro plays first")
    CW.intro.Finish()
    intro_step(h, 1.0)
    h.check(wizard["__shown"] is True, "then the wizard opens")
    h.check(wizard["__w"] == 560 and str(CW.wizTitle["__text"]) == "Choose Your Path, Hero", "page 1: path choice, 560 wide")
    h.check(CW.wizCards[1]["__shown"] is True and CW.wizCards[2]["__shown"] is True, "both path cards are up")
    # the die lives in the lower half of a 128x256 micro-button texture; the
    # whole canvas squeezed into a square drew it squashed in a corner
    die = list(CW.wizCards[2].icon["__coord"].values())
    h.check([round(v, 4) for v in die] == [round(18 / 128, 4), round(112 / 128, 4), round(125 / 256, 4), round(222 / 256, 4)],
            "the Wildcard icon is cropped to the die: %s" % [round(v, 3) for v in die])
    CW.wizCards[2].icon["__coord"] = None
    wizard["__scripts"]["OnShow"](wizard)
    h.check(CW.wizCards[2].icon["__coord"] is not None, "and the crop is put back when the art is reloaded")
    h.check("Choose before level" in str(CW.wizDeadline["__text"]) and "keeps the path" in str(CW.wizDeadline["__text"]),
            "the deadline line quotes the window: %s" % CW.wizDeadline["__text"])

    h.clear_sent()
    h.click(CW.wizClassless)
    h.check("MODE 0" in h.sent() and "ARCH" in h.sent(), "Classless sends MODE 0 and asks for the archetypes")
    h.recv("AR|1|Blade Dancer|Fast melee striker: rogue strikes backed by warrior mobility.|26|71|0")
    h.recv("AR|2|Battle Mage|Armored caster: fireballs up close, sword in hand.|26|71|0")
    h.recv("ARE|")
    h.check(str(CW.wizTitle["__text"]) == "Pick a Starter Archetype", "page 2: archetype title")
    h.check(rows[1]["__shown"] is True and rows[2]["__shown"] is True and rows[3]["__shown"] is False, "two rows shown, the rest hidden")
    h.check(":" in str(rows[1].desc["__text"]), "description keeps its colon: %r" % str(rows[1].desc["__text"]))
    h.check(wizard["__w"] == 560 and wizard["__h"] == 72 + (2 * 62 - 4) + 52, "wizard resized to fit (%sx%s)" % (wizard["__w"], wizard["__h"]))
    h.check(CW.wizCards[1]["__shown"] is False and CW.wizLater["__shown"] is False and CW.wizArchSkip["__shown"] is True,
            "path cards hidden, empty-slate button shown")
    h.check(CW.archFly["__shown"] is False, "panel flyout stays closed")

    h.clear_sent()
    h.click(rows[1].apply)
    h.check("ARCHAPPLY 1" in h.sent(), "Choose sends ARCHAPPLY with the id")
    h.check(wizard["__shown"] is False and frame["__shown"] is True and str(CW.tab) == "HERO", "wizard closes, panel opens on Hero")

    CW.ShowPathChoice()
    h.check(wizard["__w"] == 560 and wizard["__h"] == 440 and str(CW.wizTitle["__text"]) == "Choose Your Path, Hero",
            "page 1 again restores size and title")
    h.check(rows[1]["__shown"] is False and CW.wizArchSkip["__shown"] is False and CW.wizCards[1]["__shown"] is True,
            "page 1 again hides rows and shows the path cards")
    h.check(CW.wizArchList.scroll["__shown"] is False, "page 1 again hides the list")

    # eighteen archetypes: the wizard stops growing at the list cap and scrolls
    for i in range(1, 19):
        h.recv("AR|%d|Build %d|Description %d.|24|71|0" % (i, i, i))
    h.recv("ARE|")
    h.check(rows[18]["__shown"] is True and CW.wizArchList.scroll["__shown"] is True, "eighteen rows shown in the list")
    h.check(CW.wizArchList.scroll["__h"] == 440 and wizard["__h"] == 72 + 440 + 52,
            "wizard sized to the capped list (%s)" % wizard["__h"])
    h.clear_sent()
    h.click(rows[13].apply)
    h.check("ARCHAPPLY 13" in h.sent() and wizard["__shown"] is False, "choosing row 13 applies id 13 and closes the wizard")
    CW.ShowPathChoice()

    h.recv("ARE|")  # a realm with no archetypes
    h.check("No archetypes" in str(CW.wizText["__text"]) and wizard["__h"] == 72 + 46 + 52, "empty list says so and keeps one row of height (%s)" % wizard["__h"])
    frame["__shown"] = False
    h.click(CW.wizArchSkip)
    h.check(wizard["__shown"] is False and frame["__shown"] is True and str(CW.tab) == "ABIL", "empty slate closes the wizard and opens the browser")


def test_browser(h):
    print("--- browser sort and filter buttons, panel art refresh")
    CW, g = h.CW, h.g
    frame = g.ClasslessWildcardFrame
    h.recv(state(0))
    h.clear_sent()
    CW.SetTab("ABIL")
    h.check("ABIL 1 0 0 0 1" in h.sent(),
            "default request: class 1, page 0, level ascending, all types, this level only")
    h.clear_sent()
    for _ in range(4):
        h.click(CW.abilSortBtn)
    h.check(str(CW.abilSortBtn["__text"]) == "By type" and "ABIL 1 0 4 0 1" in h.sent(),
            "four clicks reach By type and re-request page 0 (%s)" % str(CW.abilSortBtn["__text"]))
    h.clear_sent()
    h.click(CW.abilTypeBtn)
    h.check(str(CW.abilTypeBtn["__text"]) == "Melee" and "ABIL 1 0 4 2 1" in h.sent(), "type filter Melee sends type 2")
    h.recv("AB|1|0|1|100:0:1:0:0:4:1;72:0:2:0:0:12:1;")
    sub = str(CW.abilEntries[1].sub["__text"])
    h.check("Melee" in sub and "1 Ability Essence" in sub, "rows carry the type while filtering: %r" % sub)
    h.click(CW.abilSortBtn)
    h.check(str(CW.abilSortBtn["__text"]) == "Level 1-80", "the sort cycles back to level ascending")
    g.ClasslessWildcardDB.abilType = 1
    CW.LoadBrowseChoices()
    h.check(CW.abilType == 1 and str(CW.abilTypeBtn["__text"]) == "All", "saved choices reload with a valid value")

    h.recv("TB|161:1;")
    h.clear_sent()
    h.recv("TBE|")
    h.check("TAL 161 0 0 1" in h.sent(), "tabs arriving request the tree in tier order")
    h.clear_sent()
    for _ in range(4):
        h.click(CW.talSortBtn)
    h.check(str(CW.talSortBtn["__text"]) == "By type" and "TAL 161 0 4 1" in h.sent(), "talent sort cycles to By type")
    h.recv("TL|161|0|1|1234:12294:0:0:1:6:1;1235:12295:0:0:3:0:0;")
    subs = [str(CW.talEntries[i].sub["__text"]) for i in (1, 2)]
    h.check("Active" in subs[0] and "Passive" in subs[1], "talent rows are tagged Active / Passive: %r" % subs)

    # ---- the Hero page: forged spells belong to no class, so they get their own
    h.clear_sent()
    hero = None
    for i in range(1, 20):
        b = CW.classButtons[i]
        if b is None:
            break
        if int(b.classId) == 12:
            hero = b
    h.check(hero is not None, "the class strip carries a twelfth button for the Hero line")
    if hero is not None:
        # a realm with Forged.Enable off must not show a button opening nothing
        h.recv("CFG|1|1|1|0")
        h.check(hero["__shown"] is False,
                "with forged spells off the server, the Hero button is hidden")
        h.recv("CFG|1|1|1|1")
        h.check(hero["__shown"] is True, "and shown once the server says it runs them")
        before = CW.tabIndex
        h.click(hero)
        h.check(any(str(m).startswith("ABIL 12 ") for m in h.sent()),
                "clicking it asks the server for class 12, the Hero page (%s)" % h.sent())
        h.check(CW.tabIndex == before,
                "and leaves the Talents pane alone, because Hero has no tree")
    h.click(CW.classButtons[1])

    # ---- the level filter: what this character can take, and it leads
    h.clear_sent()
    h.check(str(CW.abilScopeBtn["__text"]) == "My level"
            and str(CW.talScopeBtn["__text"]) == "My level",
            "both browsers open on My level")
    h.click(CW.abilScopeBtn)
    h.check(str(CW.abilScopeBtn["__text"]) == "Any level" and "ABIL 1 0 0 0 0" in h.sent(),
            "cycling it asks for the whole library instead (%s)" % h.sent())
    h.clear_sent()
    h.click(CW.talScopeBtn)
    h.check(str(CW.talScopeBtn["__text"]) == "Any level" and "TAL 161 0 4 0" in h.sent(),
            "the talents pane carries its own copy of the filter (%s)" % h.sent())
    g.ClasslessWildcardDB.abilScope = 99
    g.ClasslessWildcardDB.talScope = 99
    CW.LoadBrowseChoices()
    h.check(CW.abilScope == 1 and CW.talScope == 1
            and str(CW.abilScopeBtn["__text"]) == "My level",
            "a saved value that is not a real choice falls back to My level")

    h.clear_sent()
    frame["__shown"] = True
    h.recv(state(0, level=21))
    h.check(any(str(m).startswith("ABIL ") for m in h.sent())
            and any(str(m).startswith("TAL ") for m in h.sent()),
            "a level-up re-asks for both lists, since rows just opened (%s)" % h.sent())

    # ---- an empty pane explains itself rather than looking broken
    h.recv("AB|1|0|1|")
    h.check(CW.abilEmpty["__shown"] is True and "Any level" in str(CW.abilEmpty["__text"]),
            "a level filter that empties the list names the way out: %r"
            % str(CW.abilEmpty["__text"]))
    h.click(CW.abilScopeBtn)
    h.recv("AB|1|0|1|")
    h.check(CW.abilEmpty["__shown"] is True and "filter" in str(CW.abilEmpty["__text"]),
            "with the filter off it just says nothing matched: %r" % str(CW.abilEmpty["__text"]))
    h.recv("AB|1|0|1|100:0:1:0:0:4:1;")
    h.check(CW.abilEmpty["__shown"] is False, "and the note goes the moment there is a row")

    # The baked panel art is a texture region, not the backdrop's bgFile, and
    # opening the panel re-reads it (nil first, so the client cannot treat the
    # second call as a no-op on a dropped handle).
    frame["art"]["__tex"] = None
    frame["__scripts"]["OnShow"](frame)
    h.recv(state(0))
    art = frame["art"]["__tex"]
    h.check(art and "panel_bg" in str(art[1]), "opening the panel re-reads the baked art: %r" % (art and str(art[1])))
    h.check(not frame["__scripts"]["OnUpdate"], "and when the file resolves nothing is left polling")
    h.check("bgFile" not in CW.PANEL_BACKDROP, "the backdrop carries only the border")
    # When the file does NOT resolve (the client is still purging after the
    # intro cinematic) the refresh must try again by itself, and stop once it
    # loads. Make this one texture refuse the file, then let it through. (The
    # flag lives on the texture: a CapitalCase global read after being set nil
    # comes back as a phantom frame from the _G stub.)
    h.rt.execute("""
        local art = ClasslessWildcardFrame.art
        rawset(art, "__refuse", true)
        rawset(art, "SetTexture", function(s, ...)
            rawset(s, "__tex", {...})
            if rawget(s, "__refuse") and (...) == ClasslessWildcard_API.PANEL_ART then return nil end
            return true
        end)
    """)
    CW.RefreshPanelArt()
    tick = frame["__scripts"]["OnUpdate"]
    h.check(callable(tick), "a load that failed queues a retry")
    tick(frame, 0.3)
    h.check(callable(frame["__scripts"]["OnUpdate"]) and frame["artRetries"] == 2,
            "the retry ran and, still refused, queued another: retries=%r" % frame["artRetries"])
    h.rt.execute("rawset(ClasslessWildcardFrame.art, \"__refuse\", nil)")
    frame["__scripts"]["OnUpdate"](frame, 0.3)
    h.check(not frame["__scripts"]["OnUpdate"] and frame["artRetries"] is None
            and "panel_bg" in str(frame["art"]["__tex"][1]),
            "once the file resolves the art is set and polling stops")
    h.rt.execute("rawset(ClasslessWildcardFrame.art, \"SetTexture\", nil)")

    # Every stat says everything it is doing, from the server's own rates.
    # Three of the five used to say nothing at all and Intellect reported only
    # its spell power.
    h.recv("ST|10|4|1|0|0|0|0|0|1|1|1|1|0.5|2|0|1|0.0192|0.006|0.473|0.31")

    def eff(i, v):
        return [str(x) for x in CW.StatEffects(i, v).values()]

    # Player::GetShieldBlockValue is (Strength x 0.5 - 10) floored at zero, so
    # 20 Strength buys no block value at all and 151 buys 65, not 75
    h.check(eff(1, 20) == ["+40 melee attack power", "+0 block value"],
            "Strength: attack power, and block value with the core's flat -10 (%s)"
            % eff(1, 20))
    h.check(eff(1, 151)[1] == "+65 block value",
            "which is the number the core would give (%s)" % eff(1, 151)[1])
    # armour is core behaviour, not the module's, but the character sheet reads
    # these lines now and dropping it would have lost something true
    h.check(eff(2, 20) == ["+20 melee attack power", "+40 ranged attack power",
                           "+0.38% critical strike", "+40 armor", "dodge (12.35% total)"],
            "Agility: chassis AND module attack power, plus crit, armour and dodge (%s)"
            % eff(2, 20))
    h.check("armor" not in " ".join([str(x) for x in CW.StatEffects(2, 20, True).values()]),
            "and the short form the stat row uses leaves it out, having no room (%s)"
            % [str(x) for x in CW.StatEffects(2, 20, True).values()])
    h.check(eff(3, 20) == ["+20 health"], "Stamina: the first 20 points are 1 health each")
    h.check(eff(3, 30) == ["+120 health"], "and every point past that is 10 (%s)" % eff(3, 30))
    h.check(eff(4, 30) == ["+170 mana", "+10 spell power", "+0.18% spell critical strike"],
            "Intellect: mana, spell power AND spell crit, not spell power alone (%s)" % eff(4, 30))
    h.check(eff(5, 20) == ["+9.5 mana per 5 sec", "+6.2 health per 5 sec"],
            "Spirit: both regeneration rates (%s)" % eff(5, 20))
    h.check(len(eff(1, 0)) == 2 and eff(3, 0) == ["+0 health"],
            "and a stat at zero still answers, rather than going blank")

    # Each stat says how much of it the Rebirth bonus gives (fields 24-28)
    h.recv("ST|10|4|1|0|0|0|0|0|1|1|1|1|0.5|2|0|1|0.0192|0.006|0.473|0.31|44.8|0|2|0|3|2|1")
    CW.RenderStats()
    labels = [str(CW.statRows[i]["label"]["__text"]) for i in range(1, 6)]
    h.check("+2 Rebirth" in labels[0] and "Rebirth" not in labels[1] and "+3 Rebirth" in labels[2]
            and "+1 Rebirth" in labels[4],
            "each stat shows its Rebirth share, and none where there is none: %r" % labels)
    h.recv("ST|10|4|1|0|0|0|0|0|1|1|1|1|0.5|2|0|1|0.0192|0.006|0.473|0.31")
    CW.RenderStats()
    h.check("Rebirth" not in str(CW.statRows[1]["label"]["__text"]),
            "and nothing from a server that does not send it")

    # the universal layer off (an exempt character) drops only what it added
    h.recv("ST|10|4|1|0|0|0|0|0|1|0|1|1|0.5|2|0|1|0.0192|0.006|0.473|0.31")
    h.check(eff(2, 20) == ["+20 ranged attack power", "+0.38% critical strike",
                           "+40 armor", "dodge (12.35% total)"],
            "exempt: the chassis ranged AP and crit remain, the module's melee AP goes (%s)"
            % eff(2, 20))
    h.check(eff(4, 30) == ["+170 mana", "+0.18% spell critical strike"],
            "and Intellect keeps its mana and crit but loses the spell power (%s)" % eff(4, 30))


def test_level_rule(h):
    print("--- RespectLevelRequirements: the server decides, the tags follow the realm")
    CW = h.CW
    # a level 20 Hero looking at a level 55 ability and a tier-10 (level 55) talent
    h.recv(state(0, level=20))
    CW.SetTab("ABIL")
    row = "AB|6|0|1|45477:1:2:0:0:55:2;"
    tal = "TL|398|0|1|1234:49143:0:0:1:9:1;"

    h.recv(row)
    w = CW.abilEntries[1]
    h.check("ff4444Lv 55" in str(w.sub["__text"]) and str(w.tipLine) == "Requires level 55",
            "with the rule on, a level 55 ability is red and says so: %r / %r"
            % (str(w.sub["__text"]), str(w.tipLine)))
    h.clear_sent()
    h.click(w)
    h.check("BUY 45477" in h.sent(),
            "the click still goes to the server, which answers why it refuses (%s)" % h.sent())

    # the realm switches the rule off: field 33 of CFG
    cfg = "CFG|2|0|1|1|5|3|2|12|1|2|3|4|6|9|3|12|4|15|5|30|100|20|150|60|400|4|20|70|0|30|100"
    h.recv(cfg + "|0")
    h.recv(row)
    w = CW.abilEntries[1]
    h.check("aaaaaaLv 55" in str(w.sub["__text"]) and str(w.tipLine) == "Click to learn",
            "with the rule off it is grey and offered: %r / %r" % (str(w.sub["__text"]), str(w.tipLine)))
    h.clear_sent()
    h.click(w)
    h.check("BUY 45477" in h.sent(), "and the click buys it (%s)" % h.sent())
    h.recv(tal)
    t = CW.talEntries[1]
    h.check("aaaaaaLv 55" in str(t.sub["__text"]) and str(t.tipLine) == "Click to learn a rank",
            "a talent row past the Hero's tier is grey and offered too: %r / %r"
            % (str(t.sub["__text"]), str(t.tipLine)))

    # an older server sends no field 33, and the rule stays as it was
    h.recv(cfg + "|1")
    h.recv(cfg)
    h.recv(tal)
    t = CW.talEntries[1]
    h.check("ff4444Lv 55" in str(t.sub["__text"]) and str(t.tipLine) == "Requires level 55",
            "back on, and a CFG without the field leaves it on: %r / %r"
            % (str(t.sub["__text"]), str(t.tipLine)))


def test_low_rank_tooltips(h):
    print("--- Death Knight low ranks: a line's tooltip is the rank the Hero would be taught")
    CW = h.CW
    # Icy Touch: stock rank 1 at 55, low ranks at 10, 15, 20, 25, stock ranks 45477 and 49896
    h.recv("LR|45477@55:958256@10,958257@15,958258@20,958259@25/45477,49896;")
    h.check(CW.ShownSpell(45477) == 45477, "nothing changes until the table is complete (LRE)")
    h.check(CW.RankText(45477, "Rank 1") == "Rank 1", "and no rank is renumbered before it either")
    h.recv("LRE|")

    # the stock ranks are numbered after the four low ones, in tooltips too
    h.check(CW.RankText(45477, "Rank 1") == "Rank 5" and CW.RankText(49896, "Rank 2") == "Rank 6",
            "the stock ranks read Rank 5 and 6 (%s, %s)" % (CW.RankText(45477, "Rank 1"),
                                                         CW.RankText(49896, "Rank 2")))
    h.check(CW.RankText(133, "Rank 1") == "Rank 1", "another line's ranks are left alone")
    h.rt.execute(
        "FakeTipTextRight1 = { t = 'Rank 1', GetText = function(s) return s.t end,"
        " SetText = function(s, v) s.t = v end }\n"
        "FakeTip = { GetName = function() return 'FakeTip' end,"
        " GetSpell = function() return 'Icy Touch', 'Rank 1', 45477 end }")
    CW.RelabelTooltipRank(h.g.FakeTip)
    h.check(str(h.rt.eval("FakeTipTextRight1.t")) == "Rank 5",
            "a spell tooltip's rank line is renumbered (%s)" % h.rt.eval("FakeTipTextRight1.t"))
    # and the spellbook's rank line, as SpellButton_UpdateButton left it
    h.rt.execute(
        "FakeSpellButtonSubSpellName = { t = 'Rank 2', GetText = function(s) return s.t end,"
        " SetText = function(s, v) s.t = v end }\n"
        "FakeSpellButton = { GetName = function() return 'FakeSpellButton' end, GetID = function() return 3 end }\n"
        "SAVED_LINK, SAVED_BOOKID = GetSpellLink, rawget(_G, 'SpellBook_GetSpellID')\n"
        "SpellBook_GetSpellID = function(id) return id + 10 end\n"
        "GetSpellLink = function(slot) return slot == 13 and '|cff71d5ff|Hspell:49896|h[Icy Touch]|h|r' end\n"
        "SpellBookFrame.bookType = 'spell'")
    CW.RelabelSpellButton(h.g.FakeSpellButton)
    h.check(str(h.rt.eval("FakeSpellButtonSubSpellName.t")) == "Rank 6",
            "the spellbook's rank line is renumbered (%s)" % h.rt.eval("FakeSpellButtonSubSpellName.t"))
    h.rt.execute("GetSpellLink, SpellBook_GetSpellID = SAVED_LINK, SAVED_BOOKID")
    for level, want in ((5, 958256), (20, 958258), (24, 958258), (54, 958259), (55, 45477), (70, 45477)):
        h.recv(state(0, level=level))
        h.check(CW.ShownSpell(45477) == want, "level %d shows %d (%s)" % (level, want, CW.ShownSpell(45477)))
    h.check(CW.ShownSpell(133) == 133, "a line without low ranks shows its own rank 1")

    h.recv(state(0, level=20))
    CW.SetTab("ABIL")
    h.recv("AB|6|0|1|45477:1:2:0:0:10:2;")
    w = CW.abilEntries[1]
    w["__scripts"]["OnEnter"](w)
    h.check(str(h.rt.eval("TIP.link")) == "spell:958258",
            "hovering the browser row draws the level-20 rank (%s)" % h.rt.eval("TIP.link"))
    h.clear_sent()
    h.click(w)
    h.check("BUY 45477" in h.sent(), "and buying still names the line by its stock rank 1 (%s)" % h.sent())
    # a realm with DeathKnight.EarlyLevels off sends an empty table, and
    # nothing is shown or numbered differently; it also leaves no table behind
    h.recv("LRE|")
    h.check(CW.ShownSpell(45477) == 45477 and CW.RankText(45477, "Rank 1") == "Rank 1",
            "with no low ranks, the stock rank and its own text stand")


def test_state_packet(h):
    print("--- state packet: read by position, extra fields ignored")
    CW = h.CW
    h.recv(state(0, ae=7, te=2, level=22, rerolls=4, scroll_buy=1))
    s = CW.state
    h.check(s.ae == 7 and s.te == 2, "essences read")
    h.check(s.rerolls == 4, "rerolls read from field 12 (%s)" % s.rerolls)
    h.check(s.universalResources == 1, "universal resources read from field 13")
    h.check(s.scrollCost == 5000, "scroll cost read from field 14 (%s)" % s.scrollCost)
    h.check(s.scrollBuy == 1, "scroll buy read from field 15")

    h.check(s.freeReroll == 10, "free-reroll level read from field 16 (%s)" % s.freeReroll)

    # a server that grows the packet must not shift anything already parsed:
    # this is the case the old 16-field back-compat branch got wrong
    h.recv(state(0, ae=7, te=2, level=22, rerolls=4, scroll_buy=1) + "|99|123")
    s = CW.state
    h.check(s.rerolls == 4 and s.universalResources == 1 and s.scrollCost == 5000
            and s.scrollBuy == 1, "two extra fields change nothing")

    # a realm that moved the free-reroll level: the hand window follows the
    # server, it is not hard-coded at 10 any more
    h.recv(state(1, level=12, free_reroll=15))
    h.check(CW.CanShowHand() is True, "hand window follows Wildcard.FreeRerollLevel (level 12 of 15)")
    h.recv(state(1, level=12, free_reroll=10))
    h.check(CW.CanShowHand() is False, "and closes when the server says it is over")


def test_auto_hand(h):
    print("--- starting hand opens for a Hero the server put on Wildcard")
    CW, g = h.CW, h.g
    hand = CW.handFrame
    hand["__shown"] = False
    h.rt.execute("ClasslessWildcardCharDB = {}")   # a character that has never seen it

    # no MODE was ever sent: this is AllowModeChoice = 0, or the level deadline
    h.recv(state(1, level=4))
    h.check(hand["__shown"] is True, "hand opens with no MODE round trip")

    hand["__shown"] = False
    h.recv(state(1, level=4))
    h.check(hand["__shown"] is False, "and does not reopen once the character has seen it")

    h.rt.execute("ClasslessWildcardCharDB = {}")
    h.recv(state(0, level=4))
    h.check(hand["__shown"] is False, "a Classless Hero is never shown the hand")

    h.rt.execute("ClasslessWildcardCharDB = {}")
    h.recv(state(1, level=30))
    h.check(hand["__shown"] is False, "nor a Wildcard Hero past the free-reroll level")


def test_hand_animation(h):
    print("--- the die rolls the row and deals as it passes")
    CW = h.CW
    hand, die, slots = CW.handFrame, CW.handDie, CW.handSlots

    def step(dt):
        h.rt.execute("NOW = NOW + %r" % dt)
        hand["__scripts"]["OnUpdate"](hand, dt)

    h.recv(state(1, level=4))
    hand["__shown"] = True
    hand["__scripts"]["OnShow"](hand)
    h.recv("OA|133:0:0:1;772:0:0:1;1752:0:0:1;686:0:0:1;")
    h.recv("OAE|")

    a = CW.handAnim
    h.check(a is not None and str(a.phase) == "in", "starts off the row, bouncing in")
    h.check(die["__shown"] is True and die["__alpha"] == 0, "die starts invisible")
    h.check(all(s["__alpha"] == 0 for s in [slots[i] for i in range(1, 5)]),
            "no card is showing yet")

    # ride in: the die must travel right, and still deal nothing
    step(0.3)
    h.check(CW.handAnim.popped[1] is None, "nothing dealt during the run-in")
    h.check(die["__alpha"] > 0, "die fades in on the way (%.2f)" % die["__alpha"])

    step(0.3)
    h.check(str(CW.handAnim.phase) == "roll", "reaches the first card and starts rolling")
    h.check(CW.handAnim.popped[1] is not None, "card 1 dealt as the die arrives")
    h.check(CW.handAnim.popped[4] is None, "card 4 not dealt yet")

    step(0.5)
    p = CW.handAnim.popped
    h.check(p[2] is not None and p[4] is None,
            "the row keeps dealing, and the last card is still to come")

    step(0.5)
    h.check(CW.handAnim.popped[4] is not None, "the last card deals as the die reaches it")
    h.check(str(CW.handAnim.phase) == "out", "then the die runs on past the row")

    times = [CW.handAnim.popped[i] for i in range(1, 5)]
    step(0.31)
    h.check(die["__shown"] is False, "die is gone once it has left the row")

    step(0.3)
    h.check(CW.handAnim is None, "animation ends once every card has settled")
    h.check(all(slots[i]["__alpha"] == 1 for i in range(1, 5)), "all four cards fully shown")
    h.check(times == sorted(times) and len(times) == 4,
            "and they were dealt strictly left to right (%s)" % (times,))


def test_hand_tiers(h):
    print("--- the hand deals each card in its own tier")
    CW = h.CW
    hand, slots = CW.handFrame, CW.handSlots

    def step(dt):
        h.rt.execute("NOW = NOW + %r" % dt)
        hand["__scripts"]["OnUpdate"](hand, dt)

    h.recv(state(1, level=4))
    hand["__shown"] = True
    h.rt.execute("SOUNDS = {}")
    hand["__scripts"]["OnShow"](hand)
    # common, rare, epic, legendary -- dealt in that order, left to right
    h.recv("OA|133:0:0:1;772:2:0:1;1752:3:0:1;686:4:0:1;")
    h.recv("OAE|")
    for _ in range(12):
        step(0.2)

    h.check(CW.handAnim is None, "the deal finishes")
    snd = [str(x) for x in h.rt.globals().SOUNDS.values()]
    h.check(snd == ["igMainMenuOptionCheckBoxOn", "QUESTCOMPLETED", "LEVELUPSOUND",
                    "PVPTHROUGHQUEUE", "LEVELUPSOUND"],
            "each card played its own tier's sound (%s)" % snd)

    # A common is DIMMER, not unlit: the reveal never switches its own glow off
    # either, and a card with nothing behind it read as a hole in the row.
    h.check(slots[1].glow["__shown"] is True and slots[1].rays["__shown"] is False,
            "the common card is lit as well, just without a starburst")
    h.check(slots[2].glow["__shown"] is True and slots[2].rays["__shown"] is False,
            "the rare card keeps a glow but no starburst")
    h.check(slots[4].glow["__shown"] is True and slots[4].rays["__shown"] is True,
            "the legendary card keeps both")
    rgb = [round(v, 2) for v in slots[4].glow["__rgb"].values()]
    h.check(rgb == [1, 0.5, 0], "and wears the legendary colour (%s)" % rgb)
    h.check(slots[4].glow["__alpha"] > slots[2].glow["__alpha"] > slots[1].glow["__alpha"],
            "brighter the better the card (%.2f / %.2f / %.2f)"
            % (slots[4].glow["__alpha"], slots[2].glow["__alpha"], slots[1].glow["__alpha"]))

    before = [round(v, 4) for v in slots[4].rays["__coord"].values()]
    step(0.25)
    after = [round(v, 4) for v in slots[4].rays["__coord"].values()]
    h.check(CW.handAnim is None and before != after,
            "the starburst keeps turning while the hand sits open")

    # stacking: dressing under every card, cards under the die
    h.rt.execute("""
        local CW = ClasslessWildcard_API
        local H = CW.handFrame
        PARENTS_OK = CW.handDie:GetParent() == H.dieLayer
                 and CW.handSlots[1].glow:GetParent() == H.fxLayer
                 and CW.handSlots[1].rays:GetParent() == H.fxLayer
                 and CW.handSlots[4].glow:GetParent() == H.fxLayer
        FX_LVL, CARD_LVL, DIE_LVL =
            H.fxLayer:GetFrameLevel(), CW.handSlots[1]:GetFrameLevel(), H.dieLayer:GetFrameLevel()
    """)
    g = h.rt.globals()
    h.check(bool(g.PARENTS_OK), "every card's glow lives on the shared layer, the die on its own")
    h.check(g.FX_LVL < g.CARD_LVL, "dressing draws under the cards (%d < %d)" % (g.FX_LVL, g.CARD_LVL))
    h.check(g.CARD_LVL < g.DIE_LVL,
            "and the die draws over them, so it reveals the row from in front (%d < %d)"
            % (g.CARD_LVL, g.DIE_LVL))


def test_reveal_tooltip(h):
    print("--- the reveal says what the ability does, without a hover")
    CW = h.CW
    reveal = CW.revealFrame

    # stand a real tooltip up for the scanner to read
    h.rt.execute("""
        local tip = ClasslessWildcardScanTip
        tip.NumLines = function() return 5 end
        tip.ClearLines = function() end
        tip.SetHyperlink = function() end
        local LEFT  = { "Battle Shout", "10 Rage", "Instant",
                        "Requires Battle Stance",
                        "The warrior shouts, increasing attack power." }
        local RIGHT = { nil, "Melee Range", nil, nil, nil }
        for i = 1, 5 do
            _G["ClasslessWildcardScanTipTextLeft" .. i] = {
                GetText = function() return LEFT[i] end,
                GetTextColor = function() return 1, 0.82, 0 end,
            }
            _G["ClasslessWildcardScanTipTextRight" .. i] = {
                GetText = function() return RIGHT[i] end,
            }
        end
        SCANNED = ClasslessWildcard_API.revealFX.ScanSpell(6673)
    """)
    g = h.rt.globals()
    lines = [dict(left=r["left"], right=r["right"]) for r in g.SCANNED.values()]
    h.check(len(lines) == 4, "the name is skipped, the other four lines are read (%d)" % len(lines))
    h.check(lines[0]["left"] == "10 Rage" and lines[0]["right"] == "Melee Range",
            "cost and range land on the same row, opposite ends")
    h.check(lines[2]["left"] == "Requires Battle Stance", "the stance requirement is kept")
    h.check("increasing attack power" in lines[3]["left"], "and so is the description")

    # now run a reveal and check the rows actually carry it
    h.rt.execute("""
        local CW = ClasslessWildcard_API
        CW.suppressReveals = false
        CW.pendingHand = nil
        CW.revealQueue = {}
        CW.revealAnim.phase = "idle"
        CW.revealAnim.awaiting = false
        CW.revealFrame:Hide()
        CW.EnqueueReveal({ isTalent = false, entry = 6673, spell = 6673, rarity = 1, flags = 0 })
    """)
    for dt in (1.7, 0.05, 0.4):
        h.rt.execute("NOW = NOW + %r" % dt)
        reveal["__scripts"]["OnUpdate"](reveal, dt)

    info = CW.revealFX.info
    h.check(str(info[1].left["__text"]) == "10 Rage" and info[1].left["__shown"] is True,
            "the block is filled in on the result (%s)" % info[1].left["__text"])
    h.check(str(info[1].right["__text"]) == "Melee Range", "right column too")
    h.check(str(info[4].left["__text"]).startswith("The warrior shouts"),
            "description included")
    h.check(info[5].left["__shown"] is False and str(info[5].left["__text"]) == "",
            "unused rows are blanked, not just hidden")

    fx = CW.revealFX
    h.check(fx.panel["__shown"] is True, "the text sits on a solid plate, not on the world")
    edge = [round(v, 2) for v in fx.edges[1]["__rgb"].values()]
    h.check(fx.edges[1]["__shown"] is True and edge == [0.12, 1, 0],
            "with a hairline border in the rarity's colour (%s)" % edge)

    # a fresh spin must not leave the last ability's text on screen
    h.rt.execute("ClasslessWildcard_API.revealFX.HideInfo()")
    h.check(info[1].left["__shown"] is False and str(info[1].left["__text"]) == "",
            "and cleared before the next roll")
    h.check(fx.panel["__shown"] is False and fx.edges[1]["__shown"] is False,
            "plate and border go with it")


def test_reveal_tiers(h):
    print("--- a better roll puts on a bigger show")
    CW, g = h.CW, h.g
    reveal, fx = CW.revealFrame, CW.revealFX

    def run(rarity):
        # the hand test left reveals suppressed, and a queued reveal only
        # starts when nothing is on screen
        h.rt.execute("""
            SOUNDS = {}
            local CW = ClasslessWildcard_API
            CW.suppressReveals = false
            CW.pendingHand = nil
            CW.revealQueue = {}
            CW.revealAnim.phase = "idle"
            CW.revealAnim.awaiting = false
            CW.revealFrame:Hide()
            CW.EnqueueReveal({ isTalent = false, entry = 133, spell = 133,
                               rarity = %d, flags = 0 })
        """ % rarity)
        # spin, then the frame that lands the tier, then settle
        for dt in (1.7, 0.05, 0.05, 0.4):
            h.rt.execute("NOW = NOW + %r" % dt)
            reveal["__scripts"]["OnUpdate"](reveal, dt)
        return [str(x) for x in h.rt.globals().SOUNDS.values()]

    h.recv(state(1, level=20))

    # the tumble has to stop upright BEFORE the die swells, not snap upright
    # when the rarity art replaces it
    h.rt.execute("""
        local CW = ClasslessWildcard_API
        CW.suppressReveals = false
        CW.pendingHand = nil
        CW.revealQueue = {}
        CW.revealAnim.phase = "idle"
        CW.revealAnim.awaiting = false
        CW.revealFrame:Hide()
        CW.EnqueueReveal({ isTalent = false, entry = 133, spell = 133, rarity = 3, flags = 0 })
    """)
    h.rt.execute("NOW = NOW + 1.7")
    reveal["__scripts"]["OnUpdate"](reveal, 1.7)
    coord = [round(v, 4) for v in CW.revealDie["__coord"].values()]
    h.check(str(CW.revealAnim.phase) == "burst", "the spin hands over to the burst")
    h.check(coord == [0.0, 0.125, 0.0, 0.5],
            "and the die is on its upright frame as it starts to swell (%s)" % coord)
    h.rt.execute("NOW = NOW + 0.1")
    reveal["__scripts"]["OnUpdate"](reveal, 0.1)
    h.check([round(v, 4) for v in CW.revealDie["__coord"].values()] == coord,
            "and stays upright while it grows")

    snd = run(0)
    h.check(fx.rays["__shown"] is False, "common: no starburst")
    h.check(snd == ["igMainMenuOptionCheckBoxOn"], "common: one quiet tick (%s)" % snd)

    snd = run(2)
    h.check(fx.rays["__shown"] is True, "rare: starburst lights up")
    h.check(fx.rays2["__shown"] is False, "rare: only the one layer")
    h.check(snd == ["QUESTCOMPLETED"], "rare: its own sound (%s)" % snd)

    snd = run(4)
    h.check(fx.rays["__shown"] is True and fx.rays2["__shown"] is True,
            "legendary: both layers turning")
    h.check(len(snd) == 2, "legendary: two sounds layered (%s)" % snd)
    h.check(fx.rays["__alpha"] > 0.4, "legendary: brightest starburst (%.2f)" % fx.rays["__alpha"])
    rgb = [round(v, 2) for v in fx.rays["__rgb"].values()]
    h.check(rgb == [1, 0.5, 0], "legendary: starburst wears the rarity colour (%s)" % rgb)

    # the two layers must actually be turning, and against each other
    before = [round(v, 4) for v in fx.rays["__coord"].values()]
    before2 = [round(v, 4) for v in fx.rays2["__coord"].values()]
    h.rt.execute("NOW = NOW + 0.2")
    reveal["__scripts"]["OnUpdate"](reveal, 0.2)
    after = [round(v, 4) for v in fx.rays["__coord"].values()]
    after2 = [round(v, 4) for v in fx.rays2["__coord"].values()]
    h.check(len(after) == 8 and before != after, "the starburst rotates")

    # A turn is 24 beams going past, so the rate that reads as "spinning" is
    # much lower than it looks on paper.
    spins = [h.CW.revealFX.tiers[i].spin for i in range(0, 5)]
    h.check(all(spins[i] < spins[i + 1] for i in range(4)),
            "each tier still turns faster than the one below (%s)" % spins)
    h.check(spins[4] <= 0.2,
            "and the best of them is a glow, not a strobe: %.2f turns/sec is a beam "
            "every %.2fs" % (spins[4], 1.0 / (spins[4] * 24)))
    h.check(h.CW.revealFX.COUNTER_SPIN < 0 and abs(h.CW.revealFX.COUNTER_SPIN) < 1,
            "the second layer turns the other way and slower (%s)" % h.CW.revealFX.COUNTER_SPIN)
    h.check(before2 != after2 and after2 != after, "the second layer turns the other way")

    # brightness has to climb with the tier, not just be present
    peaks = [h.rt.eval("ClasslessWildcard_API.revealFX.Tier(%d).rays" % r) for r in range(5)]
    h.check(peaks == sorted(peaks) and peaks[0] == 0 and peaks[4] > peaks[3],
            "each tier is brighter than the one below (%s)" % peaks)


def test_starting_hand(h):
    print("--- starting hand: only the cards the Wildcard dealt")
    CW, g = h.CW, h.g
    hand, frame = CW.handFrame, g.ClasslessWildcardFrame

    h.recv(state(1, level=3))          # Wildcard hero, below the level 10 cut-off
    hand["__shown"] = True
    h.clear_sent()
    hand["__scripts"]["OnShow"](hand)
    h.check("OWN" in h.sent(), "opening the hand asks the server for the build")
    h.check(frame["__shown"] is False, "the panel steps aside while the hand is up")

    # four dealt abilities, plus Battle Stance (source 3) which came free with
    # one of them and a talent-granted line (source 2)
    h.recv("OA|133:0:0:1;772:0:0:1;1752:0:0:1;686:0:1:1;2457:0:0:3;11366:0:0:2;")
    h.recv("OAE|")
    order = [int(v) for v in CW.handOrder.values()]
    h.check(len(order) == 4, "four cards for four rolls, not six (%d)" % len(order))
    h.check(2457 not in order, "the free stance is not a card")
    h.check(11366 not in order, "a talent's ability is not a card")

    # rolling again brings in another companion: the hand must stay four wide
    h.recv("OA|133:0:0:1;772:0:0:1;1752:0:0:1;686:0:1:1;2457:0:0:3;768:0:0:3;1082:0:0:3;")
    h.recv("OAE|")
    order = [int(v) for v in CW.handOrder.values()]
    h.check(len(order) == 4, "more companions do not widen the hand (%d)" % len(order))
    h.check(686 in order, "a locked card keeps its place")

    frame["__shown"] = False
    h.click(CW.handKeep)
    h.check(hand["__shown"] is False, "Keep Abilities closes the hand")
    h.check(frame["__shown"] is False, "Keep Abilities does not open the advancement panel")


def test_hand_info(h):
    """Every card in the hand is a reveal: its own die, name, tier and plate."""
    print("--- starting hand: four reveals, not four icons")
    CW, g = h.CW, h.g
    hand = CW.handFrame

    # a real tooltip for the scanner, as the reveal test stands one up
    h.rt.execute("""
        local tip = ClasslessWildcardScanTip
        tip.NumLines = function() return 4 end
        tip.ClearLines = function() end
        tip.SetHyperlink = function() end
        local LEFT  = { "Fireball", "30 Mana", "2 sec cast",
                        "Hurls a fiery ball that causes Fire damage." }
        local RIGHT = { nil, "35 yd range", nil, nil }
        for i = 1, 4 do
            _G["ClasslessWildcardScanTipTextLeft" .. i] = {
                GetText = function() return LEFT[i] end,
                GetTextColor = function() return 1, 0.82, 0 end,
            }
            _G["ClasslessWildcardScanTipTextRight" .. i] = {
                GetText = function() return RIGHT[i] end,
            }
        end
    """)

    h.recv(state(1, level=3))
    hand["__shown"] = True
    hand["__scripts"]["OnShow"](hand)

    # four cards, the first of them epic
    h.recv("OA|133:3:0:1;772:0:0:1;1752:0:0:1;686:0:1:1;")
    h.recv("OAE|")
    slots = [CW.handSlots[i] for i in range(1, 5)]

    # part way through the deal: the die has reached the first card and not the
    # last. The glow lives on the shared layer under the cards, so it does not
    # follow the card's own SetAlpha and has to be faded by hand -- otherwise it
    # lights an empty space ahead of the die.
    h.rt.execute("NOW = NOW + 0.6")
    hand["__scripts"]["OnUpdate"](hand, 0.6)
    h.check(slots[3].glow["__alpha"] < 0.1,
            "a card the die has not reached yet is unlit (%.2f)" % slots[3].glow["__alpha"])

    for dt in (1.0, 0.4, 0.6):
        h.rt.execute("NOW = NOW + %r" % dt)
        hand["__scripts"]["OnUpdate"](hand, dt)
    h.check(slots[3].glow["__alpha"] >= 0.55,
            "and lit once it lands (%.2f)" % slots[3].glow["__alpha"])

    # each card carries its own plate, filled from its own ability
    up = [i for i, s_ in enumerate(slots, 1) if s_.info.panel["__shown"] is True]
    h.check(len(up) == 4, "all four cards have a plate of their own (%s)" % up)
    h.check(str(slots[0].info.rows[1].left["__text"]) == "30 Mana"
            and str(slots[0].info.rows[1].right["__text"]) == "35 yd range",
            "a plate carries that ability's own tooltip lines (%s / %s)"
            % (slots[0].info.rows[1].left["__text"], slots[0].info.rows[1].right["__text"]))
    h.check(str(slots[3].info.rows[3].left["__text"]).startswith("Hurls a fiery ball"),
            "the fourth card is filled in too, not just the first")

    # the die wears the rarity's face, exactly as the reveal's does
    epic, common = slots[0].die["__coord"], slots[1].die["__coord"]
    h.check(epic is not None and common is not None and list(epic.values()) != list(common.values()),
            "an epic card and a common card land on different die faces")
    h.check(str(slots[0].die["__tex"][1]).endswith("die_reveal"),
            "and it is the reveal's own atlas (%s)" % slots[0].die["__tex"][1])

    # named, in the rarity's colour, under its own die
    h.check("Spell 133" in str(slots[0].name["__text"]),
            "the card names its ability (%s)" % slots[0].name["__text"])
    h.check(str(slots[0].sub["__text"]) != "" and str(slots[1].sub["__text"]) != "",
            "and says which tier it is")

    # a row, one column apart. SetPoint("TOP", hand, "TOP", x, y) records five
    # values, so the offset is the fourth.
    xs = [[v for v in s_["__point"].values()][3] for s_ in slots]
    gaps = {round(xs[i + 1] - xs[i]) for i in range(3)}
    h.check(len(gaps) == 1 and gaps.pop() > 0,
            "the four sit one column apart, in order (%s)" % xs)

    # A re-render with no deal behind it -- clicking a padlock -- lays the row
    # out on its own, so it has to place the cards itself rather than leaning on
    # wherever the deal animation left them.
    h.clear_sent()
    h.click(slots[1])
    xs2 = [[v for v in s_["__point"].values()][3] for s_ in slots]
    h.check(xs2 == xs, "a re-render puts the cards back in the same four places (%s)" % xs2)

    # The buttons live under the deepest description, not on the frame's bottom
    # edge: a plate is drawn on its own card, three frame levels above them, so
    # a long description used to paint straight over Roll Abilities.
    def button_y():
        p = [v for v in CW.handRoll["__point"].values()]
        return p[4] if len(p) == 5 else None

    deep = button_y()
    cards_bottom = -78 - 150      # HG.top - HG.die
    h.check(deep is not None and deep < cards_bottom,
            "Roll Abilities sits below the cards, not among them (%s)" % deep)
    h.rt.execute("""
        local tip = ClasslessWildcardScanTip
        tip.NumLines = function() return 9 end
        for i = 5, 9 do
            _G["ClasslessWildcardScanTipTextLeft" .. i] = {
                GetText = function() return "another line of description" end,
                GetTextColor = function() return 1, 1, 1 end,
            }
            _G["ClasslessWildcardScanTipTextRight" .. i] = { GetText = function() return nil end }
        end
    """)
    h.click(slots[1])
    h.check(button_y() < deep,
            "and follows a longer one further down (%s -> %s)" % (deep, button_y()))
    h.rt.execute("""
        local tip = ClasslessWildcardScanTip
        tip.NumLines = function() return 4 end
    """)
    h.click(slots[1])

    # a shorter ability after a longer one: the rows it does not need have to be
    # emptied, not merely hidden. A hidden font string keeps its height and goes
    # on pushing everything under it down.
    h.rt.execute("""
        local tip = ClasslessWildcardScanTip
        tip.NumLines = function() return 2 end
        _G["ClasslessWildcardScanTipTextLeft2"] = {
            GetText = function() return "Passive" end,
            GetTextColor = function() return 1, 1, 1 end,
        }
    """)
    h.recv("OA|133:3:0:1;772:0:0:1;1752:0:0:1;686:0:1:1;")
    h.recv("OAE|")
    h.check(str(slots[0].info.rows[1].left["__text"]) == "Passive",
            "a shorter ability refills the plate")
    h.check(str(slots[0].info.rows[3].left["__text"]) == ""
            and slots[0].info.rows[3].left["__shown"] is False,
            "and the rows it does not need are blanked, not just hidden (%r)"
            % str(slots[0].info.rows[3].left["__text"]))
    h.rt.execute("""
        local tip = ClasslessWildcardScanTip
        tip.NumLines = function() return 4 end
    """)

    # an empty hand leaves no plate hanging under an empty row
    h.recv("OA|")
    h.recv("OAE|")
    h.check(slots[0].info.panel["__shown"] is False and slots[0]["__shown"] is False,
            "with no cards the plates are put away")

    hand["__shown"] = False


def test_locks(h):
    print("--- locks: the padlock says what the server has, never a guess")
    CW, g = h.CW, h.g
    hand, frame = CW.handFrame, g.ClasslessWildcardFrame

    h.recv(state(1, level=3))          # Wildcard hero, below the level 10 cut-off
    frame["__shown"] = False
    hand["__shown"] = True
    # 686 arrives already locked; the other three are open
    h.recv("OA|133:0:0:1;772:0:0:1;1752:0:0:1;686:0:1:1;")
    h.recv("OAE|")

    order = [int(v) for v in CW.handOrder.values()]
    slots = {}
    for i in range(1, 5):
        sl = CW.handSlots[i]
        if sl.abilityId is not None:
            slots[int(sl.abilityId)] = sl
    h.check(len(order) == 4 and set(slots) == {133, 772, 1752, 686},
            "four cards on the table (%s)" % sorted(slots))

    # ---- a click asks for a STATE, so a lost or refused message cannot invert it
    h.clear_sent()
    h.click(slots[133])
    h.check(h.sent() == ["LOCK 133 1"], "clicking an open card asks for locked (%s)" % h.sent())
    h.clear_sent()
    h.click(slots[133])
    h.check(h.sent() == ["LOCK 133 0"], "clicking it again asks for unlocked (%s)" % h.sent())

    h.clear_sent()
    h.click(slots[686])
    h.check(h.sent() == ["LOCK 686 0"],
            "and a card that came down locked asks for unlocked (%s)" % h.sent())

    # ---- the same message twice is the same result, which a flip never was
    h.clear_sent()
    h.click(slots[772])
    first = h.sent()
    h.recv("OA|133:0:0:1;772:0:1:1;1752:0:0:1;686:0:1:1;")
    h.recv("OAE|")
    h.clear_sent()
    slots[772] = None
    for i in range(1, 5):
        sl = CW.handSlots[i]
        if sl.abilityId is not None and int(sl.abilityId) == 772:
            slots[772] = sl
    h.click(slots[772])
    h.check(first == ["LOCK 772 1"] and h.sent() == ["LOCK 772 0"],
            "a card the server confirmed as locked is asked to unlock, not to flip (%s)" % h.sent())

    # ---- the server pushes the list back after a lock, so the client must not
    #      ask for it again; every other OK still refreshes the hand
    h.clear_sent()
    h.recv("OK|LOCK")
    h.check(h.sent() == [], "OK for a lock asks for nothing: the server sent the list with it")
    h.clear_sent()
    h.recv("OK|RRALL")
    h.check("OWN" in h.sent(), "any other OK still refreshes the hand (%s)" % h.sent())

    # ---- a refusal puts the screen back on the server's truth
    h.clear_sent()
    h.recv("ERR|That ability is locked. Unlock it first.")
    h.check("OWN" in h.sent(), "a refused action re-reads the build (%s)" % h.sent())

    # ---- My Build offers no reroll on a locked ability
    hand["__shown"] = False
    frame["__shown"] = True
    h.recv("OA|133:0:0:1;686:0:1:1;")
    h.recv("OAE|")
    rows = {}
    for i in range(1, 12):
        r = CW.buildRows[i]
        if r is None:
            break
        if r["__shown"]:            # a hidden row keeps the text it last drew
            rows[str(r.name["__text"])] = r
    open_row = [r for k, r in rows.items() if "133" in k]
    locked_row = [r for k, r in rows.items() if "686" in k]
    h.check(len(open_row) == 1 and len(locked_row) == 1,
            "both abilities are listed (%s)" % sorted(rows))
    h.check(open_row[0].actBtn["__shown"] is True,
            "an unlocked ability keeps its reroll die")
    h.check(locked_row[0].actBtn["__shown"] is False,
            "a locked one has none: the server would only refuse it")
    h.check(locked_row[0].lockBtn["__shown"] is True, "but it keeps its padlock, to unlock")

    frame["__shown"] = False


# A current-server state packet with the Rebirth fields (20-23): rank, ready
# at the cap, gold price, heirlooms allowed.
def rebirth_state(mode, level, rebirths, ready, price, heirlooms):
    return state(mode, level=level) + "|0|0|0|%d|%d|%d|%d" % (rebirths, ready, price, heirlooms)


def test_rebirth(h):
    print("--- Rebirth: nothing below the cap, the new life at it")
    CW, g = h.CW, h.g
    frame = g.ClasslessWildcardFrame
    popups = g.StaticPopupDialogs
    fly = CW.rebirthFly

    # Below the cap, past the challenge window, there is nothing to offer: a
    # character keeps the path it chose, so the button is not there at all.
    h.recv(rebirth_state(1, 20, 0, 0, 100, 1))
    s = CW.state
    h.check(s.rebirths == 0 and s.rebirthReady == 0 and s.rebirthPrice == 100 and s.heirloomMax == 1,
            "rebirth fields read from 20-23 (%s %s %s %s)" % (s.rebirths, s.rebirthReady, s.rebirthPrice, s.heirloomMax))
    h.check(CW.rebirthBtn["__shown"] is False, "a Wildcard Hero below the cap gets no button")
    h.check(CW.GlowBase() == 0, "no glow on a crest that was never reborn")
    h.recv(rebirth_state(0, 20, 0, 0, 100, 1))
    h.check(CW.rebirthBtn["__shown"] is False, "nor does a Classless one")
    h.check("CW_CLASSLESS_PATH" not in [str(k) for k in popups.keys()],
            "and there is no path-change popup left to open")

    # At the cap with two Rebirths behind them: the rank shows, the crest
    # glows, and the button opens the picker.
    h.recv(rebirth_state(1, 80, 2, 1, 300, 3))
    s = CW.state
    h.check(s.rebirthPrice == 300 and s.heirloomMax == 3, "rank 2 reads a tripled price and three heirlooms")
    h.check("Rebirth 2" in str(CW.statusText["__text"]), "the header carries the rank: %r" % str(CW.statusText["__text"]))
    h.check(CW.GlowBase() > 0, "a reborn crest glows on its own")
    # what is owned: rolled, picked, came free, with a talent, and an heirloom
    h.recv("OA|133:0:0:1;772:0:0:0;2457:0:0:3;11366:0:0:2;686:0:0:4;")
    h.recv("OAE|")
    cands = [e["id"] for e in list(CW.RebirthCandidates().values())]
    h.check(sorted(cands) == [133, 686, 772],
            "only what was picked, rolled or already an heirloom can be carried: %r" % cands)
    h.clear_sent()
    h.click(CW.rebirthBtn)
    h.check(fly["__shown"] is True and "OWN" in h.sent(), "at the cap the button opens the picker and refreshes the build")

    # Picking: up to the rank's allowance, and no further.
    h.recv(rebirth_state(1, 80, 1, 1, 200, 2))
    CW.ToggleHeirloom(133)
    CW.ToggleHeirloom(772)
    CW.ToggleHeirloom(686)
    picked = sorted(int(k) for k in fly["picked"].keys())
    h.check(picked == [133, 772], "a third heirloom is refused at two allowed: %r" % picked)
    CW.ToggleHeirloom(772)
    CW.ToggleHeirloom(686)
    picked = sorted(int(k) for k in fly["picked"].keys())
    h.check(picked == [133, 686], "unpicking frees the slot: %r" % picked)
    h.check(str(fly["count"]["__text"]) == "|cff00ff002|r of 2" and "200" in str(fly["cost"]["__text"]),
            "the picker counts and prices: %r, %r" % (str(fly["count"]["__text"]), str(fly["cost"]["__text"])))
    # The header names the rank this Rebirth brings, and its rows the bonuses
    # at that rank from the realm's numbers.
    r = CW.rules
    h.check(str(fly["title"]["__text"]) == "Rebirth 2" and "Wildcard" in str(fly["subtitle"]["__text"]),
            "the picker is titled with the coming rank and the path: %r / %r"
            % (str(fly["title"]["__text"]), str(fly["subtitle"]["__text"])))
    want = ["+%d%% XP" % min(r.xpFirst + r.xpPerRank, r.xpMax), "+%d%% XP" % min(r.otherXpPerRank * 2, r.otherXpMax),
            "+%d%%" % min(r.statPct * 2, r.statMax)]
    got = [str(fly["rankRows"][i]["value"]["__text"]) for i in (1, 2, 3)]
    h.check(got == want, "the rank rows show rank 2's bonuses: %r (want %r)" % (got, want))
    h.check(fly["empty"]["__shown"] is False, "with abilities to carry, no empty-list line")

    # The confirm names the character's own path and the heirlooms; OK sends
    # the heirlooms and nothing about a path, which is never chosen again.
    h.check(fly["reborn"] is not None and fly["classless"] is None and fly["wildcard"] is None,
            "one Be reborn button, no path buttons")
    h.clear_sent()
    # Be reborn asks about the quests first. Keep quests leads to the last
    # word, which says so and sends KEEPQ with the heirlooms.
    CW.AskRebirth()
    h.check(g.LAST_POPUP == "CW_CLASSLESS_REBIRTH_QUESTS", "Be reborn asks about quests first: %r" % g.LAST_POPUP)
    qp = popups["CW_CLASSLESS_REBIRTH_QUESTS"]
    h.check(qp["button1"] == "Wipe quests" and qp["button2"] == "Keep quests" and not qp["hideOnEscape"],
            "the quest popup offers Wipe and Keep, and Escape does not answer it")
    h.check(h.sent() == [], "nothing is sent on the quest question")
    qp["OnCancel"]()
    h.check(g.LAST_POPUP == "CW_CLASSLESS_REBIRTH", "Keep quests leads to the last word: %r" % g.LAST_POPUP)
    h.check("Quests: kept" in str(g.LAST_POPUP_ARG), "the last word says quests are kept: %r" % str(g.LAST_POPUP_ARG))
    popups["CW_CLASSLESS_REBIRTH"]["OnAccept"]()
    h.check(h.sent() == ["REBIRTH KEEPQ 133 686"], "keeping sends KEEPQ and the heirlooms: %r" % h.sent())
    h.clear_sent()

    # Wipe quests: the old message exactly, which a server without KEEPQ reads too.
    CW.AskRebirth()
    popups["CW_CLASSLESS_REBIRTH_QUESTS"]["OnAccept"]()
    h.check(g.LAST_POPUP == "CW_CLASSLESS_REBIRTH", "the last word is a popup: %r" % g.LAST_POPUP)
    h.check("your" in str(g.LAST_POPUP_ARG) and "Wildcard" in str(g.LAST_POPUP_ARG),
            "it names the path the character already walks: %r" % str(g.LAST_POPUP_ARG)[:60])
    h.check("Quests: wiped" in str(g.LAST_POPUP_ARG), "and says quests are wiped: %r" % str(g.LAST_POPUP_ARG))
    h.check(h.sent() == [], "nothing is sent before the popup is accepted")
    popups["CW_CLASSLESS_REBIRTH"]["OnAccept"]()
    h.check(h.sent() == ["REBIRTH 133 686"], "wiping sends only the heirlooms: %r" % h.sent())
    h.recv("OK|REBIRTH")
    h.check(fly["__shown"] is False, "the picker closes once the new life has begun")

    # The Reborn aura's hover text: the rank from its stack count, the numbers
    # from the realm's CFG (kill 150 +60 per rank up to 400, other 30 per rank
    # up to 100, stats 4 per rank up to 20), never the shipped defaults.
    h.recv("CFG|2|0|1|1|5|3|2|12|1|2|3|4|6|9|3|12|4|15|5|30|100|20|150|60|400|4|20|70|0|30|100")
    h.rt.execute('UNIT_AURAS.player = { { "Mark of the Wild", 1, 1126 }, { "Reborn", 2, %d } }' % CW.REBIRTH_AURA)
    h.rt.execute('GameTooltip:SetUnitAura("player", 2, "HELPFUL")')
    tip = str(h.rt.eval("TipText()"))
    h.check(tip.startswith("Reborn | Rebirth 2.") and "the row's own text" not in tip,
            "the Reborn tooltip is rewritten with the rank: %r" % tip)
    h.check("+210% experience from kills and dungeons" in tip and "+60% experience from quests" in tip
            and "+8% to every primary stat" in tip, "with this realm's numbers for rank 2: %r" % tip)
    h.rt.execute('GameTooltip:SetUnitAura("player", 1, "HELPFUL")')
    tip = str(h.rt.eval("TipText()"))
    h.check(tip == "Mark of the Wild | the row's own text", "any other aura is left alone: %r" % tip)
    # someone else's, on the target frame, past every cap
    h.rt.execute('UNIT_AURAS.target = { { "Reborn", 9, %d } }' % CW.REBIRTH_AURA)
    h.rt.execute('GameTooltip:SetUnitBuff("target", 1)')
    tip = str(h.rt.eval("TipText()"))
    h.check("Rebirth 9." in tip and "+400% experience from kills" in tip and "+100% experience from quests" in tip
            and "+20% to every primary stat" in tip, "a target's rank is read off its aura, capped: %r" % tip)

    # The Armor aura stands for every armor type worn. Before the server has
    # reported, its own row's text stands; after, the hover text is the pieces
    # of each type and every effect summed: speeds multiply, the rest add.
    h.rt.execute('UnitIsUnit = function(a, b) return a == b end')
    h.rt.execute('UNIT_AURAS.player = { { "Armor", 1, %d } }' % CW.ARMOR_DISPLAY)
    h.rt.execute('GameTooltip:SetUnitAura("player", 1, "HELPFUL")')
    tip = str(h.rt.eval("TipText()"))
    h.check(tip == "Armor | the row's own text", "before any report the Armor aura keeps its own text: %r" % tip)
    # 4 plate, 2 mail, 2 cloth: plate casting 12% and mail 3% slower multiply
    # to 15.4%, attacks 4% and 1% to 5.0%; cloth's crit 1 and regen 2 add
    h.recv("AW|962043:4:-12,-4:-25,-8;962044:2:-3,-1:-12,-4;962045:0:0,0,0:-5,4,4;962046:2:1,2:4,10;")
    h.rt.execute('GameTooltip:SetUnitAura("player", 1, "HELPFUL")')
    raw = str(h.rt.eval("TipText()"))
    tip = re.sub(r"\|c[0-9a-fA-F]{8}|\|r", "", raw)
    h.check("Your armor now / full set" in tip
            and "Plate  4/8 |   Casting slower 12% / 25% |   Attacks slower 4% / 8%" in tip
            and "Mail  2/8 |   Casting slower 3% / 12% |   Attacks slower 1% / 4%" in tip
            and "Cloth  2/8 |   Spell critical strike chance +1% / +4% |   Mana regeneration +2% / +10%" in tip
            and "Leather" not in tip and "the row's own text" not in tip,
            "each type worn, every effect as now beside full set: %r" % tip)
    h.check("All together |   Casting 15% slower |   Attacks 5% slower |   Spell critical strike chance +1%"
            " |   Mana regeneration +2%" in tip and "Dodge" not in tip,
            "then everything added together, speeds multiplied: %r" % tip)
    h.check("Casting slower |cffff666612%|r|cff999999 / 25%|r" in raw
            and "Mana regeneration |cff66ff66+2%|r|cff999999 / +10%|r" in raw
            and "Casting |cffff666615% slower|r" in raw,
            "a cost reads red, a help green, and the full set grey after the slash")
    # leather's faster attacks offset plate's slower ones
    h.recv("AW|962043:4:-12,-4:-25,-8;962044:0:0,0:-12,-4;962045:4:-2,2,2:-5,4,4;962046:0:0,0:4,10;")
    h.rt.execute('GameTooltip:SetUnitAura("player", 1, "HELPFUL")')
    raw = str(h.rt.eval("TipText()"))
    tip = re.sub(r"\|c[0-9a-fA-F]{8}|\|r", "", raw)
    h.check("Leather  4/8 |   Casting slower 2% / 5% |   Attacks faster 2% / 4% |   Dodge +2% / +4%" in tip
            and "All together |   Casting 14% slower |   Attacks 2% slower |   Dodge +2%" in tip,
            "leather's faster attacks offset plate's slower ones: %r" % tip)
    # a conf override is what the full set shows: the server reports it
    h.recv("AW|962043:8:-30,-10:-30,-10;962044:0:0,0:-12,-4;962045:0:0,0,0:-5,4,4;962046:0:0,0:4,10;")
    h.rt.execute('GameTooltip:SetUnitAura("player", 1, "HELPFUL")')
    raw = str(h.rt.eval("TipText()"))
    tip = re.sub(r"\|c[0-9a-fA-F]{8}|\|r", "", raw)
    h.check("Plate  8/8 |   Casting slower 30% / 30% |   Attacks slower 10% / 10%" in tip
            and "All together" not in tip,
            "a full plate set under a conf override: now equals the overridden full set, "
            "and one type needs no total: %r" % tip)
    # someone else's: their gear is not ours, so the row's text stands
    h.rt.execute('UNIT_AURAS.target = { { "Armor", 1, %d } }' % CW.ARMOR_DISPLAY)
    h.rt.execute('GameTooltip:SetUnitAura("target", 1, "HELPFUL")')
    tip = str(h.rt.eval("TipText()"))
    h.check(tip == "Armor | the row's own text", "someone else's Armor aura is left as it is: %r" % tip)

    # My Build shows the heirloom for what it is, with nothing to lock or reroll.
    h.recv(rebirth_state(1, 1, 2, 0, 300, 3))
    h.recv("OA|133:0:0:1;686:0:0:4;")
    h.recv("OAE|")
    h.recv("OT|")
    h.recv("OTE|")
    CW.SetTab("ABIL")
    row = CW.buildRows[2]
    h.check("heirloom" in str(row["name"]["__text"]), "the build names the heirloom: %r" % str(row["name"]["__text"]))
    h.check(row["lockBtn"]["__shown"] is False and row["actBtn"]["__shown"] is False,
            "and offers no padlock or reroll on it")
    other = CW.buildRows[1]
    h.check(other["lockBtn"]["__shown"] is True, "while a rolled ability beside it still has its padlock")


# The Rebirth fields (20-23) and the challenge-run fields (24-29): run id,
# lives, lives at the start, shards, extra life held, run can start.
def run_state(mode, level, rebirths=0, ready=0, price=100, heirlooms=1,
              run=0, lives=0, lives_max=0, shards=0, extra=0, run_ready=0, clock=0):
    return rebirth_state(mode, level, rebirths, ready, price, heirlooms) + "|%d|%d|%d|%d|%d|%d|%d" % (
        run, lives, lives_max, shards, extra, run_ready, clock)


def test_challenge_runs(h):
    print("--- challenge runs: the list, a run started, lives, the end")
    CW, g = h.CW, h.g
    popups = g.StaticPopupDialogs
    runs = CW.runFly
    panel = g.ClasslessWildcardFrame
    h.check(runs["__w"] == panel["__w"] and runs["__h"] == panel["__h"],
            "the challenge screen is as big as the panel (%sx%s, panel %sx%s)"
            % (runs["__w"], runs["__h"], panel["__w"], panel["__h"]))
    h.check("either path" not in str(runs["listSub"]["__text"]), "the subtitle makes no path claim")

    # Every one of our popups draws a dark backing while it is up (the stock
    # dialog background is see-through over the panel) and drops it on hide,
    # since the popup frames are shared with the rest of the UI.
    keys = [k for k in popups.keys() if str(k).startswith("CW_")]
    dark_ok = len(keys) >= 7
    for k in keys:
        f = g.CreateFrame("Frame")
        popups[k]["OnShow"](f)
        b = f["cwBacking"]
        dark_ok = dark_ok and b is not None and b["__shown"] is not False and (b["__alpha"] or 1) == 1
        popups[k]["OnHide"](f)
        dark_ok = dark_ok and b["__shown"] is False
    h.check(dark_ok, "all %d CW popups show a dark backing and hide it with them" % len(keys))

    # A new Wildcard Hero at level 1, before the deadline: the button is the Challenge,
    # and its tooltip says so rather than describing a path change.
    h.recv(run_state(1, 1, run_ready=1))
    s = CW.state
    h.check(s.runReady == 1 and s.run == 0 and s.shards == 0, "run fields read from 24-29")
    h.check(str(CW.rebirthBtn["__text"]) == "Challenge", "a fresh Hero's button offers a Challenge: %r" % str(CW.rebirthBtn["__text"]))
    # the harness's GameTooltip records every line into TIP
    CW.rebirthBtn["__scripts"]["OnEnter"](CW.rebirthBtn)
    tip = " ".join(str(g.TIP[i]) for i in range(1, 10) if g.TIP[i] is not None)
    h.check("Challenge run" in tip and "Change path" not in tip,
            "the Challenge button's tooltip describes a challenge run: %r" % tip[:80])
    CW.rebirthBtn["__scripts"]["OnLeave"](CW.rebirthBtn)
    h.check(all(not CW.lifeIcons[i]["__shown"] for i in range(1, 7)), "no lives shown without a run")
    h.clear_sent()
    h.click(CW.rebirthBtn)
    h.check(runs["__shown"] is True and "CHL" in h.sent(), "the button opens the challenge screen and asks for the list")
    # The confirm popups (StaticPopup) draw on DIALOG. A screen on DIALOG too
    # covered its own popup; on the panel's HIGH, above the panel's frames,
    # every popup draws over it and the panel does not.
    panel = g.ClasslessWildcardFrame
    for name, scr in (("challenge screen", runs), ("Rebirth picker", CW.rebirthFly)):
        h.check(scr["__strata"] == "HIGH" and (scr["__level"] or 0) > (panel["__level"] or 0),
                "the %s sits under the confirm popups and over the panel (strata %r, level %r)"
                % (name, scr["__strata"], scr["__level"]))
    h.check(runs["start"]["__enabled"] is False, "nothing can start before the list has arrived")

    # The list lands: pipes between fields, one message per challenge, and
    # the full text in pieces the addon joins.
    h.recv("CH|1|Nemesis|5|500|Whatever kills you grows.|0|0|961088|%s the Nemesis")
    h.recv("CD|1|A creature that kills you becomes your nemesis.")
    h.recv("CD|1|Kill one and the levels come back.")
    h.recv("CT|1|Remember what killed you.")
    h.recv("CT|1|Hunt it down when you are ready.")
    h.recv("CH|3|Hardcore|1|1000|One life. A death ends the run.|42|0|0|%s the Deathless")
    h.recv("CH|13|Famine|1|250|No vendors.|80|1|0|")
    h.recv("CHE|")
    h.check(len(list(CW.challenges.values())) == 3, "three challenges listed")
    rows = runs["rows"]
    h.check(all(rows[i]["__shown"] for i in range(1, 4)) and not rows[4]["__shown"],
            "every challenge has a row on one page, nothing to page through")
    h.check([bool(rows[1]["pips"][k]["__shown"]) for k in range(1, 7)] == [True] * 5 + [False],
            "Nemesis draws five life pips")
    h.check(rows[1]["pips"][1]["gem"]["__shown"] is True, "and each pip carries its gem")
    layers = {(str(rows[i]["pips"][k]["__layer"]), str(rows[i]["pips"][k]["gem"]["__layer"]))
              for i in range(1, 4) for k in range(1, 7)}
    layers |= {(str(CW.lifeIcons[k]["__layer"]), str(CW.lifeIcons[k]["gem"]["__layer"])) for k in range(1, 7)}
    h.check(layers == {("ARTWORK", "OVERLAY")},
            "every full heart draws on a layer above its empty one, never the same one: %r" % layers)
    texs = {(str(rows[1]["pips"][1]["__tex"][1]), str(rows[1]["pips"][1]["gem"]["__tex"][1])),
            (str(CW.lifeIcons[1]["__tex"][1]), str(CW.lifeIcons[1]["gem"]["__tex"][1]))}
    h.check(texs == {(r"Interface\AddOns\ClasslessWildcard\heart_empty",
                      r"Interface\AddOns\ClasslessWildcard\heart_full")},
            "every pip is the addon's own heart, empty under full: %r" % texs)
    # and the art itself ships: 32 x 32, 32-bit with alpha, stored bottom-up
    import struct as _st
    art_ok = True
    for _n in ("heart_full.tga", "heart_empty.tga"):
        _path = os.path.join(os.path.dirname(ADDON), _n)
        if not os.path.exists(_path):
            art_ok = False
            continue
        _hdr = open(_path, "rb").read(18)
        _f = _st.unpack("<BBBHHBHHHHBB", _hdr)
        art_ok = art_ok and _f[2] == 2 and _f[8] == 32 and _f[9] == 32 and _f[10] == 32 and _f[11] == 0x08
    h.check(art_ok, "both hearts ship in the addon folder as 32 x 32 TGAs with alpha")
    # Every path separator in code is doubled. A single backslash before a
    # letter is a Lua escape, not a separator: the path the client gets is
    # wrong and it draws nothing, with no error anywhere. (\n, \r and \t are
    # the escapes this file means; no path segment here starts with them.)
    _lone = []
    with io.open(ADDON, encoding="utf-8") as _fh:
        for _no, _ln in enumerate(_fh, 1):
            _code = _ln.split("--", 1)[0]
            if re.search(r'(?<!\\)\\(?![nrt])[A-Za-z]', _code):
                _lone.append((_no, _code.strip()[:80]))
    h.check(not _lone, "every path in the addon doubles its backslashes: %r" % _lone[:3])
    h.check(rows[3]["done"]["__shown"] is True and rows[2]["done"]["__shown"] is False,
            "a finished challenge is ticked, an unfinished one is not")
    h.check("1000" in str(rows[2]["gold"]["__text"]) and "UI-GoldIcon" in str(rows[2]["gold"]["__text"]),
            "each row shows its gold with the gold coin: %r" % str(rows[2]["gold"]["__text"]))

    # With the list in, the first challenge is selected and shown in full.
    h.check(runs["start"]["__enabled"] is True and rows[1]["accent"]["__shown"] is True,
            "the first challenge is selected, and a fresh Hero can start it")
    h.check(str(runs["dName"]["__text"]) == "Nemesis" and "grows" in str(runs["rule"]["__text"]),
            "the right pane names it and states its rule")
    h.check(str(runs["detail"]["__text"]) == "A creature that kills you becomes your nemesis. Kill one and the levels come back.",
            "the full text is joined from its pieces: %r" % str(runs["detail"]["__text"]))
    req = str(runs["req"]["__text"])
    h.check("You can start this now" in req and "Nothing about your character" not in req
            and "until you reach" not in req and "level 1" not in req,
            "a new Hero is told only that it can start: %r" % req[:120])
    h.check("Rebirth" not in req and "Either path" not in req,
            "and says nothing that does not apply to them")
    h.check("Remember what killed you" in str(runs["tips"]["__text"]) and runs["tips"]["__shown"] is True,
            "the tips are joined from their pieces and shown")
    h.check("5 lives" in str(runs["livesText"]["__text"]) and "battlegrounds" in str(runs["livesText"]["__text"]),
            "Lives says how many and which deaths are free")
    labels = [str(runs["rwLabels"][k]["__text"]) for k in range(1, 6) if runs["rwLabels"][k]["__shown"]]
    values = [str(runs["rwValues"][k]["__text"]) for k in range(1, 6) if runs["rwValues"][k]["__shown"]]
    h.check(labels == ["Gold", "Title", "Flawless run", "Shards"],
            "the rewards are a table: one label per reward, in order: %r" % labels)
    h.check("UI-GoldIcon" in values[0] and "Tester the Nemesis" in values[1] and "Tester the Unbroken" in values[2]
            and values[3].startswith("Paid whenever"),
            "the gold has its coin, the title has the character's name, and every value reads as a sentence")
    h.check(all(runs["rwValues"][k]["__point"][4] == 128 for k in range(1, 5)),
            "every value starts in the same column")
    h.check(runs["abilityBtn"]["__shown"] is True and runs["abilityBtn"]["spellId"] == 961088
            and str(runs["abilitySub"]["__text"]) == "Epic ability, kept as an heirloom"
            and "never rerolled" in str(runs["abilityNote"]["__text"]),
            "the reward ability is shown with its icon, what it is, and what an heirloom means")
    h.check(runs["plate"] is not None and runs["plate"]["panel"]["__shown"] is True,
            "and its own tooltip sits in a bordered box under it")
    h.check("not tried" in str(runs["record"]["__text"]), "the record says it has not been tried")

    # Another row: everything on the right follows, and a challenge with no
    # ability reward says so instead of leaving a gap.
    h.click(rows[2])
    h.check(rows[2]["accent"]["__shown"] is True and rows[1]["accent"]["__shown"] is False,
            "clicking a row moves the selection")
    h.check(str(runs["dName"]["__text"]) == "Hardcore" and "One life" in str(runs["rule"]["__text"]),
            "the right pane follows: %r" % str(runs["rule"]["__text"]))
    h.check(str(runs["detail"]["__text"]) == "One life. A death ends the run.",
            "with no full text sent, the rule stands in for it")
    h.check(runs["tips"]["__shown"] is False and runs["hTips"]["__shown"] is False,
            "with no tips sent, the Tips section is left out rather than shown empty")
    h.check(runs["abilityBtn"]["__shown"] is False and "but no ability" in str(runs["abilityNote"]["__text"]),
            "no reward ability: the screen says so: %r" % str(runs["abilityNote"]["__text"]))
    h.check("level 42" in str(runs["record"]["__text"]), "the record shows the best level: %r" % str(runs["record"]["__text"]))
    h.check("1 life" in str(runs["summary"]["__text"]), "the bottom bar says the run starts with one life")
    h.check("Extra life" in str(runs["life"]["__text"]) or "extra life" in str(runs["life"]["__text"]),
            "the extra life is for sale: %r" % str(runs["life"]["__text"]))
    h.check(runs["life"]["__enabled"] is False, "but out of reach at 0 shards")
    h.click(rows[3])
    h.check("Finished" in str(runs["record"]["__text"]) and "have been paid" in str(runs["record"]["__text"])
            and str(runs["rwLabels"][5]["__text"]) == "Already earned" and runs["rwLabels"][5]["__shown"] is True,
            "a finished challenge says it was finished, and that its rewards are paid once")
    h.click(rows[2])

    # Start it: the confirm, then RUN with no heirlooms.
    h.clear_sent()
    CW.AskRun()
    h.check(g.LAST_POPUP == "CW_RUN_CONFIRM" and h.sent() == [], "a fresh Hero gets the plain confirm, nothing sent yet: %r" % g.LAST_POPUP)
    popups["CW_RUN_CONFIRM"]["OnAccept"]()
    h.check(h.sent() == ["RUN 3"], "accepting sends RUN with the challenge alone: %r" % h.sent())
    h.recv("OK|RUN")
    h.check(runs["__shown"] is False, "the screen closes once the run has begun")

    # The run is live: name and lives in the top-right of the panel.
    h.recv(run_state(1, 3, run=3, lives=3, lives_max=3))
    badge = CW.runBadge
    h.check(badge["__shown"] is True and "Hardcore" in str(CW.runText["__text"]),
            "the header badge names the run: %r" % str(CW.runText["__text"]))

    # The badge sits in the gap between the class strip and the close button,
    # measured from the frames: every class button the strip CAN show (the
    # worst case is all of them, centred on the 950 panel), each with its slot
    # frame 1.72x the button, against the badge's own width and anchor.
    panel = badge["__parent"]
    strip = [f for f in g.FRAMES.values()
             if g.rawequal(f["__parent"], panel) and f["__w"] == f["__h"] and f["__point"] is not None
             and f["__point"][1] == "TOPLEFT" and f["__point"][3] == -70]
    xs = sorted(float(f["__point"][2]) for f in strip if f["__shown"])
    bw = float(strip[0]["__w"]) if strip else 0
    gap = (xs[1] - xs[0]) if len(xs) > 1 else 0
    worst_right = (950 + len(strip) * gap - (gap - bw)) / 2 + bw * 0.72 / 2
    bp = badge["__point"]
    badge_right = 950 + float(bp[4])
    badge_left = badge_right - float(badge["__w"])
    badge_bottom = float(bp[5]) - float(badge["__h"])
    h.check(len(strip) == 11 and gap > bw > 0 and str(bp[1]) == "TOPRIGHT"
            and badge_left > worst_right and badge_right <= 950 - 40,
            "the badge clears the class strip (ends %.1f, badge starts %.1f) and the close button (badge ends %.1f, X starts 910)"
            % (worst_right, badge_left, badge_right))
    h.check(badge_bottom > -70 - 38 - 20, "and stays in the header, above the panes (bottom %.0f)" % badge_bottom)
    h.check(all(CW.lifeIcons[i]["__shown"] for i in range(1, 4)) and not CW.lifeIcons[4]["__shown"], "three life pips, no more")
    h.check(all(g.rawequal(CW.lifeIcons[i]["__parent"], badge) for i in range(1, 7)), "the hearts sit in the badge")

    # Hovering the badge shows the whole challenge without opening anything.
    badge["__scripts"]["OnEnter"](badge)
    tip = str(g.TipText())
    hc = CW.challengesById[3]
    h.check(g.rawequal(g.TIP.owner, badge) and g.TIP.shown is True and "Hardcore" in tip and "Your challenge run" in tip
            and str(hc.detail or hc.rule)[:40] in tip and "Lives 3 of 3 left" in tip and "Gold" in tip
            and "Click for the challenge page" in tip and "clock" not in tip,
            "the badge's hover card has the rule, the lives and the rewards: %r" % tip[:300])
    h.check(("Title" in tip) == (str(hc.title or "") != ""), "the title is named when the challenge has one")

    # It says what the reward ability DOES: the game's own lines for it, read
    # by the reveal's scanner, description and all; and since those carry the
    # client's lowered numbers, the server is asked for the true ones.
    h.rt.execute("""
        ClasslessWildcard_API.challengesById[3].reward = 99001
        SCANNED = nil
        REAL_SCAN = ClasslessWildcard_API.revealFX.ScanSpell
        ClasslessWildcard_API.revealFX.ScanSpell = function(id)
            SCANNED = id
            return { { left = "Instant", right = "2 min cooldown" },
                     { left = "Leap behind your attacker and stun it for 3 sec.", r = 1, g = 0.82, b = 0 } }
        end
    """)
    badge["__scripts"]["OnEnter"](badge)
    tip = str(g.TipText())
    h.check(g.SCANNED == 99001 and "Leap behind your attacker and stun it for 3 sec." in tip
            and "Instant 2 min cooldown" in tip and "heirloom" in tip,
            "the card says what the reward ability does: %r" % tip[-260:])
    # an answer about that ability redraws the open card
    h.rt.execute("SCANNED = nil")
    h.recv("SQ|99001:0:0:90000:0:0:0:0:0:0:0:0:0:0;")
    h.check(g.SCANNED == 99001 and g.TIP.shown is True, "an answer for the reward ability redraws the open card")
    h.rt.execute("ClasslessWildcard_API.challengesById[3].reward = 0; ClasslessWildcard_API.revealFX.ScanSpell = REAL_SCAN")
    badge["__scripts"]["OnEnter"](badge)
    # a fresh state while the card is up redraws it with the new count
    h.recv(run_state(1, 3, run=3, lives=3, lives_max=3, clock=725))
    tip = str(g.TipText())
    h.check(CW.state.hourglassLeft == 725 and "This level's clock 12 minutes left" in tip,
            "field 30, Hourglass's clock, shows on the card while it is up: %r" % tip[-200:])
    badge["__scripts"]["OnLeave"](badge)
    h.check(g.TIP.shown is False, "leaving the badge hides the card")
    # clicking it opens the challenge page on the live run
    runs["selected"] = 1
    h.click(badge)
    h.check(runs["__shown"] is True and runs["selected"] == 3, "clicking the badge opens the page on the live run")
    runs["close"]["__scripts"]["OnClick"](runs["close"])
    h.check(CW.rebirthBtn["__shown"] is False, "on a run, below the cap, the button is not offered")

    # A death: the popup says what was lost, a heart dims, state is asked for.
    h.clear_sent()
    h.recv("RD|2|3|You fall to level 2.")
    h.check(g.LAST_POPUP == "CW_RUN_DEATH" and "STATE" in h.sent(), "a death pops up and refreshes state")
    h.recv(run_state(1, 2, run=3, lives=2, lives_max=3))
    h.check(CW.lifeIcons[3]["__shown"] is True and CW.lifeIcons[3]["gem"]["__shown"] is False
            and CW.lifeIcons[3]["__alpha"] == 1
            and CW.lifeIcons[2]["gem"]["__shown"] is True,
            "the lost life is an empty heart, still plainly visible; the others stay full")

    # The end: shards paid, the rule lifts, the lives go. It shows on the
    # summary card, which reads back here as its parts.
    h.rt.execute("""
        function CardText()
            local c = ClasslessWildcardSummary
            local out = { "T=" .. tostring(c.title:GetText()), "S=" .. tostring(c.subtitle:GetText()) }
            for _, x in ipairs(c.headers) do if x:IsShown() then tinsert(out, "H=" .. tostring(x:GetText())) end end
            for _, r in ipairs(c.rows) do
                if r.label:IsShown() then tinsert(out, tostring(r.label:GetText()) .. "=" .. tostring(r.value:GetText())) end
            end
            for _, n in ipairs(c.notes) do if n:IsShown() then tinsert(out, "N=" .. tostring(n:GetText())) end end
            return table.concat(out, " | ")
        end
        function CloseCard()
            local c = ClasslessWildcardSummary
            c:Hide()
            local f = rawget(c, "__scripts").OnHide
            if f then f(c) end
        end
    """)
    card = CW.summary
    def shown_card(msg):
        h.rt.execute("CloseCard()")
        h.recv(msg)
        return str(h.rt.eval("CardText()"))
    h.clear_sent()
    t = shown_card("RE|0|17|19|0|Hardcore")
    h.check(card["__shown"] is True and "STATE" in h.sent() and "OWN" in h.sent(),
            "the end shows its card and refreshes everything")
    h.check("T=Challenge Over" in t and "S=Hardcore" in t and "Level reached=17" in t and "Shards=19" in t,
            "a run lost: the challenge, the level and the shards: %r" % t)
    # A repeat finish pays no gold, and the card does not claim "0 gold".
    t = shown_card("RE|1|80|1|0|Glass")
    h.check("Gold=" not in t and "Shards=1" in t, "a finish without gold has no gold row: %r" % t)
    t = shown_card("RE|1|80|107|400|Glass")
    h.check("Gold=400" in t and "Shards=107" in t, "a first finish names its gold: %r" % t)
    # Everything a finish can give, each on its own row.
    t = shown_card("RE|1|80|142|400|Glass|5|3|3|133|Tester the Unshattered|Tester the Unbroken|0")
    h.check("T=Challenge Complete" in t and "S=Glass" in t and "H=The run" in t and "H=Rewards" in t
            and "Level reached=80" in t and "Lives left=3 of 3" in t,
            "a finish leads with the challenge and how it went: %r" % t)
    h.check("Heirloom ability=Spell 133" in t and "New title=Tester the Unshattered" in t
            and "New title=Tester the Unbroken" in t and "N=Not a life lost: a third more shards." in t,
            "and names the ability and both new titles: %r" % t)
    t = shown_card("RE|1|80|80|0|Glass|5|1|3|0|||1")
    h.check("N=Gold is paid for the first finish only." in t and "New title" not in t
            and "Heirloom ability" not in t and "Not a life lost" not in t and "Lives left=1 of 3" in t,
            "a repeat says why there is no gold and claims nothing it did not give: %r" % t)
    t = shown_card("RE|0|34|34|0|Nemesis|1|0|5|0|||0")
    h.check("T=Challenge Over" in t and "H=Earned" in t and "Lives left=0 of 5" in t
            and "N=The rule lifts. Your level, gear and build stay." in t,
            "a run lost says where it ended and what stays: %r" % t)
    # An unlimited run never spends a life: only the death count (field 14)
    # can say it was clean. Before it was sent, every finished Nemesis run
    # claimed "Not a life lost" whatever it cost.
    t = shown_card("RE|1|80|90|500|Nemesis|1|255|255|0|||0|3|0")
    h.check("Not a" not in t, "a finished Nemesis run with deaths claims no clean run: %r" % t)
    t = shown_card("RE|1|80|120|500|Nemesis|1|255|255|0|||0|0|0")
    h.check("N=Not a single death: a third more shards." in t, "a deathless unlimited run says so: %r" % t)
    t = shown_card("RE|1|80|120|0|Glass|5|3|3|0|||1|0|0")
    h.check("N=Not a life lost: a third more shards." in t, "a counted run with no life lost still says so: %r" % t)
    # A Rebirth ended it: no life was lost, and the Rebirth keeps no level
    t = shown_card("RE|0|80|100|0|Nemesis|1|255|255|0|||0|2|1")
    h.check("N=Your Rebirth ended the run. The rule lifts." in t and "level, gear and build stay" not in t,
            "a run a Rebirth ended says so and promises nothing it does not keep: %r" % t)
    # A Rebirth's summary
    t = shown_card("RB|2|150|50|6|0|2|6|4|3|Tester the Twice Reborn|133,686")
    h.check("T=Rebirth 2" in t and "S=A new life begins at level 1." in t and "H=Your rank" in t and "H=This life" in t,
            "a Rebirth gets its own card: %r" % t[:80])
    h.check("Kills and dungeons=+150% XP" in t and "Quests, exploration, PvP=+50% XP" in t
            and "Every primary stat=+6%" in t, "with the rank's three bonuses as rows: %r" % t)
    h.check("Heirlooms=Spell 133" in t and "=Spell 686" in t and "Ability Essence=6" in t and "Talent Essence=4" in t
            and "New title=Tester the Twice Reborn" in t and "Quest history=Cleared" in t,
            "the heirlooms one per row, the essence, the title, the quests: %r" % t)
    h.check("N=Every quest pays its experience again." in t
            and "N=2 pieces of gear did not fit in your bags and were mailed to you." in t
            and "N=Your next Rebirth carries up to 3 heirlooms." in t,
            "and the notes under them: %r" % t)
    h.check(str(card["button"]["__text"]) == "Begin", "its button says Begin")
    t = shown_card("RB|1|100|25|3|1|0|0|0|2||")
    h.check("Heirlooms=None" in t and "Starting hand=Dealt" in t and "Quest history=Kept" in t
            and "mailed" not in t and "New title" not in t and "Every quest pays" not in t,
            "a Wildcard Rebirth with nothing carried says only what is true: %r" % t)
    # A Rebirth that ends a run sends both at once: the second waits its turn.
    h.rt.execute("CloseCard()")
    h.recv("RE|1|80|107|400|Glass|5|3|3|0|||0")
    h.recv("RB|1|100|25|3|1|0|0|0|2||")
    t = str(h.rt.eval("CardText()"))
    h.check("T=Challenge Complete" in t, "the run's card shows first: %r" % t[:40])
    h.rt.execute("CloseCard()")
    t = str(h.rt.eval("CardText()"))
    h.check(card["__shown"] is True and "T=Rebirth 1" in t, "and the Rebirth's when it is closed: %r" % t[:40])
    h.rt.execute("CloseCard()")
    h.check(card["__shown"] is False, "and then nothing is left waiting")
    h.recv(run_state(1, 17, shards=19))
    h.check(CW.runBadge["__shown"] is False and not CW.lifeIcons[1]["__shown"], "no run, no badge, no lives shown")

    # Nemesis has unlimited lives (255 on the wire): one full heart, a death
    # that says the run goes on, and nemeses that hold the experience taken.
    h.recv(run_state(1, 17, run=1, lives=255, lives_max=255))
    h.check(CW.runBadge["__shown"] is True and CW.lifeIcons[1]["gem"]["__shown"] is True
            and not CW.lifeIcons[2]["__shown"],
            "an unlimited run is one full heart, not 255 of them")
    CW.RunTooltip(CW.runBadge)
    tip = [str(g.TIP[i]) for i in range(1, len(g.TIP) + 1)]
    h.check("Lives Unlimited" in tip and "A death never ends this run." in tip,
            "its card says the lives are unlimited: %r" % [t for t in tip if "ives" in t or "death" in t])
    h.recv("RD|255|255|Timber Wolf takes 300 experience, and is now level 22 and elite.")
    arg = str(g.LAST_POPUP_ARG)
    h.check(g.LAST_POPUP == "CW_RUN_DEATH" and "The run goes on." in arg and "255" not in arg,
            "a death on it says the run goes on, with no count: %r" % arg)
    h.recv("RT|1|255|255|1|0|500|0|")
    h.recv("NLB|")
    h.recv("NL|Timber Wolf|the Bloodmad|Marked|2|?|?|Elwynn Forest|41.5|62.0")
    h.recv("NLE|")
    tr = CW.tracker
    h.check([bool(tr["pips"][k]["__shown"]) for k in range(1, 7)] == [False, False, False, False, False, True]
            and tr["pips"][6]["gem"]["__shown"] is True,
            "the tracker shows the one full heart too")
    CW.TrackerTooltip(tr)
    tip = [str(g.TIP[i]) for i in range(1, len(g.TIP) + 1)]
    h.check("Timber Wolf the Bloodmad Marked +2 levels" in tip and "   strengths fight it to learn" in tip
            and "   lives in Elwynn Forest" in tip,
            "the tracker names the nemesis, its title, what is not known yet and where it lives: %r" % tip[-5:])
    h.recv("NLB|")
    h.recv("NL|Timber Wolf|the Bloodmad|Sworn|4|Bloodlust/Ironhide|Brittle|Elwynn Forest|41.5|62.0")
    h.recv("NLE|")
    CW.TrackerTooltip(tr)
    tip = [str(g.TIP[i]) for i in range(1, len(g.TIP) + 1)]
    h.check("   strengths Bloodlust/Ironhide" in tip and "   weakness Brittle" in tip
            and "Timber Wolf the Bloodmad Sworn +4 levels" in tip,
            "what it has learned shows once it is learned: %r" % tip[-5:])

    # The goal: Vengeance and the cap. The tracker counts it, and the
    # badge's card says what finishing asks for.
    h.recv("RT|1|255|255|1|38|500|0|")
    h.check("Vengeance |cffffd10038/500|r" in str(tr["line"]["__text"]),
            "the tracker counts the Vengeance: %r" % str(tr["line"]["__text"]))
    # the line is 200 pixels of small font, about 36 characters; the old
    # "(hover for names)" ran past the frame's edge in game
    seen = re.sub(r"\|c[0-9a-fA-F]{8}|\|r", "", str(tr["line"]["__text"]))
    h.check(len(seen) <= 36 and "hover" not in seen,
            "the nemesis line fits the tracker (%d characters: %r)" % (len(seen), seen))
    CW.TrackerTooltip(tr)
    tip = [str(g.TIP[i]) for i in range(1, len(g.TIP) + 1)]
    h.check("Vengeance 38 of 500" in tip, "and its card does: %r" % tip[-4:])
    # the card shows the rule, never the page's long text: a tooltip line with
    # line breaks in it stops wrapping and runs across the screen
    h.rt.execute("ClasslessWildcard_API.challengesById[1].detail = '~Your nemesis~ It waits. ^ It grows.'")
    CW.TrackerTooltip(tr)
    tip = [str(g.TIP[i]) for i in range(1, len(g.TIP) + 1)]
    h.check(not any("It waits" in t or chr(10) in t for t in tip),
            "the tracker's card leaves the page's text to the page: %r" % [t for t in tip if "wait" in t])
    h.rt.execute("ClasslessWildcard_API.challengesById[1].vengeance = 500")
    CW.RunTooltip(CW.runBadge)
    tip = [str(g.TIP[i]) for i in range(1, len(g.TIP) + 1)]
    h.check("Reach level 80 with 500 Vengeance for" in tip,
            "the badge's card names the Vengeance as the goal: %r" % [t for t in tip if "Reach" in t])
    h.recv("NLB|")
    h.recv("NLE|")
    h.recv(run_state(1, 17, shards=19))

    # Challenges have nothing to do with Rebirth: the picker has no way into
    # one, and at the cap a run cannot start.
    h.recv(run_state(1, 80, rebirths=1, ready=1, price=200, heirlooms=2, shards=40, run_ready=0))
    CW.OpenRebirth()
    h.check(CW.rebirthFly["challenge"] is None, "the Rebirth picker has no challenge button")
    CW.rebirthFly["__shown"] = False
    CW.OpenRuns()
    h.check(runs["back"] is None and runs["close"]["__shown"] is True,
            "no Back button anywhere, only the X in the corner")
    req = str(runs["req"]["__text"])
    h.check("before level 5" in req and "Rebirth" not in req and "gold" not in req,
            "at the cap it says when runs start, and nothing about Rebirth: %r" % req[:120])
    h.check(runs["start"]["__enabled"] is False, "and Start is off")
    h.check(runs["life"]["__enabled"] is True, "forty shards buy the extra life")

    # After a Rebirth the character is at level 1 and starts one like anyone.
    h.recv(run_state(1, 1, rebirths=1, shards=40, run_ready=1))
    CW.RenderRuns()
    h.check(runs["start"]["__enabled"] is True, "a reborn character at level 1 can start a run")
    h.click(runs["rows"][1])
    h.clear_sent()
    CW.AskRun()
    h.check(g.LAST_POPUP == "CW_RUN_CONFIRM", "the plain confirm: %r" % g.LAST_POPUP)
    h.check(popups["CW_RUN_CONFIRM"]["button3"] is None, "with no path to pick")
    popups["CW_RUN_CONFIRM"]["OnAccept"]()
    h.check(h.sent() == ["RUN 1"], "the run carries the challenge alone: %r" % h.sent())
    h.click(runs["close"])
    h.check(runs["__shown"] is False, "the X closes the screen")


def test_reveal_layout(h):
    print("--- reveal: the plate wraps the whole block, buttons hang off the plate")
    CW = h.CW
    reveal = CW.revealFrame
    fx = CW.revealFX

    def run(lines):
        h.rt.execute("""
            local CW = ClasslessWildcard_API
            local tip = ClasslessWildcardScanTip
            local N = %d
            tip.NumLines = function() return N end
            tip.ClearLines = function() end
            tip.SetHyperlink = function() end
            for i = 1, N do
                _G["ClasslessWildcardScanTipTextLeft" .. i] = {
                    GetText = function() return "line " .. i end,
                    GetTextColor = function() return 1, 0.82, 0 end,
                }
                _G["ClasslessWildcardScanTipTextRight" .. i] = { GetText = function() return nil end }
            end
            CW.suppressReveals = false
            CW.pendingHand = nil
            CW.revealQueue = {}
            CW.revealAnim.phase = "idle"
            CW.revealAnim.awaiting = false
            CW.revealFrame:Hide()
            CW.EnqueueReveal({ isTalent = false, entry = 133, spell = 133, rarity = 1, flags = 0 })
        """ % lines)
        for dt in (1.7, 0.05, 0.4):
            h.rt.execute("NOW = NOW + %r" % dt)
            reveal["__scripts"]["OnUpdate"](reveal, dt)

    run(3)
    p = [v for v in fx.panel["__point"].values()]
    h.check(p[0] == "TOP" and p[2] == "CENTER",
            "the plate is placed once, from the reveal's centre (%s)" % p[0])
    top_short, h_short = p[4], fx.panel["__h"]
    h.check(top_short > fx.NAME_Y,
            "and its top edge is ABOVE the name, so the name is inside it (%s > %s)"
            % (top_short, fx.NAME_Y))
    h.check(h_short > fx.PAD * 2, "with real height behind it (%s)" % h_short)

    run(7)
    h.check(fx.panel["__h"] > h_short,
            "a longer tooltip makes a taller plate, not an overflowing one (%s > %s)"
            % (fx.panel["__h"], h_short))
    h.check([v for v in fx.panel["__point"].values()][4] == top_short,
            "the top edge does not move: the block only grows downwards")

    # the buttons hang off the plate, not off whichever text row was last
    h.rt.execute("""
        local CW = ClasslessWildcard_API
        KEEP_ON_PLATE = (CW.revealKeep.__point and CW.revealKeep.__point[2] == CW.revealFX.panel) and 1 or 0
        ROLL_ON_PLATE = (CW.revealReroll.__point and CW.revealReroll.__point[2] == CW.revealFX.panel) and 1 or 0
    """)
    g = h.rt.globals()
    h.check(g.KEEP_ON_PLATE == 1 and g.ROLL_ON_PLATE == 1,
            "Keep and Reroll both anchor to the plate")
    h.check(CW.revealKeep["__w"] == 150 and CW.revealKeep["__h"] == 22,
            "and they are big enough to hit (%sx%s)"
            % (CW.revealKeep["__w"], CW.revealKeep["__h"]))

    # ---- out of charges, the reroll button becomes the way to get one
    reveal["__shown"] = True
    roll = CW.revealReroll

    def st(scrolls, rerolls, level, buy):
        return "S|1|0|0|0|10|%d|%d|5|1|50|%d|1|5000|%d|10|0|20|5" % (
            scrolls, level, rerolls, buy)

    h.recv(st(scrolls=0, rerolls=0, level=40, buy=1))
    h.check(roll.buy is True and "Buy Scroll" in str(roll["__text"]),
            "with nothing left to spend, Reroll becomes Buy Scroll (%s)" % roll["__text"])
    h.check("5000" in str(roll["__text"]), "with the price on it (%s)" % roll["__text"])
    h.check(roll["__enabled"] is not False, "and it is clickable")
    h.clear_sent()
    h.click(roll)
    h.check(h.sent() == ["BUYSCROLL 0"],
            "clicking it buys, and only buys (%s)" % h.sent())

    h.recv(st(scrolls=1, rerolls=0, level=40, buy=1))
    h.check(roll.buy is None and str(roll["__text"]) == "Reroll (1)",
            "the scroll arriving turns it back into a reroll (%s)" % roll["__text"])

    h.recv(st(scrolls=0, rerolls=0, level=40, buy=0))
    h.check(str(roll["__text"]) == "Reroll (0)" and roll["__enabled"] is False,
            "a realm with scroll buying off still shows a dead button (%s)" % roll["__text"])

    h.recv(st(scrolls=0, rerolls=0, level=4, buy=0))
    h.check(str(roll["__text"]) == "Reroll (free)",
            "and below the free-reroll level it costs nothing (%s)" % roll["__text"])

    # ---- a rolled TALENT offers the same stake the build list does
    h.recv(st(scrolls=3, rerolls=2, level=40, buy=1))
    h.rt.execute("""
        local CW = ClasslessWildcard_API
        CW.suppressReveals = false
        CW.revealQueue = {}
        CW.revealAnim.phase = "idle"
        CW.revealAnim.awaiting = false
        CW.revealFrame:Hide()
    """)
    h.recv("RV|T|1500|12345|2|2|0|5")
    for dt in (1.7, 0.05, 0.4):
        h.rt.execute("NOW = NOW + %r" % dt)
        reveal["__scripts"]["OnUpdate"](reveal, dt)
    d = CW.revealAnim.data
    h.check(d is not None and d.maxRank == 5,
            "the reveal knows the talent's ceiling (%s)" % (d and d.maxRank))

    picker = CW.talentRerollFly
    picker["__shown"] = False
    h.clear_sent()
    h.click(roll)
    h.check(picker["__shown"] is True,
            "rerolling a rolled talent from the reveal offers the stake")
    h.check(h.sent() == [], "and sends nothing until the choice is made (%s)" % h.sent())
    h.click(picker.plus)
    h.click(picker.go)
    h.check(h.sent() == ["RRT 1500 1"], "the stake goes out from the reveal too (%s)" % h.sent())
    h.check(CW.revealAnim.awaiting is True,
            "and the reveal holds open for what replaces it")

    # ---- a rolled ABILITY has no rank, so it rerolls straight out
    h.rt.execute("""
        local CW = ClasslessWildcard_API
        CW.revealQueue = {}
        CW.revealAnim.phase = "idle"
        CW.revealAnim.awaiting = false
        CW.revealFrame:Hide()
    """)
    h.recv("RV|A|133|0|0")
    for dt in (1.7, 0.05, 0.4):
        h.rt.execute("NOW = NOW + %r" % dt)
        reveal["__scripts"]["OnUpdate"](reveal, dt)
    picker["__shown"] = False
    h.clear_sent()
    h.click(roll)
    h.check(picker["__shown"] is False and h.sent() == ["RR 133"],
            "an ability reveal rerolls straight out (%s)" % h.sent())

    h.rt.execute("ClasslessWildcard_API.revealFX.HideInfo()")
    reveal["__shown"] = False


def test_lock_window(h):
    print("--- padlocks retire when the free rolls do")
    CW = h.CW
    frame = h.g.ClasslessWildcardFrame
    frame["__shown"] = True

    def rows():
        out = {}
        for i in range(1, 12):
            r = CW.buildRows[i]
            if r is None:
                break
            if r["__shown"]:
                out[str(r.name["__text"])] = r
        return out

    # below the line: the hand can still take a card, so the padlock is there
    h.recv(state(1, level=4, free_reroll=10))
    h.recv("OA|133:0:0:1;686:0:1:1;")
    h.recv("OAE|")
    r = rows()
    locked = [v for k, v in r.items() if "686" in k][0]
    openab = [v for k, v in r.items() if "133" in k][0]
    h.check(CW.LocksMatter() is True, "below the free-roll level the padlocks mean something")
    h.check(openab.lockBtn["__shown"] is True and locked.lockBtn["__shown"] is True,
            "so every ability shows one")
    h.check(locked.actBtn["__shown"] is False, "and a locked one offers no reroll")

    # past it: rerolls are one at a time and chosen, so there is nothing to hold back
    h.recv(state(1, level=10, free_reroll=10))
    h.recv("OA|133:0:0:1;686:0:1:1;")
    h.recv("OAE|")
    r = rows()
    locked = [v for k, v in r.items() if "686" in k][0]
    openab = [v for k, v in r.items() if "133" in k][0]
    h.check(CW.LocksMatter() is False, "at the free-roll level they stop meaning anything")
    h.check(openab.lockBtn["__shown"] is False and locked.lockBtn["__shown"] is False,
            "so the padlock button goes")
    h.check(locked.actBtn["__shown"] is True,
            "and even a card the server has not caught up on can be rerolled")

    frame["__shown"] = False


def test_talent_reroll(h):
    print("--- talent reroll: trade it away, or stake scrolls on its rank")
    CW, g = h.CW, h.g
    frame = g.ClasslessWildcardFrame
    fly = CW.talentRerollFly
    frame["__shown"] = True

    def rows():
        out = {}
        for i in range(1, 12):
            r = CW.buildRows[i]
            if r is None:
                break
            if r["__shown"]:
                out[str(r.name["__text"])] = r
        return out

    # a Wildcard hero holding one talent at 2 of 5, with scrolls in the bag.
    # fields 17-19 are the stake terms: 0% base, 20 a scroll, 5 at most
    h.recv("S|1|0|0|0|10|3|40|5|1|50|2|1|5000|1|10|0|20|5")
    h.check(CW.state.tuPerScroll == 20 and CW.state.tuMaxScrolls == 5,
            "the stake terms come from the server (%s per scroll, %s max)"
            % (CW.state.tuPerScroll, CW.state.tuMaxScrolls))
    h.check(CW.TalentUpgradeOdds(0) == 0 and CW.TalentUpgradeOdds(2) == 40
            and CW.TalentUpgradeOdds(9) == 100,
            "odds are base plus per-scroll, capped at 100 (%s)" % CW.TalentUpgradeOdds(2))

    h.recv("OA|")
    h.recv("OAE|")
    h.recv("OT|1500:12345:2:2:5;")
    h.recv("OTE|")
    row = list(rows().values())[0]

    # ---- the die opens the choice rather than firing straight away
    h.clear_sent()
    h.click(row.actBtn)
    h.check(fly["__shown"] is True, "the reroll die asks first, it does not just trade it away")
    h.check(h.sent() == [], "and nothing is sent until the choice is made (%s)" % h.sent())
    h.check("keep" in str(fly.body["__text"]), "the panel explains what a stake buys")

    # ---- staking is bounded by what you hold and by the server's maximum
    for _ in range(9):
        h.click(fly.plus)
    h.check(fly.scrolls == 3, "you cannot stake more scrolls than you own (%s)" % fly.scrolls)
    h.check("60%" in str(fly.stake["__text"]),
            "three scrolls reads as 60%% (%s)" % fly.stake["__text"])
    h.click(fly.minus)
    h.check(fly.scrolls == 2 and "40%" in str(fly.stake["__text"]),
            "and the odds follow the count down (%s)" % fly.stake["__text"])

    h.clear_sent()
    h.click(fly.go)
    h.check(h.sent() == ["RRT 1500 2"], "the stake goes with the reroll (%s)" % h.sent())
    h.check(fly["__shown"] is False, "and the panel closes")

    # ---- a plain reroll still costs nothing extra
    h.click(row.actBtn)
    h.clear_sent()
    h.click(fly.go)
    h.check(h.sent() == ["RRT 1500 0"], "staking nothing sends a plain reroll (%s)" % h.sent())

    # ---- a maxed talent has no rank to win, so it never asks
    h.recv("OT|1500:12345:2:5:5;")
    h.recv("OTE|")
    row = list(rows().values())[0]
    fly["__shown"] = False
    h.clear_sent()
    h.click(row.actBtn)
    h.check(fly["__shown"] is False and h.sent() == ["RRT 1500 0"],
            "a maxed talent rerolls straight out, with no stake offered (%s)" % h.sent())

    # ---- with NO scrolls it still opens, so the mechanic is discoverable by
    #      the people who have not bought any yet
    h.recv("S|1|0|0|0|10|0|40|5|1|50|2|1|5000|1|10|0|20|5")
    h.recv("OT|1500:12345:2:2:5;")
    h.recv("OTE|")
    row = list(rows().values())[0]
    fly["__shown"] = False
    h.clear_sent()
    h.click(row.actBtn)
    h.check(fly["__shown"] is True, "with no scrolls it still asks, rather than hiding the option")
    h.check("20%" in str(fly.stake["__text"]),
            "and says what one scroll would buy (%s)" % fly.stake["__text"])
    h.check(fly.plus["__enabled"] is False,
            "with nothing to stake, + is disabled rather than missing")
    h.clear_sent()
    h.click(fly.go)
    h.check(h.sent() == ["RRT 1500 0"], "and it still rerolls plainly (%s)" % h.sent())

    # ---- a server that does not offer staking asks nothing
    h.recv("S|1|0|0|0|10|3|40|5|1|50|2|1|5000|1|10")
    h.recv("OT|1500:12345:2:2:5;")
    h.recv("OTE|")
    row = list(rows().values())[0]
    fly["__shown"] = False
    h.clear_sent()
    h.click(row.actBtn)
    h.check(fly["__shown"] is False and h.sent() == ["RRT 1500 0"],
            "a server that sends no stake terms gets a plain reroll (%s)" % h.sent())

    frame["__shown"] = False


def test_resource_bars(h):
    print("--- resource bars: sections, centring, and where you left them")
    CW = h.CW
    bars = h.g.ClasslessWildcardBars

    def xy(obj):
        """(x, y) out of a recorded SetPoint, either arity."""
        p = obj["__point"]
        if p is None:
            return None
        a = [v for v in p.values()]
        if len(a) == 3:
            return a[1], a[2]
        if len(a) == 5:
            return a[3], a[4]
        return None

    # ---- the pools on their own
    h.rt.execute("""
        local CW = ClasslessWildcard_API
        CW.state.universalResources = 1
        CW.state.runes = nil
        CW.state.runicMax = 0
        ClasslessWildcardDB = ClasslessWildcardDB or {}
        ClasslessWildcardDB.hideBars = false
        ClasslessWildcardDB.barsLocked = nil
        ClasslessWildcardBars.flashes = nil
        CW.UpdateBarsVisibility()
    """)
    h.check(bars["__shown"] is True, "the frame is up once the server says universal resources are on")
    pools = [CW.powerBars[i] for i in (1, 2, 3)]
    h.check(all(b["__w"] == 146 for b in pools),
            "every pool spans the frame's content width (%s)" % [b["__w"] for b in pools])
    h.check([xy(b) for b in pools] == [(7, -7), (7, -24), (7, -41)],
            "and they stack from the top inset (%s)" % [xy(b) for b in pools])
    h.check(bars["__h"] == 63, "frame height is exactly the three pools (%s)" % bars["__h"])
    h.check(bars.divider["__shown"] is False, "no divider while there is nothing to divide")
    # combo points are Blizzard's (ComboFrame on the target frame, opened to
    # every class by the client patch): the bars draw no row for them, and no
    # setting offers one
    h.check(h.rt.eval("ClasslessWildcard_API.comboDots") is None
            and h.rt.eval("ClasslessWildcardBars.comboMouse") is None,
            "the bars draw no combo point row")

    # ---- runes: the Death Knight block, sized from the client's own frame
    h.recv("RU|30|100|0,1|0,1|1,0|1,1|2,1|2,0")
    pips = [CW.runePips[i] for i in range(1, 7)]
    h.check(bars.divider["__shown"] is True, "a hairline separates the pools from the runes")
    h.check(len(list(bars.flashes.values())) == 4, "each rune that came up flashed (%d)"
            % len(list(bars.flashes.values())))

    # ---- the flashes fade out on their own; the tick lives on its own frame,
    #      because the bar frame hides itself when it has nothing to draw
    tick = CW.barsTicker
    tick["__scripts"]["OnUpdate"](tick, 0.5)
    h.check(len(list(bars.flashes.values())) == 0, "and faded out again")
    h.check(pips[0].flash["__alpha"] == 0, "leaving nothing behind")
    rxs = [xy(p.frame)[0] for p in pips]
    h.check(all(p.frame["__shown"] for p in pips), "all six runes drawn")
    h.check(rxs == [16, 38, 60, 82, 104, 126], "the rune row is centred too (%s)" % rxs)
    h.check(160 - (rxs[-1] + 18) == rxs[0], "same margin either side (%d)" % (160 - (rxs[-1] + 18)))
    h.check(pips[0].rune["__w"] == 24 and pips[0].ring["__w"] == 24,
            "rune and ring are the same size, so the ring sits ON the rune (%s/%s)"
            % (pips[0].rune["__w"], pips[0].ring["__w"]))
    h.check(round(pips[0].rune["__alpha"], 2) == 1 and round(pips[2].rune["__alpha"], 2) == 0.3,
            "a recharging rune is dimmed, not hidden (%s)" % pips[2].rune["__alpha"])
    h.check(bars.runesReady == 4, "the count for the tooltip is right (%s)" % bars.runesReady)

    # ---- runic power lines up with the pools above it
    runic = CW.runicBar
    h.check(runic["__shown"] is True and runic["__w"] == 146 and xy(runic)[0] == 7,
            "runic power matches the pools' width and inset (%s at %s)"
            % (runic["__w"], xy(runic)))
    h.check(str(runic.label["__text"]) == "Runic Power: 30/100",
            "and carries its value like they do (%s)" % runic.label["__text"])

    # ---- everything at once, in order, with no gaps left over
    ys = dict(pool=xy(pools[2])[1], rune=xy(pips[0].frame)[1], runic=xy(runic)[1])
    h.check(ys["pool"] > ys["rune"] > ys["runic"],
            "pools, then runes, then runic power (%s)" % ys)
    h.check(bars["__h"] == 117, "and the frame is exactly as tall as its contents (%s)" % bars["__h"])

    # ---- runes gone: back to just the pools
    h.recv("RU|0|0|-|-|-|-|-|-")
    h.check(CW.runePips[1].frame["__shown"] is False and CW.runicBar["__shown"] is False,
            "a character with no runes carries no rune row")
    h.check(bars["__h"] == 63, "and the frame is back to its three pools (%s)" % bars["__h"])

    # ---- where you left it
    h.rt.execute("""
        ClasslessWildcardDB.barsPos = nil
        ClasslessWildcardBars.dragging = nil
        ClasslessWildcard_API.BarsDragStart()
        ClasslessWildcard_API.BarsDragStop()
    """)
    pos = h.g.ClasslessWildcardDB.barsPos
    h.check(pos is not None and str(pos.point) == "CENTER", "dragging it writes the position down")
    h.rt.execute('SlashCmdList["CLASSLESSWILDCARDBARS"]("reset")')
    h.check(h.g.ClasslessWildcardDB.barsPos is None, "/cwbars reset forgets it again")

    h.rt.execute("""
        SlashCmdList["CLASSLESSWILDCARDBARS"]("lock")
        ClasslessWildcardBars.dragging = nil
        ClasslessWildcard_API.BarsDragStart()
    """)
    h.check(h.g.ClasslessWildcardDB.barsLocked is True and bars.dragging is None,
            "/cwbars lock refuses the drag")
    h.rt.execute('SlashCmdList["CLASSLESSWILDCARDBARS"]("unlock"); ClasslessWildcard_API.BarsDragStart()')
    h.check(bars.dragging is True, "/cwbars unlock hands it back")

    h.rt.execute('SlashCmdList["CLASSLESSWILDCARDBARS"]("hide")')
    h.check(bars["__shown"] is False, "/cwbars hide puts it away")
    h.rt.execute('SlashCmdList["CLASSLESSWILDCARDBARS"]("show")')
    h.check(bars["__shown"] is True, "/cwbars show brings it back")


def test_settings(h):
    print("--- settings: choosing which resource rows to draw")
    CW = h.CW
    bars = h.g.ClasslessWildcardBars

    def box(key):
        for i in range(1, 20):
            c = CW.settingsChecks[i]
            if c is None:
                break
            if str(c.rowKey) == key:
                return c
        raise AssertionError("no checkbox for %r" % key)

    def toggle(key, on):
        c = box(key)
        c["__checked"] = on
        c["__scripts"]["OnClick"](c)

    h.rt.execute("""
        local CW = ClasslessWildcard_API
        ClasslessWildcardDB = ClasslessWildcardDB or {}
        ClasslessWildcardDB.barsOff = nil
        ClasslessWildcardDB.hideBars = nil
        ClasslessWildcardDB.barsLocked = nil
        CW.state.universalResources = 1
        CW.state.runes = nil
        CW.state.runicMax = 0
        CW.UpdateBarsVisibility()
    """)

    # ---- the panel opens, and it opens showing the truth
    h.click(CW.settingsBtn)
    h.check(CW.setFly["__shown"] is True, "the Settings button opens the panel")
    h.check(CW.helpFly["__shown"] is False and CW.statFly["__shown"] is False,
            "and closes the other flyouts, as they close it")
    h.check(all(box(k)["__checked"] is True
                for k in ("mana", "rage", "energy", "runes", "runic")),
            "a saved file with no settings in it starts with every row on")
    keys = [str(CW.settingsChecks[i].rowKey) for i in range(1, 20) if CW.settingsChecks[i] is not None]
    h.check("runic" in keys and "combo" not in keys,
            "and none of them is a combo point row: those are Blizzard's (%s)" % keys)

    # ---- one pool off
    toggle("rage", False)
    h.check(CW.powerBars[2]["__shown"] is False, "unticking Rage drops the rage bar")
    h.check(CW.powerBars[1]["__shown"] is True and CW.powerBars[3]["__shown"] is True,
            "and leaves the other two alone")
    h.check(bars["__h"] == 46, "the frame closes up behind it (%s)" % bars["__h"])
    h.check(h.g.ClasslessWildcardDB.barsOff.rage is True, "the choice is written down")

    # ---- and back on
    toggle("rage", True)
    h.check(CW.powerBars[2]["__shown"] is True and bars["__h"] == 63, "and ticking it returns it")
    h.check(h.g.ClasslessWildcardDB.barsOff.rage is None,
            "an on row is stored by absence, not by a false")

    # ---- runes and runic power are separate rows
    h.recv("RU|30|100|0,1|0,1|1,0|1,1|2,1|2,0")
    h.check(CW.runePips[1].frame["__shown"] is True and CW.runicBar["__shown"] is True,
            "both DK rows show by default")
    toggle("runes", False)
    h.check(CW.runePips[1].frame["__shown"] is False, "unticking Runes drops the six pips")
    h.check(CW.runicBar["__shown"] is True, "and keeps runic power, which is its own row")
    h.check(bars["__h"] == 89, "runic power moves up into the space (%s)" % bars["__h"])
    h.check(bars.divider["__shown"] is True, "and takes over the section rule")
    toggle("runic", False)
    h.check(CW.runicBar["__shown"] is False and bars["__h"] == 63,
            "unticking Runic Power too leaves just the pools (%s)" % bars["__h"])
    h.check(bars.divider["__shown"] is False, "with no rule left over")
    toggle("runes", True)
    toggle("runic", True)
    h.check(bars["__h"] == 117, "both back on restores the block (%s)" % bars["__h"])

    # ---- turning everything off is the same as turning the frame off
    for k in ("mana", "rage", "energy", "runes", "runic"):
        toggle(k, False)
    h.check(bars["__shown"] is False, "with nothing left to draw the frame goes away")
    h.check(h.g.ClasslessWildcardDB.hideBars is None,
            "without pretending the player switched the frame off")

    # the tick lives elsewhere, so the frame can come back on its own
    toggle("mana", True)
    tick = CW.barsTicker
    tick["__scripts"]["OnUpdate"](tick, 0.5)
    h.check(bars["__shown"] is True, "and comes back the moment a row is ticked again")
    for k in ("rage", "energy", "runes", "runic"):
        toggle(k, True)

    # ---- the frame's own two boxes
    toggle("frame", False)
    h.check(bars["__shown"] is False and h.g.ClasslessWildcardDB.hideBars is True,
            "Show the bars is the same switch as /cwbars")
    toggle("frame", True)
    h.check(bars["__shown"] is True, "and back")

    toggle("lock", True)
    h.rt.execute("ClasslessWildcardBars.dragging = nil; ClasslessWildcard_API.BarsDragStart()")
    h.check(bars.dragging is None, "Lock in place refuses the drag")
    toggle("lock", False)

    # ---- the panel reads the settings back, it does not remember them
    h.rt.execute('SlashCmdList["CLASSLESSWILDCARDBARS"]("lock"); ClasslessWildcard_API.RenderSettings()')
    h.check(box("lock")["__checked"] is True, "a lock set by /cwbars shows up ticked here")
    h.rt.execute('SlashCmdList["CLASSLESSWILDCARDBARS"]("unlock"); ClasslessWildcard_API.RenderSettings()')
    h.check(box("lock")["__checked"] is False, "and unticked again")

    # ---- Disable Auto Shot: the server keeps it, the box shows what it says
    auto = CW.setFly["autoShotCheck"]
    h.check(auto["__checked"] is not True, "Auto Shot is on by default, the box is clear")
    h.clear_sent()
    auto["__checked"] = True
    h.click(auto)
    h.check(h.sent()[-1] == "AUTOSHOT 1", "ticking it asks the server to take Auto Shot away: %r" % h.sent()[-1:])
    # field 33 of the state is the server's answer; the open panel follows it
    h.recv(run_state(0, 20) + "|0||1")
    h.check(auto["__checked"] is True, "the server's state ticks the box")
    auto["__checked"] = False
    h.click(auto)
    h.check(h.sent()[-1] == "AUTOSHOT 0", "unticking it asks for Auto Shot back: %r" % h.sent()[-1:])
    h.recv(run_state(0, 20) + "|0||0")
    h.check(auto["__checked"] is not True, "and the state clears the box")

    h.click(CW.settingsBtn)
    h.check(CW.setFly["__shown"] is False, "clicking Settings again closes it")


# Every strata WoW draws, lowest first. UIParent is MEDIUM, so anything that
# never states one lands there -- which is what put the resource bars and the
# minimap buttons level with the panel, and a tie goes to whatever was created
# last.
STRATA = ["BACKGROUND", "LOW", "MEDIUM", "HIGH", "DIALOG", "FULLSCREEN",
          "FULLSCREEN_DIALOG", "TOOLTIP"]


def test_paperdoll(h):
    """The stock character sheet, told in this realm's own numbers."""
    print("--- character sheet: the stock stat rows carry the module's tooltip")
    CW, rt = h.CW, h.rt
    # CreateFrame, not Stub: Stub is a local of the stub chunk and a later
    # execute() would get the auto-stub the _G metatable makes for any unknown
    # capitalised global, which carries no name
    rt.execute("""
        CW_REGEN = CreateFrame("Frame", "CW_REGEN")
        CW_REGENStatText = CreateFrame("FontString", "CW_REGENStatText")
    """)
    h.recv(state(0, level=80))

    def draw(index="PLAYERSTAT_BASE_STATS"):
        rt.execute('UpdatePaperdollStats("PlayerStatFrameLeft", "%s")' % index)

    def hover(row):
        rt.execute("PaperDollStatTooltip(PlayerStatFrameLeft%d)" % row)
        return str(rt.eval("TipText()"))

    # ---- before the rates arrive, Blizzard's sheet is left as it is, except
    # for the one thing UnitHasMana threw away
    rt.execute("ClasslessWildcard_API.state.universalResources = 1")
    rt.execute("ClasslessWildcard_API.stats.have = nil")  # no ST packet yet
    draw()
    tip = hover(4)
    h.check("Stat 4" in tip and "mana pool by 1190" in tip and "Each point" not in tip,
            "with no rates yet the stock tooltip stands, with its mana line repaired (%s)" % tip)

    # ---- the rates land: universal stats on, AP/agi 1, RAP/agi 1, SP/int 0.5,
    # melee AP/str 2, melee AP/agi 1, ranged AP/agi 0, crit/agi 0,
    # spell crit/int 0.006, mp5/spi 0.473, hp5/spi 0.31
    # ... and the last two are the character's real mana regen per 5 sec,
    # not casting and casting, off the server's own field
    h.recv("ST|162|3|1|0|0|0|0|0|1|1|1|1|0.5|2|1|0|0|0.006|0.473|0.31|44.8|0")
    draw()
    tip = hover(4)

    # the module's own tooltip, the same one its Stats panel shows: what the
    # stat is, what a point buys HERE, the total, and everything that total is
    # worth -- not one line of Blizzard's
    h.check("Mana, spell power" in tip, "the row explains the stat (%s)" % tip)
    h.check("Each point" in tip and "spell power (past your first 10 Intellect)" in tip,
            "and what a point of it buys on this realm (%s)" % tip)
    h.check("Total Intellect 98" in tip, "and the character's total (%s)" % tip)
    for want in ("+1190 mana", "+44 spell power", "+0.59% spell critical strike"):
        h.check(want in tip, "and every effect that total is worth: %s" % want)

    # 0.006 per point is the chassis' own gtChanceToSpellCrit ratio, so 98 Int
    # is 0.59%. The client says 3.92%, of which 3.34 is the class's flat base
    # out of gtChanceToSpellCritBase and none of it comes from Intellect.
    h.check("3.92" not in tip,
            "with the class's flat crit base no longer counted as Intellect's")

    # Agility carries the module's melee AP and armour in the same tooltip
    tip2 = hover(2)
    # 1 melee AP per point from the chassis plus 1 from the module is 2, so 98
    # Agility is +196 melee attack power -- a number the stock sheet cannot
    # reach, since half of it is the module's
    h.check("Total Agility 98" in tip2 and "+196 melee attack power" in tip2
            and "+98 ranged attack power" in tip2 and "+196 armor" in tip2,
            "Agility too, both halves of its attack power, and armour (%s)" % tip2)

    # ---- the same six frames become Melee next, and row 3 must stop
    # answering as Stamina
    draw("PLAYERSTAT_MELEE_COMBAT")
    tip3 = hover(3)
    h.check("Attack Power" in tip3 and "Total Stamina" not in tip3,
            "a row reused for Attack Power stops answering as a stat (%s)" % tip3)

    # ---- Mana Regen. The client reads a field indexed by the power bar it is
    # SHOWING and the core writes only the mana slot, so GetManaRegen returns 0
    # for a Hero showing rage. The server sends the real figure instead.
    rt.execute("function GetManaRegen() return 0, 0 end")
    rt.execute("PaperDollFrame_SetManaRegen(CW_REGEN)")
    h.check(str(rt.eval("CW_REGENStatText.__text")) == "44",
            "Mana Regen shows the server's own number, not the client's blind 0 (%s)"
            % rt.eval("CW_REGENStatText.__text"))
    h.check("Mana regen 44, 0" in str(rt.eval("CW_REGEN.tooltip2")),
            "and the tooltip agrees with it (%s)" % rt.eval("CW_REGEN.tooltip2"))

    # with no figure from either side, Blizzard's N/A stands: it is a better
    # answer than a confident "0 mana regenerated every 5 sec"
    rt.execute("ClasslessWildcard_API.stats.mp5 = 0")
    rt.execute("ClasslessWildcard_API.stats.mp5Casting = 0")
    rt.execute("PaperDollFrame_SetManaRegen(CW_REGEN)")
    h.check(str(rt.eval("CW_REGENStatText.__text")) == "N/A"
            and rt.eval("CW_REGEN.tooltip2") is None,
            "and stays N/A rather than claiming zero when nobody has one (%s / %s)"
            % (rt.eval("CW_REGENStatText.__text"), rt.eval("CW_REGEN.tooltip2")))
    rt.execute("ClasslessWildcard_API.stats.mp5 = 44.8")
    rt.execute("function GetManaRegen() return 40.0, 12.0 end")

    # dodge has no per-point rate to quote -- the core runs Agility through
    # class and level diminishing returns -- so the line carries where the
    # character stands instead of the bare word it used to be
    h.check("dodge (12.35% total)" in tip2,
            "and dodge carries a number rather than being a bare word (%s)" % tip2)

    # ---- a tamed beast inherits from its owner, and the stock UI hides that
    # from anyone whose class is not Warlock or Hunter
    rt.execute("CW_RANGED = CreateFrame(\"Frame\", \"CW_RANGED\")")
    rt.execute("PaperDollFrame_SetRangedAttackPower(CW_RANGED)")
    h.check("pet" not in str(rt.eval("CW_RANGED.tooltip2")),
            "with no pet the Ranged Attack Power row is left alone (%s)"
            % rt.eval("CW_RANGED.tooltip2"))

    rt.execute("PET_HAPPY = 3")           # happiness answers only for a tamed beast
    rt.execute("PaperDollFrame_SetRangedAttackPower(CW_RANGED)")
    ranged = str(rt.eval("CW_RANGED.tooltip2"))
    # spell_hun_generic_scaling: 22% of the owner's ranged AP, and 12.87% of it
    # as spell power. NOT the client's HUNTER_PET_BONUS, which this core does
    # not use -- its Stamina share is 0.3 where the server gives 45%.
    h.check("attack power by 220" in ranged and "spell damage by 128" in ranged,
            "and with one it carries the server's own shares (%s)"
            % ranged.replace(chr(10), " / "))

    draw()                                # back to Base Stats for the Stamina row
    tipS = hover(3)
    h.check("+44 pet Stamina" in tipS,
            "Stamina says what the pet takes from it, at the core's 45%% (%s)" % tipS)
    rt.execute("PET_HAPPY = false")

    # ---- the rates are fetched at login, not the first time the Stats panel
    # is opened: a character sheet opened before that showed Blizzard's own
    del h.g.SENT[1:]
    h.events["__scripts"]["OnEvent"](h.events, "PLAYER_ENTERING_WORLD")
    sent = [str(x) for x in h.g.SENT.values()]
    h.check("STATS" in sent, "entering the world asks for the stat rates (%s)" % sent)

    # ---- a character the module leaves alone keeps the stock sheet exactly
    rt.execute("ClasslessWildcard_API.state.universalResources = 0")
    draw()
    tip4 = hover(4)
    h.check("Each point" not in tip4 and "Stat 4" in tip4,
            "and a character with no shared pools sees Blizzard's own (%s)" % tip4)
    rt.execute("ClasslessWildcard_API.state.universalResources = 1")


def test_stats_refresh(h):
    """The Stats page follows a level-up, an Apply and the live totals."""
    print("--- stats: refreshes on level-up, after Apply, and keeps edits through a refresh")
    CW, g = h.CW, h.g
    ev = lambda *a: h.events["__scripts"]["OnEvent"](h.events, *a)
    h.recv(state(0, level=10))
    h.recv("ST|4|4|1|0|0|0|0|0|1|1|1|1|0.5|2|0|1|0|0|0|0")
    CW.statFly["__shown"] = True
    CW.RenderStats()
    h.check("|cff00ff004|r of 4 unspent" in str(CW.statTitle["__text"]), "four points to place")

    # a level-up asks the server for the new budget
    h.clear_sent()
    ev("PLAYER_LEVEL_UP", 11)
    h.check("STATS" in h.sent(), "PLAYER_LEVEL_UP asks for the stats (%s)" % h.sent())
    h.recv("ST|10|10|1|0|0|0|0|0|1|1|1|1|0.5|2|0|1|0|0|0|0")
    h.check("|cff00ff0010|r of 10 unspent" in str(CW.statTitle["__text"]),
            "and the page shows the new budget (%s)" % CW.statTitle["__text"])
    h.check(str(CW.statsBtn["__text"]) == "Stats (10)", "the button too (%s)" % CW.statsBtn["__text"])

    # an edit waiting on Apply survives another refresh
    row = CW.statRows[1]
    row.plus["__scripts"]["OnClick"](row.plus)
    row.plus["__scripts"]["OnClick"](row.plus)
    h.recv("ST|10|10|1|0|0|0|0|0|1|1|1|1|0.5|2|0|1|0|0|0|0")
    h.check(str(row.count["__text"]) == "2" and "|cff00ff008|r of 10" in str(CW.statTitle["__text"]),
            "two points placed and not applied are still there after a refresh")

    # Apply: the server's reply lands first, the totals after
    h.clear_sent()
    CW.statApply["__scripts"]["OnClick"](CW.statApply)
    h.check("STATSETALL 2 0 0 0 0" in h.sent(), "Apply sends the allocation (%s)" % h.sent())
    h.recv("ST|10|8|1|2|0|0|0|0|1|1|1|1|0.5|2|0|1|0|0|0|0")
    h.check(str(row.count["__text"]) == "2" and CW.statApply["__enabled"] is False,
            "after the reply the card shows the applied points and nothing waits on Apply")
    before = str(row.label["__text"])
    h.rt.execute("_G.__oldUnitStat = UnitStat; UnitStat = function(u, i) if i == 1 then return 4321, 4321, 0, 0 end return 98, 98, 0, 0 end")
    ev("UNIT_STATS", "target")
    h.check(str(row.label["__text"]) == before, "another unit's stats do not redraw the page (%s)" % row.label["__text"])
    ev("UNIT_STATS", "player")
    h.check("4321" in str(row.label["__text"]), "the player's new totals redraw it (%s)" % row.label["__text"])
    h.rt.execute("UnitStat = _G.__oldUnitStat")
    CW.statFly["__shown"] = False


def test_nemesis_border(h):
    """A nemesis is one creature: the elite border goes on it alone, by GUID."""
    print("--- nemesis: the elite border for your nemesis, and for nothing else of its kind")
    border = lambda f: str(h.rt.eval("(%s.borderTexture.__tex or {})[1] or ''" % f)).rsplit("\\", 1)[-1]
    glow_h = lambda: h.rt.eval("TargetFrame.threatIndicator.__h")
    nemesis, sibling = "0xF130000B8D0012AB", "0xF130000B8D0012AC"
    h.rt.execute("UNITS.target = { guid = '%s', class = 'normal' }" % nemesis)
    h.rt.execute("TargetFrame_CheckClassification(TargetFrame)")
    h.check(border("TargetFrame") == "UI-TargetingFrame", "before any mark: the plain border (%s)" % border("TargetFrame"))

    h.recv("NG|" + nemesis)
    h.check(border("TargetFrame") == "UI-TargetingFrame-Rare-Elite",
            "marked while targeted: the rare elite border at once (%s)" % border("TargetFrame"))
    h.rt.execute("TargetFrame_CheckClassification(TargetFrame)")
    h.check(border("TargetFrame") == "UI-TargetingFrame-Rare-Elite",
            "the client's own pass keeps it rare elite (%s)" % border("TargetFrame"))
    h.check(glow_h() == 112, "and the threat glow takes the elite shape (%s)" % glow_h())

    h.rt.execute("UNITS.target.guid = '%s'; TargetFrame_CheckClassification(TargetFrame)" % sibling)
    h.check(border("TargetFrame") == "UI-TargetingFrame",
            "another creature of the same kind keeps the plain border (%s)" % border("TargetFrame"))
    h.check(glow_h() == 93, "and the plain threat glow (%s)" % glow_h())

    h.rt.execute("UNITS.target = { guid = '%s', class = 'rare' }; TargetFrame_CheckClassification(TargetFrame)" % nemesis)
    h.check(border("TargetFrame") == "UI-TargetingFrame-Rare-Elite",
            "a rare nemesis wears the rare elite border (%s)" % border("TargetFrame"))
    h.recv("NG|")
    h.check(border("TargetFrame") == "UI-TargetingFrame-Rare",
            "the mark lifted: back to the client's own rare border (%s)" % border("TargetFrame"))
    h.check(glow_h() == 112, "with the glow the client gives a rare border (%s)" % glow_h())

    h.rt.execute("UNITS.target = { guid = '%s', class = 'elite' }; TargetFrame_CheckClassification(TargetFrame)" % sibling)
    h.recv("NG|" + nemesis)
    h.check(border("TargetFrame") == "UI-TargetingFrame-Elite", "a real elite is left as it is (%s)" % border("TargetFrame"))

    h.rt.execute("UNITS.focus = { guid = '%s', class = 'normal' }; TargetFrame_CheckClassification(FocusFrame, true)" % nemesis)
    h.check(border("FocusFrame") == "UI-TargetingFrame",
            "a small focus frame, which the client forces plain, stays plain (%s)" % border("FocusFrame"))
    h.rt.execute("TargetFrame_CheckClassification(FocusFrame)")
    h.check(border("FocusFrame") == "UI-TargetingFrame-Rare-Elite", "a full focus frame is rare elite (%s)" % border("FocusFrame"))
    h.recv("NG|")
    h.rt.execute("UNITS.target = nil; UNITS.focus = nil")


def test_nemesis_slain(h):
    """A nemesis slain: a banner that slams in, two sounds, and leaves on its own."""
    print("--- nemesis slain: the banner, its lines, its sounds, and its exit")
    h.rt.execute("SOUNDS = {}")
    h.recv("NK|Diseased Timber Wolf|840|1200|24|62|500|991004")
    # rawget: touching an unknown CapitalCase global makes the harness invent a
    # stub frame, which passed this check with no banner at all
    b = h.rt.eval("rawget(_G, 'ClasslessWildcardNemesisBanner')")
    h.check(b is not None and b["__shown"] is True, "the banner shows on NK")
    if b is None:
        return
    h.check(b["__mouse"] is False, "and takes no mouse, so it never blocks a click")
    h.check(str(b.title["__text"]) == "Nemesis Slain" and str(b.name["__text"]) == "Diseased Timber Wolf",
            "it names the kill and the creature: %r / %r" % (b.title["__text"], b.name["__text"]))
    h.check(str(b.xp["__text"]) == "+840 experience returned    +1200 bonus",
            "it shows what came back and the bonus: %r" % b.xp["__text"])
    h.check(str(b.head["__text"]) == "+24 Vengeance    62 of 500", "and the Vengeance: %r" % b.head["__text"])
    h.check(str(b.trophy["__text"]) == "Trophy of Ironhide II", "and the trophy it dropped: %r" % b.trophy["__text"])
    snd = lambda: [str(x) for x in h.rt.globals().SOUNDS.values()]
    h.check(any("G_GongTroll01" in s for s in snd()), "the gong sounds at once: %s" % snd())
    tick = b["__scripts"]["OnUpdate"]
    tick(b, 0.1)
    h.check(not any("Bloodlust" in s for s in snd()), "the war cry waits for the slam")
    h.check(b["__scale"] is None or float(b["__scale"]) > 1.0, "mid-slam it is still oversized (%s)" % b["__scale"])
    tick(b, 0.3)
    h.check(any("Bloodlust" in s for s in snd()), "then the war cry: %s" % snd())
    h.check(float(b["__scale"]) == 1.0, "and it has landed at full size (%s)" % b["__scale"])
    for _ in range(60):
        tick(b, 0.1)
    h.check(b["__shown"] is False, "it leaves on its own after a few seconds")
    # a vendetta sworn: the same banner, its own words and sounds
    b["__shown"] = False
    h.rt.execute("SOUNDS = {}")
    h.recv("NV|Diseased Timber Wolf|9|Bloodsworn")
    h.check(b["__shown"] is True and str(b.title["__text"]) == "Vendetta Sworn"
            and str(b.name["__text"]) == "Diseased Timber Wolf, Bloodsworn"
            and str(b.xp["__text"]) == "A level 9 rare elite in a blood fury" and str(b.trophy["__text"]) == "",
            "NV shows the oath: %r / %r / %r" % (b.title["__text"], b.name["__text"], b.xp["__text"]))
    h.check(any("Event_wardrum_ogre" in s for s in snd()) and not any("MarkofBlood" in s for s in snd()),
            "war drums at once: %s" % snd())
    tick(b, 0.4)
    h.check(any("MarkofBlood" in s for s in snd()) and not any("Bloodlust" in s for s in snd()),
            "then Mark of Blood's cry, not the kill's: %s" % snd())
    for _ in range(60):
        tick(b, 0.1)
    h.check(b["__shown"] is False, "and it leaves on its own")
    h.recv("NK|Murloc Forager|0|300|9|71|500|0")
    h.check(str(b.xp["__text"]) == "+300 experience for the kill" and str(b.trophy["__text"]) == "",
            "a nemesis that took nothing and dropped nothing: %r / %r" % (b.xp["__text"], b.trophy["__text"]))
    b["__shown"] = False


def test_nemesis_titles_and_charms(h):
    """A nemesis's title on the target frame and tooltip; trophy and charm tooltips; map pins."""
    print("--- nemesis titles, trophy and charm tooltips, and the map pins")
    NL = chr(10)
    fmt = str(h.rt.eval('ClasslessWildcard_API.FormatChallengeText("~Your nemesis~ It waits. ^ It grows. ^ ~The kill~ Kill it.")'))
    h.check(fmt == "|cffffd100Your nemesis|r" + NL + "It waits." + NL + NL + "It grows." + NL + NL + "|cffffd100The kill|r" + NL + "Kill it.",
            "long challenge text breaks into paragraphs under gold headings: %r" % fmt)
    nemesis = "0xF130001234000042"
    h.rt.execute("UNITS.target = { guid = '%s', class = 'normal' }" % nemesis)
    h.recv("NG|%s=the Bloodmad" % nemesis)
    title = h.rt.eval("TargetFrame.cwTitle")
    h.check(title is not None and str(title["__text"]) == "<the Bloodmad>" and title["__shown"] is True,
            "the target frame shows its title: %r" % (title and title["__text"]))
    holder = h.rt.eval("TargetFrame.cwTitleHolder")
    h.check(holder is not None and int(holder["__level"] or 0) > int(h.rt.eval("TargetFrame:GetFrameLevel()") or 0),
            "the title sits on its own frame above the target frame, so the border cannot cover it")
    h.rt.execute("UNITS.target = { guid = '0xF130001234000099', class = 'normal' }; TargetFrame_CheckClassification(TargetFrame)")
    h.check(title is not None and title["__shown"] is False, "another creature shows none")
    h.rt.execute("UNITS.target = { guid = '%s', class = 'normal' }; TargetFrame_CheckClassification(TargetFrame)" % nemesis)
    h.recv("NG|" + nemesis)
    h.check(title["__shown"] is False and h.rt.eval("TargetFrame.borderTexture.__tex[1]").endswith("Rare-Elite"),
            "a list without titles still marks it, with no title line")

    # the unit tooltip
    h.recv("NG|%s=Twice-Victorious" % nemesis)
    h.rt.execute("TIP = {}; GameTooltip.GetUnit = function() return 'Wolf', 'target' end")
    h.rt.execute("ClasslessWildcard_API.NemesisUnitTooltip(GameTooltip)")
    tip = [str(v) for v in h.rt.globals().TIP.values()]
    h.check("Your nemesis, Twice-Victorious" in tip, "its tooltip says it is yours, and its title: %r" % tip)
    h.recv("NG|")

    # trophies and the charm: numbers from NT, nothing in the item rows
    item = lambda entry: h.rt.execute(
        "TIP = {}; GameTooltip.GetItem = function() return 'x', '|cff1eff00|Hitem:%d:0:0:0:0:0:0:0|h[x]|h|r' end; "
        "ClasslessWildcard_API.NemesisItemTooltip(GameTooltip)" % entry)
    tiptext = lambda: [str(v) for v in h.rt.globals().TIP.values()]
    item(991000)
    h.check(tiptext()[:1] == ["haste"], "before NT, a trophy names only its effect: %r" % tiptext()[:1])
    h.recv("NT|0.80,2.00,6.00,0.40,1.20,1.20,0.80|0,3,0,0,0,0,5|4")
    item(991000)
    h.check(tiptext()[0] == "+0.8% haste", "Trophy of Bloodlust I: %r" % tiptext()[0])
    h.check("On finishing, if it is your best of its kind: Bloodlust rank 0 to 1 of 5 on your Nemesis Charm." in tiptext(),
            "it says what it would add to the charm: %r" % tiptext())
    item(991005)
    h.check("On finishing, if it is your best of its kind: Ironhide rank 3 to 5 of 5 on your Nemesis Charm." in tiptext(),
            "counting the rank the charm has, up to 5: %r" % tiptext())
    item(991008)
    h.check(tiptext()[0] == "+18 resistance to every school", "Trophy of Spellward III: %r" % tiptext()[0])
    item(991016)
    h.check(tiptext()[0] == "+2.4% attack power and spell power", "Trophy of Warband II: %r" % tiptext()[0])
    h.check(any("You can carry 4." in t for t in tiptext()), "it says how many can be carried: %r" % tiptext())
    item(991030)
    tip = tiptext()
    h.check("Ironhide 3/5 +6% armor" in tip and "Relentless 5/5 +4% all primary stats" in tip
            and not any(t.startswith("Bloodlust") for t in tip),
            "the charm lists its ranks and what they give, and nothing at rank 0: %r" % tip)
    h.recv("NT|0.80,2.00,6.00,0.40,1.20,1.20,0.80|0,0,0,0,0,0,0|4")
    item(991030)
    h.check("No ranks yet." in tiptext(), "a charm with no ranks says so: %r" % tiptext())
    item(25)
    h.check(tiptext() == [], "any other item is left alone: %r" % tiptext())
    h.check(str(h.rt.eval("ClasslessWildcard_API.TrophyName(991020)")) == "Trophy of Relentless III",
            "the last trophy entry is Relentless III")

    # its trait buffs and debuff: the realm's numbers in their tooltips
    h.check(h.rt.eval("ClasslessWildcard_API.NemesisTraitText(54060)") is None, "before NX, no numbers are made up")
    h.recv("NX|30|25|25|2|6|25|30|2|5|50|20|8|30|20|6")
    tt = lambda sid: str(h.rt.eval("ClasslessWildcard_API.NemesisTraitText(%d)" % sid))
    h.check(tt(54060) == "Attacks and casts 30% faster.", "Bloodlust: %r" % tt(54060))
    h.check(tt(6748) == "Its hits poison you for 2% of your health every 2 seconds, for 6 seconds.", "Venomous: %r" % tt(6748))
    h.check(tt(15068) == "Deals 25% more damage below 30% health.", "Unyielding: %r" % tt(15068))
    h.check(tt(23674) == "Calls 2 of its kind to its side, once a fight.", "Warband: %r" % tt(23674))
    h.check(tt(32557) == "Takes 50% more damage from Fire.", "Weak to Fire: %r" % tt(32557))
    h.check(tt(46334) == "A stun ends its rage, and it takes 20% more damage for 8 seconds.", "Brittle: %r" % tt(46334))
    h.check(tt(47464) == "Flees at 20% health for 6 seconds, then takes 30% more damage.", "Cowardly: %r" % tt(47464))
    h.check(tt(33930) == "It has a weakness. Find it in the fight.", "Hidden Weakness: %r" % tt(33930))
    h.check(h.rt.eval("ClasslessWildcard_API.NemesisTraitText(116)") is None, "any other aura is left alone")
    h.rt.execute("GameTooltipTextLeft2 = CreateFrame('Frame'); GameTooltip.GetName = function() return 'GameTooltip' end")
    h.rt.execute("ClasslessWildcard_API.NemesisAuraTooltip(GameTooltip, 70522)")
    h.check(str(h.rt.eval("GameTooltipTextLeft2:GetText()")) == "Takes 25% less physical damage.",
            "hovering Ironhide puts the number in its tooltip: %r" % h.rt.eval("GameTooltipTextLeft2:GetText()"))

    # the class bars: the totem bar joins the row after the stance bar or the
    # pet bar, or goes up a row when the main bar is full; Blizzard's own bars
    # are never moved
    h.rt.execute(
        "MainMenuBar = CreateFrame('Frame'); MainMenuBar.GetLeft = function() return 0 end; "
        "MainMenuBar.GetWidth = function() return 1024 end; "
        "MultiCastActionBarFrame = CreateFrame('Frame', nil, MainMenuBar); "
        "MultiCastActionBarFrame.GetWidth = function() return 230 end; "
        "ShapeshiftBarFrame = CreateFrame('Frame'); ShapeshiftBarFrame:Show(); "
        "ShapeshiftBarFrame:SetPoint('BOTTOMLEFT', MainMenuBar, 'TOPLEFT', 30, 0); "
        "ShapeshiftBarFrame.GetPoint = function(s) return unpack(rawget(s, '__point')) end; "
        "ShapeshiftButton3 = CreateFrame('Frame'); ShapeshiftButton3.GetRight = function() return 150 end; "
        "function GetNumShapeshiftForms() return 3 end; "
        "PetActionBarFrame = CreateFrame('Frame'); PetActionBarFrame:Hide(); "
        "PetActionBarFrame.GetWidth = function() return 380 end; PETACTIONBAR_XPOS = 170; "
        "function PetActionBarFrame_IsAboveShapeshift() return nil end; "
        "PossessBarFrame = CreateFrame('Frame'); PossessBarFrame:Hide(); "
        "MultiCastActionBarFrame.numActiveSlots = 2; MultiCastActionBarFrame.mode = 'hide'; "
        "function InCombatLockdown() return nil end; function UnitHasVehicleUI() return nil end")
    mcp = lambda: str(h.rt.eval("table.concat({tostring(MultiCastActionBarFrame.__point[1]), "
                                "MultiCastActionBarFrame.__point[2] == MainMenuBar and 'bar' or "
                                "MultiCastActionBarFrame.__point[2] == ShapeshiftBarFrame and 'stance' or '?', "
                                "tostring(MultiCastActionBarFrame.__point[4]), tostring(MultiCastActionBarFrame.__point[5])}, ' ')"))
    h.rt.execute("ClasslessWildcard_API.LayoutClassBars()")
    mc = h.rt.eval("MultiCastActionBarFrame")
    h.check(mc["__shown"] is True and str(mc.mode) == "none" and mcp() == "BOTTOMLEFT bar 162 0",
            "stances and totems: the totem bar goes right after the stance bar (%s)" % mcp())
    h.check(h.rt.eval("ShapeshiftBarFrame.__point[4] == 30 and PetActionBarFrame.__point == nil") is True,
            "and the stance bar is left where Blizzard put it")
    h.rt.execute("PetActionBarFrame:Show(); ClasslessWildcard_API.LayoutClassBars()")
    h.check(mcp() == "BOTTOMLEFT bar 562 0", "with a pet too, it goes after the pet bar (%s)" % mcp())
    h.rt.execute("PetActionBarFrame.GetWidth = function() return 700 end; ClasslessWildcard_API.LayoutClassBars()")
    h.check(mcp() == "BOTTOMLEFT stance 0 4", "when the row is full it goes up a row (%s)" % mcp())
    h.rt.execute("function PetActionBarFrame_IsAboveShapeshift() return 1 end; ClasslessWildcard_API.LayoutClassBars()")
    h.check(mcp() == "BOTTOMLEFT bar 162 0", "a pet bar on the row above takes no room on this one (%s)" % mcp())
    # Blizzard's ShowMultiCastActionBar (the totem bar's own update event, as a
    # dismissed pet fires it) slides the bar back to its stock spot under the
    # stance bar: the row is laid out again after it
    h.rt.execute("function PetActionBarFrame_IsAboveShapeshift() return nil end; PetActionBarFrame:Hide(); "
                 "ClasslessWildcard_API.LayoutClassBars(); "
                 "function ShowMultiCastActionBar() MultiCastActionBarFrame.mode = 'show'; "
                 "MultiCastActionBarFrame:SetPoint('BOTTOMLEFT', MainMenuBar, 'TOPLEFT', 30, 0) end; "
                 "ClasslessWildcard_API.HookClassBars(); ShowMultiCastActionBar()")
    h.check(mcp() == "BOTTOMLEFT bar 162 0" and str(mc.mode) == "none",
            "a stock re-show does not put it back under the stance bar (%s, %s)" % (mcp(), mc.mode))
    h.rt.execute("ShowMultiCastActionBar = nil; ClasslessWildcard_API.classBarHooks = {}")
    h.rt.execute("MultiCastActionBarFrame:Hide(); MultiCastActionBarFrame.mode = 'hide'; "
                 "function InCombatLockdown() return 1 end; ClasslessWildcard_API.LayoutClassBars()")
    h.check(mc["__shown"] is False and str(mc.mode) == "hide"
            and h.rt.eval("ClasslessWildcard_API.classBarsPending") is True,
            "in combat it waits")
    # waited out in combat, and the stance bar gone after it (a death, a ghost
    # run): the totem bar alone comes back up in Blizzard's place
    h.rt.execute("function InCombatLockdown() return nil end; ShapeshiftBarFrame:Hide(); "
                 "ClasslessWildcard_API.LayoutClassBars()")
    h.check(mc["__shown"] is True and str(mc.mode) == "none",
            "a totem bar hidden in combat comes back when there is no stance bar after it (%s)" % mc.mode)
    h.rt.execute("ShapeshiftBarFrame:Show(); MultiCastActionBarFrame:Hide(); MultiCastActionBarFrame.mode = 'hide'")
    h.rt.execute("function InCombatLockdown() return nil end; PossessBarFrame:Show(); "
                 "ClasslessWildcard_API.LayoutClassBars()")
    h.check(mc["__shown"] is False and h.rt.eval("ClasslessWildcard_API.classBarsPending") is None,
            "possession takes the totem bar away, as stock")
    h.rt.execute("PossessBarFrame:Hide(); MultiCastActionBarFrame.numActiveSlots = 0; "
                 "ClasslessWildcard_API.LayoutClassBars()")
    h.check(mc["__shown"] is False, "with no totem slots there is no totem bar to place")
    # with the client patch, Blizzard's own layout places the totem bar in the
    # row: the addon writes nothing to it, so the secure pass stays untainted
    h.rt.execute("MultiCastActionBarFrame.numActiveSlots = 2; MultiCastActionBarFrame:Show(); "
                 "MultiCastActionBarFrame.mode = 'show'; "
                 "MultiCastActionBarFrame:SetPoint('BOTTOMLEFT', MainMenuBar, 'TOPLEFT', 30, 0); "
                 "function ShapeshiftBar_RowRight() return 150 end; ClasslessWildcard_API.LayoutClassBars()")
    h.check(str(mc.mode) == "show" and mcp() == "BOTTOMLEFT bar 30 0",
            "with the patched layout the addon leaves the totem bar to Blizzard (%s, %s)" % (mc.mode, mcp()))
    h.rt.execute("ShapeshiftBar_RowRight = nil")
    h.rt.execute("MultiCastActionBarFrame = nil; ShapeshiftBarFrame = nil; MainMenuBar = nil; PossessBarFrame = nil; "
                 "PetActionBarFrame = nil; ShapeshiftButton3 = nil")

    # under the player frame: second mana bar, the addon's bars, totem timers
    # and the pet frame stacked instead of piled; rows kept for what can show
    h.rt.execute(
        "PlayerFrame = CreateFrame('Frame'); PlayerFrameAlternateManaBar = CreateFrame('Frame', nil, PlayerFrame); "
        "TotemFrame = CreateFrame('Frame', nil, PlayerFrame); TotemFrame:Hide(); "
        "PetFrame = CreateFrame('Frame', nil, PlayerFrame); PetFrame:Show(); "
        "MultiCastActionBarFrame = CreateFrame('Frame'); MultiCastActionBarFrame.numActiveSlots = 0; "
        "ClasslessWildcardBars:Hide(); ClasslessWildcardDB.barsPos = nil; "
        "function InCombatLockdown() return nil end")
    pos = lambda name: str(h.rt.eval("(function(f) local p = rawget(f, '__point'); if not p then return 'none' end "
                                     "return tostring(p[1]) .. ' ' .. tostring(p[4]) .. ' ' .. tostring(p[5]) end)(%s)" % name))
    h.rt.execute("PlayerFrameAlternateManaBar:Hide(); PetFrame.__point = nil; ClasslessWildcard_API.LayoutPlayerDock()")
    h.check(pos("PetFrame") == "none", "a pet alone keeps Blizzard's own place (%s)" % pos("PetFrame"))
    h.rt.execute("PlayerFrameAlternateManaBar:Show(); MultiCastActionBarFrame.numActiveSlots = 3; "
                 "ClasslessWildcard_API.LayoutPlayerDock()")
    h.check(pos("TotemFrame") == "TOPLEFT 99 20" and pos("PetFrame") == "TOPLEFT 80 -28",
            "second mana bar, then the totem row, then the pet: %s / %s" % (pos("TotemFrame"), pos("PetFrame")))
    h.rt.execute("ClasslessWildcardBars:Show(); ClasslessWildcardBars.GetHeight = function() return 58 end; "
                 "ClasslessWildcard_API.LayoutPlayerDock()")
    h.check(pos("ClasslessWildcardBars") == "TOPLEFT 100 20" and pos("TotemFrame") == "TOPLEFT 99 -41"
            and pos("PetFrame") == "TOPLEFT 80 -89",
            "the addon's docked bars take their row too: %s / %s / %s"
            % (pos("ClasslessWildcardBars"), pos("TotemFrame"), pos("PetFrame")))
    h.rt.execute("ClasslessWildcardDB.barsPos = { point = 'CENTER', x = 0, y = 0 }; ClasslessWildcardBars.__point = nil; "
                 "ClasslessWildcard_API.LayoutPlayerDock()")
    h.check(pos("ClasslessWildcardBars") == "none" and pos("TotemFrame") == "TOPLEFT 99 20",
            "bars moved by hand are left where they were put")
    # the party frames make room: down just far enough, and back after
    h.rt.execute("PartyMemberFrame1 = CreateFrame('Frame'); UIParent.GetTop = function() return 768 end; "
                 "PlayerFrame.GetBottom = function() return 664 end; PetFrame.GetHeight = function() return 53 end; "
                 "ClasslessWildcardDB.barsPos = nil; ClasslessWildcardBars:Hide(); ClasslessWildcard_API.LayoutPlayerDock()")
    h.check(pos("PartyMemberFrame1") == "TOPLEFT 10 -188",
            "mana bar, totems and pet: the party frames move down just enough (%s)" % pos("PartyMemberFrame1"))
    h.rt.execute("MultiCastActionBarFrame.numActiveSlots = 0; ClasslessWildcard_API.LayoutPlayerDock()")
    h.check(pos("PartyMemberFrame1") == "TOPLEFT 10 -160",
            "and go back to Blizzard's place when the stack is short again (%s)" % pos("PartyMemberFrame1"))
    h.rt.execute("PartyMemberFrame1 = nil")
    h.rt.execute("PetFrame.__point = nil; function InCombatLockdown() return 1 end; ClasslessWildcard_API.LayoutPlayerDock()")
    h.check(pos("PetFrame") == "none" and h.rt.eval("ClasslessWildcard_API.dockPending") is True,
            "in combat the stack waits (the pet frame is a secure button)")
    h.rt.execute("function InCombatLockdown() return nil end; ClasslessWildcardBars:Hide(); ClasslessWildcardDB.barsPos = nil; "
                 "PlayerFrame = nil; PlayerFrameAlternateManaBar = nil; TotemFrame = nil; PetFrame = nil; "
                 "MultiCastActionBarFrame = nil")

    # forms past ten: the rest of the row exists under Blizzard's own names
    h.rt.execute(
        "NUM_SHAPESHIFT_SLOTS = 10; ShapeshiftBarFrame = CreateFrame('Frame'); "
        "for i = 1, 10 do _G['ShapeshiftButton' .. i] = CreateFrame('CheckButton', 'ShapeshiftButton' .. i, ShapeshiftBarFrame) end; "
        "for i = 11, 30 do rawset(_G, 'ShapeshiftButton' .. i, nil) end; "
        "FORMS = {}; for i = 1, 13 do FORMS[i] = { 'Interface\\\\Icons\\\\Form' .. i, 'Form ' .. i, i == 12, i ~= 13 } end; "
        "function GetNumShapeshiftForms() return #FORMS end; "
        "function GetShapeshiftFormInfo(i) local f = FORMS[i]; if f then return f[1], f[2], f[3], f[4] end end; "
        "function InCombatLockdown() return nil end")
    h.rt.execute("ClasslessWildcard_API.MakeFormButtons(); ClasslessWildcard_API.BuildFormButtons()")
    b11, b13, b14 = (h.rt.eval("rawget(_G, 'ShapeshiftButton%d')" % i) for i in (11, 13, 14))
    h.check(b11 is not None and h.rt.eval("rawget(_G, 'ShapeshiftButton30') ~= nil") is True,
            "ShapeshiftButton11 to 30 exist, so Blizzard's loops over every form find a button")
    h.check(b11 is not None and b11["__shown"] is True and b13["__shown"] is True and b14["__shown"] is False,
            "the forms past ten show, and no more than there are")
    h.check(str(h.rt.eval("ShapeshiftButton11:GetAttribute('type')")) == "spell"
            and str(h.rt.eval("ShapeshiftButton11:GetAttribute('spell')")) == "Form 11",
            "each casts its own form's spell, as a secure button")
    h.check(h.rt.eval("ShapeshiftButton12.__checked") is True and h.rt.eval("ShapeshiftButton11.__checked") is False,
            "the active form is lit")
    h.check(h.rt.eval("ShapeshiftButton11.__point[2] == ShapeshiftButton10 and ShapeshiftButton11.__point[3] == 'RIGHT'") is True,
            "the row carries on from Blizzard's tenth button")
    h.rt.execute("for i = 12, 13 do FORMS[i] = nil end; function InCombatLockdown() return 1 end; "
                 "ClasslessWildcard_API.BuildFormButtons()")
    h.check(b13["__shown"] is True and h.rt.eval("ClasslessWildcard_API.formButtonsPending") is True,
            "in combat the row waits")
    h.rt.execute("function InCombatLockdown() return nil end; ClasslessWildcard_API.BuildFormButtons()")
    h.check(b13["__shown"] is False and b11["__shown"] is True, "and after it, a form unlearned leaves the row")
    h.rt.execute("ShapeshiftBarFrame = nil; for i = 1, 30 do rawset(_G, 'ShapeshiftButton' .. i, nil) end")

    # map pins: the zone shown, and only nemeses there with a spot
    h.rt.execute(
        "WorldMapButton = CreateFrame('Frame'); WorldMapButton.GetWidth = function() return 1000 end; "
        "WorldMapButton.GetHeight = function() return 600 end; "
        "function GetCurrentMapContinent() return 2 end; function GetCurrentMapZone() return 2 end; "
        "function GetMapZones() return 'Dun Morogh', 'Elwynn Forest', 'Westfall' end")
    h.recv("NLB|")
    h.recv("NL|Timber Wolf|the Bloodmad|Marked|2|?|?|Elwynn Forest|40.0|50.0")
    h.recv("NL|Defias Thug|Ironhide|Marked|2|?|?|Westfall|50.0|40.0")
    h.recv("NL|Kobold Miner|Bloodsworn|Sworn|4|?|?|Elwynn Forest|0.0|0.0")
    h.recv("NLE|")
    pins = h.rt.eval("ClasslessWildcard_API.nemesisPins")
    shown = [pins[i] for i in range(1, len(pins) + 1) if pins[i]["__shown"]]
    h.check(len(shown) == 1 and str(shown[0].entry.name) == "Timber Wolf",
            "one pin, for the nemesis in the zone shown that has a spot: %r" % [str(p.entry.name) for p in shown])
    pt = shown[0]["__point"] if shown else None
    h.check(pt is not None and float(pt[4]) == 400.0 and float(pt[5]) == -300.0,
            "placed at its spot on the map: %r" % (pt and list(pt.values())))
    h.rt.execute("function GetCurrentMapZone() return 0 end")
    h.check(int(h.rt.eval("ClasslessWildcard_API.NemesisPins()")) == 0 and not shown[0]["__shown"],
            "a continent map shows none")
    h.recv("NLB|")
    h.recv("NLE|")
    h.rt.execute("WorldMapButton = nil; UNITS.target = nil")


def test_elite_world_border(h):
    """Elite World: every enemy you can fight wears the elite border; rares the rare elite one."""
    print("--- Elite World: the elite border on every enemy you can fight, and nothing else")
    border = lambda: str(h.rt.eval("(TargetFrame.borderTexture.__tex or {})[1] or ''")).rsplit("\\", 1)[-1]
    on = lambda guid, cls, hostile=True, player=False, ctype="Beast": h.rt.execute(
        "UNITS.target = { guid = '%s', class = '%s', hostile = %s, player = %s, ctype = '%s' }; "
        "TargetFrame_CheckClassification(TargetFrame)"
        % (guid, cls, "true" if hostile else "false", "true" if player else "false", ctype))
    h.rt.execute("ClasslessWildcard_API.state = ClasslessWildcard_API.state or {}")
    h.rt.execute("ClasslessWildcard_API.state.run = 0")
    on("0xF130000000000001", "normal")
    h.check(border() == "UI-TargetingFrame", "off the run: a normal enemy is plain (%s)" % border())
    h.rt.execute("ClasslessWildcard_API.state.run = 2")
    on("0xF130000000000001", "normal")
    h.check(border() == "UI-TargetingFrame-Elite", "on Elite World: a normal enemy is elite (%s)" % border())
    on("0xF130000000000002", "rare")
    h.check(border() == "UI-TargetingFrame-Rare-Elite", "a rare is a rare elite (%s)" % border())
    on("0xF130000000000003", "elite")
    h.check(border() == "UI-TargetingFrame-Elite", "a real elite keeps its own border (%s)" % border())
    on("0xF130000000000004", "normal", hostile=False)
    h.check(border() == "UI-TargetingFrame", "a friendly NPC stays plain (%s)" % border())
    on("0xF130000000000005", "normal", ctype="Critter")
    h.check(border() == "UI-TargetingFrame", "a critter stays plain (%s)" % border())
    on("0x0000000000000006", "normal", player=True)
    h.check(border() == "UI-TargetingFrame", "a hostile player stays plain (%s)" % border())
    on("0xF130000000000001", "normal")
    h.rt.execute("ClasslessWildcard_API.state.run = 0")
    h.rt.execute("TargetFrame_CheckClassification(TargetFrame)")
    h.check(border() == "UI-TargetingFrame", "the run over: back to plain (%s)" % border())
    h.rt.execute("UNITS.target = nil")


def test_stats(h):
    """The stat panel: solid to the mouse, and the button carries the count."""
    print("--- stats: a panel that stops the mouse, and a button that counts")
    CW = h.CW
    h.recv(state(0, level=80))
    # ST: budget, unspent, per point, the five allocations, enabled, then rates
    h.recv("ST|162|3|1|40|30|50|20|19|1|1|1|1|0.5|2|1|0|0|0|0|0")

    h.check(CW.statFly["__mouse"] is True,
            "the stat panel takes mouse input, so nothing behind it can be hovered "
            "through it (%s)" % CW.statFly["__mouse"])

    h.click(CW.statsBtn)
    h.check(CW.statFly["__shown"] is True, "the Stats button opens the panel")
    h.check(str(CW.statsBtn["__text"]) == "Stats (3)",
            "the button says how many points are waiting (%s)" % CW.statsBtn["__text"])

    # spending one moves the button with the panel, so the two never disagree
    row = CW.statRows[1]
    row.plus["__scripts"]["OnClick"](row.plus)
    h.check(str(CW.statsBtn["__text"]) == "Stats (2)",
            "and it follows a point being spent (%s)" % CW.statsBtn["__text"])
    h.check("|cff00ff002|r of 162 unspent" in str(CW.statTitle["__text"]),
            "agreeing with the panel's own line (%s)" % CW.statTitle["__text"])
    # a child frame draws over its parent's text, so the banner's lines must
    # be the banner's own or its fill covers them
    on_banner = h.rt.eval("(function(C) return rawget(C.statTitle, '__parent') == C.statFly.banner "
                          "and rawget(C.statFly.bannerSub, '__parent') == C.statFly.banner end)(ClasslessWildcard_API)")
    h.check(on_banner is True,
            "the unspent count and its caption belong to the banner, so its fill is under them")
    h.check(str(row.count["__text"]) == "41", "the card shows the points placed in it (%s)" % row.count["__text"])
    h.check("becomes" in str(row.label["__text"]), "and what the stat becomes on Apply")
    h.check(CW.statApply["__enabled"] is True and CW.statReset["__enabled"] is True, "an edit enables Apply and Reset")
    CW.statReset["__scripts"]["OnClick"](CW.statReset)
    h.check(str(row.count["__text"]) == "40" and CW.statApply["__enabled"] is False and CW.statReset["__enabled"] is False,
            "Reset puts the points back and greys both buttons out")
    h.check(CW.statRows[1].minus["__enabled"] is True and CW.statRows[1].plus["__enabled"] is True,
            "with points to place, every card can move up or down")
    row.plus["__scripts"]["OnClick"](row.plus)

    # all of them spent reads as (0), not as a bare "Stats"
    h.rt.execute("ClasslessWildcard_API.stats.budget = 1")
    CW.RenderStats()
    h.check(str(CW.statsBtn["__text"]) == "Stats (0)",
            "spent out, it says so rather than going quiet (%s)" % CW.statsBtn["__text"])

    # a realm with stat allocation off shows no Stats button at all
    h.recv("ST|162|3|1|40|30|50|20|19|0|1|1|1|0.5|2|1|0|0|0|0|0")
    h.check(CW.statsBtn["__shown"] is False and CW.statFly["__shown"] is False,
            "Stats.Enable = 0 hides the button and the panel")
    h.recv("ST|162|3|1|40|30|50|20|19|1|1|1|1|0.5|2|1|0|0|0|0|0")
    h.check(CW.statsBtn["__shown"] is True, "and turning it back on brings the button back")

    CW.statFly["__shown"] = False


def test_confirms(h):
    """Destructive buttons ask first; an unchosen Hero can choose from the panel."""
    print("--- confirms: Respec, extra life, and choosing a path from the panel")
    CW, g = h.CW, h.g
    popups = g.StaticPopupDialogs
    h.recv(state(0, level=20))
    respec = None
    for f in list(g.FRAMES.values()):
        if str(f["__text"]) == "Respec":
            respec = f
    h.check(respec is not None and respec["__shown"] is not False, "Respec shows on the Classless path")
    h.clear_sent()
    h.click(respec)
    h.check(g.LAST_POPUP == "CW_CLASSLESS_RESPEC" and h.sent() == [], "Respec asks before it sends anything")
    popups["CW_CLASSLESS_RESPEC"]["OnAccept"]()
    h.check(h.sent() == ["RESPEC"], "and accepting sends RESPEC: %r" % h.sent())
    h.recv(state(1, level=20))
    h.check(respec["__shown"] is False, "Respec is hidden on the Wildcard path")

    # unchosen: the bottom-right button chooses, and the sub-line says what happens otherwise
    h.recv(state(255, level=2))
    h.check(str(CW.rebirthBtn["__text"]) == "Choose path" and CW.rebirthBtn["__shown"] is True,
            "an unchosen Hero gets a Choose path button")
    h.click(CW.rebirthBtn)
    h.check(g.ClasslessWildcardWizard["__shown"] is True, "which opens the path choice")
    g.ClasslessWildcardWizard["__shown"] = False
    h.check(str(CW.rules.defaultMode) == "0", "default path read from CFG")

    # /cwbars show and hide speak up
    h.rt.execute("PRINTED = {}; local old = DEFAULT_CHAT_FRAME.AddMessage; "
                 "DEFAULT_CHAT_FRAME.AddMessage = function(self, m) table.insert(PRINTED, m) end")
    g.SlashCmdList["CLASSLESSWILDCARDBARS"]("hide")
    g.SlashCmdList["CLASSLESSWILDCARDBARS"]("show")
    printed = " ".join(str(v) for v in g.PRINTED.values())
    h.check("Resource bars hidden." in printed and "Resource bars shown." in printed,
            "/cwbars hide and show say what they did: %r" % printed)


def test_escape(h):
    """Escape closes the open flyout before the panel."""
    print("--- escape: a flyout first, then the panel")
    CW, g = h.CW, h.g
    listed = lambda: [str(v) for v in g.UISpecialFrames.values()]
    g.ClasslessWildcardFrame["__shown"] = True
    CW.statFly["__shown"] = True
    CW.SyncEscape()
    h.check("ClasslessWildcardStats" in listed() and "ClasslessWildcardFrame" not in listed(),
            "with Stats open, Escape would close Stats and leave the panel: %r" % listed())
    CW.statFly["__shown"] = False
    CW.SyncEscape()
    h.check("ClasslessWildcardFrame" in listed() and "ClasslessWildcardStats" not in listed(),
            "with no flyout open, Escape closes the panel again: %r" % listed())
    h.check("ClasslessWildcardTalentReroll" in listed() and "ClasslessWildcardHand" in listed(),
            "the standalone dialogs stay on the list")
    g.ClasslessWildcardFrame["__shown"] = False


def test_help_text(h):
    """The Help guide quotes the realm's own numbers and keeps the house style."""
    print("--- help: the guide follows the realm's config")
    CW = h.CW
    text = lambda: str(CW.HelpText())
    h.check(" -- " not in text() and "class to pick" not in text() and "chassis" not in text() and "server" not in text().lower(),
            "no dashes, no class talk, no mention of the server")
    titles = [str(s.title) for s in CW.help.sections.values()]
    h.check(titles == ["Start", "Classless", "Wildcard", "Both paths", "Gear", "Rebirth", "Challenges"],
            "seven sections in reading order: %s" % titles)
    h.check(len([b for b in CW.help.buttons.values() if b["__shown"]]) == 7, "an index button per section")
    h.check("taught while a bow, gun or crossbow is equipped" in text() and "Armor weight" in text(),
            "the gear section covers Auto Shot and armor weight")
    h.rt.execute("ClasslessWildcard_API.armorWeight = {}")   # an earlier flow may have reported already
    CW.RefreshHelpText()
    h.check("Hover the |cffffd100Armor Weight|r buff" in text(), "before the armor report the guide points at the buff")
    h.recv("AW|962043:0:0,0:-25,-8;962044:0:0,0:-12,-4;962045:0:0,0,0:-5,4,4;962046:0:0,0:4,10;")
    t = text()
    h.check("|cffffd100Plate:|r casting 25% slower, attacks 8% slower." in t, "plate's full set from the report")
    h.check("|cffffd100Leather:|r casting 5% slower, attacks 4% faster, dodge +4%." in t, "leather's full set from the report")
    h.check("|cffffd100Cloth:|r spell critical strike chance +4%, mana regeneration +10%." in t, "cloth's full set from the report")
    h.check("Hover the |cffffd100Armor Weight|r buff" not in t, "and the pointer line is gone")
    # one section at a time: the list on the left picks which
    H = CW.help
    h.check(H.current == 1 and str(H.title["__text"]) == "Start", "the guide opens on Start")
    h.check(H.buttons[1].selected["__shown"] is True and H.buttons[2].selected["__shown"] is False,
            "and the list marks it")
    scroll = h.g.ClasslessWildcardHelpScroll
    scroll["__vscroll"] = 120
    h.click(H.buttons[5])
    h.check(H.current == 5 and str(H.title["__text"]) == "Gear", "the Gear entry shows the gear section")
    h.check(H.buttons[5].selected["__shown"] is True and H.buttons[1].selected["__shown"] is False,
            "the list moves its mark")
    h.check(scroll["__vscroll"] == 0, "a new section starts at its top")
    shown_heads = [str(H.heads[i]["__text"]) for i in range(1, 7) if H.heads[i]["__shown"]]
    h.check(shown_heads[:3] == ["Proficiencies", "Armor weight", "Auto Shot"],
            "each block has its own heading: %s" % shown_heads)
    h.check(H.bodies[7]["__shown"] is not True or len(H.sections[5].blocks) >= 7,
            "blocks left over from a longer section are hidden")
    h.recv("CFG|1|0|1|1|3|4|1|10|1|1|2|3|5|8|4|10|3|10|10|25|100|25|100|50|300|3|15|80")
    h.check(H.current == 5, "new numbers from the realm keep the reader on their section")
    h.click(H.buttons[1])
    # CFG: cost, flat, dk, forged, then the rules the guide quotes
    h.recv("CFG|2|0|1|1|5|3|2|12|1|2|3|4|6|9|3|12|4|15|5|30|100|20|150|60|400|4|20|70")
    h.recv(state(1, level=20, free_reroll=12))
    CW.RefreshHelpText()
    t = text()
    h.check("You start with |cff00ff005 AE|r and earn |cff00ff00+2 AE every level from 3|r" in t,
            "essence pacing comes from CFG")
    h.check("59 by level 70" in t, "Talent Essence by the cap is worked out from the realm's numbers")
    h.check("costs 2 TE, so a 5-rank talent costs 10 TE" in t, "talent price per rank from CFG")
    h.check("|cffffffff2|r / |cff1eff003|r / |cff0070dd4|r / |cffa335ee6|r / |cffff80009|r AE" in t,
            "ability prices from CFG, common in white")
    h.check("free below level 12" in t and "every level grants 4 reroll charges" in t,
            "free-reroll level from S, charges per level from CFG")
    h.check("next 29 rolls, about 29 levels" in t, "reroll cooldown from CFG: %s" % ("next 29 rolls" in t))
    h.check("+150% kill and dungeon XP|r for the first, +60% more for each after, up to +400%" in t, "Rebirth XP from CFG")
    h.check("At level 70 the |cffffd100Rebirth|r button" in t, "the level cap from CFG")
    # put the shipped defaults back for anything after this
    h.recv("CFG|1|0|1|1|3|4|1|10|1|1|2|3|5|8|4|10|3|10|10|25|100|25|100|50|300|3|15|80")
    h.recv(state(1, level=20))


def test_spellbook(h):
    print("--- spellbook: Blizzard's tabs and pages, and a secure overlay past the eighth")
    CW = h.CW
    rt = h.rt
    # read BEFORE anything here writes it: the addon has already loaded, and a
    # write at load is exactly how the first version broke casting
    at_load = rt.eval("MAX_SKILLLINE_TABS")
    rt.execute("""
        SpellBookFrame.selectedSkillLine = 3
        SpellBookFrame.bookType = "spell"
        for i = 1, 12 do Stub("CheckButton", "SpellButton" .. i) end
        for i = 1, 8 do Stub("CheckButton", "SpellBookSkillLineTab" .. i) end
        Stub("Frame", "SpellBookTabFlashFrame")
    """)
    sb = CW.spellbook
    h.check(sb is not None, "the addon exposes its spellbook piece")
    sb.install()

    h.check(at_load == 8 and rt.eval("MAX_SKILLLINE_TABS") == 8,
            "MAX_SKILLLINE_TABS is left at 8 at load and after install, so Blizzard's "
            "update loop reads nothing of ours (was %s)" % at_load)
    # tabs past the eighth ARE Blizzard's frames, from Blizzard's template
    tab9 = rt.eval("rawget(_G, 'SpellBookSkillLineTab9')")
    h.check(tab9 is not None and tab9["__shown"] is True,
            "a tab past the eighth exists and is shown")
    h.check(str(tab9["__template"]) == "SpellBookSkillLineTabTemplate",
            "and it is Blizzard's own template, so its click is Blizzard's handler")
    h.check(tab9["__scripts"]["OnClick"] is None,
            "the addon sets no OnClick of its own on it")
    h.check(rt.eval("rawget(_G, 'SpellBookSkillLineTab9Flash')") is not None,
            "its Flash texture exists, so LEARNED_SPELL_IN_TAB has something to show")
    h.check(rt.eval("rawget(_G, 'SpellBookSkillLineTab13')") is None,
            "no tab is built past the number of lines the game reports")

    # on a stock tab, nothing of the addon's is over the page
    h.check(all(sb.overlays[i] is None or sb.overlays[i]["__shown"] is False
                for i in range(1, 13)),
            "on tabs 1-8 no overlay is shown: the stock page is untouched")

    # tab 12: fifteen spells, so twelve on page one
    rt.execute("SpellBookFrame.selectedSkillLine = 12")
    sb.update()
    shown = [i for i in range(1, 13) if sb.overlays[i]["__shown"]]
    # offset 220, 15 spells: page one is slots 221-232, and 226 has no texture.
    # Slot 226 is id 6, and id 6 is SpellButton11 -- the sixth square DOWN THE
    # LEFT COLUMN, not the sixth frame by name.
    h.check(shown == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12],
            "on a tab past the eighth every FILLED slot gets a secure overlay (%s)" % shown)

    # The name of a spell button and its id are different numbers, and the
    # overlay has to follow the id: SpellButton3 carries id 2, so the button
    # under it is the SECOND spell of the page and the overlay on it must say
    # so. Getting this wrong is invisible on the first square (name 1 is id 1)
    # and wrong on every other one, which is what "the 2nd gets the tooltip of
    # the 3rd" was.
    wrong = []
    for name_index, button_id in enumerate([1, 7, 2, 8, 3, 9, 4, 10, 5, 11, 6, 12], start=1):
        ov = sb.overlays[name_index]
        if not ov["__shown"]:
            continue
        want = "Spell%d" % (220 + button_id)
        got = str(ov["__attributes"]["spell"])
        if not got.startswith(want + "("):
            wrong.append("SpellButton%d (id %d) named %s, wanted %s"
                         % (name_index, button_id, got, want))
    h.check(not wrong,
            "each overlay follows its button's ID, not its name: %s" % "; ".join(wrong[:3]))
    h.check(rt.eval("SPELLBOOK_PAGENUMBERS[12]") == 1,
            "and its page number is seeded, which is why the overlay is needed")
    # The overlay must take the game's answer, not work one out that happens to
    # agree today. Move SpellBook_GetSpellID somewhere no reimplementation would
    # follow and the overlay has to go with it -- if it computes instead, it
    # stays on 221 and the tooltip is for a spell the icon underneath is not.
    rt.execute("""
        CW_REAL_GETSPELLID = SpellBook_GetSpellID
        -- still inside tab 12 (offset 220, 15 spells), so the bound keeps it
        SpellBook_GetSpellID = function(id) return 230 + id, 230 + id end
    """)
    sb.update()
    moved = str(sb.overlays[1]["__attributes"]["spell"])
    rt.execute("SpellBook_GetSpellID = CW_REAL_GETSPELLID")
    sb.update()
    h.check(moved.startswith("Spell231"),
            "the overlay asks the game which slot it covers rather than "
            "computing one (%s)" % moved)

    b = sb.overlays[1]
    attr = b["__attributes"]
    h.check(attr is not None and str(attr["type"]) == "spell"
            and str(attr["spell"]).startswith("Spell221"),
            "each overlay casts by spell name through a secure attribute (%s)"
            % (attr and attr["spell"]))

    # page two: three spells, and the empty squares stay Blizzard's
    rt.execute("SPELLBOOK_PAGENUMBERS[12] = 2")
    sb.update()
    shown = [i for i in range(1, 13) if sb.overlays[i]["__shown"]]
    # three spells is ids 1, 2 and 3, which are SpellButton1, 3 and 5: the top
    # three of the left column, exactly where the stock book draws them
    h.check(shown == [1, 3, 5],
            "the last page shows only its three, the rest staying Blizzard's empty squares (%s)" % shown)
    # and the ones that went away stop naming last page's spell. A hidden secure
    # button cannot be clicked, but a stale name on it is a lie waiting for the
    # next time it is shown.
    gone = sb.overlays[4]["__attributes"]
    h.check(gone is None or gone["spell"] is None,
            "an overlay that goes away drops its spell too (%s)"
            % (gone and gone["spell"]))

    b.__getitem__("__scripts")["OnDragStart"](b)
    h.check(rt.eval("PICKED[#PICKED]") == 233, "dragging an overlay picks up its spell slot")

    # the book moves without us -- another addon reskinning it and re-running
    # its own update, an event we do not hook. A cached slot then names a spell
    # that is no longer under the cursor, which is the wrong tooltip; Blizzard's
    # own button asks at hover time and never has the problem.
    rt.execute("""
        TOOLTIP_SPELL = nil
        GameTooltip.SetOwner = function() end
        GameTooltip.SetSpell = function(_, slot) TOOLTIP_SPELL = slot end
    """)
    rt.execute("SPELLBOOK_PAGENUMBERS[12] = 1")  # moved behind our back
    b.__getitem__("__scripts")["OnEnter"](b)
    live = h.rt.eval("TOOLTIP_SPELL")
    h.check(live == 221, "a hover asks where the button is NOW, not where it was (%s)" % live)
    h.check(str(b["__attributes"]["spell"]).startswith("Spell221"),
            "and the cast is re-armed to the same spell, so both agree (%s)"
            % b["__attributes"]["spell"])
    rt.execute("SPELLBOOK_PAGENUMBERS[12] = 2")
    sb.update()

    # a UI replacement skins the stock buttons after this addon built its
    # overlays; anything that raises a button's frame level would leave the
    # secure one underneath, where the click never reaches it
    rt.execute("SpellButton1:SetFrameLevel(40)")
    sb.update()
    h.check((sb.overlays[1]["__level"] or 0) > 40,
            "the overlay re-stacks above a button another addon raised (%s over %s)"
            % (sb.overlays[1]["__level"], 40))

    # combat: a secure button cannot be shown or retargeted, so it waits --
    # and the book is held where the armed buttons point. Turning the page
    # under them would leave a button showing one spell and casting another,
    # which is the only way a spell in this book can be "wrong".
    rt.execute("function InCombatLockdown() return true end")
    armed = str(sb.overlays[1]["__attributes"]["spell"])
    rt.execute("SPELLBOOK_PAGENUMBERS[12] = 1")
    sb.update()
    h.check(sb.stale is True, "in combat the overlays are left alone and marked stale")
    h.check(h.rt.eval("SPELLBOOK_PAGENUMBERS[12]") == 2,
            "and the page is put back to the one the buttons are armed for (page %s)"
            % h.rt.eval("SPELLBOOK_PAGENUMBERS[12]"))
    h.check(str(sb.overlays[1]["__attributes"]["spell"]) == armed,
            "so the button still casts what it shows (%s)"
            % sb.overlays[1]["__attributes"]["spell"])

    # leaving the tab entirely is the same hazard: the overlays cannot be
    # hidden in combat, so they would sit on top of a Blizzard tab's buttons
    rt.execute("SpellBookFrame.selectedSkillLine = 3")
    sb.update()
    h.check(h.rt.eval("SpellBookFrame.selectedSkillLine") == 12,
            "and the tab too, so the overlays never cover a tab they do not own (%s)"
            % h.rt.eval("SpellBookFrame.selectedSkillLine"))

    rt.execute("function InCombatLockdown() return false end")
    rt.execute("SPELLBOOK_PAGENUMBERS[12] = 1")
    sb.update()
    h.check(sb.stale is None and len([i for i in range(1, 13) if sb.overlays[i]["__shown"]]) == 11,
            "and they catch up when combat ends")


def test_talent_unlearn(h):
    print("--- My Build: giving a talent back on the Classless path")
    CW = h.CW
    h.recv(state(0, ae=5, te=5, level=40))
    h.recv("OA|")
    h.recv("OAE|")
    h.recv("OT|101:133:2:3:5;")        # talentId 101, spell 133, rarity 2, rank 3 of 5
    h.recv("OTE|")
    h.g.ClasslessWildcard["__shown"] = True
    CW.SetTab(1)
    row = None
    for i in range(1, 20):
        r = CW.buildRows[i]
        if r is None:
            break
        if r["__shown"] and r.spellId == 133 and r.actBtn["__shown"]:
            row = r
    if row is None:
        h.check(False, "the talent has a row in My Build with an action button")
        return
    h.check(row is not None, "the talent has a row in My Build with an action button")
    h.clear_sent()
    h.click(row.actBtn)
    h.check(h.sent() == ["TALUNL 101"], "and its button asks the server to unlearn it (%s)" % h.sent())


def test_default_scope(h):
    print("--- a brand-new profile opens both browsers on My level")
    CW = h.CW
    rt = h.rt
    B = CW.BROWSE

    # SCOPES[1] is the one the server reads as "only what this level allows"
    h.check(str(B.SCOPES[1][1]) == "My level" and B.SCOPES[1][2] == 1,
            "SCOPES[1] is My level and asks the server for scope 1")

    # a new user: saved variables have never been written
    rt.execute("ClasslessWildcardDB = nil")
    CW.LoadBrowseChoices()
    h.check(CW.abilScope == 1 and CW.talScope == 1,
            "with no saved variables both scopes default to My level (%s, %s)"
            % (CW.abilScope, CW.talScope))
    h.check(str(CW.abilScopeBtn["__text"]) == "My level"
            and str(CW.talScopeBtn["__text"]) == "My level",
            "and both buttons say so")

    # an empty table, which is what the client hands a first-time user
    rt.execute("ClasslessWildcardDB = {}")
    CW.LoadBrowseChoices()
    h.check(CW.abilScope == 1 and CW.talScope == 1,
            "an empty saved-variables table defaults the same way")

    # and the requests that go out actually carry scope 1
    h.recv(state(0, level=1))
    h.g.ClasslessWildcard["__shown"] = True
    h.clear_sent()
    CW.RequestAbil(0)
    CW.RequestTal(0)
    sent = h.sent()
    abil = [m for m in sent if m.startswith("ABIL ")]
    h.check(abil and abil[0].split()[-1] == "1",
            "the first ability request asks for scope 1 (%s)" % (abil[0] if abil else None))
    tal = [m for m in sent if m.startswith("TAL ")]
    h.check(not tal or tal[0].split()[-1] == "1",
            "the first talent request asks for scope 1 (%s)" % (tal[0] if tal else "none sent"))

    # a returning user keeps whatever they chose
    rt.execute("ClasslessWildcardDB = { abilScope = 2, talScope = 2 }")
    CW.LoadBrowseChoices()
    h.check(CW.abilScope == 2 and CW.talScope == 2,
            "a returning user's own choice is still honoured")
    h.check(str(CW.abilScopeBtn["__text"]) == "Any level",
            "and the button follows it")
    rt.execute("ClasslessWildcardDB = nil")
    CW.LoadBrowseChoices()


def test_spell_corrections(h):
    print("--- spell corrections: owned spells from the login list, the rest asked for")
    g = h.g
    tip = g.GameTooltip

    def line(side, i):
        return str(g["GameTooltipText%s%d" % (side, i)]["__text"])

    # What the client draws from the client patch's LOWERED copies: Heroic
    # Strike at 9 rage and Revenge at 2 rage on a 1 sec cooldown.
    h.rt.execute("""
        SPELL_TIPS[78] = { { "Heroic Strike", "Rank 1" }, { "9 Rage", "Melee Range" },
                           { "Next melee" }, { "A strong attack that increases melee damage by 11." } }
        SPELL_TIPS[6572] = { { "Revenge", "Rank 1" }, { "2 Rage", "Melee Range" },
                             { "Instant", "1 sec cooldown" },
                             { "Instantly counterattack an enemy for 81 to 99 damage." } }
        SPELL_TIPS[100] = { { "Charge", "Rank 1" }, { "8-25 yd range" }, { "Instant", "15 sec cooldown" } }
    """)
    # The login list: Heroic Strike is owned, with its true 15 rage.
    h.recv("SF|78:15:0:0:0:0:0:0:0:0:0:0:0:0;")
    h.recv("SFE|")

    h.clear_sent()
    tip.SetHyperlink(tip, "spell:78")
    h.check(line("Left", 2) == "15 Rage" and h.sent() == [],
            "an owned spell is corrected from the login list, nothing asked: %r %r" % (line("Left", 2), h.sent()))

    # Revenge is not owned: the first hover asks, once, and shows the client's
    # copy until the answer comes. Hovered through a row the way the panel
    # does it, hint line and all.
    h.rt.execute("HOVER = CreateFrame('Button'); HOVER.spellId = 6572; "
                 "HOVER:SetScript('OnEnter', function(self) GameTooltip:Hide(); GameTooltip:SetOwner(self, 'ANCHOR_RIGHT'); "
                 "GameTooltip:SetHyperlink('spell:' .. self.spellId); GameTooltip:AddLine('the row hint'); GameTooltip:Show() end)")
    hover = h.rt.eval("HOVER")
    def enter():
        hover["__scripts"]["OnEnter"](hover)
    enter()
    h.check(h.sent() == ["SFQ 6572"], "an unowned spell is asked about: %r" % h.sent())
    tip.Hide(tip)
    enter()
    h.check(h.sent() == ["SFQ 6572"] and tip.IsShown(tip),
            "and only once, and hovering it again shows it again: %r" % h.sent())

    # The answer redraws the tooltip still up for it, with the true numbers.
    # The same link on a shown tooltip would toggle it off, so it is drawn
    # again through the row's own OnEnter.
    drawn = g.HYPERLINKS
    h.recv("SQ|6572:5:0:5000:0:0:0:0:0:0:0:0:0:0;")
    h.check(g.HYPERLINKS == drawn + 1 and line("Left", 2) == "5 Rage" and line("Right", 3) == "5 sec cooldown",
            "the answer redraws it: %r, %r" % (line("Left", 2), line("Right", 3)))
    h.check(tip.IsShown(tip) and "the row hint" in str(h.rt.eval("TipText()")),
            "and it stays up, with the row's own hint line: %r" % str(h.rt.eval("TipText()")))
    h.check(line("Right", 1) == "Rank 1" and line("Right", 2) == "Melee Range" and line("Left", 3) == "Instant",
            "and touches nothing else on it")
    # hovering it again is corrected straight away, nothing asked
    h.clear_sent()
    tip.Hide(tip)
    tip.SetHyperlink(tip, "spell:6572")
    h.check(line("Left", 2) == "5 Rage" and h.sent() == [], "from then on it is corrected at once")

    # "-" is a spell with nothing to correct: no redraw, never asked again.
    tip.SetHyperlink(tip, "spell:100")
    drawn = g.HYPERLINKS
    h.recv("SQ|100:-;")
    h.check(g.HYPERLINKS == drawn and line("Right", 3) == "15 sec cooldown", "a '-' answer leaves the tooltip alone")
    h.clear_sent()
    tip.SetHyperlink(tip, "spell:100")
    h.check(h.sent() == [], "and the spell is not asked about again")

    # An answer arriving after the tooltip moved on must not redraw it.
    h.rt.execute("SPELL_TIPS[1715] = { { 'Hamstring' }, { '7 Rage' } }")
    tip.SetHyperlink(tip, "spell:1715")
    tip["__scripts"]["OnHide"](tip)
    drawn = g.HYPERLINKS
    h.recv("SQ|1715:10:0:0:0:0:0:0:0:0:0:0:0:0;")
    h.check(g.HYPERLINKS == drawn, "an answer for a tooltip already gone draws nothing")

    # A new login list (the build changed) forgets the answers and asks again.
    h.recv("SF|78:12:0:0:0:0:0:0:0:0:0:0:0:0;")
    h.recv("SFE|")
    h.clear_sent()
    tip.SetHyperlink(tip, "spell:6572")
    h.check(h.sent() == ["SFQ 6572"] and line("Left", 2) == "2 Rage",
            "a new build drops the old answers and asks again: %r" % h.sent())


def test_action_usable(h):
    print("--- action buttons: coloured from the server's cost, not the lowered copy")
    g = h.g
    # Heroic Strike on action slot 1, book slot 40. The client's copy says 9
    # rage, so by its own reckoning it is usable at 12; the server wants 15.
    h.rt.execute("""
        local realInfo, realName = GetSpellInfo, GetSpellName
        function GetSpellInfo(id)
            if id == 78 then return "Heroic Strike", "Rank 1", "x", 9, false, 1, 0, 0, 5 end
            return realInfo(id)
        end
        function GetSpellName(slot, book)
            if slot == 40 then return "Heroic Strike", "Rank 1" end
            if slot == 41 then return "Bash", "Rank 1" end
            return realName(slot, book)
        end
        ACTIONS[1], ACTIONS[2] = 40, 41
        for i = 1, 2 do
            local b = CreateFrame("CheckButton", "ActionButton" .. i)
            CreateFrame("Texture", "ActionButton" .. i .. "Icon")
            CreateFrame("Texture", "ActionButton" .. i .. "NormalTexture")
            b.action = i
        end
        POWER[1] = 12
    """)
    h.recv("SF|78:15:0:0:0:0:0:0:0:0:0:0:0:0;")
    h.recv("SFE|")

    def rgb(i):
        c = g["ActionButton%dIcon" % i]["__rgb"]
        return (c[1], c[2], c[3]) if c else None

    def power_event(kind, unit="player"):
        for f in g.FRAMES.values():
            ev = f["__events"]
            scripts = f["__scripts"]
            if ev and ev[kind] and scripts and scripts["OnEvent"]:
                scripts["OnEvent"](f, kind, unit)

    blue, white = (0.5, 0.5, 1.0), (1.0, 1.0, 1.0)
    g.ActionButton_UpdateUsable(g.ActionButton1)
    g.ActionButton_UpdateUsable(g.ActionButton2)
    h.check(rgb(1) == blue, "12 rage against a true 15 draws not-enough-power: %r" % (rgb(1),))
    h.check(rgb(2) == white, "a spell with no correction keeps the client's colour: %r" % (rgb(2),))

    g.POWER[1] = 15
    power_event("UNIT_RAGE")
    h.check(rgb(1) == white, "reaching 15 rage lights it, with no client event: %r" % (rgb(1),))

    g.POWER[1] = 14
    power_event("UNIT_RAGE", "target")
    h.check(rgb(1) == white, "another unit's power changes nothing")
    power_event("UNIT_RAGE")
    h.check(rgb(1) == blue, "dropping below it greys it again: %r" % (rgb(1),))

    # the client's own refusal still wins: grey for unusable is left alone
    h.rt.execute("USABLE[1] = { nil, nil }")
    g.ActionButton_UpdateUsable(g.ActionButton1)
    h.check(rgb(1) == (0.4, 0.4, 0.4), "an unusable button keeps the client's grey: %r" % (rgb(1),))
    h.rt.execute("USABLE[1] = nil")

    # a new list with a lower cost (a talent bought) redraws at once
    h.recv("SF|78:12:0:0:0:0:0:0:0:0:0:0:0:0;")
    h.recv("SFE|")
    h.check(rgb(1) == white, "a cheaper cost from the server lights it straight away: %r" % (rgb(1),))


def test_pet_talents(h):
    print("--- talent window: the pet's spec with a tamed beast, a hint without")
    g = h.g
    # A small model of Blizzard_TalentUI (3.3.5a): the frame shows on the
    # player spec by default (OnShow clicks the default spec tab), Toggle and
    # Open then click the spec they were asked for, and every spec change goes
    # through PlayerSpecTab_OnClick, which is what sets PlayerTalentFrame.pet.
    h.rt.execute("""
        PET_TALENT_GROUPS = 0
        function GetNumTalentGroups(inspect, pet) if pet then return PET_TALENT_GROUPS end return 1 end
        PlayerTalentFrame = CreateFrame("Frame", "PlayerTalentFrame")
        PlayerTalentFrame:Hide()
        PlayerTalentFrame.pet = false
        for i, spec in ipairs({ "spec1", "spec2", "petspec1" }) do
            CreateFrame("CheckButton", "PlayerSpecTab" .. i).specIndex = spec
        end
        function PlayerSpecTab_OnClick(tab)
            PlayerTalentFrame.pet = tab.specIndex:find("^pet") ~= nil
            PlayerTalentFrame_UpdateSpecs()
        end
        function PlayerTalentFrame_UpdateSpecs()
            for i = 1, 3 do _G["PlayerSpecTab" .. i]:Show() end
        end
        function ShowUIPanel(f)
            if f:IsShown() then return end
            f:Show()
            if f == PlayerTalentFrame then PlayerSpecTab_OnClick(PlayerSpecTab1) end
        end
        function HideUIPanel(f) f:Hide() end
        function PlayerTalentFrame_Toggle(pet, group)
            if PlayerTalentFrame:IsShown() then HideUIPanel(PlayerTalentFrame) return end
            ShowUIPanel(PlayerTalentFrame)
            PlayerSpecTab_OnClick(pet and PlayerSpecTab3 or PlayerSpecTab1)
        end
        function PlayerTalentFrame_Open(pet, group)
            ShowUIPanel(PlayerTalentFrame)
            PlayerSpecTab_OnClick(pet and PlayerSpecTab3 or PlayerSpecTab1)
        end
        -- the Glyphs tab, as Blizzard_TalentUI selects it: after the spec click
        GLYPH_TALENT_TAB = 4
        function PanelTemplates_GetSelectedTab(f) return f.selectedTab end
        function PlayerTalentFrame_OpenGlyphFrame(group)
            ShowUIPanel(PlayerTalentFrame)
            PlayerSpecTab_OnClick(PlayerSpecTab1)
            PlayerTalentFrame.selectedTab = GLYPH_TALENT_TAB
        end
    """)
    # Blizzard_TalentUI loads on demand: the addon attaches when it does
    for f in g.FRAMES.values():
        ev, scripts = f["__events"], f["__scripts"]
        if ev and ev["ADDON_LOADED"] and scripts and scripts["OnEvent"]:
            scripts["OnEvent"](f, "ADDON_LOADED", "Blizzard_TalentUI")

    talent, panel, P = g.PlayerTalentFrame, g.ClasslessWildcardFrame, h.CW.talentSteer

    def shown(f):
        return bool(f["__shown"])

    def player_tabs_hidden():
        return not shown(g.PlayerSpecTab1) and not shown(g.PlayerSpecTab2)

    # no pet: the window closes, nothing else opens, and one line says why
    panel.Hide(panel)
    h.rt.execute("""
        PRINTED, ERRORS = {}, {}
        DEFAULT_CHAT_FRAME.AddMessage = function(self, m) table.insert(PRINTED, m) end
        UIErrorsFrame = CreateFrame("Frame", "UIErrorsFrame")
        UIErrorsFrame.AddMessage = function(self, m) table.insert(ERRORS, m) end
    """)
    g.PlayerTalentFrame_Toggle(False, 1)
    P.later["__scripts"]["OnUpdate"](P.later)
    printed = [str(v) for v in g.PRINTED.values()]
    errors = [str(v) for v in g.ERRORS.values()]
    h.check(not shown(talent) and not shown(panel),
            "without a pet the Talents button opens nothing: talent=%r panel=%r" % (shown(talent), shown(panel)))
    h.check(len(errors) == 1 and "Pet talents" in errors[0] and "—" not in errors[0] and not printed,
            "and says once, centre screen, what the button is for, with nothing in chat: %r / %r"
            % (errors, printed))

    # a tamed beast with talents: the window stays, on the pet's spec
    panel.Hide(panel)
    g.PET_TALENT_GROUPS = 1
    g.PlayerTalentFrame_Toggle(False, 1)
    h.check(shown(talent) and talent["pet"] and not shown(panel),
            "with a pet it opens on the pet's talents: talent=%r pet=%r panel=%r"
            % (shown(talent), talent["pet"], shown(panel)))
    h.check(player_tabs_hidden() and shown(g.PlayerSpecTab3),
            "the player spec tabs are hidden, the pet's is not")

    # clicking onto a player spec some other way turns back a frame later
    g.PlayerSpecTab_OnClick(g.PlayerSpecTab1)
    P.later["__scripts"]["OnUpdate"](P.later)
    h.check(talent["pet"] and shown(talent), "a player spec turns back to the pet's")

    # right-clicking a glyph: the window stays on the player's spec, on the
    # Glyphs tab, with a pet out and without one
    for pets in (1, 0):
        g.PET_TALENT_GROUPS = pets
        talent.Hide(talent)
        g.PlayerTalentFrame_OpenGlyphFrame(1)
        P.later["__scripts"]["OnUpdate"](P.later)
        h.check(shown(talent) and not talent["pet"],
                "a glyph opens the Glyphs tab and it stays (pet talents: %d): shown=%r pet=%r"
                % (pets, shown(talent), talent["pet"]))
        talent["selectedTab"] = 1
    g.PET_TALENT_GROUPS = 1
    talent.Hide(talent)
    g.PlayerTalentFrame_Toggle(False, 1)

    # the pet goes while the window is up: Blizzard falls back to a player
    # spec, and the window closes a frame later
    g.PET_TALENT_GROUPS = 0
    g.PlayerSpecTab_OnClick(g.PlayerSpecTab1)
    h.check(shown(talent), "nothing closes inside the click itself")
    P.later["__scripts"]["OnUpdate"](P.later)
    h.check(not shown(talent), "the window closes once the pet has gone")

    # in combat no close is made from here (it would slide the other panels
    # from tainted code): the line shows at once, the close waits for combat
    # to end, and both ways in wait the same
    h.check(not P.regen["__events"]["PLAYER_REGEN_ENABLED"], "out of combat nothing waits for combat to end")
    h.rt.execute("""
        HIDES = 0
        local stockHide = HideUIPanel
        function HideUIPanel(f) HIDES = HIDES + 1; stockHide(f) end
        function InCombatLockdown() return 1 end
        ERRORS = {}
    """)
    g.PlayerTalentFrame_Toggle(False, 1)
    P.later["__scripts"]["OnUpdate"](P.later)
    errors = [str(v) for v in g.ERRORS.values()]
    h.check(shown(talent) and g.HIDES == 0,
            "in combat the window is not closed from here: shown=%r hides=%r" % (shown(talent), g.HIDES))
    h.check(len(errors) == 1 and "Pet talents" in errors[0],
            "the line still says what the button is for: %r" % errors)
    h.check(bool(P.regen["__events"]["PLAYER_REGEN_ENABLED"]), "and the close waits for combat to end")
    h.rt.execute("function InCombatLockdown() return nil end")
    P.regen["__scripts"]["OnEvent"](P.regen, "PLAYER_REGEN_ENABLED")
    h.check(shown(talent), "the close is a frame after combat ends, not inside the event")
    P.later["__scripts"]["OnUpdate"](P.later)
    h.check(not shown(talent) and g.HIDES == 1,
            "and then it closes: shown=%r hides=%r" % (shown(talent), g.HIDES))

    # a pet tamed during the fight: when combat ends it turns to the pet's spec
    h.rt.execute("function InCombatLockdown() return 1 end")
    g.PlayerTalentFrame_Toggle(False, 1)
    g.PET_TALENT_GROUPS = 1
    h.rt.execute("function InCombatLockdown() return nil end")
    P.regen["__scripts"]["OnEvent"](P.regen, "PLAYER_REGEN_ENABLED")
    P.later["__scripts"]["OnUpdate"](P.later)
    h.check(shown(talent) and talent["pet"] and g.HIDES == 1,
            "a pet by then: the window turns to its spec instead: shown=%r pet=%r"
            % (shown(talent), talent["pet"]))
    talent.Hide(talent)
    g.PET_TALENT_GROUPS = 0


def test_talents_key(h):
    print("--- J opens the stock Talents window, only when nothing is on J")
    g, CW = h.g, h.CW
    # bindings as a table: key -> action, the way WTF stores them
    h.rt.execute("""
        BINDS = {}
        function GetBindingAction(key) return BINDS[key] or "" end
        function GetBindingKey(action)
            for k, a in pairs(BINDS) do if a == action then return k end end
        end
        function SetBinding(key, action) BINDS[key] = action return 1 end
        function SaveBindings() end
    """)

    def claim(binds):
        h.rt.execute("BINDS = {}; ClasslessWildcardDB = ClasslessWildcardDB or {}; "
                     "ClasslessWildcardDB.talentsKeyClaimed = nil")
        for k, a in binds.items():
            g.BINDS[k] = a
        CW.ClaimTalentsKey()
        return {k: g.BINDS[k] for k in list(g.BINDS.keys())}

    got = claim({"T": "ATTACKTARGET", "N": "CLASSLESSWILDCARD_TOGGLE"})
    h.check(got.get("J") == "TOGGLETALENTS" and got.get("T") == "ATTACKTARGET",
            "a free J goes to Talents and T keeps Attack Target: %r" % got)
    got = claim({"J": "MULTIACTIONBAR2BUTTON1"})
    h.check(got.get("J") == "MULTIACTIONBAR2BUTTON1" and "TOGGLETALENTS" not in got.values(),
            "a J the player already uses is left alone: %r" % got)
    got = claim({"F9": "TOGGLETALENTS"})
    h.check(got.get("J") is None, "Talents already on a key of its own: J is not touched: %r" % got)

    # once per account: a later load does not claim again
    claim({})
    g.BINDS["J"] = None
    CW.ClaimTalentsKey()
    h.check(g.BINDS["J"] is None, "a player who later clears J is not overridden")

    # Hero Advancement's own claim, with N taken and every fallback busy,
    # never lands on J
    h.rt.execute("BINDS = { N = 'MOVEFORWARD', Y = 'TOGGLEACHIEVEMENT', G = 'TARGETLASTHOSTILE', "
                 "K = 'TOGGLECHARACTER1' }; ClasslessWildcardDB.hotkeyClaimed = nil")
    CW.ClaimHotkey()
    h.check(g.BINDS["J"] is None, "Hero Advancement never claims J: %r" % g.BINDS["J"])


def test_talents_tooltip(h):
    print("--- the stock Talents button says it is for pet talents")
    g = h.g
    btn = g.TalentMicroButton
    h.check(str(btn["tooltipText"]).startswith("Pet Talents") and "tamed beast" in str(btn["newbieText"]),
            "after load: %r / %r" % (btn["tooltipText"], btn["newbieText"]))
    # Blizzard's own handler rewrites the title on a binding change; ours runs after it
    btn["tooltipText"] = "Talents"
    on_event = btn["__scripts"]["OnEvent"]
    h.check(on_event is not None, "the button's OnEvent is hooked")
    if on_event is not None:
        on_event(btn, "UPDATE_BINDINGS")
    h.check(str(btn["tooltipText"]).startswith("Pet Talents"),
            "a binding change does not put 'Talents' back: %r" % btn["tooltipText"])


def test_layering(h):
    print("--- layering: what draws over what")
    CW = h.CW
    g = h.g

    def strata(obj, what):
        v = obj["__strata"] or "MEDIUM"
        h.check(v in STRATA, "%s has a real strata (%s)" % (what, v))
        return STRATA.index(v)

    panel = strata(g.ClasslessWildcardFrame, "the panel")
    bars = strata(g.ClasslessWildcardBars, "the resource bars")
    reveal = strata(g.ClasslessWildcardReveal, "the roll reveal")
    hand = strata(g.ClasslessWildcardHand, "the starting hand")
    stats = strata(g.ClasslessWildcardStats, "the stats flyout")
    helpfly = strata(g.ClasslessWildcardHelp, "the help flyout")

    h.check(panel > bars,
            "the panel draws over the resource bars (%s > %s)"
            % (STRATA[panel], STRATA[bars]))
    h.check(panel > STRATA.index("MEDIUM"),
            "and over everything left on UIParent's own MEDIUM -- minimap, unit frames")
    h.check(g.ClasslessWildcardFrame["__toplevel"] is True,
            "clicking the panel raises it within its strata")
    for name, s in (("the roll reveal", reveal), ("the starting hand", hand),
                    ("the stats flyout", stats), ("the help flyout", helpfly)):
        h.check(s > panel, "%s still opens above the panel (%s > %s)"
                % (name, STRATA[s], STRATA[panel]))


def test_tree_header(h):
    """The Talents header names the tree, not just whose tree it is."""
    print("--- Talents: which tree am I looking at")
    CW = h.CW
    h.rt.execute("wipe(ClasslessWildcard_API.tabs)")

    # the server sends tabs in id order, so a Mage tree is always first
    h.recv("TB|41:8;61:8;81:8;161:1;163:1;164:1;990:12;")
    h.recv("TBE|")
    h.recv("TL|0|0|1|1:100:0:0:5:1;")
    head = lambda: str(CW.treeText["__text"])

    h.check("Warrior: Arms" in head(),
            "TBE points the pane at the selected class and names its tree: %r" % head())
    h.check("(1 of 3)" in head(), "and still says where it sits among that class's trees")

    h.rt.execute("ClasslessWildcard_API.tabIndex = 5")
    h.recv("TL|0|0|1|1:100:0:0:5:1;")
    h.check("Warrior: Protection" in head() and "(2 of 3)" in head(),
            "paging on names the next tree: %r" % head())

    h.rt.execute("ClasslessWildcard_API.tabIndex = 7")
    h.recv("TL|0|0|1|1:100:0:0:5:1;")
    h.check("Hero" in head() and "Hero: Hero" not in head(),
            "the Hero page does not repeat itself: %r" % head())

    # a tab id the table does not know -- a realm's own tree -- still reads
    h.rt.execute("ClasslessWildcard_API.tabs[1].id = 12345")
    h.rt.execute("ClasslessWildcard_API.tabIndex = 1")
    h.recv("TL|0|0|1|1:100:0:0:5:1;")
    h.check("Mage tree 1 of 3" in head(),
            "an unknown tab id falls back to counting: %r" % head())

    # leave the pane as the rest of the suite expects to find it
    h.rt.execute("wipe(ClasslessWildcard_API.tabs)")
    h.recv("TB|161:1;")
    h.recv("TBE|")


def test_dealt_hand(h):
    print("--- Dealt Hand: Wildcard only, and nothing is rerolled")
    CW, g = h.CW, h.g
    runs = CW.runFly
    h.recv("CH|21|Dealt Hand|255|500|Wildcard Heroes only. Unlimited lives. No rerolls.|0|0|961472|%s the Fated|1")
    h.recv("CH|5|Glass|3|400|Half health.|0|0|0||255")
    h.recv("CH|19|Ironman|3|500|White gear only.|0|0|0|")
    h.recv("CHE|")
    dh = CW.challengesById[21]
    h.check(dh.path == 1 and CW.challengesById[5].path == 255 and CW.challengesById[19].path == 255,
            "the list reads each challenge's path, and an absent field means either")

    def page(run_id):
        CW.OpenRuns()
        runs["selected"] = run_id
        CW.RenderRuns()
        return str(runs["req"]["__text"]), runs["start"]["__enabled"]

    # A Classless Hero sees who it is for, and cannot start it.
    h.recv(run_state(0, 1, run_ready=1))
    req, start = page(21)
    h.check("Wildcard Heroes only. Your path is Classless." in req and start is False,
            "a Classless Hero is told it is Wildcard only, and Start is off: %r" % req)
    req, start = page(5)
    h.check("start this now" in req and start is True, "while a challenge for either path still starts: %r" % req)
    # A Wildcard Hero can.
    h.recv(run_state(1, 1, run_ready=1))
    req, start = page(21)
    h.check("start this now" in req and start is True, "a Wildcard Hero can start it: %r" % req)
    # It has unlimited lives: one heart and the word on its row, and the
    # page and the start button say so.
    row = next(r for r in runs["rows"].values() if r["id"] == 21)
    h.check(row["pips"][1]["__shown"] is True and row["pips"][2]["__shown"] is False
            and row["unlimited"]["__shown"] is True,
            "its row is one heart and 'unlimited', not 255 hearts")
    h.check("Starts with |cffffffffunlimited lives|r" == str(runs["summary"]["__text"])
            and "Unlimited lives" in str(runs["livesText"]["__text"]),
            "the page says the lives are unlimited: %r" % str(runs["summary"]["__text"]))
    runs["__shown"] = False

    # On the run, field 31 says no rerolls: nothing offers one.
    h.recv(run_state(1, 1, run=21, lives=3, lives_max=3) + "|1")
    h.check(CW.NoRerolls() is True, "field 31 marks the run as no-reroll")
    h.recv("OA|133:0:0:0;686:0:1:0;")
    h.recv("OAE|")
    h.recv("OT|101:12294:1:1:2;")
    h.recv("OTE|")
    CW.SetTab("ABIL")
    shown = [CW.buildRows[i]["actBtn"]["__shown"] for i in (1, 2, 3)]
    locks = [CW.buildRows[i]["lockBtn"]["__shown"] for i in (1, 2)]
    h.check(shown == [False, False, False], "My Build offers no reroll on any row: %r" % shown)
    h.check(locks == [False, False], "and no padlocks, which only matter to a reroll: %r" % locks)
    CW.revealFX.SetRerollButton()
    h.check(str(CW.revealReroll["__text"]) == "No rerolls" and CW.revealReroll["__enabled"] is False,
            "a level-up card's button says No rerolls and is off: %r" % str(CW.revealReroll["__text"]))
    hand = CW.handFrame
    hand["__scripts"]["OnShow"](hand)
    h.check(CW.handRoll["__enabled"] is False, "the starting hand's roll button is off")
    h.clear_sent()
    CW.handRoll["__scripts"]["OnClick"](CW.handRoll)
    CW.AskTalentReroll(101, "Talent", 1, 2)
    h.check(h.sent() == [], "and nothing reaches the server even when pressed: %r" % h.sent())
    hand["__shown"] = False

    # The run over, rerolls come back.
    h.recv(run_state(1, 5, run=0) + "|0")
    h.check(CW.NoRerolls() is False, "with the run over, rerolls are offered again")
    CW.revealFX.SetRerollButton()
    h.check(str(CW.revealReroll["__text"]) != "No rerolls", "and the card's button is a reroll again")

    # Thirteen challenges all get a row; the list does not drop the last one.
    for i in range(1, 14):
        h.recv("CH|%d|Challenge %d|3|400|A rule.|0|0|0||255" % (i, i))
    h.recv("CHE|")
    CW.OpenRuns()
    shown = [bool(runs["rows"][i]["__shown"]) for i in range(1, 15)]
    h.check(shown == [True] * 13 + [False], "thirteen challenges, thirteen rows: %r" % shown)
    runs["__shown"] = False

    # Loaded Die: the face in the middle of the screen.
    text = [str(x) for x in h.rt.eval("{ ClasslessWildcard_API.LoadedDieText(14, 20, false) }").values()]
    h.check(text[0] == "Loaded Die: 14", "a throw shows its face: %r" % text[0])
    text = [str(x) for x in h.rt.eval("{ ClasslessWildcard_API.LoadedDieText(20, 20, true) }").values()]
    h.check(text[0] == "Rolled a 1, thrown again. Loaded Die: 20! The die returns to your hand."
            and [float(x) for x in text[1:]] == [1.0, 0.82, 0.0],
            "a 1 thrown again and the top face, in gold: %r" % text)


def test_custom_builds(h):
    print("--- My Builds: save, edit, share, import and follow your own archetype")
    CW, g = h.CW, h.g
    fly, E, S = CW.archFly, CW.buildEditor, CW.shareWindow
    # A selected code wraps mid-word and the client draws the selection at the
    # unwrapped width; only a scroll frame clips it to the window
    clip = S["box"]["__parent"]
    h.check(clip is not None and clip["__kind"] == "ScrollFrame" and (S["box"]["__w"] or 0) > 0,
            "the share code sits in a scroll frame that clips its selection, with a width to wrap to")
    h.recv(state(0))
    h.rt.execute("ClasslessWildcardDB = ClasslessWildcardDB or {}; ClasslessWildcardDB.customBuilds = {}")

    # the code: a build round-trips, and damage or truncation is refused
    h.rt.execute('''
        CB = { name = "Frostfire Duelist", desc = "Fire up close, frost at range.",
               abilities = { 1752, 772, 133, 961472, 116 }, talents = { {12294, 1}, {9000, 3} } }
        CODE = ClasslessWildcard_API.EncodeBuild(CB)
        RT = ClasslessWildcard_API.DecodeBuild(CODE)
    ''')
    code = str(h.rt.eval("CODE"))
    rt = h.rt.eval("RT")
    h.check(code.startswith("CWA1:") and rt is not None and str(rt.name) == "Frostfire Duelist"
            and list(rt.abilities.values()) == [1752, 772, 133, 961472, 116]
            and [list(t.values()) for t in rt.talents.values()] == [[12294, 1], [9000, 3]]
            and str(rt.desc) == "Fire up close, frost at range.",
            "a build round-trips through its code (%d characters)" % len(code))
    damaged = code[:20] + ("A" if code[20] != "A" else "B") + code[21:]
    h.rt.globals().M = damaged
    h.check(h.rt.eval("(ClasslessWildcard_API.DecodeBuild(M))") is None, "a damaged code is refused")
    h.rt.globals().M = code[:-3]
    h.check(h.rt.eval("(ClasslessWildcard_API.DecodeBuild(M))") is None, "a cut-off code is refused")

    # the tab
    fly["__shown"] = True
    CW.archTab = "STARTER"
    CW.RenderArchFly()
    h.check(str(fly["tabMine"]["__text"]) == "My Builds" and fly["tabStarter"] is None,
            "one page switch, naming the other page")
    h.click(fly["tabMine"])
    h.check(str(fly["title"]["__text"]) == "My Builds" and fly["bar"]["__shown"] is True
            and fly["empty"]["__shown"] is True, "My Builds shows its bar and says it is empty")
    h.check(str(fly["tabMine"]["__text"]) == "Starter Builds", "and the switch now leads back")

    # Save my build: the server sends the current build, the editor opens on it
    h.clear_sent()
    h.click(fly["bar"]["mine"])
    h.check(h.sent() == ["ARCHMINE"], "Save my build asks for the current build")
    h.recv("AMA|1752,772,")
    h.recv("AMT|12294:1,")
    h.recv("AME|")
    h.check(E["__shown"] is True and str(E["name"]["__text"]) == "Tester's build",
            "the editor opens on it, named for the character: %r" % str(E["name"]["__text"]))
    h.clear_sent()
    h.rt.execute("NOW = NOW + 1")
    E["__scripts"]["OnUpdate"](E, 0.5)
    sent = h.sent()
    h.check(sent[0] == "ARCHUP CLEAR" and "ARCHUP A 1752,772" in sent and "ARCHUP T 12294:1" in sent
            and sent[-1] == "ARCHPLANX Tester's build",
            "the editor previews the build on the server: %r" % sent)
    h.check(E["save"]["__enabled"] is False, "Save waits for the server's verdict")
    h.recv("APA|0|1752:0:1:1:0:1;772:1:4:4:0:1;")
    h.recv("APT|0|12294:2:1:1:10:12294;")
    h.recv("APE|0|3|66|1|71|")
    rows = E["rows"]
    h.check(str(rows[1]["level"]["__text"]) == "Lv 1" and str(rows[2]["level"]["__text"]) == "Lv 4"
            and str(rows[3]["rank"]["__text"]) == "1/1", "rows show their levels and the talent's rank: %r %r %r"
            % (str(rows[1]["level"]["__text"]), str(rows[2]["level"]["__text"]), str(rows[3]["rank"]["__text"])))
    h.check(E["save"]["__enabled"] is True and "Fits by level 80. Not saved yet." in str(E["verdict"]["__text"])
            and "3|r / 66" in str(E["budget"]["__text"]),
            "a clean verdict enables Save and shows the budget: %r" % str(E["budget"]["__text"]))
    # one level later moves that row alone, and asks the server again
    h.check(rows[2]["up"]["__enabled"] is False, "a row at its unlock level cannot come sooner")
    h.click(rows[1]["down"])
    h.check(list(E["build"]["abilities"].values()) == [1752, 772] and E["build"]["waitA"][1752] == 2
            and E["save"]["__enabled"] is False,
            "one level later moves that row alone and asks the server again")
    h.rt.execute("NOW = NOW + 1")
    E["__scripts"]["OnUpdate"](E, 0.5)
    h.recv("APE|0|3|66|1|71|")
    h.click(E["save"])
    saved = h.rt.eval("ClasslessWildcardDB.customBuilds")
    h.check(len(list(saved.values())) == 1 and str(saved[1].name) == "Tester's build"
            and list(saved[1].abilities.values()) == [1752, 772], "Save keeps it in the addon")
    # over budget is refused
    h.rt.execute("ClasslessWildcard_API.BuildEditorChanged(); NOW = NOW + 1")
    E["__scripts"]["OnUpdate"](E, 0.5)
    h.recv("APE|0|90|66|1|71|The build costs 90 Ability Essence. A Hero earns 66 by level 80.")
    h.check(E["save"]["__enabled"] is False and "costs 90 Ability Essence" in str(E["verdict"]["__text"]),
            "a build over budget cannot be saved, and says why")
    E["dirty"] = False
    E["__shown"] = False

    # the row: Build, Follow, Edit, Share, Delete
    CW.RenderArchFly()
    r = fly["rows"][1]
    h.check("Tester's build" in str(r["name"]["__text"]) and r["edit"]["__shown"] is True
            and r["share"]["__shown"] is True and r["del"]["__shown"] is True,
            "a saved build's row offers Edit, Share and Delete")
    h.clear_sent()
    h.click(r["apply"])
    h.check(g.LAST_POPUP == "CW_CLASSLESS_CUSTOM" and "ARCHUP CLEAR" in h.sent() and not any(s.startswith("ARCHCUSTOM") for s in h.sent()),
            "Follow uploads the build and asks first")
    h.clear_sent()
    g.StaticPopupDialogs["CW_CLASSLESS_CUSTOM"]["OnAccept"](g.LAST_POPUP_FRAME)
    h.check(h.sent()[0] == "ARCHCUSTOM Tester's build", "accepting follows it by name: %r" % h.sent()[:1])
    h.recv(state(0) + "|0|0|0|1|0|100|1|0|0|0|0|0|0|0|0|Tester's build")
    fly["__shown"] = True
    CW.archTab = "MINE"
    CW.RenderArchFly()
    h.check("Following" in str(fly["rows"][1]["name"]["__text"]) and str(fly["rows"][1]["apply"]["__text"]) == "Stop",
            "the followed build is marked and offers Stop")

    # Build on a saved build previews it in the build-order window
    h.clear_sent()
    h.click(fly["rows"][1]["view"])
    h.check("ARCHUP CLEAR" in h.sent() and h.sent()[-1] == "ARCHPLANX Tester's build" and CW.archPlan["__shown"] is True,
            "Build previews a saved build: %r" % h.sent()[-1])
    h.recv("APA|0|772:1:4;1752:0:4;")
    h.recv("APE|0|3|66|0|71|")
    h.check(str(CW.archPlan["rows"][1]["level"]["__text"]) == "Lv 4", "and draws its levels")
    CW.archPlan["__shown"] = False

    # Share and import
    h.click(fly["rows"][1]["share"])
    shared = str(S["box"]["__text"])
    h.check(S["__shown"] is True and shared.startswith("CWA1:") and str(S["go"]["__text"]) == "Send to party",
            "Share shows the build's code: %s..." % shared[:16])
    S["__shown"] = False
    CW.OpenShareWindow("import")
    S["box"]["__text"] = "CWA1:nonsense"
    h.click(S["go"])
    h.check(S["__shown"] is True and "damaged" in str(S["error"]["__text"]),
            "a bad code is refused in the window: %r" % str(S["error"]["__text"]))
    S["box"]["__text"] = code
    h.click(S["go"])
    h.check(S["__shown"] is False and E["__shown"] is True and str(E["name"]["__text"]) == "Frostfire Duelist",
            "a good code opens in the editor, unsaved")
    E["dirty"] = False
    E["__shown"] = False

    # Delete asks, then removes
    h.click(fly["rows"][1]["del"])
    g.StaticPopupDialogs["CW_CLASSLESS_DELETEBUILD"]["OnAccept"](g.LAST_POPUP_FRAME)
    h.check(len(list(h.rt.eval("ClasslessWildcardDB.customBuilds").values())) == 0, "Delete removes it after asking")

    # a build shared by a party member, in pieces
    h.rt.globals().M = code
    n = (len(code) + 199) // 200
    for i in range(n):
        piece = code[i * 200:(i + 1) * 200]
        h.events["__scripts"]["OnEvent"](h.events, "CHAT_MSG_ADDON", "CWSH", "%d/%d/%s" % (i + 1, n, piece), "PARTY", "Friend")
    h.check(g.LAST_POPUP == "CW_CLASSLESS_SHAREDBUILD" and "Friend" in str(g.LAST_POPUP_ARG),
            "a party member's build arrives and asks to be viewed: %r" % str(g.LAST_POPUP_ARG))

    # row warnings and Fix order
    CW.OpenBuildEditor(h.rt.eval("{ name = 'Messy', desc = '', abilities = { 47475, 133, 133 }, "
                                 "talents = { {1300, 2}, {1200, 1} } }"), None)
    h.rt.execute("ClasslessWildcard_API.talentInfo[1200] = { spell = 12294, rarity = 1, max = 2 }")
    h.rt.execute("NOW = NOW + 1")
    E["__scripts"]["OnUpdate"](E, 0.5)
    h.recv("APA|0|47475:1:0:70;133:0:1:1;")
    h.recv("APT|0|12295:1:2:2:10:1300;12294:1:1:2:10:1200;")
    h.recv("APW|0|A:0:never:0;A:2:twice:0;T:0:needs:1200;")
    h.recv("APE|0|9|66|3|71|Mortal Strike would never be bought in this order by level 80.")
    rows = E["rows"]
    h.check(str(rows[1]["level"]["__text"]) == "|cffff5544!|r" and "never bought" in str(rows[1]["warning"])
            and "already in the build" in str(rows[3]["warning"]) and rows[2]["warning"] is None,
            "warned rows are marked and say why: %r / %r" % (rows[1]["warning"], rows[3]["warning"]))
    h.check("needs Spell 12294 earlier" in str(rows[4]["warning"]), "a talent names what it needs: %r" % rows[4]["warning"])
    h.check(E["fix"]["__shown"] is True and E["save"]["__enabled"] is False, "Fix order is offered, Save is not")
    h.clear_sent()
    h.click(E["fix"])
    h.check(list(E["build"]["abilities"].values()) == [133, 47475]
            and [list(t.values()) for t in E["build"]["talents"].values()] == [[1200, 1], [1300, 1], [1300, 2]],
            "Fix order sorts abilities by unlock, drops the repeat and puts the talent's ranks below what it needs: %r / %r"
            % (list(E["build"]["abilities"].values()), [list(t.values()) for t in E["build"]["talents"].values()]))
    h.rt.execute("NOW = NOW + 1")
    E["__scripts"]["OnUpdate"](E, 0.5)
    h.check(h.sent()[-1] == "ARCHPLANX Messy", "and asks the server again")
    h.recv("APE|0|9|66|3|71|")
    h.check(E["fix"]["__shown"] is False and E["save"]["__enabled"] is True, "a clean build hides Fix order and can be saved")
    E["dirty"] = False
    E["__shown"] = False

    # the commands
    h.rt.execute('SlashCmdList["CLASSLESSWILDCARD"]("import")')
    h.check(S["__shown"] is True and str(S["go"]["__text"]) == "Import", "/cw import opens the import window")
    S["__shown"] = False
    fly["__shown"] = False
    h.rt.execute('SlashCmdList["CLASSLESSWILDCARD"]("builds")')
    h.check(fly["__shown"] is True and str(fly["title"]["__text"]) == "My Builds", "/cw builds opens My Builds")

    # a starter build copied into My Builds, from its build-order window
    CW.OpenArchPlan(h.rt.eval("{ id = 3, name = 'Battle Mage', desc = 'Armored caster.' }"))
    h.check(CW.archPlan["copy"]["__shown"] is True, "a starter build's window offers Copy to My Builds")
    # a starter build is an entry per ability and per talent rank, each with
    # the level it is bought at: the second ability two levels after it
    # unlocks, the talent's ranks at 10, 12 and 15
    h.recv("APA|3|133:1:1:1:0:1;1752:0:6:4:0:1;")
    h.recv("APT|3|12294:2:1:3:10:1234:10;12294:2:2:3:12:1234:10;12294:2:3:3:15:1234:10;")
    h.recv("APE|3|5|66|3|71|")
    h.click(CW.archPlan["copy"])
    wa, wt = E["build"]["waitA"], E["build"]["waitT"]
    h.check(E["__shown"] is True and str(E["name"]["__text"]) == "Battle Mage (copy)"
            and list(E["build"]["abilities"].values()) == [133, 1752]
            and [list(t.values()) for t in E["build"]["talents"].values()] == [[1234, 1], [1234, 2], [1234, 3]],
            "Copy opens the editor on the same build, each talent rank a row of its own")
    h.check(wa[133] is None and wa[1752] == 6 and wt["1234:1"] is None and wt["1234:2"] == 12 and wt["1234:3"] == 15,
            "and every entry keeps the level the archetype buys it at: %r %r %r"
            % (wa[1752], wt["1234:2"], wt["1234:3"]))
    E["dirty"] = False
    E["__shown"] = False

    # Build from the first-login wizard: the panel is closed then, so a window
    # left on the panel would be hidden with it and never seen
    wiz, panel = g.ClasslessWildcardWizard, g.ClasslessWildcardFrame
    wiz["__shown"], panel["__shown"] = True, False
    CW.OpenArchPlan(h.rt.eval("{ id = 3, name = 'Battle Mage', desc = 'Armored caster.' }"))
    P = CW.archPlan
    h.check(P["__shown"] is True and P["__parent"]["__name"] == "ClasslessWildcardWizard" and P["__strata"] == "FULLSCREEN_DIALOG",
            "Build from the wizard opens the build order over the wizard: parent %r, strata %r"
            % (P["__parent"] and P["__parent"]["__name"], P["__strata"]))
    P["__shown"], wiz["__shown"], panel["__shown"] = False, False, True
    CW.OpenArchPlan(h.rt.eval("{ id = 3, name = 'Battle Mage', desc = 'Armored caster.' }"))
    h.check(P["__parent"]["__name"] == "ClasslessWildcardFrame" and P["__strata"] == "DIALOG",
            "and from the panel it goes back on the panel: parent %r, strata %r"
            % (P["__parent"] and P["__parent"]["__name"], P["__strata"]))
    P["__shown"], panel["__shown"] = False, False

    # The editor lives in the My Build column, and the lists beside it are its
    # picker: a click adds, a right-click takes out, nothing is bought.
    fly["__shown"] = True
    CW.archTab = "MINE"
    CW.abilScope, CW.talScope = 1, 1
    h.clear_sent()
    CW.OpenBuildEditor(h.rt.eval("CB"), None)
    h.check(fly["__shown"] is False, "opening the editor clears My Builds off the lists")
    h.check(CW.abilScope == 2 and CW.talScope == 2 and str(CW.abilScopeBtn["__text"]) == "Any level",
            "the lists show every level while a build is drafted")
    h.check(CW.buildRows[1]["__shown"] is False and E["__shown"] is True,
            "the My Build column gives way to the editor")
    # A click raises the toplevel panel; the editor must climb back over it,
    # or the panel's opaque ground hides it while it still takes clicks.
    panel = h.rt.eval("ClasslessWildcardFrame")
    panel["__level"] = (E["__level"] or 0) + 5
    E["__scripts"]["OnUpdate"](E, 0.1)
    h.check(E["__level"] > panel["__level"], "the editor stays above the panel after the panel is raised: %r over %r"
            % (E["__level"], panel["__level"]))
    h.recv("AB|1|0|1|5308:1:2:0:0:24:2;")
    w = CW.abilEntries[1]
    h.clear_sent()
    h.click(w)
    h.click(w)
    h.check(list(E["build"]["abilities"].values())[-1] == 5308
            and list(E["build"]["abilities"].values()).count(5308) == 1,
            "a click on an ability row adds it to the end of the build, once")
    h.check(not any(m.startswith("BUY") for m in h.sent()), "and buys nothing: %r" % h.sent())
    h.check(w["draftTint"]["__shown"] is True and w["check"]["__shown"] is True,
            "the row is tinted and ticked as in the build")
    w["__scripts"]["OnClick"](w, "RightButton")
    h.check(5308 not in list(E["build"]["abilities"].values()) and w["draftTint"]["__shown"] is False,
            "a right-click takes it back out")
    h.recv("TL|161|0|1|1234:12294:2:0:3:6:1;")
    tw = CW.talEntries[1]
    h.click(tw)
    h.click(tw)
    tal = [list(t.values()) for t in E["build"]["talents"].values()]
    h.check([1234, 2] in tal, "a talent row adds it, then a rank more: %r" % tal)
    h.check("2/3" in str(tw["name"]["__text"]), "and shows the build's rank: %r" % str(tw["name"]["__text"]))
    tw["__scripts"]["OnClick"](tw, "RightButton")
    tal = [list(t.values()) for t in E["build"]["talents"].values()]
    h.check([1234, 1] in tal, "a right-click on a talent takes one rank off: %r" % tal)
    # Escape closes the editor before the panel, and asks over unsaved changes
    CW.SyncEscape()
    listed = [str(v) for v in g.UISpecialFrames.values()]
    h.check("ClasslessWildcardBuildEditor" in listed and "ClasslessWildcardFrame" not in listed,
            "with the editor open, Escape would close the editor and leave the panel: %r" % listed)
    g.LAST_POPUP = None
    E["__shown"] = False
    E["__scripts"]["OnHide"](E)
    h.check(g.LAST_POPUP == "CW_CLASSLESS_DISCARDBUILD" and E["__shown"] is True and E["build"] is not None,
            "Escape with changes asks first, and the editor stays until answered")
    # Close with changes asks; accepting leaves the editor and puts things back
    h.click(E["cancel"])
    h.check(g.LAST_POPUP == "CW_CLASSLESS_DISCARDBUILD" and E["__shown"] is True, "closing with changes asks first")
    g.StaticPopupDialogs["CW_CLASSLESS_DISCARDBUILD"]["OnAccept"](g.LAST_POPUP_FRAME)
    h.check(E["__shown"] is False and CW.abilScope == 1 and CW.talScope == 1,
            "closing restores the lists' own level choice")
    h.check(fly["__shown"] is True and str(fly["title"]["__text"]) == "My Builds",
            "and goes back to My Builds, where it was opened from")
    h.recv("AB|1|0|1|5308:1:2:0:0:24:2;")
    h.check(w["draftTint"]["__shown"] is False and CW.buildRows[1] is not None, "with the editor closed the rows are plain again")
    h.click(w)
    h.check(E["build"] is None, "and a click no longer goes to a draft")

    # A long list keeps its place when it is drawn again
    h.rt.execute("ClasslessWildcardDB.customBuilds = {} for i = 1, 12 do "
                 "ClasslessWildcardDB.customBuilds[i] = { name = 'B' .. i, desc = '', abilities = { 47475 }, talents = {} } end")
    CW.archTab = "MINE"
    CW.RenderArchFly()
    sc = CW.archFly["list"]["scroll"]
    h.check(sc["__vscroll"] == 0, "a long My Builds list opens at the top")
    sc.SetVerticalScroll(sc, 300)
    CW.RenderArchFly()
    h.check(sc["__vscroll"] == 300, "drawn again, it keeps its place: %r" % sc["__vscroll"])
    h.rt.execute("for i = 12, 7, -1 do table.remove(ClasslessWildcardDB.customBuilds, i) end")
    CW.RenderArchFly()
    h.check(0 < sc["__vscroll"] < 300, "a shorter list keeps as much of the place as it can: %r" % sc["__vscroll"])
    CW.archTab = "STARTER"
    CW.RenderArchFly()
    h.check(sc["__vscroll"] == 0, "the other page starts at the top")
    h.rt.execute("ClasslessWildcardDB.customBuilds = {}")
    fly["__shown"] = False
    CW.archTab = "STARTER"


def test_build_levels(h):
    print("--- Build editor: each entry has a level of its own")
    CW, g = h.CW, h.g
    E = CW.buildEditor
    h.recv(state(0))
    # the shipped schedule: 3 AE at level 1, 1 a level from 4; 1 TE a level from 10
    h.rt.execute("local r = ClasslessWildcard_API.rules; r.startAE, r.aeStart, r.aePer, r.teStart, r.tePer, r.maxLevel "
                 "= 3, 4, 1, 10, 1, 80; ClasslessWildcard_API.talentCost, ClasslessWildcard_API.talentFlat = 1, false; "
                 "for _, id in ipairs({ 100, 200, 300, 5308, 6343 }) do ClasslessWildcard_API.abilityInfo[id] = nil end")
    CW.OpenBuildEditor(h.rt.eval("{ name = 'Levels', desc = '', abilities = { 100, 200, 300 }, "
                                 "talents = { {9000, 1}, {9001, 1} } }"), None)
    h.rt.execute("NOW = NOW + 1")
    E["__scripts"]["OnUpdate"](E, 0.5)

    def plan(costs=(1, 1, 2)):
        # spell:rarity:level:unlock:free:cost
        h.recv("APA|0|100:0:1:1:0:%d;200:0:4:4:0:%d;300:0:10:10:0:%d;" % costs)
        h.recv("APT|0|12294:1:1:3:10:9000:10;12295:1:1:2:20:9001:20;")
        h.recv("APE|0|4|80|2|71|")
    plan()
    h.check(h.rt.eval("(ClasslessWildcard_API.talentInfo[9001] or {}).tier") == 20
            and h.rt.eval("(ClasslessWildcard_API.abilityInfo[300] or {}).cost") == 2,
            "the preview gives each talent's tier and each ability's price")
    rows = E["rows"]

    def order():
        return list(E["build"]["abilities"].values())

    def wait(kind, i):
        w = E["build"]["waitA" if kind == "A" else "waitT"]
        return w[i] if w is not None else None

    def levels():
        return [str(rows[i]["level"]["__text"]) for i in range(1, 6)]

    h.check(levels() == ["Lv 1", "Lv 4", "Lv 10", "Lv 10", "Lv 20"],
            "a build that fits keeps its levels, each the level it is available at: %r" % levels())
    h.check(rows[1]["up"]["__enabled"] is False and rows[1]["down"]["__enabled"] is True,
            "a row at the level it becomes available cannot come sooner, and can go later")

    # one level later: that row alone
    h.click(rows[1]["down"])
    h.check(wait("A", 100) == 2 and wait("A", 200) is None and wait("A", 300) is None and order() == [100, 200, 300],
            "one level later moves that row alone: %r %r" % (wait("A", 100), order()))
    # typing a level
    h.click(rows[1]["levelBtn"])
    box = E["levelBox"]
    h.check(box["__shown"] is True and str(box["__text"]) == "2", "clicking the level opens a box with it")
    box["__text"] = "20"
    box["__scripts"]["OnEnterPressed"](box)
    h.check(order() == [200, 300, 100] and wait("A", 100) == 20 and wait("A", 200) is None
            and wait("A", 300) is None and box["__shown"] is False,
            "a typed level moves that row to its place and leaves the others where they were: %r" % order())
    h.check(levels()[:3] == ["Lv 4", "Lv 10", "|cffffd100Lv 20|r"],
            "the others keep their levels, the held one reads gold: %r" % levels()[:3])
    # the wheel: up is sooner, that row only
    rows[3]["levelBtn"]["__scripts"]["OnMouseWheel"](rows[3]["levelBtn"], 1)
    h.check(wait("A", 100) == 19 and wait("A", 300) is None, "the wheel moves that row a level: %r" % wait("A", 100))
    E["sortDue"] = None
    E["wheeling"] = None

    # The essence decides how soon. With the third ability costing 9 at level
    # 10, level 10 is spent out, so the first cannot be set at 5: it stops at
    # the earliest level the build has the essence for it, and nothing else
    # moves.
    h.rt.execute("ClasslessWildcard_API.abilityInfo[300].cost = 9")
    h.click(rows[3]["levelBtn"])
    box["__text"] = "5"
    box["__scripts"]["OnEnterPressed"](box)
    h.check(wait("A", 100) == 11 and wait("A", 300) is None and wait("A", 200) is None,
            "an entry set too soon stops at the earliest level the essence covers, 11: %r" % wait("A", 100))
    i100 = order().index(100) + 1
    h.check(rows[i100]["up"]["__enabled"] is False, "and cannot come any sooner")

    # A new ability goes in at the earliest level the build can afford it
    h.recv("AB|1|0|1|5308:1:30:0:0:24:2;")
    h.click(CW.abilEntries[1])
    h.check(5308 in order() and wait("A", 5308) == 41 and wait("A", 100) == 11,
            "a new ability goes in at the earliest level the build affords it, 41, and nothing else moves: %r"
            % wait("A", 5308))
    # and one the essence never reaches is refused
    h.recv("AB|1|0|1|5308:1:30:0:0:24:2;6343:1:90:0:0:6:2;")
    before = order()
    h.click(CW.abilEntries[2])
    h.check(order() == before and 6343 not in order(), "an ability the essence never reaches is refused")

    # Talents: a rank more stays at that talent's level when the Talent
    # Essence is there, or moves that talent alone to the first level it is.
    # 9000 (tier 10) and 9001 (tier 20) hold one rank each.
    tw = CW.talEntries[1]
    h.rt.globals().TW = tw
    h.rt.execute("TW:Show(); ClasslessWildcard_API.BrowserRowHook(TW, 'T', "
                 "{ talentId = 9001, spell = 12295, rarity = 1, max = 3, row = 2 })")
    h.click(tw)
    tal = [list(t.values()) for t in E["build"]["talents"].values()]
    h.check([9001, 1] in tal and [9001, 2] in tal and wait("T", "9001:2") is None and wait("T", "9000:1") is None,
            "rank 2 is a row of its own, at level 20 where it fits, and nothing moves: %r" % tal)
    # each click redraws the lists, so the row is pointed at the talent again
    for _ in range(2):
        h.rt.execute("TW:Show(); ClasslessWildcard_API.BrowserRowHook(TW, 'T', "
                     "{ talentId = 9000, spell = 12294, rarity = 1, max = 5, row = 0 })")
        h.click(tw)
    tal = [list(t.values()) for t in E["build"]["talents"].values()]
    h.check([9000, 2] in tal and [9000, 3] in tal and wait("T", "9000:1") is None
            and wait("T", "9000:2") == 11 and wait("T", "9000:3") == 12
            and wait("T", "9001:1") is None and wait("T", "9001:2") is None,
            "each rank is a row of its own, at the first level the Talent Essence covers it, 11 and 12; "
            "nothing else moves: %r %r %r" % (tal, wait("T", "9000:2"), wait("T", "9000:3")))

    # Each rank's level is its own. Holding rank 3 back moves rank 3 alone;
    # rank 2 then cannot go past it, and rank 1 cannot go past rank 2.
    def trow(tid, rank):
        tl = [list(t.values()) for t in E["build"]["talents"].values()]
        return rows[len(order()) + tl.index([tid, rank]) + 1]
    def type_level(r, lv):
        h.click(r["levelBtn"])
        box["__text"] = str(lv)
        box["__scripts"]["OnEnterPressed"](box)
    type_level(trow(9000, 3), 30)
    h.check(wait("T", "9000:3") == 30 and wait("T", "9000:2") == 11 and wait("T", "9000:1") is None,
            "rank 3 held to 30 moves rank 3 alone: %r %r" % (wait("T", "9000:2"), wait("T", "9000:3")))
    type_level(trow(9000, 2), 45)
    h.check(wait("T", "9000:2") == 30 and wait("T", "9000:3") == 30,
            "rank 2 cannot go past rank 3, so it stops at 30: %r" % wait("T", "9000:2"))
    type_level(trow(9000, 1), 50)
    h.check(wait("T", "9000:1") == 30 and trow(9000, 1)["down"]["__enabled"] is False,
            "rank 1 cannot go past rank 2 either, and its later arrow is off: %r" % wait("T", "9000:1"))
    type_level(trow(9000, 1), 1)
    type_level(trow(9000, 2), 1)
    h.check(wait("T", "9000:1") is None and wait("T", "9000:2") == 11 and wait("T", "9000:3") == 30,
            "back down, each rank stops at the first level the essence covers: %r %r"
            % (wait("T", "9000:1"), wait("T", "9000:2")))

    # what the server is sent
    h.clear_sent()
    h.rt.execute("NOW = NOW + 1")
    E["__scripts"]["OnUpdate"](E, 0.5)
    sent = h.sent()
    h.check(any(s.startswith("ARCHUP A ") and "100@11" in s and "5308@41" in s for s in sent),
            "the upload carries each held level: %r" % sent)
    h.check(any(s.startswith("ARCHUP T ") and "9000:1," in s and "9000:2@11" in s and "9000:3@30" in s for s in sent),
            "each talent rank goes to the server as its own entry with its own level: %r" % sent)
    plan((1, 1, 9))
    # the code carries it, and a build with nothing held keeps its old code
    h.rt.globals().B = E["build"]
    h.rt.execute("C2 = ClasslessWildcard_API.EncodeBuild(B); D2 = ClasslessWildcard_API.DecodeBuild(C2)")
    h.check(h.rt.eval("D2.waitA[100]") == 11 and h.rt.eval("D2.waitA[5308]") == 41, "a share code keeps the held levels")
    plain = h.rt.eval("ClasslessWildcard_API.EncodeBuild({ name = 'P', desc = '', abilities = { 1, 2 }, talents = {} })")
    plain2 = h.rt.eval("ClasslessWildcard_API.EncodeBuild({ name = 'P', desc = '', abilities = { 1, 2 }, talents = {}, "
                       "waitA = {}, waitT = {} })")
    held = h.rt.eval("ClasslessWildcard_API.EncodeBuild({ name = 'P', desc = '', abilities = { 1, 2 }, talents = {}, "
                     "waitA = { [2] = 30 }, waitT = {} })")
    h.check(str(plain) == str(plain2) and str(plain) != str(held)
            and h.rt.eval("ClasslessWildcard_API.DecodeBuild('%s').waitA[2]" % held) == 30,
            "nothing held writes the old code; a held level writes the new one and reads back")
    # Save keeps them
    h.rt.execute("ClasslessWildcardDB.customBuilds = {}")
    E["verdictOk"] = True
    h.click(E["save"])
    h.check(h.rt.eval("ClasslessWildcardDB.customBuilds[1].waitA[100]") == 11, "Save keeps the held levels")

    # The level box sits over the label, which hides while it is open
    h.check(order()[0] == 200, "the level-4 ability leads: %r" % order())
    r1 = rows[1]
    h.click(r1["levelBtn"])
    h.check(box["__shown"] is True and r1["level"]["__shown"] is False,
            "the level box takes the label's place while it is open")
    box["__scripts"]["OnEscapePressed"](box)
    h.check(box["__shown"] is False and r1["level"]["__shown"] is True and wait("A", 200) is None,
            "Escape closes the box, puts the label back and keeps the old level")

    # The wheel leaves the row under the cursor until it rests, then sorts
    wheel = rows[1]["levelBtn"]["__scripts"]["OnMouseWheel"]
    for _ in range(9):
        wheel(rows[1]["levelBtn"], -1)
    h.check(wait("A", 200) == 13 and order()[0] == 200,
            "turning the wheel past other rows' levels leaves the row where it is: %r, %r" % (wait("A", 200), order()))
    h.check(str(rows[1]["level"]["__text"]) == "|cffffd100Lv 13|r",
            "and the row shows the level chosen as it turns: %r" % str(rows[1]["level"]["__text"]))
    h.check("Checking the build" in str(E["verdict"]["__text"]) and E["save"]["__enabled"] is False,
            "after a change the editor says it is checking, and Save waits: %r" % str(E["verdict"]["__text"]))
    h.clear_sent()
    h.rt.execute("NOW = NOW + 0.5")
    E["__scripts"]["OnUpdate"](E, 0.5)
    h.check(order()[0] == 200, "still in place half a second after the last notch: %r" % order())
    h.check("ARCHUP A 300,100@11,200@13,5308@41" in h.sent(),
            "but the server is asked about the build in level order: %r" % h.sent())
    plan((1, 1, 9))
    h.rt.execute("NOW = NOW + 1")
    E["__scripts"]["OnUpdate"](E, 1)
    h.check(order() == [300, 100, 200, 5308] and E["sortDue"] is None and wait("A", 100) == 11,
            "once the wheel has rested the row takes its place, the others unmoved: %r" % order())

    # An ability that comes free with another entry: the fifth field says so
    h.recv("APA|0|300:0:10:10:1:9;100:0:11:1:0:1;200:0:13:4:0:1;5308:1:41:24:0:30;")
    h.recv("APT|0|12294:1:1:3:10:9000:10;12295:1:1:2:20:9001:20;")
    h.recv("APE|0|3|66|2|71|")
    h.check(str(rows[1]["rank"]["__text"]) == "|cffaaaaaafree|r" and str(rows[1]["level"]["__text"]) == "Lv 10",
            "a free ability reads free, at its level: %r / %r"
            % (str(rows[1]["rank"]["__text"]), str(rows[1]["level"]["__text"])))

    # A build saved under the old rule, that runs short at its unlock levels,
    # is pinned once to the levels it was bought at then
    E["dirty"] = False
    CW.FinishBuildEditor()
    CW.OpenBuildEditor(h.rt.eval("{ name = 'Old', desc = '', abilities = { 100, 200, 300 }, talents = {} }"), None)
    h.rt.execute("NOW = NOW + 1")
    E["__scripts"]["OnUpdate"](E, 0.5)
    h.recv("APA|0|100:0:1:1:0:3;200:0:4:4:0:3;300:0:10:10:0:9;")
    h.recv("APE|0|15|80|0|71|")
    h.check(wait("A", 100) is None and wait("A", 200) == 6 and wait("A", 300) == 15,
            "an old build that runs short gets the levels it was bought at: %r %r %r"
            % (wait("A", 100), wait("A", 200), wait("A", 300)))

    # Adding to a long draft scrolls the list to the new row
    E["dirty"] = False
    CW.FinishBuildEditor()
    h.rt.execute("for i = 1, 14 do ClasslessWildcard_API.abilityInfo[70000 + i] = { unlock = 1, cost = 0 } end")
    CW.OpenBuildEditor(h.rt.eval("{ name = 'Long', desc = '', abilities = { 70001, 70002, 70003, 70004, 70005, "
                                 "70006, 70007, 70008, 70009, 70010, 70011, 70012, 70013, 70014 }, talents = {} }"), None)
    E["scroll"]["__h"] = 100
    E["scroll"].SetVerticalScroll(E["scroll"], 0)
    h.recv("AB|1|0|1|70099:0:1:0:0:60:2;")
    h.click(CW.abilEntries[1])
    vs = E["scroll"]["__vscroll"] or 0
    new = [r for r in E["rows"].values() if r["revealKey"] == "A70099"][0]
    h.check(vs > 0 and new["top"] >= vs and new["top"] + 20 <= vs + 100,
            "adding to a long build scrolls the list so the new row shows: row at %r, view %r to %r"
            % (new["top"], vs, vs + 100))

    # A build saved with one entry for a talent's ranks opens as one row per
    # rank; the level it held the talent back to goes to the first
    E["dirty"] = False
    CW.FinishBuildEditor()
    CW.OpenBuildEditor(h.rt.eval("{ name = 'Old ranks', desc = '', abilities = {}, talents = { {9000, 3} }, "
                                 "waitA = {}, waitT = { [9000] = 15 } }"), None)
    tl = [list(t.values()) for t in E["build"]["talents"].values()]
    h.check(tl == [[9000, 1], [9000, 2], [9000, 3]] and wait("T", "9000:1") == 15 and wait("T", 9000) is None,
            "an old one-entry talent opens as a row per rank, the first held where the talent was: %r" % tl)

    E["dirty"] = False
    CW.FinishBuildEditor()
    if CW.archFly:
        CW.archFly["__shown"] = False


def test_challenge_tracker(h):
    print("--- Challenge tracker: what a run is counting, on screen while playing")
    CW, g = h.CW, h.g
    f = CW.tracker
    h.recv("CH|15|Hourglass|3|500|A level clock.|0|0|0|%s the Unhurried")
    h.recv("CH|4|Pursued|3|600|A hunter finds you.|0|0|0|")
    h.recv("CH|18|Berserker|3|450|Fight hurt.|0|0|0|")
    h.recv("CH|1|Nemesis|5|500|Whatever kills you grows.|0|0|0|")
    h.recv("CH|5|Glass|3|400|Half health.|0|0|0|")
    h.recv("CHE|")

    h.recv("RT|0|0|0|0|0|0|0|")
    h.check(f["__shown"] is False, "no run, no tracker")

    # Hourglass: a draining bar that counts down between server updates
    h.recv("RT|15|2|3|1500|1800|0|300|")
    h.check(f["__shown"] is True and "Hourglass" in str(f["name"]["__text"]),
            "a Hourglass run shows the tracker: %r" % str(f["name"]["__text"]))
    h.check([bool(f["pips"][k]["gem"]["__shown"]) for k in range(1, 7)] == [False, False, False, True, True, False]
            and [bool(f["pips"][k]["__shown"]) for k in range(1, 7)] == [False, False, False, True, True, True],
            "three lives, two left, drawn as hearts")
    h.check(f["bar"]["__shown"] is True and "25:00 left" in str(f["bar"]["text"]["__text"]),
            "the clock reads 25:00: %r" % str(f["bar"]["text"]["__text"]))
    # Its click opens the challenge page. The page is the panel's child, so
    # with the panel closed (the usual case while playing) it has to open the
    # panel too, or the click shows nothing.
    panel = g.ClasslessWildcardFrame
    panel["__shown"] = False
    CW.runFly["__shown"] = False
    f["__scripts"]["OnClick"](f)
    h.check(panel["__shown"] is True and CW.runFly["__shown"] is True,
            "clicking the tracker with the panel closed opens the panel and the challenge page (%s, %s)"
            % (panel["__shown"], CW.runFly["__shown"]))
    h.check(CW.runFly["selected"] == 15, "on the run's own challenge (%s)" % CW.runFly["selected"])
    CW.runFly["__shown"] = False
    panel["__shown"] = False
    h.check(abs(float(f["bar"]["__value"]) - 1500 / 1800.0) < 1e-6, "the bar is the share of the level's time left")
    h.rt.execute("NOW = NOW + 61")
    f["__scripts"]["OnUpdate"](f, 1.0)
    h.check("23:59 left" in str(f["bar"]["text"]["__text"]),
            "it counts down on its own: %r" % str(f["bar"]["text"]["__text"]))
    h.recv("RT|15|2|3|250|1800|0|300|")
    h.check(list(f["bar"]["__rgb"].values()) == [1, 0.55, 0], "orange once the warning time is reached")
    h.recv("RT|15|2|3|40|1800|0|300|")
    h.check(list(f["bar"]["__rgb"].values()) == [0.9, 0.15, 0.1], "red in the last minute")
    h.recv("RT|15|2|3|40|1800|1|300|")
    h.rt.execute("NOW = NOW + 30")
    f["__scripts"]["OnUpdate"](f, 1.0)
    h.check("0:40" in str(f["bar"]["text"]["__text"]) and "paused" in str(f["bar"]["text"]["__text"]),
            "paused, the clock holds still and says so: %r" % str(f["bar"]["text"]["__text"]))

    # Pursued: whether the hunter is out
    h.recv("RT|4|3|3|0|0|0|0|")
    h.check(f["bar"]["__shown"] is False and "No hunter" in str(f["line"]["__text"]),
            "Pursued with no hunter out: %r" % str(f["line"]["__text"]))
    h.recv("RT|4|3|3|1|42|0|0|")
    h.check("hunter is on you" in str(f["line"]["__text"]) and "42" in str(f["line"]["__text"]),
            "and with one on you: %r" % str(f["line"]["__text"]))

    # Berserker: the health band, from the server's thresholds
    h.recv("RT|18|3|3|35|75|30|0|")
    h.rt.execute("function UnitHealth() return 20 end")
    f["__scripts"]["OnUpdate"](f, 1.0)
    h.check("Below 35%" in str(f["line"]["__text"]), "below the low line: %r" % str(f["line"]["__text"]))
    h.rt.execute("function UnitHealth() return 50 end")
    f["__scripts"]["OnUpdate"](f, 1.0)
    h.check(str(f["line"]["__text"]) == "Normal damage", "between the lines: %r" % str(f["line"]["__text"]))
    h.rt.execute("function UnitHealth() return 90 end")
    f["__scripts"]["OnUpdate"](f, 1.0)
    h.check("Above 75%: 30% less damage" in str(f["line"]["__text"]), "above the high line: %r" % str(f["line"]["__text"]))
    h.rt.execute("function UnitHealth() return 100 end")

    # Nemesis: the count on screen, the names on hover
    h.recv("RT|1|4|5|2|0|0|0|")
    h.recv("NLB|")
    h.recv("NL|Defias Thug|Ironhide|Marked|2|Ironhide|?|Westfall|50.0|40.0")
    h.recv("NL|Kobold Miner|Bloodsworn|Sworn|4|?|?|Elwynn Forest|0.0|0.0")
    h.recv("NLE|")
    h.check("2 nemeses" in str(f["line"]["__text"]), "the nemeses are counted: %r" % str(f["line"]["__text"]))
    f["__scripts"]["OnEnter"](f)
    tip = str(h.rt.eval("TipText()"))
    h.check("Defias Thug Ironhide" in tip and "Kobold Miner Bloodsworn" in tip and "Sworn +4 levels" in tip,
            "and named on hover: %r" % tip[-160:])
    f["__scripts"]["OnLeave"](f)
    h.recv("NLB|")
    h.recv("NLE|")

    # A rule with nothing to count is just the name and the lives.
    h.recv("RT|5|3|3|0|0|0|0|")
    h.check(f["bar"]["__shown"] is False and f["line"]["__shown"] is False and f["__h"] == 32,
            "Glass shows only its name and lives")

    # /cw tracker hides it, and again shows it
    h.rt.execute('SlashCmdList["CLASSLESSWILDCARD"]("tracker")')
    h.check(f["__shown"] is False, "/cw tracker hides it")
    h.rt.execute('SlashCmdList["CLASSLESSWILDCARD"]("tracker")')
    h.check(f["__shown"] is True, "and shows it again")
    # The Settings panel's checkbox is the same setting as /cw tracker.
    setfly = CW.setFly
    tcb = setfly["trackerCheck"]
    CW.RenderSettings()
    h.check(tcb["__checked"] is True, "Settings shows the tracker as on")
    tcb["__checked"] = False
    tcb["__scripts"]["OnClick"](tcb)
    h.check(f["__shown"] is False and g.ClasslessWildcardDB.trackerOff is True,
            "unticking it hides the tracker and saves that account-wide")
    setfly["__shown"] = True
    h.rt.execute('SlashCmdList["CLASSLESSWILDCARD"]("tracker")')
    h.check(f["__shown"] is True and tcb["__checked"] is True,
            "/cw tracker shows it again, and the open panel ticks itself to match")
    setfly["__shown"] = False
    f["__point"] = None
    CW.ResetTrackerPosition()
    pt = [str(x) for x in f["__point"].values()]
    h.check(pt[0] == "TOP" and g.ClasslessWildcardDB.trackerPos is None,
            "Reset tracker position puts it back at the top and forgets the drag: %r" % pt)
    h.check(str(setfly["trackerReset"]["__text"]) == "Reset tracker position", "with its own button in Settings")

    h.recv("RT|0|0|0|0|0|0|0|")
    h.check(f["__shown"] is False, "the run over, it goes away")


def main():
    try:
        h = Harness()
    except Exception as e:  # a load-time error is a failure, not a crash
        print("FAIL: addon did not load: %s" % e)
        return 1
    print("addon loaded: %d frames" % len(h.g.FRAMES))
    test_archetypes(h)
    test_draw_layers(h)
    test_intro(h)
    test_wizard(h)
    test_browser(h)
    test_level_rule(h)
    test_low_rank_tooltips(h)
    test_state_packet(h)
    test_auto_hand(h)
    test_hand_animation(h)
    test_hand_tiers(h)
    test_reveal_tooltip(h)
    test_reveal_tiers(h)
    test_starting_hand(h)
    test_hand_info(h)
    test_locks(h)
    test_lock_window(h)
    test_rebirth(h)
    test_challenge_runs(h)
    test_talent_reroll(h)
    test_reveal_layout(h)
    test_resource_bars(h)
    test_settings(h)
    test_layering(h)
    test_spell_corrections(h)
    test_action_usable(h)
    test_pet_talents(h)
    test_talents_key(h)
    test_talents_tooltip(h)
    test_default_scope(h)
    test_paperdoll(h)
    test_stats(h)
    test_stats_refresh(h)
    test_nemesis_border(h)
    test_elite_world_border(h)
    test_nemesis_slain(h)
    test_nemesis_titles_and_charms(h)
    test_confirms(h)
    test_escape(h)
    test_help_text(h)
    test_spellbook(h)
    test_talent_unlearn(h)
    test_tree_header(h)
    test_challenge_tracker(h)
    test_dealt_hand(h)
    test_custom_builds(h)
    test_build_levels(h)
    if h.failures:
        print("\n%d check(s) FAILED" % h.failures)
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
