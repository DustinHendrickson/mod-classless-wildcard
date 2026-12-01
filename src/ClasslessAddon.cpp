/*
 * mod-classless-wildcard
 * Copyright (C) 2026 Dustin Hendrickson
 *
 * This program is free software; you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation; either version 2 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful, but
 * WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
 * General Public License for more details.
 *
 * Addon bridge: the ClasslessWildcard client addon talks to the server by
 * whispering ITSELF on the addon channel ("CWCL\t<command>"). We intercept
 * those in the whisper chat hook (which fires for LANG_ADDON), execute the
 * request against ClasslessMgr, and answer with addon whisper packets the
 * client receives as CHAT_MSG_ADDON events. No client patch required.
 */

#include "Chat.h"
#include "ClasslessMgr.h"
#include "DBCStores.h"
#include "Player.h"
#include "ScriptMgr.h"
#include "SharedDefines.h"
#include "SpellDefines.h"
#include "SpellInfo.h"
#include "SpellMgr.h"
#include "StringConvert.h"
#include "StringFormat.h"
#include "Tokenize.h"
#include "WorldPacket.h"
#include "World.h"
#include "WorldSession.h"

#include <cmath>

using namespace ClasslessWildcard;

namespace ClasslessWildcard
{
    // raw push to the client addon, callable from anywhere in the module
    void PushAddon(Player* player, std::string const& body)
    {
        WorldPacket data;
        ChatHandler::BuildChatPacket(data, CHAT_MSG_WHISPER, LANG_ADDON, player, player,
            std::string("CWCL\t") + body);
        player->GetSession()->SendPacket(&data);
    }
}

namespace
{
    constexpr char ADDON_PREFIX[] = "CWCL";
    constexpr size_t MAX_BODY = 200;      // payload budget per addon message
    constexpr uint32 LIST_PAGE = 10;      // entries per browse page (abilities)
    constexpr uint32 TAL_PAGE = 9;        // talents: the tree-selector row eats one slot

    void SendAddon(Player* player, std::string const& body)
    {
        WorldPacket data;
        ChatHandler::BuildChatPacket(data, CHAT_MSG_WHISPER, LANG_ADDON, player, player,
            std::string(ADDON_PREFIX) + "\t" + body);
        player->GetSession()->SendPacket(&data);
    }

    // For a whole '|'-delimited field of free text (archetype names,
    // descriptions, errors): colons and semicolons are ordinary punctuation.
    std::string SanitizeText(std::string s)
    {
        for (char& c : s)
            if (c == '|' || c == '\t' || c == '\n')
                c = ' ';
        return s;
    }

    void SendState(Player* player)
    {
        CharState& st = sClasslessMgr->GetState(player);
        Config const& cfg = sClasslessMgr->cfg;
        uint32 chance = std::min<uint32>(cfg.wcSynergyBaseChance + st.pity * cfg.wcSynergyIncrement, 100);
        uint32 scrolls = player->GetItemCount(cfg.wcScrollItemId);
        // Field 16 is the level free rerolls stop at. The addon used to hard-code
        // 10 for the starting-hand window and the "Reroll (free)" label, so a
        // realm that tuned Wildcard.FreeRerollLevel got an addon that disagreed
        // with its own server. Fields are read by position now, and anything the
        // addon does not know about is ignored, so the packet can simply grow.
        SendAddon(player, Acore::StringFormat("S|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}",
            uint32(st.mode), st.abilityEssence, st.talentEssence, st.pity, chance,
            scrolls, player->GetLevel(), cfg.modeChoiceDeadline,
            cfg.rebirthEnable ? 1 : 0, cfg.rebirthCostGold,
            // Whether THIS character has the extra pools. Every Hero does;
            // an exempt account (playerbots and friends) plays by vanilla class
            // rules and has only its own, so telling its client "1" would draw
            // mini-bars for pools that are not there. The addon uses this field
            // alone to decide whether to show them.
            st.rerolls, sClasslessMgr->IsExempt(player) ? 0 : 1,
            sClasslessMgr->ScrollBuyCost(player->GetLevel()),
            (cfg.wcScrollBuyEnable && player->GetLevel() >= cfg.wcFreeRerollLevel) ? 1 : 0,
            uint32(cfg.wcFreeRerollLevel),
            // fields 17-19: what a scroll buys on a talent reroll, so the
            // addon can show the odds instead of guessing them
            cfg.wcTalentUpgradeBase, cfg.wcTalentUpgradePerScroll,
            cfg.wcTalentUpgradeMaxScrolls,
            // fields 20-23: Rebirth. The rank, whether this character may be
            // reborn now (at the cap), what it costs in gold, and how many
            // heirlooms the rank lets them carry through.
            st.rebirths, sClasslessMgr->RebirthEligible(player) ? 1 : 0,
            sClasslessMgr->RebirthCost(st), sClasslessMgr->MaxHeirlooms(st),
            // fields 24-29: the challenge run. Which (0 = none), lives left
            // and lives it started with, shards, whether an extra life is
            // held for the next run, and whether a run could start now:
            // before ModeChoiceDeadline, with a path chosen, not already on one.
            uint32(st.run), uint32(st.lives), uint32(st.livesMax), st.shards, uint32(st.extraLife),
            (!st.run && player->GetLevel() < cfg.modeChoiceDeadline && st.mode != Mode::Unchosen) ? 1 : 0,
            // field 30: Hourglass's clock, seconds left on this level (0 on
            // any other run), for the run badge's tooltip
            sClasslessMgr->HourglassSecondsLeft(player),
            // field 31: 1 while the live run bars every reroll (Dealt Hand),
            // so the addon offers none rather than offering one to refuse
            sClasslessMgr->OnRun(player, ChallengeId::DealtHand) ? 1 : 0,
            // field 32: the name of the player's own build while it is the
            // one followed ("" otherwise), for My Builds to mark it
            st.archetype == CUSTOM_ARCHETYPE ? SanitizeText(st.custom.name) : std::string(),
            // field 33: 1 when this character turned Auto Shot off in Settings
            st.noAutoShot ? 1 : 0));

        // the on-screen challenge tracker, which every state refresh keeps
        // honest (a login, a /reload, the panel opening)
        sClasslessMgr->PushRunTracker(player);
        // and what the armor worn costs or gives, for the auras' hover text
        sClasslessMgr->SyncArmorWeight(player, true);

        // Talent pricing, so the browser can label what a talent actually
        // costs instead of assuming. Sent as its own message rather than more
        // positional fields on S -- an addon that predates it simply ignores
        // the unknown kind.
        // The third field is whether Death Knight content is in the library.
        // The addon hides the Death Knight class button and its talent trees
        // unless it is, because with IncludeDeathKnight off there is nothing
        // behind them -- and hard-coding that on the client meant the tab could
        // never appear once a realm turned it on.
        // The Hero button is hidden the same way when forged spells are off,
        // so a realm that does not run them has no button opening an empty page.
        // Fields 6 to 29 are the realm's numbers the Help guide quotes, so
        // its text follows the config rather than the shipped defaults.
        // Field 30 is the path a Hero is given when the choice runs out.
        // Fields 31-32 are Rebirth's quest, exploration and battleground XP
        // per rank and its cap, for the Reborn aura's hover text.
        // Field 33 is RespectLevelRequirements. With it off the server sells
        // anything at any level, and the addon had no way to know: it refused
        // the click itself and drew every level tag as out of reach.
        SendAddon(player, Acore::StringFormat("CFG|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}",
            cfg.talentCostPerRank, cfg.talentFlatCost ? 1 : 0,
            cfg.includeDeathKnight ? 1 : 0, cfg.forgedEnable ? 1 : 0,
            cfg.startingAbilityEssence, uint32(cfg.essenceStartLevel), cfg.abilityEssencePerLevel,
            uint32(cfg.talentEssenceStartLevel), cfg.talentEssencePerLevel,
            cfg.abilityCostByRarity[0], cfg.abilityCostByRarity[1], cfg.abilityCostByRarity[2],
            cfg.abilityCostByRarity[3], cfg.abilityCostByRarity[4],
            cfg.wcStartingAbilities, uint32(cfg.wcRollStartLevel), cfg.wcRerollsPerLevel,
            cfg.wcSynergyBaseChance, cfg.wcSynergyIncrement, cfg.wcSynergyBanRolls,
            cfg.wcRarityWeights[0], cfg.wcRarityWeights[4],
            cfg.rebirthKillXpFirst, cfg.rebirthKillXpPerRank, cfg.rebirthKillXpMax,
            cfg.rebirthStatPctPerRank, cfg.rebirthStatPctMax,
            sWorld->getIntConfig(CONFIG_MAX_PLAYER_LEVEL), uint32(cfg.defaultMode),
            cfg.rebirthOtherXpPerRank, cfg.rebirthOtherXpMax,
            cfg.respectLevelReqs ? 1 : 0));
    }

    void SendErr(Player* player, std::string const& text)
    {
        SendAddon(player, "ERR|" + SanitizeText(text));
    }

    void SendOk(Player* player, std::string const& op)
    {
        SendAddon(player, "OK|" + op);
        SendState(player);
    }

    // The low ranks under the Death Knight lines (DeathKnight.EarlyLevels).
    // Every panel names a line by its stock rank 1, and below that rank's level
    // a Hero is taught the low ranks instead, so the addon shows the one they
    // would get; and the stock ranks, which the client calls Rank 1 and up, are
    // numbered after the low ones in the spellbook and tooltips. Sent only when
    // the low ranks are in play, so a realm without them shows stock text:
    // "LR|line@stocklevel:spell@level,.../stock,stock,...;" pieces, then "LRE|".
    void SendLowRanks(Player* player)
    {
        std::string body = "LR|";
        for (auto const& [firstSpell, e] : sClasslessMgr->Abilities())
        {
            if (!e.lowRanks || e.ranks.size() <= e.lowRanks)
                continue;
            std::string piece = Acore::StringFormat("{}@{}:", firstSpell, uint32(e.rankLevels[e.lowRanks]));
            for (uint8 i = 0; i < e.lowRanks; ++i)
                piece += Acore::StringFormat("{}{}@{}", i ? "," : "", e.ranks[i], uint32(e.rankLevels[i]));
            for (size_t i = e.lowRanks; i < e.ranks.size(); ++i)
                piece += Acore::StringFormat("{}{}", i == e.lowRanks ? "/" : ",", e.ranks[i]);
            piece += ";";
            if (body.size() + piece.size() > MAX_BODY)
            {
                SendAddon(player, body);
                body = "LR|";
            }
            body += piece;
        }
        if (body.size() > 3)
            SendAddon(player, body);
        SendAddon(player, "LRE|");
    }

    // ---- browse: abilities of one class, paged ----
    // Sort orders the browser offers. 0 is the default.
    enum BrowseSort : uint32
    {
        SORT_LEVEL_ASC  = 0,   // unlock level (talents: tier), then name
        SORT_LEVEL_DESC = 1,
        SORT_NAME_ASC   = 2,
        SORT_NAME_DESC  = 3,
        SORT_TYPE       = 4    // grouped by type (talents: active before passive), then level
    };

    // Not a class id. The addon's twelfth browser button asks for the Hero
    // line, whose spells belong to no class at all.
    constexpr uint8 CLASS_PAGE_HERO = 12;

    // ABIL <class> <page> [sort] [type] [scope]. Class 12 is not a class: it is
    // the Hero line, and asks for the forged spells instead. They carry an
    // all-classes mask so anyone can buy them, so filtering the class pages by
    // mask alone would put every one of them under all eleven class buttons.
    // type 0 shows everything, 1..6
    // keeps one AbilityType (its value + 1, so a missing argument means "all").
    // scope 1 keeps only what the Hero's level allows, 0 the whole library; a
    // missing argument means the whole library, which is what a client that
    // does not know about the filter expects to get.
    // Each record: first:rarity:cost:owned:passive:level:type
    void SendAbilityPage(Player* player, uint8 classId, uint32 page, uint32 sort, uint32 typeArg,
                         uint32 levelScope)
    {
        CharState& st = sClasslessMgr->GetState(player);
        bool const heroPage = classId == CLASS_PAGE_HERO;
        uint32 classMask = classId >= 1 && classId <= 11 ? (1u << (classId - 1)) : 0;

        // Exactly the rule BuyAbility enforces, so the filtered list is the
        // list that can actually be acted on. A realm with level requirements
        // switched off gates nothing, so the filter hides nothing.
        bool const levelOnly = levelScope && sClasslessMgr->cfg.respectLevelReqs;
        uint32 const heroLevel = player->GetLevel();

        std::vector<AbilityEntry const*> list;
        for (auto const& [firstSpell, e] : sClasslessMgr->Abilities())
            if (e.enabled && (heroPage ? e.forged : (!e.forged && (e.classMask & classMask)))
                && (!e.variant || sClasslessMgr->cfg.elementalShowInBrowser)
                && (!typeArg || uint32(e.type) + 1 == typeArg)
                && (!levelOnly || e.rankLevels.empty() || uint32(e.rankLevels[0]) <= heroLevel))
                list.push_back(&e);

        auto level = [](AbilityEntry const* e) { return e->rankLevels.empty() ? 1u : uint32(e->rankLevels[0]); };
        std::stable_sort(list.begin(), list.end(), [&](AbilityEntry const* a, AbilityEntry const* b)
        {
            switch (sort)
            {
                case SORT_LEVEL_DESC:
                    return level(a) != level(b) ? level(a) > level(b) : a->name < b->name;
                case SORT_NAME_ASC:
                    return a->name != b->name ? a->name < b->name : level(a) < level(b);
                case SORT_NAME_DESC:
                    return a->name != b->name ? a->name > b->name : level(a) < level(b);
                case SORT_TYPE:
                    if (a->type != b->type)
                        return uint8(a->type) < uint8(b->type);
                    return level(a) != level(b) ? level(a) < level(b) : a->name < b->name;
                default:
                    return level(a) != level(b) ? level(a) < level(b) : a->name < b->name;
            }
        });

        uint32 totalPages = list.empty() ? 1 : (uint32(list.size()) + LIST_PAGE - 1) / LIST_PAGE;
        if (page >= totalPages)
            page = totalPages - 1;

        std::string body = Acore::StringFormat("AB|{}|{}|{}|", classId, page, totalPages);
        uint32 start = page * LIST_PAGE;
        for (uint32 i = start; i < list.size() && i < start + LIST_PAGE; ++i)
        {
            AbilityEntry const* e = list[i];
            body += Acore::StringFormat("{}:{}:{}:{}:{}:{}:{};", e->firstSpellId, uint32(e->rarity),
                sClasslessMgr->AbilityCost(*e), st.abilities.count(e->firstSpellId) ? 1 : 0, e->passive ? 1 : 0,
                level(e), uint32(e->type));
        }
        SendAddon(player, body);
    }

    // ---- browse: talent tabs, then talents of one tab, paged ----
    void SendTalentTabs(Player* player)
    {
        std::map<uint32, uint32> tabs; // tabId -> classMask
        for (auto const& [talentId, t] : sClasslessMgr->Talents())
            tabs[t.tabId] = t.classMask;

        std::string body = "TB|";
        for (auto const& [tabId, mask] : tabs)
        {
            // 12 is not a class: it is the addon's own Hero page, which has
            // had a button and an icon since the Hero skill line arrived and
            // only ever lacked a tree. The Hero talent tab carries ClassMask
            // bit 11, so the walk has to reach 12 to find it -- stopping at 11
            // left it reported as a Warrior tree.
            uint8 classId = 1;
            for (uint8 c = 1; c <= 12; ++c)
                if (mask & (1u << (c - 1))) { classId = c; break; }
            std::string piece = Acore::StringFormat("{}:{};", tabId, classId);
            if (body.size() + piece.size() > MAX_BODY)
            {
                SendAddon(player, body);
                body = "TB|";
            }
            body += piece;
        }
        SendAddon(player, body);
        SendAddon(player, "TBE|");
    }

    // Which rank's spell a talent should be DESCRIBED by. Always sending
    // rankSpells[0] meant the tooltip read rank 1's numbers whatever the Hero
    // owned: Improved Thunder Clap at 3/3 said "reduces the cost by 1 rage
    // point", which is rank 1's text -- rank 3 says four. A talent's identity
    // is its talentId, a separate field, so this only moves what is READ: own
    // a rank and you are told that rank, own none and you are told rank 1,
    // which is the one you would buy next.
    static uint32 DescribedRank(ClasslessWildcard::TalentPoolEntry const& t, uint8 owned)
    {
        uint8 const idx = (owned && owned <= t.maxRank) ? uint8(owned - 1) : 0;
        return t.rankSpells[idx] ? t.rankSpells[idx] : t.rankSpells[0];
    }

    // TAL <tab> <page> [sort] [scope]. scope 1 keeps only the tiers the Hero's
    // level has opened, 0 the whole tree. Each record:
    // talent:describedspell:rarity:owned:max:row:active. The spell is the rank
    // the Hero OWNS, so the tooltip matches what they have; rank 1 when they own
    // none, which is the rank they would buy. (active = that spell is something
    // you cast, not a passive)
    void SendTalentPage(Player* player, uint32 tabId, uint32 page, uint32 sort, uint32 levelScope)
    {
        CharState& st = sClasslessMgr->GetState(player);

        // The same tier rule BuyTalentRank and the roll pool use: row R opens
        // at level 10 + 5R.
        bool const levelOnly = levelScope && sClasslessMgr->cfg.respectLevelReqs;
        uint32 const heroLevel = player->GetLevel();

        struct Row { TalentPoolEntry const* t; std::string name; bool active; };
        std::vector<Row> list;
        for (auto const& [talentId, t] : sClasslessMgr->Talents())
            if (t.enabled && t.tabId == tabId
                && (!levelOnly || heroLevel >= 10u + uint32(t.row) * 5u))
            {
                SpellInfo const* info = sSpellMgr->GetSpellInfo(t.rankSpells[0]);
                list.push_back({ &t, info && info->SpellName[0] ? info->SpellName[0] : "",
                                 info && !info->IsPassive() });
            }
        auto tree = [](Row const& a, Row const& b)
        {
            return a.t->row != b.t->row ? a.t->row < b.t->row : a.t->col < b.t->col;
        };
        std::stable_sort(list.begin(), list.end(), [&](Row const& a, Row const& b)
        {
            switch (sort)
            {
                case SORT_LEVEL_DESC:
                    return a.t->row != b.t->row ? a.t->row > b.t->row : a.t->col < b.t->col;
                case SORT_NAME_ASC:
                    return a.name != b.name ? a.name < b.name : tree(a, b);
                case SORT_NAME_DESC:
                    return a.name != b.name ? a.name > b.name : tree(a, b);
                case SORT_TYPE:
                    return a.active != b.active ? a.active : tree(a, b);
                default:
                    return tree(a, b);
            }
        });

        uint32 totalPages = list.empty() ? 1 : (uint32(list.size()) + TAL_PAGE - 1) / TAL_PAGE;
        if (page >= totalPages)
            page = totalPages - 1;

        std::string body = Acore::StringFormat("TL|{}|{}|{}|", tabId, page, totalPages);
        uint32 start = page * TAL_PAGE;
        for (uint32 i = start; i < list.size() && i < start + TAL_PAGE; ++i)
        {
            TalentPoolEntry const* t = list[i].t;
            uint8 owned = 0;
            if (auto itr = st.talents.find(t->talentId); itr != st.talents.end())
                owned = itr->second;
            body += Acore::StringFormat("{}:{}:{}:{}:{}:{}:{};", t->talentId,
                DescribedRank(*t, owned),
                uint32(t->rarity), owned, t->maxRank, t->row, list[i].active ? 1 : 0);
        }
        SendAddon(player, body);
    }

    // ---- owned lists (chunked) ----
    void SendOwnedAbilities(Player* player)
    {
        CharState& st = sClasslessMgr->GetState(player);
        std::string body = "OA|";
        for (auto const& [firstSpell, owned] : st.abilities)
        {
            AbilityEntry const* e = sClasslessMgr->GetAbility(firstSpell);
            std::string piece = Acore::StringFormat("{}:{}:{}:{};", firstSpell,
                e ? uint32(e->rarity) : 0, owned.locked ? 1 : 0, uint32(owned.source));
            if (body.size() + piece.size() > MAX_BODY)
            {
                SendAddon(player, body);
                body = "OA|";
            }
            body += piece;
        }
        SendAddon(player, body);
        SendAddon(player, "OAE|");
    }

    // ---- what a spell really costs, casts and waits ------------------------
    //
    // SC|id:cost:castms:cooldownms:dmgpct:effpct:critpct:dotpct:durms:rangepct:
    //    critdmgpct:threatpct; one record per spell whose numbers a talent
    // actually moves, 0 in every field nothing moved.
    //
    // The client cannot work these out for a Hero: the modifier packets it
    // receives carry a class-mask bit and no family, and it only ever expected
    // its own class's talents. These come from the core's own arithmetic,
    // which matches on family and is right for all ten.
    //
    // One spell's correction record, the body of an SF entry (see below).
    // False when nothing about it needs correcting: no talent moved it and the
    // client patch never lowered its copy. Shared by the login list, which
    // covers what the Hero owns, and SFQ, which answers one spell the panel is
    // showing before it is bought.
    bool CorrectionRecord(Player* player, uint32 spellId, SpellInfo const* info, std::string& out)
    {
        // ONLY the spell-mod contribution. CalcPowerCost and CalcCastTime
        // fold in haste and cost auras as well, and the client already
        // shows those -- correcting for them again would be wrong twice
        // over and would put every cast-time spell in this list.
        int32 baseCost = int32(info->ManaCost);
        if (info->ManaCostPercentage && player->GetCreateMana())
            baseCost = int32(CalculatePct(player->GetCreateMana(), info->ManaCostPercentage));
        int32 cost = baseCost;
        player->ApplySpellMod(spellId, SPELLMOD_COST, cost);
        // rage and runic power are stored times ten and shown divided
        int32 const div = (info->PowerType == POWER_RAGE || info->PowerType == POWER_RUNIC_POWER) ? 10 : 1;

        int32 const baseCastMs = info->CastTimeEntry ? int32(info->CastTimeEntry->CastTime) : 0;
        int32 castMs = baseCastMs;
        if (castMs)
            player->ApplySpellMod(spellId, SPELLMOD_CASTING_TIME, castMs);

        // Whichever column the cooldown actually lives in. Most spells
        // with a cooldown carry it in CategoryRecoveryTime and leave
        // RecoveryTime at zero -- Lay on Hands, Hammer of Justice, Chain
        // Lightning, 291 of the 471 the floor can shorten. Reading only
        // RecoveryTime meant their client copy was lowered with nothing
        // sent back to correct it, and the tooltip read the floor. The core
        // picks the same one: AddSpellAndCategoryCooldowns ends with
        // `recTime = rec ? rec : catrecTime`.
        int32 const baseCdMs = int32(info->RecoveryTime ? info->RecoveryTime
                                                        : info->CategoryRecoveryTime);
        int32 cdMs = baseCdMs;
        player->ApplySpellMod(spellId, SPELLMOD_COOLDOWN, cdMs);

        // ---- the numbers the description itself prints ----------------
        //
        // $s1/$s2/$s3 resolve to the effect's own value, and the client
        // applies SPELLMOD_ALL_EFFECTS and EFFECT1/2/3 to them -- those and
        // nothing else. SPELLMOD_DAMAGE is applied at damage time in
        // Unit::SpellDamageBonusDone, not to the printed value, so a stock
        // client does not show it and neither does this.
        //
        // Sent as a pair: what the client WILL print, and what it SHOULD.
        // The addon swaps the first for the second only where it finds the
        // first exactly once, so an ambiguous sentence is left alone rather
        // than guessed at, and a value computed slightly differently simply
        // does not match and changes nothing.
        int32 effBase[MAX_SPELL_EFFECTS] = {};
        int32 effMod[MAX_SPELL_EFFECTS] = {};
        bool effMoved = false;
        for (uint8 ei = 0; ei < MAX_SPELL_EFFECTS; ++ei)
        {
            SpellEffectInfo const& e = info->Effects[ei];
            if (!e.Effect || !e.BasePoints)
                continue;
            // A die of more than one side prints as a range, and a spell
            // that pays per combo point prints a list. Neither is a single
            // number to swap.
            if (e.DieSides > 1 || e.PointsPerComboPoint != 0.0f)
                continue;

            // SpellEffectInfo::CalcValue, minus the parts that do not apply
            // to a player casting at their own level.
            int32 baseVal = e.BasePoints + (e.DieSides == 1 ? 1 : 0);
            if (e.RealPointsPerLevel != 0.0f)
            {
                int32 level = int32(player->GetLevel());
                if (info->MaxLevel > 0 && level > int32(info->MaxLevel))
                    level = int32(info->MaxLevel);
                else if (level < int32(info->BaseLevel))
                    level = int32(info->BaseLevel);
                uint32 const floorLevel = info->BaseLevel > info->SpellLevel
                                          ? info->BaseLevel : info->SpellLevel;
                level -= int32(floorLevel);
                baseVal += int32(level * e.RealPointsPerLevel);
            }

            int32 modVal = baseVal;
            player->ApplySpellMod(spellId, SPELLMOD_ALL_EFFECTS, modVal);
            player->ApplySpellMod(spellId, ei == 0 ? SPELLMOD_EFFECT1
                                         : (ei == 1 ? SPELLMOD_EFFECT2 : SPELLMOD_EFFECT3), modVal);
            if (modVal == baseVal)
                continue;

            // The sentence prints the magnitude: "Reduces all damage taken
            // by 60%" comes from a base of -60.
            effBase[ei] = baseVal < 0 ? -baseVal : baseVal;
            effMod[ei] = modVal < 0 ? -modVal : modVal;
            effMoved = true;
        }

        int32 const baseDurMs = info->GetDuration();
        int32 durMs = baseDurMs;
        if (baseDurMs > 0)
            player->ApplySpellMod(spellId, SPELLMOD_DURATION, durMs);

        int32 const baseRange = int32(info->GetMaxRange(false));
        int32 modRange = baseRange;
        if (baseRange > 0)
        {
            float r = float(baseRange);
            player->ApplySpellMod(spellId, SPELLMOD_RANGE, r);
            modRange = int32(r);
        }

        // Decided BEFORE the fields are zeroed below, or a talent that
        // takes a cast time down to zero -- an instant -- would read as
        // "nothing moved" and the spell's other corrections would go with
        // it.
        bool const moved = cost != baseCost || castMs != baseCastMs
            || cdMs != baseCdMs || durMs != baseDurMs
            || modRange != baseRange || effMoved;

        // A spell with a FLAT cost always carries it, moved or not.
        //
        // The client cannot apply a cross-class talent to its own power
        // check, so it refused to send the cast at all -- with Improved
        // Thunder Clap the server wanted 16 rage and the client still said
        // "Not enough rage" at 16. The client patch answers that by
        // lowering Spell.dbc's ManaCost to the least any build could pay,
        // so the true number has to be sent or a Hero WITHOUT the talent
        // would read the lowered one.
        //
        // ManaCost, which is the column the patch lowers on everything
        // stock. A caster spell prices itself from ManaCostPercentage
        // instead and is left alone there, so its tooltip is already right:
        // sending a correction for it just overwrote a correct number with
        // this side's arithmetic, on every mana spell in the game. Those are
        // corrected only when a talent actually moves them, which is what
        // Convection does to Lightning Bolt.
        //
        // This module's own spells are the exception, and they are the
        // reason the exception exists. A Hero talent lives in a world table
        // the client's Talent.dbc has never seen, so the client cannot apply
        // one to its own power check any more than it can to a cross-class
        // talent: Thrift took 30% off Ward Off on the server while the
        // client went on refusing at the full price. The patch lowers their
        // percentage too, and that is only safe while every one of them is
        // corrected from here -- so they are sent whether anything moved or
        // not. 11 spells, none of them stock.
        //
        // A COOLDOWN is carried on the same terms and for the same reason.
        // The client will not send a cast it believes is still recharging,
        // and it cannot apply a cross-class talent to that sweep either --
        // the server shortens the cooldown and tells the client only at
        // login. So the patch lowers the client's copy the way it lowers a
        // cost, and the true number has to come back from here or a Hero
        // without the talent reads the floor. Either cooldown column: the
        // patch lowers both, and most cooldowns live in CategoryRecoveryTime
        // (Revenge, Overpower, Hammer of Justice), which this test used to
        // miss for any of them without a flat cost.
        constexpr uint32 HERO_SPELL_FAMILY = 14;
        if (!moved && !info->ManaCost && !info->RecoveryTime && !info->CategoryRecoveryTime
            && info->SpellFamilyName != HERO_SPELL_FAMILY)
            return false;

        // Send only what a talent actually MOVED. A zero pair is "nothing
        // to do", so a spell whose cost changed does not drag its untouched
        // cast time along and have the addon rewrite a line with the number
        // that was already there.
        if (castMs == baseCastMs)
            castMs = 0;
        // The cooldown is the exception, alongside the flat cost: the client
        // patch lowers its copy of every cooldown a talent could shorten, so
        // the true one is sent whether a talent moved it or not. Zero only
        // when the spell has no cooldown at all, which is the addon's "leave
        // the line alone" signal.
        if (!baseCdMs)
            cdMs = 0;

        // The two pairs go out as their own values rather than by zeroing
        // the measurements, which are const and are still needed above.
        int32 const durBaseOut = durMs == baseDurMs ? 0 : baseDurMs;
        int32 const durModOut = durMs == baseDurMs ? 0 : durMs;
        int32 const rangeBaseOut = modRange == baseRange ? 0 : baseRange;
        int32 const rangeModOut = modRange == baseRange ? 0 : modRange;

        // id, cost, then a base/moved pair per number the tooltip prints.
        out = Acore::StringFormat(
            "{}:{}:{}:{}:{}:{}:{}:{}:{}:{}:{}:{}:{}:{};",
            spellId, cost / div, castMs, cdMs,
            durBaseOut, durModOut, rangeBaseOut, rangeModOut,
            effBase[0], effMod[0], effBase[1], effMod[1], effBase[2], effMod[2]);
        return true;
    }

    void SendSpellCorrections(Player* player)
    {
        std::string body = "SF|";
        for (auto const& [spellId, playerSpell] : player->GetSpellMap())
        {
            // Active is deliberately NOT required. A lower rank stays in the map
            // as inactive once a higher one is learned, and the Abilities list
            // shows a line by its FIRST rank -- so Thunder Clap rank 1 is what
            // the panel puts on screen while the Hero casts rank 9. Its cost is
            // modified just the same, and skipping it left that tooltip wrong.
            if (!playerSpell || playerSpell->State == PLAYERSPELL_REMOVED
                || !playerSpell->IsInSpec(player->GetActiveSpec()))
                continue;
            SpellInfo const* info = sSpellMgr->GetSpellInfo(spellId);
            if (!info || info->IsPassive())
                continue;

            std::string piece;
            if (!CorrectionRecord(player, spellId, info, piece))
                continue;
            if (body.size() + piece.size() > MAX_BODY)
            {
                SendAddon(player, body);
                body = "SF|";
            }
            body += piece;
        }
        SendAddon(player, body);
        SendAddon(player, "SFE|");
    }

    void SendOwnedTalents(Player* player)
    {
        CharState& st = sClasslessMgr->GetState(player);
        std::string body = "OT|";
        for (auto const& [talentId, rank] : st.talents)
        {
            TalentPoolEntry const* t = sClasslessMgr->GetTalent(talentId);
            if (!t)
                continue;
            // The rank IS the rarity for a talent, and the reveal popup already
            // says so ("Divine Strength 4/5 (Epic)"). Sending the talent's own
            // base rarity instead left My Build showing every talent in the
            // colour of its tree row, so a rank 5 read as common.
            std::string piece = Acore::StringFormat("{}:{}:{}:{}:{};", talentId,
                DescribedRank(*t, rank), uint32(sClasslessMgr->RankRarity(*t, rank)),
                rank, t->maxRank);
            if (body.size() + piece.size() > MAX_BODY)
            {
                SendAddon(player, body);
                body = "OT|";
            }
            body += piece;
        }
        SendAddon(player, body);
        SendAddon(player, "OTE|");
    }

    // Native attack power per stat point for the configured chassis, mirroring
    // the branches in Player::UpdateAttackPowerAndDamage. The addon quotes
    // these in the stat tooltips, so they have to follow the chassis rather
    // than assume Paladin: a Shaman chassis turns Agility into melee attack
    // power where a Paladin one does not.
    static void ChassisAPRates(uint8 cls, float& strMelee, float& agiMelee, float& agiRanged)
    {
        switch (cls)
        {
            case CLASS_WARRIOR:
            case CLASS_PALADIN:
            case CLASS_DEATH_KNIGHT:
            case CLASS_DRUID:          // out of forms
                strMelee = 2.0f; agiMelee = 0.0f; break;
            case CLASS_HUNTER:
            case CLASS_SHAMAN:
            case CLASS_ROGUE:
                strMelee = 1.0f; agiMelee = 1.0f; break;
            default:                   // mage, priest, warlock
                strMelee = 1.0f; agiMelee = 0.0f; break;
        }
        // Every class draws ranged attack power from Agility at 1 per point.
        agiRanged = 1.0f;
    }

    // Per-point rates the core reads out of its game tables. These are indexed
    // by class AND level, so there is no single number to print: a point of
    // Agility is worth less crit at 80 than at 20. Reading the same stores the
    // core reads, with the same indexing as Player::GetMeleeCritFromAgility and
    // friends, keeps the tooltip honest at every level instead of quoting a
    // level 80 figure to a level 12 Hero.
    //
    // Percentages come back per point; regeneration is per point of Spirit at
    // the character's current Intellect, since the core's formula is
    // sqrt(Intellect) * Spirit * ratio.
    static void ChassisTableRates(Player* player, uint8 cls,
                                  float& critPerAgi, float& spellCritPerInt,
                                  float& mp5PerSpi, float& hp5PerSpi)
    {
        critPerAgi = spellCritPerInt = mp5PerSpi = hp5PerSpi = 0.0f;
        uint8 level = player->GetLevel();
        if (level > GT_MAX_LEVEL)
            level = GT_MAX_LEVEL;
        uint32 const row = (uint32(cls) - 1) * GT_MAX_LEVEL + level - 1;

        if (GtChanceToMeleeCritEntry const* e = sGtChanceToMeleeCritStore.LookupEntry(row))
            critPerAgi = e->ratio * 100.0f;
        if (GtChanceToSpellCritEntry const* e = sGtChanceToSpellCritStore.LookupEntry(row))
            spellCritPerInt = e->ratio * 100.0f;

        // Mana regen is per 5 seconds in the client's own terms, and scales
        // with the square root of Intellect, so quote it at what the Hero has.
        if (GtRegenMPPerSptEntry const* e = sGtRegenMPPerSptStore.LookupEntry(row))
            mp5PerSpi = std::sqrt(player->GetStat(STAT_INTELLECT)) * e->ratio * 5.0f;
        if (GtRegenHPPerSptEntry const* e = sGtRegenHPPerSptStore.LookupEntry(row))
            hp5PerSpi = std::sqrt(player->GetStat(STAT_INTELLECT)) * e->ratio * 5.0f;
    }

    void SendStats(Player* player)
    {
        CharState& st = sClasslessMgr->GetState(player);
        Config const& cfg = sClasslessMgr->cfg;
        uint32 budget = sClasslessMgr->StatBudget(player);
        uint32 spent = sClasslessMgr->SpentStatPoints(st);
        // Fields 11+ are the universal-stat RATES. The addon needs them to tell
        // a player what a point of a stat is actually doing for them;
        // hard-coding the shipped defaults client-side would lie on any realm
        // that tuned them. Appended rather than inserted, so an addon that
        // predates them keeps working on the fields it knows.
        float strMeleeAP = 0.0f, agiMeleeAP = 0.0f, agiRangedAP = 0.0f;
        ChassisAPRates(cfg.chassisClass,
                       strMeleeAP, agiMeleeAP, agiRangedAP);
        float critPerAgi = 0.0f, spellCritPerInt = 0.0f, mp5PerSpi = 0.0f, hp5PerSpi = 0.0f;
        ChassisTableRates(player, cfg.chassisClass,
                          critPerAgi, spellCritPerInt, mp5PerSpi, hp5PerSpi);

        // The character's REAL mana regeneration, gear and auras included, not
        // just the share Spirit is responsible for.
        //
        // The client cannot read this for a Hero. GetManaRegen() reads
        // UNIT_FIELD_POWER_REGEN_FLAT_MODIFIER at the slot for the power bar
        // being SHOWN, and Player::UpdateManaRegen only ever writes the mana
        // slot -- so a Hero showing rage reads slot 1, which nothing writes,
        // and the Spell tab prints 0 next to a character regenerating nine
        // mana a second. These are the same two numbers, straight off the
        // fields the core just wrote, in the per-5-seconds the sheet uses.
        float const manaRegen = player->GetFloatValue(
            UNIT_FIELD_POWER_REGEN_FLAT_MODIFIER + uint32(POWER_MANA)) * 5.0f;
        float const manaRegenCasting = player->GetFloatValue(
            UNIT_FIELD_POWER_REGEN_INTERRUPTED_FLAT_MODIFIER + uint32(POWER_MANA)) * 5.0f;
        // Fields 24-28: how much of each primary stat the Rebirth bonus
        // gives, so the panel can say so. The bonus multiplies the stat, and
        // the core keeps the whole number of the product: the share is the
        // stat as it stands less the stat without the bonus, rounded the same way.
        std::array<int32, MAX_STATS> rebirth = {};
        if (st.appliedRebirthPct > 0)
            for (uint8 i = 0; i < MAX_STATS; ++i)
            {
                float const full = player->GetTotalStatValue(Stats(i));
                float const without = full * 100.0f / (100.0f + float(st.appliedRebirthPct));
                rebirth[i] = std::max(0, int32(full) - int32(without));
            }
        SendAddon(player, Acore::StringFormat("ST|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}",
            budget, budget > spent ? budget - spent : 0, cfg.statValuePerPoint,
            st.statAlloc[0], st.statAlloc[1], st.statAlloc[2], st.statAlloc[3], st.statAlloc[4],
            cfg.statsEnable ? 1 : 0,
            sClasslessMgr->IsExempt(player) ? 0 : 1,
            cfg.usMeleeAPPerAgi, cfg.usRangedAPPerAgi, cfg.usSpellPowerPerInt,
            strMeleeAP, agiMeleeAP, agiRangedAP,
            critPerAgi, spellCritPerInt, mp5PerSpi, hp5PerSpi,
            manaRegen, manaRegenCasting,
            rebirth[0], rebirth[1], rebirth[2], rebirth[3], rebirth[4]));
    }

    // AR|id|name|description|abilities|talent ranks|following
    void SendArchetypes(Player* player)
    {
        CharState& st = sClasslessMgr->GetState(player);
        for (auto const& [id, arch] : sClasslessMgr->Archetypes())
        {
            uint32 const ranks = arch.TalentRanks();
            SendAddon(player, Acore::StringFormat("AR|{}|{}|{}|{}|{}|{}",
                id, SanitizeText(arch.name), SanitizeText(arch.description),
                uint32(arch.abilities.size()), ranks, st.archetype == id ? 1 : 0));
        }
        SendAddon(player, "ARE|");
    }

    // A plan as the build-order window reads it: APA (abilities)
    // "spell:rarity:level:unlock;" and APT (talents)
    // "spell:rarity:rank:maxRank:level:talentId:tierLevel;"
    // pieces, as many to a message as fit, then
    // "APE|id|spentA|totalA|spentT|totalT|problem": what the build spends
    // against what a Hero with no Rebirth bonus earns by the cap, and the first
    // reason it would be refused ("" when there is none).
    void SendPlan(Player* player, uint32 id, Archetype const& arch, std::string const& problem)
    {
        CharState& st = sClasslessMgr->GetState(player);
        // the lines this character carries through Rebirth are theirs from level 1
        std::vector<uint32> heirlooms;
        for (auto const& [first, owned] : st.abilities)
            if (owned.source == GrantSource::Heirloom)
                heirlooms.push_back(first);
        ClasslessMgr::ArchetypePlan const plan = sClasslessMgr->PlanArchetype(arch, st.rebirths, &heirlooms);
        std::string buf;
        auto flush = [&](char const* kind)
        {
            if (!buf.empty())
                SendAddon(player, Acore::StringFormat("{}|{}|{}", kind, id, buf));
            buf.clear();
        };
        for (ClasslessMgr::PlanStep const& s : plan.abilities)
        {
            // the fourth field is the level the ability unlocks at, which the
            // editor's Fix order sorts by; the fifth is 1 when it comes free;
            // the sixth its price, which the editor checks each level against
            AbilityEntry const* e = sClasslessMgr->GetAbility(s.spell);
            uint32 const unlock = (e && !e->rankLevels.empty()) ? e->rankLevels[0] : 1;
            std::string item = Acore::StringFormat("{}:{}:{}:{}:{}:{};", s.spell, uint32(s.rarity), uint32(s.level), unlock,
                                                   s.free ? 1 : 0, e ? sClasslessMgr->AbilityCost(*e) : 0u);
            if (buf.size() + item.size() > MAX_BODY - 16)
                flush("APA");
            buf += item;
        }
        flush("APA");
        for (ClasslessMgr::PlanStep const& s : plan.talents)
        {
            // the last field is the level the talent's tier opens at, which
            // the editor keeps its talents in order by
            TalentPoolEntry const* t = sClasslessMgr->GetTalent(s.talentId);
            uint32 const tier = t ? 10 + t->row * 5 : 10;
            std::string item = Acore::StringFormat("{}:{}:{}:{}:{}:{}:{};", s.spell, uint32(s.rarity),
                                                   uint32(s.rank), uint32(s.maxRank), uint32(s.level), s.talentId, tier);
            if (buf.size() + item.size() > MAX_BODY - 16)
                flush("APT");
            buf += item;
        }
        flush("APT");
        // A preview of the player's own build also says what is wrong with
        // each row: "APW|0|kind:index:code:extra;..." (index 0-based).
        if (!id)
        {
            for (ClasslessMgr::RowProblem const& p : sClasslessMgr->InspectCustomArchetype(arch))
            {
                std::string item = Acore::StringFormat("{}:{}:{}:{};", p.kind, p.index, p.code, p.extra);
                if (buf.size() + item.size() > MAX_BODY - 16)
                    flush("APW");
                buf += item;
            }
            flush("APW");
        }
        ClasslessMgr::PlanBudget const b = sClasslessMgr->BudgetOf(arch);
        SendAddon(player, Acore::StringFormat("APE|{}|{}|{}|{}|{}|{}", id, b.spentA, b.totalA, b.spentT, b.totalT,
                                              SanitizeText(problem)));
    }

    void HandleRequest(Player* player, std::string_view request)
    {
        std::vector<std::string_view> args = Acore::Tokenize(request, ' ', false);
        if (args.empty())
            return;

        std::string_view cmd = args[0];
        auto argNum = [&](size_t i) -> uint32
        {
            if (i < args.size())
                if (Optional<uint32> v = Acore::StringTo<uint32>(args[i]))
                    return *v;
            return 0;
        };

        std::string err;

        if (cmd == "HELLO" || cmd == "STATE")
        {
            SendState(player);
            SendSpellCorrections(player);
            // fixed for the life of the server, so once per addon load
            if (cmd == "HELLO")
                SendLowRanks(player);
            // Runes are pushed only when they CHANGE, which
            // is right for the traffic and wrong for the first draw: the first
            // push goes out on the first update tick after entering the world,
            // which can beat the addon to being ready, and nothing sends it
            // again while the character stands still with every rune up. The
            // rune row then stayed blank until a rune was actually spent, and
            // a /reload lost it the same way. Forgetting what was last sent
            // makes the next tick send the current state, so the addon can ask.
            CharState& st = sClasslessMgr->GetState(player);
            st.lastRuneSig = 0xFFFFFFFF;
            st.nemesisGuidsSent = "?";   // matches no list, so the next push goes out
            st.nemesisListSent = "?";
            sClasslessMgr->PushNemesisCharm(player);
            st.lastRunicBucket = 255;
            st.runeAcc = 1000;   // so runic power is due immediately, not in a second
            st.lastRuneOwn = -1; // and work out from scratch whether to draw it at all
        }
        else if (cmd == "ABIL")
            SendAbilityPage(player, uint8(argNum(1)), argNum(2), argNum(3), argNum(4), argNum(5));
        else if (cmd == "TABS")
            SendTalentTabs(player);
        else if (cmd == "TAL")
            SendTalentPage(player, argNum(1), argNum(2), argNum(3), argNum(4));
        else if (cmd == "OWN")
            SendOwnedAbilities(player);
        else if (cmd == "OWNT")
        {
            SendOwnedTalents(player);
            // the build just changed, so the numbers may have too
            SendSpellCorrections(player);
        }
        else if (cmd == "SFQ")
        {
            // One spell the panel is showing that the Hero does not own yet,
            // so the login list never covered it: the Abilities list read
            // Heroic Strike at 9 rage, the client patch's lowered copy. The
            // answer is the same record SF carries, or "-" for a spell with
            // nothing to correct, so the addon stops asking.
            uint32 const spellId = argNum(1);
            SpellInfo const* info = spellId ? sSpellMgr->GetSpellInfo(spellId) : nullptr;
            std::string piece;
            if (info && !info->IsPassive() && CorrectionRecord(player, spellId, info, piece))
                SendAddon(player, "SQ|" + piece);
            else if (spellId)
                SendAddon(player, Acore::StringFormat("SQ|{}:-;", spellId));
        }
        else if (cmd == "ARCH")
            SendArchetypes(player);
        else if (cmd == "STATS")
            SendStats(player);
        else if (cmd == "STATSETALL")
        {
            std::array<uint32, 5> alloc = { argNum(1), argNum(2), argNum(3), argNum(4), argNum(5) };
            if (sClasslessMgr->SetStatAllocation(player, alloc, &err))
            {
                SendAddon(player, "OK|STATS");
                SendStats(player);
                SendState(player);
            }
            else
                SendErr(player, err);
        }
        else if (cmd == "BUY")
            sClasslessMgr->BuyAbility(player, argNum(1), &err) ? SendOk(player, "BUY") : SendErr(player, err);
        else if (cmd == "UNL")
            sClasslessMgr->UnlearnAbility(player, argNum(1), &err) ? SendOk(player, "UNL") : SendErr(player, err);
        else if (cmd == "TALBUY")
            sClasslessMgr->BuyTalentRank(player, argNum(1), &err) ? SendOk(player, "TALBUY") : SendErr(player, err);
        else if (cmd == "TALUNL")
            sClasslessMgr->UnlearnTalent(player, argNum(1), &err) ? SendOk(player, "TALUNL") : SendErr(player, err);
        else if (cmd == "RESPEC")
            sClasslessMgr->Respec(player, &err) ? SendOk(player, "RESPEC") : SendErr(player, err);
        else if (cmd == "AUTOSHOT")
        {
            // "AUTOSHOT 1" turns it off, "AUTOSHOT 0" turns it back on
            if (sClasslessMgr->SetAutoShotOff(player, argNum(1) != 0, &err))
            {
                SendOk(player, "AUTOSHOT");
                SendState(player);
            }
            else
                SendErr(player, err);
        }
        else if (cmd == "BAR")
            sClasslessMgr->SetDisplayPower(player, uint8(argNum(1)), &err) ? SendOk(player, "BAR") : SendErr(player, err);
        else if (cmd == "MODE")
            sClasslessMgr->SetMode(player, Mode(uint8(argNum(1))), &err) ? SendOk(player, "MODE") : SendErr(player, err);
        else if (cmd == "RR")
            sClasslessMgr->Reroll(player, false, argNum(1), &err) ? SendOk(player, "RR") : SendErr(player, err);
        else if (cmd == "RRALL")
        {
            // starting hand: reroll everything unlocked in one authoritative pass
            uint32 n = sClasslessMgr->RerollUnlockedAbilities(player, &err);
            if (n)
                SendOk(player, "RRALL");
            else
                SendErr(player, err.empty() ? "Nothing to reroll: everything is locked." : err);
        }
        else if (cmd == "RRT")
            // "RRT <talentId> [extraScrolls]" -- each extra scroll buys a
            // chance to keep the talent and raise its rank instead
            sClasslessMgr->Reroll(player, true, argNum(1), &err, argNum(2))
                ? SendOk(player, "RRT") : SendErr(player, err);
        else if (cmd == "LOCK")
        {
            // "LOCK <id> <0|1>" sets the padlock outright; "LOCK <id>" still
            // flips it, for the chat command, the NPC and any addon built
            // before the state was part of the message. A flip is only safe
            // while both ends already agree on where the padlock is.
            bool const ok = args.size() > 2
                ? sClasslessMgr->SetLock(player, argNum(1), argNum(2) != 0, &err)
                : sClasslessMgr->ToggleLock(player, argNum(1), &err);
            if (ok)
            {
                SendOk(player, "LOCK");
                // and the padlock the player ends up looking at comes back
                // from here, rather than from what the client assumed
                SendOwnedAbilities(player);
            }
            else
                SendErr(player, err);
        }
        else if (cmd == "ARCHPLAN")
        {
            // "ARCHPLAN <id>": the archetype's build order on this character,
            // each step with the level it is bought at.
            uint32 const id = argNum(1);
            CharState& st = sClasslessMgr->GetState(player);
            Archetype const* arch = id == CUSTOM_ARCHETYPE ? sClasslessMgr->FindArchetype(st, id) : nullptr;
            if (!arch)
                if (auto itr = sClasslessMgr->Archetypes().find(id); itr != sClasslessMgr->Archetypes().end())
                    arch = &itr->second;
            if (!arch)
            {
                SendErr(player, "No archetype has that id.");
                return;
            }
            SendPlan(player, id, *arch, "");
        }
        else if (cmd == "ARCHUP")
        {
            // A custom build sent in pieces, the ids already decoded by the
            // addon: "ARCHUP CLEAR", then "ARCHUP A id,id,..." and
            // "ARCHUP T id:rank,..." as often as it takes. Everything here is
            // checked again before it is previewed or followed.
            Archetype& up = sClasslessMgr->GetState(player).upload;
            std::string_view const what = args.size() > 1 ? args[1] : std::string_view();
            if (what == "CLEAR")
                up = Archetype();
            else if (what == "A" && args.size() > 2)
            {
                // "id" or "id@level": the level the build holds it back to
                for (std::string_view tok : Acore::Tokenize(args[2], ',', false))
                {
                    uint32 id = 0;
                    uint8 wait = 0;
                    if (ParseAbilityEntry(tok, id, wait) && up.abilities.size() < CUSTOM_ARCHETYPE_MAX)
                        up.AddAbility(id, wait);
                }
            }
            else if (what == "T" && args.size() > 2)
            {
                for (std::string_view tok : Acore::Tokenize(args[2], ',', false))
                {
                    uint32 id = 0, rank = 0;
                    uint8 wait = 0;
                    if (ParseTalentEntry(tok, id, rank, wait) && up.talents.size() < CUSTOM_ARCHETYPE_MAX)
                        up.AddTalent(id, uint8(std::min<uint32>(rank, 255)), wait);
                }
            }
        }
        else if (cmd == "ARCHPLANX" || cmd == "ARCHCUSTOM")
        {
            // "ARCHPLANX <name>": preview the uploaded build on this character
            // (the plan as id 0, then the budget and the first problem, if
            // any, in APE). "ARCHCUSTOM <name>": follow it.
            Archetype arch = sClasslessMgr->GetState(player).upload;
            std::string name;
            for (size_t i = 1; i < args.size(); ++i)
                name += (name.empty() ? "" : " ") + std::string(args[i]);
            arch.name = name;
            if (cmd == "ARCHCUSTOM")
            {
                sClasslessMgr->ApplyCustomArchetype(player, arch, &err)
                    ? SendOk(player, "ARCHCUSTOM") : SendErr(player, err);
                return;
            }
            std::string problem;
            sClasslessMgr->ValidateCustomArchetype(arch, &problem);
            SendPlan(player, 0, arch, problem);
        }
        else if (cmd == "ARCHMINE")
        {
            // The character's current build as a plan, for "Save my build":
            // "AMA|id,id,..." and "AMT|id:rank,..." pieces, then AME.
            Archetype const mine = sClasslessMgr->CurrentBuildAsArchetype(player);
            std::string buf;
            auto flush = [&](char const* kind)
            {
                if (!buf.empty())
                    SendAddon(player, Acore::StringFormat("{}|{}", kind, buf));
                buf.clear();
            };
            for (uint32 id : mine.abilities)
            {
                std::string item = Acore::StringFormat("{},", id);
                if (buf.size() + item.size() > MAX_BODY - 8)
                    flush("AMA");
                buf += item;
            }
            flush("AMA");
            for (auto const& [id, rank] : mine.talents)
            {
                std::string item = Acore::StringFormat("{}:{},", id, uint32(rank));
                if (buf.size() + item.size() > MAX_BODY - 8)
                    flush("AMT");
                buf += item;
            }
            flush("AMT");
            SendAddon(player, "AME|");
        }
        else if (cmd == "ARCHAPPLY")
            sClasslessMgr->ApplyArchetype(player, argNum(1), &err) ? SendOk(player, "ARCH") : SendErr(player, err);
        else if (cmd == "REBIRTH")
        {
            // "REBIRTH [KEEPQ] [heirloom ability id ...]": New Game Plus on
            // the character's own path. KEEPQ keeps the quest log; the ids
            // are the owned lines carried through, as many as the rank
            // allows; the server refuses the rest.
            std::vector<uint32> heirlooms;
            bool keepQuests = false;
            for (size_t i = 1; i < args.size(); ++i)
            {
                if (args[i] == "KEEPQ")
                    keepQuests = true;
                else if (uint32 id = argNum(i))
                    heirlooms.push_back(id);
            }
            sClasslessMgr->Rebirth(player, heirlooms, keepQuests, &err)
                ? SendOk(player, "REBIRTH") : SendErr(player, err);
        }
        else if (cmd == "CHL")
        {
            // The challenge list, one message per challenge: id, name, lives,
            // reward gold, the rule, the best level this character reached on
            // it and whether they ever finished it. Pipes between fields and
            // no ':' or ';' in a rule, so the addon's splitter is enough.
            CharState& st = sClasslessMgr->GetState(player);
            for (Challenge const& ch : ClasslessMgr::Challenges())
            {
                auto best = st.runBest.find(ch.id);
                // field 9: the reward ability's spell id (0 = gold and title only)
                uint32 const reward = (ch.rewardRecipe && *ch.rewardRecipe)
                    ? sClasslessMgr->ForgedLine(ch.rewardRecipe) : 0;
                // field 10: the title as the client shows it, "%s the Nemesis",
                // read from the same table the grant uses, in the player's
                // locale, so the page names the title the run actually pays
                std::string title;
                if (CharTitlesEntry const* t = sCharTitlesStore.LookupEntry(ch.titleId))
                {
                    char const* const* names = player->getGender() == GENDER_FEMALE ? t->nameFemale : t->nameMale;
                    if (char const* n = names[player->GetSession()->GetSessionDbcLocale()])
                        title = SanitizeText(n);
                }
                // field 11: the path the run asks for (0 Classless, 1 Wildcard,
                // 255 either), so the page can say who may start it; field 12:
                // the Vengeance it asks for besides the level cap (0 none)
                SendAddon(player, Acore::StringFormat("CH|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}|{}",
                    uint32(ch.id), ch.name, uint32(ch.lives), ch.rewardGold, sClasslessMgr->ChallengeText(ch.rule),
                    best != st.runBest.end() ? uint32(best->second.first) : 0u,
                    best != st.runBest.end() && best->second.second ? 1 : 0, reward, title,
                    uint32(ch.path),
                    ch.id == uint8(ChallengeId::Nemesis) ? sClasslessMgr->cfg.nemesisVengeanceToFinish : 0u));
                // How the rule plays, in full, as "CD|id|text" pieces the addon
                // joins in order. Split on spaces, because one addon message
                // carries about 255 characters and a full explanation does not
                // fit in one.
                // The space a piece breaks on is dropped and the addon joins
                // pieces with one, so no piece ends in whitespace the chat
                // layer might trim.
                auto sendPieces = [&](char const* kind, char const* raw)
                {
                    std::string const text = SanitizeText(sClasslessMgr->ChallengeText(raw));
                    size_t pos = 0;
                    while (pos < text.size())
                    {
                        size_t len = std::min<size_t>(180, text.size() - pos);
                        size_t next = pos + len;
                        if (next < text.size())
                            if (size_t sp = text.rfind(' ', next); sp != std::string::npos && sp > pos)
                            {
                                len = sp - pos;
                                next = sp + 1;
                            }
                        SendAddon(player, Acore::StringFormat("{}|{}|{}", kind, uint32(ch.id), text.substr(pos, len)));
                        pos = next;
                    }
                };
                sendPieces("CD", ch.detail);   // how it plays
                sendPieces("CT", ch.tips);     // tips, the same way
            }
            SendAddon(player, "CHE|");
        }
        else if (cmd == "RUN")
        {
            // "RUN <challenge>": a challenge run, before ModeChoiceDeadline
            if (sClasslessMgr->StartRun(player, uint8(argNum(1)), &err))
            {
                SendOk(player, "RUN");
                SendState(player);
            }
            else
                SendErr(player, err);
        }
        else if (cmd == "BUYLIFE")
        {
            if (sClasslessMgr->BuyExtraLife(player, &err))
            {
                SendOk(player, "BUYLIFE");
                SendState(player);
            }
            else
                SendErr(player, err);
        }
        else if (cmd == "BUYSCROLL")
            // Any argument an older addon still sends is ignored: there is one
            // scroll now, good for abilities and talents alike.
            sClasslessMgr->BuyScroll(player, &err) ? SendOk(player, "BUYSCROLL") : SendErr(player, err);
    }
}

namespace ClasslessWildcard
{
    // SendSpellCorrections lives in the anonymous namespace above; this is the
    // way in for the rest of the module.
    void PushSpellCorrections(Player* player)
    {
        SendSpellCorrections(player);
    }
}

class ClasslessAddonScript : public PlayerScript
{
public:
    ClasslessAddonScript() : PlayerScript("ClasslessAddonScript", {
        PLAYERHOOK_CAN_PLAYER_USE_PRIVATE_CHAT
    }) { }

    bool OnPlayerCanUseChat(Player* player, uint32 type, uint32 language, std::string& msg, Player* receiver) override
    {
        if (!sClasslessMgr->cfg.enabled)
            return true;
        if (language != LANG_ADDON || type != CHAT_MSG_WHISPER || receiver != player)
            return true;

        // client sends "CWCL\t<request>"
        std::string_view view = msg;
        if (view.substr(0, 5) != "CWCL\t")
            return true;

        HandleRequest(player, view.substr(5));
        return false; // swallow the self-whisper
    }
};

void AddClasslessAddonScripts()
{
    new ClasslessAddonScript();
}
